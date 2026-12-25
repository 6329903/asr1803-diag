package com.asr1803.diag;

/**
 * Failure while talking to the device or parsing its payload.
 *
 * <p>Deliberately minimal and Android-free so the parsers stay plain Java and
 * remain JVM-testable.
 */
public class DeviceException extends Exception {
    public DeviceException(String message) {
        super(message);
    }
}
