"""Local API coverage for the PCC routes and the connectivity probe wiring.

A real, disabled :class:`PccMonitor` covers the degraded (no pyserial) path; a
small recording fake covers route dispatch, and the connectivity probe is
patched so no real network target is contacted.
"""

import unittest
from pathlib import Path
from unittest import mock

import requests

from asr1803_diag import pcc as pcc_module
from asr1803_diag.config import Config
from asr1803_diag.pcc import PccMonitor
from asr1803_diag.server import LocalServer

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "shared" / "fixtures"


class FakeDevice:
    def fetch_status_xml(self):
        return (FIX / "status1_lv01_ok.xml").read_text(encoding="utf-8")

    def export_psm(self):
        return (FIX / "mifi_device_lv01_ok.cfg").read_text(encoding="utf-8")


class RecordingMonitor:
    def __init__(self):
        self.refreshed = 0
        self.visible = None
        self.state_value = {
            "ok": True,
            "enabled": True,
            "port": "COM7",
            "error": "",
            "checked_at": "",
            "latest": {},
        }

    def refresh(self):
        self.refreshed += 1

    def set_visible(self, visible):
        self.visible = visible

    def state(self):
        return dict(self.state_value)


class ServerPccTest(unittest.TestCase):
    def setUp(self):
        with mock.patch.object(
            pcc_module, "_serial_components", return_value=(None, None)
        ):
            self.pcc = PccMonitor(Config())
        self.srv = LocalServer(Config(), pcc=self.pcc, device_factory=FakeDevice)
        self.base, self.token = self.srv.start()

    def tearDown(self):
        self.srv.stop()

    def h(self):
        return {"X-Local-Token": self.token}

    def test_pcc_state_in_overview(self):
        body = requests.get(self.base + "/api/overview", headers=self.h()).json()
        self.assertIn("pcc", body)
        self.assertFalse(body["pcc"]["enabled"])

    def test_refresh_returns_state(self):
        r = requests.post(self.base + "/api/pcc/refresh", headers=self.h())
        self.assertEqual(r.status_code, 200)
        self.assertIn("latest", r.json()["pcc"])


class ServerPccRoutesTest(unittest.TestCase):
    def setUp(self):
        self.monitor = RecordingMonitor()
        self.srv = LocalServer(Config(), pcc=self.monitor, device_factory=FakeDevice)
        self.base, self.token = self.srv.start()

    def tearDown(self):
        self.srv.stop()

    def h(self):
        return {"X-Local-Token": self.token}

    def test_refresh_calls_monitor_refresh(self):
        r = requests.post(self.base + "/api/pcc/refresh", headers=self.h())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.monitor.refreshed, 1)
        self.assertEqual(r.json()["pcc"]["port"], "COM7")

    def test_visible_route_sets_visibility(self):
        r = requests.post(
            self.base + "/api/pcc/visible", headers=self.h(), json={"visible": True}
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(self.monitor.visible)
        r = requests.post(
            self.base + "/api/pcc/visible", headers=self.h(), json={"visible": False}
        )
        self.assertEqual(r.status_code, 200)
        self.assertFalse(self.monitor.visible)

    def test_visible_requires_boolean(self):
        r = requests.post(
            self.base + "/api/pcc/visible", headers=self.h(), json={"visible": "yes"}
        )
        self.assertEqual(r.status_code, 400)

    def test_overview_survives_monitor_failure(self):
        class BrokenMonitor:
            def state(self):
                raise RuntimeError("monitor exploded")

        srv = LocalServer(Config(), pcc=BrokenMonitor(), device_factory=FakeDevice)
        base, token = srv.start()
        try:
            with self.assertLogs("asr1803_diag", level="ERROR"):
                r = requests.get(
                    base + "/api/overview", headers={"X-Local-Token": token}
                )
        finally:
            srv.stop()
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["pcc"])


class ServerRefreshPccTest(unittest.TestCase):
    OK_STATE = {
        "ok": True,
        "enabled": True,
        "port": "COM7",
        "error": "",
        "checked_at": "2026-12-25T05:00:00Z",
        "latest": {
            "cid": 1,
            "qci": 6,
            "dl_kbps": 100000,
            "ul_kbps": 100000,
            "requested_qci": 6,
            "tft": None,
            "tier": "100M 档",
            "raw": "+CGEQOSRDP: 1,6,100000,100000",
            "carrier": "",
        },
    }

    class PollingMonitor:
        def __init__(self, state=None, error=None):
            self.state_value = state
            self.error = error
            self.polls = 0

        def poll_once(self):
            self.polls += 1
            if self.error is not None:
                raise self.error
            return dict(self.state_value)

        def state(self):
            return {"ok": False, "enabled": True, "port": None,
                    "error": "", "checked_at": "", "latest": {}}

    def test_refresh_reads_pcc_and_attaches_to_device(self):
        monitor = self.PollingMonitor(self.OK_STATE)
        srv = LocalServer(Config(), pcc=monitor, device_factory=FakeDevice)
        base, token = srv.start()
        try:
            r = requests.post(
                base + "/api/device/refresh",
                headers={"X-Local-Token": token},
                timeout=10,
            )
            self.assertEqual(r.status_code, 200)
            device = r.json()["device"]
            self.assertEqual(device["imei"], "860000000000001")
            self.assertEqual(
                device["pcc"],
                {
                    "ok": True,
                    "port": "COM7",
                    "cid": 1,
                    "qci": 6,
                    "requested_qci": 6,
                    "dl_kbps": 100000,
                    "ul_kbps": 100000,
                    "tier": "100M 档",
                    "raw": "+CGEQOSRDP: 1,6,100000,100000",
                },
            )
            self.assertEqual(monitor.polls, 1)
            overview = requests.get(
                base + "/api/overview", headers={"X-Local-Token": token}
            ).json()
            self.assertEqual(overview["device"]["pcc"]["qci"], 6)
        finally:
            srv.stop()

    def test_refresh_without_pcc_omits_pcc_field(self):
        failed = {"ok": False, "enabled": True, "port": "COM7",
                  "error": "AT 串口 COM7 被其他程序占用",
                  "checked_at": "", "latest": {}}
        for monitor in (None, self.PollingMonitor(failed)):
            with self.subTest(monitor=monitor):
                srv = LocalServer(Config(), pcc=monitor, device_factory=FakeDevice)
                base, token = srv.start()
                try:
                    r = requests.post(
                        base + "/api/device/refresh",
                        headers={"X-Local-Token": token},
                        timeout=10,
                    )
                    self.assertEqual(r.status_code, 200)
                    device = r.json()["device"]
                    self.assertEqual(device["imei"], "860000000000001")
                    self.assertNotIn("pcc", device)
                finally:
                    srv.stop()

    def test_refresh_survives_pcc_poll_failure(self):
        monitor = self.PollingMonitor(error=RuntimeError("serial exploded"))
        srv = LocalServer(Config(), pcc=monitor, device_factory=FakeDevice)
        base, token = srv.start()
        try:
            with self.assertLogs("asr1803_diag", level="ERROR"):
                r = requests.post(
                    base + "/api/device/refresh",
                    headers={"X-Local-Token": token},
                    timeout=10,
                )
            self.assertEqual(r.status_code, 200)
            self.assertNotIn("pcc", r.json()["device"])
        finally:
            srv.stop()


class ServerConnectivityTest(unittest.TestCase):
    def start(self, config):
        srv = LocalServer(config, device_factory=FakeDevice)
        base, token = srv.start()
        self.addCleanup(srv.stop)
        return base, token

    def test_selfcheck_without_connectivity_has_no_probe(self):
        base, token = self.start(Config())
        with mock.patch(
            "asr1803_diag.server.probe_device_network"
        ) as probe:
            r = requests.post(
                base + "/api/selfcheck",
                headers={"X-Local-Token": token},
                timeout=10,
            )
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(
            "connectivity", [item["id"] for item in r.json()["items"]]
        )
        probe.assert_not_called()

    def test_selfcheck_with_connectivity_uses_probe(self):
        base, token = self.start(Config(connectivity_enabled=True))
        with mock.patch(
            "asr1803_diag.server.probe_device_network",
            return_value={"ok": True, "ms": 12, "reason": ""},
        ) as probe:
            r = requests.post(
                base + "/api/selfcheck",
                headers={"X-Local-Token": token},
                timeout=10,
            )
        self.assertEqual(r.status_code, 200)
        item = {item["id"]: item for item in r.json()["items"]}["connectivity"]
        self.assertEqual(item["status"], "pass")
        self.assertIn("12", item["value"])
        probe.assert_called_once()


if __name__ == "__main__":
    unittest.main()
