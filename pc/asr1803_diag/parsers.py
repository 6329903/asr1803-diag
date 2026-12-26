"""Parsers for the device's status XML and PSM configuration export.

Two status document shapes are supported:

* ``<status1>`` — the shape returned by LV01 / MF801TC firmware;
* ``<RGW>`` — the shape returned by the ASR 管理后台 style firmware
  (``wan.cellular.rssi``, ``lan.run_*``, ``statistics.WanStatistics``,
  ``device_management.nr_connected_dev`` …).

All parsers are deliberately defensive: a malformed, hostile, or unexpected
payload is reported as :class:`~asr1803_diag.device.DeviceError` instead of
leaking parser exceptions or returning partial rubbish.
"""

from __future__ import annotations

import math
import re
from typing import Any

from defusedxml import ElementTree as DefusedET

from .device import DeviceError

_PSM_LIMIT_RE = re.compile(
    r"WMG88\.wlan_settings\.elink_limit_speed\s*=\s*(-?\d+)"
)
_PSM_INTERVAL_RE = re.compile(
    r"WMG88\.wlan_settings\.elink_interval\s*=\s*(-?\d+)"
)
_NUMERIC_BAND_RE = re.compile(r"\d{1,3}")
_BAND_PREFIX_RE = re.compile(r"[Bb](\d{1,3})")
_CELLULAR_MODES = ("LTE", "GSM", "UMTS", "WCDMA", "CDMA", "NR", "5G", "4G", "3G", "2G")


def secure_xml(xml_text: str) -> Any:
    """Parse XML with DTDs and external entities disabled."""
    try:
        return DefusedET.fromstring(xml_text)
    except Exception as exc:  # defusedxml and ElementTree raise unrelated types
        raise DeviceError("设备 XML 无法安全解析") from exc


def parse_status(xml_text: str) -> dict:
    """Return the normalized status sections.

    The result always has ``sysinfo``, ``wan``, ``wlan``, ``lan``,
    ``device_management`` and ``statistics`` maps (empty maps when the
    document does not carry that section).

    * ``<status1>`` requires ``<sysinfo>`` and ``<wan>``; ``<wlan>`` is
      optional.
    * ``<RGW>`` requires ``<wan>``; the remaining sections are optional. The
      nested ``wan.cellular`` map is flattened into ``wan`` (for example
      ``rssi``), and ``statistics`` is read from ``WanStatistics``.
    """
    root = secure_xml(xml_text)
    name = _local_name(root.tag).lower()
    if name == "status1":
        return _parse_status1(root)
    if name == "rgw":
        return _parse_rgw(root)
    raise DeviceError("设备状态 XML 根标签不是 status1 或 RGW")


def _parse_status1(root: Any) -> dict:
    sysinfo = _find_child(root, "sysinfo")
    wan = _find_child(root, "wan")
    if sysinfo is None or wan is None:
        raise DeviceError("设备状态 XML 缺少 sysinfo 或 wan")
    wlan = _find_child(root, "wlan")
    return {
        "sysinfo": _tag_map(sysinfo),
        "wan": _tag_map(wan),
        "wlan": _tag_map(wlan) if wlan is not None else {},
        "lan": {},
        "device_management": {},
        "statistics": {},
    }


def _parse_rgw(root: Any) -> dict:
    wan_el = _find_child(root, "wan")
    if wan_el is None:
        raise DeviceError("设备状态 XML 缺少 wan")
    wan = _tag_map(wan_el)
    cellular = _find_child(wan_el, "cellular")
    if cellular is not None:
        for key, value in _tag_map(cellular).items():
            wan.setdefault(key, value)
    sysinfo_el = _find_child(root, "sysinfo")
    wlan_el = _find_child(root, "wlan")
    lan_el = _find_child(root, "lan")
    management_el = _find_child(root, "device_management")
    statistics_el = _find_child(root, "statistics")
    wan_statistics = (
        _find_child(statistics_el, "WanStatistics")
        if statistics_el is not None
        else None
    )
    return {
        "sysinfo": _tag_map(sysinfo_el) if sysinfo_el is not None else {},
        "wan": wan,
        "wlan": _tag_map(wlan_el) if wlan_el is not None else {},
        "lan": _tag_map(lan_el) if lan_el is not None else {},
        "device_management": (
            _tag_map(management_el) if management_el is not None else {}
        ),
        "statistics": (
            _tag_map(wan_statistics) if wan_statistics is not None else {}
        ),
    }


def status_metrics(status: dict) -> dict:
    """Reduce a parsed status into the fixed home/self-check metric keys.

    The first eight keys are consumed by the self-check engine and shared with
    the Android client. The remaining keys feed the home page (信号格、充电
    状态、已连接设备数、运行时间、已用流量、软硬件版本).
    """
    wan = status.get("wan") or {}
    sysinfo = status.get("sysinfo") or {}
    lan = status.get("lan") or {}
    management = status.get("device_management") or {}
    statistics = status.get("statistics") or {}
    return {
        "imei": _lookup(wan, "IMEI", "imei"),
        "sn": _lookup(wan, "SN", "sn"),
        "iccid": _lookup(wan, "ICCID", "iccid"),
        "operator": _lookup(
            wan, "ISP_name", "isp_name", "operator", "network_name"
        ),
        "band": _band(wan),
        "signal_dbm": _signal_dbm(wan),
        "signal_bars": _signal_bars(wan),
        "battery_percent": _battery_percent(wan),
        "battery_charging": _battery_charging(wan),
        "sim_slot": _sim_slot(wan),
        "connected_devices": _to_int(
            _lookup(management, "nr_connected_dev")
        ),
        "uptime_seconds": _uptime_seconds(lan),
        "traffic_gb": _traffic_gb(statistics),
        "fw_version": _lookup(sysinfo, "version_num"),
        "hw_version": _lookup(sysinfo, "hardware_version"),
    }


def parse_psm_elink(psm_text: str) -> dict:
    """Extract the two eLink PSM keys from the exported configuration.

    Missing keys are normal and reported with ``*_missing`` flags. The text may
    be truncated; whatever keys appeared are parsed. Text that does not look
    like a PSM export at all raises :class:`DeviceError`.
    """
    if "WMG88." not in psm_text and "=" not in psm_text:
        raise DeviceError("设备返回内容不是 PSM 配置")
    limit_match = _PSM_LIMIT_RE.search(psm_text)
    interval_match = _PSM_INTERVAL_RE.search(psm_text)
    return {
        "limit": int(limit_match.group(1)) if limit_match else None,
        "interval": int(interval_match.group(1)) if interval_match else None,
        "limit_missing": limit_match is None,
        "interval_missing": interval_match is None,
    }


# -- helpers ------------------------------------------------------------


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find_child(parent: Any, name: str) -> Any:
    for child in list(parent):
        if _local_name(child.tag).lower() == name.lower():
            return child
    return None


def _tag_map(parent: Any) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for child in list(parent):
        text = "".join(child.itertext()).strip()
        mapping[_local_name(child.tag)] = text
    return mapping


def _lookup(mapping: dict[str, str], *names: str) -> str:
    """Return the first non-empty value, matching tag names case-insensitively.

    Empty elements are skipped: real LV01 status1 carries an empty
    ``<ISP_name/>`` before ``<network_name>中国联通</network_name>``.
    """
    lowered = {key.lower(): value for key, value in mapping.items()}
    for name in names:
        value = mapping.get(name)
        if value is None:
            value = lowered.get(name.lower())
        text = (value or "").strip()
        if text:
            return text
    return ""


def _to_int(value: str | None) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if text.endswith("%"):
        text = text[:-1].strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            return int(float(text))
        except (ValueError, OverflowError):
            return None


def _signal_dbm(wan: dict[str, str]) -> int | None:
    for name in ("rsrp", "lte_rsrp", "rx_signal"):
        value = _to_int(_lookup(wan, name))
        if value is not None and value < 0:
            return value
    rssi = _to_int(_lookup(wan, "rssi"))
    if rssi is not None:
        if rssi < 0:
            return rssi
        # RGW firmware reports a 0–97 index; the sample tool maps it to dBm
        # with ``rssi - 140``.
        if 0 <= rssi <= 97:
            return rssi - 140
    csq = _to_int(_lookup(wan, "csq"))
    mode = _lookup(wan, "sys_mode", "sysmode", "mode").upper()
    if csq is not None and 0 <= csq <= 31 and any(m in mode for m in _CELLULAR_MODES):
        return -113 + 2 * csq
    return None


def _signal_bars(wan: dict[str, str]) -> int | None:
    """Map the RGW ``cellular.rssi`` index (0–97) to 0–5 bars."""
    rssi = _to_int(_lookup(wan, "rssi"))
    if rssi is None or rssi < 0:
        return None
    if rssi < 25:
        return 0
    if rssi < 34:
        return 2
    if rssi < 43:
        return 3
    if rssi < 55:
        return 4
    if rssi <= 97:
        return 5
    return None


def _battery_percent(wan: dict[str, str]) -> int | None:
    connect = _lookup(wan, "Battery_connect")
    if connect and connect != "1":
        return None
    for name in (
        "Battery_voltage",
        "Battery_percent",
        "battery_percent",
        "battery_level",
        "battery",
    ):
        value = _to_int(_lookup(wan, name))
        if value is not None and 0 <= value <= 100:
            return value
    return None


def _battery_charging(wan: dict[str, str]) -> str:
    """Return the raw charge flag (``1`` charging, ``2`` full) or ``""``."""
    if _lookup(wan, "Battery_connect") != "1":
        return ""
    return _lookup(wan, "Battery_charge")


def _sim_slot(wan: dict[str, str]) -> int | None:
    value = _to_int(_lookup(wan, "version_flag", "sim_slot"))
    return value if value in (1, 2) else None


def _uptime_seconds(lan: dict[str, str]) -> int | None:
    parts = [
        _to_int(_lookup(lan, "run_days")),
        _to_int(_lookup(lan, "run_hours")),
        _to_int(_lookup(lan, "run_minutes")),
        _to_int(_lookup(lan, "run_seconds")),
    ]
    if all(part is None for part in parts):
        return None
    days, hours, minutes, seconds = (
        part if part is not None and part >= 0 else 0 for part in parts
    )
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _traffic_gb(statistics: dict[str, str]) -> float | None:
    """Total WAN bytes (rx + tx) in GB, rounded up to 0.01 like the sample."""
    rx = _to_int(_lookup(statistics, "rx_byte_all"))
    tx = _to_int(_lookup(statistics, "tx_byte_all"))
    if rx is None and tx is None:
        return None
    total = max(rx or 0, 0) + max(tx or 0, 0)
    # ceil(((bytes / 1024) / 1024) / 10.24) / 100
    units = total / 1024 / 1024 / 10.24
    return math.ceil(units) / 100


def _band(wan: dict[str, str]) -> str:
    for name in ("band", "network_band", "lte_band", "band_name"):
        raw = _lookup(wan, name)
        if not raw:
            continue
        if _NUMERIC_BAND_RE.fullmatch(raw) and int(raw) <= 0:
            continue
        return _normalize_band(raw)
    # Some firmwares put the band number in Battery_charging; 0/1/2 are
    # charging-state flags, never band numbers.
    charging = _to_int(_lookup(wan, "Battery_charging"))
    if charging is not None and 3 <= charging <= 99:
        return f"B{charging}"
    return ""


def _normalize_band(value: str) -> str:
    text = value.strip()
    if _NUMERIC_BAND_RE.fullmatch(text):
        return f"B{text}"
    match = _BAND_PREFIX_RE.fullmatch(text)
    if match:
        return f"B{match.group(1)}"
    return text
