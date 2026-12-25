package com.asr1803.diag;

import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.RouteInfo;

import java.net.Inet4Address;
import java.net.InetAddress;

/**
 * Locate and bind the Wi-Fi network that serves the portable WiFi device.
 *
 * <p>The device is recognised solely by its address: gateway {@code 192.168.1.1}
 * or a host address on {@code 192.168.1.0/24}. The classifier is a pure function
 * so the rule is JVM-testable; the remaining methods are thin wrappers around
 * {@link ConnectivityManager} and are verified on a device.
 *
 * <p>Never binds "any Wi-Fi": when no candidate matches, {@link #findDeviceWifi}
 * returns {@code null} and the caller must show the not-device message. The
 * fingerprint gate lives inside {@link DeviceClient}, not here.
 */
final class DeviceNetwork {
    private static final int DEVICE_GATEWAY_IPV4 = 0xC0A80101; // 192.168.1.1
    private static final String DEVICE_SUBNET_PREFIX = "192.168.1.";

    private DeviceNetwork() {
    }

    /**
     * Return {@code true} when the route gateway is the device gateway or the
     * local address is on the device subnet.
     *
     * @param gatewayIpv4 route gateway in network byte order, or {@code 0}
     * @param localIpv4   the interface's IPv4 address in dotted form, or {@code null}
     */
    static boolean isDeviceNetwork(int gatewayIpv4, String localIpv4) {
        if (gatewayIpv4 == DEVICE_GATEWAY_IPV4) {
            return true;
        }
        return localIpv4 != null && localIpv4.startsWith(DEVICE_SUBNET_PREFIX);
    }

    /**
     * Find the device Wi-Fi network, or {@code null} when none matches.
     *
     * <p>Scans every network's routes for a device gateway, falling back to the
     * interface's IPv4 subnet when the route gateway is unspecified.
     *
     * <p>{@code getAllNetworks()} is deprecated since API 31, but it is the only
     * synchronous way to enumerate networks; the tracked {@code NetworkCallback}
     * replacement lives in the caller's lifecycle (Task 7). Suppressed so the
     * build stays warning-free.
     */
    @SuppressWarnings("deprecation")
    static Network findDeviceWifi(ConnectivityManager cm) {
        if (cm == null) {
            return null;
        }
        for (Network network : cm.getAllNetworks()) {
            LinkProperties properties = cm.getLinkProperties(network);
            if (properties == null) {
                continue;
            }
            String localIpv4 = localIpv4(properties);
            for (RouteInfo route : properties.getRoutes()) {
                InetAddress gateway = route.getGateway();
                if (gateway == null || !(gateway instanceof Inet4Address)) {
                    continue;
                }
                if (isDeviceNetwork(ipv4ToInt(gateway), localIpv4)) {
                    return network;
                }
            }
        }
        return null;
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

    private static String localIpv4(LinkProperties properties) {
        for (LinkAddress address : properties.getLinkAddresses()) {
            InetAddress inet = address.getAddress();
            if (inet instanceof Inet4Address && !inet.isLoopbackAddress()) {
                return inet.getHostAddress();
            }
        }
        return null;
    }

    /** Convert an IPv4 address to the network-byte-order int used by the classifier. */
    private static int ipv4ToInt(InetAddress address) {
        byte[] bytes = address.getAddress();
        return ((bytes[0] & 0xFF) << 24)
                | ((bytes[1] & 0xFF) << 16)
                | ((bytes[2] & 0xFF) << 8)
                | (bytes[3] & 0xFF);
    }
}
