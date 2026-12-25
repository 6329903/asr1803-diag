package com.asr1803.diag;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import org.junit.Test;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TimeZone;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

/**
 * Parity tests: the engine must reproduce the shared golden documents byte for
 * byte on every field the spec compares (id/label/status/value and
 * status/summary), loading the fixtures and expected files from the test
 * classpath.
 */
public class SelfCheckTest {
    private Rules rules() throws Exception {
        return Rules.fromJson(read("/rules.json"));
    }

    private JsonObject expected(String name) throws Exception {
        return JsonParser.parseString(read("/expected/" + name)).getAsJsonObject();
    }

    private String fixture(String name) throws Exception {
        return read("/fixtures/" + name);
    }

    private String read(String resource) throws Exception {
        try (InputStream in = getClass().getResourceAsStream(resource)) {
            assertNotNull("missing test resource " + resource, in);
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    private DeviceSource device(String statusXml, String psm) {
        return new DeviceSource() {
            public String fetchStatusXml() {
                return statusXml;
            }

            public String exportPsm() {
                return psm;
            }
        };
    }

    private DeviceSource okDevice() throws Exception {
        return device(fixture("status1_lv01_ok.xml"), fixture("mifi_device_lv01_ok.cfg"));
    }

    private DeviceSource deviceWithFailedConfig(String statusXml) {
        return new DeviceSource() {
            public String fetchStatusXml() {
                return statusXml;
            }

            public String exportPsm() throws Exception {
                throw new DeviceException("psm");
            }
        };
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> items(Map<String, Object> result) {
        return (List<Map<String, Object>>) result.get("items");
    }

    private static Map<String, Object> item(Map<String, Object> result, String id) {
        for (Map<String, Object> item : items(result)) {
            if (id.equals(item.get("id"))) {
                return item;
            }
        }
        throw new AssertionError("missing item " + id);
    }

    private static List<String> ids(Map<String, Object> result) {
        List<String> ids = new ArrayList<>();
        for (Map<String, Object> item : items(result)) {
            ids.add((String) item.get("id"));
        }
        return ids;
    }

    private static String xmlWithBattery(String xml, int percent) {
        return xml.replace(
                "<Battery_voltage>82</Battery_voltage>",
                "<Battery_voltage>" + percent + "</Battery_voltage>");
    }

    private static String xmlWithRsrp(String xml, int dbm) {
        return xml.replace("<rsrp>-67</rsrp>", "<rsrp>" + dbm + "</rsrp>");
    }

    private void assertGolden(Map<String, Object> result, String expectedName) throws Exception {
        JsonObject want = expected(expectedName);
        assertEquals(Integer.valueOf(1), result.get("schema"));
        assertEquals("asr1803-diag", result.get("tool"));
        assertEquals("android", result.get("platform"));
        assertEquals(want.get("status").getAsString(), result.get("status"));
        assertEquals(want.get("summary").getAsString(), result.get("summary"));
        JsonArray wantItems = want.getAsJsonArray("items");
        List<Map<String, Object>> gotItems = items(result);
        assertEquals(wantItems.size(), gotItems.size());
        for (int i = 0; i < wantItems.size(); i++) {
            JsonObject item = wantItems.get(i).getAsJsonObject();
            Map<String, Object> got = gotItems.get(i);
            assertEquals(item.get("id").getAsString(), got.get("id"));
            assertEquals(item.get("label").getAsString(), got.get("label"));
            assertEquals(item.get("status").getAsString(), got.get("status"));
            assertEquals(item.get("value").getAsString(), got.get("value"));
            assertNotNull("next_action for " + item.get("id").getAsString(), got.get("next_action"));
        }
    }

    @Test
    public void ok_matches_shared_expected() throws Exception {
        assertGolden(SelfCheck.run(okDevice(), rules(), null), "selfcheck_ok.json");
    }

    @Test
    public void rgw_ok_matches_shared_expected() throws Exception {
        DeviceSource device = device(
                fixture("status1_rgw_ok.xml"), fixture("mifi_device_lv01_ok.cfg"));
        Map<String, Object> result = SelfCheck.run(device, rules(), null);
        assertGolden(result, "selfcheck_rgw_ok.json");
        @SuppressWarnings("unchecked")
        Map<String, Object> deviceInfo = (Map<String, Object>) result.get("device");
        assertEquals("China Mobile", deviceInfo.get("operator"));
        assertEquals(-75, ((Number) deviceInfo.get("signal_dbm")).intValue());
        assertEquals(82, ((Number) deviceInfo.get("battery_percent")).intValue());
        assertEquals("B41", deviceInfo.get("band"));
    }

    @Test
    public void fail_config_unread_matches_shared_expected() throws Exception {
        Map<String, Object> result = SelfCheck.run(
                deviceWithFailedConfig(fixture("status1_lv01_battery_fail.xml")), rules(), null);
        assertGolden(result, "selfcheck_fail_config_unread.json");
    }

    @Test
    public void warn_config_unread_matches_shared_expected() throws Exception {
        Map<String, Object> result = SelfCheck.run(
                deviceWithFailedConfig(fixture("status1_lv01_battery_warn.xml")), rules(), null);
        assertGolden(result, "selfcheck_warn_config_unread.json");
    }

    @Test
    public void not_device_returns_rules_backed_document_and_skips_config() throws Exception {
        final boolean[] configCalled = {false};
        DeviceSource device = new DeviceSource() {
            public String fetchStatusXml() throws Exception {
                throw new NotADeviceException("指纹失败");
            }

            public String exportPsm() {
                configCalled[0] = true;
                return "";
            }
        };
        Rules rules = rules();
        Map<String, Object> result = SelfCheck.run(device, rules, null);

        assertEquals("fail", result.get("status"));
        assertEquals(rules.message("summary.not_device"), result.get("summary"));
        assertFalse("config must not be read for a not-device host", configCalled[0]);
        List<Map<String, Object>> gotItems = items(result);
        assertEquals(1, gotItems.size());
        Map<String, Object> statusRead = gotItems.get(0);
        assertEquals("status_read", statusRead.get("id"));
        assertEquals(rules.label("status_read"), statusRead.get("label"));
        assertEquals("fail", statusRead.get("status"));
        assertEquals(rules.message("status_read.not_device.value"), statusRead.get("value"));
        assertEquals(rules.message("status_read.not_device.next"), statusRead.get("next_action"));
        @SuppressWarnings("unchecked")
        Map<String, Object> deviceMap = (Map<String, Object>) result.get("device");
        assertEquals("", deviceMap.get("imei"));
        assertEquals("", deviceMap.get("sn"));
        assertEquals("", deviceMap.get("iccid"));
        assertEquals("", deviceMap.get("operator"));
        assertEquals("", deviceMap.get("band"));
        assertNull(deviceMap.get("signal_dbm"));
        assertNull(deviceMap.get("battery_percent"));
        assertNull(deviceMap.get("sim_slot"));
    }

    @Test
    public void not_device_from_config_read_is_not_masked_by_generic_read_failure() throws Exception {
        DeviceSource device = new DeviceSource() {
            public String fetchStatusXml() throws Exception {
                return fixture("status1_lv01_ok.xml");
            }

            public String exportPsm() throws Exception {
                throw new NotADeviceException("指纹失败");
            }
        };
        Rules rules = rules();
        Map<String, Object> result = SelfCheck.run(device, rules, null);

        assertEquals("fail", result.get("status"));
        assertEquals(rules.message("summary.not_device"), result.get("summary"));
        assertEquals(1, items(result).size());
        assertEquals(rules.message("status_read.not_device.value"),
                items(result).get(0).get("value"));
    }

    @Test
    public void connectivity_is_omitted_without_probe() throws Exception {
        Map<String, Object> result = SelfCheck.run(okDevice(), rules(), null);
        assertFalse(ids(result).contains("connectivity"));
    }

    @Test
    public void connectivity_warn_formats_value_and_never_fails() throws Exception {
        Probe probe = () -> {
            Map<String, Object> result = new HashMap<>();
            result.put("ok", false);
            result.put("ms", 4000);
            result.put("reason", "超时");
            return result;
        };
        Map<String, Object> result = SelfCheck.run(okDevice(), rules(), probe);
        Map<String, Object> connectivity = item(result, "connectivity");
        assertEquals("warn", connectivity.get("status"));
        assertEquals("4000 ms（超时）", connectivity.get("value"));
        assertEquals("warn", result.get("status"));
    }

    @Test
    public void connectivity_warn_without_reason_degrades_to_ms() throws Exception {
        Probe probe = () -> {
            Map<String, Object> result = new HashMap<>();
            result.put("ok", false);
            result.put("ms", 2500);
            result.put("reason", "");
            return result;
        };
        Map<String, Object> result = SelfCheck.run(okDevice(), rules(), probe);
        assertEquals("2500 ms", item(result, "connectivity").get("value"));
        assertEquals("warn", item(result, "connectivity").get("status"));
    }

    @Test
    public void connectivity_pass_formats_value() throws Exception {
        Probe probe = () -> {
            Map<String, Object> result = new HashMap<>();
            result.put("ok", true);
            result.put("ms", 123);
            result.put("reason", "");
            return result;
        };
        Map<String, Object> result = SelfCheck.run(okDevice(), rules(), probe);
        assertEquals("pass", item(result, "connectivity").get("status"));
        assertEquals("123 ms", item(result, "connectivity").get("value"));
        assertEquals("pass", result.get("status"));
    }

    @Test
    public void checked_at_is_utc_with_literal_z() throws Exception {
        String checkedAt = (String) SelfCheck.run(okDevice(), rules(), null).get("checked_at");
        assertTrue("unexpected checked_at: " + checkedAt,
                checkedAt.matches("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z"));
        SimpleDateFormat format =
                new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        format.setTimeZone(TimeZone.getTimeZone("UTC"));
        format.setLenient(false);
        assertNotNull(format.parse(checkedAt));
    }

    @Test
    public void status_read_failure_has_summary_priority() throws Exception {
        DeviceSource device = device("<html></html>", "not a psm export");
        Rules rules = rules();
        Map<String, Object> result = SelfCheck.run(device, rules, null);

        assertEquals("fail", result.get("status"));
        assertEquals(rules.message("summary.status_read_fail"), result.get("summary"));
        assertEquals("读取失败", item(result, "status_read").get("value"));
        assertEquals("fail", item(result, "status_read").get("status"));
        Map<String, Object> configRead = item(result, "config_read");
        assertEquals("unknown", configRead.get("status"));
        assertEquals("未读取到", configRead.get("value"));
    }

    @Test
    public void unknown_runtime_exceptions_propagate() throws Exception {
        DeviceSource device = new DeviceSource() {
            public String fetchStatusXml() {
                throw new IllegalStateException("programming error");
            }

            public String exportPsm() {
                return "";
            }
        };
        try {
            SelfCheck.run(device, rules(), null);
            fail("unknown exceptions must not be swallowed");
        } catch (IllegalStateException expected) {
            assertEquals("programming error", expected.getMessage());
        }
    }

    @Test
    public void signal_and_battery_bands() throws Exception {
        String ok = fixture("status1_lv01_ok.xml");
        Map<String, Object> info = SelfCheck.run(
                device(xmlWithRsrp(ok, -84), fixture("mifi_device_lv01_ok.cfg")), rules(), null);
        assertEquals("info", item(info, "signal").get("status"));
        assertEquals("-84 dBm（良）", item(info, "signal").get("value"));
        assertEquals("pass", info.get("status"));

        Map<String, Object> signalFail = SelfCheck.run(
                device(xmlWithRsrp(ok, -100), fixture("mifi_device_lv01_ok.cfg")), rules(), null);
        assertEquals("fail", item(signalFail, "signal").get("status"));
        assertEquals("-100 dBm（差）", item(signalFail, "signal").get("value"));

        Map<String, Object> batteryWarn = SelfCheck.run(
                device(xmlWithBattery(ok, 20), fixture("mifi_device_lv01_ok.cfg")), rules(), null);
        assertEquals("warn", item(batteryWarn, "battery").get("status"));
        assertEquals("20%", item(batteryWarn, "battery").get("value"));
        assertEquals(rules().message("battery.warn_low.next"),
                item(batteryWarn, "battery").get("next_action"));

        Map<String, Object> batteryFail = SelfCheck.run(
                device(xmlWithBattery(ok, 5), fixture("mifi_device_lv01_ok.cfg")), rules(), null);
        assertEquals("fail", item(batteryFail, "battery").get("status"));
        assertEquals("5%", item(batteryFail, "battery").get("value"));
    }

    @Test
    public void limit_and_interval_branches() throws Exception {
        String ok = fixture("status1_lv01_ok.xml");

        Map<String, Object> limited = SelfCheck.run(device(ok,
                "WMG88.wlan_settings.elink_limit_speed=1;\n"
                        + "WMG88.wlan_settings.elink_interval=60;\n"), rules(), null);
        assertEquals("warn", item(limited, "limit").get("status"));
        assertEquals("1", item(limited, "limit").get("value"));
        assertEquals("warn", item(limited, "interval").get("status"));
        assertEquals("60 分钟", item(limited, "interval").get("value"));

        Map<String, Object> longInterval = SelfCheck.run(device(ok,
                "WMG88.wlan_settings.elink_limit_speed=1;\n"
                        + "WMG88.wlan_settings.elink_interval=1440;\n"), rules(), null);
        assertEquals("pass", item(longInterval, "interval").get("status"));
        assertEquals("1440 分钟（仅供参考）", item(longInterval, "interval").get("value"));
        assertEquals("warn", longInterval.get("status"));

        Map<String, Object> zeroLimit = SelfCheck.run(device(ok,
                "WMG88.wlan_settings.elink_limit_speed=0;\n"), rules(), null);
        assertEquals("pass", item(zeroLimit, "limit").get("status"));
        assertEquals("0（未限速）", item(zeroLimit, "limit").get("value"));
        assertEquals("未读取到（正常）", item(zeroLimit, "interval").get("value"));
    }

    @Test
    public void device_document_contains_metrics() throws Exception {
        Map<String, Object> result = SelfCheck.run(okDevice(), rules(), null);
        @SuppressWarnings("unchecked")
        Map<String, Object> device = (Map<String, Object>) result.get("device");
        assertEquals("860000000000001", device.get("imei"));
        assertEquals("SNTEST0001", device.get("sn"));
        assertEquals("89860000000000000001", device.get("iccid"));
        assertEquals("中国移动", device.get("operator"));
        assertEquals("", device.get("band"));
        assertEquals(-67, ((Number) device.get("signal_dbm")).intValue());
        assertEquals(82, ((Number) device.get("battery_percent")).intValue());
        assertEquals(1, ((Number) device.get("sim_slot")).intValue());
    }
}
