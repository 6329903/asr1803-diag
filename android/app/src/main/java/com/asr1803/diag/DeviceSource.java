package com.asr1803.diag;

/**
 * Read-only access to a device, as required by the self-check engine.
 *
 * <p>Kept deliberately small and Android-free so the engine and its tests run
 * on a plain JVM. Implementations perform their own fingerprint gate before
 * sending credentials and throw {@link NotADeviceException} when the host is
 * not a supported device.
 */
public interface DeviceSource {
    String fetchStatusXml() throws Exception;

    String exportPsm() throws Exception;
}
