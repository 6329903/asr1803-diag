import hashlib
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import requests

from asr1803_diag import __version__, update
from asr1803_diag.update import (
    UpdateError,
    UpdateManager,
    check_for_update,
    compare_versions,
    download_asset,
    is_newer,
    normalize_repo,
    parse_release,
    parse_version,
    safe_github_url,
    select_windows_asset,
)

EXE_BYTES = b"MZ fake windows executable bytes " * 100
EXE_SHA = hashlib.sha256(EXE_BYTES).hexdigest()
ASSET_URL = (
    "https://github.com/alice/asr1803-diag/releases/download/v0.1.5/asr1803-diag.exe"
)
TAG_URL = "https://github.com/alice/asr1803-diag/releases/tag/v0.1.5"


class VersionTest(unittest.TestCase):
    def test_parse_version(self):
        self.assertEqual(parse_version("0.1.4"), (0, 1, 4))
        self.assertEqual(parse_version("v0.1.4"), (0, 1, 4))
        self.assertEqual(parse_version(" V1.2 "), (1, 2))
        for bad in ("", "abc", "v", "1.x.3", "1.2.3-beta", None, 12):
            self.assertIsNone(parse_version(bad), bad)

    def test_compare_versions(self):
        self.assertEqual(compare_versions("0.1.4", "0.1.3"), 1)
        self.assertEqual(compare_versions("v0.1.3", "0.1.3"), 0)
        self.assertEqual(compare_versions("0.1", "0.1.0"), 0)
        self.assertEqual(compare_versions("0.1.2", "0.1.10"), -1)
        self.assertEqual(compare_versions("1.0", "0.9.9"), 1)
        self.assertIsNone(compare_versions("not-a-version", "0.1.0"))
        self.assertIsNone(compare_versions("0.1.0", None))

    def test_is_newer(self):
        self.assertTrue(is_newer("v0.1.4", "0.1.3"))
        self.assertFalse(is_newer("0.1.3", "0.1.3"))
        self.assertFalse(is_newer("0.1.2", "0.1.3"))
        self.assertFalse(is_newer("bad", "0.1.3"))


class RepoAndUrlTest(unittest.TestCase):
    def test_default_repo_is_configured(self):
        self.assertEqual(normalize_repo(update.GITHUB_REPO), "6329903/asr1803-diag")

    def test_normalize_repo(self):
        self.assertEqual(normalize_repo("Alice/asr1803-diag"), "Alice/asr1803-diag")
        self.assertEqual(
            normalize_repo("https://github.com/Alice/asr1803-diag.git"),
            "Alice/asr1803-diag",
        )
        self.assertEqual(normalize_repo(" https://github.com/a/b/ "), "a/b")
        for bad in ("", None, "no-slash", "a/b/c", "a b/c", "a/b c", "a/..", "owner/repo"):
            self.assertEqual(normalize_repo(bad), "", bad)

    def test_safe_github_url(self):
        self.assertEqual(
            safe_github_url("https://github.com/a/b/releases/tag/v0.1.4"),
            "https://github.com/a/b/releases/tag/v0.1.4",
        )
        for bad in (
            "http://github.com/a/b",
            "https://evil.example/a/b",
            "https://github.com.evil.example/a",
            "https://user@github.com/a/b",
            "javascript:alert(1)",
            "",
            None,
            123,
        ):
            self.assertEqual(safe_github_url(bad), "", bad)

    def test_allowed_download_url(self):
        allowed = update._allowed_download_url
        self.assertEqual(allowed(ASSET_URL), ASSET_URL)
        self.assertEqual(
            allowed("https://objects.githubusercontent.com/abc"), "https://objects.githubusercontent.com/abc"
        )
        self.assertEqual(
            allowed("https://release-assets.githubusercontent.com/x"),
            "https://release-assets.githubusercontent.com/x",
        )
        for bad in (
            "http://github.com/a/b",
            "https://evil.example/a.exe",
            "https://github.com.evil.example/a",
            "https://user@github.com/a",
            "file:///etc/passwd",
            "",
            None,
        ):
            self.assertEqual(allowed(bad), "", bad)

    def test_select_windows_asset(self):
        assets = [
            {"name": "app.apk", "url": "https://github.com/a/b/app.apk"},
            {"name": "other.exe", "url": "https://github.com/a/b/other.exe"},
        ]
        self.assertEqual(select_windows_asset(assets)["name"], "other.exe")
        assets.append({"name": "asr1803-diag.exe", "url": "https://github.com/a/b/x.exe"})
        self.assertEqual(select_windows_asset(assets)["name"], "asr1803-diag.exe")
        self.assertIsNone(select_windows_asset([{"name": "a.apk", "url": "u"}]))
        self.assertIsNone(select_windows_asset([]))


class Response:
    def __init__(self, status_code=200, payload=None, json_error=False):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("bad json")
        return self._payload


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error is not None:
            raise self.error
        return self.response

    def close(self):
        self.closed = True


def release_payload(**overrides):
    payload = {
        "tag_name": "v0.1.5",
        "name": "ASR 1803 检测工具 0.1.5",
        "html_url": TAG_URL,
        "body": "修复若干问题",
        "published_at": "2026-12-25T04:00:00Z",
        "assets": [
            {
                "name": "asr1803-diag.exe",
                "size": len(EXE_BYTES),
                "digest": "sha256:" + EXE_SHA,
                "browser_download_url": ASSET_URL,
            },
            {
                "name": "asr1803-diag.apk",
                "size": 290237,
                "digest": "sha256:" + "a" * 64,
                "browser_download_url": "https://github.com/alice/asr1803-diag/releases/download/v0.1.5/asr1803-diag.apk",
            },
            {
                "name": "evil",
                "browser_download_url": "https://evil.example/evil.exe",
            },
            {"name": "http", "browser_download_url": "http://github.com/x/y"},
        ],
    }
    payload.update(overrides)
    return payload


class ParseReleaseTest(unittest.TestCase):
    def test_newer_release(self):
        result = parse_release(release_payload(), "0.1.4")
        self.assertTrue(result["ok"])
        self.assertTrue(result["configured"])
        self.assertTrue(result["has_update"])
        self.assertEqual(result["latest"], "v0.1.5")
        self.assertEqual(result["current"], "0.1.4")
        self.assertEqual(result["url"], TAG_URL)
        self.assertEqual(result["notes"], "修复若干问题")
        self.assertEqual(result["name"], "ASR 1803 检测工具 0.1.5")
        self.assertEqual(
            result["assets"],
            [
                {
                    "name": "asr1803-diag.exe",
                    "url": ASSET_URL,
                    "sha256": EXE_SHA,
                    "size": len(EXE_BYTES),
                },
                {
                    "name": "asr1803-diag.apk",
                    "url": "https://github.com/alice/asr1803-diag/releases/download/v0.1.5/asr1803-diag.apk",
                    "sha256": "a" * 64,
                    "size": 290237,
                },
            ],
        )
        self.assertEqual(result["asset"]["name"], "asr1803-diag.exe")
        self.assertEqual(result["asset"]["sha256"], EXE_SHA)
        self.assertTrue(result["installable"])

    def test_missing_digest_is_not_installable(self):
        payload = release_payload()
        payload["assets"][0].pop("digest")
        result = parse_release(payload, "0.1.4")
        self.assertTrue(result["has_update"])
        self.assertTrue(result["asset"])
        self.assertFalse(result["installable"])

    def test_same_or_older_release_is_not_an_update(self):
        self.assertFalse(parse_release(release_payload(tag_name="v0.1.4"), "0.1.4")["has_update"])
        self.assertFalse(parse_release(release_payload(tag_name="0.1.3"), "0.1.4")["has_update"])

    def test_invalid_tag_and_shape(self):
        self.assertIn("版本号", parse_release(release_payload(tag_name="nightly"), "0.1.4")["error"])
        self.assertIn("无法解析", parse_release(["not", "a", "dict"], "0.1.4")["error"])
        self.assertIn("版本号", parse_release({"tag_name": 3}, "0.1.4")["error"])

    def test_untrusted_links_are_dropped(self):
        result = parse_release(
            release_payload(
                html_url="http://github.com/alice/asr1803-diag/releases/tag/v0.1.5",
                assets=[{"name": "x.exe", "browser_download_url": "https://evil.example/x.exe"}],
            ),
            "0.1.4",
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["url"], "")
        self.assertEqual(result["assets"], [])
        self.assertIsNone(result["asset"])
        self.assertFalse(result["installable"])

    def test_notes_are_capped(self):
        result = parse_release(release_payload(body="x" * 100000), "0.1.4")
        self.assertEqual(len(result["notes"]), update.MAX_NOTES_CHARS)


class CheckForUpdateTest(unittest.TestCase):
    def test_unconfigured_repo_makes_no_request(self):
        session = FakeSession(response=Response(payload=release_payload()))
        result = check_for_update("0.1.4", repo="", session=session)
        self.assertFalse(result["ok"])
        self.assertFalse(result["configured"])
        self.assertFalse(result["has_update"])
        self.assertIn("未配置更新源", result["error"])
        self.assertEqual(session.calls, [])
        result = check_for_update("0.1.4", repo="owner/repo", session=session)
        self.assertFalse(result["configured"])
        self.assertEqual(session.calls, [])

    def test_request_contract(self):
        session = FakeSession(
            response=Response(payload=[release_payload(tag_name="pc-v0.1.5")])
        )
        result = check_for_update("0.1.4", repo="alice/asr1803-diag", session=session)
        self.assertTrue(result["ok"])
        self.assertTrue(result["has_update"])
        self.assertEqual(result["latest"], "v0.1.5")
        self.assertEqual(len(session.calls), 1)
        url, kwargs = session.calls[0]
        self.assertEqual(
            url,
            "https://api.github.com/repos/alice/asr1803-diag/releases?per_page=100",
        )
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["timeout"], update.DEFAULT_TIMEOUT)
        self.assertIn("application/vnd.github+json", kwargs["headers"]["Accept"])
        self.assertIn("asr1803-diag/0.1.4", kwargs["headers"]["User-Agent"])
        self.assertFalse(session.closed)  # caller-owned sessions stay open

    def test_only_pc_prefixed_stable_releases_are_considered(self):
        releases = [
            release_payload(tag_name="android-v9.9.9"),
            release_payload(tag_name="pc-v2.0.0", prerelease=True),
            release_payload(tag_name="pc-v3.0.0", draft=True),
            release_payload(tag_name="pc-vnightly"),
            release_payload(tag_name="v8.8.8"),
            release_payload(tag_name="pc-v0.1.4"),
            release_payload(tag_name="pc-v0.1.12"),
        ]
        session = FakeSession(response=Response(payload=releases))
        result = check_for_update("0.1.11", repo="alice/asr1803-diag", session=session)
        self.assertTrue(result["ok"])
        self.assertEqual(result["latest"], "v0.1.12")
        self.assertTrue(result["has_update"])

    def test_no_matching_release_means_up_to_date(self):
        session = FakeSession(
            response=Response(payload=[release_payload(tag_name="android-v9.9.9")])
        )
        result = check_for_update("0.1.4", repo="alice/asr1803-diag", session=session)
        self.assertTrue(result["ok"])
        self.assertTrue(result["configured"])
        self.assertFalse(result["has_update"])
        self.assertEqual(result["latest"], "")
        self.assertIsNone(result["asset"])
        self.assertFalse(result["installable"])

    def test_non_list_payload_is_rejected(self):
        session = FakeSession(response=Response(payload=release_payload()))
        result = check_for_update("0.1.4", repo="a/b", session=session)
        self.assertFalse(result["ok"])
        self.assertIn("无法解析", result["error"])

    def test_find_platform_release_normalizes_tag(self):
        release = update.find_platform_release(
            [release_payload(tag_name="pc-v0.1.7")], update.PC_TAG_PREFIX
        )
        self.assertEqual(release["tag_name"], "v0.1.7")
        self.assertIsNone(update.find_platform_release([], update.PC_TAG_PREFIX))

    def test_default_session_ignores_proxy_environment(self):
        seen = {}

        class CapturingSession:
            def __init__(self):
                self.trust_env = True
                self.closed = False

            def get(self, url, **kwargs):
                seen["trust_env"] = self.trust_env
                return Response(payload=[release_payload(tag_name="pc-v0.1.5")])

            def close(self):
                self.closed = True

        created = CapturingSession()
        with mock.patch.object(update.requests, "Session", return_value=created):
            result = check_for_update("0.1.4", repo="alice/asr1803-diag")
        self.assertTrue(result["ok"])
        self.assertIs(seen["trust_env"], False)
        self.assertTrue(created.closed)

    def test_default_session_sets_trust_env_false(self):
        session = update._default_session()
        try:
            self.assertFalse(session.trust_env)
        finally:
            session.close()

    def test_timeouts_and_network_errors(self):
        result = check_for_update(
            "0.1.4", repo="a/b", session=FakeSession(error=requests.Timeout("t"))
        )
        self.assertFalse(result["ok"])
        self.assertIn("超时", result["error"])
        result = check_for_update(
            "0.1.4", repo="a/b", session=FakeSession(error=requests.ConnectionError("x"))
        )
        self.assertFalse(result["ok"])
        self.assertIn("无法连接", result["error"])

    def test_http_error_statuses(self):
        cases = {302: "重定向", 403: "403", 404: "404", 500: "HTTP 500"}
        for status, fragment in cases.items():
            with self.subTest(status=status):
                result = check_for_update(
                    "0.1.4",
                    repo="a/b",
                    session=FakeSession(response=Response(status_code=status)),
                )
                self.assertFalse(result["ok"])
                self.assertIn(fragment, result["error"])

    def test_invalid_json(self):
        result = check_for_update(
            "0.1.4",
            repo="a/b",
            session=FakeSession(response=Response(json_error=True)),
        )
        self.assertFalse(result["ok"])
        self.assertIn("无法解析", result["error"])

    def test_current_version_defaults_to_package_version(self):
        session = FakeSession(
            response=Response(payload=[release_payload(tag_name="pc-v9.9.9")])
        )
        result = check_for_update(repo="a/b", session=session)
        self.assertEqual(result["current"], __version__)
        self.assertTrue(result["has_update"])


# -- asset download ------------------------------------------------------


class StreamResponse:
    def __init__(self, status_code=200, chunks=(), headers=None):
        self.status_code = status_code
        self._chunks = list(chunks)
        self.headers = headers or {}
        self.closed = False

    def iter_content(self, chunk_size):
        for chunk in self._chunks:
            yield chunk

    def close(self):
        self.closed = True


class StreamSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        self.closed = True


class SystemProxyTest(unittest.TestCase):
    def test_disabled_or_missing_returns_empty(self):
        self.assertEqual(update.system_proxy({}), {})
        self.assertEqual(
            update.system_proxy({"ProxyEnable": 0, "ProxyServer": "127.0.0.1:7890"}),
            {},
        )
        self.assertEqual(update.system_proxy({"ProxyEnable": 1, "ProxyServer": ""}), {})
        self.assertEqual(update.system_proxy(None, platform="linux"), {})
        self.assertEqual(update.system_proxy(None, platform="darwin"), {})

    def test_single_host_port_applies_to_http_and_https(self):
        self.assertEqual(
            update.system_proxy({"ProxyEnable": 1, "ProxyServer": "127.0.0.1:60328"}),
            {"http": "http://127.0.0.1:60328", "https": "http://127.0.0.1:60328"},
        )
        self.assertEqual(
            update.system_proxy(
                {"ProxyEnable": 1, "ProxyServer": "http://127.0.0.1:7890"}
            )["https"],
            "http://127.0.0.1:7890",
        )

    def test_per_protocol_entries(self):
        settings = {
            "ProxyEnable": 1,
            "ProxyServer": "http=127.0.0.1:8080;https=127.0.0.1:8443;socks=127.0.0.1:1080",
        }
        self.assertEqual(
            update.system_proxy(settings),
            {"http": "http://127.0.0.1:8080", "https": "http://127.0.0.1:8443"},
        )

    def test_invalid_values_are_ignored(self):
        self.assertEqual(
            update.system_proxy({"ProxyEnable": 1, "ProxyServer": "not a proxy"}), {}
        )
        self.assertEqual(
            update.system_proxy({"ProxyEnable": 1, "ProxyServer": "socks=127.0.0.1:1080"}),
            {},
        )
        self.assertEqual(
            update.system_proxy({"ProxyEnable": "bad", "ProxyServer": "proxy.example:80"}), {}
        )


class DownloadAssetTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dest = Path(self._tmp.name) / "updates" / "asr1803-diag-0.1.5.exe"
        self.asset = {
            "name": "asr1803-diag.exe",
            "url": ASSET_URL,
            "sha256": EXE_SHA,
            "size": len(EXE_BYTES),
        }

    def test_download_follows_allowed_redirect_and_reports_progress(self):
        chunks = [EXE_BYTES[:100], EXE_BYTES[100:500], EXE_BYTES[500:]]
        session = StreamSession(
            [
                StreamResponse(
                    302,
                    headers={"Location": "https://objects.githubusercontent.com/signed/asset"},
                ),
                StreamResponse(200, chunks=chunks),
            ]
        )
        seen = []
        digest = download_asset(
            self.asset, self.dest, session=session, progress=lambda d, t: seen.append((d, t))
        )
        self.assertEqual(digest, EXE_SHA)
        self.assertEqual(self.dest.read_bytes(), EXE_BYTES)
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[0][0], ASSET_URL)
        self.assertEqual(
            session.calls[1][0], "https://objects.githubusercontent.com/signed/asset"
        )
        for _url, kwargs in session.calls:
            self.assertFalse(kwargs["allow_redirects"])
            self.assertTrue(kwargs["stream"])
        self.assertEqual(seen[0], (100, len(EXE_BYTES)))
        self.assertEqual(seen[-1], (len(EXE_BYTES), len(EXE_BYTES)))
        self.assertEqual(list(self.dest.parent.glob("*.part")), [])

    def test_download_uses_windows_system_proxy_when_configured(self):
        session = StreamSession([StreamResponse(200, chunks=[EXE_BYTES])])
        with mock.patch.object(
            update, "system_proxy", return_value={"https": "http://127.0.0.1:60328"}
        ):
            digest = download_asset(self.asset, self.dest, session=session)
        self.assertEqual(digest, EXE_SHA)
        self.assertEqual(
            session.calls[0][1].get("proxies"), {"https": "http://127.0.0.1:60328"}
        )

    def test_download_omits_proxies_when_no_system_proxy(self):
        session = StreamSession([StreamResponse(200, chunks=[EXE_BYTES])])
        with mock.patch.object(update, "system_proxy", return_value={}):
            download_asset(self.asset, self.dest, session=session)
        self.assertNotIn("proxies", session.calls[0][1])

    def test_download_rejects_untrusted_redirect(self):
        session = StreamSession(
            [StreamResponse(302, headers={"Location": "https://evil.example/payload.exe"})]
        )
        with self.assertRaises(UpdateError) as ctx:
            download_asset(self.asset, self.dest, session=session)
        self.assertIn("不受信任", str(ctx.exception))
        self.assertFalse(self.dest.exists())

    def test_download_rejects_http_status(self):
        session = StreamSession([StreamResponse(404)])
        with self.assertRaises(UpdateError) as ctx:
            download_asset(self.asset, self.dest, session=session)
        self.assertIn("HTTP 404", str(ctx.exception))
        self.assertFalse(self.dest.exists())

    def test_download_rejects_bad_url(self):
        with self.assertRaises(UpdateError):
            download_asset({"url": "https://evil.example/x.exe"}, self.dest)
        with self.assertRaises(UpdateError):
            download_asset({}, self.dest)

    def test_download_timeout_and_cancel(self):
        session = StreamSession([requests.Timeout("t")])
        with self.assertRaises(UpdateError) as ctx:
            download_asset(self.asset, self.dest, session=session)
        self.assertIn("超时", str(ctx.exception))

        cancel = threading.Event()
        cancel.set()
        session = StreamSession([StreamResponse(200, chunks=[EXE_BYTES])])
        with self.assertRaises(UpdateError) as ctx:
            download_asset(self.asset, self.dest, session=session, cancel=cancel)
        self.assertIn("取消", str(ctx.exception))
        self.assertFalse(self.dest.exists())


# -- UpdateManager -------------------------------------------------------


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class UpdateManagerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.exe_path = self.root / "dist" / "asr1803-diag.exe"
        self.exe_path.parent.mkdir(parents=True)
        self.exe_path.write_bytes(b"old executable")
        self.state_dir = self.root / "state"
        self.spawned = []
        self.exited = threading.Event()
        self.check_payload = parse_release(release_payload(), "0.1.4")
        self.download_impl = None

    def make_manager(self, *, platform="win32", frozen=True, check=None, downloader=None):
        def default_downloader(asset, dest, progress=None, cancel=None):
            data = EXE_BYTES
            dest.parent.mkdir(parents=True, exist_ok=True)
            if progress:
                progress(len(data) // 2, len(data))
                progress(len(data), len(data))
            dest.write_bytes(data)
            return hashlib.sha256(data).hexdigest()

        return UpdateManager(
            "0.1.4",
            state_dir=self.state_dir,
            platform=platform,
            executable=self.exe_path,
            frozen=frozen,
            check_fn=check or (lambda: dict(self.check_payload)),
            downloader=downloader or self.download_impl or default_downloader,
            spawn=self.spawned.append,
            exit_scheduler=self.exited.set,
        )

    def wait_done(self, manager):
        import time

        deadline = time.time() + 5
        while time.time() < deadline:
            if manager._thread is not None and not manager._thread.is_alive():
                break
            time.sleep(0.01)

    def test_check_returns_fallback_on_error(self):
        def boom():
            raise RuntimeError("boom")

        manager = self.make_manager(check=boom)
        result = manager.check()
        self.assertFalse(result["ok"])
        self.assertIn("失败", result["error"])
        self.assertEqual(result["current"], "0.1.4")
        self.assertIn("asset", result)

    def test_download_requires_successful_check(self):
        manager = self.make_manager()
        with self.assertRaises(UpdateError) as ctx:
            manager.download()
        self.assertIn("请先检查更新", str(ctx.exception))

    def test_download_rejects_non_installable_release(self):
        no_digest = release_payload()
        no_digest["assets"][0].pop("digest")
        manager = self.make_manager(check=lambda: parse_release(no_digest, "0.1.4"))
        manager.check()
        with self.assertRaises(UpdateError) as ctx:
            manager.download()
        self.assertIn("校验值", str(ctx.exception))

    def test_download_requires_frozen_windows(self):
        manager = self.make_manager(frozen=False)
        manager.check()
        with self.assertRaises(UpdateError) as ctx:
            manager.download()
        self.assertIn("打包", str(ctx.exception))
        manager = self.make_manager(platform="linux")
        manager.check()
        with self.assertRaises(UpdateError) as ctx:
            manager.download()
        self.assertIn("Windows", str(ctx.exception))

    def test_download_progress_and_apply(self):
        manager = self.make_manager()
        manager.check()
        started = manager.download()
        self.assertTrue(started["ok"])
        self.wait_done(manager)
        progress = manager.progress()
        self.assertEqual(progress["phase"], "done")
        self.assertTrue(progress["ready"])
        self.assertEqual(progress["percent"], 100)
        self.assertEqual(progress["version"], "v0.1.5")
        self.assertNotIn("path", progress)

        result = manager.apply()
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "restarting")
        self.assertEqual(self.exe_path.read_bytes(), EXE_BYTES)
        self.assertEqual(self.spawned, [self.exe_path])
        self.assertTrue(self.exited.is_set())
        old_files = list(self.exe_path.parent.glob("asr1803-diag.exe.old-*"))
        self.assertEqual(len(old_files), 1)
        self.assertEqual(old_files[0].read_bytes(), b"old executable")

    def test_download_checksum_mismatch_blocks_apply(self):
        def bad_downloader(asset, dest, progress=None, cancel=None):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"tampered bytes")
            return hashlib.sha256(b"tampered bytes").hexdigest()

        manager = self.make_manager(downloader=bad_downloader)
        manager.check()
        manager.download()
        self.wait_done(manager)
        progress = manager.progress()
        self.assertEqual(progress["phase"], "error")
        self.assertFalse(progress["ready"])
        self.assertIn("校验失败", progress["error"])
        with self.assertRaises(UpdateError):
            manager.apply()
        self.assertEqual(self.exe_path.read_bytes(), b"old executable")
        self.assertEqual(self.spawned, [])

    def test_apply_not_ready_and_missing_file(self):
        manager = self.make_manager()
        with self.assertRaises(UpdateError) as ctx:
            manager.apply()
        self.assertIn("尚未下载", str(ctx.exception))

        manager.check()
        manager.download()
        self.wait_done(manager)
        for stale in (self.state_dir / "updates").glob("*.exe"):
            stale.unlink()
        progress = manager.progress()
        self.assertEqual(progress["phase"], "error")
        with self.assertRaises(UpdateError):
            manager.apply()

    def test_apply_rolls_back_when_spawn_fails(self):
        manager = self.make_manager()
        manager.check()
        manager.download()
        self.wait_done(manager)

        def bad_spawn(_path):
            raise OSError("spawn failed")

        manager._spawn = bad_spawn
        with self.assertRaises(UpdateError) as ctx:
            manager.apply()
        self.assertIn("恢复原版本", str(ctx.exception))
        self.assertEqual(self.exe_path.read_bytes(), b"old executable")
        self.assertFalse(self.exited.is_set())

    def test_apply_requires_frozen_executable(self):
        manager = self.make_manager(frozen=False)
        manager.check()
        manager._state.update(
            {"phase": "done", "ready": True, "path": str(self.exe_path)}
        )
        with self.assertRaises(UpdateError) as ctx:
            manager.apply()
        self.assertIn("打包", str(ctx.exception))

    def test_cleanup_old_executables(self):
        stale = self.exe_path.with_name("asr1803-diag.exe.old-123")
        stale.write_bytes(b"x")
        unrelated = self.exe_path.with_name("asr1803-diag.old.exe")
        unrelated.write_bytes(b"y")
        with mock.patch.object(update.os, "name", "nt"):
            update.cleanup_old_executables(self.exe_path)
        self.assertFalse(stale.exists())
        self.assertTrue(unrelated.exists())


if __name__ == "__main__":
    unittest.main()
