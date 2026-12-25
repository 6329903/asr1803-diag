package com.asr1803.diag;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.UnsupportedEncodingException;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.Socket;
import java.net.URI;
import java.net.URISyntaxException;
import java.net.URLEncoder;
import java.net.UnknownHostException;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Read-only client for the device's local web API.
 *
 * <p>The device does <strong>not</strong> use RFC 2617 Digest: the response
 * hash is computed for {@code /cgi/xml_action.cgi} and the login is a separate
 * {@code GET /login.cgi} carrying {@code temp=asr}. The exact wire format is
 * documented in {@code docs/device-api.md} and mirrored here from the PC
 * client. Credentials are only sent after the fingerprint gate confirms the
 * host is a supported device; otherwise {@link NotADeviceException} is raised
 * and no login is attempted.
 *
 * <p>Hardening: requests use {@link Proxy#NO_PROXY}, never follow redirects,
 * and only contact the configured base host. Normal requests use
 * {@link HttpURLConnection}; the PSM export uses a raw {@link Socket} because
 * the device declares a large {@code Content-Length} and then truncates the
 * body (RST), which ordinary HTTP clients discard.
 *
 * <p>Deliberately Android-free so the client stays JVM-testable.
 */
public class DeviceClient implements DeviceSource {
    static final String LOGIN_PATH = "/login.cgi";
    static final String STATUS_PATH =
            "/xml_action.cgi?method=get&module=duster&file=status1";
    static final String PSM_PATH = "/upload/Mifi_device.cfg";

    private static final String PSM_BODY =
            "filename=config_save&format=xml&content=";
    private static final byte[] PSM_BODY_BYTES =
            PSM_BODY.getBytes(StandardCharsets.US_ASCII);
    private static final int PSM_MAX_BYTES = 1024 * 1024;
    private static final int PSM_READ_TIMEOUT_MS = 5000;
    // The vendor digest always covers this URI, even for /login.cgi and
    // /xml_action.cgi. Do not "fix" it to the real request path.
    static final String DIGEST_URI = "/cgi/xml_action.cgi";
    // Some "ASR 管理后台" firmware validates the login query response against
    // this URI with nc=00000001 instead of the Authorization header. Used only
    // as a one-shot fallback when the verified login shape is rejected.
    static final String PROTECTED_DIGEST_URI = "/cgi/protected.cgi";

    private static final String CHALLENGE_HEADER = "WWW-Authenticate";
    private static final Set<String> SESSION_INVALID_STATUSES =
            Collections.unmodifiableSet(new HashSet<>(Arrays.asList(
                    "TIMEOUT", "KICKOFF", "UNAUTHORIZED", "0")));
    private static final Pattern LOGIN_STATUS_RE = Pattern.compile(
            "<login_status>\\s*([^<]*?)\\s*</login_status>",
            Pattern.CASE_INSENSITIVE);
    private static final Pattern AUTH_PARAM_RE = Pattern.compile(
            "([A-Za-z0-9_-]+)\\s*=\\s*(?:\"([^\"]*)\"|([^,\\s]+))");
    private static final Pattern STATUS_LINE_RE = Pattern.compile(
            "HTTP/\\d(?:\\.\\d)?\\s+(\\d{3})");

    /**
     * Challenge lifetime. The verified fingerprint is only trusted for the
     * challenge it was checked with, so an expired challenge forces a fresh
     * probe before any new login (design §6.7). Package-private so the JVM
     * tests can simulate expiry.
     */
    static long CHALLENGE_TTL_NANOS = 5L * 60L * 1_000_000_000L;

    /**
     * The device keeps a single login session, so the challenge and its
     * {@code nc} counter are shared process-wide and every login is
     * serialized. Extra logins kick the other client (for example the phone
     * app), so two clients must reuse one challenge.
     */
    private static final Object LOCK = new Object();
    private static final Map<CacheKey, Challenge> CHALLENGES = new HashMap<>();

    private final String base;
    private final String authority;
    private final String host;
    private final int port;
    private final String user;
    private final String password;
    private final int timeoutMs;
    private final SecureRandom random = new SecureRandom();

    /**
     * @param base      plain http base of a private/loopback device, without
     *                  path, query, fragment or credentials
     * @param user      device account (firmware default {@code sysadmin})
     * @param password  device password
     * @param timeoutMs connection and read timeout for normal requests
     * @throws IllegalArgumentException when the base is not a private http URL
     */
    public DeviceClient(String base, String user, String password, int timeoutMs) {
        URI uri = normalizeBase(base);
        String rawHost = uri.getHost();
        this.host = stripBrackets(rawHost);
        this.port = uri.getPort() == -1 ? 80 : uri.getPort();
        this.authority = uri.getRawAuthority();
        this.base = "http://" + authority;
        this.user = user;
        this.password = password;
        this.timeoutMs = timeoutMs;
    }

    // -- public API ----------------------------------------------------

    /**
     * Return {@code true} only if the host looks like a supported device.
     *
     * <p>No credentials are sent and no login is attempted: the check is a
     * Digest challenge on {@code /login.cgi} followed by an unauthenticated
     * status request that must be rejected. Network failures return
     * {@code false}. This call does not prime the login session.
     */
    public boolean fingerprint() {
        synchronized (LOCK) {
            try {
                return probe();
            } catch (DeviceException e) {
                return false;
            }
        }
    }

    /**
     * Return the raw {@code status1} XML body.
     *
     * <p>Before the first login for a fetched challenge the full fingerprint
     * runs; a non-device host is rejected with {@link NotADeviceException}
     * before any credential leaves the process.
     */
    @Override
    public String fetchStatusXml() throws DeviceException {
        synchronized (LOCK) {
            return fetchStatusXmlLocked();
        }
    }

    private String fetchStatusXmlLocked() throws DeviceException {
        Challenge current = ensureAuth();
        HttpResult first = httpGet(STATUS_PATH, authorization("GET", current));
        if (isRedirect(first.status)) {
            throw redirectError(first.status);
        }
        if (isSessionInvalid(first.status, first.wwwAuthenticate, first.body)) {
            dropChallenge();
            current = ensureAuth();
            HttpResult second = httpGet(STATUS_PATH, authorization("GET", current));
            if (isRedirect(second.status)) {
                throw redirectError(second.status);
            }
            if (isSessionInvalid(second.status, second.wwwAuthenticate, second.body)) {
                dropChallenge();
                throw new DeviceException("重新登录后设备会话仍然无效");
            }
            if (second.status != 200) {
                throw new DeviceException("设备返回异常状态：HTTP " + second.status);
            }
            return second.body;
        }
        if (first.status != 200) {
            throw new DeviceException("设备返回异常状态：HTTP " + first.status);
        }
        return first.body;
    }

    /**
     * Export the PSM configuration without trusting {@code Content-Length}.
     *
     * <p>The device declares a large length and then truncates the body (often
     * with a RST), so an ordinary HTTP client discards it. Read with a raw
     * socket until EOF/RST/timeout and return the bytes received. Only a
     * confirmed session-invalid response triggers one re-login and a second
     * attempt; network and format errors are raised immediately.
     *
     * <p>The returned text is transient: callers must reduce it to the two
     * eLink keys via {@link DeviceParsers#parsePsmElink(String)} and discard
     * it. This client never logs or stores the PSM payload.
     */
    @Override
    public String exportPsm() throws DeviceException {
        synchronized (LOCK) {
            return exportPsmLocked();
        }
    }

    private String exportPsmLocked() throws DeviceException {
        Challenge current = ensureAuth();
        for (int attempt = 0; attempt < 2; attempt++) {
            PsmResponse response = psmExchange(current);
            if (isSessionInvalid(response.status, response.wwwAuthenticate,
                    response.body)) {
                dropChallenge();
                if (attempt == 1) {
                    throw new DeviceException("重新登录后设备会话仍然无效");
                }
                current = ensureAuth();
                continue;
            }
            if (response.status != 200) {
                throw new DeviceException("设备返回异常状态：HTTP " + response.status);
            }
            if (response.body.trim().isEmpty()) {
                throw new DeviceException("设备未返回 PSM 内容");
            }
            return response.body;
        }
        throw new DeviceException("设备未返回 PSM 内容");
    }

    /**
     * No pooled connection is retained. The process-wide challenge cache
     * deliberately survives {@code close()}: the device keeps one session and
     * other clients must be able to reuse it.
     */
    public void close() {
        // Nothing to release: HttpURLConnection instances are per request and
        // the raw PSM socket is closed in psmExchange.
    }

    /** Test hook mirroring the PC client's process-wide state reset. */
    static void resetSharedState() {
        synchronized (LOCK) {
            CHALLENGES.clear();
        }
    }

    // -- authentication ------------------------------------------------

    /**
     * Return a logged-in challenge, probing first whenever the challenge is
     * new or expired. The fingerprint is scoped to the challenge lifetime so a
     * device swapped in at the same address never receives credentials on the
     * strength of an earlier check.
     */
    private Challenge ensureAuth() throws DeviceException {
        CacheKey key = new CacheKey(base, user);
        Challenge current = CHALLENGES.get(key);
        if (current != null) {
            if (System.nanoTime() - current.createdNanos <= CHALLENGE_TTL_NANOS) {
                return current;
            }
            CHALLENGES.remove(key);
        }
        if (!probe()) {
            throw new NotADeviceException("设备指纹校验失败：这不是已识别的随身 WiFi 设备");
        }
        Challenge fetched = fetchChallenge();
        try {
            login(fetched);
        } catch (DeviceException e) {
            CHALLENGES.remove(key);
            throw e;
        }
        CHALLENGES.put(key, fetched);
        return fetched;
    }

    /** Run both fingerprint checks; network failures raise {@link DeviceException}. */
    private boolean probe() throws DeviceException {
        HttpResult login = httpGet(LOGIN_PATH, null);
        if (parseChallenge(login.wwwAuthenticate) == null) {
            return false;
        }
        // 401/403 is the verified shape; some firmware returns 200 together
        // with the Digest challenge header. A plain 200 page has no challenge.
        if (login.status != 401 && login.status != 403 && login.status != 200) {
            return false;
        }
        HttpResult status = httpGet(STATUS_PATH, null);
        return isUnauthRejection(status.status, status.wwwAuthenticate, status.body);
    }

    private Challenge fetchChallenge() throws DeviceException {
        HttpResult response = httpGet(LOGIN_PATH, null);
        if (isRedirect(response.status)) {
            throw redirectError(response.status);
        }
        Challenge parsed = parseChallenge(response.wwwAuthenticate);
        boolean accepted = response.status == 401 || response.status == 403
                || response.status == 200;
        if (!accepted || parsed == null) {
            throw new NotADeviceException("设备未返回 Digest 挑战");
        }
        return parsed;
    }

    private void login(Challenge current) throws DeviceException {
        HttpResult response = loginAttempt(current, false);
        if (isRedirect(response.status)) {
            throw redirectError(response.status);
        }
        if (loginRejected(response)) {
            // One-shot fallback for "ASR 管理后台" firmware that checks the
            // login query response against GET:/cgi/protected.cgi (nc=1)
            // while still using /cgi/xml_action.cgi for the Authorization
            // header and all later requests.
            response = loginAttempt(current, true);
            if (isRedirect(response.status)) {
                throw redirectError(response.status);
            }
        }
        if (loginRejected(response)) {
            throw new DeviceException("设备登录被拒绝：账号或密码错误");
        }
        if (response.status < 200 || response.status >= 300) {
            throw new DeviceException("设备登录失败：HTTP " + response.status);
        }
        Integer inner = loginInnerStatus(response.body);
        if (inner != null && inner != 200) {
            throw new DeviceException("设备登录被拒绝：账号或密码错误");
        }
    }

    private HttpResult loginAttempt(Challenge current, boolean protectedQuery)
            throws DeviceException {
        Auth auth = nextAuth("GET", current);
        String query;
        if (protectedQuery) {
            String queryCnonce = newCnonce();
            String queryResponse = digest("GET", PROTECTED_DIGEST_URI, current,
                    "00000001", queryCnonce);
            query = digestQuery(current, queryResponse, queryCnonce);
        } else {
            query = digestQuery(current, auth.response, current.cnonce);
        }
        return httpGet(LOGIN_PATH + "?" + query, auth.header);
    }

    private static boolean loginRejected(HttpResult response) {
        if (response.status == 401 || response.status == 403 || response.status == 500) {
            return true;
        }
        if (response.status >= 200 && response.status < 300) {
            Integer inner = loginInnerStatus(response.body);
            return inner != null && (inner == 401 || inner == 403 || inner == 500);
        }
        return false;
    }

    private static Integer loginInnerStatus(String body) {
        if (body == null) {
            return null;
        }
        Matcher matcher = STATUS_LINE_RE.matcher(body);
        return matcher.find() ? Integer.valueOf(matcher.group(1)) : null;
    }

    private void dropChallenge() {
        CHALLENGES.remove(new CacheKey(base, user));
    }

    private Auth nextAuth(String method, Challenge current) {
        current.nc++;
        String nc = String.format(Locale.ROOT, "%08x", current.nc);
        String response = digest(method, DIGEST_URI, current, nc, current.cnonce);
        String header = "Digest username=\"" + user + "\", realm=\""
                + current.realm + "\", nonce=\"" + current.nonce + "\", uri=\""
                + DIGEST_URI + "\", response=\"" + response + "\", qop="
                + current.qop + ", nc=" + nc + ", cnonce=\"" + current.cnonce + "\"";
        return new Auth(header, response);
    }

    private String digest(String method, String uri, Challenge current, String nc,
                          String cnonce) {
        String ha1 = md5(user + ":" + current.realm + ":" + password);
        String ha2 = md5(method + ":" + uri);
        return md5(ha1 + ":" + current.nonce + ":" + nc + ":"
                + cnonce + ":" + current.qop + ":" + ha2);
    }

    private String digestQuery(Challenge current, String response, String cnonce) {
        return "Action=Digest"
                + "&username=" + encode(user)
                + "&realm=" + encode(current.realm)
                + "&nonce=" + encode(current.nonce)
                + "&response=" + encode(response)
                + "&qop=" + encode(current.qop)
                + "&cnonce=" + encode(cnonce)
                + "&temp=asr";
    }

    private String authorization(String method, Challenge current) {
        return nextAuth(method, current).header;
    }

    // -- normal HTTP transport -----------------------------------------

    private HttpResult httpGet(String pathAndQuery, String authorization)
            throws DeviceException {
        HttpURLConnection connection = null;
        try {
            URI uri = URI.create(base + pathAndQuery);
            connection = (HttpURLConnection) uri.toURL()
                    .openConnection(Proxy.NO_PROXY);
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(timeoutMs);
            connection.setReadTimeout(timeoutMs);
            connection.setRequestMethod("GET");
            connection.setRequestProperty("Connection", "close");
            connection.setRequestProperty("Accept-Encoding", "identity");
            if (authorization != null) {
                connection.setRequestProperty("Authorization", authorization);
            }
            int status = connection.getResponseCode();
            InputStream stream = status >= 400
                    ? connection.getErrorStream()
                    : connection.getInputStream();
            byte[] raw = readAll(stream);
            String body = decodeBody(raw, connection.getContentType());
            return new HttpResult(status,
                    connection.getHeaderField(CHALLENGE_HEADER), body);
        } catch (IOException e) {
            throw new DeviceException("无法连接设备");
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private static byte[] readAll(InputStream stream) throws IOException {
        if (stream == null) {
            return new byte[0];
        }
        try (InputStream in = stream) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            int read;
            while ((read = in.read(buffer)) != -1) {
                if (out.size() >= PSM_MAX_BYTES) {
                    break;
                }
                int room = PSM_MAX_BYTES - out.size();
                out.write(buffer, 0, Math.min(read, room));
            }
            return out.toByteArray();
        }
    }

    private static String decodeBody(byte[] data, String contentType) {
        Charset charset = StandardCharsets.UTF_8;
        if (contentType != null) {
            String lower = contentType.toLowerCase(Locale.ROOT);
            int index = lower.indexOf("charset=");
            if (index >= 0) {
                String name = contentType.substring(index + "charset=".length()).trim();
                int semicolon = name.indexOf(';');
                if (semicolon >= 0) {
                    name = name.substring(0, semicolon);
                }
                name = name.trim();
                if (!name.isEmpty()) {
                    try {
                        charset = Charset.forName(name);
                    } catch (RuntimeException ignored) {
                        // Unknown charset: fall back to UTF-8.
                    }
                }
            }
        }
        return new String(data, charset);
    }

    // -- raw-socket PSM transport --------------------------------------

    private PsmResponse psmExchange(Challenge current) throws DeviceException {
        Auth auth = nextAuth("POST", current);
        String query = digestQuery(current, auth.response, current.cnonce);
        String request = "POST " + PSM_PATH + "?" + query + " HTTP/1.1\r\n"
                + "Host: " + authority + "\r\n"
                + "Content-Type: application/x-www-form-urlencoded\r\n"
                + "Content-Length: " + PSM_BODY_BYTES.length + "\r\n"
                + "Accept-Encoding: identity\r\n"
                + "Connection: close\r\n"
                + "Authorization: " + auth.header + "\r\n"
                + "\r\n";

        ByteArrayOutputStream data = new ByteArrayOutputStream();
        Socket socket = new Socket();
        try {
            socket.connect(new InetSocketAddress(host, port), timeoutMs + 6000);
            socket.setSoTimeout(PSM_READ_TIMEOUT_MS);
            OutputStream out = socket.getOutputStream();
            out.write(request.getBytes(StandardCharsets.US_ASCII));
            out.write(PSM_BODY_BYTES);
            out.flush();

            InputStream in = socket.getInputStream();
            byte[] buffer = new byte[8192];
            while (data.size() < PSM_MAX_BYTES) {
                int read;
                try {
                    read = in.read(buffer);
                } catch (IOException e) {
                    // A RST or read timeout is expected when the device
                    // truncates the body; keep whatever arrived.
                    break;
                }
                if (read < 0) {
                    break;
                }
                int room = PSM_MAX_BYTES - data.size();
                data.write(buffer, 0, Math.min(read, room));
            }
        } catch (IOException e) {
            throw new DeviceException("无法连接设备");
        } finally {
            try {
                socket.close();
            } catch (IOException ignored) {
                // best effort
            }
        }
        return parsePsmResponse(data.toByteArray());
    }

    private static PsmResponse parsePsmResponse(byte[] data) throws DeviceException {
        int split = indexOfHeaderEnd(data);
        if (split < 0) {
            throw new DeviceException("设备返回的 PSM 响应不完整");
        }
        String headerText = new String(data, 0, split, StandardCharsets.ISO_8859_1);
        String body = new String(data, split + 4, data.length - split - 4,
                StandardCharsets.UTF_8);
        String[] lines = headerText.split("\r\n");
        int status = 0;
        if (lines.length > 0) {
            Matcher matcher = STATUS_LINE_RE.matcher(lines[0].trim());
            if (matcher.find()) {
                status = Integer.parseInt(matcher.group(1));
            }
        }
        Map<String, String> headers = new LinkedHashMap<>();
        for (int i = 1; i < lines.length; i++) {
            int colon = lines[i].indexOf(':');
            if (colon > 0) {
                headers.put(lines[i].substring(0, colon).trim()
                                .toLowerCase(Locale.ROOT),
                        lines[i].substring(colon + 1).trim());
            }
        }
        return new PsmResponse(status, headers.get("www-authenticate"), body);
    }

    private static int indexOfHeaderEnd(byte[] data) {
        for (int i = 0; i + 3 < data.length; i++) {
            if (data[i] == '\r' && data[i + 1] == '\n'
                    && data[i + 2] == '\r' && data[i + 3] == '\n') {
                return i;
            }
        }
        return -1;
    }

    // -- session-invalid predicate -------------------------------------

    /** Unauthenticated status1 rejection shapes (mirrors PC _is_unauth_rejection). */
    private static boolean isUnauthRejection(int status, String wwwAuthenticate,
                                             String body) {
        if (status == 401 || status == 403) {
            return true;
        }
        if (status != 200) {
            return false;
        }
        String text = body == null ? "" : body;
        if (wwwAuthenticate != null && !wwwAuthenticate.trim().isEmpty()
                && text.trim().isEmpty()) {
            return true;
        }
        Matcher loginStatus = LOGIN_STATUS_RE.matcher(text);
        return loginStatus.find()
                && SESSION_INVALID_STATUSES.contains(
                        loginStatus.group(1).trim().toUpperCase(Locale.ROOT));
    }

    private static boolean isSessionInvalid(int status, String wwwAuthenticate,
                                            String body) {
        if (status == 401 || status == 403) {
            return true;
        }
        String text = body == null ? "" : body;
        if (status == 200 && wwwAuthenticate != null
                && !wwwAuthenticate.trim().isEmpty() && text.trim().isEmpty()) {
            return true;
        }
        Matcher loginStatus = LOGIN_STATUS_RE.matcher(text);
        if (loginStatus.find()
                && SESSION_INVALID_STATUSES.contains(
                        loginStatus.group(1).trim().toUpperCase(Locale.ROOT))) {
            return true;
        }
        String lowered = text.toLowerCase(Locale.ROOT);
        return lowered.contains("<psm_check") || lowered.contains("<html");
    }

    private static boolean isRedirect(int status) {
        return status >= 300 && status < 400;
    }

    private static DeviceException redirectError(int status) {
        return new DeviceException(
                "设备返回了重定向（HTTP " + status + "），已拒绝跟随");
    }

    // -- parsing helpers ------------------------------------------------

    private Challenge parseChallenge(String header) {
        if (header == null) {
            return null;
        }
        String trimmed = header.trim();
        int space = trimmed.indexOf(' ');
        if (space <= 0 || !trimmed.substring(0, space).equalsIgnoreCase("digest")) {
            return null;
        }
        Map<String, String> params = new LinkedHashMap<>();
        Matcher matcher = AUTH_PARAM_RE.matcher(trimmed.substring(space + 1));
        while (matcher.find()) {
            params.put(matcher.group(1).toLowerCase(Locale.ROOT),
                    matcher.group(2) != null ? matcher.group(2) : matcher.group(3));
        }
        String realm = params.get("realm");
        String nonce = params.get("nonce");
        if (realm == null || realm.isEmpty() || nonce == null || nonce.isEmpty()) {
            return null;
        }
        return new Challenge(realm, nonce, parseQop(params.get("qop")),
                newCnonce(), System.nanoTime());
    }

    private static String parseQop(String raw) {
        if (raw == null || raw.trim().isEmpty()) {
            return "auth";
        }
        String first = null;
        for (String option : raw.split(",")) {
            String trimmed = option.trim();
            if (trimmed.isEmpty()) {
                continue;
            }
            if (first == null) {
                first = trimmed;
            }
            if (trimmed.equalsIgnoreCase("auth")) {
                return "auth";
            }
        }
        return first == null ? "auth" : first;
    }

    private String newCnonce() {
        byte[] bytes = new byte[8];
        random.nextBytes(bytes);
        return toHex(bytes);
    }

    private static String md5(String text) {
        try {
            MessageDigest digest = MessageDigest.getInstance("MD5");
            return toHex(digest.digest(text.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("MD5 不可用", e);
        }
    }

    private static String toHex(byte[] bytes) {
        char[] alphabet = "0123456789abcdef".toCharArray();
        char[] out = new char[bytes.length * 2];
        for (int i = 0; i < bytes.length; i++) {
            int value = bytes[i] & 0xFF;
            out[i * 2] = alphabet[value >>> 4];
            out[i * 2 + 1] = alphabet[value & 0x0F];
        }
        return new String(out);
    }

    private static String encode(String value) {
        try {
            // URLEncoder.encode(String, Charset) is API 33; the String overload
            // is available on every supported API level.
            return URLEncoder.encode(value, StandardCharsets.UTF_8.name());
        } catch (UnsupportedEncodingException e) {
            throw new IllegalStateException("UTF-8 不可用", e);
        }
    }

    // -- base validation ------------------------------------------------

    /**
     * Accept only a plain-http private/loopback base without path, query,
     * fragment or credentials, mirroring {@code pc/asr1803_diag/config.py}.
     */
    private static URI normalizeBase(String value) {
        if (value == null) {
            throw new IllegalArgumentException("设备地址无效：null");
        }
        String text = value.trim();
        URI uri;
        try {
            uri = new URI(text);
        } catch (URISyntaxException e) {
            throw new IllegalArgumentException("设备地址无效：" + value, e);
        }
        if (!"http".equalsIgnoreCase(uri.getScheme())) {
            throw new IllegalArgumentException("设备地址必须以 http:// 开头");
        }
        if (uri.getRawUserInfo() != null || uri.getRawQuery() != null
                || uri.getRawFragment() != null) {
            throw new IllegalArgumentException("设备地址不能包含凭据、查询参数或片段");
        }
        String path = uri.getPath();
        if (path != null && !path.isEmpty() && !"/".equals(path)) {
            throw new IllegalArgumentException("设备地址不能包含路径");
        }
        String host = uri.getHost();
        if (host == null || host.isEmpty()) {
            throw new IllegalArgumentException("设备地址缺少主机");
        }
        if (!isPrivateHost(stripBrackets(host))) {
            throw new IllegalArgumentException("设备地址必须是私有地址或回环地址");
        }
        return uri;
    }

    private static boolean isPrivateHost(String host) {
        String lowered = host.toLowerCase(Locale.ROOT);
        if ("localhost".equals(lowered)) {
            return true;
        }
        if (!isIpLiteral(lowered)) {
            return false;
        }
        try {
            InetAddress address = InetAddress.getByName(host);
            return address.isLoopbackAddress() || address.isSiteLocalAddress();
        } catch (UnknownHostException e) {
            return false;
        }
    }

    private static boolean isIpLiteral(String host) {
        if (host.indexOf(':') >= 0) {
            return true;
        }
        String[] parts = host.split("\\.");
        if (parts.length != 4) {
            return false;
        }
        for (String part : parts) {
            if (part.isEmpty() || part.length() > 3) {
                return false;
            }
            for (int i = 0; i < part.length(); i++) {
                if (!Character.isDigit(part.charAt(i))) {
                    return false;
                }
            }
            if (Integer.parseInt(part) > 255) {
                return false;
            }
        }
        return true;
    }

    private static String stripBrackets(String host) {
        if (host != null && host.startsWith("[") && host.endsWith("]")) {
            return host.substring(1, host.length() - 1);
        }
        return host;
    }

    // -- value types ----------------------------------------------------

    private static final class CacheKey {
        final String base;
        final String user;

        CacheKey(String base, String user) {
            this.base = base;
            this.user = user;
        }

        @Override
        public boolean equals(Object other) {
            if (this == other) {
                return true;
            }
            if (!(other instanceof CacheKey)) {
                return false;
            }
            CacheKey that = (CacheKey) other;
            boolean sameBase = base == null ? that.base == null : base.equals(that.base);
            boolean sameUser = user == null ? that.user == null : user.equals(that.user);
            return sameBase && sameUser;
        }

        @Override
        public int hashCode() {
            int result = base == null ? 0 : base.hashCode();
            return 31 * result + (user == null ? 0 : user.hashCode());
        }
    }

    private static final class Challenge {
        final String realm;
        final String nonce;
        final String qop;
        final String cnonce;
        final long createdNanos;
        int nc;

        Challenge(String realm, String nonce, String qop, String cnonce,
                  long createdNanos) {
            this.realm = realm;
            this.nonce = nonce;
            this.qop = qop;
            this.cnonce = cnonce;
            this.createdNanos = createdNanos;
        }
    }

    private static final class Auth {
        final String header;
        final String response;

        Auth(String header, String response) {
            this.header = header;
            this.response = response;
        }
    }

    private static final class HttpResult {
        final int status;
        final String wwwAuthenticate;
        final String body;

        HttpResult(int status, String wwwAuthenticate, String body) {
            this.status = status;
            this.wwwAuthenticate = wwwAuthenticate;
            this.body = body;
        }
    }

    private static final class PsmResponse {
        final int status;
        final String wwwAuthenticate;
        final String body;

        PsmResponse(int status, String wwwAuthenticate, String body) {
            this.status = status;
            this.wwwAuthenticate = wwwAuthenticate;
            this.body = body;
        }
    }
}
