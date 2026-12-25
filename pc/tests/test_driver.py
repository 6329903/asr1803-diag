import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from asr1803_diag import driver
from asr1803_diag.driver import (
    DriverError,
    DriverManager,
    normalize_result_code,
    parse_result_code,
)

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "pc" / "resources" / "install_driver.ps1"

FAKE_SCRIPT = b"# fake installer script\n"
FAKE_PAYLOAD = {
    "qcser.inf": b"[Version]\nCatalogFile.ntamd64 = qcser_x64.cat\n",
    "qcwwan.inf": b"[Version]\nCatalogFile.ntamd64 = qcwan_x64.cat\n",
}
EXTRA_PAYLOAD = {
    "qcser_x64.cat": b"fake catalog",
    "qcwan_x64.cat": b"fake wwan catalog",
    "serial/amd64/qcusbser.sys": b"fake serial driver",
    "ndis/6.2/amd64/qcusbwwan.sys": b"fake wwan driver",
}


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class PortInfo:
    def __init__(self, device, hwid, description=""):
        self.device = device
        self.hwid = hwid
        self.description = description


class FakeListPorts:
    def __init__(self, ports=()):
        self._ports = list(ports)

    def comports(self):
        return list(self._ports)


class ScriptPinTest(unittest.TestCase):
    def test_script_hash_constant_matches_repo_script(self):
        self.assertTrue(SCRIPT.is_file(), "pc/resources/install_driver.ps1 missing")
        actual = hashlib.sha256(SCRIPT.read_bytes()).hexdigest()
        self.assertEqual(actual, driver.INSTALL_DRIVER_PS1_SHA256)

    def test_repo_script_has_no_foreign_brand_banner(self):
        text = SCRIPT.read_text(encoding="utf-8-sig")
        self.assertIn("ASR 1803 检测工具", text)
        self.assertNotIn(".bat", text)


class ScriptHardeningTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SCRIPT.read_text(encoding="utf-8-sig")
        cls.lines = cls.text.splitlines()

    @staticmethod
    def _code_only(lines):
        out = []
        in_block = False
        for line in lines:
            stripped = line.strip()
            if in_block:
                if "#>" in stripped:
                    in_block = False
                continue
            if stripped.startswith("<#"):
                if "#>" not in stripped:
                    in_block = True
                continue
            if stripped.startswith("#"):
                continue
            out.append(line)
        return "\n".join(out)

    def test_allow_excluded_drivers_flag_has_sdk_value(self):
        # setupapi.h: DI_FLAGSEX_ALLOWEXCLUDEDDRVS = 0x00000800;
        # 0x00008000 is DI_FLAGSEX_NO_DRVREG_MODIFY.
        self.assertIn("DI_FLAGSEX_ALLOWEXCLUDEDDRVS = 0x00000800", self.text)
        self.assertNotIn("DI_FLAGSEX_ALLOWEXCLUDEDDRVS = 0x00008000", self.text)

    def test_script_code_never_runs_full_scan_devices(self):
        code = self._code_only(self.lines)
        self.assertNotIn("/scan-devices", code)

    def test_hash_check_runs_before_elevation_gate(self):
        verify = self.text.index("if ($ExpectedScriptSha256 -and $PSCommandPath)")
        gate = self.text.index("$needAdmin = (-not $Check)")
        self.assertLess(verify, gate)
        tail = self.text[verify:gate]
        # The elevated -File run must still verify: no -not $Elevated bypass.
        self.assertNotIn("-not $Elevated", tail)


class ResultParsingTest(unittest.TestCase):
    def test_normalize_aliases(self):
        self.assertEqual(normalize_result_code("0"), "OK")
        self.assertEqual(normalize_result_code("2"), "MANUAL")
        self.assertEqual(normalize_result_code("4"), "REBOOT_REQUIRED")
        self.assertEqual(normalize_result_code("5"), "ELEVATION_DENIED")
        self.assertEqual(normalize_result_code("ok"), "OK")
        self.assertEqual(normalize_result_code(""), "")

    def test_parse_result_code_from_script_output(self):
        text = "RESULT=OK\r\n2026-12-25 10:00:00\r\nLOG=C:\\Temp\\yuga.log\r\n"
        self.assertEqual(parse_result_code(text), "OK")
        self.assertEqual(parse_result_code("\ufeffRESULT=REBOOT_REQUIRED\r\n"), "REBOOT_REQUIRED")
        self.assertEqual(parse_result_code("no marker here"), "")

    def test_parse_rejects_unrelated_lines(self):
        text = "RESULT_INFO=1\r\n  RESULT=OK\r\n"
        self.assertEqual(parse_result_code(text), "OK")


class PortDetectionTest(unittest.TestCase):
    def test_matches_yuga_serial_port(self):
        ports = FakeListPorts(
            [
                PortInfo("COM1", "ACPI\\PNP0501", "通信端口 (COM1)"),
                PortInfo("COM5", "USB VID_1286&PID_4E3C&MI_03", "YUGA HS-USB AT"),
            ]
        )
        with mock.patch.object(driver, "_read_serialcomm", return_value={}):
            self.assertEqual(
                driver.detect_serial_port(list_ports=ports),
                ("COM5", "YUGA HS-USB AT"),
            )

    def test_matches_by_hwid_only(self):
        ports = FakeListPorts([PortInfo("COM7", "USB VID_1286&PID_4E31", "USB 串行设备")])
        with mock.patch.object(driver, "_read_serialcomm", return_value={}):
            self.assertEqual(
                driver.detect_serial_port(list_ports=ports), ("COM7", "USB 串行设备")
            )

    def test_ignores_unrelated_ports(self):
        ports = FakeListPorts([PortInfo("COM1", "ACPI\\PNP0501", "通信端口 (COM1)")])
        with mock.patch.object(driver, "_read_serialcomm", return_value={}):
            self.assertEqual(driver.detect_serial_port(list_ports=ports), ("", ""))

    def test_serialcomm_fallback(self):
        ports = FakeListPorts([])
        serialcomm = {
            "\\Device\\Serial0": "COM1",
            "\\Device\\QCUSB0000": "COM9",
        }
        with mock.patch.object(driver, "_read_serialcomm", return_value=serialcomm):
            self.assertEqual(driver.detect_serial_port(list_ports=ports), ("COM9", ""))


class _DriverFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.resources = self.root / "resources"
        self.state_dir = self.root / "state"
        (self.resources / "驱动" / "YUGE_driver").mkdir(parents=True)
        (self.resources / "install_driver.ps1").write_bytes(FAKE_SCRIPT)
        for name, data in FAKE_PAYLOAD.items():
            (self.resources / "驱动" / "YUGE_driver" / name).write_bytes(data)
        for rel, data in EXTRA_PAYLOAD.items():
            path = self.resources / "驱动" / "YUGE_driver" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.script_sha = hashlib.sha256(FAKE_SCRIPT).hexdigest()
        self.manifest = {
            name: hashlib.sha256(data).hexdigest()
            for name, data in FAKE_PAYLOAD.items()
        }
        self.clock = FakeClock()
        self.elevate_calls = []
        self.elevate_error = None

        def fake_elevate(program, args):
            self.elevate_calls.append((program, list(args)))
            if self.elevate_error is not None:
                raise self.elevate_error

        self.fake_elevate = fake_elevate
        for patcher in (
            mock.patch.object(driver, "INSTALL_DRIVER_PS1_SHA256", self.script_sha),
            mock.patch.object(driver, "INF_MANIFEST", self.manifest),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def make_manager(self, *, platform="win32", port=("", ""), registered=""):
        self.port_value = port
        self.registered_value = registered
        return DriverManager(
            self.resources,
            platform=platform,
            state_dir=self.state_dir,
            port_probe=lambda: self.port_value,
            registry_probe=lambda: self.registered_value,
            elevate=self.fake_elevate,
            clock=self.clock,
        )

    def write_install_result(self, code, text=None):
        args = self.elevate_calls[-1][1]
        result_path = Path(args[args.index("-ResultFile") + 1])
        body = text if text is not None else "RESULT=%s\r\nLOG=log.txt\r\n" % code
        result_path.write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))
        return result_path


class DriverStatusTest(_DriverFixture):
    def test_unsupported_platform(self):
        manager = self.make_manager(platform="linux")
        status = manager.status()
        self.assertEqual(status["status"], "unsupported")
        self.assertFalse(status["installed"])
        self.assertFalse(status["can_install"])
        self.assertIn("Windows", status["message"])

    def test_missing_driver(self):
        manager = self.make_manager()
        status = manager.status()
        self.assertEqual(status["status"], "missing")
        self.assertFalse(status["installed"])
        self.assertTrue(status["can_install"])
        self.assertEqual(status["port"], "")
        self.assertEqual(status["result"], "")
        self.assertIn("未检测到设备驱动", status["message"])

    def test_ready_when_serial_port_present(self):
        manager = self.make_manager(port=("COM5", "YUGA HS-USB AT"))
        status = manager.status()
        self.assertEqual(status["status"], "ready")
        self.assertTrue(status["installed"])
        self.assertEqual(status["port"], "COM5")
        self.assertEqual(status["port_desc"], "YUGA HS-USB AT")
        self.assertIn("COM5", status["message"])

    def test_installed_when_driver_registered_without_port(self):
        manager = self.make_manager(registered="YUGA HS-USB AT (COM)")
        status = manager.status()
        self.assertEqual(status["status"], "installed")
        self.assertTrue(status["installed"])
        self.assertEqual(status["driver_desc"], "YUGA HS-USB AT (COM)")

    def test_can_install_false_when_script_tampered(self):
        manager = self.make_manager()
        (self.resources / "install_driver.ps1").write_bytes(b"# replaced\n")
        self.assertFalse(manager.status()["can_install"])
        with self.assertRaises(DriverError) as ctx:
            manager.install()
        self.assertEqual(ctx.exception.kind, "script_hash")
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(self.elevate_calls, [])

    def test_can_install_false_when_payload_missing(self):
        manager = self.make_manager()
        (self.resources / "驱动" / "YUGE_driver" / "qcwwan.inf").unlink()
        status = manager.status()
        self.assertFalse(status["can_install"])
        self.assertIn("自动安装不可用", status["message"])
        with self.assertRaises(DriverError) as ctx:
            manager.install()
        self.assertEqual(ctx.exception.kind, "missing_driver")
        self.assertEqual(self.elevate_calls, [])

    def test_can_install_false_when_catalog_missing(self):
        manager = self.make_manager()
        (self.resources / "驱动" / "YUGE_driver" / "qcser_x64.cat").unlink()
        status = manager.status()
        self.assertFalse(status["can_install"])
        self.assertIn("自动安装不可用", status["message"])
        with self.assertRaises(DriverError) as ctx:
            manager.install()
        self.assertEqual(ctx.exception.kind, "missing_driver")
        self.assertEqual(self.elevate_calls, [])

    def test_can_install_false_when_second_catalog_missing(self):
        manager = self.make_manager()
        (self.resources / "驱动" / "YUGE_driver" / "qcwan_x64.cat").unlink()
        self.assertFalse(manager.status()["can_install"])
        with self.assertRaises(DriverError) as ctx:
            manager.install()
        self.assertEqual(ctx.exception.kind, "missing_driver")
        self.assertEqual(self.elevate_calls, [])

    def test_can_install_false_when_driver_binary_missing(self):
        manager = self.make_manager()
        (self.resources / "驱动" / "YUGE_driver" / "serial" / "amd64" / "qcusbser.sys").unlink()
        self.assertFalse(manager.status()["can_install"])
        with self.assertRaises(DriverError) as ctx:
            manager.install()
        self.assertEqual(ctx.exception.kind, "missing_driver")
        self.assertEqual(self.elevate_calls, [])

    def test_can_install_false_when_payload_hash_mismatch(self):
        manager = self.make_manager()
        (self.resources / "驱动" / "YUGE_driver" / "qcser.inf").write_bytes(b"tampered")
        self.assertFalse(manager.status()["can_install"])
        with self.assertRaises(DriverError) as ctx:
            manager.install()
        self.assertEqual(ctx.exception.kind, "driver_hash")

    def test_log_tail_is_reported(self):
        manager = self.make_manager()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "yuga_driver_install.log").write_text(
            "line1\nline2\n", encoding="utf-8"
        )
        self.assertIn("line2", manager.status()["log"])


class DriverInstallTest(_DriverFixture):
    def test_install_launches_elevated_script_and_reads_result(self):
        manager = self.make_manager()
        reply = manager.install()
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["status"], "started")
        self.assertEqual(len(self.elevate_calls), 1)
        program, args = self.elevate_calls[0]
        self.assertEqual(program, "powershell.exe")
        self.assertIn("-File", args)
        self.assertEqual(args[args.index("-File") + 1], str(self.resources / "install_driver.ps1"))
        self.assertIn("-Elevated", args)
        self.assertEqual(args[args.index("-BaseDir") + 1], str(self.resources))
        self.assertEqual(args[args.index("-ExpectedScriptSha256") + 1], self.script_sha)

        status = manager.status()
        self.assertTrue(status["installing"])
        self.assertEqual(status["result"], "")
        self.assertEqual(status["status"], "missing")

        self.write_install_result("OK")
        status = manager.status()
        self.assertFalse(status["installing"])
        self.assertEqual(status["result"], "OK")
        self.assertIn("成功", status["result_message"])
        persisted = (self.state_dir / "driver_result.txt").read_text(encoding="utf-8-sig")
        self.assertIn("RESULT=OK", persisted)

    def test_install_success_moves_status_to_ready(self):
        manager = self.make_manager()
        manager.install()
        self.write_install_result("OK")
        self.port_value = ("COM6", "YUGA HS-USB AT")
        status = manager.status()
        self.assertEqual(status["status"], "ready")
        self.assertEqual(status["port"], "COM6")
        self.assertEqual(status["result"], "OK")

    def test_install_reboot_required_result(self):
        manager = self.make_manager()
        manager.install()
        self.write_install_result("4")
        status = manager.status()
        self.assertEqual(status["result"], "REBOOT_REQUIRED")
        self.assertIn("重启", status["result_message"])

    def test_install_elevation_denied(self):
        manager = self.make_manager()
        self.elevate_error = PermissionError("已取消管理员授权")
        reply = manager.install()
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["status"], "elevation_denied")
        status = manager.status()
        self.assertFalse(status["installing"])
        self.assertEqual(status["result"], "ELEVATION_DENIED")
        self.assertIn("取消", status["message"] + status["result_message"])

    def test_install_retry_immediately_after_elevation_denied(self):
        manager = self.make_manager()
        self.elevate_error = PermissionError("已取消管理员授权")
        self.assertEqual(manager.install()["status"], "elevation_denied")
        self.elevate_error = None
        self.assertTrue(manager.install()["ok"])
        self.assertEqual(len(self.elevate_calls), 2)

    def test_install_launch_failure(self):
        manager = self.make_manager()
        self.elevate_error = RuntimeError("boom")
        with self.assertRaises(DriverError) as ctx:
            manager.install()
        self.assertEqual(ctx.exception.kind, "launch")
        self.assertEqual(ctx.exception.status_code, 500)
        self.assertFalse(manager.status()["installing"])
        # Launch failures do not arm the cooldown: an immediate retry works.
        self.elevate_error = None
        self.assertTrue(manager.install()["ok"])

    def test_install_busy_and_cooldown(self):
        manager = self.make_manager()
        manager.install()
        with self.assertRaises(DriverError) as ctx:
            manager.install()
        self.assertEqual(ctx.exception.kind, "installing")
        self.assertEqual(ctx.exception.status_code, 409)
        self.write_install_result("OK")
        self.assertFalse(manager.status()["installing"])
        with self.assertRaises(DriverError) as ctx:
            manager.install()
        self.assertEqual(ctx.exception.kind, "cooldown")
        self.assertEqual(ctx.exception.status_code, 409)
        self.clock.advance(16)
        self.assertTrue(manager.install()["ok"])
        self.assertEqual(len(self.elevate_calls), 2)

    def test_install_timeout(self):
        manager = self.make_manager()
        manager.install()
        result_path = Path(
            self.elevate_calls[-1][1][
                self.elevate_calls[-1][1].index("-ResultFile") + 1
            ]
        )
        self.clock.advance(driver.INSTALL_TIMEOUT_SECONDS + 1)
        status = manager.status()
        self.assertFalse(status["installing"])
        self.assertEqual(status["result"], "TIMEOUT")
        self.assertIn("超时", status["result_message"])
        self.assertFalse(result_path.exists())

    def test_install_result_file_removed_after_read(self):
        manager = self.make_manager()
        manager.install()
        result_path = self.write_install_result("OK")
        status = manager.status()
        self.assertEqual(status["result"], "OK")
        self.assertFalse(result_path.exists())

    def test_new_install_cleans_stale_result_files(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        stale = self.state_dir / "driver_result-deadbeef.txt"
        stale.write_text("RESULT=OK\r\n", encoding="utf-8")
        manager = self.make_manager()
        manager.install()
        self.assertFalse(stale.exists())

    def test_install_unsupported_platform(self):
        manager = self.make_manager(platform="linux")
        with self.assertRaises(DriverError) as ctx:
            manager.install()
        self.assertEqual(ctx.exception.kind, "unsupported")
        self.assertEqual(self.elevate_calls, [])

    def test_previous_result_survives_new_manager(self):
        manager = self.make_manager()
        manager.install()
        self.write_install_result("OK")
        manager.status()
        reloaded = self.make_manager()
        self.assertEqual(reloaded.status()["result"], "OK")


if __name__ == "__main__":
    unittest.main()
