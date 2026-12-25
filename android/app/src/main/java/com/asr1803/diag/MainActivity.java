package com.asr1803.diag;

import android.app.Activity;
import android.net.ConnectivityManager;
import android.net.Network;
import android.os.Bundle;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.net.URISyntaxException;
import java.util.HashMap;
import java.util.Map;

/**
 * Single-WebView shell for the diagnostic page.
 *
 * <p>The page is served from {@code assets/web/} through
 * {@link WebViewClient#shouldInterceptRequest} under the synthetic origin
 * {@code https://appassets.asr1803.invalid/web/}. Requests outside that origin,
 * and navigations to it, are blocked (403 / {@code true}). The origin rule
 * lives in {@link WebOrigins}; this class only applies it.
 *
 * <p>The page talks to the device only through {@link Bridge}, registered as
 * {@code AsrBridge}; the shell itself performs no device reads. The activity
 * binds the device Wi-Fi on resume, and each bridge read binds it again around
 * the read so a network change cannot leave traffic on the wrong route.
 */
public final class MainActivity extends Activity {
    static final String START_URL = "https://appassets.asr1803.invalid/web/index.html";
    private static final String FILE_ASSET_PREFIX = "/android_asset/";
    private static final String WEB_ASSET_ROOT = "web/";

    private WebView webView;
    private Bridge bridge;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG);
        webView = new WebView(this);
        configure(webView.getSettings());
        webView.setWebViewClient(new ShellClient());
        bridge = new Bridge(this, webView);
        webView.addJavascriptInterface(bridge, "AsrBridge");
        setContentView(webView);
        webView.loadUrl(START_URL);
    }

    @Override
    protected void onResume() {
        super.onResume();
        bindDeviceNetwork();
    }

    @Override
    protected void onDestroy() {
        if (bridge != null) {
            bridge.shutdown();
            bridge = null;
        }
        unbindDeviceNetwork();
        if (webView != null) {
            webView.removeJavascriptInterface("AsrBridge");
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    private void bindDeviceNetwork() {
        ConnectivityManager cm = getSystemService(ConnectivityManager.class);
        DeviceNetwork.unbind(cm);
        Network device = DeviceNetwork.findDeviceWifi(
                cm, Bridge.configuredAddress(this));
        DeviceNetwork.bind(cm, device);
    }

    private void unbindDeviceNetwork() {
        DeviceNetwork.unbind(getSystemService(ConnectivityManager.class));
    }

    // setAllowFileAccessFromFileURLs / setAllowUniversalAccessFromFileURLs are
    // deprecated since API 30 but remain the only switches for these protections
    // on the API levels this app supports.
    @SuppressWarnings("deprecation")
    private static void configure(WebSettings settings) {
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
    }

    private final class ShellClient extends WebViewClient {
        @Override
        public WebResourceResponse shouldInterceptRequest(
                WebView view, WebResourceRequest request) {
            String url = request.getUrl().toString();
            String assetPath = WebOrigins.isTrusted(url) ? assetPathFor(url) : null;
            if (assetPath == null) {
                return errorResponse(403, "Forbidden");
            }
            try {
                InputStream data = getAssets().open(assetPath);
                return response(200, "OK", mimeType(assetPath), data);
            } catch (IOException e) {
                return errorResponse(404, "Not Found");
            }
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            return !WebOrigins.isTrusted(request.getUrl().toString());
        }

        @Override
        public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
            // WebViewClient callbacks run on the UI thread; Bridge's
            // @JavascriptInterface methods run on the JavaBridge thread and
            // read this cached state instead of calling WebView.getUrl().
            Bridge current = bridge;
            if (current != null) {
                current.setPageUrl(url);
            }
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            Bridge current = bridge;
            if (current != null) {
                current.setPageUrl(url);
            }
        }
    }

    /** Map a trusted URL to its path under {@code assets/}, or {@code null}. */
    private static String assetPathFor(String url) {
        URI uri;
        try {
            uri = new URI(url);
        } catch (URISyntaxException e) {
            return null;
        }
        String path = uri.getPath();
        if (path == null || WebOrigins.hasTraversal(path)) {
            return null;
        }
        if ("file".equalsIgnoreCase(uri.getScheme())) {
            if (!path.startsWith(FILE_ASSET_PREFIX)) {
                return null;
            }
            path = path.substring(FILE_ASSET_PREFIX.length());
        } else {
            if (!path.startsWith("/")) {
                return null;
            }
            path = path.substring(1);
        }
        return path.startsWith(WEB_ASSET_ROOT) ? path : null;
    }

    private static WebResourceResponse response(
            int status, String reason, String mime, InputStream data) {
        Map<String, String> headers = new HashMap<>();
        headers.put("Cache-Control", "no-store");
        return new WebResourceResponse(mime, "UTF-8", status, reason, headers, data);
    }

    private static WebResourceResponse errorResponse(int status, String reason) {
        return response(status, reason, "text/plain", new ByteArrayInputStream(new byte[0]));
    }

    private static String mimeType(String path) {
        int dot = path.lastIndexOf('.');
        String extension = dot < 0 ? "" : path.substring(dot + 1);
        if ("html".equals(extension)) {
            return "text/html";
        }
        if ("js".equals(extension)) {
            return "application/javascript";
        }
        if ("css".equals(extension)) {
            return "text/css";
        }
        if ("json".equals(extension)) {
            return "application/json";
        }
        if ("svg".equals(extension)) {
            return "image/svg+xml";
        }
        if ("png".equals(extension)) {
            return "image/png";
        }
        if ("webp".equals(extension)) {
            return "image/webp";
        }
        return "application/octet-stream";
    }
}
