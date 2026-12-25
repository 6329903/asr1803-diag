package com.asr1803.diag;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import java.net.InetAddress;

/**
 * Pure classifier tests for {@link DeviceNetwork}. The Android
 * ConnectivityManager helpers are thin and verified on a device; the route
 * prefix matching and device-address parsing are exercised here.
 */
public class DeviceNetworkTest {
    private static byte[] bytes(int... values) {
        byte[] out = new byte[values.length];
        for (int i = 0; i < values.length; i++) {
            out[i] = (byte) values[i];
        }
        return out;
    }

    @Test
    public void directDeviceSubnetRouteMatches() {
        // 192.168.1.0/24 covers 192.168.1.1 on the device's own hotspot.
        assertTrue(DeviceNetwork.prefixContains(
                bytes(192, 168, 1, 0), 24, bytes(192, 168, 1, 1)));
    }

    @Test
    public void routerDefaultRouteMatchesDeviceBehindRouter() {
        // 0.0.0.0/0 covers the device address when it is reached through a
        // router (phone on the router's Wi-Fi, device at 192.168.1.1).
        assertTrue(DeviceNetwork.prefixContains(
                bytes(0, 0, 0, 0), 0, bytes(192, 168, 1, 1)));
        // An unrelated router LAN subnet does not contain the device address.
        assertFalse(DeviceNetwork.prefixContains(
                bytes(192, 168, 10, 0), 24, bytes(192, 168, 1, 1)));
    }

    @Test
    public void prefixBoundariesAreHonored() {
        assertTrue(DeviceNetwork.prefixContains(
                bytes(192, 168, 1, 0), 25, bytes(192, 168, 1, 127)));
        assertFalse(DeviceNetwork.prefixContains(
                bytes(192, 168, 1, 0), 25, bytes(192, 168, 1, 128)));
        assertTrue(DeviceNetwork.prefixContains(
                bytes(192, 168, 1, 64), 26, bytes(192, 168, 1, 127)));
        assertFalse(DeviceNetwork.prefixContains(
                bytes(192, 168, 1, 64), 26, bytes(192, 168, 1, 63)));
        assertFalse(DeviceNetwork.prefixContains(
                bytes(192, 168, 1, 0), 33, bytes(192, 168, 1, 1)));
    }

    @Test
    public void ipv6PrefixesWork() {
        byte[] prefix = new byte[16];
        prefix[0] = (byte) 0xfe;
        prefix[1] = (byte) 0x80;
        byte[] address = new byte[16];
        address[0] = (byte) 0xfe;
        address[1] = (byte) 0x80;
        address[15] = 1;
        assertTrue(DeviceNetwork.prefixContains(prefix, 64, address));
        assertFalse(DeviceNetwork.prefixContains(prefix, 64, bytes(192, 168, 1, 1)));
    }

    @Test
    public void deviceTargetAcceptsPlainAndUrlForms() {
        InetAddress plain = DeviceNetwork.deviceTarget("192.168.1.1");
        assertNotNull(plain);
        assertEquals("192.168.1.1", plain.getHostAddress());
        InetAddress withScheme = DeviceNetwork.deviceTarget("http://192.168.1.1:8080");
        assertNotNull(withScheme);
        assertEquals("192.168.1.1", withScheme.getHostAddress());
        InetAddress withPort = DeviceNetwork.deviceTarget("192.168.1.1:80");
        assertNotNull(withPort);
        assertEquals("192.168.1.1", withPort.getHostAddress());
        assertNotNull(DeviceNetwork.deviceTarget("localhost"));
        InetAddress ipv6 = DeviceNetwork.deviceTarget("[fe80::1]:80");
        assertNotNull(ipv6);
        assertEquals("fe80:0:0:0:0:0:0:1", ipv6.getHostAddress());
    }

    @Test
    public void deviceTargetRejectsHostnamesAndGarbage() {
        assertNull(DeviceNetwork.deviceTarget(null));
        assertNull(DeviceNetwork.deviceTarget(""));
        assertNull(DeviceNetwork.deviceTarget("router.lan"));
        assertNull(DeviceNetwork.deviceTarget("http://"));
        assertNull(DeviceNetwork.deviceTarget("[fe80::1"));
    }
}
