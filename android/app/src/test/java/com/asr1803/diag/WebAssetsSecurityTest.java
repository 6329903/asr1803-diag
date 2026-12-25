package com.asr1803.diag;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.regex.Pattern;

import org.junit.Test;

/**
 * Static security checks for the bundled page.
 *
 * <p>The page renders every device-derived string and must stay free of HTML
 * injection sinks, network APIs, external resources and inline scripts. This
 * is a source scan, not a browser test: the page itself is exercised manually
 * on a device.
 */
public class WebAssetsSecurityTest {
    private static final Pattern INLINE_SCRIPT =
            Pattern.compile("<script(?![^>]*\\bsrc\\s*=)[^>]*>", Pattern.CASE_INSENSITIVE);
    private static final Pattern EVENT_HANDLER =
            Pattern.compile("\\son[a-z]+\\s*=", Pattern.CASE_INSENSITIVE);

    private String asset(String name) throws Exception {
        return new String(
                Files.readAllBytes(Paths.get("src/main/assets/web", name)),
                StandardCharsets.UTF_8);
    }

    @Test
    public void no_innerhtml() throws Exception {
        assertFalse(asset("app.js").contains("innerHTML"));
    }

    @Test
    public void no_fetch_or_xhr() throws Exception {
        String js = asset("app.js");
        assertFalse(js.contains("fetch("));
        assertFalse(js.contains("XMLHttpRequest"));
    }

    @Test
    public void no_external_urls() throws Exception {
        for (String name : new String[]{"index.html", "app.js", "style.css"}) {
            String text = asset(name);
            assertFalse(name, text.contains("http://"));
            assertFalse(name, text.contains("https://"));
        }
    }

    @Test
    public void uses_text_content_and_native_callback() throws Exception {
        String js = asset("app.js");
        assertTrue(js.contains("textContent"));
        assertTrue(js.contains("onNativeResult"));
    }

    @Test
    public void no_inline_scripts_or_event_handlers() throws Exception {
        String html = asset("index.html");
        assertFalse("inline <script>", INLINE_SCRIPT.matcher(html).find());
        assertFalse("inline event handler", EVENT_HANDLER.matcher(html).find());
        assertFalse("javascript: URL", html.contains("javascript:"));
    }
}
