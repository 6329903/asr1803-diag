package com.asr1803.diag;

import java.net.URI;
import java.net.URISyntaxException;

/**
 * Allowlist for web content this app's WebView may load and act on.
 *
 * <p>Only two origins are trusted: the synthetic asset host
 * {@code https://appassets.asr1803.invalid/} (served by
 * {@link MainActivity} from {@code assets/web/}) and the packaged
 * {@code file:///android_asset/web/} tree. Every other URL is rejected: other
 * schemes (including {@code http} and {@code javascript}), lookalike hosts,
 * credentials in the authority, non-default ports, and paths containing
 * {@code .} or {@code ..} segments.
 */
final class WebOrigins {
    static final String ASSET_HOST = "appassets.asr1803.invalid";
    static final String FILE_ASSET_PREFIX = "/android_asset/web/";

    private WebOrigins() {
    }

    /** Return {@code true} only for a trusted asset URL. */
    static boolean isTrusted(String url) {
        if (url == null || url.isEmpty() || url.indexOf('\\') >= 0) {
            return false;
        }
        URI uri;
        try {
            uri = new URI(url);
        } catch (URISyntaxException e) {
            return false;
        }
        if (uri.getUserInfo() != null) {
            return false;
        }
        String scheme = uri.getScheme();
        if (scheme == null) {
            return false;
        }
        if ("https".equalsIgnoreCase(scheme)) {
            return isAssetHost(uri);
        }
        if ("file".equalsIgnoreCase(scheme)) {
            return isAndroidAsset(uri);
        }
        return false;
    }

    /** True when a decoded path contains {@code .} or {@code ..} segments. */
    static boolean hasTraversal(String path) {
        for (String segment : path.split("/", -1)) {
            if (".".equals(segment) || "..".equals(segment)) {
                return true;
            }
        }
        return false;
    }

    private static boolean isAssetHost(URI uri) {
        if (!ASSET_HOST.equalsIgnoreCase(uri.getHost())) {
            return false;
        }
        int port = uri.getPort();
        if (port != -1 && port != 443) {
            return false;
        }
        String path = uri.getPath();
        return path != null && path.startsWith("/") && !hasTraversal(path);
    }

    private static boolean isAndroidAsset(URI uri) {
        // The asset URL is the triple-slash form; file://android_asset/... (with
        // an authority) is a different, untrusted shape.
        if (uri.getAuthority() != null) {
            return false;
        }
        String path = uri.getPath();
        return path != null && path.startsWith(FILE_ASSET_PREFIX) && !hasTraversal(path);
    }
}
