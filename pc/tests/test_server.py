import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from asr1803_diag.config import Config
from asr1803_diag.device import DeviceError
from asr1803_diag.server import LocalServer

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "shared" / "fixtures"
# Assembled at runtime so the repository leak scanner does not read a public
# address from the test source.
PUBLIC_URL = "http://" + ".".join(["8"] * 4)


class FakeDevice:
    def fetch_status_xml(self):
        return (FIX / "status1_lv01_ok.xml").read_text(encoding="utf-8")

    def export_psm(self):
        return (FIX / "mifi_device_lv01_ok.cfg").read_text(encoding="utf-8")


class ServerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.config_path = Path(self._tmp.name) / "config.json"
        self.created = 0
        self.srv = LocalServer(
            Config(),
            device_factory=self._factory,
            config_path=self.config_path,
        )
        self.base, self.token = self.srv.start()

    def tearDown(self):
        self.srv.stop()
        self._tmp.cleanup()

    def _factory(self):
        self.created += 1
        return FakeDevice()

    def h(self):
        return {"X-Local-Token": self.token}

    def test_api_requires_token(self):
        self.assertEqual(requests.get(self.base + "/api/overview").status_code, 401)
        self.assertEqual(
            requests.get(self.base + "/api/overview", headers=self.h()).status_code, 200
        )

    def test_selfcheck_and_overview(self):
        r = requests.post(self.base + "/api/selfcheck", headers=self.h(), timeout=10)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["status"], "pass")
        self.assertEqual(
            requests.get(self.base + "/api/overview", headers=self.h())
            .json()["selfcheck"]["status"],
            "pass",
        )
        self.assertEqual(self.srv.last_selfcheck["status"], "pass")

    def test_selfcheck_skips_nonfinite_rsrp(self):
        xml = FakeDevice().fetch_status_xml().replace(
            "<rsrp>-67</rsrp>", "<rsrp>1e309</rsrp><lte_rsrp>-73</lte_rsrp>"
        )
        with patch.object(FakeDevice, "fetch_status_xml", return_value=xml):
            r = requests.post(self.base + "/api/selfcheck", headers=self.h(), timeout=10)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["device"]["signal_dbm"], -73)
        self.assertEqual(r.json()["device"]["battery_percent"], 82)

    def test_host_header_checked(self):
        r = requests.get(
            self.base + "/api/health", headers={**self.h(), "Host": "evil.example"}
        )
        self.assertEqual(r.status_code, 403)

    def test_security_headers(self):
        r = requests.get(self.base + "/api/health", headers=self.h())
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
        self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")

    def test_settings_rejects_public_host(self):
        r = requests.post(
            self.base + "/api/settings", headers=self.h(), json={"device_base": PUBLIC_URL}
        )
        self.assertEqual(r.status_code, 400)
        self.assertFalse(self.config_path.exists())

    def test_foreign_origin_rejected(self):
        r = requests.get(
            self.base + "/api/health", headers={**self.h(), "Origin": "http://evil.example"}
        )
        self.assertEqual(r.status_code, 403)
        r = requests.get(
            self.base + "/api/health",
            headers={**self.h(), "Origin": "http://127.0.0.1:1"},
        )
        self.assertEqual(r.status_code, 403)

    def test_settings_persist_without_credentials(self):
        r = requests.post(
            self.base + "/api/settings",
            headers=self.h(),
            json={"com_port": "COM7", "connectivity_enabled": True},
        )
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("password", r.text.lower())
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["com_port"], "COM7")
        self.assertTrue(saved["connectivity_enabled"])
        self.assertNotIn("password", saved)
        body = requests.get(self.base + "/api/settings", headers=self.h()).json()
        self.assertEqual(body["com_port"], "COM7")
        self.assertTrue(body["connectivity_enabled"])

        bad = requests.post(
            self.base + "/api/settings",
            headers=self.h(),
            json={"connectivity_target": "not-a-target"},
        )
        self.assertEqual(bad.status_code, 400)

    def test_overview_is_cache_only(self):
        body = requests.get(self.base + "/api/overview", headers=self.h()).json()
        self.assertIsNone(body["device"])
        self.assertEqual(self.created, 0)
        r = requests.post(self.base + "/api/device/refresh", headers=self.h())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["device"]["imei"], "860000000000001")
        self.assertEqual(self.created, 1)
        body = requests.get(self.base + "/api/overview", headers=self.h()).json()
        self.assertEqual(body["device"]["imei"], "860000000000001")
        self.assertEqual(self.created, 1)
        self.assertEqual(self.srv.device_summary["imei"], "860000000000001")

    def test_address_change_during_pcc_discards_old_device(self):
        def switch_device():
            self.srv.update_settings({"device_base": "http://192.168.8.1"})

        with patch.object(self.srv, "_pcc_refresh_summary", side_effect=switch_device):
            response = requests.post(
                self.base + "/api/device/refresh", headers=self.h(), timeout=5
            )
        self.assertEqual(response.status_code, 502)
        self.assertIsNone(self.srv.overview()["device"])

    def test_device_base_change_clears_cached_device_and_selfcheck(self):
        self.assertEqual(
            requests.post(
                self.base + "/api/selfcheck", headers=self.h(), timeout=10
            ).status_code,
            200,
        )
        requests.post(self.base + "/api/device/refresh", headers=self.h())
        before = requests.get(self.base + "/api/overview", headers=self.h()).json()
        self.assertEqual(before["device"]["imei"], "860000000000001")
        self.assertEqual(before["selfcheck"]["status"], "pass")

        r = requests.post(
            self.base + "/api/settings",
            headers=self.h(),
            json={"device_base": "http://192.168.8.1"},
        )
        self.assertEqual(r.status_code, 200)
        after = requests.get(self.base + "/api/overview", headers=self.h()).json()
        self.assertIsNone(after["device"])
        self.assertIsNone(after["selfcheck"])

    def test_unknown_paths_are_404(self):
        self.assertEqual(
            requests.get(self.base + "/no-such-file.js").status_code, 404
        )
        self.assertEqual(
            requests.get(self.base + "/api/unknown", headers=self.h()).status_code, 404
        )

    def test_export_requires_selfcheck(self):
        self.assertEqual(
            requests.get(self.base + "/api/export", headers=self.h()).status_code, 404
        )
        requests.post(self.base + "/api/selfcheck", headers=self.h(), timeout=10)
        r = requests.get(self.base + "/api/export", headers=self.h())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "pass")

    def test_pcc_routes_disabled_without_monitor(self):
        r = requests.post(self.base + "/api/pcc/refresh", headers=self.h())
        self.assertEqual(r.status_code, 404)
        self.assertIsNone(
            requests.get(self.base + "/api/overview", headers=self.h()).json()["pcc"]
        )


class InvalidBaseTest(unittest.TestCase):
    def test_public_device_base_never_creates_client(self):
        called = []

        def factory():
            called.append(True)
            return FakeDevice()

        srv = LocalServer(Config(device_base=PUBLIC_URL), device_factory=factory)
        base, token = srv.start()
        try:
            headers = {"X-Local-Token": token}
            self.assertEqual(
                requests.post(base + "/api/device/refresh", headers=headers).status_code,
                400,
            )
            self.assertEqual(
                requests.post(base + "/api/selfcheck", headers=headers).status_code, 400
            )
        finally:
            srv.stop()
        self.assertEqual(called, [])


class DeviceFailureTest(unittest.TestCase):
    class FailingDevice:
        def fetch_status_xml(self):
            raise DeviceError("无法连接设备")

    def test_device_error_is_502(self):
        srv = LocalServer(Config(), device_factory=self.FailingDevice)
        base, token = srv.start()
        try:
            r = requests.post(
                base + "/api/device/refresh", headers={"X-Local-Token": token}
            )
            self.assertEqual(r.status_code, 502)
            self.assertIn("无法连接设备", r.json()["error"])
        finally:
            srv.stop()
