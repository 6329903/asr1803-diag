import os
import re
import unittest
from unittest import mock

from asr1803_diag import device as device_module
from asr1803_diag.device import (
    DeviceAuthError,
    DeviceClient,
    DeviceError,
    DeviceUnreachable,
    NotADevice,
)
from tests.fake_device import CHALLENGE, FakeDevice


class DeviceClientTest(unittest.TestCase):
    def setUp(self):
        device_module._reset_state()
        self.fake = FakeDevice().start()
        self.client = DeviceClient(self.fake.base_url)

    def tearDown(self):
        self.client.close()
        self.fake.stop()
        device_module._reset_state()

    def test_fingerprint_accepts_device(self):
        self.assertTrue(self.client.fingerprint())
        self.assertEqual(self.fake.login_count, 0)
        self.assertEqual(self.fake.last_login_query, "")
        self.assertEqual(self.fake.last_status_auth, "")

    def test_fingerprint_rejects_home_router(self):
        self.fake.status_without_auth = 404
        self.assertFalse(self.client.fingerprint())
        self.assertEqual(self.fake.login_count, 0)

    def test_home_router_rejected_without_credentials(self):
        self.fake.login_html = True
        self.fake.status_without_auth = 404
        with self.assertRaises(NotADevice):
            self.client.fetch_status_xml()
        self.assertEqual(self.fake.login_count, 0)
        self.assertEqual(self.fake.last_status_auth, "")
        self.assertEqual(self.fake.status_auths, [])

    def test_digest_protected_non_device_rejected_without_credentials(self):
        self.fake.status_without_auth = 200
        with self.assertRaises(NotADevice):
            self.client.fetch_status_xml()
        self.assertEqual(self.fake.login_count, 0)
        self.assertEqual(self.fake.last_status_auth, "")
        self.assertEqual(self.fake.status_auths, [])
        self.assertEqual(self.fake.unauth_status_count, 1)

    def test_login_shape_and_status(self):
        xml = self.client.fetch_status_xml()
        self.assertIn("<IMEI>", xml)
        self.assertIn("中国移动", xml)
        self.assertIn("temp=asr", self.fake.last_login_query)
        self.assertIn('uri="/cgi/xml_action.cgi"', self.fake.last_login_auth)

    def test_real_device_handshake_shapes_are_accepted(self):
        # LV01 / MF801TC: 200 + Digest challenge, unauth status1 = 200
        # <login_status>UNAUTHORIZED</login_status>, login body "HTTP/1.1 200 OK".
        self.fake.real_device_shapes = True
        xml = self.client.fetch_status_xml()
        self.assertIn("<RGW>", xml)
        self.assertEqual(self.fake.login_count, 1)
        xml = self.client.fetch_file("status1")
        self.assertIn("<RGW>", xml)
        self.assertEqual(self.fake.login_count, 1)

    def test_real_device_inner_500_rejects_wrong_credentials(self):
        self.fake.real_device_shapes = True
        client = DeviceClient(self.fake.base_url, "sysadmin", "wrong-password")
        try:
            with self.assertRaises(DeviceAuthError) as ctx:
                client.fetch_status_xml()
            self.assertIn("登录", str(ctx.exception))
        finally:
            client.close()
        # One verified-shape attempt plus the protected-query fallback.
        self.assertEqual(self.fake.login_count, 2)

    def test_login_falls_back_to_protected_query_digest(self):
        self.fake.login_requires_query_protected = True
        xml = self.client.fetch_status_xml()
        self.assertIn("<IMEI>", xml)
        # First verified-shape login rejected, sample-style fallback accepted.
        self.assertEqual(self.fake.login_count, 2)

    def test_challenge_with_200_status_is_accepted(self):
        # Some firmware returns 200 + WWW-Authenticate on /login.cgi.
        original = self.fake._login

        def login_200(handler, query):
            if parse_qs(query).get("Action", [""])[0] != "Digest":
                self.fake.challenge_count += 1
                self.fake._respond(
                    handler, 200, b"", "text/plain", {"WWW-Authenticate": CHALLENGE}
                )
                return
            original(handler, query)

        from urllib.parse import parse_qs

        with mock.patch.object(self.fake, "_login", side_effect=login_200):
            xml = self.client.fetch_status_xml()
        self.assertIn("<IMEI>", xml)
        self.assertEqual(self.fake.login_count, 1)

    def test_session_invalid_relogin_once(self):
        self.fake.invalidate_next_status = True
        xml = self.client.fetch_status_xml()
        self.assertIn("<IMEI>", xml)
        self.assertEqual(self.fake.login_count, 2)
        self.assertFalse(self.fake.invalidate_next_status)

    def test_fetch_file_uses_read_only_query_and_shared_session(self):
        xml = self.client.fetch_file("uapxb_wlan_security_settings")
        self.assertIn("<IMEI>", xml)
        query = self.fake.last_status_query
        self.assertIn("method=get", query)
        self.assertIn("module=duster", query)
        self.assertIn("file=uapxb_wlan_security_settings", query)
        self.assertEqual(self.fake.login_count, 1)

    def test_fetch_file_rejects_invalid_names_without_request(self):
        for bad in ("", "../etc", "a b", "status1=1", "a/b", None):
            with self.subTest(bad=bad), self.assertRaises(DeviceError):
                self.client.fetch_file(bad)
        self.assertEqual(self.fake.status_count, 0)
        self.assertEqual(self.fake.login_count, 0)

    def test_fetch_file_relogin_once_after_session_invalid(self):
        self.fake.invalidate_next_status = True
        xml = self.client.fetch_file("device_management_all")
        self.assertIn("<IMEI>", xml)
        self.assertEqual(self.fake.login_count, 2)
        # Two fingerprint probes (one per new challenge) + the invalidated
        # request + the retried request.
        self.assertEqual(self.fake.status_count, 4)

    def test_all_session_invalid_forms_relogin_once(self):
        cases = [
            ("http-401", (401, b"", {})),
            ("http-403", (403, b"", {})),
            ("challenge-empty", (200, b"", {"WWW-Authenticate": CHALLENGE})),
            ("login-status-0", (200, b"<login_status>0</login_status>", {})),
            (
                "login-status-timeout",
                (200, b"<login_status>TIMEOUT</login_status>", {}),
            ),
            (
                "login-status-kickoff",
                (200, b"<login_status>KICKOFF</login_status>", {}),
            ),
            (
                "login-status-unauthorized",
                (200, b"<login_status>UNAUTHORIZED</login_status>", {}),
            ),
            ("psm-check", (200, b"<psm_check>1</psm_check>", {})),
            ("html-login", (200, b"<html><body>login</body></html>", {})),
        ]
        for name, response in cases:
            with self.subTest(name=name):
                device_module._reset_state()
                self.fake.login_count = 0
                self.fake.next_status_response = response
                xml = self.client.fetch_status_xml()
                self.assertIn("<IMEI>", xml)
                self.assertEqual(self.fake.login_count, 2)

    def test_two_invalid_sessions_raise_after_one_retry(self):
        self.fake.always_invalid_status = True
        with self.assertRaises(DeviceAuthError):
            self.client.fetch_status_xml()
        self.assertEqual(self.fake.login_count, 2)

    def test_nc_shared_across_clients_without_a_second_login(self):
        self.client.fetch_status_xml()
        second = DeviceClient(self.fake.base_url)
        try:
            second.fetch_status_xml()
        finally:
            second.close()
        self.assertEqual(self.fake.login_count, 1)
        counters = [
            re.search(r"nc=([0-9a-f]+)", auth).group(1)
            for auth in self.fake.status_auths
        ]
        self.assertEqual(counters, ["00000002", "00000003"])

    def test_fingerprint_gate_runs_once_per_client_base(self):
        self.client.fetch_status_xml()
        self.assertEqual(self.fake.login_count, 1)
        self.assertEqual(self.fake.challenge_count, 2)
        self.assertEqual(self.fake.unauth_status_count, 1)
        self.client.fetch_status_xml()
        self.assertEqual(self.fake.login_count, 1)
        self.assertEqual(self.fake.challenge_count, 2)
        self.assertEqual(self.fake.unauth_status_count, 1)

    def test_stale_fingerprint_rechecked_after_challenge_expiry(self):
        self.client.fetch_status_xml()
        self.assertEqual(self.fake.login_count, 1)
        # The device is swapped for a non-device at the same address and the
        # cached challenge has expired: the fingerprint must run again before
        # any new login, and the new host must never receive credentials.
        self.fake.login_html = True
        self.fake.status_without_auth = 404
        with mock.patch.object(device_module, "_CHALLENGE_TTL_SECONDS", -1.0):
            with self.assertRaises(NotADevice):
                self.client.fetch_status_xml()
        self.assertEqual(self.fake.login_count, 1)
        self.assertEqual(len(self.fake.status_auths), 1)

    def test_redirect_not_followed(self):
        self.fake.redirect_status = True
        with self.assertRaises(DeviceError):
            self.client.fetch_status_xml()
        self.assertEqual(self.fake.evil_count, 0)

    def test_proxy_env_ignored(self):
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9"}):
            self.assertIn("<IMEI>", self.client.fetch_status_xml())

    def test_fingerprint_does_not_prime_the_login_session(self):
        self.assertTrue(self.client.fingerprint())
        self.assertIn("<IMEI>", self.client.fetch_status_xml())
        self.assertEqual(self.fake.login_count, 1)

    def test_fingerprint_unreachable_device_is_false(self):
        base = self.fake.base_url
        self.fake.stop()
        client = DeviceClient(base, timeout=1.0)
        try:
            self.assertFalse(client.fingerprint())
        finally:
            client.close()

    def test_unreachable_device_maps_to_device_unreachable(self):
        base = self.fake.base_url
        self.fake.stop()
        client = DeviceClient(base, timeout=1.0)
        try:
            with self.assertRaises(DeviceUnreachable):
                client.fetch_status_xml()
        finally:
            client.close()

    def test_error_hierarchy(self):
        for error in (DeviceUnreachable, DeviceAuthError, NotADevice):
            self.assertTrue(issubclass(error, DeviceError))

    def test_invalid_base_rejected(self):
        public = "http://" + ".".join(["8"] * 4)
        with self.assertRaises(DeviceError):
            DeviceClient(public)


if __name__ == "__main__":
    unittest.main()
