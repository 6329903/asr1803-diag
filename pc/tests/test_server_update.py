import unittest

import requests

from asr1803_diag import __version__
from asr1803_diag.config import Config
from asr1803_diag.server import LocalServer
from asr1803_diag.update import UpdateError


class FakeUpdate:
    def __init__(self):
        self.calls = {"check": 0, "download": 0, "progress": 0, "apply": 0}
        self.error = None
        self.payload = {
            "ok": True,
            "configured": True,
            "current": "0.1.4",
            "latest": "v0.1.5",
            "has_update": True,
            "url": "https://github.com/a/b/releases/tag/v0.1.5",
            "name": "0.1.5",
            "notes": "notes",
            "published_at": "2026-12-25T04:00:00Z",
            "assets": [],
            "asset": {
                "name": "asr1803-diag.exe",
                "url": "https://github.com/a/b/releases/download/v0.1.5/asr1803-diag.exe",
                "sha256": "a" * 64,
                "size": 10,
            },
            "installable": True,
            "error": "",
        }
        self.download_result = {
            "ok": True,
            "status": "started",
            "version": "v0.1.5",
        }
        self.progress_payload = {
            "ok": True,
            "phase": "idle",
            "version": "",
            "downloaded": 0,
            "total": 0,
            "percent": None,
            "error": "",
            "ready": False,
            "active": False,
        }
        self.apply_result = {
            "ok": True,
            "status": "restarting",
            "message": "正在更新并重启程序，请稍候…",
        }

    def check(self):
        self.calls["check"] += 1
        return dict(self.payload)

    def download(self):
        self.calls["download"] += 1
        if self.error is not None:
            raise self.error
        return dict(self.download_result)

    def progress(self):
        self.calls["progress"] += 1
        return dict(self.progress_payload)

    def apply(self):
        self.calls["apply"] += 1
        if self.error is not None:
            raise self.error
        return dict(self.apply_result)


class UpdateApiTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeUpdate()
        self.srv = LocalServer(
            Config(),
            device_factory=lambda: None,
            update_manager=self.fake,
        )
        self.base, self.token = self.srv.start()

    def tearDown(self):
        self.srv.stop()

    def h(self):
        return {"X-Local-Token": self.token}

    # -- check ----------------------------------------------------------
    def test_update_check_requires_token(self):
        r = requests.get(self.base + "/api/update/check", timeout=5)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.fake.calls["check"], 0)

    def test_update_check_returns_manager_payload(self):
        r = requests.get(self.base + "/api/update/check", headers=self.h(), timeout=5)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), self.fake.payload)
        self.assertEqual(self.fake.calls["check"], 1)

    def test_update_check_rejects_post(self):
        r = requests.post(self.base + "/api/update/check", headers=self.h(), timeout=5)
        self.assertEqual(r.status_code, 405)
        self.assertEqual(self.fake.calls["check"], 0)

    # -- download -------------------------------------------------------
    def test_update_download_requires_token(self):
        r = requests.post(self.base + "/api/update/download", json={}, timeout=5)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.fake.calls["download"], 0)

    def test_update_download_starts(self):
        r = requests.post(
            self.base + "/api/update/download", headers=self.h(), json={}, timeout=5
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "started")
        self.assertEqual(self.fake.calls["download"], 1)

    def test_update_download_rejects_bad_body(self):
        r = requests.post(self.base + "/api/update/download", headers=self.h(), timeout=5)
        self.assertEqual(r.status_code, 400)
        r = requests.post(
            self.base + "/api/update/download",
            headers={**self.h(), "Content-Type": "application/json"},
            data="not-json",
            timeout=5,
        )
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.fake.calls["download"], 0)

    def test_update_download_maps_update_error(self):
        self.fake.error = UpdateError("更新包正在下载，请稍候")
        r = requests.post(
            self.base + "/api/update/download", headers=self.h(), json={}, timeout=5
        )
        self.assertEqual(r.status_code, 409)
        self.assertFalse(r.json()["ok"])
        self.assertIn("正在下载", r.json()["error"])

    def test_update_download_rejects_get(self):
        r = requests.get(self.base + "/api/update/download", headers=self.h(), timeout=5)
        self.assertEqual(r.status_code, 405)

    # -- progress -------------------------------------------------------
    def test_update_progress_requires_token_and_get(self):
        self.assertEqual(
            requests.get(self.base + "/api/update/progress", timeout=5).status_code, 401
        )
        r = requests.get(
            self.base + "/api/update/progress", headers=self.h(), timeout=5
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), self.fake.progress_payload)
        r = requests.post(
            self.base + "/api/update/progress", headers=self.h(), json={}, timeout=5
        )
        self.assertEqual(r.status_code, 405)

    # -- apply ----------------------------------------------------------
    def test_update_apply_requires_confirm(self):
        for body in ({}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}):
            with self.subTest(body=body):
                r = requests.post(
                    self.base + "/api/update/apply",
                    headers=self.h(),
                    json=body,
                    timeout=5,
                )
                self.assertEqual(r.status_code, 400)
                self.assertTrue(r.json().get("need_confirm"))
        self.assertEqual(self.fake.calls["apply"], 0)

    def test_update_apply_runs_after_confirm(self):
        r = requests.post(
            self.base + "/api/update/apply",
            headers=self.h(),
            json={"confirm": True},
            timeout=5,
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "restarting")
        self.assertEqual(self.fake.calls["apply"], 1)

    def test_update_apply_maps_update_error(self):
        self.fake.error = UpdateError("更新包尚未下载完成")
        r = requests.post(
            self.base + "/api/update/apply",
            headers=self.h(),
            json={"confirm": True},
            timeout=5,
        )
        self.assertEqual(r.status_code, 409)
        self.assertIn("尚未下载", r.json()["error"])

    def test_update_apply_rejects_get(self):
        r = requests.get(self.base + "/api/update/apply", headers=self.h(), timeout=5)
        self.assertEqual(r.status_code, 405)

    def test_overview_reports_version(self):
        r = requests.get(self.base + "/api/overview", headers=self.h(), timeout=5)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["version"], __version__)


class UpdateCheckerFailureTest(unittest.TestCase):
    def test_broken_checker_degrades_gracefully(self):
        def boom():
            raise RuntimeError("boom")

        srv = LocalServer(
            Config(), device_factory=lambda: None, update_checker=boom
        )
        base, token = srv.start()
        try:
            r = requests.get(
                base + "/api/update/check", headers={"X-Local-Token": token}, timeout=5
            )
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertFalse(body["ok"])
            self.assertFalse(body["has_update"])
            self.assertEqual(body["current"], __version__)
            self.assertIn("失败", body["error"])
        finally:
            srv.stop()

    def test_non_dict_checker_result_degrades_gracefully(self):
        srv = LocalServer(
            Config(), device_factory=lambda: None, update_checker=lambda: None
        )
        base, token = srv.start()
        try:
            r = requests.get(
                base + "/api/update/check", headers={"X-Local-Token": token}, timeout=5
            )
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.json()["ok"])
        finally:
            srv.stop()


if __name__ == "__main__":
    unittest.main()
