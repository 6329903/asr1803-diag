import unittest
from asr1803_diag.pcc import parse_cgact, parse_cgeqosrdp, parse_cgeqos, tier

class PccParseTest(unittest.TestCase):
    def test_four_segment(self):
        d = parse_cgeqosrdp("+CGEQOSRDP: 2,9,20000,20000\r\nOK\r\n")
        self.assertEqual((d["cid"], d["qci"], d["dl_kbps"], d["ul_kbps"]), (2, 9, 20000, 20000))
        self.assertFalse(d["layout_unverified"])
        self.assertEqual(d["raw"], "+CGEQOSRDP: 2,9,20000,20000")

    def test_qci_zero_is_valid(self):
        self.assertEqual(parse_cgeqosrdp("+CGEQOSRDP: 1,0,1000,1000\r\n")["qci"], 0)

    def test_six_or_eight_marked_unverified(self):
        six = parse_cgeqosrdp("+CGEQOSRDP: 1,9,0,0,20000,20000\r\n")
        eight = parse_cgeqosrdp("+CGEQOSRDP: 1,9,0,0,0,0,20000,20000\r\n")
        self.assertTrue(six["layout_unverified"])
        self.assertTrue(eight["layout_unverified"])
        self.assertEqual((six["dl_kbps"], six["ul_kbps"]), (20000, 20000))
        self.assertEqual((eight["dl_kbps"], eight["ul_kbps"]), (20000, 20000))

    def test_short_reply_is_none(self):
        self.assertIsNone(parse_cgeqosrdp("+CGEQOSRDP: 2,9\r\n"))
        self.assertIsNone(parse_cgeqosrdp("OK\r\n"))

    def test_requested_qci(self):
        self.assertEqual(parse_cgeqos("+CGEQOS: 1,9\r\n"), 9)
        self.assertEqual(parse_cgeqos("+CGEQOS: 1,0\r\n"), 0)
        self.assertIsNone(parse_cgeqos("+CGEQOS: 1\r\n"))
        self.assertIsNone(parse_cgeqos("OK\r\n"))

    def test_activated_cid_fallback(self):
        text = "+CGACT: 1,1\r\n+CGACT: 3,1\r\n+CGACT: 4,0\r\nOK\r\n"
        self.assertEqual(parse_cgact(text), 3)
        self.assertIsNone(parse_cgact("+CGACT: 1,1\r\n+CGACT: 6,1\r\n"))
        self.assertIsNone(parse_cgact("+CGACT: 2,0\r\n+CGACT: 5,0\r\n"))
        self.assertIsNone(parse_cgact("OK\r\n"))

    def test_tier(self):
        self.assertEqual(tier(20000, 20000), "20M 档")
        self.assertEqual(tier(100000, 0), "100M 档")
        self.assertEqual(tier(0, 0), "未限速/未知")

    def test_tier_small_values_keep_two_decimals(self):
        self.assertEqual(tier(25500, 1000), "25.5M 档")
        self.assertEqual(tier(12340, 0), "12.34M 档")
        self.assertEqual(tier(150000, 0), "150M 档")
        self.assertEqual(tier(-1, -1), "未限速/未知")

if __name__ == "__main__":
    unittest.main()
