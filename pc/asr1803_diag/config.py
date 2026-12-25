"""Local configuration for the ASR 1803 diagnostic tool.

The configuration deliberately holds no account or password fields: the
device's factory default credentials are used by the device client and are
never persisted.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, fields
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

APP_DIR_NAME = "asr1803-diag"
CONFIG_FILE_NAME = "config.json"

_PRIVATE_NETWORKS = (
    ip_network("10.0.0.0/8"),
    ip_network("172.16.0.0/12"),
    ip_network("192.168.0.0/16"),
    ip_network("127.0.0.0/8"),
    ip_network("::1/128"),
)

_HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?")


@dataclass
class Config:
    device_base: str = "http://192.168.1.1"
    com_port: str = ""
    connectivity_enabled: bool = False
    connectivity_target: str = "223.5.5.5:443"
    pcc_enabled: bool = True


def default_config_path() -> Path:
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / APP_DIR_NAME / CONFIG_FILE_NAME
    return Path.home() / ".config" / APP_DIR_NAME / CONFIG_FILE_NAME


def load_config(path: Path | None = None) -> Config:
    path = Path(path) if path is not None else default_config_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Config()
    except OSError as exc:
        raise ValueError(f"无法读取配置文件：{path}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"配置文件不是合法 JSON：{path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"配置文件顶层必须是对象：{path}")
    values: dict[str, Any] = {}
    for field in fields(Config):
        if field.name in data and isinstance(data[field.name], type(field.default)):
            values[field.name] = data[field.name]
    return Config(**values)


def save_config(cfg: Config, path: Path | None = None) -> None:
    validate_device_base(cfg.device_base)
    path = Path(path) if path is not None else default_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(asdict(cfg), handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def validate_device_base(value: str) -> str:
    """Return the normalized device base URL or raise ``ValueError``.

    Only plain http URLs pointing at the loopback interface or an RFC 1918
    address are accepted; the device base is never allowed to leave the LAN.
    """
    if not isinstance(value, str):
        raise ValueError("设备地址必须是字符串")
    text = value.strip()
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise ValueError(f"设备地址无效：{value}") from exc
    if parts.scheme != "http":
        raise ValueError("设备地址必须以 http:// 开头")
    if "@" in parts.netloc or parts.query or parts.fragment:
        raise ValueError("设备地址不能包含凭据、查询参数或片段")
    if parts.path not in ("", "/"):
        raise ValueError("设备地址不能包含路径")
    host = parts.hostname
    if not host:
        raise ValueError("设备地址缺少主机")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"设备地址端口无效：{value}") from exc
    if not _is_private_host(host):
        raise ValueError("设备地址必须是私有地址或回环地址")
    host_part = f"[{host}]" if ":" in host else host
    if port is None:
        return f"http://{host_part}"
    return f"http://{host_part}:{port}"


def validate_target(value: str) -> str:
    """Return the normalized ``host:port`` connectivity target."""
    if not isinstance(value, str):
        raise ValueError("探测目标必须是字符串")
    text = value.strip()
    host, sep, port_text = text.rpartition(":")
    if not sep or not host or not port_text:
        raise ValueError("探测目标必须形如 host:port")
    if "://" in text or "/" in text or any(ch.isspace() for ch in text):
        raise ValueError("探测目标不能包含协议、路径或空白")
    try:
        port = int(port_text)
    except ValueError as exc:
        raise ValueError("探测目标端口必须是数字") from exc
    if not 1 <= port <= 65535:
        raise ValueError("探测目标端口超出范围")
    if not _is_target_host(host):
        raise ValueError("探测目标主机无效")
    return f"{host}:{port}"


def _is_private_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        addr = ip_address(host)
    except ValueError:
        return False
    return any(addr in network for network in _PRIVATE_NETWORKS)


def _is_target_host(host: str) -> bool:
    if host.startswith("[") and host.endswith("]"):
        try:
            return ":" in str(ip_address(host[1:-1]))
        except ValueError:
            return False
    try:
        ip_address(host)
        return True
    except ValueError:
        return _HOST_RE.fullmatch(host) is not None
