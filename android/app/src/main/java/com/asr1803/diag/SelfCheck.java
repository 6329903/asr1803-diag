package com.asr1803.diag;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TimeZone;

/**
 * Self-check engine shared by the Android UI and the PC implementation.
 *
 * <p>Mirrors {@code pc/asr1803_diag/selfcheck.py} exactly: the item order,
 * thresholds, wording and overall/summary precedence come from
 * {@code shared/rules.json} (design §7.2/§7.3) and the result document is the
 * design §7.1 shape. Only known device and parser failures are absorbed per
 * item; unexpected exceptions propagate so a programming error is never
 * presented as a device diagnosis.
 *
 * <p>Plain Java (no {@code android.*}) with {@link LinkedHashMap} output so the
 * engine and its parity tests run on the JVM.
 */
public final class SelfCheck {
    private static final int SCHEMA = 1;
    private static final String TOOL = "asr1803-diag";
    private static final String PLATFORM = "android";

    private static final String[] IDENTITY_KEYS = {"imei", "sn", "iccid", "operator"};
    private static final String[] DEVICE_KEYS = {
            "imei", "sn", "iccid", "operator", "band",
            "signal_dbm", "battery_percent", "sim_slot"
    };

    private SelfCheck() {
    }

    public static Map<String, Object> run(DeviceSource device, Rules rules, Probe probe) {
        Map<String, Object> metrics;
        boolean statusParsed;
        Map<String, Object> psm;
        boolean configUnread;
        try {
            ReadStatus status = readStatus(device);
            metrics = status.metrics;
            statusParsed = status.parsed;
            ReadConfig config = readConfig(device);
            psm = config.psm;
            configUnread = config.unread;
        } catch (NotADeviceException e) {
            return notDeviceResult(rules);
        }

        boolean statusReadOk = statusParsed && anyIdentity(metrics);
        List<Map<String, Object>> items = new ArrayList<>();
        items.add(item(rules, "status_read", statusReadOk ? "pass" : "fail",
                statusReadOk ? "已读取" : "读取失败"));
        if (configUnread) {
            items.add(item(rules, "config_read", "unknown", "未读取到"));
        }
        items.add(identityItem(rules, "device", text(metrics.get("imei"))));
        items.add(identityItem(rules, "sn", text(metrics.get("sn"))));
        items.add(identityItem(rules, "iccid", text(metrics.get("iccid"))));
        items.add(signalItem(rules, integer(metrics.get("signal_dbm"))));
        items.add(batteryItem(rules, integer(metrics.get("battery_percent"))));
        items.add(limitItem(rules, psm, configUnread));
        items.add(intervalItem(rules, psm, configUnread));
        items.add(simItem(rules, integer(metrics.get("sim_slot")), statusParsed));
        if (probe != null) {
            items.add(connectivityItem(rules, probe.run()));
        }

        String overall = overall(items);
        Map<String, Object> result =
                baseResult(overall, summary(rules, overall, statusReadOk, configUnread));
        result.put("device", deviceMap(metrics));
        result.put("items", items);
        return result;
    }

    private static ReadStatus readStatus(DeviceSource device) throws NotADeviceException {
        try {
            Map<String, Object> parsed = DeviceParsers.parseStatus(device.fetchStatusXml());
            return new ReadStatus(DeviceParsers.statusMetrics(parsed), true);
        } catch (NotADeviceException e) {
            throw e;
        } catch (DeviceException e) {
            return new ReadStatus(emptyMetrics(), false);
        } catch (RuntimeException e) {
            throw e;
        } catch (Exception e) {
            // Unknown checked failures are programming/transport errors, not a
            // diagnosis: escalate instead of silently reporting them per item.
            throw new RuntimeException("设备状态读取出现未知异常", e);
        }
    }

    private static ReadConfig readConfig(DeviceSource device) throws NotADeviceException {
        try {
            return new ReadConfig(DeviceParsers.parsePsmElink(device.exportPsm()), false);
        } catch (NotADeviceException e) {
            throw e;
        } catch (DeviceException e) {
            return new ReadConfig(null, true);
        } catch (RuntimeException e) {
            throw e;
        } catch (Exception e) {
            throw new RuntimeException("设备配置读取出现未知异常", e);
        }
    }

    /** Design §6.7: a single status_read item, the not-device summary, no retry. */
    private static Map<String, Object> notDeviceResult(Rules rules) {
        List<Map<String, Object>> items = new ArrayList<>();
        items.add(item(rules, "status_read", "fail",
                rules.message("status_read.not_device.value"),
                "status_read.not_device.next"));
        Map<String, Object> result =
                baseResult("fail", rules.message("summary.not_device"));
        result.put("items", items);
        return result;
    }

    private static Map<String, Object> baseResult(String status, String summary) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("schema", SCHEMA);
        result.put("tool", TOOL);
        result.put("platform", PLATFORM);
        result.put("checked_at", utcTimestamp());
        result.put("status", status);
        result.put("summary", summary);
        result.put("device", emptyMetrics());
        result.put("items", new ArrayList<Map<String, Object>>());
        return result;
    }

    private static String utcTimestamp() {
        SimpleDateFormat format =
                new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        format.setTimeZone(TimeZone.getTimeZone("UTC"));
        return format.format(new Date());
    }

    private static Map<String, Object> item(
            Rules rules, String id, String status, String value) {
        return item(rules, id, status, value, null);
    }

    private static Map<String, Object> item(
            Rules rules, String id, String status, String value, String messageKey) {
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("id", id);
        item.put("label", rules.label(id));
        item.put("status", status);
        item.put("value", value);
        item.put("next_action",
                rules.message(messageKey == null ? id + "." + status + ".next" : messageKey));
        return item;
    }

    private static Map<String, Object> identityItem(Rules rules, String id, String value) {
        if (value != null && !value.isEmpty()) {
            return item(rules, id, "pass", value);
        }
        return item(rules, id, "fail", "未读取到");
    }

    private static Map<String, Object> signalItem(Rules rules, Integer dbm) {
        if (dbm == null) {
            return item(rules, "signal", "warn", "未提供");
        }
        if (dbm >= rules.signalPassDbm()) {
            return item(rules, "signal", "pass", dbm + " dBm（优）");
        }
        if (dbm >= rules.signalInfoDbm()) {
            return item(rules, "signal", "info", dbm + " dBm（良）");
        }
        return item(rules, "signal", "fail", dbm + " dBm（差）");
    }

    private static Map<String, Object> batteryItem(Rules rules, Integer percent) {
        if (percent == null || percent < 0 || percent > 100) {
            return item(rules, "battery", "warn", "未提供");
        }
        if (percent >= rules.batteryPassPercent()) {
            return item(rules, "battery", "pass", percent + "%");
        }
        if (percent >= rules.batteryWarnPercent()) {
            return item(rules, "battery", "warn", percent + "%", "battery.warn_low.next");
        }
        return item(rules, "battery", "fail", percent + "%");
    }

    private static Map<String, Object> limitItem(
            Rules rules, Map<String, Object> psm, boolean configUnread) {
        if (configUnread) {
            return item(rules, "limit", "unknown", "未读取到");
        }
        if (Boolean.TRUE.equals(psm.get("limit_missing"))) {
            return item(rules, "limit", "pass",
                    rules.message("limit.pass_missing.value"), "limit.pass_missing.next");
        }
        int limit = integer(psm.get("limit"));
        if (limit > 0) {
            return item(rules, "limit", "warn", String.valueOf(limit));
        }
        return item(rules, "limit", "pass",
                rules.message("limit.pass_zero.value"), "limit.pass_zero.next");
    }

    private static Map<String, Object> intervalItem(
            Rules rules, Map<String, Object> psm, boolean configUnread) {
        if (configUnread) {
            return item(rules, "interval", "unknown", "未读取到");
        }
        if (Boolean.TRUE.equals(psm.get("interval_missing"))) {
            return item(rules, "interval", "pass",
                    rules.message("interval.pass_missing.value"), "interval.pass_missing.next");
        }
        int minutes = integer(psm.get("interval"));
        boolean limited = !Boolean.TRUE.equals(psm.get("limit_missing"))
                && integer(psm.get("limit")) > 0;
        if (!limited) {
            return item(rules, "interval", "pass", minutes + " 分钟");
        }
        if (minutes < rules.intervalPassMinutes()) {
            return item(rules, "interval", "warn", minutes + " 分钟");
        }
        return item(rules, "interval", "pass", minutes + " 分钟（仅供参考）");
    }

    private static Map<String, Object> simItem(
            Rules rules, Integer slot, boolean statusParsed) {
        if (!statusParsed) {
            return item(rules, "sim", "warn", "卡槽未知");
        }
        String value = slot != null && (slot == 1 || slot == 2)
                ? "SIM 卡 " + slot
                : "卡槽未知";
        return item(rules, "sim", "pass", value);
    }

    private static Map<String, Object> connectivityItem(
            Rules rules, Map<String, Object> probeResult) {
        Object milliseconds = probeResult.get("ms");
        if (Boolean.TRUE.equals(probeResult.get("ok"))) {
            return item(rules, "connectivity", "pass", milliseconds + " ms");
        }
        Object reason = probeResult.get("reason");
        String reasonText = reason == null ? "" : reason.toString();
        String value = reasonText.isEmpty()
                ? milliseconds + " ms"
                : milliseconds + " ms（" + reasonText + "）";
        return item(rules, "connectivity", "warn", value);
    }

    private static String overall(List<Map<String, Object>> items) {
        boolean warn = false;
        for (Map<String, Object> item : items) {
            Object status = item.get("status");
            if ("fail".equals(status)) {
                return "fail";
            }
            if ("warn".equals(status)) {
                warn = true;
            }
        }
        return warn ? "warn" : "pass";
    }

    private static String summary(
            Rules rules, String overall, boolean statusReadOk, boolean configUnread) {
        if (!statusReadOk) {
            return rules.message("summary.status_read_fail");
        }
        String base;
        String configSuffix;
        if ("fail".equals(overall)) {
            base = rules.message("summary.fail");
            configSuffix = rules.message("summary.fail_config");
        } else if ("warn".equals(overall)) {
            base = rules.message("summary.warn");
            configSuffix = rules.message("summary.warn_config");
        } else {
            base = rules.message("summary.pass");
            configSuffix = rules.message("summary.pass_config");
        }
        return base + (configUnread ? configSuffix : "");
    }

    private static boolean anyIdentity(Map<String, Object> metrics) {
        for (String key : IDENTITY_KEYS) {
            Object value = metrics.get(key);
            if (value != null && !value.toString().isEmpty()) {
                return true;
            }
        }
        return false;
    }

    private static Map<String, Object> deviceMap(Map<String, Object> metrics) {
        Map<String, Object> device = new LinkedHashMap<>();
        for (String key : DEVICE_KEYS) {
            device.put(key, metrics.get(key));
        }
        return device;
    }

    private static Map<String, Object> emptyMetrics() {
        Map<String, Object> metrics = new LinkedHashMap<>();
        metrics.put("imei", "");
        metrics.put("sn", "");
        metrics.put("iccid", "");
        metrics.put("operator", "");
        metrics.put("band", "");
        metrics.put("signal_dbm", null);
        metrics.put("battery_percent", null);
        metrics.put("sim_slot", null);
        return metrics;
    }

    private static String text(Object value) {
        return value == null ? "" : value.toString();
    }

    private static int integer(Object value) {
        return value instanceof Number ? ((Number) value).intValue() : 0;
    }

    private static final class ReadStatus {
        final Map<String, Object> metrics;
        final boolean parsed;

        ReadStatus(Map<String, Object> metrics, boolean parsed) {
            this.metrics = metrics;
            this.parsed = parsed;
        }
    }

    private static final class ReadConfig {
        final Map<String, Object> psm;
        final boolean unread;

        ReadConfig(Map<String, Object> psm, boolean unread) {
            this.psm = psm;
            this.unread = unread;
        }
    }
}
