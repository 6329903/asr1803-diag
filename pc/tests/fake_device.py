"""Test-only fake of the device's local HTTP API.

This module lives under ``pc/tests`` and is never imported by product code or
packaged. It implements the vendor's non-standard Digest challenge/login so
that :class:`asr1803_diag.device.DeviceClient` is exercised against real HTTP
instead of mocks.
"""

from __future__ import annotations

import hashlib
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
STATUS_XML = (ROOT / "shared" / "fixtures" / "status1_lv01_ok.xml").read_text(
    encoding="utf-8"
)
STATUS_RGW_XML = (ROOT / "shared" / "fixtures" / "status1_rgw_ok.xml").read_text(
    encoding="utf-8"
)
# Inner status lines returned as the body of HTTP 200 login responses by the
# LV01 / MF801TC (Mongoose) firmware.
LOGIN_OK_BODY = (
    "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nServer: Mongoose/3.0\r\n\r\n"
)
LOGIN_FAIL_BODY = (
    "HTTP/1.1 500 OK\r\nContent-Type: text/html\r\nServer: Mongoose/3.0\r\n\r\n"
)
PSM_TEXT = (ROOT / "shared" / "fixtures" / "mifi_device_lv01_ok.cfg").read_text(
    encoding="utf-8"
)
# The real device declares a large length and then truncates the body.
PSM_DECLARED_LENGTH = 65536

CHALLENGE = 'Digest realm="mifi", nonce="abc", qop="auth"'
DIGEST_URI = "/cgi/xml_action.cgi"

_AUTH_PARAM_RE = re.compile(r'([A-Za-z0-9_-]+)\s*=\s*(?:"([^"]*)"|([^,\s]+))')


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8"), usedforsecurity=False).hexdigest()


def _auth_params(header: str) -> dict[str, str]:
    scheme, _, rest = header.strip().partition(" ")
    if scheme.lower() != "digest":
        return {}
    params = {}
    for match in _AUTH_PARAM_RE.finditer(rest):
        value = match.group(2) if match.group(2) is not None else match.group(3)
        params[match.group(1).lower()] = value
    return params


class FakeDevice:
    """Threaded local HTTP server that mimics the vendor device API."""

    def __init__(self) -> None:
        self.user = "sysadmin"
        self.password = "sysadmin"
        self.realm = "mifi"
        self.nonce = "abc"
        self.qop = "auth"

        # Behaviour switches used by tests.
        self.status_without_auth = 401
        self.invalidate_next_status = False
        self.invalidate_next_psm = False
        self.redirect_status = False
        self.next_status_response: tuple[int, bytes, dict[str, str]] | None = None
        self.always_invalid_status = False
        self.login_html = False
        # When true, the login query ``response`` must be the protected.cgi
        # digest with nc=00000001 (the "ASR 管理后台" firmware shape).
        self.login_requires_query_protected = False
        # When true, emulate the LV01 / MF801TC (Mongoose) firmware shapes:
        # 200 + Digest challenge on /login.cgi, unauth status1 returning
        # 200 <login_status>UNAUTHORIZED</login_status>, and login results
        # carried as "HTTP/1.1 200 OK" / "HTTP/1.1 500 OK" bodies.
        self.real_device_shapes = False
        # PSM modes: "ok" (truncated success) or one of the session-invalid
        # shapes, plus "garbage" for a raw non-HTTP body. ``next_psm_mode`` is
        # consumed once; ``psm_mode`` persists.
        self.psm_mode = "ok"
        self.next_psm_mode = ""

        # Observations used by tests.
        self.login_count = 0
        self.status_count = 0
        self.psm_count = 0
        self.challenge_count = 0
        self.unauth_status_count = 0
        self.evil_count = 0
        self.last_login_query = ""
        self.last_login_auth = ""
        self.last_status_auth = ""
        self.last_status_query = ""
        self.last_psm_auth = ""
        self.status_auths: list[str] = []

        self.base_url = ""
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # -- lifecycle -----------------------------------------------------
    def start(self) -> "FakeDevice":
        device = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:  # noqa: N802 - http.server API
                device._handle(self)

            def do_POST(self) -> None:  # noqa: N802 - http.server API
                device._handle(self)

            def log_message(self, format: str, *args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self._thread.start()
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    # -- routing -------------------------------------------------------
    def _handle(self, handler: BaseHTTPRequestHandler) -> None:
        parts = urlsplit(handler.path)
        if parts.path == "/login.cgi":
            self._login(handler, parts.query)
        elif parts.path == "/xml_action.cgi":
            self._status(handler)
        elif parts.path == "/upload/Mifi_device.cfg" and handler.command == "POST":
            self._psm(handler)
        elif parts.path == "/evil":
            with self._lock:
                self.evil_count += 1
            self._respond(
                handler,
                200,
                b"<html><body>this is not the device</body></html>",
                "text/html",
            )
        else:
            self._respond(handler, 404, b"<html><body>not found</body></html>", "text/html")

    def _login(self, handler: BaseHTTPRequestHandler, query: str) -> None:
        if self.login_html:
            with self._lock:
                self.challenge_count += 1
            self._respond(
                handler,
                200,
                b"<html><body>router admin</body></html>",
                "text/html",
            )
            return

        action = parse_qs(query).get("Action", [""])[0]
        if action != "Digest":
            with self._lock:
                self.challenge_count += 1
            challenge_status = 200 if self.real_device_shapes else 401
            self._respond(
                handler,
                challenge_status,
                b"",
                "text/plain",
                {"WWW-Authenticate": CHALLENGE},
            )
            return

        auth = handler.headers.get("Authorization", "")
        with self._lock:
            self.login_count += 1
            self.last_login_query = query
            self.last_login_auth = auth
        ok = self._login_digest_ok(auth) and self._login_query_ok(query)
        if self.real_device_shapes:
            body = LOGIN_OK_BODY if ok else LOGIN_FAIL_BODY
            self._respond(handler, 200, body.encode("utf-8"), "text/html")
            return
        if not ok:
            self._respond(
                handler,
                401,
                b"",
                "text/plain",
                {"WWW-Authenticate": CHALLENGE},
            )
            return
        self._respond(handler, 200, b"OK", "text/plain")

    def _login_query_ok(self, query: str) -> bool:
        if not self.login_requires_query_protected:
            return True
        params = parse_qs(query)
        response = (params.get("response") or [""])[0]
        cnonce = (params.get("cnonce") or [""])[0]
        qop = (params.get("qop") or [""])[0]
        ha1 = _md5(f"{self.user}:{self.realm}:{self.password}")
        ha2 = _md5("GET:/cgi/protected.cgi")
        expected = _md5(f"{ha1}:{self.nonce}:00000001:{cnonce}:{qop}:{ha2}")
        return response == expected

    def _login_digest_ok(self, auth: str) -> bool:
        params = _auth_params(auth)
        required = (
            "username",
            "realm",
            "nonce",
            "uri",
            "response",
            "qop",
            "nc",
            "cnonce",
        )
        if any(key not in params for key in required):
            return False
        if (
            params["username"] != self.user
            or params["realm"] != self.realm
            or params["nonce"] != self.nonce
            or params["uri"] != DIGEST_URI
            or params["qop"] != self.qop
        ):
            return False
        ha1 = _md5(f"{self.user}:{self.realm}:{self.password}")
        ha2 = _md5(f"GET:{DIGEST_URI}")
        expected = _md5(
            f"{ha1}:{params['nonce']}:{params['nc']}:"
            f"{params['cnonce']}:{params['qop']}:{ha2}"
        )
        return params["response"] == expected

    def _status(self, handler: BaseHTTPRequestHandler) -> None:
        auth = handler.headers.get("Authorization", "")
        with self._lock:
            self.status_count += 1
            self.last_status_auth = auth
            self.last_status_query = urlsplit(handler.path).query
            if auth:
                self.status_auths.append(auth)
            else:
                self.unauth_status_count += 1
            if not auth:
                status = self.status_without_auth
            else:
                status = None
        if status is not None:
            if self.real_device_shapes and status == 200:
                self._respond(
                    handler,
                    200,
                    b"<RGW><login_status>UNAUTHORIZED</login_status></RGW>",
                    "text/xml",
                )
                return
            html = status in (200, 404)
            body = b"<html><body>not the device</body></html>" if html else b""
            self._respond(
                handler,
                status,
                body,
                "text/html" if html else "text/plain",
            )
            return

        with self._lock:
            override = self.next_status_response
            self.next_status_response = None
            always_invalid = self.always_invalid_status
            invalidate = self.invalidate_next_status
            if invalidate:
                self.invalidate_next_status = False
            redirect = self.redirect_status
        if override is not None:
            override_status, override_body, override_headers = override
            self._respond(
                handler, override_status, override_body, "text/plain", override_headers
            )
        elif always_invalid:
            self._respond(
                handler, 200, b"<login_status>TIMEOUT</login_status>", "text/xml"
            )
        elif invalidate:
            self._respond(
                handler, 200, b"<login_status>TIMEOUT</login_status>", "text/xml"
            )
        elif redirect:
            self._respond(handler, 302, b"", "text/plain", {"Location": "/evil"})
        else:
            body = STATUS_RGW_XML if self.real_device_shapes else STATUS_XML
            self._respond(handler, 200, body.encode("utf-8"), "text/xml")

    def _psm(self, handler: BaseHTTPRequestHandler) -> None:
        length = int(handler.headers.get("Content-Length") or 0)
        if length:
            handler.rfile.read(length)
        auth = handler.headers.get("Authorization", "")
        with self._lock:
            self.psm_count += 1
            self.last_psm_auth = auth
            invalidate = self.invalidate_next_psm
            if invalidate:
                self.invalidate_next_psm = False
        if not auth:
            self._respond(
                handler,
                401,
                b"",
                "text/plain",
                {"WWW-Authenticate": CHALLENGE},
            )
            return
        if invalidate:
            self._respond(
                handler, 200, b"<login_status>TIMEOUT</login_status>", "text/xml"
            )
            return
        with self._lock:
            mode = self.next_psm_mode
            self.next_psm_mode = ""
            if not mode:
                mode = self.psm_mode
        if mode and mode != "ok":
            self._psm_mode_response(handler, mode)
            return
        # Declare the full PSM length, then send only a fragment and close:
        # this mimics the device RST that truncates the export.
        handler.send_response(200)
        handler.send_header("Content-Type", "text/plain")
        handler.send_header("Content-Length", str(PSM_DECLARED_LENGTH))
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.wfile.write(PSM_TEXT.encode("utf-8"))
        handler.wfile.flush()
        handler.close_connection = True

    def _psm_mode_response(self, handler: BaseHTTPRequestHandler, mode: str) -> None:
        """Reply with one of the §6.3 session-invalid shapes, or raw garbage."""
        if mode == "garbage":
            handler.wfile.write(b"PARTIAL\r\n")
            handler.wfile.flush()
            handler.close_connection = True
            return
        if mode == "invalid-401":
            self._respond(
                handler, 401, b"", "text/plain", {"WWW-Authenticate": CHALLENGE}
            )
            return
        if mode == "invalid-403":
            self._respond(handler, 403, b"", "text/plain")
            return
        if mode == "empty-www":
            self._respond(
                handler, 200, b"", "text/plain", {"WWW-Authenticate": CHALLENGE}
            )
            return
        if mode == "psm-check":
            self._respond(handler, 200, b"<psm_check>1</psm_check>", "text/xml")
            return
        if mode == "html":
            self._respond(
                handler, 200, b"<html><body>login</body></html>", "text/html"
            )
            return
        raise AssertionError(f"unknown PSM mode: {mode}")

    # -- helpers -------------------------------------------------------
    def _respond(
        self,
        handler: BaseHTTPRequestHandler,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Connection", "close")
        for name, value in (extra_headers or {}).items():
            handler.send_header(name, value)
        handler.end_headers()
        if body:
            handler.wfile.write(body)
        handler.close_connection = True
