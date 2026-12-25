import logging
import tempfile
import unittest
from pathlib import Path

from asr1803_diag.log import redact, setup_logging


class RedactionTest(unittest.TestCase):
    def test_masks_imei_and_iccid(self):
        s = redact("IMEI 860000000000001 ICCID 89860000000000000001")
        self.assertNotIn("860000000000001", s)
        self.assertNotIn("89860000000000000001", s)
        self.assertIn("86", s)

    def test_keeps_short_prefix_and_suffix(self):
        self.assertEqual(redact("860000000000001"), "86***********01")

    def test_masks_18_digit_iccid(self):
        self.assertEqual(redact("898600000000000001"), "89" + "*" * 14 + "01")

    def test_leaves_ordinary_text_alone(self):
        text = "信号 -67 dBm，电量 82%，端口 443。"
        self.assertEqual(redact(text), text)

    def test_does_not_mask_part_of_longer_number(self):
        self.assertEqual(redact("12345678901234567"), "12345678901234567")


class LoggingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def tearDown(self):
        logger = logging.getLogger("asr1803_diag")
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()

    def test_writes_redacted_utf8_file(self):
        path = Path(self.tmp.name) / "diag.log"
        logger = setup_logging(path)
        logger.info("IMEI 860000000000001 信号 -67 dBm")
        for handler in logger.handlers:
            handler.flush()
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("860000000000001", text)
        self.assertIn("信号 -67 dBm", text)

    def test_rotates(self):
        path = Path(self.tmp.name) / "diag.log"
        logger = setup_logging(path, max_bytes=200, backup_count=1)
        for i in range(20):
            logger.info("填充填充填充 message %d", i)
        self.assertTrue(Path(str(path) + ".1").exists())


if __name__ == "__main__":
    unittest.main()
