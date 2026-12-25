# -*- mode: python ; coding: utf-8 -*-
"""Optional PyInstaller build for the Windows x64 PC diagnostic tool.

Build from the repository root (PyInstaller is *not* a runtime dependency)::

    pip install pyinstaller
    pyinstaller pc/packaging/asr1803_diag.spec --noconfirm

The one-file bundle contains the product code, ``shared/rules.json``, the
``pc/web`` static page and ``pc/resources`` (``install_driver.ps1`` plus the
driver payload when it has been placed there). The driver payload
(``pc/resources/驱动``) is gitignored and fetched from the vendor driver
package at build time; a clone without it still builds, but the driver card
reports that auto-install is unavailable. The bundle deliberately does not
include the user config file, the test suite or the sanitized fixtures.

``console=False`` produces a windowed executable: double-clicking it starts the
loopback UI and opens the browser without a console window. For command-line or
JSON output use ``python -m asr1803_diag`` from a source checkout (see README).
``print()`` is a no-op when the windowed build has no console, so serving still
works.

pyserial is an optional dependency. When it is installed the AT port lister is
collected; when it is absent the PCC card degrades gracefully.

The executable icon comes from ``pc/packaging/app.ico`` (Windows only; other
platforms keep PyInstaller's default icon).
"""

import sys
from pathlib import Path

# SPECPATH is provided by PyInstaller: <repo>/pc/packaging
REPO_ROOT = Path(SPECPATH).resolve().parent.parent
PC_ROOT = REPO_ROOT / "pc"
# Windows uses the .ico; other platforms keep PyInstaller's default icon.
EXE_ICON = str(PC_ROOT / "packaging" / "app.ico") if sys.platform == "win32" else None
# ``resources`` holds install_driver.ps1 and the local (gitignored) driver
# payload; bundled at ``<bundle>/resources`` for driver.resources_dir().
RESOURCES_DIR = PC_ROOT / "resources"
resources_datas = [(str(RESOURCES_DIR), "resources")] if RESOURCES_DIR.is_dir() else []

hiddenimports = ["defusedxml"]
try:  # pyserial is optional; only collect its port lister when present.
    import serial.tools.list_ports  # noqa: F401
except Exception:
    pass
else:
    hiddenimports.append("serial.tools.list_ports")

a = Analysis(
    [str(PC_ROOT / "asr1803_diag" / "__main__.py")],
    pathex=[str(PC_ROOT)],
    binaries=[],
    datas=[
        # Bundled at ``<bundle>/shared/rules.json``; the CLI resolves this via
        # ``sys._MEIPASS`` when frozen.
        (str(REPO_ROOT / "shared" / "rules.json"), "shared"),
        # Bundled at ``<bundle>/web`` so server.WEB_DIR (parents[1] / "web")
        # resolves inside the extraction directory.
        (str(PC_ROOT / "web"), "web"),
        *resources_datas,
    ],
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tests"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="asr1803-diag",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=EXE_ICON,
)
