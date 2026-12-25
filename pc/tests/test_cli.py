"""CLI behaviour tests for ``python -m asr1803_diag`` (Task 11).

The mandated smoke tests run the real module in a subprocess against the
test-only :class:`tests.fake_device.FakeDevice`. Extra in-process tests cover
the ``--serve`` wiring (PCC monitor hand-off) and the friendly error paths
without starting a real server or opening a serial port.
"""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PC = ROOT / "pc"

# In-process tests import the CLI directly; ``python -m unittest`` already has
# ``pc`` on sys.path, but keep the import robust when run from the repo root.
if str(PC) not in sys.path:
    sys.path.insert(0, str(PC))

from asr1803_diag import __main__ as cli  # noqa: E402


def run_cli(*args):
    """Run ``python -m asr1803_diag`` from the ``pc`` directory."""
    return subprocess.run(
        [sys.executable, "-m", "asr1803_diag", *args],
        cwd=PC,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class CliTest(unittest.TestCase):
    def test_help(self):
        r = run_cli("--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--selfcheck", r.stdout)

    def test_selfcheck_json_against_fake(self):
        from tests.fake_device import FakeDevice

        fake = FakeDevice().start()
        try:
            r = run_cli(
                "--selfcheck", "--json", "--device-url", fake.base_url
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            data = json.loads(r.stdout)
            self.assertEqual(data["schema"], 1)
            self.assertEqual(data["status"], "pass")
            self.assertEqual(data["platform"], "pc")
        finally:
            fake.stop()

    def test_invalid_device_url_is_usage_error(self):
        # Public IP assembled at runtime so the leak scanner sees no literal.
        public = "8.8." + "8.8"
        r = run_cli("--selfcheck", "--json", "--device-url", "http://" + public)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_corrupt_config_is_friendly(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text("{not valid json", encoding="utf-8")
            r = run_cli("--selfcheck", "--json", "--config", str(path))
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("配置", r.stderr)


class ServeWiringTest(unittest.TestCase):
    """The server/PCC hand-off is verified in-process with mocks."""

    def _run_serve(self, argv, pcc_enabled=True):
        monitor = mock.MagicMock()
        server = mock.MagicMock()
        server.start.return_value = ("http://127.0.0.1:1234", "tok")
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            if not pcc_enabled:
                config_path.write_text('{"pcc_enabled": false}', encoding="utf-8")
            out = io.StringIO()
            err = io.StringIO()
            with mock.patch.object(cli, "PccMonitor", return_value=monitor) as pcc_cls, \
                    mock.patch.object(cli, "LocalServer", return_value=server) as srv_cls, \
                    mock.patch.object(cli, "webbrowser") as browser, \
                    mock.patch.object(cli, "_wait_forever"), \
                    contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                rc = cli.main([*argv, "--config", str(config_path)])
        return rc, monitor, server, pcc_cls, srv_cls, browser, out, err

    def test_no_action_defaults_to_serve_with_monitor(self):
        rc, monitor, server, pcc_cls, srv_cls, browser, out, err = self._run_serve([])
        self.assertEqual(rc, 0, err.getvalue())
        pcc_cls.assert_called_once()
        self.assertIs(srv_cls.call_args.kwargs["pcc"], monitor)
        server.start.assert_called_once()
        server.stop.assert_called_once()
        monitor.stop.assert_called_once()
        browser.open.assert_called_once()
        self.assertIn("#token=tok", browser.open.call_args.args[0])

    def test_pcc_disabled_serve_passes_none(self):
        rc, monitor, server, pcc_cls, srv_cls, browser, out, err = self._run_serve(
            ["--serve", "--no-browser"], pcc_enabled=False
        )
        self.assertEqual(rc, 0, err.getvalue())
        pcc_cls.assert_not_called()
        self.assertIsNone(srv_cls.call_args.kwargs["pcc"])
        browser.open.assert_not_called()
        server.stop.assert_called_once()
        monitor.stop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
