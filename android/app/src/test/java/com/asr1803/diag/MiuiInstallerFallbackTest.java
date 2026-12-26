package com.asr1803.diag;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;

import org.junit.Test;

/**
 * Source checks for the MIUI installer fallback.
 *
 * <p>MIUI PackageInstaller 5.5.x silently finishes the confirmation activity
 * for {@code PackageInstaller} session installs on Android 14 and below
 * ("blocked session install because sdk version too low"), so on MIUI the
 * update must be handed over through the classic {@code ACTION_VIEW} install
 * intent backed by the read-only {@link ApkFileProvider}.
 */
public class MiuiInstallerFallbackTest {
    private static String text(String path) throws Exception {
        return new String(Files.readAllBytes(Paths.get(path)), StandardCharsets.UTF_8);
    }

    @Test
    public void bridgeFallsBackToLegacyIntentForMiuiInstaller() throws Exception {
        String bridge = text("src/main/java/com/asr1803/diag/Bridge.java");
        assertTrue(bridge.contains("com.miui.packageinstaller"));
        assertTrue(bridge.contains("usesMiuiInstaller()"));
        assertTrue(bridge.contains("startLegacyInstaller(apk)"));
        assertTrue(bridge.contains("Intent.ACTION_VIEW"));
        assertTrue(bridge.contains("FLAG_GRANT_READ_URI_PERMISSION"));
        assertTrue(bridge.contains("ApkFileProvider.uriFor("));
        assertTrue(bridge.contains("application/vnd.android.package-archive"));
        // The session path must remain for non-MIUI installers.
        assertTrue(bridge.contains("PackageInstaller.SessionParams"));
    }

    @Test
    public void manifestDeclaresPrivateReadGrantProviderAndPackageQuery() throws Exception {
        String manifest = text("src/main/AndroidManifest.xml");
        assertTrue(manifest.contains("android:name=\".ApkFileProvider\""));
        assertTrue(manifest.contains("android:authorities=\"com.asr1803.diag.updates\""));
        assertTrue(manifest.contains("android:exported=\"false\""));
        assertTrue(manifest.contains("android:grantUriPermissions=\"true\""));
        assertTrue(manifest.contains("<package android:name=\"com.miui.packageinstaller\" />"));
    }

    @Test
    public void providerAuthorityMatchesManifestAndServesReadOnly() throws Exception {
        String provider = text("src/main/java/com/asr1803/diag/ApkFileProvider.java");
        String manifest = text("src/main/AndroidManifest.xml");
        assertTrue(provider.contains("AUTHORITY = \"com.asr1803.diag.updates\""));
        assertTrue(manifest.contains("android:authorities=\"" + ApkFileProvider.AUTHORITY + "\""));
        assertTrue(provider.contains("ParcelFileDescriptor.MODE_READ_ONLY"));
        assertTrue(provider.contains("getCanonicalFile()"));
        assertTrue(provider.contains("application/vnd.android.package-archive"));
        assertFalse(provider.contains("MODE_WRITE_ONLY"));
        assertFalse(provider.contains("MODE_READ_WRITE"));
    }
}
