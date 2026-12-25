"""Manual update check and one-click self-update against GitHub Releases.

Outbound requests only happen when the user clicks "检查更新" /
"下载并更新": HTTPS ``GET`` to
``https://api.github.com/repos/<owner>/<repo>/releases`` (newest first) and,
when a newer Windows release is available, a download of the Windows asset.

PC and Android releases are tagged separately (``pc-vX.Y.Z`` for Windows,
``android-vX.Y.Z`` for Android; see ``UpdateChecker.java``), so each client
only considers releases carrying its own prefix and can be published
independently.

Security constraints:

* HTTPS only; the API host is fixed to ``api.github.com`` and redirects are
  never followed there. Asset downloads may follow redirects only to the
  GitHub download hosts (``github.com`` / ``*.githubusercontent.com``).
* proxy environment variables are ignored (``trust_env = False``);
* GitHub strings are returned as plain text for ``textContent`` rendering;
  links are only exposed when they are ``https://github.com/...``;
* the downloaded executable is verified against the release asset's SHA-256
  digest (from the GitHub API) before it may replace the running exe; a
  missing or mismatched digest blocks installation;
* with an unconfigured placeholder repository nothing is requested and the
  caller reports "未配置更新源".
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import requests

from . import __version__

# GitHub repository publishing the releases (PC UpdateChecker.REPO on Android
# carries the same value).
GITHUB_REPO = "6329903/asr1803-diag"
GITHUB_API_HOST = "api.github.com"
GITHUB_WEB_HOST = "github.com"
WINDOWS_ASSET_NAME = "asr1803-diag.exe"
# Releases for the Windows build use tags like ``pc-v0.1.8``; Android uses
# ``android-v0.1.7`` (UpdateChecker.TAG_PREFIX). Each client ignores the other.
PC_TAG_PREFIX = "pc-v"
RELEASES_PER_PAGE = 100

DEFAULT_TIMEOUT = 6.0
DEFAULT_DOWNLOAD_TIMEOUT = 15.0
MAX_NOTES_CHARS = 4000
MAX_ASSETS = 20
MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024
MAX_REDIRECTS = 5
DOWNLOAD_CHUNK = 65536
UPDATE_DIR_NAME = "updates"

ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com",
    }
)

_PART_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_VERSION_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_PLACEHOLDER_PARTS = {"owner", "your-name", "your-name-here", "yourname", "your-github-name"}


class UpdateError(RuntimeError):
    """A user-facing check/download/apply failure."""


def parse_version(value: object) -> tuple[int, ...] | None:
    """Parse ``v0.1.4`` / ``0.1.4`` into an int tuple; ``None`` if invalid."""
    if not isinstance(value, str):
        return None
    match = _VERSION_RE.fullmatch(value.strip())
    if match is None:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def compare_versions(left: object, right: object) -> int | None:
    """Return -1/0/1 comparing two versions, or ``None`` if either is invalid.

    Missing trailing components are treated as zero (``0.1`` == ``0.1.0``).
    """
    a = parse_version(left)
    b = parse_version(right)
    if a is None or b is None:
        return None
    width = max(len(a), len(b))
    a_pad = a + (0,) * (width - len(a))
    b_pad = b + (0,) * (width - len(b))
    return (a_pad > b_pad) - (a_pad < b_pad)


def is_newer(latest: object, current: object) -> bool:
    return compare_versions(latest, current) == 1


def normalize_repo(repo: object) -> str:
    """Return a valid ``owner/repo`` string, or ``""`` when unconfigured."""
    if not isinstance(repo, str):
        return ""
    text = repo.strip()
    if text.lower().startswith("https://github.com/"):
        text = text[len("https://github.com/"):].rstrip("/")
        if text.endswith(".git"):
            text = text[:-4]
    owner, sep, name = text.partition("/")
    if not sep or "/" in name:
        return ""
    if not _PART_RE.fullmatch(owner) or not _PART_RE.fullmatch(name):
        return ""
    if owner in (".", "..") or name in (".", ".."):
        return ""
    if owner.lower() in _PLACEHOLDER_PARTS or "your-" in owner.lower():
        return ""
    return f"{owner}/{name}"


def releases_url(repo: str) -> str:
    return (
        f"https://{GITHUB_API_HOST}/repos/{repo}/releases"
        f"?per_page={RELEASES_PER_PAGE}"
    )


def find_platform_release(payload: object, prefix: str = PC_TAG_PREFIX) -> dict | None:
    """Pick the newest stable release whose tag starts with ``prefix``.

    ``payload`` is the GitHub ``/releases`` JSON array. Drafts and
    prereleases are skipped; the tag prefix is stripped and ``tag_name`` is
    normalized to ``v<version>`` so the rest of the pipeline can compare it
    with the current version. Returns ``None`` when no release matches.
    """
    if not isinstance(payload, list):
        return None
    best: dict | None = None
    best_version: tuple[int, ...] | None = None
    best_text = ""
    lowered_prefix = prefix.lower()
    for item in payload:
        if not isinstance(item, dict):
            continue
        if item.get("draft") is True or item.get("prerelease") is True:
            continue
        tag = item.get("tag_name")
        if not isinstance(tag, str):
            continue
        text = tag.strip()
        if not text.lower().startswith(lowered_prefix):
            continue
        version_text = text[len(prefix):].strip()
        if version_text[:1] in ("v", "V"):
            version_text = version_text[1:]
        parsed = parse_version(version_text)
        if parsed is None:
            continue
        if best_version is None or parsed > best_version:
            best_version = parsed
            best = item
            best_text = version_text
    if best is None:
        return None
    normalized = dict(best)
    normalized["tag_name"] = "v" + best_text
    return normalized


def safe_github_url(value: object) -> str:
    """Return ``value`` only when it is an https://github.com link."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme.lower() != "https" or (parts.hostname or "").lower() != GITHUB_WEB_HOST:
        return ""
    if parts.username or parts.password:
        return ""
    return text


def _allowed_download_url(value: object) -> str:
    """Return ``value`` only when it is an https link to a GitHub download host."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme.lower() != "https":
        return ""
    if (parts.hostname or "").lower() not in ALLOWED_DOWNLOAD_HOSTS:
        return ""
    if parts.username or parts.password:
        return ""
    return text


def _parse_digest(value: object) -> str:
    """Extract the SHA-256 hex digest from GitHub's ``sha256:<hex>`` field."""
    if not isinstance(value, str):
        return ""
    prefix, sep, digest = value.strip().partition(":")
    if not sep or prefix.lower() != "sha256":
        return ""
    digest = digest.strip()
    return digest.lower() if _SHA256_HEX_RE.fullmatch(digest) else ""


def select_windows_asset(assets: list[dict]) -> dict | None:
    """Pick the Windows executable asset from a release's asset list."""
    exes = [
        asset
        for asset in assets
        if isinstance(asset, dict)
        and str(asset.get("name", "")).lower().endswith(".exe")
        and asset.get("url")
    ]
    for asset in exes:
        if str(asset.get("name", "")).lower() == WINDOWS_ASSET_NAME:
            return dict(asset)
    return dict(exes[0]) if exes else None


def _result(current: str, *, configured: bool = True, **overrides: Any) -> dict:
    payload = {
        "ok": False,
        "configured": configured,
        "current": current,
        "latest": "",
        "has_update": False,
        "url": "",
        "name": "",
        "notes": "",
        "published_at": "",
        "assets": [],
        "asset": None,
        "installable": False,
        "error": "",
    }
    payload.update(overrides)
    return payload


def parse_release(payload: object, current: str) -> dict:
    """Turn a GitHub ``releases/latest`` JSON object into the API result."""
    if not isinstance(payload, dict):
        return _result(current, error="更新服务返回了无法解析的内容")
    tag = payload.get("tag_name")
    latest = tag.strip() if isinstance(tag, str) else ""
    if not latest or parse_version(latest) is None:
        return _result(current, error="发布版本号无效")
    body = payload.get("body")
    notes = body[:MAX_NOTES_CHARS] if isinstance(body, str) else ""
    name = payload.get("name")
    published = payload.get("published_at")
    assets: list[dict] = []
    raw_assets = payload.get("assets")
    if isinstance(raw_assets, list):
        for item in raw_assets[:MAX_ASSETS]:
            if not isinstance(item, dict):
                continue
            url = safe_github_url(item.get("browser_download_url"))
            asset_name = item.get("name")
            if not (url and isinstance(asset_name, str) and asset_name.strip()):
                continue
            size = item.get("size")
            assets.append(
                {
                    "name": asset_name.strip()[:120],
                    "url": url,
                    "sha256": _parse_digest(item.get("digest")),
                    "size": size if isinstance(size, int) and size > 0 else 0,
                }
            )
    asset = select_windows_asset(assets)
    return _result(
        current,
        ok=True,
        latest=latest,
        has_update=is_newer(latest, current),
        url=safe_github_url(payload.get("html_url")),
        name=name.strip()[:200] if isinstance(name, str) else "",
        notes=notes,
        published_at=published.strip()[:40] if isinstance(published, str) else "",
        assets=assets,
        asset=asset,
        installable=bool(asset and asset.get("sha256")),
    )


def _default_session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    return session


_INTERNET_SETTINGS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"


def _read_windows_internet_settings() -> dict:
    """Read the user's Windows Internet Settings proxy values (best effort)."""
    if sys.platform != "win32":
        return {}
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, _INTERNET_SETTINGS_KEY
        ) as key:
            out: dict = {}
            for name in ("ProxyEnable", "ProxyServer"):
                try:
                    value, _kind = winreg.QueryValueEx(key, name)
                except OSError:
                    continue
                out[name] = value
            return out
    except Exception:
        return {}


def _normalize_proxy_url(value: str) -> str:
    text = value.strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname or not port:
        return ""
    return text


def system_proxy(settings: object = None, *, platform: str | None = None) -> dict[str, str]:
    """Return the Windows system proxy as a ``requests`` proxies mapping.

    Asset downloads honour the user's Windows "Internet Settings" proxy when
    it is enabled (tools like VPN/proxy clients usually configure it there).
    Proxy *environment variables* stay ignored on purpose, consistent with
    the API check. Returns ``{}`` on non-Windows systems or when no valid
    system proxy is configured.
    """
    if settings is None:
        plat = platform if platform is not None else sys.platform
        if plat != "win32":
            return {}
        settings = _read_windows_internet_settings()
    if not isinstance(settings, dict):
        return {}
    try:
        enabled = int(settings.get("ProxyEnable") or 0)
    except (TypeError, ValueError):
        enabled = 0
    raw = settings.get("ProxyServer")
    if enabled != 1 or not isinstance(raw, str) or not raw.strip():
        return {}
    entries: dict[str, str] = {}
    if "=" in raw:
        for part in raw.split(";"):
            name, sep, value = part.partition("=")
            if sep:
                entries[name.strip().lower()] = value.strip()
    else:
        entries["http"] = raw.strip()
        entries["https"] = raw.strip()
    proxies: dict[str, str] = {}
    for scheme in ("http", "https"):
        url = _normalize_proxy_url(entries.get(scheme) or entries.get("http") or "")
        if url:
            proxies[scheme] = url
    return proxies


def check_for_update(
    current_version: str | None = None,
    *,
    repo: str | None = None,
    session: Any = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """Check the latest GitHub release once; never raises.

    ``repo`` defaults to ``GITHUB_REPO`` (``ASR1803_UPDATE_REPO`` overrides it
    only while ``GITHUB_REPO`` is empty). An unconfigured/placeholder repo
    returns ``configured=False`` without touching the network.
    """
    current = str(current_version or __version__)
    if repo is not None:
        raw_repo: object = repo
    elif isinstance(GITHUB_REPO, str) and GITHUB_REPO.strip():
        raw_repo = GITHUB_REPO
    else:
        raw_repo = os.environ.get("ASR1803_UPDATE_REPO", "")
    normalized = normalize_repo(raw_repo)
    if not normalized:
        return _result(
            current,
            configured=False,
            error="未配置更新源：发布后请在 pc/asr1803_diag/update.py 填写 GITHUB_REPO（owner/repo）",
        )

    url = releases_url(normalized)
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != GITHUB_API_HOST:
        return _result(current, error="更新源地址无效")
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"asr1803-diag/{current}",
    }
    own_session = session is None
    active = session if session is not None else _default_session()
    try:
        response = active.get(
            url, headers=headers, timeout=timeout, allow_redirects=False
        )
    except requests.Timeout:
        return _result(current, error="检查更新超时，请稍后重试")
    except requests.RequestException:
        return _result(current, error="无法连接更新服务，请检查网络")
    finally:
        if own_session:
            active.close()

    status = int(getattr(response, "status_code", 0) or 0)
    if 300 <= status < 400:
        return _result(current, error="更新服务返回了重定向，已拒绝")
    if status == 403:
        return _result(current, error="更新服务暂时限制了请求（403），请稍后重试")
    if status == 404:
        return _result(current, error="未找到发布版本（404），请确认仓库已发布 Release")
    if status != 200:
        return _result(current, error=f"更新服务返回异常（HTTP {status}）")
    try:
        payload = response.json()
    except ValueError:
        return _result(current, error="更新服务返回了无法解析的内容")
    if not isinstance(payload, list):
        return _result(current, error="更新服务返回了无法解析的内容")
    release = find_platform_release(payload, PC_TAG_PREFIX)
    if release is None:
        # No Windows release published yet (e.g. only Android releases exist).
        return _result(current, ok=True, latest="", has_update=False)
    return parse_release(release, current)


def default_state_dir() -> Path:
    """Per-user directory for downloaded update packages."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        return Path(base) / "asr1803-diag"
    return Path.home() / ".local" / "state" / "asr1803-diag"


def _safe_version(version: str) -> str:
    text = str(version or "").strip().lstrip("vV")
    text = re.sub(r"[^A-Za-z0-9._-]", "_", text)
    return text.strip("._") or "update"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_asset(
    asset: dict,
    dest_path: Path | str,
    *,
    session: Any = None,
    progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
    timeout: float = DEFAULT_DOWNLOAD_TIMEOUT,
    chunk_size: int = DOWNLOAD_CHUNK,
) -> str:
    """Download a release asset to ``dest_path`` and return its SHA-256 hex.

    Redirects are followed manually (``allow_redirects=False``) and only to
    :data:`ALLOWED_DOWNLOAD_HOSTS`. On Windows the user's system proxy
    (Internet Settings) is used when enabled; proxy environment variables
    are ignored. Raises :class:`UpdateError` on failure.
    """
    url = _allowed_download_url((asset or {}).get("url"))
    if not url:
        raise UpdateError("更新包地址无效")
    dest = Path(dest_path)
    tmp = dest.with_name(dest.name + ".part")
    total = int((asset or {}).get("size") or 0)
    own_session = session is None
    active = session if session is not None else _default_session()
    proxies = system_proxy()
    digest = hashlib.sha256()
    downloaded = 0
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        response = None
        for _hop in range(MAX_REDIRECTS + 1):
            kwargs: dict[str, Any] = {
                "stream": True,
                "timeout": timeout,
                "allow_redirects": False,
            }
            if proxies:
                kwargs["proxies"] = proxies
            try:
                response = active.get(url, **kwargs)
            except requests.Timeout as exc:
                raise UpdateError("下载更新包超时，请稍后重试") from exc
            except requests.RequestException as exc:
                raise UpdateError("下载更新包失败，请检查网络") from exc
            status = int(getattr(response, "status_code", 0) or 0)
            if 300 <= status < 400:
                location = (getattr(response, "headers", {}) or {}).get("Location", "")
                try:
                    response.close()
                except Exception:
                    pass
                next_url = _allowed_download_url(urljoin(url, location))
                if not next_url:
                    raise UpdateError("更新包重定向到了不受信任的地址")
                url = next_url
                response = None
                continue
            break
        if response is None:
            raise UpdateError("更新包重定向次数过多")
        try:
            status = int(getattr(response, "status_code", 0) or 0)
            if status != 200:
                raise UpdateError(f"下载更新包失败（HTTP {status}）")
            with open(tmp, "wb") as handle:
                for chunk in response.iter_content(chunk_size):
                    if cancel is not None and cancel.is_set():
                        raise UpdateError("下载已取消")
                    if not chunk:
                        continue
                    downloaded += len(chunk)
                    if downloaded > MAX_DOWNLOAD_BYTES:
                        raise UpdateError("更新包过大，已停止下载")
                    handle.write(chunk)
                    digest.update(chunk)
                    if progress is not None:
                        progress(downloaded, total)
        finally:
            try:
                response.close()
            except Exception:
                pass
        os.replace(tmp, dest)
    except UpdateError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise UpdateError("保存更新包失败，请检查磁盘空间") from exc
    finally:
        if own_session:
            active.close()
    return digest.hexdigest()


# -- self-update ---------------------------------------------------------


def _spawn_detached(executable: Path) -> None:
    """Start the freshly copied executable without inheriting PyInstaller env."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("_PYI_")
        and key.upper() not in ("_MEIPASS", "_MEIPASS2")
    }
    flags = 0
    if os.name == "nt":
        flags = int(getattr(subprocess, "DETACHED_PROCESS", 0)) | int(
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    subprocess.Popen(
        [str(executable)],
        cwd=str(executable.parent),
        env=env,
        creationflags=flags,
        close_fds=True,
    )


def _schedule_exit() -> None:
    """Give the HTTP response a moment to flush, then exit the old process."""

    def _bye() -> None:
        time.sleep(0.8)
        os._exit(0)

    threading.Thread(target=_bye, name="update-exit", daemon=True).start()


def _apply_update(downloaded: Path, executable: Path, spawn: Callable[[Path], None]) -> None:
    """Swap the running executable for ``downloaded`` and start the new one."""
    old_path = executable.with_name(f"{executable.name}.old-{int(time.time())}")
    try:
        os.replace(executable, old_path)
    except OSError as exc:
        raise UpdateError("无法替换正在运行的程序（文件被占用），请手动下载更新") from exc
    try:
        shutil.copyfile(downloaded, executable)
        spawn(executable)
    except Exception as exc:
        try:
            if executable.exists():
                executable.unlink()
        except OSError:
            pass
        try:
            os.replace(old_path, executable)
        except OSError:
            pass
        raise UpdateError("启动新版本失败，已恢复原版本") from exc


def cleanup_old_executables(executable: Path | None = None) -> None:
    """Best-effort removal of ``*.old-<ts>`` files left by a self-update."""
    if os.name != "nt":
        return
    if executable is None:
        if not getattr(sys, "frozen", False):
            return
        executable = Path(sys.executable)
    try:
        for stale in executable.parent.glob(executable.name + ".old-*"):
            try:
                stale.unlink()
            except OSError:
                pass
    except OSError:
        pass


class UpdateManager:
    """Stateful driver behind the update API: check, download, apply."""

    def __init__(
        self,
        current_version: str | None = None,
        *,
        repo: str | None = None,
        state_dir: Path | str | None = None,
        platform: str | None = None,
        executable: Path | str | None = None,
        frozen: bool | None = None,
        check_fn: Callable[[], dict] | None = None,
        downloader: Callable[..., str] | None = None,
        spawn: Callable[[Path], None] | None = None,
        exit_scheduler: Callable[[], None] | None = None,
    ) -> None:
        self.current = str(current_version or __version__)
        self._repo = repo
        self._state_dir = (
            Path(state_dir) if state_dir is not None else default_state_dir()
        )
        self._platform = platform if platform is not None else sys.platform
        self._frozen = (
            bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
        )
        if executable is not None:
            self._executable: Path | None = Path(executable)
        elif self._frozen:
            self._executable = Path(sys.executable)
        else:
            self._executable = None
        self._check_fn = check_fn or (
            lambda: check_for_update(self.current, repo=self._repo)
        )
        self._downloader = downloader or download_asset
        self._spawn = spawn or _spawn_detached
        self._exit_scheduler = exit_scheduler or _schedule_exit
        self._lock = threading.Lock()
        self._latest: dict | None = None
        self._thread: threading.Thread | None = None
        self._cancel: threading.Event | None = None
        self._state = self._fresh_state()

    @staticmethod
    def _fresh_state() -> dict:
        return {
            "phase": "idle",
            "version": "",
            "downloaded": 0,
            "total": 0,
            "percent": None,
            "error": "",
            "ready": False,
            "path": "",
        }

    # -- check ----------------------------------------------------------
    def check(self) -> dict:
        try:
            result = self._check_fn()
        except Exception:  # noqa: BLE001 - a failed check must not break the UI
            result = {}
        if not isinstance(result, dict):
            result = {}
        fallback = _result(
            self.current,
            error="检查更新失败，请稍后重试",
        )
        fallback.update(result)
        with self._lock:
            self._latest = fallback
            if self._thread is None or not self._thread.is_alive():
                self._state = self._fresh_state()
        return fallback

    # -- download -------------------------------------------------------
    def download(self) -> dict:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise UpdateError("更新包正在下载，请稍候")
            latest = self._latest or {}
            if not latest.get("ok") or not latest.get("has_update"):
                raise UpdateError("请先检查更新")
            asset = latest.get("asset")
            if not isinstance(asset, dict):
                raise UpdateError("发布中未找到 Windows 版更新包，请打开发布页手动下载")
            if not asset.get("sha256") or not asset.get("url"):
                raise UpdateError("更新包缺少校验值，已阻止自动安装，请打开发布页手动下载")
            if self._platform != "win32":
                raise UpdateError("仅 Windows 支持自动替换更新")
            if not self._frozen or self._executable is None:
                raise UpdateError("当前从源码运行，无法自动替换程序，请使用打包后的 exe")
            version = str(latest.get("latest") or "")
            dest = (
                self._state_dir
                / UPDATE_DIR_NAME
                / f"asr1803-diag-{_safe_version(version)}.exe"
            )
            total = int(asset.get("size") or 0)
            self._state = self._fresh_state()
            self._state.update(
                {
                    "phase": "connecting",
                    "version": version,
                    "total": total,
                    "percent": 0 if total else None,
                    "path": str(dest),
                }
            )
            cancel = threading.Event()
            self._cancel = cancel
            thread = threading.Thread(
                target=self._run_download,
                args=(asset, dest, cancel),
                name="update-download",
                daemon=True,
            )
            self._thread = thread
        thread.start()
        return {"ok": True, "status": "started", "version": version}

    def _set_state(self, **fields: Any) -> None:
        with self._lock:
            self._state.update(fields)

    def _on_progress(self, downloaded: int, total: int) -> None:
        with self._lock:
            if self._state.get("phase") not in ("connecting", "downloading"):
                return
            self._state["phase"] = "downloading"
            self._state["downloaded"] = int(downloaded)
            if total and total > 0:
                self._state["total"] = int(total)
            known_total = int(self._state.get("total") or 0)
            self._state["percent"] = (
                min(100, int(downloaded * 100 / known_total)) if known_total else None
            )

    def _run_download(
        self, asset: dict, dest: Path, cancel: threading.Event
    ) -> None:
        try:
            digest = self._downloader(
                asset, dest, progress=self._on_progress, cancel=cancel
            )
            self._set_state(phase="verifying")
            expected = str(asset.get("sha256") or "").lower()
            if not expected or str(digest or "").lower() != expected:
                try:
                    dest.unlink()
                except OSError:
                    pass
                self._set_state(
                    phase="error",
                    ready=False,
                    percent=None,
                    error="更新包校验失败（SHA-256 不一致），已删除下载文件",
                    path="",
                )
                return
            self._set_state(phase="done", ready=True, percent=100, error="")
        except UpdateError as exc:
            self._set_state(phase="error", ready=False, error=str(exc), path="")
        except Exception:  # noqa: BLE001 - never crash the download thread
            self._set_state(
                phase="error", ready=False, error="下载更新包失败，请稍后重试", path=""
            )
        finally:
            with self._lock:
                self._cancel = None

    def progress(self) -> dict:
        with self._lock:
            state = dict(self._state)
        if state.get("phase") == "done":
            path = Path(state.get("path") or "")
            if not path.is_file():
                state = dict(state)
                state.update(
                    {
                        "phase": "error",
                        "ready": False,
                        "percent": None,
                        "error": "更新文件不存在，请重新下载",
                        "path": "",
                    }
                )
                with self._lock:
                    self._state.update(
                        {
                            "phase": "error",
                            "ready": False,
                            "percent": None,
                            "error": "更新文件不存在，请重新下载",
                            "path": "",
                        }
                    )
        active = state.get("phase") in ("connecting", "downloading", "verifying")
        return {
            "ok": True,
            "phase": state.get("phase", "idle"),
            "version": state.get("version", ""),
            "downloaded": int(state.get("downloaded") or 0),
            "total": int(state.get("total") or 0),
            "percent": state.get("percent"),
            "error": state.get("error", ""),
            "ready": bool(state.get("ready")),
            "active": active,
        }

    # -- apply ----------------------------------------------------------
    def apply(self) -> dict:
        with self._lock:
            state = dict(self._state)
        if state.get("phase") != "done" or not state.get("ready"):
            raise UpdateError("更新包尚未下载完成")
        path = Path(state.get("path") or "")
        if not path.is_file():
            self._set_state(phase="error", ready=False, error="更新文件不存在，请重新下载")
            raise UpdateError("更新文件不存在，请重新下载")
        if self._platform != "win32":
            raise UpdateError("仅 Windows 支持自动替换更新")
        if not self._frozen or self._executable is None:
            raise UpdateError("当前从源码运行，无法自动替换程序，请使用打包后的 exe")
        latest = self._latest or {}
        asset = latest.get("asset") if isinstance(latest.get("asset"), dict) else {}
        expected = str((asset or {}).get("sha256") or "").lower()
        try:
            actual = _sha256_file(path)
        except OSError as exc:
            raise UpdateError("无法读取更新文件，请重新下载") from exc
        if not expected or actual != expected:
            try:
                path.unlink()
            except OSError:
                pass
            self._set_state(
                phase="error", ready=False, error="更新包校验失败，已删除，请重新下载", path=""
            )
            raise UpdateError("更新包校验失败，已删除，请重新下载")
        _apply_update(path, self._executable, self._spawn)
        with self._lock:
            self._state["phase"] = "applying"
        self._exit_scheduler()
        return {
            "ok": True,
            "status": "restarting",
            "message": "正在更新并重启程序，请稍候…",
        }
