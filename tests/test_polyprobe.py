"""Unit tests for the Polymarket shadow probe's pure functions. Offline only."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import polyprobe as P


class ParseMatchTitleTest(unittest.TestCase):
    def test_atp_singles_parses(self):
        self.assertEqual(
            P.parse_match_title("Wimbledon ATP: Flavio Cobolli vs Arthur Fery"),
            ("tennis_atp", "Flavio Cobolli", "Arthur Fery"))

    def test_wta_singles_parses(self):
        self.assertEqual(
            P.parse_match_title("Wimbledon WTA: Linda Noskova vs Elise Mertens"),
            ("tennis_wta", "Linda Noskova", "Elise Mertens"))

    def test_noise_tiers_rejected(self):
        for title in (
            "Wimbledon Juniors, Boys: Ryo Tabata vs Nicolas Baena",
            "Wimbledon ATP (Doubles): Arevalo/Pavic vs Cash/Glasspool",
            "ITF Luan: Yuhan Liu vs Ma Ruoxi",
            "Geneva Open: Cameron Norrie vs Mariano Navone",  # no tour marker: fail closed
            "Wimbledon ATP: Completed Match: Flavio Cobolli vs Arthur Fery",
        ):
            self.assertIsNone(P.parse_match_title(title), title)

    def test_empty_and_none(self):
        self.assertIsNone(P.parse_match_title(None))
        self.assertIsNone(P.parse_match_title(""))


class LockGuardTest(unittest.TestCase):
    def test_second_acquire_refused_then_released(self):
        import tempfile, os
        path = os.path.join(tempfile.mkdtemp(), "poly_probe.lock")
        first = P.acquire_lock(path)
        self.assertIsNotNone(first)
        self.assertIsNone(P.acquire_lock(path))   # dual-writer guard holds
        first.close()                              # release (as on process exit)
        second = P.acquire_lock(path)
        self.assertIsNotNone(second)
        second.close()


class AnyTitleTest(unittest.TestCase):
    def test_tour_stop_title_parses(self):
        self.assertEqual(
            P.parse_any_match_title("Geneva Open: Cameron Norrie vs Mariano Navone"),
            ("Cameron Norrie", "Mariano Navone"))

    def test_noise_and_derivatives_rejected(self):
        for title in (
            "ITF Luan: Yuhan Liu vs Ma Ruoxi",                     # deny tier
            "Cervia (Doubles): Duncan/Ribero vs Bianchi/Sheehy",   # deny tier
            "Wimbledon Juniors, Boys: Ryo Tabata vs Nicolas Baena",
            "Roland Garros, Qualification WTA: Sinja Kraus vs Noma Noha Akugue",
            "Wimbledon ATP: Completed Match: Flavio Cobolli vs Arthur Fery",  # 2nd colon
        ):
            self.assertIsNone(P.parse_any_match_title(title), title)


class QualifyTitleTest(unittest.TestCase):
    PAIRS = {frozenset(("Cameron Norrie", "Mariano Navone")): "tennis_atp"}

    def test_path_a_wimbledon_needs_no_pairs(self):
        self.assertEqual(
            P.qualify_title("Wimbledon ATP: Flavio Cobolli vs Arthur Fery", None),
            ("tennis_atp", "Flavio Cobolli", "Arthur Fery"))

    def test_path_b_tour_stop_with_live_pair_accepted(self):
        self.assertEqual(
            P.qualify_title("Geneva Open: Cameron Norrie vs Mariano Navone", self.PAIRS),
            ("tennis_atp", "Cameron Norrie", "Mariano Navone"))

    def test_path_b_unknown_pair_rejected(self):
        self.assertIsNone(
            P.qualify_title("Geneva Open: Jannik Sinner vs Carlos Alcaraz", self.PAIRS))

    def test_path_b_disabled_without_live_pairs(self):
        self.assertIsNone(
            P.qualify_title("Geneva Open: Cameron Norrie vs Mariano Navone", {}))

    def test_deny_tier_rejected_even_with_matching_pair(self):
        pairs = {frozenset(("Cameron Norrie", "Mariano Navone")): "tennis_atp"}
        self.assertIsNone(P.qualify_title(
            "Geneva Open (Doubles): Cameron Norrie vs Mariano Navone", pairs))


class RecentLivePairsTest(unittest.TestCase):
    """require_fair must exclude Kalshi-only rows (suspended-match signature)."""

    def _db(self):
        import tempfile, os, sqlite3
        path = os.path.join(tempfile.mkdtemp(), "fake_live.sqlite3")
        conn = sqlite3.connect(path)
        conn.execute("""CREATE TABLE live_obs (
            sport TEXT, event_key TEXT, ts_utc TEXT, pin_home_pstar REAL)""")
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        # suspended match: recent row, Kalshi-only (no fair)
        conn.execute("INSERT INTO live_obs VALUES ('tennis_atp', "
                     "'tennis_atp:Alexander Zverev@Jiri Lehecka:2026-07-06', ?, NULL)", (now,))
        # genuinely in-play match: recent row WITH fair
        conn.execute("INSERT INTO live_obs VALUES ('tennis_atp', "
                     "'tennis_atp:Casper Ruud@Holger Rune:2026-07-08', ?, 0.61)", (now,))
        conn.commit()
        conn.close()
        return path

    def test_require_fair_excludes_suspended(self):
        path = self._db()
        loose = P.recent_live_pairs(path, hours=1.0)
        strict = P.recent_live_pairs(path, hours=1.0, require_fair=True)
        self.assertIn(frozenset(("Jiri Lehecka", "Alexander Zverev")), loose)
        self.assertNotIn(frozenset(("Jiri Lehecka", "Alexander Zverev")), strict)
        self.assertIn(frozenset(("Holger Rune", "Casper Ruud")), strict)


class BestLevelTest(unittest.TestCase):
    BOOK = [
        {"price": "0.55", "size": "100"},
        {"price": "0.54", "size": "250"},
        {"price": "0.60", "size": "0"},      # zero size ignored
    ]

    def test_best_bid_is_max_priced_nonzero(self):
        self.assertEqual(P.best_bid(self.BOOK), 0.55)

    def test_best_ask_is_min_priced_nonzero(self):
        self.assertEqual(P.best_ask(self.BOOK), 0.54)

    def test_empty_book(self):
        self.assertIsNone(P.best_bid([]))
        self.assertIsNone(P.best_ask(None))


if __name__ == "__main__":
    unittest.main()
