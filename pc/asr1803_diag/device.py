"""Read-only HTTP client for the device's local web API.

The device does **not** use RFC 2617 Digest: the response hash is computed for
``/cgi/xml_action.cgi`` and the login is a separate ``GET /login.cgi`` with a
``temp=asr`` query parameter. The exact wire format is documented in
``docs/device-api.md``.

Hardening (design §6.6):

* the session ignores proxy environment variables (``trust_env = False``);
* redirects are never followed;
* only the configured private/loopback device base is contacted.

The device keeps a single login session, so login and request handling are
serialized process-wide and the challenge/``nc`` state is shared between
client instances.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

import requests

from .config import validate_device_base

LOGIN_PATH = "/login.cgi"
STATUS_PATH = "/xml_action.cgi?method=get&module=duster&file=status1"
ACTION_PATH = "/xml_action.cgi"
PSM_PATH = "/upload/Mifi_device.cfg"
# Only fixed, code-supplied read-only file names may reach the action path.
_FILE_NAME_RE = re.compile(r"[A-Za-z0-9_]+")
_PSM_BODY = b"filename=config_save&format=xml&content="
_PSM_MAX_BYTES = 1024 * 1024
_PSM_READ_TIMEOUT = 5.0
# The vendor digest always covers this URI, even for /login.cgi and
# /xml_action.cgi. Do not "fix" it to the real request path.
DIGEST_URI = "/cgi/xml_action.cgi"
# Some "ASR 管理后台" firmware validates the login query ``response`` against
# this URI with nc=00000001 instead of the Authorization header. Used only as
# a one-shot fallback when the verified login shape is rejected.
PROTECTED_DIGEST_URI = "/cgi/protected.cgi"

_CHALLENGE_TTL_SECONDS = 300.0
_SESSION_INVALID_STATUS = {"TIMEOUT", "KICKOFF", "UNAUTHORIZED", "0"}
_LOGIN_STATUS_RE = re.compile(
    r"<login_status>\s*([^<]*?)\s*</login_status>", re.IGNORECASE
)
# Some firmware (Mongoose-based) answers /login.cgi with HTTP 200 and puts the
# real status line into the body, e.g. "HTTP/1.1 200 OK" or "HTTP/1.1 500 OK".
_LOGIN_INNER_STATUS_RE = re.compile(r"HTTP/\d(?:\.\d)?\s+(\d{3})")
_AUTH_PARAM_RE = re.compile(r'([A-Za-z0-9_-]+)\s*=\s*(?:"([^"]*)"|([^,\s]+))')

# Process-wide state: the device only keeps one session, and every extra login
# kicks the other client (e.g. the phone app).
_LOCK = threading.RLock()
_CHALLENGES: dict[tuple[str, str], "_Challenge"] = {}


class DeviceError(Exception):
    """Base class for device communication failures."""


class DeviceUnreachable(DeviceError):
    """The device could not be reached (connection refused, timeout)."""


class DeviceAuthError(DeviceError):
    """The device rejected the login or repeatedly invalidated the session."""


class NotADevice(DeviceError):
    """The host does not look like a supported portable WiFi device."""


@dataclass
class _Challenge:
    realm: str
    nonce: str
    qop: str
    cnonce: str = field(default_factory=lambda: secrets.token_hex(8))
    nc: int = 0
    created: float = field(default_factory=time.monotonic)


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8"), usedforsecurity=False).hexdigest()


def _parse_challenge(header: str) -> _Challenge | None:
    scheme, sep, rest = header.strip().partition(" ")
    if not sep or scheme.lower() != "digest":
        return None
    params: dict[str, str] = {}
    for match in _AUTH_PARAM_RE.finditer(rest):
        value = match.group(2) if match.group(2) is not None else match.group(3)
        params[match.group(1).lower()] = value
    realm = params.get("realm")
    nonce = params.get("nonce")
    if not realm or not nonce:
        return None
    options = [item.strip() for item in params.get("qop", "auth").split(",") if item.strip()]
    if "auth" in options or not options:
        qop = "auth"
    else:
        qop = options[0]
    return _Challenge(realm=realm, nonce=nonce, qop=qop)


def _decode_response(response: requests.Response) -> str:
    """Decode XML bodies as UTF-8 unless the device declared a charset."""
    content_type = response.headers.get("Content-Type", "").lower()
    if "charset=" in content_type:
        return response.text
    return response.content.decode("utf-8", errors="replace")


def _is_redirect(response: requests.Response) -> bool:
    return 300 <= response.status_code < 400


def _redirect_error(status: int) -> DeviceError:
    return DeviceError(f"设备返回了重定向（HTTP {status}），已拒绝跟随")


def _is_session_invalid(status: int, www_authenticate: str | None, text: str) -> bool:
    """The one §6.1 session-invalid rule, shared by both transports.

    ``requests`` responses and the raw-socket PSM exchange differ only in how
    the status/headers/body are obtained; the predicate itself must not drift
    between them (Android reproduces these exact rules).
    """
    if status in (401, 403):
        return True
    if status == 200 and www_authenticate and not text.strip():
        return True
    match = _LOGIN_STATUS_RE.search(text)
    if match and match.group(1).upper() in _SESSION_INVALID_STATUS:
        return True
    lowered = text.lower()
    return "<psm_check" in lowered or "<html" in lowered


def _login_inner_status(text: str) -> int | None:
    match = _LOGIN_INNER_STATUS_RE.search(text or "")
    return int(match.group(1)) if match else None


# Mongoose-based firmware reports wrong credentials as HTTP 500 (outer and/or
# inner status line), so 500 participates in the login-rejected check.
_LOGIN_REJECT_STATUS = (401, 403, 500)


def _login_rejected(response: requests.Response) -> bool:
    """True when the login response reports rejected credentials."""
    if response.status_code in _LOGIN_REJECT_STATUS:
        return True
    if 200 <= response.status_code < 300:
        return (
            _login_inner_status(_decode_response(response))
            in _LOGIN_REJECT_STATUS
        )
    return False


def _is_unauth_rejection(
    status: int, www_authenticate: str | None, text: str
) -> bool:
    """Unauthenticated status1 rejection shapes.

    Accepted: 401/403; 200 with an empty body and a ``WWW-Authenticate``
    header; 200 with ``<login_status>`` TIMEOUT/KICKOFF/UNAUTHORIZED/0. The
    LV01 / MF801TC firmware uses the last two forms. An HTML page (typical
    home router) has no ``login_status`` marker and is not accepted.
    """
    if status in (401, 403):
        return True
    if status != 200:
        return False
    if www_authenticate and not (text or "").strip():
        return True
    match = _LOGIN_STATUS_RE.search(text or "")
    return bool(match and match.group(1).upper() in _SESSION_INVALID_STATUS)


def _parse_http_response(data: bytes) -> tuple[int, dict[str, str], str]:
    """Split a raw HTTP response; an incomplete header block is a device error."""
    header_blob, sep, body = data.partition(b"\r\n\r\n")
    if not sep:
        raise DeviceError("设备返回的 PSM 响应不完整")
    lines = header_blob.decode("iso-8859-1", errors="replace").split("\r\n")
    status_match = re.match(r"HTTP/\d(?:\.\d)?\s+(\d{3})", lines[0].strip())
    status = int(status_match.group(1)) if status_match else 0
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        if name.strip():
            headers[name.strip().lower()] = value.strip()
    return status, headers, body.decode("utf-8", errors="replace")


def _reset_state() -> None:
    """Clear the process-wide challenge cache."""
    with _LOCK:
        _CHALLENGES.clear()


class DeviceClient:
    """Read-only client for the device web API."""

    def __init__(
        self,
        base: str = "http://192.168.1.1",
        user: str = "sysadmin",
        password: str = "sysadmin",
        timeout: float = 6.0,
    ) -> None:
        try:
            self.base = validate_device_base(base)
        except ValueError as exc:
            raise DeviceError(f"设备地址无效：{base}") from exc
        self.user = user
        self.password = password
        self.timeout = timeout
        self._session = requests.Session()
        self._session.trust_env = False
        self._session.headers["Connection"] = "close"

    # -- public API ----------------------------------------------------
    def fingerprint(self) -> bool:
        """Return True only if the host looks like a supported device.

        No credentials are sent and no login is attempted: the check is a
        Digest challenge on ``/login.cgi`` followed by an unauthenticated
        status request that must be rejected. Network failures return False.
        """
        with _LOCK:
            try:
                return self._probe_device()
            except DeviceError:
                return False

    def _probe_device(self) -> bool:
        """Run both fingerprint checks; network failures raise DeviceUnreachable."""
        try:
            challenge_response = self._session.get(
                self.base + LOGIN_PATH,
                allow_redirects=False,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise DeviceUnreachable("无法连接设备") from exc
        challenge_header = challenge_response.headers.get("WWW-Authenticate", "")
        if _parse_challenge(challenge_header) is None:
            return False
        # 401/403 is the verified shape; some firmware returns 200 together
        # with the Digest challenge header. A plain 200 page has no challenge.
        if challenge_response.status_code not in (401, 403, 200):
            return False
        try:
            status_response = self._session.get(
                self.base + STATUS_PATH,
                allow_redirects=False,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise DeviceUnreachable("无法连接设备") from exc
        return _is_unauth_rejection(
            status_response.status_code,
            status_response.headers.get("WWW-Authenticate"),
            _decode_response(status_response),
        )

    def fetch_status_xml(self) -> str:
        """Return the raw ``status1`` XML body."""
        return self.fetch_file("status1")

    def fetch_file(self, file: str) -> str:
        """Return the raw XML body of a read-only ``duster`` module file.

        Only ``[A-Za-z0-9_]+`` names are accepted, and the request is always
        ``GET``; callers pass fixed constants only
        (``status1``, ``uapxb_wlan_security_settings``,
        ``uapxb_wlan_basic_settings``, ``device_management_all``).
        """
        if not isinstance(file, str) or _FILE_NAME_RE.fullmatch(file) is None:
            raise DeviceError("设备文件名无效")
        path = f"{ACTION_PATH}?method=get&module=duster&file={file}"
        with _LOCK:
            challenge = self._ensure_auth()
            response = self._request("GET", path, challenge)
            if _is_redirect(response):
                raise DeviceError(
                    f"设备返回了重定向（HTTP {response.status_code}），已拒绝跟随"
                )
            if _is_session_invalid(
                response.status_code,
                response.headers.get("WWW-Authenticate"),
                _decode_response(response),
            ):
                self._drop_challenge()
                challenge = self._ensure_auth()
                response = self._request("GET", path, challenge)
                if _is_redirect(response):
                    raise DeviceError(
                        f"设备返回了重定向（HTTP {response.status_code}），已拒绝跟随"
                    )
                if _is_session_invalid(
                    response.status_code,
                    response.headers.get("WWW-Authenticate"),
                    _decode_response(response),
                ):
                    self._drop_challenge()
                    raise DeviceAuthError("重新登录后设备会话仍然无效")
            if response.status_code != 200:
                raise DeviceError(f"设备返回异常状态：HTTP {response.status_code}")
            return _decode_response(response)

    def export_psm(self) -> str:
        """Export the PSM configuration without trusting ``Content-Length``.

        The device declares a large ``Content-Length`` and then truncates the
        body (often with a RST), so an ordinary HTTP client discards it. Read
        with a raw socket until EOF/RST/timeout and return the bytes received.
        Only a confirmed session-invalid response triggers one re-login and a
        second attempt; network and format errors are raised immediately.
        """
        with _LOCK:
            challenge = self._ensure_auth()
            for attempt in range(2):
                status, headers, payload = self._psm_exchange(challenge)
                if _is_session_invalid(
                    status, headers.get("www-authenticate"), payload
                ):
                    self._drop_challenge()
                    if attempt:
                        raise DeviceAuthError("重新登录后设备会话仍然无效")
                    challenge = self._ensure_auth()
                    continue
                if status != 200:
                    raise DeviceError(f"设备返回异常状态：HTTP {status}")
                if not payload.strip():
                    raise DeviceError("设备未返回 PSM 内容")
                return payload
            raise DeviceError("设备未返回 PSM 内容")

    def _psm_exchange(self, challenge: _Challenge) -> tuple[int, dict[str, str], str]:
        nc, cnonce = self._next_nc(challenge)
        response_hash = self._digest("POST", DIGEST_URI, challenge, nc, cnonce)
        parts = urlsplit(self.base)
        host = parts.hostname
        port = parts.port or 80
        query = urlencode(
            {
                "Action": "Digest",
                "username": self.user,
                "realm": challenge.realm,
                "nonce": challenge.nonce,
                "response": response_hash,
                "qop": challenge.qop,
                "cnonce": cnonce,
                "temp": "asr",
            }
        )
        lines = [
            f"POST {PSM_PATH}?{query} HTTP/1.1",
            f"Host: {parts.netloc}",
            "Content-Type: application/x-www-form-urlencoded",
            f"Content-Length: {len(_PSM_BODY)}",
            "Accept-Encoding: identity",
            "Connection: close",
            "Authorization: "
            + self._authorization(challenge, nc, cnonce, response_hash, DIGEST_URI),
            "",
            "",
        ]
        request = "\r\n".join(lines).encode("ascii") + _PSM_BODY
        data = bytearray()
        try:
            with socket.create_connection(
                (host, port), timeout=self.timeout + 6
            ) as sock:
                sock.settimeout(_PSM_READ_TIMEOUT)
                sock.sendall(request)
                while len(data) < _PSM_MAX_BYTES:
                    try:
                        chunk = sock.recv(8192)
                    except OSError:
                        break
                    if not chunk:
                        break
                    data.extend(chunk)
        except OSError as exc:
            raise DeviceUnreachable("无法连接设备") from exc
        del data[_PSM_MAX_BYTES:]
        return _parse_http_response(bytes(data))

    def close(self) -> None:
        self._session.close()

    # -- authentication ------------------------------------------------
    def _cache_key(self) -> tuple[str, str]:
        return (self.base, self.user)

    def _ensure_auth(self) -> _Challenge:
        with _LOCK:
            key = self._cache_key()
            challenge = _CHALLENGES.get(key)
            if challenge is not None:
                if time.monotonic() - challenge.created <= _CHALLENGE_TTL_SECONDS:
                    return challenge
                _CHALLENGES.pop(key, None)
            # The challenge is the unit of trust: re-run the fingerprint every
            # time a new challenge is fetched, so a device swap at the same
            # address after expiry can never receive credentials on the
            # strength of an earlier process-lifetime check (design §6.7).
            if not self._probe_device():
                raise NotADevice(
                    "设备指纹校验失败：这不是已识别的随身 WiFi 设备"
                )
            challenge = self._fetch_challenge()
            _CHALLENGES[key] = challenge
            try:
                self._login(challenge)
            except Exception:
                _CHALLENGES.pop(key, None)
                raise
            return challenge

    def _fetch_challenge(self) -> _Challenge:
        try:
            response = self._session.get(
                self.base + LOGIN_PATH,
                allow_redirects=False,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise DeviceUnreachable("无法连接设备") from exc
        if _is_redirect(response):
            raise DeviceError(
                f"设备返回了重定向（HTTP {response.status_code}），已拒绝跟随"
            )
        challenge = _parse_challenge(response.headers.get("WWW-Authenticate", ""))
        if response.status_code not in (401, 403, 200) or challenge is None:
            raise NotADevice("设备未返回 Digest 挑战")
        return challenge

    def _login(self, challenge: _Challenge) -> None:
        response = self._login_attempt(challenge, protected_query=False)
        if _is_redirect(response):
            raise _redirect_error(response.status_code)
        if _login_rejected(response):
            # One-shot fallback for "ASR 管理后台" firmware that checks the
            # login query ``response`` against GET:/cgi/protected.cgi (nc=1)
            # while still using /cgi/xml_action.cgi for the Authorization
            # header and all later requests.
            response = self._login_attempt(challenge, protected_query=True)
            if _is_redirect(response):
                raise _redirect_error(response.status_code)
        if _login_rejected(response):
            raise DeviceAuthError("设备登录被拒绝：账号或密码错误")
        if not 200 <= response.status_code < 300:
            raise DeviceError(f"设备登录失败：HTTP {response.status_code}")
        inner = _login_inner_status(_decode_response(response))
        if inner is not None and inner != 200:
            raise DeviceAuthError("设备登录被拒绝：账号或密码错误")

    def _login_attempt(
        self, challenge: _Challenge, *, protected_query: bool
    ) -> requests.Response:
        nc, cnonce = self._next_nc(challenge)
        header_hash = self._digest("GET", DIGEST_URI, challenge, nc, cnonce)
        if protected_query:
            query_cnonce = secrets.token_hex(8)
            query_hash = self._digest(
                "GET", PROTECTED_DIGEST_URI, challenge, "00000001", query_cnonce
            )
        else:
            query_cnonce = cnonce
            query_hash = header_hash
        params = {
            "Action": "Digest",
            "username": self.user,
            "realm": challenge.realm,
            "nonce": challenge.nonce,
            "response": query_hash,
            "qop": challenge.qop,
            "cnonce": query_cnonce,
            "temp": "asr",
        }
        headers = {
            "Authorization": self._authorization(
                challenge, nc, cnonce, header_hash, DIGEST_URI
            )
        }
        try:
            return self._session.get(
                self.base + LOGIN_PATH,
                params=params,
                headers=headers,
                allow_redirects=False,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise DeviceUnreachable("无法连接设备") from exc

    def _request(
        self, method: str, path: str, challenge: _Challenge
    ) -> requests.Response:
        nc, cnonce = self._next_nc(challenge)
        response_hash = self._digest(method, DIGEST_URI, challenge, nc, cnonce)
        headers = {
            "Authorization": self._authorization(
                challenge, nc, cnonce, response_hash, DIGEST_URI
            )
        }
        try:
            return self._session.request(
                method,
                self.base + path,
                headers=headers,
                allow_redirects=False,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise DeviceUnreachable("无法连接设备") from exc

    def _next_nc(self, challenge: _Challenge) -> tuple[str, str]:
        with _LOCK:
            challenge.nc += 1
            return f"{challenge.nc:08x}", challenge.cnonce

    def _digest(
        self,
        method: str,
        uri: str,
        challenge: _Challenge,
        nc: str,
        cnonce: str,
    ) -> str:
        ha1 = _md5(f"{self.user}:{challenge.realm}:{self.password}")
        ha2 = _md5(f"{method}:{uri}")
        return _md5(f"{ha1}:{challenge.nonce}:{nc}:{cnonce}:{challenge.qop}:{ha2}")

    def _authorization(
        self,
        challenge: _Challenge,
        nc: str,
        cnonce: str,
        response_hash: str,
        uri: str,
    ) -> str:
        return (
            f'Digest username="{self.user}", realm="{challenge.realm}", '
            f'nonce="{challenge.nonce}", uri="{uri}", '
            f'response="{response_hash}", qop={challenge.qop}, nc={nc}, '
            f'cnonce="{cnonce}"'
        )

    def _drop_challenge(self) -> None:
        with _LOCK:
            _CHALLENGES.pop(self._cache_key(), None)
