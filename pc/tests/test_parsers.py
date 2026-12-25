import unittest
from pathlib import Path
from asr1803_diag.parsers import parse_status, status_metrics, parse_psm_elink
from asr1803_diag.device import DeviceError

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "shared" / "fixtures"

class ParsersTest(unittest.TestCase):
    def status(self, **overrides):
        xml = (FIX / "status1_lv01_ok.xml").read_text(encoding="utf-8")
        for tag, value in overrides.items():
            xml = xml.replace(f"<{tag}>-67</{tag}>", f"<{tag}>{value}</{tag}>")
            xml = xml.replace(f"<{tag}>82</{tag}>", f"<{tag}>{value}</{tag}>")
            xml = xml.replace(f"<{tag}>41</{tag}>", f"<{tag}>{value}</{tag}>")
        return parse_status(xml)

    def test_metrics(self):
        m = status_metrics(self.status())
        self.assertEqual(m["imei"], "860000000000001")
        self.assertEqual(m["signal_dbm"], -67)
        self.assertEqual(m["battery_percent"], 82)
        self.assertEqual(m["sim_slot"], 1)

    def test_band_fallback_accepts_real_band(self):
        xml = (FIX / "status1_lv01_ok.xml").read_text(encoding="utf-8")
        xml = xml.replace("<sys_mode>LTE</sys_mode>",
                          "<sys_mode>LTE</sys_mode><Battery_charging>41</Battery_charging>")
        self.assertEqual(status_metrics(parse_status(xml))["band"], "B41")

    def test_band_never_treats_charge_flag_as_band(self):
        xml = (FIX / "status1_lv01_ok.xml").read_text(encoding="utf-8")
        xml = xml.replace("<sys_mode>LTE</sys_mode>",
                          "<sys_mode>LTE</sys_mode><Battery_charging>1</Battery_charging>")
        self.assertEqual(status_metrics(parse_status(xml))["band"], "")

    def test_battery_out_of_range_is_missing(self):
        xml = (FIX / "status1_lv01_ok.xml").read_text(encoding="utf-8")
        xml = xml.replace("<Battery_voltage>82</Battery_voltage>",
                          "<Battery_voltage>3800</Battery_voltage>")
        self.assertIsNone(status_metrics(parse_status(xml))["battery_percent"])

    def test_rejects_doctype(self):
        with self.assertRaises(DeviceError):
            parse_status('<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><status1>&e;</status1>')

    def test_psm_full_and_missing(self):
        d = parse_psm_elink("WMG88.wlan_settings.elink_interval=1800;")
        self.assertEqual(d["interval"], 1800)
        self.assertIsNone(d["limit"])
        self.assertTrue(d["limit_missing"])

    def test_psm_truncated_is_tolerated(self):
        d = parse_psm_elink("WMG88.wlan_settings.elink_limit_speed=0; WMG88.wlan_settings.elink_inter")
        self.assertEqual(d["limit"], 0)
        self.assertTrue(d["interval_missing"])

    # -- extra coverage for the documented fallback priority -----------
    def test_psm_both_keys_present(self):
        d = parse_psm_elink(
            "WMG88.wlan_settings.elink_limit_speed=0;"
            "WMG88.wlan_settings.elink_interval=1440;"
        )
        self.assertEqual(d["limit"], 0)
        self.assertEqual(d["interval"], 1440)
        self.assertFalse(d["limit_missing"])
        self.assertFalse(d["interval_missing"])

    def test_psm_non_config_text_is_rejected(self):
        with self.assertRaises(DeviceError):
            parse_psm_elink("this is not the device configuration")

    def test_rssi_negative_used_when_rsrp_missing(self):
        xml = (FIX / "status1_lv01_ok.xml").read_text(encoding="utf-8")
        xml = xml.replace("<rsrp>-67</rsrp>", "<rssi>-65</rssi>")
        self.assertEqual(status_metrics(parse_status(xml))["signal_dbm"], -65)

    def test_csq_converted_when_no_rsrp_or_rssi(self):
        xml = (FIX / "status1_lv01_ok.xml").read_text(encoding="utf-8")
        xml = xml.replace("<rsrp>-67</rsrp>", "<csq>20</csq>")
        # -113 + 2 * 20
        self.assertEqual(status_metrics(parse_status(xml))["signal_dbm"], -73)

    def test_parse_status_shape(self):
        status = parse_status((FIX / "status1_lv01_ok.xml").read_text(encoding="utf-8"))
        self.assertEqual(status["sysinfo"]["device_name"], "ASR1803")
        self.assertEqual(status["wan"]["SN"], "SNTEST0001")
        self.assertEqual(status["wlan"], {})
        self.assertEqual(status["lan"], {})
        self.assertEqual(status["device_management"], {})
        self.assertEqual(status["statistics"], {})

    # -- ASR 管理后台 / RGW firmware ------------------------------------

    def rgw_xml(self):
        return (FIX / "status1_rgw_ok.xml").read_text(encoding="utf-8")

    def test_rgw_metrics(self):
        m = status_metrics(parse_status(self.rgw_xml()))
        self.assertEqual(m["imei"], "860000000000001")
        self.assertEqual(m["sn"], "SNTEST0001")
        self.assertEqual(m["iccid"], "89860000000000000001")
        self.assertEqual(m["operator"], "China Mobile")
        self.assertEqual(m["band"], "B41")
        self.assertEqual(m["signal_dbm"], -75)
        self.assertEqual(m["signal_bars"], 5)
        self.assertEqual(m["battery_percent"], 82)
        self.assertEqual(m["battery_charging"], "1")
        self.assertEqual(m["sim_slot"], 1)
        self.assertEqual(m["connected_devices"], 2)
        self.assertEqual(m["uptime_seconds"], 183845)
        self.assertEqual(m["traffic_gb"], 1.5)
        self.assertEqual(m["fw_version"], "ASR1803_RGW_V1.1")
        self.assertEqual(m["hw_version"], "HW_RGW_01")

    def test_rgw_shape_keeps_sections(self):
        status = parse_status(self.rgw_xml())
        self.assertEqual(status["lan"]["run_days"], "2")
        self.assertEqual(status["device_management"]["nr_connected_dev"], "2")
        self.assertEqual(status["statistics"]["rx_byte_all"], "1073741824")
        self.assertEqual(status["sysinfo"]["version_num"], "ASR1803_RGW_V1.1")
        self.assertEqual(status["wlan"], {})

    def test_empty_isp_name_falls_back_to_network_name(self):
        # Real LV01 status1 carries <ISP_name/> empty before network_name.
        xml = self.rgw_xml().replace(
            "<network_name>China Mobile</network_name>",
            "<ISP_name/><network_name>China Mobile</network_name>",
        )
        self.assertEqual(
            status_metrics(parse_status(xml))["operator"], "China Mobile"
        )

    def test_rgw_signal_bars_thresholds(self):
        base = self.rgw_xml()
        cases = [
            (10, 0), (24, 0), (25, 2), (33, 2), (34, 3), (42, 3),
            (43, 4), (54, 4), (55, 5), (97, 5),
        ]
        for rssi, bars in cases:
            with self.subTest(rssi=rssi):
                xml = base.replace("<rssi>65</rssi>", f"<rssi>{rssi}</rssi>")
                m = status_metrics(parse_status(xml))
                self.assertEqual(m["signal_bars"], bars)
                self.assertEqual(m["signal_dbm"], rssi - 140)
        out_of_range = base.replace("<rssi>65</rssi>", "<rssi>98</rssi>")
        m = status_metrics(parse_status(out_of_range))
        self.assertIsNone(m["signal_bars"])
        self.assertIsNone(m["signal_dbm"])

    def test_rgw_battery_requires_connection(self):
        base = self.rgw_xml()
        disconnected = base.replace(
            "<Battery_connect>1</Battery_connect>",
            "<Battery_connect>0</Battery_connect>",
        )
        off = status_metrics(parse_status(disconnected))
        self.assertIsNone(off["battery_percent"])
        self.assertEqual(off["battery_charging"], "")
        full = base.replace(
            "<Battery_charge>1</Battery_charge>", "<Battery_charge>2</Battery_charge>"
        )
        on = status_metrics(parse_status(full))
        self.assertEqual(on["battery_percent"], 82)
        self.assertEqual(on["battery_charging"], "2")

    def test_rgw_traffic_handles_values_above_two_gib(self):
        xml = self.rgw_xml().replace(
            "<rx_byte_all>1073741824</rx_byte_all>",
            "<rx_byte_all>5368709120</rx_byte_all>",
        ).replace(
            "<tx_byte_all>536870912</tx_byte_all>", "<tx_byte_all>0</tx_byte_all>"
        )
        self.assertEqual(status_metrics(parse_status(xml))["traffic_gb"], 5.0)

    def test_rgw_rejects_wrong_root_and_missing_wan(self):
        with self.assertRaises(DeviceError):
            parse_status("<foo><wan><IMEI>1</IMEI></wan></foo>")
        with self.assertRaises(DeviceError):
            parse_status("<RGW><sysinfo><version_num>x</version_num></sysinfo></RGW>")


if __name__ == "__main__":
    unittest.main()
