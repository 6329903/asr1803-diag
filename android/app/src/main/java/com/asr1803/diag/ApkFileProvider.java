package com.asr1803.diag;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;

import java.io.File;
import java.io.FileNotFoundException;
import java.io.IOException;
import java.util.List;

/**
 * Read-only provider that exposes the downloaded update APK to the system
 * package installer as a {@code content://} URI.
 *
 * <p>The classic {@code ACTION_VIEW} install intent passes a content URI with
 * {@code FLAG_GRANT_READ_URI_PERMISSION}; the installer process then reads the
 * APK through this provider. Only files directly inside
 * {@code <cache>/updates} are served, always read-only, regardless of the
 * requested mode. The provider is not exported; access is granted per intent.
 */
public final class ApkFileProvider extends ContentProvider {
    static final String AUTHORITY = "com.asr1803.diag.updates";
    private static final String UPDATES_DIR = "updates";

    /** Content URI for one downloaded APK inside {@code <cache>/updates}. */
    static Uri uriFor(File apk) {
        return new Uri.Builder()
                .scheme("content")
                .authority(AUTHORITY)
                .appendPath(UPDATES_DIR)
                .appendPath(apk.getName())
                .build();
    }

    /** The cached file behind {@code uri}, or null when it is not one of ours. */
    static File fileFor(Context context, Uri uri) {
        if (context == null || uri == null || !AUTHORITY.equals(uri.getAuthority())) {
            return null;
        }
        List<String> segments = uri.getPathSegments();
        if (segments == null || segments.size() != 2 || !UPDATES_DIR.equals(segments.get(0))) {
            return null;
        }
        String name = segments.get(1);
        if (name == null || name.isEmpty()
                || name.equals(".") || name.equals("..")
                || name.indexOf('/') >= 0 || name.indexOf('\\') >= 0) {
            return null;
        }
        try {
            File dir = new File(context.getCacheDir(), UPDATES_DIR).getCanonicalFile();
            File file = new File(dir, name).getCanonicalFile();
            if (!dir.equals(file.getParentFile()) || !file.isFile()) {
                return null;
            }
            return file;
        } catch (IOException | RuntimeException e) {
            return null;
        }
    }

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public String getType(Uri uri) {
        return "application/vnd.android.package-archive";
    }

    @Override
    public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        File file = fileFor(getContext(), uri);
        if (file == null) {
            throw new FileNotFoundException(String.valueOf(uri));
        }
        // Always read-only: the installer never needs write access.
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection,
                        String[] selectionArgs, String sortOrder) {
        File file = fileFor(getContext(), uri);
        if (file == null) {
            return null;
        }
        String[] columns = projection != null
                ? projection
                : new String[] {OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE};
        MatrixCursor cursor = new MatrixCursor(columns, 1);
        Object[] row = new Object[columns.length];
        for (int i = 0; i < columns.length; i++) {
            if (OpenableColumns.DISPLAY_NAME.equals(columns[i])) {
                row[i] = file.getName();
            } else if (OpenableColumns.SIZE.equals(columns[i])) {
                row[i] = file.length();
            } else {
                row[i] = null;
            }
        }
        cursor.addRow(row);
        return cursor;
    }

    @Override
    public Uri insert(Uri uri, ContentValues values) {
        return null;
    }

    @Override
    public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) {
        return 0;
    }

    @Override
    public int delete(Uri uri, String selection, String[] selectionArgs) {
        return 0;
    }
}
