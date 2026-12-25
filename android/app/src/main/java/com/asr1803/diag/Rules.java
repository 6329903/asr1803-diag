package com.asr1803.diag;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

/**
 * Read-only view over {@code shared/rules.json}.
 *
 * <p>Only the entries the Android self-check needs are exposed. Extra keys in
 * the shared contract (for example {@code status_read.not_device.*} and
 * {@code summary.not_device}) are ignored instead of causing a parse failure.
 */
public final class Rules {
    private final JsonObject root;

    private Rules(JsonObject root) {
        this.root = root;
    }

    public static Rules fromJson(String json) {
        JsonObject root = JsonParser.parseString(json).getAsJsonObject();
        return new Rules(root);
    }

    public int signalPassDbm() {
        return intAt("thresholds", "signal_pass_dbm");
    }

    public int signalInfoDbm() {
        return intAt("thresholds", "signal_info_dbm");
    }

    public int batteryPassPercent() {
        return intAt("thresholds", "battery_pass_percent");
    }

    public int batteryWarnPercent() {
        return intAt("thresholds", "battery_warn_percent");
    }

    public int intervalPassMinutes() {
        return intAt("thresholds", "interval_pass_minutes");
    }

    public String connectivityHost() {
        return stringAt("connectivity", "default_host");
    }

    public int connectivityPort() {
        return intAt("connectivity", "default_port");
    }

    public int connectivityTimeoutMs() {
        return intAt("connectivity", "timeout_ms");
    }

    public String label(String id) {
        return stringAt("items", id, "label");
    }

    public String message(String key) {
        return stringAt("messages", key);
    }

    private int intAt(String... path) {
        JsonElement element = at(path);
        return element == null || element.isJsonNull() ? 0 : element.getAsInt();
    }

    private String stringAt(String... path) {
        JsonElement element = at(path);
        return element == null || element.isJsonNull() ? "" : element.getAsString();
    }

    private JsonElement at(String... path) {
        JsonObject current = root;
        for (int i = 0; i < path.length; i++) {
            if (current == null) {
                return null;
            }
            JsonElement next = current.get(path[i]);
            if (next == null) {
                return null;
            }
            if (i == path.length - 1) {
                return next;
            }
            current = next.isJsonObject() ? next.getAsJsonObject() : null;
        }
        return null;
    }
}
