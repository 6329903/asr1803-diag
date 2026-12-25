import unittest
from unittest import mock

from asr1803_diag import device as device_module
from asr1803_diag.device import (
    DeviceAuthError,
    DeviceClient,
    DeviceError,
    DeviceUnreachable,
)
from tests.fake_device import FakeDevice

class PsmExportTest(unittest.TestCase):
    def setUp(self):
        device_module._reset_state()
        self.fake = FakeDevice().start()
        self.client = DeviceClient(self.fake.base_url)

    def tearDown(self):
        self.client.close()
        self.fake.stop()
        device_module._reset_state()

    def test_truncated_psm_returns_received_text(self):
        text = self.client.export_psm()
        self.assertIn("WMG88.wlan_settings.elink_interval=1800;", text)

    def test_session_invalid_relogin_once(self):
        self.fake.invalidate_next_psm = True
        text = self.client.export_psm()
        self.assertIn("WMG88.", text)
        self.assertEqual(self.fake.login_count, 2)

    def test_psm_request_is_an_authenticated_post(self):
        self.client.export_psm()
        self.assertEqual(self.fake.psm_count, 1)
        self.assertIn('uri="/cgi/xml_action.cgi"', self.fake.last_psm_auth)


class PsmSessionInvalidTest(unittest.TestCase):
    """The §6.3 rules Android must reproduce, exercised end to end."""

    def run_with_mode(self, mode):
        device_module._reset_state()
        fake = FakeDevice().start()
        client = DeviceClient(fake.base_url)
        try:
            fake.next_psm_mode = mode
            text = client.export_psm()
        finally:
            client.close()
            fake.stop()
            device_module._reset_state()
        return fake, text

    def test_session_invalid_forms_relogin_once(self):
        for mode in ("invalid-401", "invalid-403", "empty-www", "psm-check", "html"):
            with self.subTest(mode=mode):
                fake, text = self.run_with_mode(mode)
                self.assertIn("WMG88.", text)
                self.assertEqual(fake.login_count, 2)
                self.assertEqual(fake.psm_count, 2)

    def test_two_invalid_attempts_raise_after_one_retry(self):
        device_module._reset_state()
        fake = FakeDevice().start()
        fake.psm_mode = "invalid-401"
        client = DeviceClient(fake.base_url)
        try:
            with self.assertRaises(DeviceAuthError):
                client.export_psm()
        finally:
            client.close()
            fake.stop()
            device_module._reset_state()
        self.assertEqual(fake.login_count, 2)
        self.assertEqual(fake.psm_count, 2)

    def test_network_failure_does_not_relogin(self):
        fake = FakeDevice().start()
        client = DeviceClient(fake.base_url)
        try:
            with mock.patch.object(
                DeviceClient,
                "_psm_exchange",
                side_effect=DeviceUnreachable("无法连接设备"),
            ):
                with self.assertRaises(DeviceUnreachable):
                    client.export_psm()
        finally:
            client.close()
            fake.stop()
        self.assertEqual(fake.login_count, 1)

    def test_format_failure_does_not_relogin(self):
        device_module._reset_state()
        fake = FakeDevice().start()
        fake.psm_mode = "garbage"
        client = DeviceClient(fake.base_url)
        try:
            with self.assertRaises(DeviceError):
                client.export_psm()
        finally:
            client.close()
            fake.stop()
            device_module._reset_state()
        self.assertEqual(fake.login_count, 1)
        self.assertEqual(fake.psm_count, 1)


if __name__ == "__main__":
    unittest.main()
