"""Static web assets and client-code security checks (Task 8).

These tests close the Task 7 static-serving gap and lock the client-side rules
from design §9.3: device strings never go through HTML string injection, the
local token lives in session storage only, and the page loads no external
resources.
"""

import unittest
from pathlib import Path

import requests

from asr1803_diag.config import Config
from asr1803_diag.server import LocalServer

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "pc" / "web"
ASSETS = ("index.html", "app.js", "style.css")
STATIC_ROUTES = (
    ("/", "index.html", "text/html"),
    ("/app.js", "app.js", "javascript"),
    ("/style.css", "style.css", "text/css"),
    ("/favicon.ico", "favicon.ico", "image/x-icon"),
)
DOM_IDS = (
    "deviceSummary",
    "selfcheckBtn",
    "selfcheckSummary",
    "selfcheckItems",
    "settingsBtn",
    "settingsPanel",
    "settingsDeviceBase",
    "settingsComPort",
    "settingsConnectivity",
    "settingsConnectivityTarget",
    "settingsSave",
    "driverStatus",
    "driverSummary",
    "driverLogDetails",
    "driverLog",
    "driverRefreshBtn",
    "driverInstallBtn",
    "updateStatus",
    "updateCurrent",
    "updateSummary",
    "updateActions",
    "updateOpenBtn",
    "updateDownloadBtn",
    "updateAssets",
    "updateNotesDetails",
    "updateNotes",
    "updateCheckBtn",
)


class WebSecurityTest(unittest.TestCase):
    # The only URL literal the UI may contain: the server's default private
    # device address, shown as a settings placeholder.
    ALLOWED_DEVICE_URL = "http://192.168.1.1"

    def read(self, name):
        return (WEB / name).read_text(encoding="utf-8")

    def test_no_innerhtml(self):
        for name in ASSETS:
            self.assertNotIn("innerHTML", self.read(name))

    def test_token_in_session_storage_only(self):
        js = self.read("app.js")
        self.assertIn("sessionStorage", js)
        self.assertNotIn("localStorage", js)

    def test_no_external_urls(self):
        for name in ASSETS:
            text = self.read(name)
            text = text.replace("http://127.0.0.1", "")
            text = text.replace(self.ALLOWED_DEVICE_URL, "")
            self.assertNotIn("http://", text)
            self.assertNotIn("https://", text)
            # No other URL-ish literal may hide behind string concatenation.
            self.assertNotIn("://", text)

    def test_device_placeholder_is_the_default_private_url(self):
        self.assertIn(self.ALLOWED_DEVICE_URL, self.read("app.js"))

    def test_connectivity_target_is_editable(self):
        html = self.read("index.html")
        self.assertIn('id="settingsConnectivityTarget"', html)
        self.assertIn('placeholder="223.5.5.5:443"', html)
        js = self.read("app.js")
        self.assertIn("connectivity_target", js)
        # Both directions: the drawer is filled from settings and the value is
        # posted back on save (hardware checklist H11).
        self.assertGreaterEqual(js.count("connectivity_target"), 2)

    def test_page_polls_overview_while_visible(self):
        js = self.read("app.js")
        self.assertRegex(js, r"setInterval\(\s*loadOverview")
        self.assertIn("clearInterval", js)
        self.assertIn("document.hidden", js)

    def test_no_inline_scripts(self):
        html = self.read("index.html")
        self.assertNotIn("<script>", html)
        self.assertNotRegex(html, r"<script[^>]*>[^<]")
        self.assertIn('<script src="app.js"></script>', html)

    def test_required_dom_ids(self):
        html = self.read("index.html")
        for element_id in DOM_IDS:
            self.assertIn(f'id="{element_id}"', html)


class StaticServingTest(unittest.TestCase):
    def setUp(self):
        self.srv = LocalServer(Config(), device_factory=lambda: None)
        self.base, self.token = self.srv.start()

    def tearDown(self):
        self.srv.stop()

    def test_static_files_served_with_security_headers(self):
        for route, filename, content_type in STATIC_ROUTES:
            with self.subTest(route=route):
                r = requests.get(self.base + route, timeout=5)
                self.assertEqual(r.status_code, 200)
                self.assertIn(content_type, r.headers["Content-Type"])
                self.assertEqual(r.content, (WEB / filename).read_bytes())
                self.assertEqual(r.headers["X-Frame-Options"], "DENY")
                self.assertIn(
                    "default-src 'self'", r.headers["Content-Security-Policy"]
                )
                self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
                self.assertEqual(r.headers["Cache-Control"], "no-store")
                self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")

    def test_static_requires_valid_host(self):
        r = requests.get(
            self.base + "/", headers={"Host": "evil.example"}, timeout=5
        )
        self.assertEqual(r.status_code, 403)


if __name__ == "__main__":
    unittest.main()
