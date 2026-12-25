package com.asr1803.diag;

import java.io.IOException;
import java.net.ConnectException;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import javax.net.SocketFactory;

/**
 * One TCP reachability probe, run through a caller-supplied {@link SocketFactory}.
 *
 * <p>The Android caller passes {@code Network.getSocketFactory()} for the
 * device-bound network so the probe never falls back to the OS default route.
 * This class uses no Android types, so it is JVM-testable.
 *
 * <p>{@link #probe} never throws: failures are reported as
 * {@code {ok:false, ms:int, reason:<text>}}. The reason text is the same
 * Chinese vocabulary the PC probe uses ({@code docs/selfcheck-spec.md} §2.11): {@code "超时"},
 * {@code "连接被拒绝"}, {@code "网络不可达"} and, for an unexpected
 * non-I/O failure, {@code "探测失败"}. Keeping the wire vocabulary
 * identical is what lets the self-check item read {@code 4000 ms（超时）}
 * on both platforms.
 */
public final class Connectivity {

    private Connectivity() {
    }

    public static Map<String, Object> probe(
            SocketFactory factory, String host, int port, int timeoutMs) {
        long start = System.nanoTime();
        Socket socket = null;
        try {
            socket = factory.createSocket();
            socket.connect(new InetSocketAddress(host, port), timeoutMs);
            return result(true, start, "");
        } catch (SocketTimeoutException e) {
            return result(false, start, "超时");
        } catch (ConnectException e) {
            return result(false, start, "连接被拒绝");
        } catch (IOException e) {
            return result(false, start, "网络不可达");
        } catch (Exception e) {
            // Not an I/O outcome (e.g. a bad target or a failed socket
            // factory): report it as a probe failure, never as unreachable.
            return result(false, start, "探测失败");
        } finally {
            if (socket != null) {
                try {
                    socket.close();
                } catch (Exception ignored) {
                }
            }
        }
    }

    private static Map<String, Object> result(boolean ok, long startNanos, String reason) {
        Map<String, Object> result = new HashMap<>();
        result.put("ok", ok);
        result.put("ms", (int) TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startNanos));
        result.put("reason", reason);
        return result;
    }
}
