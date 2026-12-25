package com.asr1803.diag;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

/**
 * Pure classifier tests for {@link DeviceNetwork}. The Android
 * ConnectivityManager helpers are thin and verified on a device (Task 7);
 * they are deliberately not exercised here.
 */
public class DeviceNetworkTest {
    @Test
    public void accepts_device_gateway() {
        assertTrue(DeviceNetwork.isDeviceNetwork(0xC0A80101, "192.168.1.23"));
    }

    @Test
    public void accepts_device_subnet() {
        assertTrue(DeviceNetwork.isDeviceNetwork(0, "192.168.1.5"));
    }

    @Test
    public void rejects_home_router_subnet() {
        assertFalse(DeviceNetwork.isDeviceNetwork(0xC0A80001, "192.168.0.23"));
    }
}
