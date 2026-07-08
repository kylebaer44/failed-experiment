"""Unit tests for the Polymarket replay adapter (tools/replay_poly.py). Offline only."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import replay_poly as rp
import replay_slowwindow as rw


T0 = datetime(2026, 7, 8, 14, 0, 0, tzinfo=timezone.utc)


class PreRegisteredRuleTest(unittest.TestCase):
    def test_poly_config_differs_from_kalshi_only_in_fee_rate(self):
        # The pre-registration promise, enforced mechanically.
        diff = {k for k in rw.CONFIG if rp.POLY_CONFIG.get(k) != rw.CONFIG[k]}
        self.assertEqual(diff, {"fee_rate"})
        self.assertEqual(rp.POLY_CONFIG["fee_rate"], 0.03)
        self.assertEqual(set(rp.POLY_CONFIG), set(rw.CONFIG))


class NormalizeLevelsTest(unittest.TestCase):
    def test_dict_string_levels_convert(self):
        self.assertEqual(
            rp.normalize_levels([{"price": "0.55", "size": "100"},
                                 {"price": "0.60", "size": "0"},      # zero size
                                 {"price": "bad", "size": "5"},        # malformed
                                 {"size": "5"}]),                      # missing price
            [[0.55, 100.0]])

    def test_empty_and_none(self):
        self.assertEqual(rp.normalize_levels(None), [])
        self.assertEqual(rp.normalize_levels([]), [])


class MapSideTest(unittest.TestCase):
    def test_a_is_home(self):
        self.assertEqual(rp.map_side_a("Jiri Lehecka", "Alexander Zverev",
                                       "Jiri Lehecka", "Alexander Zverev"), "home")

    def test_a_is_away(self):
        self.assertEqual(rp.map_side_a("Alexander Zverev", "Jiri Lehecka",
                                       "Jiri Lehecka", "Alexander Zverev"), "away")

    def test_pair_mismatch_fails_closed(self):
        self.assertIsNone(rp.map_side_a("Jannik Sinner", "Alexander Zverev",
                                        "Jiri Lehecka", "Alexander Zverev"))

    def test_duplicate_player_fails_closed(self):
        self.assertIsNone(rp.map_side_a("Jiri Lehecka", "Jiri Lehecka",
                                        "Jiri Lehecka", "Jiri Lehecka"))


class ParseLiveKeyTest(unittest.TestCase):
    def test_valid_key(self):
        home, away, date = rp.parse_live_event_key(
            "tennis_atp:Alexander Zverev@Jiri Lehecka:2026-07-06")
        self.assertEqual((home, away, date),
                         ("Jiri Lehecka", "Alexander Zverev", "2026-07-06"))

    def test_garbage_fails_closed(self):
        self.assertIsNone(rp.parse_live_event_key("baseball_mlb:BOS@LAA"))
        self.assertIsNone(rp.parse_live_event_key("nonsense"))


class JoinToleranceTest(unittest.TestCase):
    PIN = [{"ts": T0, "key": "k", "home": "A B", "away": "C D",
            "ph_dec": 1.6, "pa_dec": 2.5, "ph": 0.61, "pa": 0.39}]

    def test_within_tolerance_joins(self):
        self.assertIsNotNone(rp.nearest(T0 + timedelta(seconds=15), self.PIN))

    def test_outside_tolerance_drops(self):
        self.assertIsNone(rp.nearest(T0 + timedelta(seconds=25), self.PIN))


class BuildTicksEndToEndTest(unittest.TestCase):
    def _pin_by_pair(self):
        ticks = [
            {"ts": T0 + timedelta(seconds=15 * i),
             "key": "tennis_atp:Casper Ruud@Holger Rune:2026-07-08",
             "home": "Holger Rune", "away": "Casper Ruud",
             "ph_dec": 1.60, "pa_dec": 2.50, "ph": 0.6098, "pa": 0.3902}
            for i in range(4)
        ]
        return {frozenset(("Holger Rune", "Casper Ruud")): ticks}

    def _poly_row(self, secs, a="Holger Rune", b="Casper Ruud"):
        return {"ts_utc": (T0 + timedelta(seconds=secs)).isoformat()
                .replace("+00:00", "Z"),
                "player_a": a, "player_b": b,
                "best_ask_a": 0.55, "best_ask_b": 0.46,
                "asks_a": [{"price": "0.55", "size": "10000"}],
                "asks_b": [{"price": "0.46", "size": "10000"}]}

    def test_join_maps_sides_and_normalizes_depth(self):
        ticks_by, cov = rp.build_ticks([self._poly_row(5)], self._pin_by_pair())
        self.assertEqual(cov["joined"], 1)
        (key, ticks), = ticks_by.items()
        t = ticks[0]
        self.assertEqual(t.ask_home, 0.55)          # player_a = Rune = home
        self.assertEqual(t.ask_away, 0.46)
        self.assertEqual(t.depth_home, [[0.55, 10000.0]])
        self.assertEqual(t.pstar_home, 0.6098)

    def test_unknown_pair_dropped(self):
        row = self._poly_row(5, a="Jannik Sinner", b="Carlos Alcaraz")
        ticks_by, cov = rp.build_ticks([row], self._pin_by_pair())
        self.assertEqual(ticks_by, {})
        self.assertEqual(cov["no_pair"], 1)

    def test_joined_ticks_flow_through_shared_machinery(self):
        rows = [self._poly_row(5 + 15 * i) for i in range(3)]
        ticks_by, _ = rp.build_ticks(rows, self._pin_by_pair())
        metrics = rw.analyze(ticks_by, rp.POLY_CONFIG)
        v, reasons = rw.verdict(metrics, rp.POLY_CONFIG)
        self.assertEqual(v, "INSUFFICIENT DATA")    # 1 match < 8
        self.assertEqual(metrics["matches"], 1)
        # home side is ~5c under fair with deep book: event fires under the
        # cheaper Polymarket fee too
        self.assertGreaterEqual(metrics["deviation_events"], 1)


if __name__ == "__main__":
    unittest.main()
