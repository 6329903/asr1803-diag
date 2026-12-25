package com.asr1803.diag;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.io.File;
import java.io.IOException;
import java.util.List;
import java.util.Map;

import org.junit.Test;

/**
 * Pure JVM tests for {@link UpdateChecker}: version comparison, repo
 * validation, GitHub link filtering, digest parsing and release JSON mapping.
 * The HTTPS request and APK download are thin and not exercised here.
 */
public class UpdateCheckerTest {
    private static final String TAG_URL =
            "https://github.com/6329903/asr1803-diag/releases/tag/v0.1.5";
    private static final String APK_URL =
            "https://github.com/6329903/asr1803-diag/releases/download/v0.1.5/asr1803-diag.apk";
    private static final String EXE_URL =
            "https://github.com/6329903/asr1803-diag/releases/download/v0.1.5/asr1803-diag.exe";
    private static final String APK_SHA = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

    private static String releaseJson(String tag, String htmlUrl) {
        return "{"
                + "\"tag_name\":\"" + tag + "\","
                + "\"name\":\"ASR 1803 检测工具 0.1.5\","
                + "\"html_url\":\"" + htmlUrl + "\","
                + "\"body\":\"修复若干问题\","
                + "\"published_at\":\"2026-12-25T04:00:00Z\","
                + "\"assets\":["
                + "{\"name\":\"asr1803-diag.apk\",\"size\":290237,\"digest\":\"sha256:" + APK_SHA
                + "\",\"browser_download_url\":\"" + APK_URL + "\"},"
                + "{\"name\":\"asr1803-diag.exe\",\"size\":1234,\"digest\":\"sha256:" + APK_SHA
                + "\",\"browser_download_url\":\"" + EXE_URL + "\"},"
                + "{\"name\":\"evil\",\"browser_download_url\":\"https://evil.example/evil.exe\"},"
                + "{\"name\":\"http\",\"browser_download_url\":\"http://github.com/x/y\"}"
                + "]}";
    }

    @Test
    public void parseVersionAcceptsOptionalVPrefix() {
        assertArrayEqualsInt(new int[]{0, 1, 4}, UpdateChecker.parseVersion("0.1.4"));
        assertArrayEqualsInt(new int[]{0, 1, 4}, UpdateChecker.parseVersion("v0.1.4"));
        assertArrayEqualsInt(new int[]{1, 2}, UpdateChecker.parseVersion(" V1.2 "));
        assertNull(UpdateChecker.parseVersion(""));
        assertNull(UpdateChecker.parseVersion("v"));
        assertNull(UpdateChecker.parseVersion("1.x.3"));
        assertNull(UpdateChecker.parseVersion("1.2.3-beta"));
        assertNull(UpdateChecker.parseVersion(null));
    }

    @Test
    public void compareVersions() {
        assertEquals(Integer.valueOf(1), UpdateChecker.compareVersions("0.1.4", "0.1.3"));
        assertEquals(Integer.valueOf(0), UpdateChecker.compareVersions("v0.1.3", "0.1.3"));
        assertEquals(Integer.valueOf(0), UpdateChecker.compareVersions("0.1", "0.1.0"));
        assertEquals(Integer.valueOf(-1), UpdateChecker.compareVersions("0.1.2", "0.1.10"));
        assertEquals(Integer.valueOf(1), UpdateChecker.compareVersions("1.0", "0.9.9"));
        assertNull(UpdateChecker.compareVersions("nightly", "0.1.0"));
        assertNull(UpdateChecker.compareVersions("0.1.0", null));
    }

    @Test
    public void isNewer() {
        assertTrue(UpdateChecker.isNewer("v0.1.5", "0.1.4"));
        assertFalse(UpdateChecker.isNewer("0.1.4", "0.1.4"));
        assertFalse(UpdateChecker.isNewer("0.1.2", "0.1.4"));
        assertFalse(UpdateChecker.isNewer("bad", "0.1.4"));
    }

    @Test
    public void defaultRepoConstantIsConfigured() {
        assertEquals("6329903/asr1803-diag", UpdateChecker.normalizeRepo(UpdateChecker.REPO));
    }

    @Test
    public void normalizeRepo() {
        assertEquals("Alice/asr1803-diag", UpdateChecker.normalizeRepo("Alice/asr1803-diag"));
        assertEquals("Alice/asr1803-diag",
                UpdateChecker.normalizeRepo("https://github.com/Alice/asr1803-diag.git"));
        assertEquals("a/b", UpdateChecker.normalizeRepo(" https://github.com/a/b/ "));
        assertEquals("", UpdateChecker.normalizeRepo(""));
        assertEquals("", UpdateChecker.normalizeRepo(null));
        assertEquals("", UpdateChecker.normalizeRepo("no-slash"));
        assertEquals("", UpdateChecker.normalizeRepo("a/b/c"));
        assertEquals("", UpdateChecker.normalizeRepo("a b/c"));
        assertEquals("", UpdateChecker.normalizeRepo("a/.."));
        assertEquals("", UpdateChecker.normalizeRepo("owner/repo"));
        assertEquals("", UpdateChecker.normalizeRepo("your-name/asr1803-diag"));
    }

    @Test
    public void safeGithubUrlOnlyAllowsHttpsGithub() {
        assertEquals(TAG_URL, UpdateChecker.safeGithubUrl(TAG_URL));
        assertEquals("", UpdateChecker.safeGithubUrl("http://github.com/a/b"));
        assertEquals("", UpdateChecker.safeGithubUrl("https://evil.example/a/b"));
        assertEquals("", UpdateChecker.safeGithubUrl("https://github.com.evil.example/a"));
        assertEquals("", UpdateChecker.safeGithubUrl("https://user@github.com/a/b"));
        assertEquals("", UpdateChecker.safeGithubUrl("javascript:alert(1)"));
        assertEquals("", UpdateChecker.safeGithubUrl(""));
        assertEquals("", UpdateChecker.safeGithubUrl(null));
        assertTrue(UpdateChecker.isAllowedGithubUrl(TAG_URL));
        assertFalse(UpdateChecker.isAllowedGithubUrl("https://evil.example/"));
    }

    @Test
    public void safeDownloadUrlAllowsOnlyGithubDownloadHosts() {
        assertEquals(APK_URL, UpdateChecker.safeDownloadUrl(APK_URL));
        assertEquals("https://objects.githubusercontent.com/abc",
                UpdateChecker.safeDownloadUrl("https://objects.githubusercontent.com/abc"));
        assertEquals("https://release-assets.githubusercontent.com/x",
                UpdateChecker.safeDownloadUrl("https://release-assets.githubusercontent.com/x"));
        assertEquals("", UpdateChecker.safeDownloadUrl("http://github.com/a/b"));
        assertEquals("", UpdateChecker.safeDownloadUrl("https://evil.example/a.apk"));
        assertEquals("", UpdateChecker.safeDownloadUrl("https://github.com.evil.example/a"));
        assertEquals("", UpdateChecker.safeDownloadUrl("https://user@github.com/a"));
        assertEquals("", UpdateChecker.safeDownloadUrl("file:///etc/passwd"));
        assertEquals("", UpdateChecker.safeDownloadUrl(null));
    }

    @Test
    public void parseDigest() {
        assertEquals(APK_SHA, UpdateChecker.parseDigest("sha256:" + APK_SHA.toUpperCase()));
        assertEquals("", UpdateChecker.parseDigest("sha256:abc"));
        assertEquals("", UpdateChecker.parseDigest("md5:" + APK_SHA));
        assertEquals("", UpdateChecker.parseDigest(APK_SHA));
        assertEquals("", UpdateChecker.parseDigest(null));
    }

    @Test
    public void selectApkAsset() {
        Map<String, Object> exe = new java.util.LinkedHashMap<>();
        exe.put("name", "asr1803-diag.exe");
        exe.put("url", EXE_URL);
        Map<String, Object> apk = new java.util.LinkedHashMap<>();
        apk.put("name", "asr1803-diag.apk");
        apk.put("url", APK_URL);
        Map<String, Object> bad = new java.util.LinkedHashMap<>();
        bad.put("name", "bad.apk");
        bad.put("url", "https://evil.example/bad.apk");
        assertEquals(apk, UpdateChecker.selectApkAsset(java.util.Arrays.asList(exe, bad, apk)));
        assertNull(UpdateChecker.selectApkAsset(java.util.Collections.singletonList(exe)));
        assertNull(UpdateChecker.selectApkAsset(java.util.Collections.<Map<String, Object>>emptyList()));
    }

    @Test
    public void parseReleaseNewer() {
        Map<String, Object> result = UpdateChecker.parseRelease(
                releaseJson("v0.1.5", TAG_URL), "0.1.4");
        assertEquals(Boolean.TRUE, result.get("ok"));
        assertEquals(Boolean.TRUE, result.get("configured"));
        assertEquals(Boolean.TRUE, result.get("hasUpdate"));
        assertEquals("v0.1.5", result.get("latest"));
        assertEquals("0.1.4", result.get("current"));
        assertEquals(TAG_URL, result.get("url"));
        assertEquals("修复若干问题", result.get("notes"));
        assertEquals("ASR 1803 检测工具 0.1.5", result.get("name"));
        assertEquals(Boolean.TRUE, result.get("installable"));
        @SuppressWarnings("unchecked")
        Map<String, Object> asset = (Map<String, Object>) result.get("asset");
        assertNotNull(asset);
        assertEquals("asr1803-diag.apk", asset.get("name"));
        assertEquals(APK_URL, asset.get("url"));
        assertEquals(APK_SHA, asset.get("sha256"));
        assertEquals(290237L, asset.get("size"));
        @SuppressWarnings("unchecked")
        List<Map<String, Object>> assets = (List<Map<String, Object>>) result.get("assets");
        assertEquals(2, assets.size());
        assertEquals(EXE_URL, assets.get(1).get("url"));
    }

    @Test
    public void parseReleaseMissingDigestIsNotInstallable() {
        String json = "{\"tag_name\":\"v0.1.5\",\"assets\":[{\"name\":\"asr1803-diag.apk\","
                + "\"browser_download_url\":\"" + APK_URL + "\"}]}";
        Map<String, Object> result = UpdateChecker.parseRelease(json, "0.1.4");
        assertEquals(Boolean.TRUE, result.get("hasUpdate"));
        assertNotNull(result.get("asset"));
        assertEquals(Boolean.FALSE, result.get("installable"));
    }

    @Test
    public void parseReleaseNotNewer() {
        assertEquals(Boolean.FALSE, UpdateChecker.parseRelease(
                releaseJson("v0.1.4", TAG_URL), "0.1.4").get("hasUpdate"));
        assertEquals(Boolean.FALSE, UpdateChecker.parseRelease(
                releaseJson("0.1.2", TAG_URL), "0.1.4").get("hasUpdate"));
    }

    @Test
    public void parseReleaseRejectsBadShapes() {
        Map<String, Object> notJson = UpdateChecker.parseRelease("not json", "0.1.4");
        assertEquals(Boolean.FALSE, notJson.get("ok"));
        assertTrue(String.valueOf(notJson.get("error")).contains("无法解析"));
        assertEquals(Boolean.FALSE, UpdateChecker.parseRelease("[]", "0.1.4").get("ok"));
        Map<String, Object> badTag = UpdateChecker.parseRelease(
                releaseJson("nightly", TAG_URL), "0.1.4");
        assertEquals(Boolean.FALSE, badTag.get("ok"));
        assertTrue(String.valueOf(badTag.get("error")).contains("版本号"));
    }

    @Test
    public void parseReleaseDropsUntrustedLinks() {
        Map<String, Object> result = UpdateChecker.parseRelease(
                releaseJson("v0.1.5", "http://github.com/a/b"), "0.1.4");
        assertEquals(Boolean.TRUE, result.get("ok"));
        assertEquals("", result.get("url"));
        Map<String, Object> evil = UpdateChecker.parseRelease(
                "{\"tag_name\":\"v0.1.5\",\"html_url\":\"https://evil.example/x\","
                        + "\"assets\":[{\"name\":\"x.apk\",\"browser_download_url\":\"https://evil.example/x.apk\"}]}",
                "0.1.4");
        assertEquals("", evil.get("url"));
        assertTrue(((List<?>) evil.get("assets")).isEmpty());
        assertNull(evil.get("asset"));
        assertEquals(Boolean.FALSE, evil.get("installable"));
    }

    @Test
    public void parseReleaseCapsNotes() {
        StringBuilder body = new StringBuilder();
        for (int i = 0; i < 5000; i++) {
            body.append('x');
        }
        String json = "{\"tag_name\":\"v0.1.5\",\"body\":\"" + body + "\"}";
        Map<String, Object> result = UpdateChecker.parseRelease(json, "0.1.4");
        assertEquals(UpdateChecker.MAX_NOTES_CHARS,
                String.valueOf(result.get("notes")).length());
    }

    @Test
    public void parseReleaseListOnlyUsesAndroidPrefixedStableReleases() {
        String json = "["
                + "{\"tag_name\":\"pc-v9.9.9\",\"assets\":[]},"
                + "{\"tag_name\":\"android-v2.0.0\",\"prerelease\":true,"
                + "\"assets\":[{\"name\":\"asr1803-diag.apk\",\"browser_download_url\":\"" + APK_URL + "\"}]},"
                + "{\"tag_name\":\"android-v3.0.0\",\"draft\":true,\"assets\":[]},"
                + "{\"tag_name\":\"android-vnightly\",\"assets\":[]},"
                + "{\"tag_name\":\"v8.8.8\",\"assets\":[]},"
                + releaseJson("android-v0.1.5", TAG_URL)
                + "]";
        Map<String, Object> result = UpdateChecker.parseReleaseList(json, "0.1.4");
        assertEquals(Boolean.TRUE, result.get("ok"));
        assertEquals(Boolean.TRUE, result.get("hasUpdate"));
        assertEquals("v0.1.5", result.get("latest"));
        assertEquals(Boolean.TRUE, result.get("installable"));
        @SuppressWarnings("unchecked")
        Map<String, Object> asset = (Map<String, Object>) result.get("asset");
        assertEquals("asr1803-diag.apk", asset.get("name"));
    }

    @Test
    public void parseReleaseListPicksHighestAndroidVersion() {
        String json = "["
                + releaseJson("android-v0.1.4", TAG_URL) + ","
                + releaseJson("android-v0.1.12", TAG_URL)
                + "]";
        Map<String, Object> result = UpdateChecker.parseReleaseList(json, "0.1.11");
        assertEquals("v0.1.12", result.get("latest"));
        assertEquals(Boolean.TRUE, result.get("hasUpdate"));
    }

    @Test
    public void parseReleaseListWithoutAndroidReleaseIsUpToDate() {
        String json = "[" + releaseJson("pc-v9.9.9", TAG_URL) + "]";
        Map<String, Object> result = UpdateChecker.parseReleaseList(json, "0.1.4");
        assertEquals(Boolean.TRUE, result.get("ok"));
        assertEquals(Boolean.TRUE, result.get("configured"));
        assertEquals(Boolean.FALSE, result.get("hasUpdate"));
        assertEquals("", result.get("latest"));
        assertNull(result.get("asset"));
        assertEquals(Boolean.FALSE, result.get("installable"));
    }

    @Test
    public void parseReleaseListRejectsBadShapes() {
        Map<String, Object> notArray = UpdateChecker.parseReleaseList(
                releaseJson("android-v0.1.5", TAG_URL), "0.1.4");
        assertEquals(Boolean.FALSE, notArray.get("ok"));
        assertTrue(String.valueOf(notArray.get("error")).contains("无法解析"));
        Map<String, Object> notJson = UpdateChecker.parseReleaseList("nope", "0.1.4");
        assertEquals(Boolean.FALSE, notJson.get("ok"));
    }

    @Test
    public void unconfiguredRepoMakesNoRequest() {
        Map<String, Object> result = UpdateChecker.check("0.1.4", "");
        assertEquals(Boolean.FALSE, result.get("ok"));
        assertEquals(Boolean.FALSE, result.get("configured"));
        assertEquals(Boolean.FALSE, result.get("hasUpdate"));
        assertTrue(String.valueOf(result.get("error")).contains("未配置更新源"));
        assertNotNull(result.get("assets"));
        assertNull(result.get("asset"));
        assertEquals(Boolean.FALSE, result.get("installable"));
    }

    @Test
    public void downloadAssetRejectsBadInputWithoutNetwork() throws Exception {
        File dest = new File(System.getProperty("java.io.tmpdir"),
                "asr1803-update-test-" + System.nanoTime() + ".apk");
        try {
            UpdateChecker.downloadAsset("https://evil.example/a.apk", APK_SHA, dest);
            fail("bad host must be rejected");
        } catch (IOException expected) {
            assertTrue(expected.getMessage().contains("无效"));
        }
        try {
            UpdateChecker.downloadAsset(APK_URL, "", dest);
            fail("missing digest must be rejected");
        } catch (IOException expected) {
            assertTrue(expected.getMessage().contains("校验值"));
        }
        assertFalse(dest.exists());
    }

    private static void assertArrayEqualsInt(int[] expected, int[] actual) {
        assertNotNull(actual);
        assertEquals(expected.length, actual.length);
        for (int i = 0; i < expected.length; i++) {
            assertEquals(expected[i], actual[i]);
        }
    }
}
