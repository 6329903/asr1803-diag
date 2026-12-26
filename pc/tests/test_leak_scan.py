import subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCAN = ROOT / "scripts" / "leak_scan.py"

class LeakScanTest(unittest.TestCase):
    def run_scan(self, d):
        return subprocess.run([sys.executable, str(SCAN), str(d)],
                              capture_output=True, text=True, encoding="utf-8")

    def test_flags_brand_token(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "note.txt").write_text("chuseniao.com.cn 服务器", encoding="utf-8")
            r = self.run_scan(d)
            self.assertEqual(r.returncode, 1)
            self.assertIn("note.txt", r.stdout)

    def test_allows_contact_line(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "index.html").write_text(
                "如果有问题或者想要出色鸟设备，可以加QQ: 330326827",
                encoding="utf-8",
            )
            self.assertEqual(self.run_scan(d).returncode, 0)

    def test_flags_unlock_constant(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a.py").write_text("CSN3_ACS = '1'", encoding="utf-8")
            self.assertEqual(self.run_scan(d).returncode, 1)

    def test_allows_device_ip(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "ok.txt").write_text("http://192.168.1.1", encoding="utf-8")
            self.assertEqual(self.run_scan(d).returncode, 0)
