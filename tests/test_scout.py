"""Unit tests for the Market Scout census. Offline only — sweeps use fake
sessions; report tests run against a throwaway sqlite file."""
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import scout


NOW = datetime(2026, 7, 8, 0, 0, 0, tzinfo=timezone.utc)


class PolyCategoryTest(unittest.TestCase):
    def test_recognized_tag_wins(self):
        tags = [{"slug": "hide-from-new"}, {"slug": "weather"}, {"slug": "nyc"}]
        self.assertEqual(scout.poly_category(tags), "weather")

    def test_falls_back_to_first_tag_then_other(self):
        self.assertEqual(scout.poly_category([{"slug": "olive-oil"}]), "olive-oil")
        self.assertEqual(scout.poly_category([]), "other")
        self.assertEqual(scout.poly_category(None), "other")


class FlagCategoryTest(unittest.TestCase):
    """Audit KNOWN-2: pandemic markets tagged 'weather' must be flagged."""

    def test_hantavirus_in_weather_is_flagged(self):
        self.assertEqual(
            scout.flag_category("weather", "Hantavirus pandemic in 2026?"),
            "weather [flagged-offtopic]")

    def test_real_weather_title_passes(self):
        self.assertEqual(
            scout.flag_category("weather",
                                "Will the highest temperature in Seoul be 26C?"),
            "weather")

    def test_deny_terms_are_per_category(self):
        # no deny list for crypto: an 'Ebola' crypto market stays put
        self.assertEqual(scout.flag_category("crypto", "Ebola coin to $1?"), "crypto")

    def test_idempotent_and_none_safe(self):
        flagged = scout.flag_category("weather", "Ebola pandemic in 2026?")
        self.assertEqual(scout.flag_category(flagged, "Ebola pandemic in 2026?"), flagged)
        self.assertEqual(scout.flag_category(None, None), "uncategorized")


class KalshiRowTest(unittest.TestCase):
    BASE = {
        "ticker": "KXTEST-26-T1", "event_ticker": "KXTEST-26",
        "yes_bid_dollars": "0.40", "yes_ask_dollars": "0.43",
        "yes_bid_size_fp": "100", "yes_ask_size_fp": "50",
        "volume_24h_fp": "1234.5", "open_interest_fp": "999",
        "updated_time": "2026-07-07T23:30:00Z", "title": "t",
        "rules_primary": "resolves per index X",
    }

    def test_normalizes_quotes_touch_and_age(self):
        row = scout.kalshi_market_row(dict(self.BASE), {"KXTEST-26": "Crypto"}, NOW)
        self.assertEqual(row["category"], "Crypto")
        self.assertEqual(row["spread"], 0.03)
        # touch = ask*ask_size + bid*bid_size = .43*50 + .40*100 = 61.5
        self.assertAlmostEqual(row["touch_size_usd"], 61.5)
        self.assertAlmostEqual(row["updated_age_s"], 1800.0)

    def test_mve_combo_filtered(self):
        m = dict(self.BASE, mve_collection_ticker="KXMVE-XYZ")
        self.assertIsNone(scout.kalshi_market_row(m, {}, NOW))

    def test_quoteless_market_filtered(self):
        m = dict(self.BASE, yes_bid_dollars=None, yes_ask_dollars=None)
        self.assertIsNone(scout.kalshi_market_row(m, {}, NOW))

    def test_touch_is_none_when_unmeasured(self):
        # Audit L8: absent size fields used to zero-fill the touch medians.
        m = dict(self.BASE)
        del m["yes_bid_size_fp"], m["yes_ask_size_fp"]
        row = scout.kalshi_market_row(m, {}, NOW)
        self.assertIsNone(row["touch_size_usd"])

    def test_touch_measured_zero_stays_zero(self):
        m = dict(self.BASE, yes_bid_size_fp="0", yes_ask_size_fp="0")
        row = scout.kalshi_market_row(m, {}, NOW)
        self.assertEqual(row["touch_size_usd"], 0.0)


class MedianTest(unittest.TestCase):
    def test_ignores_none_and_handles_empty(self):
        self.assertEqual(scout._median([3, None, 1, 2]), 2)
        self.assertIsNone(scout._median([None, None]))

    def test_even_length_is_true_median(self):
        # Audit L8: the old upper-middle pick returned 3 here.
        self.assertEqual(scout._median([1, 2, 3, 4]), 2.5)


def _mk_row(market_id, bid, ask, spread, cat="Crypto", title="t", vol=10.0):
    return {"venue": "kalshi", "category": cat, "market_id": market_id,
            "title": title, "bid": bid, "ask": ask, "spread": spread,
            "touch_size_usd": None, "volume_24h": vol,
            "open_interest_usd": 5.0, "updated_age_s": None, "rules": ""}


class ReportTest(unittest.TestCase):
    def _db(self):
        self._tmp = tempfile.TemporaryDirectory()
        return scout.open_db(str(Path(self._tmp.name) / "s.sqlite3"))

    def tearDown(self):
        self._tmp.cleanup()

    def test_dedupe_two_sided_medians_units_and_empty_venue_note(self):
        conn = self._db()
        rows = [
            _mk_row("K1", 0.40, 0.43, 0.03),   # dup: superseded by the later K1
            _mk_row("K1", 0.40, 0.45, 0.05),   # kept (MAX id) — two-sided
            _mk_row("K2", 0.0, 0.01, 0.01),    # one-sided (Kalshi empty bid = 0)
            _mk_row("K3", 0.50, 0.52, 0.02),   # two-sided
        ]
        scout.store(conn, rows, "kalshi", 1, note="")
        scout.store(conn, [], "polymarket", 1, note="")   # zero-row sweep
        out, notes = scout.report(conn, min_markets=1)
        conn.close()

        self.assertEqual(len(out), 1)
        r = out[0]
        self.assertEqual(r["markets"], 3)                 # K1 deduped
        self.assertEqual(r["pct_two_sided"], 0.67)        # 2 of 3
        self.assertEqual(r["median_spread"], 0.035)       # over {0.05, 0.02} only
        self.assertEqual(r["volume_units"], "contracts")  # audit H3
        self.assertIsNotNone(r["median_rel_spread"])
        self.assertTrue(any("VENUE SWEEP EMPTY" in n and "polymarket" in n
                            for n in notes))

    def test_flagged_offtopic_rows_are_bucketed_separately(self):
        conn = self._db()
        rows = [
            _mk_row(f"W{i}", 0.01, 0.02, 0.01, cat="weather", title=f"Rain in city {i}?")
            for i in range(5)
        ] + [
            _mk_row("W9", 0.019, 0.020, 0.001, cat="weather",
                    title="Hantavirus pandemic in 2026?", vol=173000.0),
        ]
        scout.store(conn, rows, "kalshi", 1)
        # default min_markets=5: the 1-market flagged bucket must STILL show
        out, _notes = scout.report(conn)
        conn.close()
        cats = {r["category"]: r for r in out}
        self.assertIn("weather", cats)
        self.assertIn("weather [flagged-offtopic]", cats)
        self.assertEqual(cats["weather"]["markets"], 5)
        self.assertEqual(cats["weather [flagged-offtopic]"]["volume_24h_total"], 173000)

    def test_no_runs_note(self):
        conn = self._db()
        out, notes = scout.report(conn)
        conn.close()
        self.assertEqual(out, [])
        self.assertEqual(len([n for n in notes if "no census runs" in n]), 2)

    def test_census_truncation_note_surfaces_in_report(self):
        conn = self._db()
        scout.store(conn, [_mk_row("K1", 0.4, 0.43, 0.03)], "kalshi", 20,
                    note="TRUNCATED at page cap (floor, not full venue)")
        out, notes = scout.report(conn, min_markets=1)
        conn.close()
        self.assertEqual(len(out), 1)
        self.assertTrue(any("TRUNCATED at page cap" in n for n in notes))


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeKalshiSession:
    """Always returns a full page with a cursor -> the sweep must hit the cap
    and warn (audit finding 4: silent truncation)."""

    def __init__(self):
        self.calls = 0

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls += 1
        market = dict(KalshiRowTest.BASE, ticker=f"K{self.calls}")
        return _FakeResp({"events": [{"event_ticker": "EV", "category": "Crypto",
                                      "markets": [market]}],
                          "cursor": "MORE"})


class _FakePolySession:
    def __init__(self, pages_with_events):
        self.pages_with_events = pages_with_events
        self.calls = 0

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls += 1
        if self.calls > self.pages_with_events:
            return _FakeResp([])
        return _FakeResp([{"tags": [{"slug": "weather"}], "description": "d",
                           "markets": [{"id": f"P{self.calls}", "question": "Rain?",
                                        "bestBid": "0.4", "bestAsk": "0.42",
                                        "spread": "0.02", "volume24hr": "5",
                                        "liquidityNum": "9", "closed": False}]}])


class SweepTruncationTest(unittest.TestCase):
    def test_kalshi_cap_hit_warns_and_flags(self):
        buf = io.StringIO()
        with patch.object(scout.time, "sleep", lambda s: None), redirect_stdout(buf):
            rows, n_req, truncated = scout.sweep_kalshi(_FakeKalshiSession(),
                                                        max_event_pages=2, now=NOW)
        self.assertTrue(truncated)
        self.assertEqual(n_req, 2)
        self.assertEqual(len(rows), 2)
        self.assertIn("WARNING: kalshi census truncated", buf.getvalue())

    def test_poly_cap_swept_flags_slice(self):
        buf = io.StringIO()
        with patch.object(scout.time, "sleep", lambda s: None), redirect_stdout(buf):
            _rows, _n, truncated = scout.sweep_polymarket(_FakePolySession(99),
                                                          max_pages=2)
        self.assertTrue(truncated)
        self.assertIn("top-200-events", buf.getvalue())

    def test_poly_drained_before_cap_not_flagged(self):
        with patch.object(scout.time, "sleep", lambda s: None), \
             redirect_stdout(io.StringIO()):
            _rows, _n, truncated = scout.sweep_polymarket(_FakePolySession(1),
                                                          max_pages=2)
        self.assertFalse(truncated)


if __name__ == "__main__":
    unittest.main()
