"""Loopback-only local HTTP server for the PC UI and the local API.

Security model (design §9.3):

* the server binds ``127.0.0.1`` only, on a random port per launch;
* every launch generates a fresh ``X-Local-Token`` that all ``/api/*`` calls
  must send; static files are token-free but still need a loopback ``Host``;
* ``Host`` and ``Origin`` are validated against the loopback origin to stop
  DNS-rebinding and cross-site requests;
* responses carry a strict CSP, ``X-Frame-Options: DENY``,
  ``Referrer-Policy: no-referrer``, ``Cache-Control: no-store`` and
  ``X-Content-Type-Options: nosniff``.

The server never contacts a device on its own: ``/api/overview`` only reads the
in-process cache. Device operations are serialized and always re-validate the
configured device base before a :class:`~asr1803_diag.device.DeviceClient` is
created, so a public host can never receive device credentials.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import socket
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from . import __version__
from .config import Config, save_config, validate_device_base, validate_target
from .device import DeviceClient, DeviceError
from .driver import DriverError, DriverManager
from .log import LOGGER_NAME
from .parsers import parse_status, status_metrics
from .selfcheck import run_selfcheck
from .update import UpdateError, UpdateManager

BIND_HOST = "127.0.0.1"
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RULES_PATH = REPO_ROOT / "shared" / "rules.json"
WEB_DIR = Path(__file__).resolve().parents[1] / "web"

SETTINGS_FIELDS = (
    "device_base",
    "com_port",
    "connectivity_enabled",
    "connectivity_target",
    "pcc_enabled",
)
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/favicon.ico": ("favicon.ico", "image/x-icon"),
}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}
MAX_BODY_BYTES = 64 * 1024

_LOG = logging.getLogger(LOGGER_NAME)


def probe_device_network(device_base: str, target: str, timeout_ms: int) -> dict:
    """Probe ``target`` from the PC address that routes to the device.

    A UDP ``connect`` to the device host (no packet is sent) reveals the local
    source address Windows would use for that route; the TCP probe is then
    *bound* to that address so the OS cannot silently fall back to the default
    route and measure the PC's own internet connection instead of the device's
    (design §7.2 item 11). The device may be directly attached or reached
    through a router: in both cases the bound address is simply the local
    address of the route to the configured device address. Never raises: every
    failure becomes ``ok=False`` with a Chinese reason.
    """
    started = time.monotonic()
    result = {"ok": False, "ms": 0, "reason": ""}

    def finish(reason: str) -> dict:
        result["ms"] = int(round((time.monotonic() - started) * 1000))
        result["reason"] = reason
        return result

    try:
        device_parts = urlsplit(device_base)
        device_host = device_parts.hostname
        device_port = device_parts.port or 80
    except Exception:
        return finish("设备地址无效")
    if not device_host:
        return finish("设备地址无效")

    try:
        target_host, target_port = _split_probe_target(target)
    except Exception:
        return finish("探测目标无效")
    # An IPv6 target cannot be reached from an IPv4 source address, so refusing
    # it is safer than letting the OS fall back to the default route.
    if ":" in target_host:
        return finish("仅支持 IPv4 探测目标")

    local_ip = _local_address_for(device_host, device_port)
    if not local_ip:
        return finish("无法确定设备网卡地址")
    if ":" in local_ip:
        return finish("设备网卡不是 IPv4 地址")

    timeout = max(timeout_ms, 1) / 1000.0
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.bind((local_ip, 0))
            sock.connect((target_host, target_port))
    except (socket.timeout, TimeoutError):
        return finish("超时")
    except ConnectionRefusedError:
        return finish("连接被拒绝")
    except OSError:
        return finish("网络不可达")
    except Exception:
        return finish("探测失败")
    result["ok"] = True
    return finish("")


def _local_address_for(host: str, port: int) -> str | None:
    """Return the local IPv4 address used for ``host:port`` (no traffic)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((host, port))
            return sock.getsockname()[0]
    except OSError:
        return None


def _split_probe_target(target: str) -> tuple[str, int]:
    host, sep, port_text = target.rpartition(":")
    if not sep or not host or not port_text:
        raise ValueError("探测目标必须形如 host:port")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host, int(port_text)


class LocalServer:
    """Run the local API on ``127.0.0.1`` with a per-launch bearer token."""

    def __init__(
        self,
        config: Config,
        pcc=None,
        device_factory: Callable[[], Any] | None = None,
        *,
        rules_path: Path | str | None = None,
        config_path: Path | str | None = None,
        driver: DriverManager | None = None,
        update_checker: Callable[[], dict] | None = None,
        update_manager: UpdateManager | None = None,
    ) -> None:
        self.config = config
        self.pcc = pcc
        self.driver = driver if driver is not None else DriverManager()
        if update_manager is not None:
            self.update = update_manager
        elif update_checker is not None:
            self.update = UpdateManager(check_fn=update_checker)
        else:
            self.update = UpdateManager()
        self.token = secrets.token_urlsafe(24)
        self._device_factory = device_factory or (
            lambda: DeviceClient(self.config.device_base)
        )
        self._rules = json.loads(
            Path(rules_path or DEFAULT_RULES_PATH).read_text(encoding="utf-8")
        )
        self._config_path = Path(config_path) if config_path is not None else None
        self._lock = threading.Lock()
        self._device_generation = 0
        self._device_summary: dict | None = None
        self._last_selfcheck: dict | None = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._base_url = ""

    # -- lifecycle -----------------------------------------------------
    def start(self) -> tuple[str, str]:
        if self._server is None:
            server = ThreadingHTTPServer((BIND_HOST, 0), _Handler)
            server.app = self  # type: ignore[attr-defined]
            server.daemon_threads = True
            self._server = server
            self._base_url = f"http://{BIND_HOST}:{server.server_address[1]}"
            self._thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.05},
                daemon=True,
            )
            self._thread.start()
        return self._base_url, self.token

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=5)

    # -- cached state --------------------------------------------------
    @property
    def last_selfcheck(self) -> dict | None:
        return self._last_selfcheck

    @property
    def device_summary(self) -> dict | None:
        return self._device_summary

    def overview(self) -> dict:
        # Deliberately lock-free: the cache fields are swapped atomically and
        # the device lock is held for the whole (slow) device operation. Taking
        # it here would make overview wait for a running self-check.
        return {
            "schema": 1,
            "version": __version__,
            "device": self._device_summary,
            "selfcheck": self._last_selfcheck,
            "pcc": self._pcc_state(),
            "settings_summary": self.settings_summary(),
        }

    def _pcc_state(self) -> dict | None:
        """Return the monitor state, or ``None`` if the monitor fails.

        A broken monitor must never turn the cache-only overview into a 500.
        """
        if self.pcc is None:
            return None
        try:
            return self.pcc.state()
        except Exception:  # noqa: BLE001 - isolate the monitor from the UI
            _LOG.exception("读取 PCC 状态失败")
            return None

    def settings_summary(self) -> dict:
        values = asdict(self.config)
        return {name: values[name] for name in SETTINGS_FIELDS}

    # -- device actions -------------------------------------------------
    def refresh_device(self) -> dict:
        """Read ``status1`` once and refresh the cached device overview.

        When USB access is available (a PCC monitor is configured), one
        PCC/QCI serial read is performed as part of the same refresh and its
        values are attached under ``pcc`` so the device card can show them.
        """
        with self._lock:
            generation = self._device_generation
            device = self._make_device()
            try:
                summary = status_metrics(parse_status(device.fetch_status_xml()))
            finally:
                _close_device(device)
        pcc_summary = self._pcc_refresh_summary()
        if pcc_summary is not None:
            summary["pcc"] = pcc_summary
        with self._lock:
            # PCC polling runs outside the device lock. A settings change
            # during that interval invalidates the whole refresh.
            if generation != self._device_generation:
                raise DeviceError("设备地址已更改，请重新刷新。")
            self._device_summary = summary
        return summary

    def _pcc_refresh_summary(self) -> dict | None:
        """Read PCC/QCI once for the device card; ``None`` when unavailable."""
        monitor = self.pcc
        poll = getattr(monitor, "poll_once", None)
        if not callable(poll):
            return None
        try:
            state = poll()
        except Exception:  # noqa: BLE001 - serial trouble must not break refresh
            _LOG.exception("刷新设备时读取 PCC/QCI 失败")
            return None
        if not isinstance(state, dict) or not state.get("ok"):
            return None
        latest = state.get("latest")
        if not isinstance(latest, dict) or not latest:
            return None
        return {
            "ok": True,
            "port": state.get("port") or "",
            "cid": latest.get("cid"),
            "qci": latest.get("qci"),
            "requested_qci": latest.get("requested_qci"),
            "dl_kbps": latest.get("dl_kbps"),
            "ul_kbps": latest.get("ul_kbps"),
            "tier": latest.get("tier") or "",
            "raw": latest.get("raw") or "",
        }

    def run_selfcheck_now(self) -> dict:
        """Run the self-check synchronously and cache its result.

        When connectivity probing is enabled, the probe is bound to the PC's
        address on the device interface (see :func:`probe_device_network`).
        """
        with self._lock:
            device = self._make_device()
            probe = self._connectivity_probe()
            try:
                result = run_selfcheck(device, self._rules, probe)
            finally:
                _close_device(device)
            self._last_selfcheck = result
            return result

    def _connectivity_probe(self) -> Callable[[], dict] | None:
        if not self.config.connectivity_enabled:
            return None
        device_base = self.config.device_base
        target = self.config.connectivity_target
        timeout_ms = int(
            self._rules.get("connectivity", {}).get("timeout_ms", 4000)
        )
        return lambda: probe_device_network(device_base, target, timeout_ms)

    def update_settings(self, payload: dict) -> dict:
        unknown = set(payload) - set(SETTINGS_FIELDS)
        if unknown:
            raise ValueError("不支持的设置项：" + "、".join(sorted(unknown)))
        values = asdict(self.config)
        values.update(payload)
        values["device_base"] = validate_device_base(values["device_base"])
        values["connectivity_target"] = validate_target(
            values["connectivity_target"]
        )
        if not isinstance(values["com_port"], str):
            raise ValueError("COM 口必须是字符串")
        if not isinstance(values["connectivity_enabled"], bool):
            raise ValueError("连通性开关必须是布尔值")
        if not isinstance(values["pcc_enabled"], bool):
            raise ValueError("PCC 开关必须是布尔值")
        updated = Config(**values)
        # Apply the settings and drop per-device caches under the device lock,
        # so a refresh/self-check racing this change cannot leave the previous
        # device's data displayed as current afterwards.
        with self._lock:
            base_changed = updated.device_base != self.config.device_base
            save_config(updated, self._config_path)
            for name, value in asdict(updated).items():
                setattr(self.config, name, value)
            if base_changed:
                self._device_generation += 1
                self._device_summary = None
                self._last_selfcheck = None
        return self.settings_summary()

    # -- PCC forwarding -------------------------------------------------
    def pcc_refresh(self) -> None:
        """Ask the monitor to read once (it does the I/O on its own thread)."""
        if self.pcc is not None:
            self.pcc.refresh()

    def pcc_set_visible(self, visible: bool) -> None:
        if self.pcc is not None:
            self.pcc.set_visible(visible)

    # -- USB driver -----------------------------------------------------
    def driver_status(self) -> dict:
        return self.driver.status()

    def driver_install(self) -> dict:
        return self.driver.install()

    # -- software update -------------------------------------------------
    def check_update(self) -> dict:
        return self.update.check()

    def download_update(self) -> dict:
        return self.update.download()

    def update_progress(self) -> dict:
        return self.update.progress()

    def apply_update(self) -> dict:
        return self.update.apply()

    # -- request security ----------------------------------------------
    def token_ok(self, token: str | None) -> bool:
        return hmac.compare_digest(
            (token or "").encode("utf-8"), self.token.encode("utf-8")
        )

    def host_ok(self, host: str | None, origin: str | None) -> bool:
        if self._server is None:
            return False
        port = self._server.server_address[1]
        allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if (host or "").strip().lower() not in allowed_hosts:
            return False
        if origin is None:
            return True
        allowed_origins = {f"http://{name}" for name in allowed_hosts}
        return origin.strip().lower().rstrip("/") in allowed_origins

    # -- helpers -------------------------------------------------------
    def _make_device(self) -> Any:
        validate_device_base(self.config.device_base)
        return self._device_factory()


def _close_device(device: Any) -> None:
    close = getattr(device, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # cleanup must not mask the result
            pass


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "asr1803-diag"
    sys_version = ""

    @property
    def app(self) -> LocalServer:
        return self.server.app  # type: ignore[attr-defined]

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        self._guard("GET")

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        self._guard("POST")

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _guard(self, method: str) -> None:
        try:
            self._dispatch(method)
        except Exception:  # noqa: BLE001 - last-resort guard for the UI
            _LOG.exception("本地服务请求处理失败")
            try:
                self._json(500, {"error": "内部错误"})
            except Exception:  # noqa: BLE001 - connection already gone
                pass

    # -- routing -------------------------------------------------------
    def _dispatch(self, method: str) -> None:
        app = self.app
        if not app.host_ok(self.headers.get("Host"), self.headers.get("Origin")):
            self._json(403, {"error": "请求来源无效"})
            return
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            if not app.token_ok(self.headers.get("X-Local-Token")):
                self._json(401, {"error": "缺少或无效的本地令牌"})
                return
            self._handle_api(method, path)
        elif method != "GET":
            self._json(405, {"error": "方法不允许"})
        else:
            self._handle_static(path)

    def _handle_api(self, method: str, path: str) -> None:
        app = self.app
        if path == "/api/health":
            if method != "GET":
                return self._method_not_allowed()
            return self._json(200, {"ok": True})
        if path == "/api/overview":
            if method != "GET":
                return self._method_not_allowed()
            return self._json(200, app.overview())
        if path == "/api/device/refresh":
            if method != "POST":
                return self._method_not_allowed()
            try:
                summary = app.refresh_device()
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            except DeviceError as exc:
                return self._json(502, {"error": str(exc)})
            return self._json(200, {"device": summary})
        if path == "/api/selfcheck":
            if method != "POST":
                return self._method_not_allowed()
            try:
                result = app.run_selfcheck_now()
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            except DeviceError as exc:
                return self._json(502, {"error": str(exc)})
            return self._json(200, result)
        if path == "/api/settings":
            return self._handle_settings(method)
        if path == "/api/export":
            if method != "GET":
                return self._method_not_allowed()
            return self._handle_export()
        if path == "/api/driver/status":
            if method != "GET":
                return self._method_not_allowed()
            return self._json(200, app.driver_status())
        if path == "/api/driver/install":
            return self._handle_driver_install(method)
        if path == "/api/update/check":
            if method != "GET":
                return self._method_not_allowed()
            return self._json(200, app.check_update())
        if path == "/api/update/progress":
            if method != "GET":
                return self._method_not_allowed()
            return self._json(200, app.update_progress())
        if path == "/api/update/download":
            return self._handle_update_action(
                method, app.download_update, require_confirm=False
            )
        if path == "/api/update/apply":
            return self._handle_update_action(
                method, app.apply_update, require_confirm=True
            )
        if path in ("/api/pcc/refresh", "/api/pcc/visible"):
            if app.pcc is None:
                return self._json(404, {"error": "未找到该接口"})
            return self._handle_pcc(method, path)
        return self._json(404, {"error": "未找到该接口"})

    def _handle_settings(self, method: str) -> None:
        app = self.app
        if method == "GET":
            return self._json(200, app.settings_summary())
        if method != "POST":
            return self._method_not_allowed()
        try:
            payload = self._read_json()
            summary = app.update_settings(payload)
        except ValueError as exc:
            return self._json(400, {"error": str(exc)})
        return self._json(200, summary)

    def _handle_update_action(
        self, method: str, action: Callable[[], dict], *, require_confirm: bool
    ) -> None:
        if method != "POST":
            return self._method_not_allowed()
        try:
            payload = self._read_json()
        except ValueError as exc:
            return self._json(400, {"ok": False, "error": str(exc)})
        if require_confirm and payload.get("confirm") is not True:
            return self._json(
                400,
                {
                    "ok": False,
                    "error": "应用更新需要确认后才能执行",
                    "need_confirm": True,
                },
            )
        try:
            result = action()
        except UpdateError as exc:
            return self._json(409, {"ok": False, "error": str(exc)})
        return self._json(200, result)

    def _handle_driver_install(self, method: str) -> None:
        if method != "POST":
            return self._method_not_allowed()
        try:
            payload = self._read_json()
        except ValueError as exc:
            return self._json(400, {"ok": False, "error": str(exc)})
        # Elevated driver installation needs an explicit confirmation flag so a
        # stray script or accidental request cannot trigger the UAC prompt.
        if payload.get("confirm") is not True:
            return self._json(
                400,
                {
                    "ok": False,
                    "error": "驱动安装需要确认后才能执行",
                    "need_confirm": True,
                },
            )
        try:
            result = self.app.driver_install()
        except DriverError as exc:
            return self._json(
                exc.status_code,
                {"ok": False, "status": exc.kind, "error": str(exc)},
            )
        return self._json(200, result)

    def _handle_export(self) -> None:
        result = self.app.last_selfcheck
        if result is None:
            return self._json(404, {"error": "尚无自检结果"})
        body = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
        self._send(
            200,
            body,
            "application/json; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="selfcheck.json"'},
        )

    def _handle_pcc(self, method: str, path: str) -> None:
        app = self.app
        if method != "POST":
            return self._method_not_allowed()
        try:
            if path == "/api/pcc/visible":
                payload = self._read_json()
                visible = payload.get("visible")
                if not isinstance(visible, bool):
                    raise ValueError("visible 必须是布尔值")
                app.pcc_set_visible(visible)
            else:
                app.pcc_refresh()
        except ValueError as exc:
            return self._json(400, {"error": str(exc)})
        return self._json(200, {"pcc": app._pcc_state()})

    def _handle_static(self, path: str) -> None:
        entry = STATIC_FILES.get(path)
        if entry is None:
            return self._json(404, {"error": "未找到"})
        name, content_type = entry
        try:
            body = (WEB_DIR / name).read_bytes()
        except OSError:
            return self._json(404, {"error": "未找到"})
        self._send(200, body, content_type)

    # -- request/response helpers --------------------------------------
    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise ValueError("请求长度无效") from exc
        if length <= 0 or length > MAX_BODY_BYTES:
            raise ValueError("请求体为空或过大")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("请求体不是合法 JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return payload

    def _method_not_allowed(self) -> None:
        self._json(405, {"error": "方法不允许"})

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.close_connection = True
        if body:
            try:
                self.wfile.write(body)
            except OSError:
                pass
