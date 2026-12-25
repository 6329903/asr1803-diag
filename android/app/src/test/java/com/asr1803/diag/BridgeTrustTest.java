package com.asr1803.diag;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;

import org.junit.Test;

/**
 * Source checks for the WebView bridge thread contract: the
 * {@code @JavascriptInterface} methods run on the JavaBridge background
 * thread, so {@code Bridge} must never call {@code WebView.getUrl()} (a
 * UI-thread-only method) when checking whether the page is trusted. The trust
 * state is fed from {@code WebViewClient} callbacks on the UI thread instead.
 */
public class BridgeTrustTest {
    private static String source(String name) throws Exception {
        return new String(
                Files.readAllBytes(Paths.get("src/main/java/com/asr1803/diag", name)),
                StandardCharsets.UTF_8);
    }

    private static String codeOnly(String source) {
        StringBuilder out = new StringBuilder();
        for (String line : source.split("\\R")) {
            String trimmed = line.trim();
            if (trimmed.startsWith("//") || trimmed.startsWith("*") || trimmed.startsWith("/*")) {
                continue;
            }
            out.append(line).append('\n');
        }
        return out.toString();
    }

    @Test
    public void bridgeTrustUsesUiThreadCachedStateInsteadOfGetUrl() throws Exception {
        String bridge = source("Bridge.java");
        assertFalse("Bridge must not call WebView.getUrl() on the JavaBridge thread",
                codeOnly(bridge).contains(".getUrl()"));
        assertTrue(bridge.contains("pageTrusted"));
        assertTrue(bridge.contains("void setPageUrl("));
    }

    @Test
    public void activityFeedsTrustStateFromWebViewClientCallbacks() throws Exception {
        String activity = source("MainActivity.java");
        assertTrue(activity.contains("onPageStarted"));
        assertTrue(activity.contains("onPageFinished"));
        assertTrue(activity.contains("setPageUrl"));
    }
}
