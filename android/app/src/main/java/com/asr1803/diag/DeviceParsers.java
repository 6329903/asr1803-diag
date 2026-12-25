package com.asr1803.diag;

import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.Node;
import org.w3c.dom.NodeList;
import org.xml.sax.InputSource;

import javax.xml.XMLConstants;
import javax.xml.parsers.DocumentBuilder;
import javax.xml.parsers.DocumentBuilderFactory;
import javax.xml.parsers.ParserConfigurationException;
import java.io.StringReader;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Pure-Java parsers for the device's {@code status1} XML and PSM eLink config.
 *
 * <p>Behaviour mirrors the PC implementation in {@code pc/asr1803_diag/parsers.py}
 * so both platforms derive identical metrics from the same payload. Any
 * malformed, hostile, or unexpected payload becomes a {@link DeviceException}.
 */
public final class DeviceParsers {
    /** Upper bound on an accepted status document; the device never sends more. */
    static final int MAX_DOCUMENT_BYTES = 1024 * 1024;

    private static final Pattern PSM_LIMIT_RE =
            Pattern.compile("WMG88\\.wlan_settings\\.elink_limit_speed\\s*=\\s*(-?\\d+)");
    private static final Pattern PSM_INTERVAL_RE =
            Pattern.compile("WMG88\\.wlan_settings\\.elink_interval\\s*=\\s*(-?\\d+)");
    private static final Pattern NUMERIC_BAND_RE = Pattern.compile("\\d{1,3}");
    private static final Pattern BAND_PREFIX_RE = Pattern.compile("[Bb](\\d{1,3})");
    private static final Pattern FORBIDDEN_DECL_RE =
            Pattern.compile("<\\s*!\\s*(DOCTYPE|ENTITY)", Pattern.CASE_INSENSITIVE);
    private static final String[] CELLULAR_MODES = {
            "LTE", "GSM", "UMTS", "WCDMA", "CDMA", "NR", "5G", "4G", "3G", "2G"
    };

    private DeviceParsers() {
    }

    /**
     * Parse a status document into {@code sysinfo}/{@code wan}/{@code wlan}
     * tag maps. Two shapes are supported (mirroring the PC parser):
     *
     * <ul>
     *   <li>{@code <status1>} (LV01 / MF801TC): requires {@code <sysinfo>} and
     *       {@code <wan>}; {@code <wlan>} is optional.</li>
     *   <li>{@code <RGW>} (ASR 管理后台 style): requires {@code <wan>}; the
     *       remaining sections are optional and the nested
     *       {@code wan.cellular} map is flattened into {@code wan}.</li>
     * </ul>
     */
    public static Map<String, Object> parseStatus(String xmlText) throws DeviceException {
        if (xmlText == null || xmlText.isEmpty()) {
            throw new DeviceException("设备状态 XML 为空");
        }
        if (xmlText.getBytes(StandardCharsets.UTF_8).length > MAX_DOCUMENT_BYTES) {
            throw new DeviceException("设备状态 XML 过大");
        }
        if (FORBIDDEN_DECL_RE.matcher(xmlText).find()) {
            throw new DeviceException("设备 XML 包含不允许的 DTD");
        }

        Element root = parseSecurely(xmlText).getDocumentElement();
        String name = localName(root).toLowerCase(Locale.ROOT);
        if ("status1".equals(name)) {
            return parseStatus1(root);
        }
        if ("rgw".equals(name)) {
            return parseRgw(root);
        }
        throw new DeviceException("设备状态 XML 根标签不是 status1 或 RGW");
    }

    private static Map<String, Object> parseStatus1(Element root) throws DeviceException {
        Element sysinfo = findChild(root, "sysinfo");
        Element wan = findChild(root, "wan");
        if (sysinfo == null || wan == null) {
            throw new DeviceException("设备状态 XML 缺少 sysinfo 或 wan");
        }
        Element wlan = findChild(root, "wlan");
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("sysinfo", tagMap(sysinfo));
        out.put("wan", tagMap(wan));
        out.put("wlan", wlan == null ? new LinkedHashMap<String, String>() : tagMap(wlan));
        return out;
    }

    private static Map<String, Object> parseRgw(Element root) throws DeviceException {
        Element wanEl = findChild(root, "wan");
        if (wanEl == null) {
            throw new DeviceException("设备状态 XML 缺少 wan");
        }
        Map<String, String> wan = tagMap(wanEl);
        Element cellular = findChild(wanEl, "cellular");
        if (cellular != null) {
            for (Map.Entry<String, String> entry : tagMap(cellular).entrySet()) {
                if (!wan.containsKey(entry.getKey())) {
                    wan.put(entry.getKey(), entry.getValue());
                }
            }
        }
        Element sysinfo = findChild(root, "sysinfo");
        Element wlan = findChild(root, "wlan");
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("sysinfo", sysinfo == null
                ? new LinkedHashMap<String, String>() : tagMap(sysinfo));
        out.put("wan", wan);
        out.put("wlan", wlan == null
                ? new LinkedHashMap<String, String>() : tagMap(wlan));
        return out;
    }

    /**
     * Reduce a parsed status to the fixed self-check metric keys. Numeric
     * fields are {@link Integer} or {@code null}; text fields are never null.
     */
    @SuppressWarnings("unchecked")
    public static Map<String, Object> statusMetrics(Map<String, Object> status) {
        Map<String, String> wan = status != null && status.get("wan") instanceof Map
                ? (Map<String, String>) status.get("wan")
                : new LinkedHashMap<String, String>();
        Map<String, Object> metrics = new LinkedHashMap<>();
        metrics.put("imei", lookup(wan, "IMEI", "imei"));
        metrics.put("sn", lookup(wan, "SN", "sn"));
        metrics.put("iccid", lookup(wan, "ICCID", "iccid"));
        metrics.put("operator", lookup(wan, "ISP_name", "isp_name", "operator", "network_name"));
        metrics.put("band", band(wan));
        metrics.put("signal_dbm", signalDbm(wan));
        metrics.put("battery_percent", batteryPercent(wan));
        metrics.put("sim_slot", simSlot(wan));
        return metrics;
    }

    /**
     * Extract the two eLink PSM keys. Missing keys are normal and flagged;
     * a truncated payload is tolerated. Text that is not a PSM export at all
     * is rejected.
     */
    public static Map<String, Object> parsePsmElink(String psmText) throws DeviceException {
        if (psmText == null || (!psmText.contains("WMG88.") && !psmText.contains("="))) {
            throw new DeviceException("设备返回内容不是 PSM 配置");
        }
        Matcher limit = PSM_LIMIT_RE.matcher(psmText);
        Matcher interval = PSM_INTERVAL_RE.matcher(psmText);
        boolean hasLimit = limit.find();
        boolean hasInterval = interval.find();

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("limit", hasLimit ? Integer.valueOf(limit.group(1)) : null);
        out.put("interval", hasInterval ? Integer.valueOf(interval.group(1)) : null);
        out.put("limit_missing", !hasLimit);
        out.put("interval_missing", !hasInterval);
        return out;
    }

    private static Document parseSecurely(String xmlText) throws DeviceException {
        try {
            DocumentBuilderFactory factory = DocumentBuilderFactory.newInstance();
            trySetFeature(factory, XMLConstants.FEATURE_SECURE_PROCESSING, true);
            trySetFeature(factory, "http://apache.org/xml/features/disallow-doctype-decl", true);
            trySetFeature(factory, "http://xml.org/sax/features/external-general-entities", false);
            trySetFeature(factory, "http://xml.org/sax/features/external-parameter-entities", false);
            trySetFeature(factory, "http://apache.org/xml/features/nonvalidating/load-external-dtd", false);
            try {
                factory.setXIncludeAware(false);
            } catch (UnsupportedOperationException ignored) {
                // Some platform parsers (notably Android's) do not implement XInclude.
            }
            factory.setExpandEntityReferences(false);
            factory.setNamespaceAware(true);

            DocumentBuilder builder = factory.newDocumentBuilder();
            builder.setEntityResolver((publicId, systemId) -> new InputSource(new StringReader("")));
            return builder.parse(new InputSource(new StringReader(xmlText)));
        } catch (Exception e) {
            throw new DeviceException("设备 XML 无法安全解析");
        }
    }

    private static void trySetFeature(DocumentBuilderFactory factory, String name, boolean value) {
        try {
            factory.setFeature(name, value);
        } catch (ParserConfigurationException ignored) {
            // Hardening still holds: DTD/entity declarations are rejected up front.
        }
    }

    private static String localName(Node node) {
        String local = node.getLocalName();
        if (local != null) {
            return local;
        }
        String name = node.getNodeName();
        int brace = name.lastIndexOf('}');
        if (brace >= 0) {
            name = name.substring(brace + 1);
        }
        int colon = name.indexOf(':');
        return colon >= 0 ? name.substring(colon + 1) : name;
    }

    private static Element findChild(Element parent, String name) {
        NodeList children = parent.getChildNodes();
        for (int i = 0; i < children.getLength(); i++) {
            Node child = children.item(i);
            if (child.getNodeType() == Node.ELEMENT_NODE
                    && localName(child).equalsIgnoreCase(name)) {
                return (Element) child;
            }
        }
        return null;
    }

    private static Map<String, String> tagMap(Element parent) {
        Map<String, String> mapping = new LinkedHashMap<>();
        NodeList children = parent.getChildNodes();
        for (int i = 0; i < children.getLength(); i++) {
            Node child = children.item(i);
            if (child.getNodeType() == Node.ELEMENT_NODE) {
                String value = child.getTextContent();
                mapping.put(localName(child), value == null ? "" : value.trim());
            }
        }
        return mapping;
    }

    private static String lookup(Map<String, String> mapping, String... names) {
        Map<String, String> lowered = new HashMap<>();
        for (Map.Entry<String, String> entry : mapping.entrySet()) {
            lowered.put(entry.getKey().toLowerCase(Locale.ROOT), entry.getValue());
        }
        for (String name : names) {
            String value = mapping.get(name);
            if (value == null) {
                value = lowered.get(name.toLowerCase(Locale.ROOT));
            }
            String text = value == null ? "" : value.trim();
            if (!text.isEmpty()) {
                return text;
            }
        }
        return "";
    }

    private static Integer toInt(String value) {
        if (value == null) {
            return null;
        }
        String text = value.trim();
        if (text.endsWith("%")) {
            text = text.substring(0, text.length() - 1).trim();
        }
        if (text.isEmpty()) {
            return null;
        }
        try {
            return Integer.valueOf(text);
        } catch (NumberFormatException ignored) {
            // fall through to the fractional form handled by the PC parser
        }
        try {
            double parsed = Double.parseDouble(text);
            if (!Double.isFinite(parsed)) {
                return null;
            }
            return (int) parsed;
        } catch (NumberFormatException ignored) {
            return null;
        }
    }

    private static Integer signalDbm(Map<String, String> wan) {
        for (String name : new String[]{"rsrp", "lte_rsrp", "rx_signal"}) {
            Integer value = toInt(lookup(wan, name));
            if (value != null && value < 0) {
                return value;
            }
        }
        Integer rssi = toInt(lookup(wan, "rssi"));
        if (rssi != null) {
            if (rssi < 0) {
                return rssi;
            }
            // RGW firmware reports a 0-97 index; the sample tool maps it to
            // dBm with rssi - 140.
            if (rssi <= 97) {
                return rssi - 140;
            }
        }
        Integer csq = toInt(lookup(wan, "csq"));
        String mode = lookup(wan, "sys_mode", "sysmode", "mode").toUpperCase(Locale.ROOT);
        if (csq != null && csq >= 0 && csq <= 31) {
            for (String cellular : CELLULAR_MODES) {
                if (mode.contains(cellular)) {
                    return -113 + 2 * csq;
                }
            }
        }
        return null;
    }

    private static Integer batteryPercent(Map<String, String> wan) {
        String connect = lookup(wan, "Battery_connect");
        if (!connect.isEmpty() && !"1".equals(connect)) {
            return null;
        }
        for (String name : new String[]{
                "Battery_voltage", "Battery_percent", "battery_percent", "battery_level", "battery"}) {
            Integer value = toInt(lookup(wan, name));
            if (value != null && value >= 0 && value <= 100) {
                return value;
            }
        }
        return null;
    }

    private static Integer simSlot(Map<String, String> wan) {
        Integer value = toInt(lookup(wan, "version_flag", "sim_slot"));
        return value != null && (value == 1 || value == 2) ? value : null;
    }

    private static String band(Map<String, String> wan) {
        for (String name : new String[]{"band", "network_band", "lte_band", "band_name"}) {
            String raw = lookup(wan, name);
            if (raw.isEmpty()) {
                continue;
            }
            if (NUMERIC_BAND_RE.matcher(raw).matches() && Integer.parseInt(raw) <= 0) {
                continue;
            }
            return normalizeBand(raw);
        }
        // Some firmwares put the band number in Battery_charging; 0/1/2 are
        // charging-state flags, never band numbers.
        Integer charging = toInt(lookup(wan, "Battery_charging"));
        if (charging != null && charging >= 3 && charging <= 99) {
            return "B" + charging;
        }
        return "";
    }

    private static String normalizeBand(String value) {
        String text = value.trim();
        if (NUMERIC_BAND_RE.matcher(text).matches()) {
            return "B" + text;
        }
        Matcher prefixed = BAND_PREFIX_RE.matcher(text);
        if (prefixed.matches()) {
            return "B" + prefixed.group(1);
        }
        return text;
    }
}
