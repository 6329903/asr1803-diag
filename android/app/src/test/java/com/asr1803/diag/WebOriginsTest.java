package com.asr1803.diag;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

/**
 * Pure allowlist tests for {@link WebOrigins}. The WebView itself is verified
 * on a device; only the origin rule is exercised here.
 */
public class WebOriginsTest {
    @Test
    public void accepts_asset_origin() {
        assertTrue(WebOrigins.isTrusted("https://appassets.asr1803.invalid/web/index.html"));
    }

    @Test
    public void accepts_android_asset() {
        assertTrue(WebOrigins.isTrusted("file:///android_asset/web/index.html"));
    }

    @Test
    public void rejects_everything_else() {
        for (String u : new String[]{
                "https://evil.example/", "http://appassets.asr1803.invalid/",
                "javascript:alert(1)", "file:///data/local/tmp/x.html",
                "https://appassets.asr1803.invalid.evil.example/"}) {
            assertFalse(u, WebOrigins.isTrusted(u));
        }
    }

    @Test
    public void rejects_lookalikes_ports_userinfo_and_traversal() {
        for (String u : new String[]{
                null,
                "",
                "https://appassets.asr1803.invalid:8443/web/index.html",
                "https://user@appassets.asr1803.invalid/web/index.html",
                "https://appassetsXasr1803.invalid/web/index.html",
                "data:text/html,<script>alert(1)</script>",
                "https://appassets.asr1803.invalid/web/../../evil",
                "https://appassets.asr1803.invalid\\@evil.example/web/",
                "file:///android_asset/other/index.html",
                "file:///android_asset/web/../../data/x.html",
                "file://android_asset/web/index.html"}) {
            assertFalse(String.valueOf(u), WebOrigins.isTrusted(u));
        }
    }
}
