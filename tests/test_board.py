"""Unit tests for board.py's per-source status line (audit L5)."""
import unittest

from board import source_status_line


ALL_OK = "localodds draftkings=disabled(0) fanduel=ok(69) hardrockbet=ok(42) pinnacle=ok(43)"
HR_DOWN = "localodds draftkings=disabled(0) fanduel=ok(69) hardrockbet=failed(0) pinnacle=ok(43)"
HR_EXPIRED = "localodds fanduel=ok(69) hardrockbet=expired(42)@1500s pinnacle=ok(43)"


class SourceStatusLineTest(unittest.TestCase):
    def test_all_ok_no_flag(self):
        line = source_status_line(ALL_OK)
        self.assertTrue(line.startswith("Sources: "))
        self.assertNotIn("NOT OK", line)
        self.assertIn("hardrockbet=ok(42)", line)

    def test_failed_source_is_flagged_by_name(self):
        line = source_status_line(HR_DOWN)
        self.assertIn("!! hardrockbet NOT OK", line)

    def test_expired_cache_is_flagged(self):
        line = source_status_line(HR_EXPIRED)
        self.assertIn("hardrockbet", line.split("[!!")[-1])

    def test_disabled_is_not_flagged(self):
        self.assertNotIn("draftkings", (source_status_line(ALL_OK).split("[!!") + [""])[1])

    def test_legacy_or_missing_message_returns_none(self):
        self.assertIsNone(source_status_line(None))
        self.assertIsNone(source_status_line("scores fetched for result grading"))


if __name__ == "__main__":
    unittest.main()
