import unittest

import requests

from asr1803_diag.config import Config
from asr1803_diag.driver import DriverError
from asr1803_diag.server import LocalServer


class FakeDriver:
    def __init__(self):
        self.install_calls = 0
        self.install_error = None
        self.install_result = {
            "ok": True,
            "status": "started",
            "message": "已启动",
        }
        self.status_payload = {
            "ok": True,
            "platform": "win32",
            "status": "missing",
            "installed": False,
            "port": "",
            "port_desc": "",
            "driver_desc": "",
            "installing": False,
            "can_install": True,
            "result": "",
            "result_message": "",
            "message": "未检测到设备驱动",
            "log": "",
        }

    def status(self):
        return dict(self.status_payload)

    def install(self):
        self.install_calls += 1
        if self.install_error is not None:
            raise self.install_error
        return dict(self.install_result)


class DriverApiTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDriver()
        self.srv = LocalServer(
            Config(),
            device_factory=lambda: None,
            driver=self.fake,
        )
        self.base, self.token = self.srv.start()

    def tearDown(self):
        self.srv.stop()

    def h(self):
        return {"X-Local-Token": self.token}

    def test_status_requires_token(self):
        self.assertEqual(
            requests.get(self.base + "/api/driver/status", timeout=5).status_code, 401
        )
        r = requests.get(self.base + "/api/driver/status", headers=self.h(), timeout=5)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), self.fake.status_payload)

    def test_status_rejects_post(self):
        r = requests.post(self.base + "/api/driver/status", headers=self.h(), timeout=5)
        self.assertEqual(r.status_code, 405)

    def test_install_requires_token(self):
        r = requests.post(
            self.base + "/api/driver/install", json={"confirm": True}, timeout=5
        )
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.fake.install_calls, 0)

    def test_install_requires_confirm(self):
        for body in ({}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}):
            with self.subTest(body=body):
                r = requests.post(
                    self.base + "/api/driver/install", headers=self.h(), json=body, timeout=5
                )
                self.assertEqual(r.status_code, 400)
                self.assertTrue(r.json().get("need_confirm"))
        self.assertEqual(self.fake.install_calls, 0)

    def test_install_rejects_empty_or_bad_json(self):
        r = requests.post(self.base + "/api/driver/install", headers=self.h(), timeout=5)
        self.assertEqual(r.status_code, 400)
        r = requests.post(
            self.base + "/api/driver/install",
            headers={**self.h(), "Content-Type": "application/json"},
            data="not-json",
            timeout=5,
        )
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.fake.install_calls, 0)

    def test_install_starts_after_confirm(self):
        r = requests.post(
            self.base + "/api/driver/install",
            headers=self.h(),
            json={"confirm": True},
            timeout=5,
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        self.assertEqual(self.fake.install_calls, 1)

    def test_install_maps_driver_error_status(self):
        self.fake.install_error = DriverError(
            "驱动安装已在进行中，请等待当前安装结束",
            kind="installing",
            status_code=409,
        )
        r = requests.post(
            self.base + "/api/driver/install",
            headers=self.h(),
            json={"confirm": True},
            timeout=5,
        )
        self.assertEqual(r.status_code, 409)
        body = r.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["status"], "installing")
        self.assertIn("进行中", body["error"])

    def test_install_rejects_get(self):
        r = requests.get(self.base + "/api/driver/install", headers=self.h(), timeout=5)
        self.assertEqual(r.status_code, 405)


if __name__ == "__main__":
    unittest.main()
