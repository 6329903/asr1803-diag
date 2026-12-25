package com.asr1803.diag;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;

import java.net.ServerSocket;
import java.net.Socket;
import java.util.Map;
import javax.net.SocketFactory;
import org.junit.Test;

/**
 * Real-socket tests for {@link Connectivity}. All targets are local, so the
 * tests need no device and no Android stubs.
 */
public class ConnectivityTest {

    @Test
    public void succeeds_against_local_server() throws Exception {
        try (ServerSocket ss = new ServerSocket(0)) {
            Thread t = new Thread(() -> {
                try (Socket s = ss.accept()) {
                } catch (Exception ignored) {
                }
            });
            t.start();
            Map<String, Object> r = Connectivity.probe(
                    SocketFactory.getDefault(), "127.0.0.1", ss.getLocalPort(), 2000);
            assertEquals(Boolean.TRUE, r.get("ok"));
            assertTrue(r.get("ms") instanceof Integer);
            assertTrue((Integer) r.get("ms") >= 0);
            t.join(2000);
        }
    }

    @Test
    public void refused_is_warn_not_throw() throws Exception {
        int port;
        try (ServerSocket ss = new ServerSocket(0)) {
            port = ss.getLocalPort();
        }
        Map<String, Object> r = Connectivity.probe(
                SocketFactory.getDefault(), "127.0.0.1", port, 1000);
        assertEquals(Boolean.FALSE, r.get("ok"));
        assertEquals("连接被拒绝", r.get("reason"));
    }

    @Test
    public void never_throws_on_invalid_target() {
        Map<String, Object> r = Connectivity.probe(
                SocketFactory.getDefault(), "127.0.0.1", -1, 100);
        assertEquals(Boolean.FALSE, r.get("ok"));
        // An out-of-range port fails before any I/O, so it is a probe
        // failure rather than a network-unreachable outcome.
        assertEquals("探测失败", r.get("reason"));
        assertNotNull(r.get("ms"));
    }
}
