"""Unit tests for the Plan D Phase-0 replay tool's pure functions.

Offline synthetic data only — no DB, no network, no repo pipeline imports.
"""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import replay_slowwindow as rw


def ticks_from(rows, depth_home="auto", depth_away="auto"):
    """rows: (seconds_offset, pin_home_dec, pin_away_dec, pstar_h, pstar_a, ask_h, ask_a).

    Unless overridden, every tick carries an amply deep book at its own ask
    (10,000 contracts) so pre-R3 test scenarios keep their semantics; R3
    tests pass explicit thin depth or None (= absent, fail closed)."""
    t0 = datetime(2026, 7, 6, 20, 0, 0, tzinfo=timezone.utc)
    return [
        rw.Tick(t0 + timedelta(seconds=s), phd, pad, ph, pa, ah, aa,
                [[ah, 10000]] if depth_home == "auto" else depth_home,
                [[aa, 10000]] if depth_away == "auto" else depth_away)
        for s, phd, pad, ph, pa, ah, aa in rows
    ]


# A frozen baseline: Pinnacle 1.60/2.50 -> multiplicative fair 0.6098/0.3902.
FROZEN = (1.60, 2.50)
PH, PA = 0.6098, 0.3902


class TakerFeeTest(unittest.TestCase):
    def test_matches_hedge_formula_at_even_money(self):
        self.assertAlmostEqual(rw.taker_fee(0.5), 0.0175)

    def test_small_at_extremes(self):
        self.assertAlmostEqual(rw.taker_fee(0.9), 0.0063)


class FrozenWindowTest(unittest.TestCase):
    def test_first_tick_never_frozen(self):
        ticks = ticks_from([(0, *FROZEN, PH, PA, 0.60, 0.40)])
        self.assertFalse(rw.is_frozen(ticks, 0))

    def test_unchanged_decimals_frozen(self):
        ticks = ticks_from([
            (0, *FROZEN, PH, PA, 0.60, 0.40),
            (15, *FROZEN, PH, PA, 0.60, 0.40),
        ])
        self.assertTrue(rw.is_frozen(ticks, 1))

    def test_changed_decimals_not_frozen(self):
        ticks = ticks_from([
            (0, *FROZEN, PH, PA, 0.60, 0.40),
            (15, 1.65, 2.40, 0.5926, 0.4074, 0.60, 0.40),
        ])
        self.assertFalse(rw.is_frozen(ticks, 1))

    def test_large_time_gap_not_frozen(self):
        ticks = ticks_from([
            (0, *FROZEN, PH, PA, 0.60, 0.40),
            (120, *FROZEN, PH, PA, 0.60, 0.40),
        ])
        self.assertFalse(rw.is_frozen(ticks, 1))


class EventDetectionTest(unittest.TestCase):
    def test_run_of_deviation_ticks_is_one_event(self):
        # home ask 0.55 vs fair 0.6098: net edge ~ 0.0425 >= floor.
        cheap = (PH, PA, 0.55, 0.46)
        fair = (PH, PA, 0.61, 0.40)
        ticks = ticks_from([
            (0, *FROZEN, *fair),
            (15, *FROZEN, *cheap),   # frozen start
            (30, *FROZEN, *cheap),
            (45, *FROZEN, *cheap),
            (60, *FROZEN, *fair),
        ])
        events = rw.find_events("k", ticks)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].run_ticks, 3)
        self.assertEqual(events[0].side, "home")

    def test_event_must_start_in_frozen_window(self):
        moved = (1.70, 2.30, 0.5750, 0.4250, 0.50, 0.46)
        ticks = ticks_from([
            (0, *FROZEN, PH, PA, 0.61, 0.40),
            (15, *moved),            # deviation but Pinnacle just moved
        ])
        self.assertEqual(rw.find_events("k", ticks), [])


class ClassifyTest(unittest.TestCase):
    def _base(self, later_rows):
        rows = [
            (0, *FROZEN, PH, PA, 0.61, 0.40),
            (15, *FROZEN, PH, PA, 0.55, 0.46),  # event start, gap0 ~ 0.0598
        ] + later_rows
        return ticks_from(rows)

    def test_reversion_when_ask_rises_and_pin_holds(self):
        ticks = self._base([(30, *FROZEN, PH, PA, 0.59, 0.42)])  # gap ~0.02 < 50% of 0.0598
        self.assertEqual(rw.classify(ticks, 1, "home"), "REVERSION")

    def test_kalshi_led_when_pinnacle_comes_to_kalshi(self):
        # Pinnacle fair drops to ~0.556: gap closes because pin moved toward ask.
        ticks = self._base([(30, 1.80, 2.16, 0.5455, 0.4545, 0.55, 0.46)])
        self.assertEqual(rw.classify(ticks, 1, "home"), "KALSHI_LED")

    def test_unresolved_when_gap_persists(self):
        ticks = self._base([
            (30 + 15 * i, *FROZEN, PH, PA, 0.55, 0.46) for i in range(8)
        ])
        self.assertEqual(rw.classify(ticks, 1, "home"), "UNRESOLVED")


class PowerDevigTest(unittest.TestCase):
    def test_powered_probabilities_sum_to_one(self):
        ph, pa = rw.power_devig(1.60, 2.50)
        self.assertAlmostEqual(ph + pa, 1.0, places=6)

    def test_corrects_longshot_relative_to_multiplicative(self):
        # multiplicative fair for (1.60, 2.50) is 0.6098/0.3902; power must
        # give the longshot LESS and the favorite MORE.
        ph, pa = rw.power_devig(1.60, 2.50)
        self.assertGreater(ph, 0.6098)
        self.assertLess(pa, 0.3902)

    def test_no_vig_book_unchanged(self):
        ph, pa = rw.power_devig(2.0, 2.0)
        self.assertAlmostEqual(ph, 0.5, places=6)
        self.assertAlmostEqual(pa, 0.5, places=6)


class DedupTest(unittest.TestCase):
    def test_collapses_near_duplicate_ticks(self):
        ticks = ticks_from([
            (0, *FROZEN, PH, PA, 0.60, 0.40),
            (0.5, *FROZEN, PH, PA, 0.60, 0.40),   # dual-writer artifact
            (15, *FROZEN, PH, PA, 0.60, 0.40),
            (15.6, *FROZEN, PH, PA, 0.60, 0.40),  # dual-writer artifact
            (30, *FROZEN, PH, PA, 0.60, 0.40),
        ])
        kept, dropped = rw.dedup_ticks(ticks, 5.0)
        self.assertEqual(len(kept), 3)
        self.assertEqual(dropped, 2)

    def test_normal_cadence_untouched(self):
        ticks = ticks_from([
            (i * 15, *FROZEN, PH, PA, 0.60, 0.40) for i in range(4)
        ])
        kept, dropped = rw.dedup_ticks(ticks, 5.0)
        self.assertEqual(len(kept), 4)
        self.assertEqual(dropped, 0)


class EventFlagsTest(unittest.TestCase):
    def test_balanced_and_power_survival_flags(self):
        # Balanced game (fair .61/.39, longshot inside 0.35-0.65 band) with a
        # deep discount: survives power de-vig too.
        ticks = ticks_from([
            (0, *FROZEN, PH, PA, 0.61, 0.40),
            (15, *FROZEN, PH, PA, 0.52, 0.49),  # home 9c under fair
        ])
        ev = rw.find_events("k", ticks)[0]
        self.assertTrue(ev.balanced)
        self.assertTrue(ev.survives_power)

    def test_longshot_artifact_edge_does_not_survive_power(self):
        # Lopsided game, decimals (1.12, 6.00), 5.95% hold: multiplicative
        # fair for the away longshot is 0.1573 but power fair is only ~0.125.
        # An ask of 0.13 clears the 1.5c floor under multiplicative
        # (net ~1.9c) yet sits BELOW power fair minus fee — the exact
        # longshot-artifact signature Phase 0 flagged.
        ticks = ticks_from([
            (0, 1.12, 6.00, 0.8427, 0.1573, 0.90, 0.13),
            (15, 1.12, 6.00, 0.8427, 0.1573, 0.90, 0.13),
        ])
        events = rw.find_events("k", ticks)
        self.assertEqual([e.side for e in events], ["away"])
        self.assertFalse(events[0].balanced)
        self.assertFalse(events[0].survives_power)


class MinDepthTest(unittest.TestCase):
    """R3 (pre-registered 2026-07-07): thin-top events must not qualify."""
    ROWS = [
        (0, *FROZEN, PH, PA, 0.61, 0.40),
        (15, *FROZEN, PH, PA, 0.55, 0.46),  # home 5c under fair: needs 46 contracts
        (30, *FROZEN, PH, PA, 0.55, 0.46),
    ]

    def test_deep_book_qualifies(self):
        events = rw.find_events("k", ticks_from(self.ROWS))
        self.assertEqual(len(events), 1)
        self.assertGreaterEqual(events[0].fillable0, 46)

    def test_thin_top_rejected(self):
        # only 15 contracts at the discounted level; ceil(25/0.55)=46 needed
        events = rw.find_events("k", ticks_from(self.ROWS, depth_home=[[0.55, 15]]))
        self.assertEqual([e for e in events if e.side == "home"], [])

    def test_absent_depth_fails_closed(self):
        events = rw.find_events("k", ticks_from(self.ROWS, depth_home=None))
        self.assertEqual([e for e in events if e.side == "home"], [])


class VerdictTest(unittest.TestCase):
    def _metrics(self, power_survival=0.8, match_reversion=None, **kw):
        m = {
            "matches": 10, "joint_usable_ticks": 3000,
            "deviation_events": 20, "events_per_match": 2.0,
            "reversion_rate": 0.7, "kalshi_led_fraction": 0.1,
            "match_reversion": match_reversion if match_reversion is not None else {
                "m1": {"events": 5, "reversion": 0.8},
                "m2": {"events": 4, "reversion": 0.75},
            },
            "diagnostics": {"power_devig_survival": {"fraction": power_survival}},
        }
        m.update(kw)
        return m

    def test_insufficient_on_too_few_matches(self):
        v, _ = rw.verdict(self._metrics(matches=1, joint_usable_ticks=622))
        self.assertEqual(v, "INSUFFICIENT DATA")

    def test_pass_when_all_bars_clear(self):
        v, _ = rw.verdict(self._metrics())
        self.assertEqual(v, "PASS")

    def test_fail_on_low_reversion(self):
        v, _ = rw.verdict(self._metrics(reversion_rate=0.4))
        self.assertEqual(v, "FAIL")

    def test_fail_on_high_kalshi_led(self):
        v, _ = rw.verdict(self._metrics(kalshi_led_fraction=0.3))
        self.assertEqual(v, "FAIL")

    def test_fail_on_low_power_devig_survival(self):
        # Amendment B (binding): an edge that vanishes under power de-vig
        # is a method artifact, not a PASS.
        v, reasons = rw.verdict(self._metrics(power_survival=0.4))
        self.assertEqual(v, "FAIL")
        self.assertTrue(any("power-devig" in r for r in reasons))

    def test_r2_consistency_pass(self):
        v, reasons = rw.verdict(self._metrics(match_reversion={
            "m1": {"events": 6, "reversion": 0.83},
            "m2": {"events": 3, "reversion": 0.67},
            "m3": {"events": 2, "reversion": 0.0},   # under min events: ignored
        }))
        self.assertEqual(v, "PASS")
        self.assertTrue(any("match-consistency" in r and "OK" in r for r in reasons))

    def test_r2_consistency_fail_on_hot_match(self):
        # pooled rate can look fine while one hot match carries it
        v, reasons = rw.verdict(self._metrics(match_reversion={
            "hot": {"events": 13, "reversion": 0.85},
            "m2": {"events": 4, "reversion": 0.25},
            "m3": {"events": 3, "reversion": 0.33},
        }))
        self.assertEqual(v, "FAIL")
        self.assertTrue(any("match-consistency" in r and "MISS" in r for r in reasons))

    def test_r2_vacuous_when_no_match_has_enough_events(self):
        v, reasons = rw.verdict(self._metrics(match_reversion={
            "m1": {"events": 2, "reversion": 1.0},
            "m2": {"events": 1, "reversion": 0.0},
        }))
        self.assertEqual(v, "PASS")
        self.assertTrue(any("vacuous" in r for r in reasons))

    def test_diagnostics_do_not_change_verdict(self):
        # Non-binding blocks (round_trip, soft_reversion, strata) must never
        # affect the verdict; only power_devig_survival inside diagnostics is
        # a bar input.
        base = self._metrics()
        with_diag = self._metrics()
        with_diag["diagnostics"] = {
            **with_diag["diagnostics"],
            "round_trip": {"closed_events": 11, "scalp_mean": -0.0106,
                           "scalp_positive": 2, "hold_ev_mean": 0.0309},
            "soft_reversion": {"reversions": 10, "soft": 9, "fraction": 0.9},
            "strata": {"balanced": {"events": 0}, "lopsided": {"events": 13}},
        }
        self.assertEqual(rw.verdict(base), rw.verdict(with_diag))


if __name__ == "__main__":
    unittest.main()
