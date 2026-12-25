package com.asr1803.diag;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

/**
 * Exercises {@link DeviceClient} against a real local HTTP server implemented
 * on a raw {@link ServerSocket}. The fake speaks the vendor's non-standard
 * Digest handshake, so the wire shape (Digest URI, {@code temp=asr}, growing
 * {@code nc}) and the short-body PSM truncation are verified end to end.
 *
 * <p>Why not {@code com.sun.net.httpserver.HttpServer}: the Android Gradle
 * Plugin compiles unit tests against a trimmed JDK image (the javac task gets
 * {@code --system .../jdkImage}), which does not contain the
 * {@code jdk.httpserver} module. A raw socket keeps the fake self-contained
 * and also lets it reproduce a body shorter than the declared
 * {@code Content-Length: 65536}.
 */
public class DeviceClientTest {
    private static final String USER = "sysadmin";
    private static final String PASSWORD = "sysadmin";
    private static final String REALM = "mifi";
    private static final String NONCE = "abc";
    private static final String QOP = "auth";
    private static final String DIGEST_URI = "/cgi/xml_action.cgi";
    private static final String CHALLENGE =
            "Digest realm=\"" + REALM + "\", nonce=\"" + NONCE + "\", qop=\"" + QOP + "\"";

    private static final String STATUS_XML =
            "<status1>\n"
                    + "  <sysinfo><device_name>ASR1803</device_name></sysinfo>\n"
                    + "  <wan>\n"
                    + "    <IMEI>860000000000001</IMEI>\n"
                    + "    <SN>SNTEST0001</SN>\n"
                    + "    <ICCID>89860000000000000001</ICCID>\n"
                    + "    <ISP_name>中国移动</ISP_name>\n"
                    + "  </wan>\n"
                    + "</status1>\n";

    private static final String RGW_STATUS_XML =
            "<RGW>\n"
                    + "  <sysinfo><device_name>ASR1803</device_name></sysinfo>\n"
                    + "  <wan>\n"
                    + "    <IMEI>860000000000001</IMEI>\n"
                    + "    <SN>SNTEST0001</SN>\n"
                    + "    <ICCID>89860000000000000001</ICCID>\n"
                    + "    <network_name>中国移动</network_name>\n"
                    + "  </wan>\n"
                    + "</RGW>\n";

    // Inner status lines returned as the body of HTTP 200 login responses by
    // the LV01 / MF801TC (Mongoose) firmware.
    private static final String LOGIN_OK_BODY =
            "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nServer: Mongoose/3.0\r\n\r\n";
    private static final String LOGIN_FAIL_BODY =
            "HTTP/1.1 500 OK\r\nContent-Type: text/html\r\nServer: Mongoose/3.0\r\n\r\n";

    /** Synthetic truncated PSM fragment carrying both eLink keys. */
    private static final String PSM_TEXT =
            "WMG88.wlan_settings.elink_limit_speed=1;\n"
                    + "WMG88.wlan_settings.elink_interval=1800;\n";

    private FakeServer fake;
    private DeviceClient client;

    @Before
    public void setUp() throws Exception {
        DeviceClient.resetSharedState();
        fake = new FakeServer();
        client = new DeviceClient(fake.baseUrl(), USER, PASSWORD, 3000);
    }

    @After
    public void tearDown() {
        if (client != null) {
            client.close();
        }
        fake.close();
        DeviceClient.resetSharedState();
    }

    // -- fingerprint ----------------------------------------------------

    @Test
    public void fingerprint_accepts_device() throws Exception {
        assertTrue(client.fingerprint());
        assertEquals(0, fake.core.loginCount);
        assertEquals("", fake.core.lastStatusAuth);
        assertTrue(fake.core.statusAuths.isEmpty());
    }

    @Test
    public void fingerprint_rejects_home_router() throws Exception {
        fake.core.statusWithoutAuth = 404;
        assertFalse(client.fingerprint());
        assertEquals(0, fake.core.loginCount);
    }

    @Test
    public void home_router_rejected_without_credentials() throws Exception {
        fake.core.loginHtml = true;
        fake.core.statusWithoutAuth = 404;
        try {
            client.fetchStatusXml();
            fail("home router must be rejected");
        } catch (NotADeviceException expected) {
            // expected
        }
        assertEquals(0, fake.core.loginCount);
        assertEquals("", fake.core.lastStatusAuth);
        assertTrue(fake.core.statusAuths.isEmpty());
    }

    @Test
    public void digest_protected_non_device_rejected_without_credentials() throws Exception {
        fake.core.statusWithoutAuth = 200;
        try {
            client.fetchStatusXml();
            fail("digest-protected non-device must be rejected");
        } catch (NotADeviceException expected) {
            // expected
        }
        assertEquals(0, fake.core.loginCount);
        assertEquals(1, fake.core.unauthStatusCount);
        assertEquals("", fake.core.lastStatusAuth);
        assertTrue(fake.core.statusAuths.isEmpty());
    }

    @Test
    public void fingerprint_unreachable_is_false() throws Exception {
        String base = fake.baseUrl();
        fake.close();
        DeviceClient offline = new DeviceClient(base, USER, PASSWORD, 500);
        try {
            assertFalse(offline.fingerprint());
        } finally {
            offline.close();
        }
    }

    // -- login and status ----------------------------------------------

    @Test
    public void login_shape_and_status() throws Exception {
        String xml = client.fetchStatusXml();
        assertTrue(xml.contains("<IMEI>"));
        assertTrue(fake.core.lastLoginQuery.contains("temp=asr"));
        assertTrue(fake.core.lastLoginAuth.contains("uri=\"/cgi/xml_action.cgi\""));
        assertEquals("00000001", nc(fake.core.lastLoginAuth));
        assertEquals(1, fake.core.loginCount);
    }

    @Test
    public void authorization_uses_fixed_uri_and_incrementing_nc() throws Exception {
        client.fetchStatusXml();
        client.fetchStatusXml();
        assertEquals(1, fake.core.loginCount);
        List<String> auths = new ArrayList<>(fake.core.statusAuths);
        assertEquals(2, auths.size());
        for (String auth : auths) {
            assertTrue(auth.contains("uri=\"/cgi/xml_action.cgi\""));
        }
        assertEquals("00000002", nc(auths.get(0)));
        assertEquals("00000003", nc(auths.get(1)));
    }

    @Test
    public void challenge_and_nc_shared_across_clients_without_second_login() throws Exception {
        client.fetchStatusXml();
        client.close();
        DeviceClient second = new DeviceClient(fake.baseUrl(), USER, PASSWORD, 3000);
        try {
            assertTrue(second.fetchStatusXml().contains("<IMEI>"));
        } finally {
            second.close();
        }
        assertEquals(1, fake.core.loginCount);
        List<String> auths = new ArrayList<>(fake.core.statusAuths);
        assertEquals(2, auths.size());
        assertEquals("00000002", nc(auths.get(0)));
        assertEquals("00000003", nc(auths.get(1)));
    }

    @Test
    public void fingerprint_gate_runs_once_per_challenge() throws Exception {
        client.fetchStatusXml();
        client.fetchStatusXml();
        assertEquals(1, fake.core.loginCount);
        assertEquals(2, fake.core.challengeCount);
        assertEquals(1, fake.core.unauthStatusCount);
        assertEquals(2, fake.core.statusAuths.size());
    }

    @Test
    public void fingerprint_does_not_prime_login_session() throws Exception {
        assertTrue(client.fingerprint());
        assertTrue(client.fetchStatusXml().contains("<IMEI>"));
        assertEquals(1, fake.core.loginCount);
    }

    @Test
    public void stale_fingerprint_is_rechecked_after_challenge_expiry() throws Exception {
        long original = DeviceClient.CHALLENGE_TTL_NANOS;
        try {
            DeviceClient.CHALLENGE_TTL_NANOS = -1L;
            assertTrue(client.fetchStatusXml().contains("<IMEI>"));
            assertEquals(1, fake.core.loginCount);

            // The device is swapped for a non-device at the same address and
            // the cached challenge has expired: the fingerprint must run again
            // before any new login and the new host must never see credentials.
            fake.core.loginHtml = true;
            fake.core.statusWithoutAuth = 404;
            try {
                client.fetchStatusXml();
                fail("swapped host must be rejected");
            } catch (NotADeviceException expected) {
                // expected
            }
            assertEquals(1, fake.core.loginCount);
            assertEquals(1, fake.core.statusAuths.size());
        } finally {
            DeviceClient.CHALLENGE_TTL_NANOS = original;
        }
    }

    @Test
    public void session_invalid_relogin_once() throws Exception {
        fake.core.invalidateNextStatus = true;
        assertTrue(client.fetchStatusXml().contains("<IMEI>"));
        assertEquals(2, fake.core.loginCount);
        assertFalse(fake.core.invalidateNextStatus);
    }

    @Test
    public void all_session_invalid_forms_relogin_once() throws Exception {
        Map<String, Reply> cases = new LinkedHashMap<>();
        cases.put("http-401", Reply.text(401, "text/plain", ""));
        cases.put("http-403", Reply.text(403, "text/plain", ""));
        cases.put("challenge-empty",
                Reply.withHeaders(200, "text/plain", "",
                        Collections.singletonMap("WWW-Authenticate", CHALLENGE)));
        cases.put("login-status-0", Reply.text(200, "text/xml",
                "<login_status>0</login_status>"));
        cases.put("login-status-timeout", Reply.text(200, "text/xml",
                "<login_status>TIMEOUT</login_status>"));
        cases.put("login-status-kickoff", Reply.text(200, "text/xml",
                "<login_status>KICKOFF</login_status>"));
        cases.put("login-status-unauthorized", Reply.text(200, "text/xml",
                "<login_status>UNAUTHORIZED</login_status>"));
        cases.put("psm-check", Reply.text(200, "text/xml",
                "<psm_check>1</psm_check>"));
        cases.put("html-login", Reply.text(200, "text/html",
                "<html><body>login</body></html>"));

        for (Map.Entry<String, Reply> entry : cases.entrySet()) {
            DeviceClient.resetSharedState();
            DeviceClient fresh = new DeviceClient(fake.baseUrl(), USER, PASSWORD, 3000);
            try {
                fake.core.loginCount = 0;
                fake.core.nextStatusReply = entry.getValue();
                assertTrue(entry.getKey(), fresh.fetchStatusXml().contains("<IMEI>"));
                assertEquals(entry.getKey(), 2, fake.core.loginCount);
            } finally {
                fresh.close();
            }
        }
    }

    @Test
    public void two_invalid_sessions_throw_after_one_retry() throws Exception {
        fake.core.alwaysInvalidStatus = true;
        try {
            client.fetchStatusXml();
            fail("a permanently invalid session must stop");
        } catch (DeviceException expected) {
            assertTrue(expected.getMessage().contains("会话"));
        }
        assertEquals(2, fake.core.loginCount);
    }

    @Test
    public void redirect_not_followed() throws Exception {
        fake.core.redirectStatus = true;
        try {
            client.fetchStatusXml();
            fail("redirect must not be followed");
        } catch (DeviceException expected) {
            assertTrue(expected.getMessage().contains("重定向"));
        }
        assertEquals(0, fake.core.evilCount);
    }

    // -- real firmware handshake shapes (LV01 / MF801TC, ASR 管理后台) ----

    @Test
    public void real_device_shapes_are_accepted() throws Exception {
        // LV01 / MF801TC: 200 + Digest challenge, unauth status1 = 200 with
        // <login_status>UNAUTHORIZED</login_status>, login body "HTTP/1.1 200 OK".
        fake.core.realDeviceShapes = true;
        fake.core.statusWithoutAuth = 200;
        String xml = client.fetchStatusXml();
        assertTrue(xml.contains("<RGW>"));
        assertEquals(1, fake.core.loginCount);
    }

    @Test
    public void challenge_with_200_status_is_accepted() throws Exception {
        fake.core.challengeStatus200 = true;
        String xml = client.fetchStatusXml();
        assertTrue(xml.contains("<IMEI>"));
        assertEquals(1, fake.core.loginCount);
    }

    @Test
    public void real_device_inner_500_rejects_wrong_credentials() throws Exception {
        fake.core.realDeviceShapes = true;
        fake.core.statusWithoutAuth = 200;
        DeviceClient wrong = new DeviceClient(fake.baseUrl(), USER, "wrong-password", 3000);
        try {
            wrong.fetchStatusXml();
            fail("inner HTTP/1.1 500 OK must be treated as rejected credentials");
        } catch (DeviceException expected) {
            assertTrue(expected.getMessage().contains("登录"));
        } finally {
            wrong.close();
        }
        // One verified-shape attempt plus the protected-query fallback.
        assertEquals(2, fake.core.loginCount);
    }

    @Test
    public void login_falls_back_to_protected_query_digest() throws Exception {
        fake.core.loginRequiresQueryProtected = true;
        String xml = client.fetchStatusXml();
        assertTrue(xml.contains("<IMEI>"));
        // First verified-shape login rejected, sample-style fallback accepted.
        assertEquals(2, fake.core.loginCount);
    }

    @Test
    public void invalid_base_rejected() {
        try {
            new DeviceClient("http://router.invalid", USER, PASSWORD, 1000);
            fail("non-private base must be rejected");
        } catch (IllegalArgumentException expected) {
            // expected
        }
    }

    // -- PSM raw-socket export -----------------------------------------

    @Test
    public void psm_gate_rejects_non_device_without_credentials() throws Exception {
        fake.core.loginHtml = true;
        fake.core.statusWithoutAuth = 404;
        try {
            client.exportPsm();
            fail("non-device PSM export must be rejected");
        } catch (NotADeviceException expected) {
            // expected
        }
        assertEquals(0, fake.core.loginCount);
        assertEquals(0, fake.core.psmCount);
        assertEquals("", fake.core.lastStatusAuth);
        assertTrue(fake.core.statusAuths.isEmpty());
    }

    @Test
    public void truncated_psm_returns_text() throws Exception {
        String text = client.exportPsm();
        assertTrue(text.contains("WMG88.wlan_settings.elink_interval=1800;"));
        Map<String, Object> elink = DeviceParsers.parsePsmElink(text);
        assertEquals(Integer.valueOf(1), elink.get("limit"));
        assertEquals(Integer.valueOf(1800), elink.get("interval"));
        assertEquals(1, fake.core.loginCount);
        assertEquals(1, fake.core.psmCount);
        assertTrue(fake.core.lastPsmAuth.contains("uri=\"/cgi/xml_action.cgi\""));
    }

    @Test
    public void psm_session_invalid_relogin_once() throws Exception {
        fake.core.invalidateNextPsm = true;
        assertTrue(client.exportPsm()
                .contains("WMG88.wlan_settings.elink_interval=1800;"));
        assertEquals(2, fake.core.loginCount);
        assertEquals(2, fake.core.psmCount);
    }

    @Test
    public void psm_persistent_invalid_stops_after_one_relogin() throws Exception {
        fake.core.psmMode = "invalid-401";
        try {
            client.exportPsm();
            fail("a permanently invalid PSM session must stop");
        } catch (DeviceException expected) {
            assertTrue(expected.getMessage().contains("会话"));
        }
        assertEquals(2, fake.core.loginCount);
        assertEquals(2, fake.core.psmCount);
    }

    @Test
    public void psm_format_failure_does_not_relogin() throws Exception {
        fake.core.psmMode = "garbage";
        try {
            client.exportPsm();
            fail("a malformed PSM response must be rejected");
        } catch (DeviceException expected) {
            assertTrue(expected.getMessage().contains("不完整"));
        }
        assertEquals(1, fake.core.loginCount);
        assertEquals(1, fake.core.psmCount);
    }

    // -- helpers --------------------------------------------------------

    private static String nc(String authorization) {
        Matcher matcher = Pattern.compile("nc=([0-9a-fA-F]+)").matcher(authorization);
        assertTrue("missing nc in " + authorization, matcher.find());
        return matcher.group(1);
    }

    // -- fake protocol core --------------------------------------------

    /** Shared protocol state/decisions used by the raw server. */
    private static final class FakeCore {
        volatile int statusWithoutAuth = 401;
        volatile boolean loginHtml;
        volatile boolean invalidateNextStatus;
        volatile boolean alwaysInvalidStatus;
        volatile boolean redirectStatus;
        volatile Reply nextStatusReply;
        /**
         * LV01 / MF801TC (Mongoose) firmware: 200 + Digest challenge on
         * /login.cgi, unauth status1 returning 200 login_status UNAUTHORIZED,
         * and login results carried as "HTTP/1.1 200 OK" / "HTTP/1.1 500 OK"
         * bodies.
         */
        volatile boolean realDeviceShapes;
        /** Return the Digest challenge with HTTP 200 instead of 401. */
        volatile boolean challengeStatus200;
        /**
         * "ASR 管理后台" firmware: the login query response must be the
         * protected.cgi digest with nc=00000001.
         */
        volatile boolean loginRequiresQueryProtected;

        volatile boolean invalidateNextPsm;
        volatile String nextPsmMode = "";
        volatile String psmMode = "ok";

        volatile int loginCount;
        volatile int statusCount;
        volatile int psmCount;
        volatile int challengeCount;
        volatile int unauthStatusCount;
        volatile int evilCount;
        volatile String lastLoginQuery = "";
        volatile String lastLoginAuth = "";
        volatile String lastStatusAuth = "";
        volatile String lastPsmAuth = "";
        final List<String> statusAuths =
                Collections.synchronizedList(new ArrayList<String>());

        Reply login(String rawQuery, String authorization) {
            if (loginHtml) {
                challengeCount++;
                return Reply.text(200, "text/html",
                        "<html><body>router admin</body></html>");
            }
            if (!"Digest".equals(queryParam(rawQuery, "Action"))) {
                challengeCount++;
                int status = (realDeviceShapes || challengeStatus200) ? 200 : 401;
                return Reply.withHeaders(status, "text/plain", "",
                        Collections.singletonMap("WWW-Authenticate", CHALLENGE));
            }
            String auth = authorization == null ? "" : authorization;
            loginCount++;
            lastLoginQuery = rawQuery == null ? "" : rawQuery;
            lastLoginAuth = auth;
            boolean ok = digestOk(auth, "GET") && queryProtectedOk(rawQuery);
            if (realDeviceShapes) {
                return Reply.text(200, "text/html", ok ? LOGIN_OK_BODY : LOGIN_FAIL_BODY);
            }
            if (!ok) {
                return Reply.withHeaders(401, "text/plain", "",
                        Collections.singletonMap("WWW-Authenticate", CHALLENGE));
            }
            return Reply.text(200, "text/plain", "OK");
        }

        private boolean queryProtectedOk(String rawQuery) {
            if (!loginRequiresQueryProtected) {
                return true;
            }
            String response = queryParam(rawQuery, "response");
            String cnonce = queryParam(rawQuery, "cnonce");
            String qop = queryParam(rawQuery, "qop");
            if (response.isEmpty() || cnonce.isEmpty() || qop.isEmpty()) {
                return false;
            }
            String ha1 = md5(USER + ":" + REALM + ":" + PASSWORD);
            String ha2 = md5("GET:/cgi/protected.cgi");
            String expected = md5(ha1 + ":" + NONCE + ":00000001:"
                    + cnonce + ":" + qop + ":" + ha2);
            return expected.equals(response);
        }

        Reply status(String authorization) {
            String auth = authorization == null ? "" : authorization;
            statusCount++;
            lastStatusAuth = auth;
            if (auth.isEmpty()) {
                unauthStatusCount++;
                int status = statusWithoutAuth;
                if (realDeviceShapes && status == 200) {
                    return Reply.text(200, "text/xml",
                            "<RGW><login_status>UNAUTHORIZED</login_status></RGW>");
                }
                boolean html = status == 200 || status == 404;
                return Reply.text(status, html ? "text/html" : "text/plain",
                        html ? "<html><body>not the device</body></html>" : "");
            }
            statusAuths.add(auth);
            Reply override = nextStatusReply;
            if (override != null) {
                nextStatusReply = null;
                return override;
            }
            if (alwaysInvalidStatus) {
                return Reply.text(200, "text/xml",
                        "<login_status>TIMEOUT</login_status>");
            }
            if (invalidateNextStatus) {
                invalidateNextStatus = false;
                return Reply.text(200, "text/xml",
                        "<login_status>TIMEOUT</login_status>");
            }
            if (redirectStatus) {
                return Reply.withHeaders(302, "text/plain", "",
                        Collections.singletonMap("Location", "/evil"));
            }
            return Reply.text(200, "text/xml",
                    realDeviceShapes ? RGW_STATUS_XML : STATUS_XML);
        }

        Reply psm(String authorization) {
            String auth = authorization == null ? "" : authorization;
            psmCount++;
            lastPsmAuth = auth;
            if (auth.isEmpty()) {
                return Reply.withHeaders(401, "text/plain", "",
                        Collections.singletonMap("WWW-Authenticate", CHALLENGE));
            }
            if (!digestOk(auth, "POST")) {
                return Reply.withHeaders(401, "text/plain", "",
                        Collections.singletonMap("WWW-Authenticate", CHALLENGE));
            }
            if (invalidateNextPsm) {
                invalidateNextPsm = false;
                return Reply.text(200, "text/xml",
                        "<login_status>TIMEOUT</login_status>");
            }
            String mode = nextPsmMode;
            nextPsmMode = "";
            if (mode.isEmpty()) {
                mode = psmMode;
            }
            switch (mode) {
                case "garbage":
                    return Reply.raw("PARTIAL\r\n");
                case "invalid-401":
                    return Reply.withHeaders(401, "text/plain", "",
                            Collections.singletonMap("WWW-Authenticate", CHALLENGE));
                case "invalid-403":
                    return Reply.text(403, "text/plain", "");
                case "empty-www":
                    return Reply.withHeaders(200, "text/plain", "",
                            Collections.singletonMap("WWW-Authenticate", CHALLENGE));
                case "psm-check":
                    return Reply.text(200, "text/xml", "<psm_check>1</psm_check>");
                case "html":
                    return Reply.text(200, "text/html",
                            "<html><body>login</body></html>");
                case "ok":
                default:
                    return Reply.truncated(PSM_TEXT);
            }
        }

        private boolean digestOk(String authorization, String method) {
            Map<String, String> params = authParams(authorization);
            for (String key : new String[]{
                    "username", "realm", "nonce", "uri", "response", "qop", "nc", "cnonce"}) {
                if (!params.containsKey(key)) {
                    return false;
                }
            }
            if (!USER.equals(params.get("username"))
                    || !REALM.equals(params.get("realm"))
                    || !NONCE.equals(params.get("nonce"))
                    || !DIGEST_URI.equals(params.get("uri"))
                    || !QOP.equals(params.get("qop"))) {
                return false;
            }
            String ha1 = md5(USER + ":" + REALM + ":" + PASSWORD);
            String ha2 = md5(method + ":" + DIGEST_URI);
            String expected = md5(ha1 + ":" + params.get("nonce") + ":"
                    + params.get("nc") + ":" + params.get("cnonce") + ":"
                    + params.get("qop") + ":" + ha2);
            return expected.equals(params.get("response"));
        }
    }

    /** Immutable reply produced by {@link FakeCore} and written by the server. */
    private static final class Reply {
        final int status;
        final String contentType;
        final String body;
        final Map<String, String> headers;
        final boolean truncated;
        final boolean raw;

        private Reply(int status, String contentType, String body,
                      Map<String, String> headers, boolean truncated, boolean raw) {
            this.status = status;
            this.contentType = contentType;
            this.body = body;
            this.headers = headers;
            this.truncated = truncated;
            this.raw = raw;
        }

        static Reply text(int status, String contentType, String body) {
            return new Reply(status, contentType, body,
                    Collections.<String, String>emptyMap(), false, false);
        }

        static Reply withHeaders(int status, String contentType, String body,
                                 Map<String, String> headers) {
            return new Reply(status, contentType, body, headers, false, false);
        }

        static Reply truncated(String body) {
            return new Reply(200, "text/plain", body,
                    Collections.<String, String>emptyMap(), true, false);
        }

        static Reply raw(String body) {
            return new Reply(0, "text/plain", body,
                    Collections.<String, String>emptyMap(), false, true);
        }
    }

    /**
     * Raw-socket HTTP fake. Serves login/status/PSM so one base URL drives the
     * whole client, and writes a short PSM body after declaring
     * {@code Content-Length: 65536} before closing.
     */
    private static final class FakeServer implements AutoCloseable {
        final FakeCore core = new FakeCore();
        private final ServerSocket server;
        private final ExecutorService executor;
        private volatile boolean closed;

        FakeServer() throws IOException {
            server = new ServerSocket();
            server.bind(new InetSocketAddress("127.0.0.1", 0));
            executor = Executors.newCachedThreadPool(runnable -> {
                Thread thread = new Thread(runnable, "fake-server");
                thread.setDaemon(true);
                return thread;
            });
            Thread accept = new Thread(this::acceptLoop, "fake-server-accept");
            accept.setDaemon(true);
            accept.start();
        }

        String baseUrl() {
            return "http://127.0.0.1:" + server.getLocalPort();
        }

        @Override
        public void close() {
            closed = true;
            try {
                server.close();
            } catch (IOException ignored) {
                // closing the listener is best effort
            }
            executor.shutdownNow();
        }

        private void acceptLoop() {
            while (!closed) {
                try {
                    Socket socket = server.accept();
                    executor.execute(() -> handle(socket));
                } catch (IOException e) {
                    if (closed) {
                        return;
                    }
                }
            }
        }

        private void handle(Socket socket) {
            try (Socket connection = socket) {
                connection.setSoTimeout(3000);
                InputStream in = connection.getInputStream();
                byte[] head = readHeaderBlock(in);
                if (head == null) {
                    return;
                }
                String[] lines = new String(head, StandardCharsets.ISO_8859_1)
                        .split("\r\n");
                String[] request = lines[0].split(" ");
                String method = request[0];
                String target = request[1];
                Map<String, String> headers = parseHeaders(lines);
                int contentLength = parseInt(headers.get("content-length"));
                for (int i = 0; i < contentLength; i++) {
                    if (in.read() < 0) {
                        break;
                    }
                }

                int question = target.indexOf('?');
                String path = question >= 0 ? target.substring(0, question) : target;
                String query = question >= 0 ? target.substring(question + 1) : null;
                String authorization = headers.get("authorization");

                Reply reply;
                if ("/login.cgi".equals(path)) {
                    reply = core.login(query, authorization);
                } else if ("/xml_action.cgi".equals(path)) {
                    reply = core.status(authorization);
                } else if ("/upload/Mifi_device.cfg".equals(path)
                        && "POST".equals(method)) {
                    reply = core.psm(authorization);
                } else if ("/evil".equals(path)) {
                    core.evilCount++;
                    reply = Reply.text(200, "text/html",
                            "<html><body>this is not the device</body></html>");
                } else {
                    reply = Reply.text(404, "text/html",
                            "<html><body>not found</body></html>");
                }
                writeReply(connection.getOutputStream(), reply);
            } catch (IOException ignored) {
                // truncated/reset exchanges are expected in these tests
            }
        }

        private static void writeReply(OutputStream out, Reply reply) throws IOException {
            if (reply.raw) {
                out.write(reply.body.getBytes(StandardCharsets.UTF_8));
                out.flush();
                return;
            }
            byte[] body = reply.body.getBytes(StandardCharsets.UTF_8);
            StringBuilder head = new StringBuilder();
            head.append("HTTP/1.1 ").append(reply.status).append(' ')
                    .append(reason(reply.status)).append("\r\n");
            head.append("Content-Type: ").append(reply.contentType).append("\r\n");
            for (Map.Entry<String, String> header : reply.headers.entrySet()) {
                head.append(header.getKey()).append(": ").append(header.getValue())
                        .append("\r\n");
            }
            head.append("Content-Length: ")
                    .append(reply.truncated ? 65536 : body.length).append("\r\n");
            head.append("Connection: close\r\n\r\n");
            out.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
            out.write(body);
            out.flush();
        }

        private static byte[] readHeaderBlock(InputStream in) throws IOException {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            int a = -1;
            int b = -1;
            int c = -1;
            int d = -1;
            while (out.size() < 64 * 1024) {
                int next = in.read();
                if (next < 0) {
                    return null;
                }
                out.write(next);
                a = b;
                b = c;
                c = d;
                d = next;
                if (a == '\r' && b == '\n' && c == '\r' && d == '\n') {
                    return out.toByteArray();
                }
            }
            return out.toByteArray();
        }
    }

    private static Map<String, String> parseHeaders(String[] lines) {
        Map<String, String> headers = new LinkedHashMap<>();
        for (int i = 1; i < lines.length; i++) {
            String line = lines[i];
            if (line.isEmpty()) {
                continue;
            }
            int colon = line.indexOf(':');
            if (colon <= 0) {
                continue;
            }
            headers.put(line.substring(0, colon).trim().toLowerCase(Locale.ROOT),
                    line.substring(colon + 1).trim());
        }
        return headers;
    }

    private static int parseInt(String value) {
        if (value == null) {
            return 0;
        }
        try {
            return Integer.parseInt(value.trim());
        } catch (NumberFormatException ignored) {
            return 0;
        }
    }

    private static String reason(int status) {
        switch (status) {
            case 200:
                return "OK";
            case 302:
                return "Found";
            case 401:
                return "Unauthorized";
            case 403:
                return "Forbidden";
            case 404:
                return "Not Found";
            default:
                return "Status";
        }
    }

    private static String queryParam(String rawQuery, String name) {
        if (rawQuery == null) {
            return "";
        }
        for (String pair : rawQuery.split("&")) {
            int equals = pair.indexOf('=');
            String key = equals >= 0 ? pair.substring(0, equals) : pair;
            String value = equals >= 0 ? pair.substring(equals + 1) : "";
            if (decode(key).equals(name)) {
                return decode(value);
            }
        }
        return "";
    }

    private static String decode(String value) {
        try {
            return URLDecoder.decode(value, StandardCharsets.UTF_8.name());
        } catch (IllegalArgumentException ignored) {
            return value;
        } catch (java.io.UnsupportedEncodingException ignored) {
            return value;
        }
    }

    private static final Pattern AUTH_PARAM_RE =
            Pattern.compile("([A-Za-z0-9_-]+)\\s*=\\s*(?:\"([^\"]*)\"|([^,\\s]+))");

    private static Map<String, String> authParams(String header) {
        Map<String, String> params = new LinkedHashMap<>();
        if (header == null) {
            return params;
        }
        String trimmed = header.trim();
        int space = trimmed.indexOf(' ');
        if (space <= 0 || !trimmed.substring(0, space).equalsIgnoreCase("digest")) {
            return params;
        }
        Matcher matcher = AUTH_PARAM_RE.matcher(trimmed.substring(space + 1));
        while (matcher.find()) {
            params.put(matcher.group(1).toLowerCase(Locale.ROOT),
                    matcher.group(2) != null ? matcher.group(2) : matcher.group(3));
        }
        return params;
    }

    private static String md5(String text) {
        try {
            MessageDigest digest = MessageDigest.getInstance("MD5");
            byte[] hash = digest.digest(text.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder(hash.length * 2);
            for (byte value : hash) {
                hex.append(Character.forDigit((value >> 4) & 0xF, 16));
                hex.append(Character.forDigit(value & 0xF, 16));
            }
            return hex.toString();
        } catch (Exception e) {
            throw new IllegalStateException("MD5 unavailable", e);
        }
    }
}
