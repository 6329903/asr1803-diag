package com.asr1803.diag;

import org.junit.Test;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;

public class RulesTest {
    private Rules load() throws Exception {
        try (InputStream in = getClass().getResourceAsStream("/rules.json")) {
            assertNotNull(in);
            return Rules.fromJson(new String(in.readAllBytes(), StandardCharsets.UTF_8));
        }
    }

    @Test
    public void thresholds() throws Exception {
        Rules r = load();
        assertEquals(-75, r.signalPassDbm());
        assertEquals(-95, r.signalInfoDbm());
        assertEquals(30, r.batteryPassPercent());
        assertEquals(10, r.batteryWarnPercent());
        assertEquals(1440, r.intervalPassMinutes());
    }

    @Test
    public void connectivityDefaults() throws Exception {
        Rules r = load();
        assertEquals("223.5.5.5", r.connectivityHost());
        assertEquals(443, r.connectivityPort());
        assertEquals(4000, r.connectivityTimeoutMs());
    }

    @Test
    public void labels() throws Exception {
        assertEquals("设备状态", load().label("status_read"));
        assertEquals("联网连通性", load().label("connectivity"));
        assertEquals("当前 SIM 卡", load().label("sim"));
    }

    @Test
    public void messagesReadFromSharedRules() throws Exception {
        Rules r = load();
        assertEquals("设备状态已读取，可继续查看其他项目", r.message("status_read.pass.next"));
        assertEquals("未读取到（正常，未限速）", r.message("limit.pass_missing.value"));
        assertEquals("这不是已识别的随身WiFi设备，未发送账号密码", r.message("summary.not_device"));
    }

    @Test
    public void extraKeysAreIgnored() throws Exception {
        // rules.json contains values this parser does not expose; loading must
        // still succeed and expose only the documented entries.
        Rules r = load();
        assertEquals("未识别的设备", r.message("status_read.not_device.value"));
        assertEquals(-75, r.signalPassDbm());
    }
}
