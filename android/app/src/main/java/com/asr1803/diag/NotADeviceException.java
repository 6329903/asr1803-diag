package com.asr1803.diag;

/**
 * The host does not look like a supported portable WiFi device.
 *
 * <p>Design §6.7: this is not a generic read failure. The self-check engine
 * catches it before {@link DeviceException} and returns the dedicated
 * not-device document; no login is attempted and no credentials are sent.
 */
public class NotADeviceException extends DeviceException {
    public NotADeviceException(String message) {
        super(message);
    }
}
