package com.asr1803.diag;

import org.junit.Test;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.Map;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

public class DeviceParsersTest {
    private String fixture(String name) throws Exception {
        try (InputStream in = getClass().getResourceAsStream("/fixtures/" + name)) {
            assertNotNull(in);
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    private String ok() throws Exception {
        return fixture("status1_lv01_ok.xml");
    }

    private String rgw() throws Exception {
        return fixture("status1_rgw_ok.xml");
    }

    @Test
    public void metrics() throws Exception {
        Map<String, Object> m = DeviceParsers.statusMetrics(DeviceParsers.parseStatus(ok()));
        assertEquals("860000000000001", m.get("imei"));
        assertEquals("SNTEST0001", m.get("sn"));
        assertEquals("89860000000000000001", m.get("iccid"));
        assertEquals("中国移动", m.get("operator"));
        assertEquals("", m.get("band"));
        assertEquals(-67, m.get("signal_dbm"));
        assertEquals(82, m.get("battery_percent"));
        assertEquals(1, m.get("sim_slot"));
    }

    @Test
    public void rgwMetricsMatchPc() throws Exception {
        Map<String, Object> m = DeviceParsers.statusMetrics(DeviceParsers.parseStatus(rgw()));
        assertEquals("860000000000001", m.get("imei"));
        assertEquals("SNTEST0001", m.get("sn"));
        assertEquals("89860000000000000001", m.get("iccid"));
        assertEquals("China Mobile", m.get("operator"));
        assertEquals("B41", m.get("band"));
        assertEquals(-75, m.get("signal_dbm"));
        assertEquals(82, m.get("battery_percent"));
        assertEquals(1, m.get("sim_slot"));
    }

    @Test
    public void rgwCellularIsFlattenedAndWlanIsOptional() throws Exception {
        Map<String, Object> status = DeviceParsers.parseStatus(rgw());
        Map<?, ?> wan = (Map<?, ?>) status.get("wan");
        assertEquals("65", wan.get("rssi"));
        Map<?, ?> sysinfo = (Map<?, ?>) status.get("sysinfo");
        assertEquals("ASR1803_RGW_V1.1", sysinfo.get("version_num"));
        assertTrue(((Map<?, ?>) status.get("wlan")).isEmpty());
    }

    @Test
    public void rgwMissingWanIsRejected() {
        expectDeviceException("<RGW><sysinfo><version_num>x</version_num></sysinfo></RGW>");
    }

    @Test
    public void emptyTagsAreSkippedAndOperatorFallsBackToNetworkName() throws Exception {
        String xml = ok().replace("<ISP_name>中国移动</ISP_name>",
                "<ISP_name></ISP_name><network_name>中国联通</network_name>");
        Map<String, Object> m = DeviceParsers.statusMetrics(DeviceParsers.parseStatus(xml));
        assertEquals("中国联通", m.get("operator"));
    }

    @Test
    public void rssiIndexZeroToNinetySevenMapsToDbm() throws Exception {
        String xml = ok().replace("<rsrp>-67</rsrp>", "<rssi>65</rssi>");
        assertEquals(-75, DeviceParsers.statusMetrics(DeviceParsers.parseStatus(xml)).get("signal_dbm"));
    }

    @Test
    public void batteryConnectNotOneSuppressesPercent() throws Exception {
        String xml = ok().replace("<sys_mode>LTE</sys_mode>",
                "<sys_mode>LTE</sys_mode><Battery_connect>0</Battery_connect>");
        assertNull(DeviceParsers.statusMetrics(DeviceParsers.parseStatus(xml)).get("battery_percent"));
    }

    @Test
    public void simSlotFallsBackToSimSlotTag() throws Exception {
        String xml = ok().replace("<version_flag>1</version_flag>", "<sim_slot>2</sim_slot>");
        assertEquals(2, DeviceParsers.statusMetrics(DeviceParsers.parseStatus(xml)).get("sim_slot"));
    }

    @Test
    public void parseStatusShape() throws Exception {
        Map<String, Object> status = DeviceParsers.parseStatus(ok());
        Map<?, ?> sysinfo = (Map<?, ?>) status.get("sysinfo");
        Map<?, ?> wan = (Map<?, ?>) status.get("wan");
        Map<?, ?> wlan = (Map<?, ?>) status.get("wlan");
        assertEquals("ASR1803", sysinfo.get("device_name"));
        assertEquals("SNTEST0001", wan.get("SN"));
        assertTrue(wlan.isEmpty());
    }

    @Test
    public void parseStatusReadsWlanNodes() throws Exception {
        String xml = ok().replace("</status1>",
                "<wlan><channel>6</channel><ssid>test-ssid</ssid><mode>11n</mode></wlan></status1>");
        Map<?, ?> wlan = (Map<?, ?>) DeviceParsers.parseStatus(xml).get("wlan");
        assertEquals("6", wlan.get("channel"));
        assertEquals("test-ssid", wlan.get("ssid"));
        assertEquals("11n", wlan.get("mode"));
    }

    @Test
    public void rejectsWrongRootOrMissingSections() throws Exception {
        expectDeviceException("<foo><wan><IMEI>1</IMEI></wan></foo>");
        expectDeviceException("<status1><sysinfo><device_name>x</device_name></sysinfo></status1>");
        expectDeviceException("<status1><wan><IMEI>1</IMEI></wan></status1>");
    }

    @Test
    public void bandFallbackRejectsChargeFlag() throws Exception {
        String flag1 = ok().replace("<sys_mode>LTE</sys_mode>",
                "<sys_mode>LTE</sys_mode><Battery_charging>1</Battery_charging>");
        assertEquals("", DeviceParsers.statusMetrics(DeviceParsers.parseStatus(flag1)).get("band"));

        String flag2 = ok().replace("<sys_mode>LTE</sys_mode>",
                "<sys_mode>LTE</sys_mode><Battery_charging>2</Battery_charging>");
        assertEquals("", DeviceParsers.statusMetrics(DeviceParsers.parseStatus(flag2)).get("band"));

        String band41 = ok().replace("<sys_mode>LTE</sys_mode>",
                "<sys_mode>LTE</sys_mode><Battery_charging>41</Battery_charging>");
        assertEquals("B41", DeviceParsers.statusMetrics(DeviceParsers.parseStatus(band41)).get("band"));
    }

    @Test
    public void explicitBandWinsAndIsNormalized() throws Exception {
        String numeric = ok().replace("<sys_mode>LTE</sys_mode>",
                "<sys_mode>LTE</sys_mode><band>41</band><Battery_charging>3</Battery_charging>");
        assertEquals("B41", DeviceParsers.statusMetrics(DeviceParsers.parseStatus(numeric)).get("band"));

        String prefixed = ok().replace("<sys_mode>LTE</sys_mode>",
                "<sys_mode>LTE</sys_mode><band_name>B3</band_name>");
        assertEquals("B3", DeviceParsers.statusMetrics(DeviceParsers.parseStatus(prefixed)).get("band"));
    }

    @Test
    public void batteryOutOfRangeIsMissing() throws Exception {
        String high = ok().replace("<Battery_voltage>82</Battery_voltage>",
                "<Battery_voltage>3800</Battery_voltage>");
        assertNull(DeviceParsers.statusMetrics(DeviceParsers.parseStatus(high)).get("battery_percent"));

        String negative = ok().replace("<Battery_voltage>82</Battery_voltage>",
                "<Battery_voltage>-1</Battery_voltage>");
        assertNull(DeviceParsers.statusMetrics(DeviceParsers.parseStatus(negative)).get("battery_percent"));

        String percent = ok().replace("<Battery_voltage>82</Battery_voltage>",
                "<Battery_voltage>82%</Battery_voltage>");
        assertEquals(82, DeviceParsers.statusMetrics(DeviceParsers.parseStatus(percent)).get("battery_percent"));
    }

    @Test
    public void signalPriorityRsrpThenRssiThenCsq() throws Exception {
        String rsrpUpper = ok().replace("<rsrp>-67</rsrp>", "<RSRP>-70</RSRP>");
        assertEquals(-70, DeviceParsers.statusMetrics(DeviceParsers.parseStatus(rsrpUpper)).get("signal_dbm"));

        String lteRsrp = ok().replace("<rsrp>-67</rsrp>", "<lte_rsrp>-71</lte_rsrp>");
        assertEquals(-71, DeviceParsers.statusMetrics(DeviceParsers.parseStatus(lteRsrp)).get("signal_dbm"));

        String rxSignal = ok().replace("<rsrp>-67</rsrp>", "<rx_signal>-72</rx_signal>");
        assertEquals(-72, DeviceParsers.statusMetrics(DeviceParsers.parseStatus(rxSignal)).get("signal_dbm"));

        String rssi = ok().replace("<rsrp>-67</rsrp>", "<rssi>-65</rssi>");
        assertEquals(-65, DeviceParsers.statusMetrics(DeviceParsers.parseStatus(rssi)).get("signal_dbm"));

        String csq = ok().replace("<rsrp>-67</rsrp>", "<csq>20</csq>");
        // -113 + 2 * 20
        assertEquals(-73, DeviceParsers.statusMetrics(DeviceParsers.parseStatus(csq)).get("signal_dbm"));
    }

    @Test
    public void csqIgnoredOutsideCellularMode() throws Exception {
        String xml = ok().replace("<rsrp>-67</rsrp>", "<csq>20</csq>")
                .replace("<sys_mode>LTE</sys_mode>", "<sys_mode>WIFI</sys_mode>");
        assertNull(DeviceParsers.statusMetrics(DeviceParsers.parseStatus(xml)).get("signal_dbm"));
    }

    @Test
    public void simSlotOnlyAcceptsOneOrTwo() throws Exception {
        String slot3 = ok().replace("<version_flag>1</version_flag>", "<version_flag>3</version_flag>");
        assertNull(DeviceParsers.statusMetrics(DeviceParsers.parseStatus(slot3)).get("sim_slot"));

        String slot2 = ok().replace("<version_flag>1</version_flag>", "<version_flag>2</version_flag>");
        assertEquals(2, DeviceParsers.statusMetrics(DeviceParsers.parseStatus(slot2)).get("sim_slot"));
    }

    @Test
    public void rejectsDoctypeAndExternalEntities() throws Exception {
        expectDeviceException("<!DOCTYPE x [<!ENTITY e SYSTEM \"file:///etc/passwd\">]>"
                + "<status1><wan><SN>&e;</SN></wan></status1>");
        expectDeviceException("<?xml version=\"1.0\"?><!DOCTYPE status1 SYSTEM \"http://example.invalid/x.dtd\">"
                + "<status1><wan><SN>x</SN></wan></status1>");
    }

    @Test
    public void rejectsMalformedXml() throws Exception {
        expectDeviceException("<status1><wan></status1>");
        expectDeviceException("not xml at all");
    }

    @Test
    public void rejectsOversizedDocument() throws Exception {
        String huge = "<status1><wan><SN>" + "a".repeat(1024 * 1024) + "</SN></wan></status1>";
        expectDeviceException(huge);
    }

    @Test
    public void psmMissingAndTruncated() throws Exception {
        Map<String, Object> d = DeviceParsers.parsePsmElink("WMG88.wlan_settings.elink_interval=1800;");
        assertEquals(1800, d.get("interval"));
        assertNull(d.get("limit"));
        assertEquals(Boolean.TRUE, d.get("limit_missing"));
        assertEquals(Boolean.FALSE, d.get("interval_missing"));

        Map<String, Object> t = DeviceParsers.parsePsmElink(
                "WMG88.wlan_settings.elink_limit_speed=0; WMG88.wlan_settings.elink_inter");
        assertEquals(0, t.get("limit"));
        assertNull(t.get("interval"));
        assertEquals(Boolean.TRUE, t.get("interval_missing"));
        assertEquals(Boolean.FALSE, t.get("limit_missing"));
    }

    @Test
    public void psmBothKeysPresent() throws Exception {
        Map<String, Object> d = DeviceParsers.parsePsmElink(
                "WMG88.wlan_settings.elink_limit_speed=0;WMG88.wlan_settings.elink_interval=1440;");
        assertEquals(0, d.get("limit"));
        assertEquals(1440, d.get("interval"));
        assertEquals(Boolean.FALSE, d.get("limit_missing"));
        assertEquals(Boolean.FALSE, d.get("interval_missing"));
    }

    @Test
    public void psmNonConfigTextIsRejected() throws Exception {
        expectPsmException("this is not the device configuration");
        expectPsmException("");
    }

    private void expectDeviceException(String xml) {
        try {
            DeviceParsers.parseStatus(xml);
            fail("expected DeviceException for: " + xml.substring(0, Math.min(40, xml.length())));
        } catch (DeviceException expected) {
            assertNotNull(expected.getMessage());
        }
    }

    private void expectPsmException(String text) {
        try {
            DeviceParsers.parsePsmElink(text);
            fail("expected DeviceException for: " + text.substring(0, Math.min(40, text.length())));
        } catch (DeviceException expected) {
            assertNotNull(expected.getMessage());
        }
    }
}
