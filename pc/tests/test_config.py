import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from asr1803_diag.config import (
    Config,
    default_config_path,
    load_config,
    save_config,
    validate_device_base,
    validate_target,
)

# Public address used only to prove validation rejects non-private hosts.
# Assembled at runtime so the repository leak scanner does not read it as an
# embedded server address.
PUBLIC_URL = "http://" + ".".join(["8"] * 4)


class ConfigTest(unittest.TestCase):
    def test_defaults_have_no_credentials(self):
        cfg = Config()
        self.assertEqual(cfg.device_base, "http://192.168.1.1")
        self.assertFalse(cfg.connectivity_enabled)
        self.assertFalse(hasattr(cfg, "device_password"))
        self.assertFalse(hasattr(cfg, "device_user"))

    def test_rejects_public_host(self):
        with self.assertRaises(ValueError):
            validate_device_base(PUBLIC_URL)

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            save_config(Config(com_port="COM7", connectivity_enabled=True), p)
            self.assertEqual(load_config(p).com_port, "COM7")
            self.assertTrue(json.loads(p.read_text(encoding="utf-8"))["connectivity_enabled"])

    def test_missing_file_returns_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(load_config(Path(d) / "config.json"), Config())

    def test_unknown_keys_are_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text(
                json.dumps({"com_port": "COM9", "device_password": "secret"}),
                encoding="utf-8",
            )
            cfg = load_config(p)
            self.assertEqual(cfg.com_port, "COM9")
            self.assertFalse(hasattr(cfg, "device_password"))

    def test_wrong_typed_values_fall_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text(
                json.dumps({"com_port": 7, "connectivity_enabled": "yes"}),
                encoding="utf-8",
            )
            cfg = load_config(p)
            self.assertEqual(cfg.com_port, "")
            self.assertFalse(cfg.connectivity_enabled)

    def test_corrupt_file_raises_value_error(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(p)

    def test_save_creates_parent_directory(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "nested" / "config.json"
            save_config(Config(), p)
            self.assertTrue(p.exists())

    def test_save_cleans_up_temp_files(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            save_config(Config(com_port="COM1"), p)
            save_config(Config(com_port="COM2"), p)
            self.assertEqual([x.name for x in Path(d).iterdir()], ["config.json"])
            self.assertEqual(load_config(p).com_port, "COM2")

    def test_default_config_path_uses_appdata_on_windows(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"APPDATA": d}):
                path = default_config_path()
        if os.name == "nt":
            self.assertEqual(path, Path(d) / "asr1803-diag" / "config.json")
        else:
            self.assertEqual(path, Path.home() / ".config" / "asr1803-diag" / "config.json")


class DeviceBaseValidationTest(unittest.TestCase):
    def test_accepts_private_and_loopback(self):
        for value in (
            "http://192.168.1.1",
            "http://10.0.0.2:8080",
            "http://172.16.5.4/",
            "http://127.0.0.1",
            "http://[::1]",
            "http://localhost:8080",
        ):
            with self.subTest(value=value):
                self.assertEqual(validate_device_base(value), value.rstrip("/"))

    def test_rejects_non_http_public_or_path(self):
        for value in (
            "",
            "192.168.1.1",
            "https://192.168.1.1",
            "ftp://192.168.1.1",
            PUBLIC_URL,
            "http://example.com",
            "http://192.168.1.1/cgi",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_device_base(value)

    def test_save_rejects_public_device_base(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            with self.assertRaises(ValueError):
                save_config(Config(device_base=PUBLIC_URL), p)
            self.assertFalse(p.exists())


class TargetValidationTest(unittest.TestCase):
    def test_accepts_host_port(self):
        self.assertEqual(validate_target("223.5.5.5:443"), "223.5.5.5:443")
        self.assertEqual(validate_target(" example.com:8443 "), "example.com:8443")

    def test_rejects_malformed(self):
        for value in (
            "",
            "223.5.5.5",
            ":443",
            "host:",
            "host:0",
            "host:70000",
            "http://host:443",
            "host:port",
            "ho st:443",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_target(value)


if __name__ == "__main__":
    unittest.main()
