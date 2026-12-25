"""PCC / QCI support for the PC build: AT port matching and parsers.

The device exposes a USB AT interface (VID 1286) next to its diagnostic and
web interfaces. This module only *locates* that interface and *reads* from it:
no write, reset, or process-takeover operation exists here (design §8.6).

Parsing follows design §8.3. The known LV01/MF801TC firmware returns four
integers from ``AT+CGEQOSRDP``; six- and eight-integer layouts are accepted
for compatibility and marked ``layout_unverified`` so the UI can show the raw
line next to the guess.
"""

from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone
from typing import Any

DEVICE_PIDS = ("4E31", "4E33", "4E3C")
AT_INTERFACE_MARKERS = ("MI_03", "MI_04")

BAUD_RATE = 115200
READ_TIMEOUT = 0.2
WRITE_TIMEOUT = 1
SETTLE_SECONDS = 0.35
AT_PROBE_WAIT = 0.8
READ_CHUNK = 256

DEFAULT_POLL_INTERVAL = 5.0
CGEQOSRDP_WAIT = 1.5
CGEQOS_WAIT = 1.0
CGTFTRDP_WAIT = 1.0

MISSING_PYSERIAL = "缺少 pyserial 组件"
NO_PORT = "未找到设备 AT 串口，请确认已安装厂商 USB 驱动并使用 USB 连接"
AT_UNRESPONSIVE = "AT 串口无响应，请确认该端口是随身WiFi的 AT 口"
PORT_BUSY = (
    "AT 串口 {port} 被其他程序占用，请关闭占用该串口的程序"
    "（包括其它已打开的本工具页面或厂商工具）后重试"
)
PORT_NO_REPLY = "已找到设备串口 {port}，但 AT 探测无响应，请确认该端口是随身WiFi的 AT 口"
NO_CGEQOSRDP = "AT 返回未包含 +CGEQOSRDP"

_LINE_SPLIT_RE = re.compile(rb"[\r\n]+")
_AT_TERMINATORS = {b"OK", b"ERROR"}
_CGEQOSRDP_RE = re.compile(r"\+CGEQOSRDP:\s*(.*)")
_CGEQOS_RE = re.compile(r"\+CGEQOS:\s*(.*)")
_CGTFTRDP_RE = re.compile(r"\+CGTFTRDP:")
_CGACT_RE = re.compile(r"\+CGACT:\s*(\d+)\s*,\s*(\d+)")
_INT_RE = re.compile(r"-?\d+")


def is_device_at_port(info: dict) -> bool:
    """Return whether ``info`` describes the portable WiFi AT interface.

    ``info`` is one entry of pyserial's ``list_ports.comports()`` (a dict or a
    ``ListPortInfo``). Windows reports both ``VID_1286&PID_4E3C`` and
    ``VID:PID=1286:4E3C``; both spellings are accepted (design §8.1).
    """
    hwid = _field(info, "hwid").upper()
    description = _field(info, "description").upper()
    text = f"{hwid} {description}"
    if "YUGA" in text or "HS-USB AT" in text:
        return True
    has_vid = "VID_1286" in hwid or "VID:PID=1286:" in hwid
    has_pid = any(pid in hwid for pid in DEVICE_PIDS)
    return has_vid and has_pid


def locate_port(
    manual: str = "", *, serial_module: Any = None, list_ports: Any = None
) -> tuple[str | None, str]:
    """Locate the AT port and, when unavailable, a user-facing reason.

    A manual port (from settings or ``--com``) wins over enumeration. Without
    pyserial this returns ``(None, MISSING_PYSERIAL)``. Candidates are never
    brute-forced: each enumerated port that matches :func:`is_device_at_port`
    is probed once with ``AT`` and only a line-level ``OK`` is accepted.

    When a matching port exists but cannot be used, the reason distinguishes
    a port held by another program (``PORT_BUSY``) from a port that opens but
    stays silent (``PORT_NO_REPLY``), so the UI can tell the user what to do.
    """
    serial_module, list_ports = _serial_components(serial_module, list_ports)
    if serial_module is None or list_ports is None:
        return None, MISSING_PYSERIAL
    manual = (manual or "").strip()
    if manual:
        return manual, ""
    try:
        entries = list(list_ports.comports())
    except Exception:
        return None, NO_PORT
    candidates = []
    for entry in entries:
        info = _port_info(entry)
        if is_device_at_port(info):
            candidates.append(info)
    # The AT interface (MI_03/MI_04) is preferred; keep enumeration order
    # otherwise. ``sort`` is stable.
    candidates.sort(key=_interface_rank)
    busy_port = ""
    silent_port = ""
    for info in candidates:
        device = info.get("device", "")
        if not device:
            continue
        try:
            client = AtClient(device, serial_module=serial_module)
        except Exception:
            # Typically the port is held open by another program or instance.
            if not busy_port:
                busy_port = device
            continue
        try:
            reply = client.query("AT", AT_PROBE_WAIT)
        except Exception:
            if not busy_port:
                busy_port = device
            continue
        finally:
            client.close()
        if _reply_has_ok(reply):
            return device, ""
        if not silent_port:
            silent_port = device
    if busy_port:
        return None, PORT_BUSY.format(port=busy_port)
    if silent_port:
        return None, PORT_NO_REPLY.format(port=silent_port)
    return None, NO_PORT


def find_port(manual: str = "", *, serial_module: Any = None, list_ports: Any = None) -> str | None:
    """Locate the AT serial port, or ``None`` when unavailable.

    Thin wrapper over :func:`locate_port` for callers that only need the port.
    """
    port, _reason = locate_port(
        manual, serial_module=serial_module, list_ports=list_ports
    )
    return port


class AtClient:
    """Minimal AT client bound to one serial port.

    The handle is opened once, left open, and closed by the owner. Each
    :meth:`query` writes ``<cmd>\\r`` and reads until a line-level ``OK`` or
    ``ERROR`` arrives, or until ``wait`` seconds have elapsed; the text
    received so far is returned either way.
    """

    def __init__(self, port: str, *, serial_module: Any = None, settle: float | None = None):
        module = serial_module if serial_module is not None else _import_serial()
        self._serial = module.Serial(
            port, BAUD_RATE, timeout=READ_TIMEOUT, write_timeout=WRITE_TIMEOUT
        )
        self._serial.dtr = True
        self._serial.rts = True
        time.sleep(SETTLE_SECONDS if settle is None else max(settle, 0.0))
        self._serial.reset_input_buffer()

    def query(self, cmd: str, wait: float) -> str:
        """Send ``cmd`` terminated by ``\\r`` and return the reply text."""
        # Drop a late reply to a previous, timed-out command so it cannot be
        # mistaken for this command's response.
        self._serial.reset_input_buffer()
        self._serial.write((cmd + "\r").encode("ascii"))
        deadline = time.monotonic() + max(wait, 0.0)
        received = b""
        while True:
            data = self._serial.read(READ_CHUNK)
            if data:
                received += data
                if _has_terminator(received):
                    break
            if time.monotonic() >= deadline:
                break
            if not data:
                time.sleep(0.01)
        return received.decode("ascii", errors="replace")

    def close(self) -> None:
        try:
            self._serial.close()
        except Exception:
            pass


def parse_cgeqosrdp(text: str) -> dict | None:
    """Parse the first ``+CGEQOSRDP:`` line into a PCC result dict."""
    for line in text.splitlines():
        match = _CGEQOSRDP_RE.search(line)
        if not match:
            continue
        parts = [int(value) for value in _INT_RE.findall(match.group(1))]
        if len(parts) < 4:
            return None
        if len(parts) == 4:
            dl_kbps, ul_kbps = parts[2], parts[3]
            layout_unverified = False
        elif len(parts) == 6:
            dl_kbps, ul_kbps = parts[4], parts[5]
            layout_unverified = True
        elif len(parts) >= 8:
            dl_kbps, ul_kbps = parts[6], parts[7]
            layout_unverified = True
        else:
            # A 5/7-integer layout has no defined AMBR position.
            return None
        return {
            "cid": parts[0],
            "qci": parts[1],
            "dl_kbps": dl_kbps,
            "ul_kbps": ul_kbps,
            "raw": line.strip(),
            "layout_unverified": layout_unverified,
        }
    return None


def parse_cgeqos(text: str) -> int | None:
    """Return the requested QCI (second integer of ``+CGEQOS:``) or ``None``."""
    for line in text.splitlines():
        match = _CGEQOS_RE.search(line)
        if not match:
            continue
        parts = [int(value) for value in _INT_RE.findall(match.group(1))]
        if len(parts) < 2:
            return None
        return parts[1]
    return None


def parse_cgact(text: str) -> int | None:
    """Return the first activated CID in 2–5 from ``AT+CGACT?`` (design §8.2)."""
    for match in _CGACT_RE.finditer(text):
        cid, state = int(match.group(1)), int(match.group(2))
        if state == 1 and 2 <= cid <= 5:
            return cid
    return None


def tier(dl_kbps: int | None, ul_kbps: int | None) -> str:
    """Return the display tier for the peak of downlink/uplink AMBR (§8.4)."""
    peak = _peak(dl_kbps, ul_kbps)
    if peak is None or peak <= 0:
        return "未限速/未知"
    if peak >= 100000:
        return f"{peak / 1000:.0f}M 档"
    text = f"{peak / 1000:.2f}".rstrip("0").rstrip(".")
    return f"{text}M 档"


class _PccFault(Exception):
    """A known, user-facing PCC failure (friendly Chinese message)."""


class PccMonitor:
    """Read PCC/QCI data from the device AT port in a background thread.

    Design §8.5/§8.6: serial I/O never happens on the HTTP request thread, only
    one serial session exists at a time, polling runs every ``poll_interval``
    seconds *only* while the page is visible, and the monitor never kills or
    takes over another process. The AT whitelist is ``AT``, ``AT+CGEQOSRDP``,
    ``AT+CGEQOS?`` and ``AT+CGTFTRDP``.
    """

    def __init__(
        self,
        config,
        serial_module: Any = None,
        list_ports: Any = None,
        carrier_getter: Any = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
    ):
        self.config = config
        self._serial_module, self._list_ports = _serial_components(
            serial_module, list_ports
        )
        self._carrier_getter = carrier_getter
        self._poll_interval = max(float(poll_interval), 0.1)
        self._available = (
            self._serial_module is not None and self._list_ports is not None
        )
        self._state_lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._visible = False
        self._refresh_pending = False
        self._client: AtClient | None = None
        self._client_port: str | None = None
        self._client_manual: str | None = None
        self._port: str | None = None
        self._ok = False
        self._error = "" if self._available else MISSING_PYSERIAL
        self._checked_at = ""
        self._latest: dict = {}

    # -- public interface ---------------------------------------------
    def start(self) -> None:
        if not self._available:
            return
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            thread = threading.Thread(
                target=self._loop, name="pcc-monitor", daemon=True
            )
            self._thread = thread
        thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake.set()
        with self._state_lock:
            thread = self._thread
            self._thread = None
        if thread is not None:
            thread.join(timeout=2)
        self._close_client()

    def set_visible(self, visible: bool) -> None:
        with self._state_lock:
            self._visible = bool(visible)
        if visible:
            self.start()
        self._wake.set()

    def refresh(self) -> None:
        if not self._available:
            return
        self.start()
        with self._state_lock:
            self._refresh_pending = True
        self._wake.set()

    def poll_once(self) -> dict:
        """Read the four AT commands once and return the new state.

        Runs on the caller's thread; the loop thread calls it serially so only
        one serial session exists at a time.
        """
        with self._poll_lock:
            if not self._available:
                return self.state()
            port, reason = self._resolve_port()
            if not port:
                self._record(ok=False, error=reason, latest={}, port=None)
                return self.state()
            try:
                client = self._ensure_client(port)
                alive = client.query("AT", AT_PROBE_WAIT)
                if not _reply_has_ok(alive):
                    raise _PccFault(AT_UNRESPONSIVE)
                parsed = parse_cgeqosrdp(
                    client.query("AT+CGEQOSRDP=1", CGEQOSRDP_WAIT)
                )
                if parsed is None:
                    # Design §8.2: some firmware keeps the default bearer on a
                    # CID other than 1. Ask AT+CGACT? for an activated CID in
                    # 2–5 and retry once; still no line is a final failure.
                    fallback_cid = parse_cgact(client.query("AT+CGACT?", CGEQOS_WAIT))
                    if fallback_cid is not None:
                        parsed = parse_cgeqosrdp(
                            client.query(
                                f"AT+CGEQOSRDP={fallback_cid}", CGEQOSRDP_WAIT
                            )
                        )
                if parsed is None:
                    raise _PccFault(NO_CGEQOSRDP)
                requested = parse_cgeqos(client.query("AT+CGEQOS?", CGEQOS_WAIT))
                tft = _tft_line(client.query("AT+CGTFTRDP=1", CGTFTRDP_WAIT))
            except _PccFault as exc:
                self._close_client()
                self._record(ok=False, error=str(exc), latest={}, port=port)
                return self.state()
            except Exception:
                self._close_client()
                self._record(
                    ok=False,
                    error=f"串口 {port} 操作失败，可能被其他程序占用"
                    "（请关闭厂商工具或其他串口程序后重试）",
                    latest={},
                    port=port,
                )
                return self.state()
            latest = {
                "cid": parsed["cid"],
                "qci": parsed["qci"],
                "dl_kbps": parsed["dl_kbps"],
                "ul_kbps": parsed["ul_kbps"],
                "requested_qci": requested,
                "tft": tft,
                "tier": tier(parsed["dl_kbps"], parsed["ul_kbps"]),
                "layout_unverified": parsed["layout_unverified"],
                "raw": parsed["raw"],
                "carrier": self._carrier(),
            }
            self._record(ok=True, error="", latest=latest, port=port)
            return self.state()

    def state(self) -> dict:
        with self._state_lock:
            return {
                "ok": self._ok,
                "enabled": self._available,
                "port": self._port,
                "error": self._error,
                "checked_at": self._checked_at,
                "latest": dict(self._latest),
            }

    # -- internals -----------------------------------------------------
    def _loop(self) -> None:
        while not self._stop_event.is_set():
            self._wake.wait(self._poll_interval)
            self._wake.clear()
            if self._stop_event.is_set():
                break
            with self._state_lock:
                pending = self._refresh_pending
                self._refresh_pending = False
                visible = self._visible
            if pending or visible:
                self.poll_once()
            elif self._client is not None:
                # Page hidden: release the COM port so another visible tab,
                # program or newer instance of this tool can use it.
                with self._poll_lock:
                    self._close_client()

    def _resolve_port(self) -> tuple[str | None, str]:
        manual = (getattr(self.config, "com_port", "") or "").strip()
        if manual:
            return manual, ""
        if self._client is not None and self._client_port:
            return self._client_port, ""
        return locate_port(
            manual, serial_module=self._serial_module, list_ports=self._list_ports
        )

    def _ensure_client(self, port: str) -> AtClient:
        manual = (getattr(self.config, "com_port", "") or "").strip()
        if (
            self._client is not None
            and self._client_port == port
            and self._client_manual == manual
        ):
            return self._client
        self._close_client()
        client = AtClient(port, serial_module=self._serial_module)
        self._client = client
        self._client_port = port
        self._client_manual = manual
        return client

    def _close_client(self) -> None:
        client = self._client
        self._client = None
        self._client_port = None
        self._client_manual = None
        if client is not None:
            client.close()

    def _carrier(self) -> str:
        if self._carrier_getter is None:
            return ""
        try:
            value = self._carrier_getter()
        except Exception:
            return ""
        return str(value) if value else ""

    def _record(
        self, *, ok: bool, error: str, latest: dict, port: str | None
    ) -> None:
        with self._state_lock:
            self._ok = ok
            self._error = error
            self._latest = dict(latest)
            self._port = port
            self._checked_at = datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )


def _tft_line(text: str) -> str | None:
    for line in text.splitlines():
        if _CGTFTRDP_RE.search(line):
            return line.strip()
    return None


def _field(info: Any, name: str) -> str:
    if isinstance(info, dict):
        value = info.get(name, "")
    else:
        value = getattr(info, name, "")
    return str(value or "")


def _port_info(entry: Any) -> dict:
    return {name: _field(entry, name) for name in ("hwid", "description", "device")}


def _interface_rank(info: dict) -> int:
    hwid = info.get("hwid", "").upper()
    return 0 if any(marker in hwid for marker in AT_INTERFACE_MARKERS) else 1


def _serial_components(serial_module: Any, list_ports: Any) -> tuple[Any, Any]:
    if serial_module is None:
        try:
            import serial  # type: ignore[import-not-found]

            from serial.tools import list_ports as serial_list_ports  # type: ignore[import-not-found]
        except Exception:
            return None, None
        return serial, serial_list_ports
    if list_ports is None:
        tools = getattr(serial_module, "tools", None)
        list_ports = getattr(tools, "list_ports", None)
    if list_ports is None or not hasattr(list_ports, "comports"):
        return serial_module, None
    return serial_module, list_ports


def _import_serial() -> Any:
    try:
        import serial  # type: ignore[import-not-found]
    except Exception as exc:
        raise RuntimeError("未安装 pyserial，无法打开 AT 串口") from exc
    return serial


def _has_terminator(data: bytes) -> bool:
    return any(line.strip().upper() in _AT_TERMINATORS for line in _LINE_SPLIT_RE.split(data))


def _reply_has_ok(text: str) -> bool:
    return any(
        line.strip().upper() == "OK" for line in re.split(r"[\r\n]+", text)
    )


def _peak(dl_kbps: Any, ul_kbps: Any) -> float | None:
    values = [_number(value) for value in (dl_kbps, ul_kbps)]
    numbers = [value for value in values if value is not None]
    if not numbers:
        return None
    return max(numbers)


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
