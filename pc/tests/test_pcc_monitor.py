"""PccMonitor behaviour and safety tests (Task 10).

The monitor is exercised without a real serial adapter: an injected fake
``serial_module``/``list_ports`` pair drives the AT command sequence, and the
no-pyserial path is covered by passing ``None`` components (pyserial is an
optional dependency and is not installed in the test environment).
"""

import time
import unittest
from pathlib import Path
from unittest import mock

from asr1803_diag import pcc as pcc_module
from asr1803_diag.config import Config
from asr1803_diag.pcc import PccMonitor

STATE_KEYS = {"ok", "enabled", "port", "error", "checked_at", "latest"}


def missing_serial_monitor(**kwargs):
    """Build a monitor with pyserial explicitly absent.

    The suite must pass whether or not the optional dependency is installed,
    so "unavailable" is patched instead of assumed.
    """
    with mock.patch.object(pcc_module, "_serial_components", return_value=(None, None)):
        return PccMonitor(Config(), **kwargs)


class FakeHandle:
    def __init__(self, module):
        self.module = module
        self.dtr = None
        self.rts = None
        self.pending = b""
        self.writes = []
        self.closed = False

    def reset_input_buffer(self):
        pass

    def write(self, data):
        self.writes.append(data)
        command = data.decode("ascii").strip()
        self.pending = self.module.replies.get(command, b"")

    def read(self, size):
        data, self.pending = self.pending, b""
        return data

    def close(self):
        self.closed = True


class FakeSerialModule:
    def __init__(self, replies=None):
        self.replies = dict(replies or {})
        self.handles = []

    def Serial(self, port, baudrate, *args, **kwargs):
        handle = FakeHandle(self)
        handle.port = port
        self.handles.append(handle)
        return handle


class FakeListPorts:
    def comports(self):
        return []


class FakePort:
    def __init__(self, device, hwid, description=""):
        self.device = device
        self.hwid = hwid
        self.description = description


class OnePortList:
    def __init__(self, port):
        self._port = port

    def comports(self):
        return [self._port]


class BusySerialModule(FakeSerialModule):
    def Serial(self, port, baudrate, *args, **kwargs):
        raise OSError(22, "请求的资源在使用中。")


class PccMonitorTest(unittest.TestCase):
    def test_missing_pyserial_disables(self):
        monitor = missing_serial_monitor()
        state = monitor.state()
        self.assertFalse(state["enabled"])
        self.assertIn("pyserial", state["error"])

    def test_state_shape(self):
        monitor = missing_serial_monitor()
        self.assertEqual(set(monitor.state()), STATE_KEYS)

    def test_poll_once_without_pyserial_is_safe(self):
        monitor = missing_serial_monitor()
        state = monitor.poll_once()
        self.assertEqual(set(state), STATE_KEYS)
        self.assertFalse(state["ok"])
        self.assertEqual(state["latest"], {})

    def test_refresh_and_visibility_without_pyserial_are_noops(self):
        monitor = missing_serial_monitor()
        monitor.start()
        monitor.set_visible(True)
        monitor.refresh()
        self.assertFalse(monitor.state()["enabled"])
        monitor.stop()

    def test_no_process_kill_tokens(self):
        source = (
            Path(__file__).parents[1] / "asr1803_diag" / "pcc.py"
        ).read_text(encoding="utf-8")
        for token in ("taskkill", "TerminateProcess", "os.kill", "psutil"):
            self.assertNotIn(token, source)


class PccMonitorPollTest(unittest.TestCase):
    def make_monitor(self, replies, carrier_getter=None):
        module = FakeSerialModule(replies)
        monitor = PccMonitor(
            Config(com_port="COM7"),
            serial_module=module,
            list_ports=FakeListPorts(),
            carrier_getter=carrier_getter,
        )
        return module, monitor

    def test_poll_once_sends_four_commands_and_parses(self):
        replies = {
            "AT": b"OK\r\n",
            "AT+CGEQOSRDP=1": b"+CGEQOSRDP: 2,9,20000,20000\r\nOK\r\n",
            "AT+CGEQOS?": b"+CGEQOS: 1,9\r\nOK\r\n",
            "AT+CGTFTRDP=1": b"+CGTFTRDP: 1,0\r\nOK\r\n",
        }
        module, monitor = self.make_monitor(replies, carrier_getter=lambda: "测试运营商")
        try:
            state = monitor.poll_once()
        finally:
            monitor.stop()
        self.assertTrue(state["ok"])
        self.assertEqual(state["port"], "COM7")
        self.assertEqual(state["error"], "")
        self.assertTrue(state["checked_at"])
        self.assertTrue(state["checked_at"].endswith("Z"))
        latest = state["latest"]
        self.assertEqual(
            (latest["cid"], latest["qci"], latest["dl_kbps"], latest["ul_kbps"]),
            (2, 9, 20000, 20000),
        )
        self.assertEqual(latest["requested_qci"], 9)
        self.assertEqual(latest["tier"], "20M 档")
        self.assertIn("+CGTFTRDP: 1,0", latest["tft"])
        self.assertEqual(latest["carrier"], "测试运营商")
        self.assertFalse(latest["layout_unverified"])
        self.assertEqual(
            [handle.writes[0] for handle in module.handles], [b"AT\r"]
        )

    def test_busy_port_reports_occupation_instead_of_missing_port(self):
        port = FakePort("COM7", "USB VID:PID=1286:4E31", "YUGA HS-USB AT 4E3C (COM7)")
        monitor = PccMonitor(
            Config(),
            serial_module=BusySerialModule(),
            list_ports=OnePortList(port),
        )
        try:
            state = monitor.poll_once()
        finally:
            monitor.stop()
        self.assertFalse(state["ok"])
        self.assertIn("COM7", state["error"])
        self.assertIn("占用", state["error"])
        self.assertEqual(state["port"], None)

    def test_silent_port_reports_at_no_reply(self):
        port = FakePort("COM7", "USB VID:PID=1286:4E31", "YUGA HS-USB AT 4E3C (COM7)")
        monitor = PccMonitor(
            Config(),
            serial_module=FakeSerialModule({"AT": b"ERROR\r\n"}),
            list_ports=OnePortList(port),
        )
        try:
            state = monitor.poll_once()
        finally:
            monitor.stop()
        self.assertFalse(state["ok"])
        self.assertIn("COM7", state["error"])
        self.assertIn("AT 探测无响应", state["error"])

    def test_poll_once_reports_liveness_failure_and_closes(self):
        module, monitor = self.make_monitor({"AT": b"ERROR\r\n"})
        try:
            state = monitor.poll_once()
        finally:
            monitor.stop()
        self.assertFalse(state["ok"])
        self.assertEqual(state["latest"], {})
        self.assertIn("AT", state["error"])
        self.assertTrue(module.handles[0].closed)

    def test_poll_once_reports_missing_cgeqosrdp(self):
        replies = {
            "AT": b"OK\r\n",
            "AT+CGEQOSRDP=1": b"OK\r\n",
        }
        module, monitor = self.make_monitor(replies)
        try:
            state = monitor.poll_once()
        finally:
            monitor.stop()
        self.assertFalse(state["ok"])
        self.assertIn("CGEQOSRDP", state["error"])

    def test_poll_once_falls_back_to_activated_cid(self):
        replies = {
            "AT": b"OK\r\n",
            "AT+CGEQOSRDP=1": b"OK\r\n",
            "AT+CGACT?": b"+CGACT: 1,1\r\n+CGACT: 3,1\r\n+CGACT: 4,0\r\nOK\r\n",
            "AT+CGEQOSRDP=3": b"+CGEQOSRDP: 3,9,15000,15000\r\nOK\r\n",
            "AT+CGEQOS?": b"+CGEQOS: 1,9\r\nOK\r\n",
            "AT+CGTFTRDP=1": b"+CGTFTRDP: 1,0\r\nOK\r\n",
        }
        module, monitor = self.make_monitor(replies)
        try:
            state = monitor.poll_once()
        finally:
            monitor.stop()
        self.assertTrue(state["ok"])
        self.assertEqual(state["latest"]["cid"], 3)
        self.assertEqual(state["latest"]["dl_kbps"], 15000)
        writes = module.handles[0].writes
        self.assertIn(b"AT+CGACT?\r", writes)
        self.assertIn(b"AT+CGEQOSRDP=3\r", writes)


class PccMonitorRefreshTest(unittest.TestCase):
    """A refresh must actually perform a new read and change the state.

    This is the regression guard for the "button is decorative" review
    finding: ``refresh()`` is asynchronous, so the state observed after it
    must differ from the state before it.
    """

    def wait_for(self, monitor, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        state = monitor.state()
        while time.monotonic() < deadline:
            state = monitor.state()
            if predicate(state):
                return state
            time.sleep(0.02)
        return state

    def test_refresh_polls_and_state_changes(self):
        replies = {
            "AT": b"OK\r\n",
            "AT+CGEQOSRDP=1": b"+CGEQOSRDP: 2,9,20000,20000\r\nOK\r\n",
            "AT+CGEQOS?": b"+CGEQOS: 1,9\r\nOK\r\n",
            "AT+CGTFTRDP=1": b"+CGTFTRDP: 1,0\r\nOK\r\n",
        }
        module = FakeSerialModule(replies)
        monitor = PccMonitor(
            Config(com_port="COM7"),
            serial_module=module,
            list_ports=FakeListPorts(),
            poll_interval=0.1,
        )
        try:
            before = monitor.state()
            monitor.refresh()
            first = self.wait_for(
                monitor,
                lambda state: state["ok"]
                and state["latest"].get("dl_kbps") == 20000,
            )
            self.assertTrue(first["ok"])
            self.assertNotEqual(before["latest"], first["latest"])

            module.replies["AT+CGEQOSRDP=1"] = (
                b"+CGEQOSRDP: 2,9,50000,50000\r\nOK\r\n"
            )
            monitor.refresh()
            second = self.wait_for(
                monitor,
                lambda state: state["latest"].get("dl_kbps") == 50000,
            )
            self.assertEqual(second["latest"]["dl_kbps"], 50000)
            self.assertEqual(second["latest"]["tier"], "50M 档")
            self.assertNotEqual(first["latest"], second["latest"])
        finally:
            monitor.stop()


class PccMonitorVisibilityTest(unittest.TestCase):
    def test_hidden_page_releases_serial_port(self):
        replies = {
            "AT": b"OK\r\n",
            "AT+CGEQOSRDP=1": b"+CGEQOSRDP: 2,9,20000,20000\r\nOK\r\n",
            "AT+CGEQOS?": b"+CGEQOS: 1,9\r\nOK\r\n",
            "AT+CGTFTRDP=1": b"+CGTFTRDP: 1,0\r\nOK\r\n",
        }
        module = FakeSerialModule(replies)
        monitor = PccMonitor(
            Config(com_port="COM7"),
            serial_module=module,
            list_ports=FakeListPorts(),
            poll_interval=0.05,
        )
        try:
            monitor.set_visible(True)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not monitor.state()["ok"]:
                time.sleep(0.02)
            self.assertTrue(monitor.state()["ok"])
            self.assertTrue(module.handles)
            self.assertFalse(module.handles[-1].closed)

            monitor.set_visible(False)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not module.handles[-1].closed:
                time.sleep(0.02)
            self.assertTrue(module.handles[-1].closed)

            # Becoming visible again re-opens the port and reads anew.
            monitor.set_visible(True)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and len(module.handles) < 2:
                time.sleep(0.02)
            self.assertGreaterEqual(len(module.handles), 2)
        finally:
            monitor.stop()


if __name__ == "__main__":
    unittest.main()
