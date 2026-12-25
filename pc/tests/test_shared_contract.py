import json, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHARED = ROOT / "shared"

class SharedContractTest(unittest.TestCase):
    def load(self, rel):
        return json.loads((SHARED / rel).read_text(encoding="utf-8"))

    def test_thresholds_and_defaults(self):
        r = self.load("rules.json")
        t = r["thresholds"]
        self.assertEqual((t["signal_pass_dbm"], t["signal_info_dbm"]), (-75, -95))
        self.assertEqual((t["battery_pass_percent"], t["battery_warn_percent"]), (30, 10))
        self.assertEqual(t["interval_pass_minutes"], 1440)
        self.assertEqual(r["connectivity"]["default_host"], "223.5.5.5")
        self.assertEqual(r["connectivity"]["default_port"], 443)
        self.assertEqual(r["connectivity"]["timeout_ms"], 4000)

    def test_labels_cover_all_items(self):
        r = self.load("rules.json")
        self.assertEqual(
            [i for i in r["items"]],
            ["status_read", "config_read", "device", "sn", "iccid",
             "signal", "battery", "limit", "interval", "sim", "connectivity"])

    def test_expected_golden_scenarios(self):
        fail = self.load("expected/selfcheck_fail_config_unread.json")
        warn = self.load("expected/selfcheck_warn_config_unread.json")
        ids = ["status_read", "config_read", "device", "sn", "iccid",
               "signal", "battery", "limit", "interval", "sim"]
        self.assertEqual([i["id"] for i in fail["items"]], ids)
        self.assertEqual([i["id"] for i in warn["items"]], ids)
        self.assertEqual(fail["status"], "fail")
        self.assertIn("另有配置未读取", fail["summary"])
        self.assertEqual(warn["status"], "warn")
        self.assertIn("配置未读取到，不代表设备异常", warn["summary"])
        self.assertEqual({i["id"]: i for i in fail["items"]}["battery"]["value"], "5%")
        self.assertEqual({i["id"]: i for i in warn["items"]}["battery"]["value"], "20%")

    def test_expected_ok_scenario(self):
        e = self.load("expected/selfcheck_ok.json")
        self.assertEqual(e["status"], "pass")
        self.assertEqual(e["summary"], "未发现异常，设备状态正常")
        self.assertEqual([i["id"] for i in e["items"]],
                         ["status_read", "device", "sn", "iccid", "signal",
                          "battery", "limit", "interval", "sim"])
        by_id = {i["id"]: i for i in e["items"]}
        self.assertEqual(by_id["signal"]["value"], "-67 dBm（优）")
        self.assertEqual(by_id["battery"]["value"], "82%")
        self.assertEqual(by_id["limit"]["value"], "未读取到（正常，未限速）")
        self.assertEqual(by_id["interval"]["value"], "1800 分钟")
        self.assertEqual(by_id["sim"]["value"], "SIM 卡 1")
