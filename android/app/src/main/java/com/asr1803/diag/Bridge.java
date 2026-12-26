package com.asr1803.diag;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.net.Uri;
import android.net.Network;
import android.os.Build;
import android.provider.Settings;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The only channel between the bundled page and the device.
 *
 * <p>Every entry point first verifies that the page showing in the WebView is
 * the trusted asset origin; an untrusted caller gets an error result and no
 * device work. Results are serialized with Gson and posted back to
 * {@code window.onNativeResult(id, json)} so a callback id can never inject
 * script. All device work runs on one background thread, which also serializes
 * network binding and device sessions.
 *
 * <p>Device credentials are fixed ({@code sysadmin/sysadmin}) and never come
 * from the page. The only settings are the device address (bare host, private
 * or loopback) and the connectivity toggle; the connectivity target and
 * timeout always come from {@code rules.json}, never from JavaScript.
 */
public final class Bridge {
    static final String DEFAULT_DEVICE_ADDRESS = "192.168.1.1";
    static final String ACTION_INSTALL_STATUS = "com.asr1803.diag.action.INSTALL_STATUS";
    static final String MIUI_INSTALLER_PACKAGE = "com.miui.packageinstaller";
    static final String APK_MIME_TYPE = "application/vnd.android.package-archive";

    private static final String PREFS = "asr1803_settings";
    private static final String KEY_ADDRESS = "device_address";
    private static final String KEY_CONNECTIVITY = "connectivity_enabled";

    private static final String DEVICE_USER = "sysadmin";
    private static final String DEVICE_PASSWORD = "sysadmin";
    private static final int DEVICE_TIMEOUT_MS = 6000;

    private static final String MSG_NOT_CONNECTED = "请先连接随身 WiFi 的 Wi-Fi";
    private static final String MSG_NOT_DEVICE = "这不是已识别的随身WiFi设备，未发送账号密码";
    private static final String MSG_UNTRUSTED = "页面来源不受信任";
    private static final String MSG_DISABLED = "连通性探测未开启";
    private static final String MSG_FAILED = "读取设备失败，请稍后重试";

    private final Activity activity;
    private final WebView webView;
    private final SharedPreferences prefs;
    private final Gson gson = new Gson();
    private final Object rulesLock = new Object();
    private final ExecutorService executor =
            Executors.newSingleThreadExecutor(runnable -> {
                Thread thread = new Thread(runnable, "asr-bridge");
                thread.setDaemon(true);
                return thread;
            });

    private Rules rules;
    private volatile boolean closed;
    /**
     * Whether the page currently shown in the WebView is the trusted asset
     * origin. Updated on the UI thread from the WebViewClient callbacks
     * ({@link #setPageUrl(String)}); the {@code @JavascriptInterface} methods
     * run on the JavaBridge thread and must not call {@code WebView.getUrl()}.
     */
    private volatile boolean pageTrusted;
    private BroadcastReceiver installReceiver;

    public Bridge(Activity activity, WebView webView) {
        this.activity = activity;
        this.webView = webView;
        this.prefs = activity.getSharedPreferences(PREFS, Activity.MODE_PRIVATE);
    }

    /** Called on the UI thread when the WebView starts or finishes a page. */
    void setPageUrl(String url) {
        pageTrusted = !closed && WebOrigins.isTrusted(url);
    }

    // -- JS entry points -------------------------------------------------

    @JavascriptInterface
    public void getSettings(String callbackId) {
        if (!trusted()) {
            postError(callbackId, false, false, false, MSG_UNTRUSTED);
            return;
        }
        submit(callbackId, () -> {
            Map<String, Object> result = new LinkedHashMap<>();
            result.put("ok", true);
            result.put("settings", settingsMap());
            return gson.toJson(result);
        });
    }

    @JavascriptInterface
    public void saveSettings(String json, String callbackId) {
        if (!trusted()) {
            postError(callbackId, false, false, false, MSG_UNTRUSTED);
            return;
        }
        submit(callbackId, () -> {
            String address = deviceAddress();
            boolean connectivity = connectivityEnabled();
            try {
                JsonObject input = JsonParser.parseString(json).getAsJsonObject();
                if (input.has("deviceAddress") && !input.get("deviceAddress").isJsonNull()) {
                    address = input.get("deviceAddress").getAsString();
                }
                if (input.has("connectivityEnabled")
                        && !input.get("connectivityEnabled").isJsonNull()) {
                    connectivity = input.get("connectivityEnabled").getAsBoolean();
                }
            } catch (RuntimeException e) {
                throw new BridgeError("设置格式无效", false, false, false);
            }
            String host = normalizeAddress(address);
            clientFor(host); // validates private/loopback before anything is saved
            prefs.edit()
                    .putString(KEY_ADDRESS, host)
                    .putBoolean(KEY_CONNECTIVITY, connectivity)
                    .apply();
            Map<String, Object> result = new LinkedHashMap<>();
            result.put("ok", true);
            result.put("settings", settingsMap());
            return gson.toJson(result);
        });
    }

    @JavascriptInterface
    public void getDeviceSummary(String callbackId) {
        if (!trusted()) {
            postError(callbackId, false, false, false, MSG_UNTRUSTED);
            return;
        }
        submit(callbackId, () -> withDevice(network -> {
            DeviceClient client = clientFor(deviceAddress());
            Map<String, Object> status = DeviceParsers.parseStatus(client.fetchStatusXml());
            Map<String, Object> result = new LinkedHashMap<>();
            result.put("ok", true);
            result.put("device", DeviceParsers.statusMetrics(status));
            return gson.toJson(result);
        }));
    }

    @JavascriptInterface
    public void runSelfCheck(String callbackId) {
        if (!trusted()) {
            postError(callbackId, false, false, false, MSG_UNTRUSTED);
            return;
        }
        submit(callbackId, () -> withDevice(network -> {
            Rules currentRules = rules();
            DeviceClient client = clientFor(deviceAddress());
            Probe probe = connectivityEnabled()
                    ? () -> Connectivity.probe(network.getSocketFactory(),
                            currentRules.connectivityHost(),
                            currentRules.connectivityPort(),
                            currentRules.connectivityTimeoutMs())
                    : null;
            return gson.toJson(SelfCheck.run(client, currentRules, probe));
        }));
    }

    @JavascriptInterface
    public void probeConnectivity(String callbackId) {
        if (!trusted()) {
            postError(callbackId, false, false, false, MSG_UNTRUSTED);
            return;
        }
        submit(callbackId, () -> {
            if (!connectivityEnabled()) {
                throw new BridgeError(MSG_DISABLED, false, false, true);
            }
            return withDevice(network -> {
                Rules currentRules = rules();
                Map<String, Object> result = Connectivity.probe(network.getSocketFactory(),
                        currentRules.connectivityHost(),
                        currentRules.connectivityPort(),
                        currentRules.connectivityTimeoutMs());
                Map<String, Object> payload = new LinkedHashMap<>();
                payload.put("ok", true);
                payload.put("result", result);
                return gson.toJson(payload);
            });
        });
    }

    @JavascriptInterface
    public void getAppVersion(String callbackId) {
        if (!trusted()) {
            postError(callbackId, false, false, false, MSG_UNTRUSTED);
            return;
        }
        submit(callbackId, () -> {
            Map<String, Object> result = new LinkedHashMap<>();
            result.put("ok", true);
            result.put("version", BuildConfig.VERSION_NAME);
            return gson.toJson(result);
        });
    }

    /**
     * Manual update check (GitHub Releases). Runs on the system default
     * network: the process is temporarily unbound from the device Wi-Fi and
     * re-bound afterwards so the check never goes out through the device link.
     */
    @JavascriptInterface
    public void checkUpdate(String callbackId) {
        if (!trusted()) {
            postError(callbackId, false, false, false, MSG_UNTRUSTED);
            return;
        }
        submit(callbackId, () -> {
            ConnectivityManager manager =
                    activity.getSystemService(ConnectivityManager.class);
            DeviceNetwork.unbind(manager);
            try {
                return gson.toJson(UpdateChecker.check(BuildConfig.VERSION_NAME));
            } finally {
                DeviceNetwork.bind(manager,
                        DeviceNetwork.findDeviceWifi(manager, deviceAddress()));
            }
        });
    }

    /** Open a validated GitHub release page in the system browser. */
    @JavascriptInterface
    public void openUpdatePage(String url, String callbackId) {
        if (!trusted()) {
            postError(callbackId, false, false, false, MSG_UNTRUSTED);
            return;
        }
        submit(callbackId, () -> {
            if (!UpdateChecker.isAllowedGithubUrl(url)) {
                throw new BridgeError("只能打开 GitHub 发布页面", false, false, false);
            }
            final String target = url;
            activity.runOnUiThread(() -> {
                try {
                    Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(target));
                    activity.startActivity(intent);
                } catch (RuntimeException ignored) {
                    // No browser available: keep the app alive.
                }
            });
            Map<String, Object> result = new LinkedHashMap<>();
            result.put("ok", true);
            return gson.toJson(result);
        });
    }

    /**
     * One-click update: check, download the APK over the system default
     * network, verify its SHA-256 digest and hand it to the system installer.
     */
    @JavascriptInterface
    public void downloadAndInstallUpdate(String callbackId) {
        if (!trusted()) {
            postError(callbackId, false, false, false, MSG_UNTRUSTED);
            return;
        }
        submit(callbackId, () -> {
            ConnectivityManager manager =
                    activity.getSystemService(ConnectivityManager.class);
            DeviceNetwork.unbind(manager);
            File apk;
            try {
                Map<String, Object> check = UpdateChecker.check(BuildConfig.VERSION_NAME);
                if (!Boolean.TRUE.equals(check.get("ok"))) {
                    throw new BridgeError(
                            textOf(check.get("error"), "检查更新失败，请稍后重试"),
                            false, false, false);
                }
                if (!Boolean.TRUE.equals(check.get("hasUpdate"))) {
                    throw new BridgeError("当前已是最新版本，无需更新", false, false, false);
                }
                Object rawAsset = check.get("asset");
                @SuppressWarnings("unchecked")
                Map<String, Object> asset = rawAsset instanceof Map
                        ? (Map<String, Object>) rawAsset : null;
                if (asset == null || !Boolean.TRUE.equals(check.get("installable"))) {
                    throw new BridgeError(
                            "发布中未找到 Android 安装包或校验值，请打开发布页手动下载",
                            false, false, false);
                }
                String url = String.valueOf(asset.get("url"));
                String sha256 = String.valueOf(asset.get("sha256"));
                String version = String.valueOf(check.get("latest"))
                        .replaceAll("[^A-Za-z0-9._-]", "_");
                File dir = new File(activity.getCacheDir(), "updates");
                apk = new File(dir, "asr1803-diag-" + version + ".apk");
                try {
                    UpdateChecker.downloadAsset(url, sha256, apk);
                } catch (IOException e) {
                    throw new BridgeError(
                            textOf(e.getMessage(), "下载更新包失败，请检查网络"),
                            false, false, false);
                }
            } finally {
                DeviceNetwork.bind(manager,
                        DeviceNetwork.findDeviceWifi(manager, deviceAddress()));
            }
            startInstaller(apk);
            Map<String, Object> result = new LinkedHashMap<>();
            result.put("ok", true);
            result.put("status", "installer_started");
            result.put("message", "更新包已下载并通过校验，请在弹出的系统安装界面确认安装");
            return gson.toJson(result);
        });
    }

    private static String textOf(Object value, String fallback) {
        String text = value == null ? "" : String.valueOf(value).trim();
        return text.isEmpty() ? fallback : text;
    }

    private void startInstaller(File apk) throws BridgeError {
        if (Build.VERSION.SDK_INT >= 26
                && !activity.getPackageManager().canRequestPackageInstalls()) {
            activity.runOnUiThread(() -> {
                try {
                    Intent settings = new Intent(
                            Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                            Uri.parse("package:" + activity.getPackageName()));
                    activity.startActivity(settings);
                } catch (RuntimeException ignored) {
                    // The user can still enable it from system settings manually.
                }
            });
            throw new BridgeError(
                    "请先在系统设置中允许本应用「安装未知应用」，然后再点一次下载更新",
                    false, false, false);
        }
        if (usesMiuiInstaller()) {
            startLegacyInstaller(apk);
            return;
        }
        PackageInstaller installer = activity.getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams params = new PackageInstaller.SessionParams(
                PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        params.setSize(apk.length());
        int sessionId;
        try {
            sessionId = installer.createSession(params);
        } catch (IOException | RuntimeException e) {
            throw new BridgeError("无法启动系统安装程序，请稍后重试", false, false, false);
        }
        try (PackageInstaller.Session session = installer.openSession(sessionId)) {
            try (InputStream in = new FileInputStream(apk);
                 OutputStream out = session.openWrite(
                         "asr1803-diag.apk", 0, apk.length())) {
                byte[] buffer = new byte[8192];
                int read;
                while ((read = in.read(buffer)) != -1) {
                    out.write(buffer, 0, read);
                }
                session.fsync(out);
            }
            Intent callback = new Intent(ACTION_INSTALL_STATUS)
                    .setPackage(activity.getPackageName());
            int flags = PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_MUTABLE;
            PendingIntent pending = PendingIntent.getBroadcast(
                    activity, sessionId, callback, flags);
            registerInstallReceiver();
            session.commit(pending.getIntentSender());
        } catch (IOException | RuntimeException e) {
            throw new BridgeError("分发更新包失败，请稍后重试", false, false, false);
        }
    }

    /**
     * Whether the system package installer is MIUI's. MIUI PackageInstaller
     * (5.5.x) silently finishes the confirmation activity for
     * {@code PackageInstaller} session installs on Android 14 and below
     * ("blocked session install because sdk version too low"), so the update
     * is handed over through the classic install intent instead.
     */
    private boolean usesMiuiInstaller() {
        try {
            activity.getPackageManager().getPackageInfo(MIUI_INSTALLER_PACKAGE, 0);
            return true;
        } catch (PackageManager.NameNotFoundException e) {
            return false;
        }
    }

    /**
     * Classic {@code ACTION_VIEW} install of a content URI: the path every file
     * manager and browser uses, which MIUI's installer accepts on all versions.
     * The URI is served read-only by {@link ApkFileProvider} and granted to the
     * installer for this intent only.
     */
    private void startLegacyInstaller(File apk) throws BridgeError {
        Intent intent = new Intent(Intent.ACTION_VIEW)
                .setDataAndType(ApkFileProvider.uriFor(apk), APK_MIME_TYPE)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | Intent.FLAG_ACTIVITY_NEW_TASK);
        try {
            activity.startActivity(intent);
        } catch (RuntimeException e) {
            throw new BridgeError("无法启动系统安装程序，请稍后重试", false, false, false);
        }
    }

    @SuppressLint("UnspecifiedRegisterReceiverFlag")
    private synchronized void registerInstallReceiver() {
        if (installReceiver != null) {
            try {
                activity.unregisterReceiver(installReceiver);
            } catch (RuntimeException ignored) {
                // already unregistered
            }
        }
        BroadcastReceiver receiver = new BroadcastReceiver() {
            @Override
            @SuppressLint("UnsafeIntentLaunch")
            @SuppressWarnings("deprecation")
            public void onReceive(Context context, Intent intent) {
                int status = intent.getIntExtra(
                        PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
                if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                    Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT);
                    if (confirm != null) {
                        confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        try {
                            activity.startActivity(confirm);
                        } catch (RuntimeException ignored) {
                            // No installer UI available.
                        }
                    }
                }
                synchronized (Bridge.this) {
                    if (installReceiver == this) {
                        try {
                            activity.unregisterReceiver(this);
                        } catch (RuntimeException ignored) {
                            // already unregistered
                        }
                        installReceiver = null;
                    }
                }
            }
        };
        IntentFilter filter = new IntentFilter(ACTION_INSTALL_STATUS);
        if (Build.VERSION.SDK_INT >= 33) {
            activity.registerReceiver(receiver, filter, Context.RECEIVER_NOT_EXPORTED);
        } else {
            activity.registerReceiver(receiver, filter);
        }
        installReceiver = receiver;
    }

    /** Stop accepting work and interrupt a pending device read. */
    void shutdown() {
        closed = true;
        executor.shutdownNow();
        synchronized (this) {
            if (installReceiver != null) {
                try {
                    activity.unregisterReceiver(installReceiver);
                } catch (RuntimeException ignored) {
                    // already unregistered
                }
                installReceiver = null;
            }
        }
    }

    // -- execution and callbacks ----------------------------------------

    private void submit(String callbackId, Task task) {
        try {
            executor.execute(() -> {
                String payload;
                try {
                    payload = task.run();
                } catch (BridgeError e) {
                    payload = errorJson(e.notDevice, e.notConnected, e.disabled, e.getMessage());
                } catch (NotADeviceException e) {
                    payload = errorJson(true, false, false, MSG_NOT_DEVICE);
                } catch (DeviceException e) {
                    payload = errorJson(false, false, false, e.getMessage());
                } catch (Exception e) {
                    payload = errorJson(false, false, false, MSG_FAILED);
                }
                post(callbackId, payload);
            });
        } catch (RuntimeException ignored) {
            // Shutdown raced with an in-flight call; the page is going away.
        }
    }

    private void postError(
            String callbackId, boolean notDevice, boolean notConnected,
            boolean disabled, String message) {
        post(callbackId, errorJson(notDevice, notConnected, disabled, message));
    }

    private void post(String callbackId, String payloadJson) {
        WebView view = webView;
        if (closed || view == null) {
            return;
        }
        String script = "window.onNativeResult("
                + gson.toJson(callbackId) + "," + gson.toJson(payloadJson) + ")";
        view.post(() -> {
            if (!closed) {
                view.evaluateJavascript(script, null);
            }
        });
    }

    private String errorJson(
            boolean notDevice, boolean notConnected, boolean disabled, String message) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("ok", false);
        if (notDevice) {
            result.put("notDevice", true);
        }
        if (notConnected) {
            result.put("notConnected", true);
        }
        if (disabled) {
            result.put("disabled", true);
        }
        result.put("error", message == null || message.isEmpty() ? MSG_FAILED : message);
        return gson.toJson(result);
    }

    private boolean trusted() {
        // Runs on the WebView JavaBridge thread: never touch WebView methods
        // here (getUrl() requires the UI thread and would throw).
        return !closed && pageTrusted;
    }

    // -- device access ---------------------------------------------------

    /**
     * Bind the process to the device Wi-Fi for one read and always unbind.
     * A missing device network is a state, not an error: the page shows the
     * "connect the device Wi-Fi" hint.
     */
    private <T> T withDevice(DeviceTask<T> task) throws Exception {
        ConnectivityManager manager = activity.getSystemService(ConnectivityManager.class);
        Network network = DeviceNetwork.findDeviceWifi(manager, deviceAddress());
        if (network == null) {
            DeviceNetwork.unbind(manager);
            throw new BridgeError(MSG_NOT_CONNECTED, false, true, false);
        }
        DeviceNetwork.bind(manager, network);
        try {
            return task.run(network);
        } finally {
            DeviceNetwork.unbind(manager);
        }
    }

    /**
     * Build a client for the configured address. The {@link DeviceClient}
     * constructor rejects anything that is not a plain-http private or loopback
     * literal, so this doubles as the address validation.
     */
    private DeviceClient clientFor(String address) throws BridgeError {
        String host = normalizeAddress(address);
        try {
            return new DeviceClient("http://" + host,
                    DEVICE_USER, DEVICE_PASSWORD, DEVICE_TIMEOUT_MS);
        } catch (IllegalArgumentException e) {
            throw new BridgeError(
                    "设备地址无效，请填写私有地址或回环地址（例如 " + DEFAULT_DEVICE_ADDRESS + "）",
                    false, false, false);
        }
    }

    /** Accept a bare host, tolerating a pasted {@code http://} prefix. */
    private static String normalizeAddress(String raw) throws BridgeError {
        String text = raw == null ? "" : raw.trim();
        String lower = text.toLowerCase(Locale.ROOT);
        if (lower.startsWith("https://")) {
            throw new BridgeError("设备只支持本地明文地址", false, false, false);
        }
        if (lower.startsWith("http://")) {
            text = text.substring("http://".length()).trim();
        }
        if (text.isEmpty()
                || text.indexOf('/') >= 0
                || text.indexOf('\\') >= 0
                || text.indexOf('@') >= 0
                || text.indexOf('?') >= 0
                || text.indexOf('#') >= 0
                || text.indexOf(' ') >= 0) {
            throw new BridgeError(
                    "设备地址无效，请填写私有地址或回环地址（例如 " + DEFAULT_DEVICE_ADDRESS + "）",
                    false, false, false);
        }
        return text;
    }

    // -- settings --------------------------------------------------------

    private Map<String, Object> settingsMap() {
        Map<String, Object> settings = new LinkedHashMap<>();
        settings.put("deviceAddress", deviceAddress());
        settings.put("connectivityEnabled", connectivityEnabled());
        return settings;
    }

    private String deviceAddress() {
        return prefs.getString(KEY_ADDRESS, DEFAULT_DEVICE_ADDRESS);
    }

    /** Configured device address, for the activity's resume-time network bind. */
    static String configuredAddress(Context context) {
        return context.getSharedPreferences(PREFS, Activity.MODE_PRIVATE)
                .getString(KEY_ADDRESS, DEFAULT_DEVICE_ADDRESS);
    }

    private boolean connectivityEnabled() {
        return prefs.getBoolean(KEY_CONNECTIVITY, false);
    }

    // -- rules -----------------------------------------------------------

    private Rules rules() throws BridgeError {
        synchronized (rulesLock) {
            if (rules == null) {
                try (InputStream in = activity.getAssets().open("rules.json")) {
                    ByteArrayOutputStream out = new ByteArrayOutputStream();
                    byte[] buffer = new byte[4096];
                    int read;
                    while ((read = in.read(buffer)) != -1) {
                        out.write(buffer, 0, read);
                    }
                    rules = Rules.fromJson(
                            new String(out.toByteArray(), StandardCharsets.UTF_8));
                } catch (Exception e) {
                    throw new BridgeError(
                            "内置规则读取失败，请重新安装应用", false, false, false);
                }
            }
            return rules;
        }
    }

    // -- value types -----------------------------------------------------

    @FunctionalInterface
    private interface Task {
        String run() throws Exception;
    }

    @FunctionalInterface
    private interface DeviceTask<T> {
        T run(Network network) throws Exception;
    }

    private static final class BridgeError extends Exception {
        final boolean notDevice;
        final boolean notConnected;
        final boolean disabled;

        BridgeError(String message, boolean notDevice, boolean notConnected,
                    boolean disabled) {
            super(message);
            this.notDevice = notDevice;
            this.notConnected = notConnected;
            this.disabled = disabled;
        }
    }
}
