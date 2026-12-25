package com.asr1803.diag;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.SocketTimeoutException;
import java.net.URI;
import java.net.URISyntaxException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * Manual update check and one-click self-update against GitHub Releases.
 *
 * <p>The only outbound requests outside the device address and the opt-in
 * connectivity probe, and they only run when the user taps "检查更新" /
 * "下载并安装": HTTPS {@code GET} to
 * {@code https://api.github.com/repos/<owner>/<repo>/releases/latest} and,
 * when a newer release exists, a download of the APK asset.
 *
 * <p>Security constraints: HTTPS only on the fixed host {@code api.github.com}
 * for the API, redirects are never followed there; asset downloads may follow
 * redirects only to the GitHub download hosts and must match the release
 * asset's SHA-256 digest before the installer is invoked. Links are exposed
 * only when they are {@code https://github.com/...}. Version parsing, repo
 * validation, link filtering, JSON mapping and digest parsing are pure
 * functions covered by JVM tests.
 */
final class UpdateChecker {
    /** GitHub repository publishing the releases (same as PC update.py). */
    static final String REPO = "6329903/asr1803-diag";
    /**
     * Android releases are tagged {@code android-vX.Y.Z}; PC releases use
     * {@code pc-vX.Y.Z} (update.py). Each client only considers its own
     * prefix so the two platforms can be released independently.
     */
    static final String TAG_PREFIX = "android-v";
    static final int RELEASES_PER_PAGE = 100;
    static final String API_HOST = "api.github.com";
    static final String WEB_HOST = "github.com";
    static final int TIMEOUT_MS = 6000;
    static final int DOWNLOAD_CONNECT_TIMEOUT_MS = 10000;
    static final int DOWNLOAD_READ_TIMEOUT_MS = 30000;
    static final int MAX_NOTES_CHARS = 4000;
    static final int MAX_ASSETS = 20;
    static final int MAX_REDIRECTS = 5;
    static final long MAX_APK_BYTES = 100L * 1024 * 1024;
    private static final int MAX_RESPONSE_BYTES = 256 * 1024;
    private static final Pattern PART = Pattern.compile("[A-Za-z0-9_.-]+");
    private static final Pattern SHA256_HEX = Pattern.compile("[0-9a-fA-F]{64}");
    private static final String[] PLACEHOLDER_OWNERS = {
        "owner", "your-name", "your-name-here", "yourname", "your-github-name"
    };
    private static final Set<String> ALLOWED_DOWNLOAD_HOSTS = new HashSet<>(Arrays.asList(
            "github.com",
            "objects.githubusercontent.com",
            "release-assets.githubusercontent.com",
            "github-releases.githubusercontent.com"));

    private UpdateChecker() {
    }

    /** Run a check against {@link #REPO}; never throws. */
    static Map<String, Object> check(String currentVersion) {
        return check(currentVersion, REPO);
    }

    /** Run a check against {@code repo}; never throws. */
    static Map<String, Object> check(String currentVersion, String repo) {
        String current = currentVersion == null ? "" : currentVersion;
        String normalized = normalizeRepo(repo);
        if (normalized.isEmpty()) {
            return result(current, false, false,
                    "未配置更新源：发布后请在 UpdateChecker.java 填写 REPO（owner/repo）");
        }
        String url = "https://" + API_HOST + "/repos/" + normalized
                + "/releases?per_page=" + RELEASES_PER_PAGE;
        HttpResult http;
        try {
            http = httpGet(url, current);
        } catch (SocketTimeoutException e) {
            return result(current, true, false, "检查更新超时，请稍后重试");
        } catch (IOException | RuntimeException e) {
            return result(current, true, false, "无法连接更新服务，请检查网络");
        }
        if (http.status >= 300 && http.status < 400) {
            return result(current, true, false, "更新服务返回了重定向，已拒绝");
        }
        if (http.status == 403) {
            return result(current, true, false, "更新服务暂时限制了请求（403），请稍后重试");
        }
        if (http.status == 404) {
            return result(current, true, false, "未找到发布版本（404），请确认仓库已发布 Release");
        }
        if (http.status != 200) {
            return result(current, true, false, "更新服务返回异常（HTTP " + http.status + "）");
        }
        return parseReleaseList(http.body, current);
    }

    // -- pure helpers -----------------------------------------------------

    /** Parse {@code v0.1.4} / {@code 0.1.4}; {@code null} when invalid. */
    static int[] parseVersion(String value) {
        if (value == null) {
            return null;
        }
        String text = value.trim();
        if (text.startsWith("v") || text.startsWith("V")) {
            text = text.substring(1);
        }
        if (text.isEmpty()) {
            return null;
        }
        String[] parts = text.split("\\.", -1);
        int[] out = new int[parts.length];
        for (int i = 0; i < parts.length; i++) {
            String part = parts[i];
            if (part.isEmpty() || part.length() > 9) {
                return null;
            }
            for (int j = 0; j < part.length(); j++) {
                char c = part.charAt(j);
                if (c < '0' || c > '9') {
                    return null;
                }
            }
            out[i] = Integer.parseInt(part);
        }
        return out;
    }

    /** Return -1/0/1 comparing versions, or {@code null} if either is invalid. */
    static Integer compareVersions(String left, String right) {
        int[] a = parseVersion(left);
        int[] b = parseVersion(right);
        if (a == null || b == null) {
            return null;
        }
        int width = Math.max(a.length, b.length);
        for (int i = 0; i < width; i++) {
            int av = i < a.length ? a[i] : 0;
            int bv = i < b.length ? b[i] : 0;
            if (av != bv) {
                return av < bv ? -1 : 1;
            }
        }
        return 0;
    }

    static boolean isNewer(String latest, String current) {
        Integer cmp = compareVersions(latest, current);
        return cmp != null && cmp > 0;
    }

    /** Return a valid {@code owner/repo}, or {@code ""} when unconfigured. */
    static String normalizeRepo(String repo) {
        if (repo == null) {
            return "";
        }
        String text = repo.trim();
        String lower = text.toLowerCase(Locale.ROOT);
        if (lower.startsWith("https://github.com/")) {
            text = text.substring("https://github.com/".length());
            while (text.endsWith("/")) {
                text = text.substring(0, text.length() - 1);
            }
            if (text.endsWith(".git")) {
                text = text.substring(0, text.length() - 4);
            }
        }
        int slash = text.indexOf('/');
        if (slash <= 0 || slash != text.lastIndexOf('/') || slash == text.length() - 1) {
            return "";
        }
        String owner = text.substring(0, slash);
        String name = text.substring(slash + 1);
        if (!PART.matcher(owner).matches() || !PART.matcher(name).matches()) {
            return "";
        }
        if (owner.equals(".") || owner.equals("..") || name.equals(".") || name.equals("..")) {
            return "";
        }
        String ownerLower = owner.toLowerCase(Locale.ROOT);
        if (ownerLower.contains("your-")) {
            return "";
        }
        for (String placeholder : PLACEHOLDER_OWNERS) {
            if (ownerLower.equals(placeholder)) {
                return "";
            }
        }
        return owner + "/" + name;
    }

    /** Return {@code value} only when it is an {@code https://github.com} link. */
    static String safeGithubUrl(String value) {
        if (value == null) {
            return "";
        }
        String text = value.trim();
        if (text.isEmpty()) {
            return "";
        }
        try {
            URI uri = new URI(text);
            if (!"https".equalsIgnoreCase(uri.getScheme())) {
                return "";
            }
            if (!WEB_HOST.equalsIgnoreCase(uri.getHost())) {
                return "";
            }
            if (uri.getUserInfo() != null) {
                return "";
            }
            return text;
        } catch (URISyntaxException e) {
            return "";
        }
    }

    static boolean isAllowedGithubUrl(String value) {
        return !safeGithubUrl(value).isEmpty();
    }

    /** Return {@code value} only for https links on GitHub download hosts. */
    static String safeDownloadUrl(String value) {
        if (value == null) {
            return "";
        }
        String text = value.trim();
        if (text.isEmpty()) {
            return "";
        }
        try {
            URI uri = new URI(text);
            if (!"https".equalsIgnoreCase(uri.getScheme())) {
                return "";
            }
            String host = uri.getHost();
            if (host == null
                    || !ALLOWED_DOWNLOAD_HOSTS.contains(host.toLowerCase(Locale.ROOT))) {
                return "";
            }
            if (uri.getUserInfo() != null) {
                return "";
            }
            return text;
        } catch (URISyntaxException e) {
            return "";
        }
    }

    /** Extract the SHA-256 hex digest from GitHub's {@code sha256:<hex>} field. */
    static String parseDigest(String value) {
        if (value == null) {
            return "";
        }
        String text = value.trim();
        int colon = text.indexOf(':');
        if (colon <= 0) {
            return "";
        }
        if (!"sha256".equalsIgnoreCase(text.substring(0, colon))) {
            return "";
        }
        String hex = text.substring(colon + 1).trim();
        return SHA256_HEX.matcher(hex).matches() ? hex.toLowerCase(Locale.ROOT) : "";
    }

    static Map<String, Object> selectApkAsset(List<Map<String, Object>> assets) {
        for (Map<String, Object> asset : assets) {
            Object name = asset.get("name");
            Object url = asset.get("url");
            if (name != null
                    && String.valueOf(name).toLowerCase(Locale.ROOT).endsWith(".apk")
                    && url != null
                    && !safeDownloadUrl(String.valueOf(url)).isEmpty()) {
                return asset;
            }
        }
        return null;
    }

    /**
     * Map a GitHub {@code /releases} JSON array into the bridge result.
     *
     * <p>Only stable (non-draft, non-prerelease) releases tagged with
     * {@link #TAG_PREFIX} are considered; the highest version wins. PC
     * releases ({@code pc-v*}) are ignored so both platforms update
     * independently. When no Android release exists yet the result is
     * "up to date".
     */
    static Map<String, Object> parseReleaseList(String json, String currentVersion) {
        String current = currentVersion == null ? "" : currentVersion;
        JsonArray array;
        try {
            JsonElement parsed = JsonParser.parseString(json == null ? "" : json);
            if (parsed == null || !parsed.isJsonArray()) {
                return result(current, true, false, "更新服务返回了无法解析的内容");
            }
            array = parsed.getAsJsonArray();
        } catch (RuntimeException e) {
            return result(current, true, false, "更新服务返回了无法解析的内容");
        }
        JsonObject best = null;
        int[] bestVersion = null;
        String bestText = "";
        for (int i = 0; i < array.size(); i++) {
            JsonElement element = array.get(i);
            if (!element.isJsonObject()) {
                continue;
            }
            JsonObject item = element.getAsJsonObject();
            if (booleanField(item, "draft") || booleanField(item, "prerelease")) {
                continue;
            }
            String tag = string(item, "tag_name", 100).trim();
            if (!tag.toLowerCase(Locale.ROOT).startsWith(TAG_PREFIX)) {
                continue;
            }
            String versionText = tag.substring(TAG_PREFIX.length()).trim();
            if (versionText.startsWith("v") || versionText.startsWith("V")) {
                versionText = versionText.substring(1);
            }
            int[] version = parseVersion(versionText);
            if (version == null) {
                continue;
            }
            if (bestVersion == null || compareVersionArrays(version, bestVersion) > 0) {
                best = item;
                bestVersion = version;
                bestText = versionText;
            }
        }
        if (best == null) {
            return result(current, true, true, "");
        }
        JsonObject normalized = best.deepCopy();
        normalized.addProperty("tag_name", "v" + bestText);
        return parseReleaseObject(normalized, current);
    }

    /** Map a single release JSON object into the bridge result. */
    static Map<String, Object> parseRelease(String json, String currentVersion) {
        String current = currentVersion == null ? "" : currentVersion;
        JsonObject root;
        try {
            JsonElement parsed = JsonParser.parseString(json == null ? "" : json);
            if (parsed == null || !parsed.isJsonObject()) {
                return result(current, true, false, "更新服务返回了无法解析的内容");
            }
            root = parsed.getAsJsonObject();
        } catch (RuntimeException e) {
            return result(current, true, false, "更新服务返回了无法解析的内容");
        }
        return parseReleaseObject(root, current);
    }

    private static Map<String, Object> parseReleaseObject(
            JsonObject root, String current) {
        String latest = string(root, "tag_name", 60).trim();
        if (latest.isEmpty() || parseVersion(latest) == null) {
            return result(current, true, false, "发布版本号无效");
        }
        Map<String, Object> out = result(current, true, true, "");
        out.put("latest", latest);
        out.put("hasUpdate", isNewer(latest, current));
        out.put("url", safeGithubUrl(string(root, "html_url", 500)));
        out.put("name", string(root, "name", 200).trim());
        out.put("notes", string(root, "body", MAX_NOTES_CHARS));
        out.put("publishedAt", string(root, "published_at", 40).trim());
        List<Map<String, Object>> assets = new ArrayList<>();
        JsonElement rawAssets = root.get("assets");
        if (rawAssets != null && rawAssets.isJsonArray()) {
            JsonArray array = rawAssets.getAsJsonArray();
            for (int i = 0; i < array.size() && assets.size() < MAX_ASSETS; i++) {
                JsonElement item = array.get(i);
                if (!item.isJsonObject()) {
                    continue;
                }
                JsonObject object = item.getAsJsonObject();
                String name = string(object, "name", 120).trim();
                String url = safeGithubUrl(string(object, "browser_download_url", 500));
                if (name.isEmpty() || url.isEmpty()) {
                    continue;
                }
                Map<String, Object> asset = new LinkedHashMap<>();
                asset.put("name", name);
                asset.put("url", url);
                asset.put("sha256", parseDigest(string(object, "digest", 100)));
                long size = 0L;
                JsonElement rawSize = object.get("size");
                if (rawSize != null && rawSize.isJsonPrimitive()
                        && rawSize.getAsJsonPrimitive().isNumber()) {
                    size = Math.max(0L, rawSize.getAsLong());
                }
                asset.put("size", size);
                assets.add(asset);
            }
        }
        Map<String, Object> asset = selectApkAsset(assets);
        out.put("assets", assets);
        out.put("asset", asset);
        out.put("installable", asset != null
                && asset.get("sha256") != null
                && !String.valueOf(asset.get("sha256")).isEmpty());
        return out;
    }

    /**
     * Download an APK asset to {@code dest}, following only GitHub redirects
     * and verifying the SHA-256 digest. Returns the verified digest.
     */
    static String downloadAsset(String url, String expectedSha256, File dest)
            throws IOException {
        String expected = expectedSha256 == null
                ? "" : expectedSha256.trim().toLowerCase(Locale.ROOT);
        if (!SHA256_HEX.matcher(expected).matches()) {
            throw new IOException("更新包缺少校验值，已阻止自动安装");
        }
        String current = safeDownloadUrl(url);
        if (current.isEmpty()) {
            throw new IOException("更新包地址无效");
        }
        File parent = dest.getParentFile();
        if (parent != null && !parent.isDirectory() && !parent.mkdirs()) {
            throw new IOException("无法创建更新目录");
        }
        File tmp = new File(dest.getPath() + ".part");
        MessageDigest sha256;
        try {
            sha256 = MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException e) {
            throw new IOException("系统不支持 SHA-256 校验");
        }
        HttpURLConnection connection = null;
        try {
            for (int hop = 0; ; hop++) {
                connection = openDownload(current);
                int status = connection.getResponseCode();
                if (status >= 300 && status < 400) {
                    String location = connection.getHeaderField("Location");
                    connection.disconnect();
                    connection = null;
                    if (hop >= MAX_REDIRECTS) {
                        throw new IOException("更新包重定向次数过多");
                    }
                    String next = resolveUrl(current, location);
                    if (next.isEmpty()) {
                        throw new IOException("更新包重定向到了不受信任的地址");
                    }
                    current = next;
                    continue;
                }
                if (status != 200) {
                    throw new IOException("下载更新包失败（HTTP " + status + "）");
                }
                long total = 0;
                try (InputStream in = connection.getInputStream();
                     FileOutputStream out = new FileOutputStream(tmp)) {
                    byte[] buffer = new byte[16384];
                    int read;
                    while ((read = in.read(buffer)) != -1) {
                        total += read;
                        if (total > MAX_APK_BYTES) {
                            throw new IOException("更新包过大，已停止下载");
                        }
                        out.write(buffer, 0, read);
                        sha256.update(buffer, 0, read);
                    }
                    out.getFD().sync();
                }
                break;
            }
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
        String actual = hex(sha256.digest());
        if (!actual.equals(expected)) {
            //noinspection ResultOfMethodCallIgnored
            tmp.delete();
            throw new IOException("更新包校验失败（SHA-256 不一致），已删除下载文件");
        }
        if (dest.exists()) {
            //noinspection ResultOfMethodCallIgnored
            dest.delete();
        }
        if (!tmp.renameTo(dest)) {
            //noinspection ResultOfMethodCallIgnored
            tmp.delete();
            throw new IOException("保存更新包失败");
        }
        return actual;
    }

    // -- internals --------------------------------------------------------

    private static HttpURLConnection openDownload(String urlString) throws IOException {
        URL url = new URL(urlString);
        if (!"https".equalsIgnoreCase(url.getProtocol())
                || url.getUserInfo() != null
                || !ALLOWED_DOWNLOAD_HOSTS.contains(url.getHost().toLowerCase(Locale.ROOT))) {
            throw new IOException("更新包地址无效");
        }
        HttpURLConnection connection = (HttpURLConnection) url.openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(DOWNLOAD_CONNECT_TIMEOUT_MS);
        connection.setReadTimeout(DOWNLOAD_READ_TIMEOUT_MS);
        connection.setRequestMethod("GET");
        connection.setRequestProperty("User-Agent", "asr1803-diag");
        connection.setUseCaches(false);
        return connection;
    }

    private static String resolveUrl(String base, String location) {
        if (location == null || location.trim().isEmpty()) {
            return "";
        }
        try {
            URL resolved = new URL(new URL(base), location.trim());
            return safeDownloadUrl(resolved.toString());
        } catch (IOException e) {
            return "";
        }
    }

    private static String hex(byte[] bytes) {
        StringBuilder builder = new StringBuilder(bytes.length * 2);
        for (byte value : bytes) {
            builder.append(String.format(Locale.ROOT, "%02x", value & 0xFF));
        }
        return builder.toString();
    }

    private static boolean booleanField(JsonObject object, String key) {
        JsonElement element = object.get(key);
        return element != null
                && element.isJsonPrimitive()
                && element.getAsJsonPrimitive().isBoolean()
                && element.getAsBoolean();
    }

    private static int compareVersionArrays(int[] a, int[] b) {
        int width = Math.max(a.length, b.length);
        for (int i = 0; i < width; i++) {
            int av = i < a.length ? a[i] : 0;
            int bv = i < b.length ? b[i] : 0;
            if (av != bv) {
                return av < bv ? -1 : 1;
            }
        }
        return 0;
    }

    private static String string(JsonObject object, String key, int maxChars) {
        JsonElement element = object.get(key);
        if (element == null || !element.isJsonPrimitive()
                || !element.getAsJsonPrimitive().isString()) {
            return "";
        }
        String text = element.getAsString();
        return text.length() > maxChars ? text.substring(0, maxChars) : text;
    }

    private static Map<String, Object> result(
            String current, boolean configured, boolean ok, String error) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("ok", ok);
        out.put("configured", configured);
        out.put("current", current);
        out.put("latest", "");
        out.put("hasUpdate", false);
        out.put("url", "");
        out.put("name", "");
        out.put("notes", "");
        out.put("publishedAt", "");
        out.put("assets", new ArrayList<Map<String, Object>>());
        out.put("asset", null);
        out.put("installable", false);
        out.put("error", error == null ? "" : error);
        return out;
    }

    private static HttpResult httpGet(String urlString, String current) throws IOException {
        URL url = new URL(urlString);
        if (!"https".equalsIgnoreCase(url.getProtocol())
                || !API_HOST.equalsIgnoreCase(url.getHost())) {
            throw new IOException("unsupported update URL");
        }
        HttpURLConnection connection = (HttpURLConnection) url.openConnection();
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(TIMEOUT_MS);
            connection.setReadTimeout(TIMEOUT_MS);
            connection.setRequestMethod("GET");
            connection.setRequestProperty("Accept", "application/vnd.github+json");
            connection.setRequestProperty("User-Agent", "asr1803-diag/" + current);
            connection.setUseCaches(false);
            int status = connection.getResponseCode();
            if (status != 200) {
                return new HttpResult(status, "");
            }
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream in = connection.getInputStream()) {
                byte[] buffer = new byte[8192];
                int read;
                while ((read = in.read(buffer)) != -1) {
                    out.write(buffer, 0, read);
                    if (out.size() >= MAX_RESPONSE_BYTES) {
                        break;
                    }
                }
            }
            byte[] bytes = out.toByteArray();
            if (bytes.length > MAX_RESPONSE_BYTES) {
                byte[] capped = new byte[MAX_RESPONSE_BYTES];
                System.arraycopy(bytes, 0, capped, 0, MAX_RESPONSE_BYTES);
                bytes = capped;
            }
            return new HttpResult(status, new String(bytes, StandardCharsets.UTF_8));
        } finally {
            connection.disconnect();
        }
    }

    private static final class HttpResult {
        final int status;
        final String body;

        HttpResult(int status, String body) {
            this.status = status;
            this.body = body;
        }
    }
}
