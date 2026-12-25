"""Self-check engine shared by the PC UI, CLI and API.

The engine reads the device through the small ``device`` interface, applies the
thresholds and wording from ``shared/rules.json`` (design §7.2) and produces the
design §7.1 result document. It never writes to the device. Only known device
and parser failures are absorbed per item; unexpected exceptions propagate so
the API layer can turn a programming error into a 500 instead of a false
diagnosis.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from .device import DeviceError, NotADevice
from .parsers import parse_psm_elink, parse_status, status_metrics

SCHEMA = 1
TOOL = "asr1803-diag"
PLATFORM = "pc"

_IDENTITY_KEYS = ("imei", "sn", "iccid", "operator")
_DEVICE_KEYS = (
    "imei",
    "sn",
    "iccid",
    "operator",
    "band",
    "signal_dbm",
    "battery_percent",
    "sim_slot",
)
_EMPTY_METRICS = {
    "imei": "",
    "sn": "",
    "iccid": "",
    "operator": "",
    "band": "",
    "signal_dbm": None,
    "battery_percent": None,
    "sim_slot": None,
}


def run_selfcheck(
    device, rules: dict, probe: Callable[[], dict] | None = None
) -> dict:
    """Run the fixed self-check sequence and return the §7.1 result document.

    ``device`` must provide ``fetch_status_xml()`` and ``export_psm()``.
    ``probe`` is only used when given; its result is ``{ok, ms, reason}`` and
    connectivity can never make the overall result ``fail``.

    A fingerprint failure is not a generic read failure: design §6.7 requires
    the dedicated「这不是已识别的随身WiFi设备」presentation without retrying or
    logging in, so :class:`NotADevice` is caught first and produces a single
    ``status_read`` item plus the not-device summary.
    """
    try:
        metrics, status_parsed = _read_status(device)
        psm, config_unread = _read_config(device)
    except NotADevice:
        return _not_device_result(rules)

    items: list[dict] = []
    status_read_ok = status_parsed and any(metrics[key] for key in _IDENTITY_KEYS)
    items.append(
        _item(
            rules,
            "status_read",
            "pass" if status_read_ok else "fail",
            "已读取" if status_read_ok else "读取失败",
        )
    )
    if config_unread:
        items.append(_item(rules, "config_read", "unknown", "未读取到"))
    for item_id, metric_key in (
        ("device", "imei"),
        ("sn", "sn"),
        ("iccid", "iccid"),
    ):
        items.append(_identity_item(rules, item_id, metrics[metric_key]))
    items.append(_signal_item(rules, metrics["signal_dbm"]))
    items.append(_battery_item(rules, metrics["battery_percent"]))
    items.append(_limit_item(rules, psm, config_unread))
    items.append(_interval_item(rules, psm, config_unread))
    items.append(_sim_item(rules, metrics["sim_slot"], status_parsed))
    if probe is not None:
        items.append(_connectivity_item(rules, probe()))

    overall = _overall(items)
    summary = _summary(rules, overall, status_read_ok, config_unread)
    return {
        "schema": SCHEMA,
        "tool": TOOL,
        "platform": PLATFORM,
        "checked_at": _utc_timestamp(),
        "status": overall,
        "summary": summary,
        "device": {key: metrics[key] for key in _DEVICE_KEYS},
        "items": items,
    }


def _read_status(device) -> tuple[dict, bool]:
    try:
        parsed = parse_status(device.fetch_status_xml())
    except NotADevice:
        raise
    except DeviceError:
        return dict(_EMPTY_METRICS), False
    return status_metrics(parsed), True


def _read_config(device) -> tuple[dict | None, bool]:
    try:
        return parse_psm_elink(device.export_psm()), False
    except NotADevice:
        raise
    except DeviceError:
        return None, True


def _not_device_result(rules: dict) -> dict:
    """The design §6.7 not-device document: no login, no config read."""
    messages = rules["messages"]
    return {
        "schema": SCHEMA,
        "tool": TOOL,
        "platform": PLATFORM,
        "checked_at": _utc_timestamp(),
        "status": "fail",
        "summary": messages["summary.not_device"],
        "device": {key: _EMPTY_METRICS[key] for key in _DEVICE_KEYS},
        "items": [
            _item(
                rules,
                "status_read",
                "fail",
                messages["status_read.not_device.value"],
                "status_read.not_device.next",
            )
        ],
    }


def _utc_timestamp() -> str:
    """ISO-8601 UTC with a ``Z`` suffix (the shared design example's format)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _item(
    rules: dict, item_id: str, status: str, value: str, message_key: str | None = None
) -> dict:
    key = message_key or f"{item_id}.{status}.next"
    return {
        "id": item_id,
        "label": rules["items"][item_id]["label"],
        "status": status,
        "value": value,
        "next_action": rules["messages"][key],
    }


def _identity_item(rules: dict, item_id: str, value: str) -> dict:
    if value:
        return _item(rules, item_id, "pass", value)
    return _item(rules, item_id, "fail", "未读取到")


def _signal_item(rules: dict, dbm: int | None) -> dict:
    thresholds = rules["thresholds"]
    if dbm is None:
        return _item(rules, "signal", "warn", "未提供")
    if dbm >= thresholds["signal_pass_dbm"]:
        return _item(rules, "signal", "pass", f"{dbm} dBm（优）")
    if dbm >= thresholds["signal_info_dbm"]:
        return _item(rules, "signal", "info", f"{dbm} dBm（良）")
    return _item(rules, "signal", "fail", f"{dbm} dBm（差）")


def _battery_item(rules: dict, percent: int | None) -> dict:
    thresholds = rules["thresholds"]
    if percent is None or not 0 <= percent <= 100:
        return _item(rules, "battery", "warn", "未提供")
    if percent >= thresholds["battery_pass_percent"]:
        return _item(rules, "battery", "pass", f"{percent}%")
    if percent >= thresholds["battery_warn_percent"]:
        return _item(
            rules, "battery", "warn", f"{percent}%", "battery.warn_low.next"
        )
    return _item(rules, "battery", "fail", f"{percent}%")


def _limit_item(rules: dict, psm: dict | None, config_unread: bool) -> dict:
    if config_unread:
        return _item(rules, "limit", "unknown", "未读取到")
    if psm["limit_missing"]:
        return _item(
            rules,
            "limit",
            "pass",
            rules["messages"]["limit.pass_missing.value"],
            "limit.pass_missing.next",
        )
    if psm["limit"] > 0:
        return _item(rules, "limit", "warn", str(psm["limit"]))
    return _item(
        rules,
        "limit",
        "pass",
        rules["messages"]["limit.pass_zero.value"],
        "limit.pass_zero.next",
    )


def _interval_item(rules: dict, psm: dict | None, config_unread: bool) -> dict:
    if config_unread:
        return _item(rules, "interval", "unknown", "未读取到")
    if psm["interval_missing"]:
        return _item(
            rules,
            "interval",
            "pass",
            rules["messages"]["interval.pass_missing.value"],
            "interval.pass_missing.next",
        )
    minutes = psm["interval"]
    limited = not psm["limit_missing"] and psm["limit"] > 0
    if not limited:
        return _item(rules, "interval", "pass", f"{minutes} 分钟")
    if minutes < rules["thresholds"]["interval_pass_minutes"]:
        return _item(rules, "interval", "warn", f"{minutes} 分钟")
    return _item(rules, "interval", "pass", f"{minutes} 分钟（仅供参考）")


def _sim_item(rules: dict, slot: int | None, status_parsed: bool) -> dict:
    if not status_parsed:
        return _item(rules, "sim", "warn", "卡槽未知")
    value = f"SIM 卡 {slot}" if slot in (1, 2) else "卡槽未知"
    return _item(rules, "sim", "pass", value)


def _connectivity_item(rules: dict, probe_result: dict) -> dict:
    milliseconds = probe_result.get("ms")
    if probe_result.get("ok"):
        return _item(rules, "connectivity", "pass", f"{milliseconds} ms")
    reason = probe_result.get("reason") or ""
    value = f"{milliseconds} ms（{reason}）" if reason else f"{milliseconds} ms"
    return _item(rules, "connectivity", "warn", value)


def _overall(items: list[dict]) -> str:
    statuses = {item["status"] for item in items}
    if "fail" in statuses:
        return "fail"
    if "warn" in statuses:
        return "warn"
    return "pass"


def _summary(
    rules: dict, overall: str, status_read_ok: bool, config_unread: bool
) -> str:
    messages = rules["messages"]
    if not status_read_ok:
        return messages["summary.status_read_fail"]
    if overall == "fail":
        return messages["summary.fail"] + (
            messages["summary.fail_config"] if config_unread else ""
        )
    if overall == "warn":
        return messages["summary.warn"] + (
            messages["summary.warn_config"] if config_unread else ""
        )
    return messages["summary.pass"] + (
        messages["summary.pass_config"] if config_unread else ""
    )
