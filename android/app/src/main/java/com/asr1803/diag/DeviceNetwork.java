package com.asr1803.diag;

import android.net.ConnectivityManager;
import android.net.IpPrefix;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.RouteInfo;

import java.net.InetAddress;
import java.net.UnknownHostException;

/**
 * Locate and bind the local network that can reach the portable WiFi device.
 *
 * <p>The device is not always the phone's own hotspot: it can also sit behind
 * a router (for example as the router's WAN uplink, or on the same LAN), so
 * the phone is connected to the router's Wi-Fi while the configured device
 * address (default {@code 192.168.1.1}) is still reachable. The device network
 * is therefore the Wi-Fi/Ethernet network whose routes cover the configured
 * device address — a specific subnet route (preferred, more specific prefix
 * wins) or the network's default route — instead of a hard-coded gateway
 * {@code 192.168.1.1} / {@code 192.168.1.0/24} check.
 *
 * <p>Cellular and VPN networks are never selected, so a phone on mobile data
 * alone still reports "connect to the device Wi-Fi" rather than sending
 * credentials over cellular. When no candidate network covers the device
 * address, {@link #findDeviceWifi(ConnectivityManager, String)} returns
 * {@code null} and the caller shows the not-connected hint.
 *
 * <p>The route classifier ({@link #prefixContains(byte[], int, byte[])} and
 * {@link #deviceTarget(String)}) is plain Java and JVM-testable; the remaining
 * methods are thin wrappers around {@link ConnectivityManager}.
 */
final class DeviceNetwork {
    private DeviceNetwork() {
    }

    /**
     * Find the Wi-Fi/Ethernet network that can route to {@code deviceAddress}
     * (an IP literal with an optional {@code http://} prefix and port), or
     * {@code null} when none covers it.
     */
    @SuppressWarnings("deprecation")
    static Network findDeviceWifi(ConnectivityManager cm, String deviceAddress) {
        if (cm == null) {
            return null;
        }
        InetAddress target = deviceTarget(deviceAddress);
        if (target == null) {
            return null;
        }
        Network active = cm.getActiveNetwork();
        Network best = null;
        int bestPrefix = -1;
        for (Network network : cm.getAllNetworks()) {
            NetworkCapabilities caps = cm.getNetworkCapabilities(network);
            if (caps == null) {
                continue;
            }
            if (!caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                    && !caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) {
                continue;
            }
            LinkProperties properties = cm.getLinkProperties(network);
            if (properties == null) {
                continue;
            }
            for (RouteInfo route : properties.getRoutes()) {
                IpPrefix destination = route.getDestination();
                if (destination == null) {
                    continue;
                }
                int prefixLength = destination.getPrefixLength();
                boolean covers = prefixContains(
                        destination.getAddress().getAddress(),
                        prefixLength,
                        target.getAddress());
                if (!covers) {
                    continue;
                }
                boolean better = prefixLength > bestPrefix
                        || (prefixLength == bestPrefix && network.equals(active));
                if (better) {
                    bestPrefix = prefixLength;
                    best = network;
                }
            }
        }
        return best;
    }

    /**
     * Extract the host from a configured device address such as
     * {@code 192.168.1.1}, {@code 192.168.1.1:8080},
     * {@code http://192.168.1.1} or {@code [fe80::1]:8080}. Only IP literals
     * and {@code localhost} are accepted (the same subset as
     * {@link DeviceClient} allows); nothing else is resolved via DNS.
     */
    static InetAddress deviceTarget(String deviceAddress) {
        if (deviceAddress == null) {
            return null;
        }
        String text = deviceAddress.trim();
        if (text.isEmpty()) {
            return null;
        }
        int scheme = text.indexOf("://");
        if (scheme >= 0) {
            text = text.substring(scheme + 3);
        }
        String host;
        if (text.startsWith("[")) {
            int close = text.indexOf(']');
            if (close < 0) {
                return null;
            }
            host = text.substring(1, close);
        } else {
            int slash = text.indexOf('/');
            if (slash >= 0) {
                text = text.substring(0, slash);
            }
            int colon = text.indexOf(':');
            if (colon >= 0) {
                text = text.substring(0, colon);
            }
            host = text;
        }
        host = host.trim();
        if (host.isEmpty()) {
            return null;
        }
        boolean literal = host.indexOf(':') >= 0
                || host.matches("\\d{1,3}(\\.\\d{1,3}){3}");
        if (!literal && !"localhost".equalsIgnoreCase(host)) {
            return null;
        }
        try {
            return InetAddress.getByName(host);
        } catch (UnknownHostException e) {
            return null;
        }
    }

    /**
     * Return {@code true} when {@code address} falls inside the network prefix
     * {@code prefix}/{@code prefixBits} (IPv4 or IPv6 byte arrays of equal
     * length).
     */
    static boolean prefixContains(byte[] prefix, int prefixBits, byte[] address) {
        if (prefix == null || address == null || prefix.length != address.length) {
            return false;
        }
        if (prefixBits < 0 || prefixBits > address.length * 8) {
            return false;
        }
        int fullBytes = prefixBits / 8;
        for (int i = 0; i < fullBytes; i++) {
            if (prefix[i] != address[i]) {
                return false;
            }
        }
        int remainder = prefixBits % 8;
        if (remainder != 0) {
            int mask = (0xFF << (8 - remainder)) & 0xFF;
            if ((prefix[fullBytes] & mask) != (address[fullBytes] & mask)) {
                return false;
            }
        }
        return true;
    }

    /** Make {@code network} the process default; the caller owns the lifecycle. */
    static void bind(ConnectivityManager cm, Network network) {
        if (cm == null || network == null) {
            return;
        }
        cm.bindProcessToNetwork(network);
    }

    /** Clear the process default so traffic returns to normal routing. */
    static void unbind(ConnectivityManager cm) {
        if (cm == null) {
            return;
        }
        cm.bindProcessToNetwork(null);
    }
}
