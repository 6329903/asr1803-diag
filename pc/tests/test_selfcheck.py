import json, unittest
from pathlib import Path

from asr1803_diag import device as device_module
from asr1803_diag.device import DeviceClient, DeviceError
from asr1803_diag.selfcheck import run_selfcheck
from tests.fake_device import FakeDevice as DeviceServer

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "shared" / "fixtures"
EXPECTED = ROOT / "shared" / "expected"
RULES = json.loads((ROOT / "shared" / "rules.json").read_text(encoding="utf-8"))
STATUS_OK = (FIX / "status1_lv01_ok.xml").read_text(encoding="utf-8")
PSM_OK = (FIX / "mifi_device_lv01_ok.cfg").read_text(encoding="utf-8")

class FakeDevice:
    def __init__(self, status_xml=STATUS_OK, psm=PSM_OK, psm_error=False):
        self.status_xml, self.psm, self.psm_error = status_xml, psm, psm_error
    def fetch_status_xml(self): return self.status_xml
    def export_psm(self):
        if self.psm_error: raise DeviceError("psm failed")
        return self.psm

def xml(**repl):
    s = STATUS_OK
    for k, v in repl.items():
        s = s.replace(f"<{k}>-67</{k}>", f"<{k}>{v}</{k}>")
        s = s.replace(f"<{k}>82</{k}>", f"<{k}>{v}</{k}>")
        s = s.replace(f"<{k}>1</{k}>", f"<{k}>{v}</{k}>")
    return s

class SelfCheckTest(unittest.TestCase):
    def assert_golden(self, result, expected_name):
        expected = json.loads((EXPECTED / expected_name).read_text(encoding="utf-8"))
        self.assertEqual(result["status"], expected["status"])
        self.assertEqual(result["summary"], expected["summary"])
        got = [
            (item["id"], item["label"], item["status"], item["value"])
            for item in result["items"]
        ]
        want = [
            (item["id"], item["label"], item["status"], item["value"])
            for item in expected["items"]
        ]
        self.assertEqual(got, want)

    def test_ok_matches_shared_expected(self):
        result = run_selfcheck(FakeDevice(), RULES)
        self.assert_golden(result, "selfcheck_ok.json")

    def test_rgw_ok_matches_shared_expected(self):
        status_xml = (FIX / "status1_rgw_ok.xml").read_text(encoding="utf-8")
        result = run_selfcheck(FakeDevice(status_xml=status_xml), RULES)
        self.assert_golden(result, "selfcheck_rgw_ok.json")
        device = result["device"]
        self.assertEqual(device["operator"], "China Mobile")
        self.assertEqual(device["signal_dbm"], -75)
        self.assertEqual(device["battery_percent"], 82)
        self.assertEqual(device["band"], "B41")

    def test_fail_config_unread_matches_shared_expected(self):
        status_xml = (FIX / "status1_lv01_battery_fail.xml").read_text(encoding="utf-8")
        result = run_selfcheck(FakeDevice(status_xml, psm_error=True), RULES)
        self.assert_golden(result, "selfcheck_fail_config_unread.json")

    def test_warn_config_unread_matches_shared_expected(self):
        status_xml = (FIX / "status1_lv01_battery_warn.xml").read_text(encoding="utf-8")
        result = run_selfcheck(FakeDevice(status_xml, psm_error=True), RULES)
        self.assert_golden(result, "selfcheck_warn_config_unread.json")

    def test_signal_and_battery_bands(self):
        cases = [(-67, "pass"), (-84, "info"), (-100, "fail")]
        for dbm, status in cases:
            result = run_selfcheck(FakeDevice(xml(rsrp=dbm)), RULES)
            item = {i["id"]: i for i in result["items"]}["signal"]
            self.assertEqual(item["status"], status)
        for pct, status in [(82, "pass"), (20, "warn"), (5, "fail")]:
            result = run_selfcheck(FakeDevice(xml(Battery_voltage=pct)), RULES)
            item = {i["id"]: i for i in result["items"]}["battery"]
            self.assertEqual(item["status"], status)

    def test_connectivity_item_optional_and_warn_only(self):
        baseline = run_selfcheck(FakeDevice(), RULES)
        self.assertNotIn("connectivity", [i["id"] for i in baseline["items"]])
        result = run_selfcheck(FakeDevice(), RULES,
                               probe=lambda: {"ok": False, "ms": 4000, "reason": "timeout"})
        item = {i["id"]: i for i in result["items"]}["connectivity"]
        self.assertEqual(item["status"], "warn")
        self.assertEqual(item["value"], "4000 ms（timeout）")
        self.assertEqual(result["status"], "warn")

    def test_connectivity_pass_branch(self):
        result = run_selfcheck(FakeDevice(), RULES,
                               probe=lambda: {"ok": True, "ms": 123, "reason": ""})
        item = {i["id"]: i for i in result["items"]}["connectivity"]
        self.assertEqual(item["status"], "pass")
        self.assertEqual(item["value"], "123 ms")
        self.assertEqual(result["status"], "pass")

    def test_psm_missing_keys_are_pass(self):
        result = run_selfcheck(FakeDevice(), RULES)
        items = {i["id"]: i for i in result["items"]}
        self.assertEqual(items["limit"]["status"], "pass")
        self.assertEqual(items["limit"]["value"], "未读取到（正常，未限速）")

    def test_status_read_failure_has_priority_over_config_unread(self):
        result = run_selfcheck(FakeDevice("<html></html>", psm_error=True), RULES)
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["summary"], "设备状态读取失败，请连接设备后重试")
        ids = [i["id"] for i in result["items"]]
        self.assertIn("config_read", ids)
        self.assertEqual({i["status"] for i in result["items"] if i["id"] == "config_read"}, {"unknown"})

    def test_checked_at_is_utc_z(self):
        result = run_selfcheck(FakeDevice(), RULES)
        self.assertRegex(result["checked_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_unknown_exceptions_propagate(self):
        class ExplodingDevice:
            def fetch_status_xml(self): raise RuntimeError("programming error")
            def export_psm(self): return ""
        with self.assertRaises(RuntimeError):
            run_selfcheck(ExplodingDevice(), RULES)


class NotADeviceSelfCheckTest(unittest.TestCase):
    """Design §6.7: a home router must yield the not-device presentation and
    must never receive credentials through the primary self-check flow."""

    def setUp(self):
        device_module._reset_state()
        self.fake = DeviceServer().start()
        self.fake.login_html = True
        self.fake.status_without_auth = 404
        self.client = DeviceClient(self.fake.base_url)

    def tearDown(self):
        self.client.close()
        self.fake.stop()
        device_module._reset_state()

    def test_not_device_item_summary_and_no_login(self):
        result = run_selfcheck(self.client, RULES)
        self.assertEqual(result["status"], "fail")
        self.assertEqual(
            result["summary"], RULES["messages"]["summary.not_device"]
        )
        self.assertEqual(
            [(item["id"], item["status"], item["value"]) for item in result["items"]],
            [("status_read", "fail", "未识别的设备")],
        )
        self.assertEqual(
            result["items"][0]["next_action"],
            "这不是已识别的随身WiFi设备，未发送账号密码",
        )
        self.assertEqual(self.fake.login_count, 0)
        self.assertEqual(self.fake.status_auths, [])

if __name__ == "__main__":
    unittest.main()
