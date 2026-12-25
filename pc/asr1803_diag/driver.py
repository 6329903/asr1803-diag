"""USB driver status detection and elevated installation for the PC build.

Mirrors the vendor desktop tool's driver helper in a minimal form:

* status (read-only): a matching YUGA/Quectel serial port and/or a registered
  driver entry tells whether the device driver is ready;
* install: runs the bundled ``install_driver.ps1`` through Windows UAC
  (``ShellExecuteW(..., "runas", ...)``). The script pre-installs the bundled
  WHQL driver package (fixed INF manifest + Authenticode publisher pinning)
  and force-binds only the device's AT interface.

Only Windows supports the driver; other platforms report ``unsupported``.
Nothing is installed without the user accepting the UAC prompt, and the
script's bytes are verified against the build-time SHA-256 before elevation.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

from .config import APP_DIR_NAME
from .pcc import is_device_at_port

# Build-time pin for ``pc/resources/install_driver.ps1``. Update this constant
# whenever the script changes; ``tests/test_driver.py`` checks they match.
INSTALL_DRIVER_PS1_SHA256 = (
    "1e33026445fc6ec564bd9d578e8935e6d3d26410a9d22b64eb98f3384720eb79"
)

# Fixed INF manifest installed by the script (hashes match install_driver.ps1).
INF_MANIFEST = {
    "qcser.inf": "fc956268174dcc50a60e7daa91d7a0885210b30bc7e81387cc48dc889c14c4eb",
    "qcwwan.inf": "7d79a55dd4821f1be620f4704d602dc6d1bae269bb924f1047b923704d171b1a",
}
# Files the pinned INFs copy on x64 Windows (the tool only ships x64). The
# vendor payload is gitignored, so these are checked for presence before UAC
# instead of failing after elevation; the signed .cat files cover integrity.
REQUIRED_PAYLOAD_FILES = (
    "serial/amd64/qcusbser.sys",
    "ndis/6.2/amd64/qcusbwwan.sys",
)
# CatalogFile entries in the pinned INFs name the catalog that carries each
# INF's signature; both must exist at the payload root for setup to accept them.
_CATALOG_AMD64_RE = re.compile(
    r"^\s*CatalogFile\.ntamd64\s*=\s*(\S+)", re.IGNORECASE | re.MULTILINE
)
_CATALOG_GENERIC_RE = re.compile(
    r"^\s*CatalogFile\s*=\s*(\S+)", re.IGNORECASE | re.MULTILINE
)
DRIVER_SUBDIR = ("驱动", "YUGE_driver")

PORT_HINTS = ("YUGA", "QUECTEL", "QCUSB", "4E3C", "4E31", "4E33")
REGISTRY_HINTS = ("YUGA", "QUECTEL", "QCSER", "QCMDM", "QCWWAN", "QCUSB", "4E3C")
DRIVER_SERVICES = ("qcusbser", "qcser", "qcmdm", "qcwwan", "qcfilter")

INSTALL_TIMEOUT_SECONDS = 300
INSTALL_COOLDOWN_SECONDS = 15
RESULT_FILE_NAME = "driver_result.txt"
LOG_FILE_NAME = "yuga_driver_install.log"

# Script exit codes from older builds are mapped to their text enum.
_RESULT_ALIASES = {
    "0": "OK",
    "2": "MANUAL",
    "3": "MANUAL",
    "4": "REBOOT_REQUIRED",
    "5": "ELEVATION_DENIED",
}
_RESULT_MESSAGES = {
    "OK": "驱动安装成功，设备串口已就绪",
    "REBOOT_REQUIRED": "驱动已写入系统，重启电脑后生效",
    "ELEVATION_DENIED": "已取消管理员授权，驱动未安装",
    "MANUAL": "自动安装未成功，请查看安装日志或按提示手动安装",
    "TIMEOUT": "等待驱动安装结果超时，请查看安装日志",
}


class DriverError(RuntimeError):
    """A user-facing driver operation failure with an HTTP status hint."""

    def __init__(self, message: str, *, kind: str = "error", status_code: int = 400):
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code


def normalize_result_code(raw: object) -> str:
    """Return the canonical text result (OK / MANUAL / ...) for ``raw``."""
    text = str(raw or "").strip().upper()
    return _RESULT_ALIASES.get(text, text)


def parse_result_code(text: str) -> str:
    """Extract ``RESULT=<code>`` from the installer's result file text."""
    for line in str(text or "").replace("\ufeff", "").splitlines():
        line = line.strip()
        if line.startswith("RESULT="):
            return normalize_result_code(line.split("=", 1)[1])
    return ""


def resources_dir() -> Path:
    """Directory holding the bundled script and driver payload."""
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        return Path(meipass) / "resources"
    return Path(__file__).resolve().parents[1] / "resources"


def default_state_dir() -> Path:
    """Per-user directory for install results and the installer log."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        return Path(base) / APP_DIR_NAME
    return Path.home() / ".local" / "state" / APP_DIR_NAME


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _port_matches_driver(info: dict) -> bool:
    text = " ".join(
        str(info.get(key, "") or "") for key in ("hwid", "description", "name", "device")
    ).upper()
    if any(hint in text for hint in PORT_HINTS):
        return True
    return is_device_at_port(info)


def detect_serial_port(list_ports=None) -> tuple[str, str]:
    """Return ``(port, description)`` of the device serial port, or ``("", "")``.

    pyserial is preferred; without it the Windows ``SERIALCOMM`` registry
    mapping (device name -> COM port) is used as a fallback.
    """
    if list_ports is None:
        try:
            from serial.tools import list_ports as serial_list_ports

            list_ports = serial_list_ports
        except Exception:
            list_ports = None
    if list_ports is not None:
        try:
            entries = list(list_ports.comports())
        except Exception:
            entries = []
        for entry in entries:
            info = {
                name: str(getattr(entry, name, "") or "")
                for name in ("hwid", "description", "device", "name")
            }
            if _port_matches_driver(info):
                return info.get("device") or info.get("name") or "", info.get(
                    "description"
                ) or ""
    for device_name, port in _read_serialcomm().items():
        if any(hint in str(device_name).upper() for hint in PORT_HINTS):
            return str(port), ""
    return "", ""


def _read_serialcomm() -> dict[str, str]:
    if sys.platform != "win32":
        return {}
    try:
        import winreg
    except Exception:
        return {}
    out: dict[str, str] = {}
    try:
        key_path = r"HARDWARE\DEVICEMAP\SERIALCOMM"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
            index = 0
            while True:
                try:
                    name, value, _ = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                out[str(name)] = str(value)
    except Exception:
        return {}
    return out


def detect_registered_driver() -> str:
    """Return a description of an installed YUGA/Quectel driver, or ``""``."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg
    except Exception:
        return ""
    try:
        class_key = (
            r"SYSTEM\CurrentControlSet\Control\Class"
            r"\{4d36e978-e325-11ce-bfc1-08002be10318}"
        )
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, class_key) as root:
            index = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                if not re.match(r"^\d{4,}$", sub):
                    continue
                values = []
                try:
                    with winreg.OpenKey(root, sub) as sub_key:
                        for name in ("DriverDesc", "ProviderName", "InfPath"):
                            try:
                                values.append(str(winreg.QueryValueEx(sub_key, name)[0]))
                            except OSError:
                                pass
                except OSError:
                    continue
                blob = " ".join(values).upper()
                if any(hint in blob for hint in REGISTRY_HINTS):
                    return values[0] if values else "已注册的 USB 串口驱动"
        for service in DRIVER_SERVICES:
            try:
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    "SYSTEM\\CurrentControlSet\\Services\\" + service,
                ):
                    return service + " 驱动服务"
            except OSError:
                continue
    except Exception:
        return ""
    return ""


def run_elevated(program: str, args: list[str]) -> None:
    """Start ``program`` as administrator through the Windows UAC prompt.

    ``ShellExecuteW`` returns immediately after the elevated process starts;
    the installer later publishes its outcome in the ``-ResultFile``.
    """
    if os.name != "nt":
        raise RuntimeError("仅 Windows 支持自动提权")
    params = subprocess.list2cmdline([str(arg) for arg in args])
    try:
        shell32 = ctypes.windll.shell32
        shell32.ShellExecuteW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_int,
        ]
        shell32.ShellExecuteW.restype = ctypes.c_void_p
        result = shell32.ShellExecuteW(None, "runas", program, params, None, 1)
    except Exception as exc:
        raise RuntimeError("无法发起管理员授权：%s" % str(exc)[:160]) from exc
    code = int(result or 0)
    if code <= 32:
        if code == 5:
            raise PermissionError("已取消管理员授权")
        raise RuntimeError("无法启动管理员进程（错误码 %d）" % code)


def _read_result_file(path: Path | None) -> str:
    if path is None:
        return ""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return ""
    return parse_result_code(data.decode("utf-8-sig", errors="replace"))


class DriverManager:
    """Read-only driver status plus on-demand elevated installation."""

    def __init__(
        self,
        resources: Path | str | None = None,
        *,
        platform: str | None = None,
        state_dir: Path | str | None = None,
        port_probe=None,
        registry_probe=None,
        elevate=None,
        clock=None,
    ) -> None:
        self._resources = (
            Path(resources) if resources is not None else resources_dir()
        )
        self._platform = platform if platform is not None else sys.platform
        self._state_dir = (
            Path(state_dir) if state_dir is not None else default_state_dir()
        )
        self._port_probe = port_probe or detect_serial_port
        self._registry_probe = registry_probe or detect_registered_driver
        self._elevate = elevate or run_elevated
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._installing = False
        self._installing_until = 0.0
        self._last_install = 0.0
        self._result_path: Path | None = None
        self._last_code = ""

    # -- bundled resources ---------------------------------------------
    @property
    def script_path(self) -> Path:
        return self._resources / "install_driver.ps1"

    @property
    def payload_dir(self) -> Path:
        return self._resources.joinpath(*DRIVER_SUBDIR)

    def _verify_script(self) -> str:
        try:
            actual = _sha256_file(self.script_path)
        except OSError as exc:
            raise DriverError(
                "驱动安装脚本缺失，无法安装驱动",
                kind="missing_script",
                status_code=400,
            ) from exc
        if actual != INSTALL_DRIVER_PS1_SHA256:
            raise DriverError(
                "驱动安装脚本校验失败（文件可能已被替换），已阻止执行",
                kind="script_hash",
                status_code=400,
            )
        return actual

    def _check_payload(self) -> None:
        missing: list[str] = []
        catalogs: list[str] = []
        for name, expected in INF_MANIFEST.items():
            path = self.payload_dir / name
            try:
                raw = path.read_bytes()
            except OSError:
                missing.append(name)
                continue
            if hashlib.sha256(raw).hexdigest() != expected:
                raise DriverError(
                    "驱动文件校验失败：%s" % name,
                    kind="driver_hash",
                    status_code=400,
                )
            text = raw.decode("utf-8", errors="replace")
            match = _CATALOG_AMD64_RE.search(text) or _CATALOG_GENERIC_RE.search(text)
            if match and match.group(1) not in catalogs:
                catalogs.append(match.group(1).strip('"'))
        for rel in REQUIRED_PAYLOAD_FILES:
            if not (self.payload_dir / rel).is_file():
                missing.append(rel)
        for catalog in catalogs:
            if not (self.payload_dir / catalog).is_file():
                missing.append(catalog)
        # install_driver.ps1 refuses to install without a top-level catalogue
        # (.cat) for Authenticode validation; catch that before UAC too.
        if not self.payload_dir.is_dir() or not any(self.payload_dir.glob("*.cat")):
            missing.append("*.cat")
        if missing:
            raise DriverError(
                "驱动包不完整或缺失，无法安装驱动",
                kind="missing_driver",
                status_code=400,
            )

    def _install_block_reason(self) -> str:
        """Return why automatic installation is unavailable, or ``""``."""
        if self._platform != "win32":
            return "仅 Windows 支持自动安装驱动"
        try:
            self._verify_script()
            self._check_payload()
        except DriverError as exc:
            return str(exc)
        return ""

    def can_install(self) -> bool:
        return self._install_block_reason() == ""

    # -- status ---------------------------------------------------------
    def status(self) -> dict:
        now = self._clock()
        with self._lock:
            self._refresh_locked(now)
            installing = self._installing
            result = self._current_result_locked()

        port, port_desc = "", ""
        try:
            port, port_desc = self._port_probe()
        except Exception:
            port, port_desc = "", ""
        driver_desc = ""
        if self._platform == "win32":
            try:
                driver_desc = str(self._registry_probe() or "")
            except Exception:
                driver_desc = ""

        if self._platform != "win32":
            state = "unsupported"
            message = "仅 Windows 支持驱动检测与自动安装"
        elif port:
            state = "ready"
            message = "驱动已就绪，串口 " + port
            if port_desc:
                message += "（" + port_desc + "）"
        elif driver_desc:
            state = "installed"
            message = "驱动已安装，未检测到设备串口（请插入设备 USB）"
        else:
            state = "missing"
            message = "未检测到设备驱动，点击「安装 / 修复驱动」自动安装"
        block_reason = (
            self._install_block_reason() if self._platform == "win32" else ""
        )
        can_install = self._platform == "win32" and not block_reason
        if block_reason and state in ("missing", "installed"):
            if state == "missing":
                message = "未检测到设备驱动；自动安装不可用（" + block_reason + "）"
            else:
                message += "；自动安装不可用（" + block_reason + "）"
        if installing:
            message = "正在安装驱动，请在弹出的 Windows 管理员确认窗口中选择“是”…"

        return {
            "ok": True,
            "platform": self._platform,
            "status": state,
            "installed": bool(port or driver_desc),
            "port": port,
            "port_desc": port_desc,
            "driver_desc": driver_desc,
            "installing": installing,
            "can_install": can_install,
            "result": result,
            "result_message": _RESULT_MESSAGES.get(result, ""),
            "message": message,
            "log": self._read_log_tail(),
        }

    # -- installation ---------------------------------------------------
    def install(self) -> dict:
        now = self._clock()
        with self._lock:
            self._refresh_locked(now)
            if self._installing and now < self._installing_until:
                raise DriverError(
                    "驱动安装已在进行中，请等待当前安装结束",
                    kind="installing",
                    status_code=409,
                )
            if now - self._last_install < INSTALL_COOLDOWN_SECONDS:
                raise DriverError(
                    "驱动安装请求过于频繁，请稍后再试",
                    kind="cooldown",
                    status_code=409,
                )
            if self._platform != "win32":
                raise DriverError(
                    "仅 Windows 支持自动安装驱动", kind="unsupported", status_code=400
                )
            script_sha = self._verify_script()
            self._check_payload()
            try:
                self._state_dir.mkdir(parents=True, exist_ok=True)
                self._cleanup_stale_result_files()
                result_path = (
                    self._state_dir / ("driver_result-%s.txt" % secrets.token_hex(8))
                )
                result_path.write_text("", encoding="utf-8")
            except OSError as exc:
                raise DriverError(
                    "无法创建驱动安装结果文件",
                    kind="io",
                    status_code=500,
                ) from exc
            self._result_path = result_path
            self._last_code = ""
            self._installing = True
            self._installing_until = now + INSTALL_TIMEOUT_SECONDS
            self._last_install = now

        args = [
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(self.script_path),
            "-ResultFile",
            str(result_path),
            "-BaseDir",
            str(self._resources),
            "-ExpectedScriptSha256",
            script_sha,
            "-Elevated",
        ]
        try:
            self._elevate("powershell.exe", args)
        except PermissionError:
            # Cancelling UAC must not arm the cooldown: the user should be
            # able to confirm the prompt again immediately.
            with self._lock:
                self._installing = False
                self._installing_until = 0.0
                self._last_install = 0.0
                self._last_code = "ELEVATION_DENIED"
                self._result_path = None
                self._persist_text_locked("RESULT=ELEVATION_DENIED\r\n")
                try:
                    result_path.unlink()
                except OSError:
                    pass
            return {
                "ok": False,
                "status": "elevation_denied",
                "error": "已取消管理员授权，驱动未安装",
                "message": "已取消管理员授权，驱动未安装",
            }
        except Exception as exc:
            with self._lock:
                self._installing = False
                self._installing_until = 0.0
                self._last_install = 0.0
                self._result_path = None
                try:
                    result_path.unlink()
                except OSError:
                    pass
            raise DriverError(
                "无法启动管理员安装：%s" % str(exc)[:160],
                kind="launch",
                status_code=500,
            ) from exc
        return {
            "ok": True,
            "status": "started",
            "message": "已以管理员身份启动驱动安装，请在弹出的 Windows 确认窗口中选择“是”",
        }

    # -- internals ------------------------------------------------------
    def _refresh_locked(self, now: float) -> None:
        if not self._installing:
            return
        result_path = self._result_path
        code = _read_result_file(result_path)
        if code:
            try:
                text = Path(result_path).read_bytes().decode(
                    "utf-8-sig", errors="replace"
                )
            except OSError:
                text = "RESULT=%s\r\n" % code
            self._installing = False
            self._last_code = code
            self._result_path = None
            self._persist_text_locked(text)
            self._discard_result_file(result_path)
            return
        if now >= self._installing_until:
            self._installing = False
            self._last_code = "TIMEOUT"
            self._result_path = None
            self._persist_text_locked("RESULT=TIMEOUT\r\n")
            self._discard_result_file(result_path)

    @staticmethod
    def _discard_result_file(path: Path | None) -> None:
        if path is None:
            return
        try:
            path.unlink()
        except OSError:
            pass

    def _cleanup_stale_result_files(self) -> None:
        """Remove per-run result files left by earlier installs/timeouts."""
        try:
            for stale in self._state_dir.glob("driver_result-*.txt"):
                self._discard_result_file(stale)
        except OSError:
            pass

    def _current_result_locked(self) -> str:
        if self._installing:
            return ""
        if not self._last_code:
            self._last_code = _read_result_file(self._state_dir / RESULT_FILE_NAME)
        return self._last_code

    def _persist_text_locked(self, text: str) -> None:
        try:
            self._state_dir.mkdir(parents=True, exist_ok=True)
            (self._state_dir / RESULT_FILE_NAME).write_text(text, encoding="utf-8")
        except OSError:
            pass

    def _read_log_tail(self, limit: int = 4000) -> str:
        try:
            data = (self._state_dir / LOG_FILE_NAME).read_bytes()
        except OSError:
            return ""
        text = data.decode("utf-8-sig", errors="replace")
        return text[-limit:]
