"""Unit tests for tools/verify_tennis_comps.py (audit M7). Offline only —
both venue probes are patched at the localodds layer; no network."""
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import verify_tennis_comps as V  # noqa: E402
from localodds import SourceError  # noqa: E402


def _run_main() -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = V.main()
    return rc, buf.getvalue()


HR_OK = [{"compName": "Wimbledon Men's Singles", "eventTime": 1}]
PIN_OK = [{"name": "ATP Wimbledon", "matchupCount": 4},
          {"name": "ITF Men Cancun", "matchupCount": 9}]  # noise, classified


class HrUnreachableTest(unittest.TestCase):
    def test_hr_403_pinnacle_still_prints_and_exit_1(self):
        # The live 2026-07 situation: HR serves 403s. No traceback; the
        # Pinnacle half must still print; nonzero exit = act (retry tomorrow).
        with patch("localodds._hardrock_events",
                   side_effect=SourceError("hardrock graphql POST failed: 403 Client Error")), \
             patch("localodds._pinnacle_get", return_value=PIN_OK):
            rc, out = _run_main()
        self.assertEqual(rc, 1)
        self.assertIn("Hard Rock UNREACHABLE", out)
        self.assertIn("retry tomorrow", out)
        self.assertIn("ATP Wimbledon", out)          # Pinnacle section survived
        self.assertIn("Pinnacle sport-33 active leagues", out)
        self.assertIn("RESULT: ACT", out)

    def test_both_unreachable_exit_1_no_raise(self):
        with patch("localodds._hardrock_events", side_effect=SourceError("403")), \
             patch("localodds._pinnacle_get", side_effect=SourceError("timeout")):
            rc, out = _run_main()
        self.assertEqual(rc, 1)
        self.assertIn("Hard Rock UNREACHABLE", out)
        self.assertIn("Pinnacle UNREACHABLE", out)


class UnknownLabelTest(unittest.TestCase):
    def test_unknown_hr_comp_exits_1_with_bang_block(self):
        hr = [{"compName": "Canadian Open Men", "eventTime": 1}]  # unclassifiable
        with patch("localodds._hardrock_events", return_value=hr), \
             patch("localodds._pinnacle_get", return_value=PIN_OK):
            rc, out = _run_main()
        self.assertEqual(rc, 1)
        self.assertIn("!! UNRECOGNIZED Hard Rock comps", out)
        self.assertIn("'Canadian Open Men'", out)

    def test_unknown_pinnacle_league_exits_1_with_bang_block(self):
        # Audit M7: the Pinnacle section previously had no !! summary.
        pin = [{"name": "Premier Tennis League", "matchupCount": 3}]
        with patch("localodds._hardrock_events", return_value=HR_OK), \
             patch("localodds._pinnacle_get", return_value=pin):
            rc, out = _run_main()
        self.assertEqual(rc, 1)
        self.assertIn("!! UNRECOGNIZED Pinnacle leagues", out)
        self.assertIn("'Premier Tennis League'", out)


class CleanRunTest(unittest.TestCase):
    def test_all_classified_or_noise_exits_0(self):
        with patch("localodds._hardrock_events", return_value=HR_OK), \
             patch("localodds._pinnacle_get", return_value=PIN_OK):
            rc, out = _run_main()
        self.assertEqual(rc, 0)
        self.assertIn("no unrecognized Hard Rock comps", out)
        self.assertIn("no unrecognized Pinnacle leagues", out)
        self.assertIn("RESULT: clean", out)


if __name__ == "__main__":
    unittest.main()
