import time
import types
import unittest

from asr1803_diag import pcc
from asr1803_diag.pcc import AtClient, find_port, is_device_at_port


class FakeHandle:
    def __init__(self, port, baudrate, timeout=None, write_timeout=None):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.write_timeout = write_timeout
        self.dtr = None
        self.rts = None
        self.reset_calls = 0
        self.writes = []
        self.read_calls = 0
        self.closed = False
        self.chunks = list(FakeSerialModule.replies.get(port, []))

    def reset_input_buffer(self):
        self.reset_calls += 1

    def write(self, data):
        self.writes.append(data)

    def read(self, size):
        self.read_calls += 1
        return self.chunks.pop(0) if self.chunks else b""

    def close(self):
        self.closed = True


class PortInfo:
    def __init__(self, device, hwid, description=""):
        self.device = device
        self.hwid = hwid
        self.description = description


class FakeSerialModule:
    replies = {}
    handles = []

    def __init__(self, ports=()):
        FakeSerialModule.replies = {}
        FakeSerialModule.handles = []
        self.tools = types.SimpleNamespace(list_ports=self)
        self._ports = list(ports)

    def comports(self):
        return list(self._ports)

    def Serial(self, port, baudrate, *args, **kwargs):
        handle = FakeHandle(port, baudrate, *args, **kwargs)
        FakeSerialModule.handles.append(handle)
        return handle


class PccPortTest(unittest.TestCase):
    def test_matches_hwid_colon_form(self):
        self.assertTrue(is_device_at_port({"hwid": "USB VID:PID=1286:4E3C MI_04", "description": "YUGA HS-USB AT", "device": "COM7"}))

    def test_matches_underscore_form(self):
        self.assertTrue(is_device_at_port({"hwid": "USB\\VID_1286&PID_4E31&MI_03", "description": "", "device": "COM8"}))

    def test_rejects_other_ports(self):
        self.assertFalse(is_device_at_port({"hwid": "BTHENUM\\{0000}", "description": "Bluetooth", "device": "COM3"}))

    def test_matches_description_token_without_vid(self):
        self.assertTrue(is_device_at_port({"hwid": "USB\\UNKNOWN", "description": "YUGA HS-USB AT", "device": "COM6"}))

    def test_requires_known_pid_with_vid(self):
        self.assertFalse(is_device_at_port({"hwid": "USB\\VID_1286&PID_0001&MI_03", "description": "Serial", "device": "COM5"}))


class AtClientTest(unittest.TestCase):
    def test_configures_serial_and_terminates_on_ok(self):
        self.assertEqual(pcc.SETTLE_SECONDS, 0.35)
        module = FakeSerialModule()
        module.replies["COM7"] = [b"AT\r\r\nOK\r\n"]
        client = AtClient("COM7", serial_module=module, settle=0)
        reply = client.query("AT", 0.8)
        handle = module.handles[-1]
        self.assertEqual((handle.port, handle.baudrate, handle.timeout, handle.write_timeout), ("COM7", 115200, 0.2, 1))
        self.assertTrue(handle.dtr)
        self.assertTrue(handle.rts)
        self.assertEqual(handle.reset_calls, 2)  # once after opening, once per query
        self.assertEqual(handle.writes, [b"AT\r"])
        self.assertEqual(handle.read_calls, 1)
        self.assertIn("OK", reply)
        client.close()
        self.assertTrue(handle.closed)

    def test_error_terminates_without_waiting(self):
        module = FakeSerialModule()
        module.replies["COM8"] = [b"ERROR\r\n", b"OK\r\n"]
        reply = AtClient("COM8", serial_module=module, settle=0).query("AT+CGEQOSRDP=1", 0.8)
        self.assertIn("ERROR", reply)
        self.assertEqual(module.handles[-1].read_calls, 1)

    def test_ok_must_be_on_a_line_boundary(self):
        module = FakeSerialModule()
        module.replies["COM9"] = [b"TOKENOK\r\n"]
        started = time.monotonic()
        reply = AtClient("COM9", serial_module=module, settle=0).query("AT", 0.1)
        elapsed = time.monotonic() - started
        self.assertIn("TOKENOK", reply)
        self.assertGreaterEqual(elapsed, 0.09)

    def test_timeout_returns_partial_text(self):
        module = FakeSerialModule()
        module.replies["COM4"] = [b"+CGEQOSRDP: 2,9,20000,20000\r\n"]
        started = time.monotonic()
        reply = AtClient("COM4", serial_module=module, settle=0).query("AT+CGEQOSRDP=1", 0.1)
        elapsed = time.monotonic() - started
        self.assertIn("+CGEQOSRDP: 2,9,20000,20000", reply)
        self.assertNotIn("OK", reply)
        self.assertGreaterEqual(elapsed, 0.09)
        self.assertLess(elapsed, 1.0)


class FindPortTest(unittest.TestCase):
    def test_prefers_at_interface_and_probes_with_at(self):
        module = FakeSerialModule([
            PortInfo("COM9", "USB VID:PID=1286:4E3C", "YUGA HS-USB"),
            PortInfo("COM8", "USB VID:PID=1286:4E3C MI_04", "YUGA HS-USB AT"),
        ])
        module.replies["COM9"] = [b"OK\r\n"]
        module.replies["COM8"] = [b"OK\r\n"]
        self.assertEqual(find_port("", serial_module=module), "COM8")
        self.assertEqual(len(module.handles), 1)
        self.assertEqual(module.handles[0].writes, [b"AT\r"])

    def test_skips_candidates_that_do_not_answer_ok(self):
        module = FakeSerialModule([
            PortInfo("COM4", "USB VID:PID=1286:4E31", "YUGA"),
            PortInfo("COM5", "USB VID:PID=1286:4E31", "YUGA"),
        ])
        module.replies["COM4"] = [b"ERROR\r\n"]
        module.replies["COM5"] = [b"OK\r\n"]
        self.assertEqual(find_port("", serial_module=module), "COM5")
        self.assertEqual([h.port for h in module.handles], ["COM4", "COM5"])
        self.assertTrue(all(h.writes == [b"AT\r"] for h in module.handles))

    def test_manual_port_overrides_enumeration(self):
        module = FakeSerialModule([PortInfo("COM8", "USB VID:PID=1286:4E3C MI_04", "")])
        self.assertEqual(find_port("COM42", serial_module=module), "COM42")
        self.assertEqual(module.handles, [])


if __name__ == "__main__":
    unittest.main()
