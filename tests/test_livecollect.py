from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import kalshi
import livecollect as LC
import localodds as L
import tennis as TN
from matching import load_sports


ROOT = Path(__file__).resolve().parents[1]
FX = ROOT / "fixtures" / "livecollect"
FX_LOCAL = ROOT / "fixtures" / "localodds"  # tennis fixtures are shared with the pre-game feed
MLB_TEAMS = {"baseball_mlb": load_sports(str(ROOT / "sports.json"))["baseball_mlb"]["teams"]}
ODDS_CFG = L.load_localodds_config(str(ROOT / "config.json"))
LIVE_CFG = LC.load_live_config(str(ROOT / "livecollect_config.json"))


def _read(name: str) -> str:
    return (FX / name).read_text(encoding="utf-8")


def _read_local(name: str) -> str:
    return (FX_LOCAL / name).read_text(encoding="utf-8")


class _Resp:
    def __init__(self, text: str, status: int = 200):
        self.text = text
        self.status_code = status
        self.headers: dict[str, str] = {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise Exception(f"HTTP {self.status_code}")


class _HardRockSession:
    def get(self, url, **kwargs):
        return _Resp(_read("hardrock_rootladder.json"))

    def post(self, url, **kwargs):
        return _Resp(_read("hardrock_mlb_inplay.json"))


class _PinnacleSession:
    def get(self, url, **kwargs):
        if "matchups" in url:
            return _Resp(_read("pinnacle_mlb_inplay_matchups.json"))
        return _Resp(_read("pinnacle_mlb_inplay_markets.json"))


class _RawKalshiSession:
    """Returns the recorded raw order-book payload for any market."""

    def __init__(self, payload: dict):
        self.payload = payload

    def get(self, url, params=None, timeout=None):
        return _Resp(json.dumps(self.payload))


# ---------------------------------------------------------------------------
class HardRockLiveReaderTests(unittest.TestCase):
    def test_keeps_inplay_open_records_suspended_and_dedups(self):
        games = LC.read_hardrock_live(
            _HardRockSession(), ["baseball_mlb"], LIVE_CFG, ODDS_CFG, MLB_TEAMS)
        # 2 distinct games from 4 events (Dodgers/Padres main+alt, Angels/RedSox main+alt)
        self.assertEqual(len(games), 2)
        dodgers = games["baseball_mlb:SD@LAD:2026-07-05"]
        self.assertEqual(dodgers.hr_state, "OPEN")
        self.assertGreater(dodgers.hr_home_dec, 1.0)
        self.assertGreater(dodgers.hr_away_dec, 1.0)
        angels = games["baseball_mlb:BOS@LAA:2026-07-05"]
        self.assertEqual(angels.hr_state, "SUSPENDED")  # inplay but ML suspended
        self.assertIsNone(angels.hr_home_dec)


class PinnacleLiveReaderTests(unittest.TestCase):
    def test_reads_islive_child_and_computes_devig_hold(self):
        games = LC.read_pinnacle_live(
            _PinnacleSession(), ["baseball_mlb"], LIVE_CFG, ODDS_CFG, MLB_TEAMS)
        self.assertEqual(len(games), 2)
        g = games["baseball_mlb:SD@LAD:2026-07-05"]
        self.assertEqual(g.pin_state, "OPEN")
        # de-vig fair sums to 1 and hold is a small positive overround
        self.assertAlmostEqual(g.pin_home_pstar + g.pin_away_pstar, 1.0, places=6)
        self.assertGreater(g.pin_hold, 0.0)
        self.assertLess(g.pin_hold, 0.2)
        # hold == sum(1/dec) - 1
        self.assertAlmostEqual(
            g.pin_hold, 1.0 / g.pin_home_dec + 1.0 / g.pin_away_dec - 1.0, places=6)


class _TennisHardRockSession:
    """Replays the real HR TENNIS response recorded 2026-07-06 (Wimbledon
    week: 2 in-play ATP singles among pre-game singles, doubles, outrights,
    and ITF/UTR/125 noise)."""

    def get(self, url, **kwargs):
        return _Resp(_read("hardrock_rootladder.json"))

    def post(self, url, **kwargs):
        return _Resp(_read_local("hardrock_tennis_events.json"))


class _TennisPinnacleSession:
    """Replays the real Pinnacle sport-33 snapshot (same capture): the 2
    in-play matches are CHILD matchups (parentId set) with units='Sets'."""

    def get(self, url, **kwargs):
        assert "/sports/33/" in url, f"tennis must use the sport-level endpoint, got {url}"
        if "matchups" in url:
            return _Resp(_read_local("pinnacle_tennis_matchups.json"))
        return _Resp(_read_local("pinnacle_tennis_markets.json"))


class _TennisKalshiSession:
    """Serves the real recorded KXATPMATCH/KXWTAMATCH open markets (2026-07-06)
    and the recorded deep orderbook for any per-ticker orderbook request."""

    def get(self, url, params=None, timeout=None):
        if "/orderbook" in url:
            return _Resp(_read("kalshi_orderbook_deep.json"))
        series = (params or {}).get("series_ticker", "")
        name = {"KXATPMATCH": "kalshi_tennis_atp_open.json",
                "KXWTAMATCH": "kalshi_tennis_wta_open.json"}.get(series)
        if name is None:
            return _Resp(json.dumps({"markets": []}))
        return _Resp(json.dumps({"markets": json.loads(_read(name))}))


TENNIS_SPORTS = ["tennis_atp", "tennis_wta"]
TENNIS_TEAMS = {k: {} for k in TENNIS_SPORTS}
ATP_OPEN = json.loads((FX / "kalshi_tennis_atp_open.json").read_text(encoding="utf-8"))


class TennisKalshiMatcherTests(unittest.TestCase):
    """tennis.match_kalshi_markets is the fail-closed gate-(b) pairing: every
    ambiguity must return None (never a guess). Fixtures are the real
    KXATPMATCH open markets recorded 2026-07-06."""

    DIM, FER = "Grigor Dimitrov", "Arthur Fery"

    def _markets(self):
        return json.loads(json.dumps(ATP_OPEN))  # deep copy per test

    def test_unique_pair_resolves_with_correct_sides(self):
        got = TN.match_kalshi_markets(self.DIM, self.FER, "2026-07-06", self._markets())
        self.assertEqual(got, {
            self.DIM: ("KXATPMATCH-26JUL06DIMFER-DIM", "yes"),
            self.FER: ("KXATPMATCH-26JUL06DIMFER-FER", "yes"),
        })
        # order-independent: home/away swap returns the same mapping
        self.assertEqual(
            TN.match_kalshi_markets(self.FER, self.DIM, "2026-07-06", self._markets()), got)

    def test_hyphenated_and_folded_names_pair(self):
        got = TN.match_kalshi_markets(
            "Jannik Sinner", "Jan Lennard Struff", "2026-07-07", self._markets())
        self.assertEqual(got["Jan Lennard Struff"][0], "KXATPMATCH-26JUL07SINSTR-STR")

    def test_date_mismatch_returns_none(self):
        self.assertIsNone(
            TN.match_kalshi_markets(self.DIM, self.FER, "2026-07-07", self._markets()))

    def test_unknown_pair_returns_none(self):
        self.assertIsNone(
            TN.match_kalshi_markets("Rafael Nadal", "Roger Federer", "2026-07-06", self._markets()))

    def test_two_same_date_events_claiming_pair_return_none(self):
        markets = self._markets()
        dup = [json.loads(json.dumps(m)) for m in markets
               if m["event_ticker"] == "KXATPMATCH-26JUL06DIMFER"]
        for m in dup:
            m["event_ticker"] = "KXATPMATCH-26JUL06DIMFER2"
            m["ticker"] = m["ticker"].replace("DIMFER-", "DIMFER2-")
        self.assertIsNone(
            TN.match_kalshi_markets(self.DIM, self.FER, "2026-07-06", markets + dup))

    def test_missing_side_poisons_the_pair(self):
        markets = [m for m in self._markets()
                   if m["ticker"] != "KXATPMATCH-26JUL06DIMFER-FER"]
        self.assertIsNone(
            TN.match_kalshi_markets(self.DIM, self.FER, "2026-07-06", markets))

    def test_unresolvable_side_poisons_the_pair(self):
        markets = self._markets()
        for m in markets:
            if m["ticker"] == "KXATPMATCH-26JUL06DIMFER-FER":
                m["yes_sub_title"] = "Fery A."  # abbreviated -> resolver rejects
        self.assertIsNone(
            TN.match_kalshi_markets(self.DIM, self.FER, "2026-07-06", markets))

    def test_duplicate_yes_sub_title_within_event_returns_none(self):
        markets = self._markets()
        for m in markets:
            if m["ticker"] == "KXATPMATCH-26JUL06DIMFER-FER":
                m["yes_sub_title"] = "Grigor Dimitrov"
                m["rules_primary"] = "If Grigor Dimitrov wins the match, ..."
        self.assertIsNone(
            TN.match_kalshi_markets(self.DIM, self.FER, "2026-07-06", markets))

    def test_rules_primary_integrity_check(self):
        # a market whose rules text does not name its own yes_sub_title could
        # mean the side semantics changed -> refuse to pair
        markets = self._markets()
        for m in markets:
            if m["ticker"] == "KXATPMATCH-26JUL06DIMFER-DIM":
                m["rules_primary"] = "If Arthur Fery wins the match, resolves to Yes."
        self.assertIsNone(
            TN.match_kalshi_markets(self.DIM, self.FER, "2026-07-06", markets))

    def test_other_match_of_same_player_does_not_poison(self):
        # rain-backlog day: a clean, fully-resolved SECOND event involving
        # Dimitrov against someone else must not block the real pair
        markets = self._markets()
        extra = [json.loads(json.dumps(m)) for m in markets
                 if m["event_ticker"] == "KXATPMATCH-26JUL06DIMFER"]
        for m in extra:
            m["event_ticker"] = "KXATPMATCH-26JUL06DIMXXX"
            if m["ticker"].endswith("-FER"):
                m["ticker"] = "KXATPMATCH-26JUL06DIMXXX-XXX"
                m["yes_sub_title"] = "Xavier Xample"
                m["rules_primary"] = "If Xavier Xample wins the match, resolves to Yes."
            else:
                m["ticker"] = "KXATPMATCH-26JUL06DIMXXX-DIM"
        got = TN.match_kalshi_markets(self.DIM, self.FER, "2026-07-06", markets + extra)
        self.assertIsNotNone(got)
        self.assertEqual(got[self.DIM][0], "KXATPMATCH-26JUL06DIMFER-DIM")

    def test_degenerate_inputs_return_none(self):
        self.assertIsNone(TN.match_kalshi_markets(None, self.FER, "2026-07-06", self._markets()))
        self.assertIsNone(TN.match_kalshi_markets(self.DIM, self.DIM, "2026-07-06", self._markets()))
        self.assertIsNone(TN.match_kalshi_markets(self.DIM, self.FER, "2026-07-06", []))

    def test_malformed_event_ticker_is_skipped_not_matched(self):
        markets = self._markets()
        for m in markets:
            if m["event_ticker"] == "KXATPMATCH-26JUL06DIMFER":
                m["event_ticker"] = "KXATPMATCH-XXJUL06DIMFER"  # unparseable date
        self.assertIsNone(
            TN.match_kalshi_markets(self.DIM, self.FER, "2026-07-06", markets))


class TennisReadKalshiLiveTests(unittest.TestCase):
    """read_kalshi_live for tennis: real-series depth for a cleanly-paired
    match; ABSENT (never mispaired) when the pairing is ambiguous."""

    def _game(self):
        return LC.LiveGame(
            sport="tennis_atp", away_code="Arthur Fery", home_code="Grigor Dimitrov",
            away_name="Arthur Fery", home_name="Grigor Dimitrov",
            commence_time="2026-07-06T15:20:00Z")

    def test_paired_match_records_depth_and_sides(self):
        sports_cfg = load_sports(str(ROOT / "sports.json"))
        kal = LC.read_kalshi_live(self._game(), sports_cfg, session=_TennisKalshiSession())
        self.assertEqual(kal["kalshi_status"], "active")
        self.assertEqual(kal["kalshi_ticker_home"], "KXATPMATCH-26JUL06DIMFER-DIM")
        self.assertEqual(kal["kalshi_ticker_away"], "KXATPMATCH-26JUL06DIMFER-FER")
        for side in ("home", "away"):
            levels = json.loads(kal[f"kalshi_{side}_depth"])
            self.assertTrue(levels)
            self.assertGreater(kalshi.book_depth(levels), 0)

    def test_ambiguous_pairing_stays_absent(self):
        dup = [json.loads(json.dumps(m)) for m in ATP_OPEN
               if m["event_ticker"] == "KXATPMATCH-26JUL06DIMFER"]
        for m in dup:
            m["event_ticker"] = "KXATPMATCH-26JUL06DIMFER2"
            m["ticker"] = m["ticker"].replace("DIMFER-", "DIMFER2-")

        class _Ambiguous(_TennisKalshiSession):
            def get(self, url, params=None, timeout=None):
                if "/orderbook" in url:
                    return _Resp(_read("kalshi_orderbook_deep.json"))
                return _Resp(json.dumps({"markets": ATP_OPEN + dup}))

        sports_cfg = load_sports(str(ROOT / "sports.json"))
        kal = LC.read_kalshi_live(self._game(), sports_cfg, session=_Ambiguous())
        self.assertEqual(kal["kalshi_status"], "absent")
        self.assertIsNone(kal["kalshi_ticker_home"])
        self.assertIsNone(kal["kalshi_home_depth"])

    def test_tennis_reads_series_actual_not_sentinel(self):
        # the request must carry the REAL series; the sentinel would return 0
        seen: list[str] = []

        class _Spy(_TennisKalshiSession):
            def get(self, url, params=None, timeout=None):
                if params and "series_ticker" in params:
                    seen.append(params["series_ticker"])
                return super().get(url, params=params, timeout=timeout)

        sports_cfg = load_sports(str(ROOT / "sports.json"))
        LC.read_kalshi_live(self._game(), sports_cfg, session=_Spy())
        self.assertEqual(seen, ["KXATPMATCH"])
        # and the shared sentinel is still what the lock pipeline sees
        self.assertEqual(sports_cfg["tennis_atp"]["kalshi_series"],
                         "KXATPMATCH_UNVERIFIED_DO_NOT_PAIR")


class TennisLiveReaderTests(unittest.TestCase):
    """Live referee join for tennis: both venues' in-play readers must emit the
    SAME event_key (players + Eastern date) so collect_once can merge them."""

    HR_KEYS = {
        "tennis_atp:Arthur Fery@Grigor Dimitrov:2026-07-06",
        "tennis_atp:Alexander Bublik@Taylor Fritz:2026-07-06",
    }

    def test_hardrock_keeps_only_inplay_main_singles(self):
        games = LC.read_hardrock_live(
            _TennisHardRockSession(), TENNIS_SPORTS, LIVE_CFG, ODDS_CFG, TENNIS_TEAMS)
        self.assertEqual(set(games), self.HR_KEYS)
        for g in games.values():
            self.assertEqual(g.hr_state, "OPEN")
            self.assertGreater(g.hr_home_dec, 1.0)
            self.assertGreater(g.hr_away_dec, 1.0)

    def test_pinnacle_reads_islive_sets_children_with_devig(self):
        games = LC.read_pinnacle_live(
            _TennisPinnacleSession(), TENNIS_SPORTS, LIVE_CFG, ODDS_CFG, TENNIS_TEAMS)
        # the (Games) child and every pre-game matchup are skipped
        self.assertEqual(set(games), self.HR_KEYS)
        for g in games.values():
            self.assertEqual(g.pin_state, "OPEN")
            self.assertAlmostEqual(g.pin_home_pstar + g.pin_away_pstar, 1.0, places=6)
            self.assertGreater(g.pin_hold, 0.0)
            self.assertLess(g.pin_hold, 0.2)

    def test_collect_once_merges_tennis_venues_kalshi_absent_when_no_markets(self):
        class _Kal:
            def get(self, url, params=None, timeout=None):
                return _Resp(json.dumps({"markets": []}))

        cfg = dict(LIVE_CFG, sports=TENNIS_SPORTS)
        with tempfile.TemporaryDirectory() as tmp:
            conn = LC.connect_live_db(Path(tmp) / "live_probe.sqlite3")
            LC.init_live_db(conn)
            rows = LC.collect_once(
                conn, cfg, sports_path=str(ROOT / "sports.json"),
                sessions={"hardrockbet": _TennisHardRockSession(),
                          "pinnacle": _TennisPinnacleSession(), "kalshi": _Kal()},
                now_iso="2026-07-06T17:30:00.000Z")
            conn.close()
        self.assertEqual({r["event_key"] for r in rows}, self.HR_KEYS)
        for r in rows:
            self.assertEqual(r["hr_state"], "OPEN")
            self.assertEqual(r["pin_state"], "OPEN")
            self.assertIsNotNone(r["pin_home_pstar"])
            # tennis reads the REAL series (kalshi_series_actual) but the
            # session returned no open markets -> fail closed to absent
            self.assertEqual(r["kalshi_status"], "absent")

    def test_collect_once_records_tennis_kalshi_depth_when_paired(self):
        # end-to-end gate-(b) unlock: real HR + Pinnacle + KXATPMATCH fixtures
        # from the same 2026-07-06 slate -> the Dimitrov/Fery row carries the
        # correct per-side tickers and orderbook depth
        cfg = dict(LIVE_CFG, sports=TENNIS_SPORTS)
        with tempfile.TemporaryDirectory() as tmp:
            conn = LC.connect_live_db(Path(tmp) / "live_probe.sqlite3")
            LC.init_live_db(conn)
            rows = LC.collect_once(
                conn, cfg, sports_path=str(ROOT / "sports.json"),
                sessions={"hardrockbet": _TennisHardRockSession(),
                          "pinnacle": _TennisPinnacleSession(),
                          "kalshi": _TennisKalshiSession()},
                now_iso="2026-07-06T17:30:00.000Z")
            conn.close()
        by_key = {r["event_key"]: r for r in rows}
        dim = by_key["tennis_atp:Arthur Fery@Grigor Dimitrov:2026-07-06"]
        self.assertEqual(dim["kalshi_status"], "active")
        self.assertEqual(dim["kalshi_ticker_home"], "KXATPMATCH-26JUL06DIMFER-DIM")
        self.assertEqual(dim["kalshi_ticker_away"], "KXATPMATCH-26JUL06DIMFER-FER")
        for side in ("home", "away"):
            levels = json.loads(dim[f"kalshi_{side}_depth"])
            self.assertTrue(levels)
            self.assertEqual(dim[f"kalshi_{side}_ask"], levels[0][0])

    def test_ambiguous_live_pair_key_drops_all_copies(self):
        # same players, same Eastern date, DIFFERENT start times = a pair-key
        # collision that could join one venue's match to the other's different
        # match -> every copy must be dropped (fail closed)
        out: dict[str, LC.LiveGame] = {}
        poisoned: set[str] = set()
        g1 = LC.LiveGame(sport="tennis_atp", away_code="Arthur Fery", home_code="Grigor Dimitrov",
                         away_name="Arthur Fery", home_name="Grigor Dimitrov",
                         commence_time="2026-07-06T15:20:00Z")
        g2 = LC.LiveGame(sport="tennis_atp", away_code="Arthur Fery", home_code="Grigor Dimitrov",
                         away_name="Arthur Fery", home_name="Grigor Dimitrov",
                         commence_time="2026-07-06T20:00:00Z")
        self.assertTrue(LC._live_key_ok(out, poisoned, g1))
        out[g1.event_key] = g1
        self.assertFalse(LC._live_key_ok(out, poisoned, g2))
        self.assertEqual(out, {})                       # first copy evicted
        self.assertFalse(LC._live_key_ok(out, poisoned, g1))  # key stays poisoned

    def test_duplicate_live_listing_keeps_first(self):
        # HR main + alternate node: same key, same commence time -> keep first
        out: dict[str, LC.LiveGame] = {}
        poisoned: set[str] = set()
        g = LC.LiveGame(sport="tennis_atp", away_code="Arthur Fery", home_code="Grigor Dimitrov",
                        away_name="Arthur Fery", home_name="Grigor Dimitrov",
                        commence_time="2026-07-06T15:20:00Z")
        self.assertTrue(LC._live_key_ok(out, poisoned, g))
        out[g.event_key] = g
        dup = LC.LiveGame(sport="tennis_atp", away_code="Arthur Fery", home_code="Grigor Dimitrov",
                          away_name="Arthur Fery", home_name="Grigor Dimitrov",
                          commence_time="2026-07-06T15:20:00Z")
        self.assertFalse(LC._live_key_ok(out, poisoned, dup))
        self.assertIn(g.event_key, out)  # first copy kept


class KalshiOrderBookTests(unittest.TestCase):
    def test_recorded_deep_book_parses_and_has_depth(self):
        raw = json.loads(_read("kalshi_orderbook_deep.json"))
        ob = kalshi.get_orderbook("KXMLBGAME-26JUL072210COLLAD-LAD", session=_RawKalshiSession(raw))
        yes = kalshi.ask_levels(ob, "yes")
        no = kalshi.ask_levels(ob, "no")
        self.assertTrue(yes and no)
        self.assertGreater(kalshi.book_depth(yes), 1000)  # deep MLB book
        for price, contracts in yes:
            self.assertTrue(0.0 < price < 1.0)
            self.assertGreater(contracts, 0)


class IsolationTests(unittest.TestCase):
    def test_refuses_to_open_odds_sqlite3(self):
        with self.assertRaises(ValueError):
            LC.connect_live_db("odds.sqlite3")
        with self.assertRaises(ValueError):
            LC.connect_live_db(Path("some/dir/odds.sqlite3"))

    def test_store_has_no_money_pipeline_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = LC.connect_live_db(Path(tmp) / "live_probe.sqlite3")
            LC.init_live_db(conn)
            names = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                if not r[0].startswith("sqlite_")}
            conn.close()
        self.assertEqual(names, {"live_obs", "place_latency_probe", "collect_log"})
        for forbidden in ("snapshots", "signals", "fetch_log", "trades"):
            self.assertNotIn(forbidden, names)

    def test_module_never_imports_persistence_paths(self):
        import ast

        src = (ROOT / "livecollect.py").read_text(encoding="utf-8")
        # real imports via AST (docstring prose naming these modules is not an import)
        imported: set[str] = set()
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("fetcher", imported)
        self.assertNotIn("db", imported)
        # no CALLS to money-pipeline persistence functions (call syntax, not prose)
        for banned_call in ("collect_snapshot(", "fetch_once(", "fetch_with_retries(",
                            "insert_snapshot("):
            self.assertNotIn(banned_call, src,
                             f"livecollect must not call {banned_call!r}")


class CollectOnceTests(unittest.TestCase):
    def _sessions(self, kalshi_markets=None):
        class _Kal:
            def get(self, url, params=None, timeout=None):
                return _Resp(json.dumps({"markets": kalshi_markets or []}))
        return {"hardrockbet": _HardRockSession(), "pinnacle": _PinnacleSession(), "kalshi": _Kal()}

    def test_writes_wellformed_rows_merging_venues(self):
        cfg = dict(LIVE_CFG, sports=["baseball_mlb"])
        with tempfile.TemporaryDirectory() as tmp:
            conn = LC.connect_live_db(Path(tmp) / "live_probe.sqlite3")
            LC.init_live_db(conn)
            rows = LC.collect_once(conn, cfg, sports_path=str(ROOT / "sports.json"),
                                   sessions=self._sessions(), now_iso="2026-07-06T02:10:00.000Z")
            self.assertEqual(len(rows), 2)
            by_key = {r["event_key"]: r for r in rows}
            dod = by_key["baseball_mlb:SD@LAD:2026-07-05"]
            self.assertEqual(dod["hr_state"], "OPEN")
            self.assertEqual(dod["pin_state"], "OPEN")
            self.assertIsNotNone(dod["pin_home_pstar"])
            self.assertEqual(dod["kalshi_status"], "absent")  # no market in fixture
            # persisted
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM live_obs").fetchone()[0], 2)
            conn.close()


class GateComputationTests(unittest.TestCase):
    def _rows(self, dicts):
        conn = LC.connect_live_db(":memory:")
        LC.init_live_db(conn)
        LC.insert_live_obs(conn, dicts)
        return conn.execute("SELECT * FROM live_obs").fetchall(), conn

    def test_gate_a_detects_edge_moment(self):
        # HR home 2.10 vs Pinnacle fair 0.55 -> EV 0.155, net 0.145 >= 0.03
        rows, conn = self._rows([{
            "ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
            "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
            "pin_state": "OPEN", "pin_home_dec": 1.9, "pin_away_dec": 1.9,
            "pin_home_pstar": 0.55, "pin_away_pstar": 0.45, "pin_hold": 0.05,
            "kalshi_status": "active",
        }])
        res = LC.compute_gates(rows, LIVE_CFG)
        conn.close()
        self.assertEqual(res["gate_a_edge"]["edge_moments"], 1)
        self.assertEqual(res["gate_a_edge"]["verdict"], "SIGNAL_PRESENT")

    def test_gate_a_no_edge_when_hr_worse_than_fair(self):
        rows, conn = self._rows([{
            "ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
            "hr_state": "OPEN", "hr_home_dec": 1.50, "hr_away_dec": 1.50,
            "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45,
            "kalshi_status": "active",
        }])
        res = LC.compute_gates(rows, LIVE_CFG)
        conn.close()
        # both sides EV < 0 (HR prices worse than fair) -> no edge-moment
        self.assertEqual(res["gate_a_edge"]["edge_moments"], 0)

    def test_gate_b_fillable_with_real_deep_book(self):
        raw = json.loads(_read("kalshi_orderbook_deep.json"))
        ob = kalshi.get_orderbook("t", session=_RawKalshiSession(raw))
        away_depth = kalshi.ask_levels(ob, "yes")  # cheapest ~0.69
        # value side home (edge), hedge side away; fair near the book so it fills
        rows, conn = self._rows([{
            "ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
            "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.40,
            "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.70,
            "kalshi_status": "active", "kalshi_away_depth": json.dumps(away_depth),
        }])
        res = LC.compute_gates(rows, LIVE_CFG)
        conn.close()
        self.assertEqual(res["gate_b_liquidity"]["edge_moments_checked"], 1)
        self.assertEqual(res["gate_b_liquidity"]["hedge_fillable"], 1)

    def test_gate_b_sweep_min_slippage_to_fill(self):
        # value side home (edge); hedge side away, fair 0.50, only ask at 0.55
        # (5c above fair) -> taker fills only once the slippage budget hits 0.05.
        rows, conn = self._rows([{
            "ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
            "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.40,
            "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.50,
            "kalshi_status": "active", "kalshi_away_depth": json.dumps([[0.55, 100]]),
        }])
        res = LC.compute_gates(rows, LIVE_CFG)
        conn.close()
        row25 = next(g for g in res["gate_b_sweep"]["grid"] if g["stake"] == 25.0)
        self.assertEqual(row25["by_slippage"]["0.03"], 0.0)   # 0.53 < 0.55, no fill
        self.assertEqual(row25["by_slippage"]["0.05"], 1.0)   # 0.55 reached, fills
        self.assertEqual(row25["min_slippage_to_first_fill"], 0.05)

    def test_gate_b_sweep_min_is_true_min_on_unsorted_grid(self):
        # F1: min_slippage_to_first_fill must be the true minimum, not first in
        # iteration order, even if the config grid is not ascending.
        cfg = dict(LIVE_CFG); cfg["sweep_slippage_grid"] = [0.10, 0.05, 0.03]
        rows, conn = self._rows([{
            "ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
            "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.40,
            "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.50,
            "kalshi_status": "active", "kalshi_away_depth": json.dumps([[0.55, 100]]),
        }])
        res = LC.compute_gates(rows, cfg)
        conn.close()
        row25 = next(g for g in res["gate_b_sweep"]["grid"] if g["stake"] == 25.0)
        self.assertEqual(row25["min_slippage_to_first_fill"], 0.05)  # true min, not 0.10

    def test_null_hedge_depth_skipped_consistently(self):
        # F2: an edge-moment with null hedge-side depth must be skipped identically
        # by gate_b and gate_b_maker, so their checked-denominators agree.
        rows, conn = self._rows([{
            "ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
            "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.40,
            "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.50,
            "kalshi_status": "active", "kalshi_away_depth": None,  # hedge-side book null
        }])
        res = LC.compute_gates(rows, LIVE_CFG)
        conn.close()
        self.assertEqual(res["gate_b_liquidity"]["edge_moments_checked"], 0)
        self.assertEqual(res["gate_b_maker"]["edge_moments_checked"], 0)

    def test_gate_c_line_velocity_from_two_ticks(self):
        rows, conn = self._rows([
            {"ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "pin_state": "OPEN", "pin_home_pstar": 0.50, "pin_away_pstar": 0.50},
            {"ts_utc": "2026-07-06T02:10:10.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "pin_state": "OPEN", "pin_home_pstar": 0.60, "pin_away_pstar": 0.40},
        ])
        res = LC.compute_gates(rows, LIVE_CFG)
        conn.close()
        # |0.60-0.50| over 10s = 0.01/s
        self.assertEqual(res["gate_c_leg_in"]["samples"], 1)
        self.assertAlmostEqual(res["gate_c_leg_in"]["median_drift_per_s"], 0.01, places=6)

    def test_hr_stable_at_classifier(self):
        base = {"hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80}
        flat_prior = [dict(base)]
        self.assertTrue(LC._hr_stable_at(dict(base), flat_prior))          # unchanged
        self.assertFalse(LC._hr_stable_at(dict(base), []))                 # no history
        moved_prior = [{"hr_state": "OPEN", "hr_home_dec": 2.00, "hr_away_dec": 1.90}]
        self.assertFalse(LC._hr_stable_at(dict(base), moved_prior))        # price changed
        susp_prior = [{"hr_state": "SUSPENDED", "hr_home_dec": None, "hr_away_dec": None}]
        self.assertFalse(LC._hr_stable_at(dict(base), susp_prior))         # prior suspended
        susp_now = {"hr_state": "SUSPENDED", "hr_home_dec": None, "hr_away_dec": None}
        self.assertFalse(LC._hr_stable_at(susp_now, flat_prior))           # now suspended

    def test_gate_e_stable_edge_over_flat_hr(self):
        # two ticks 15s apart, identical HR price 2.10 (edge on home) -> the 2nd
        # is an edge-moment whose prior in-window HR price matches -> STABLE
        rows, conn = self._rows([
            {"ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45},
            {"ts_utc": "2026-07-06T02:10:15.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45},
        ])
        e = LC.compute_gates(rows, LIVE_CFG)["gate_e_hr_stability"]
        conn.close()
        self.assertEqual(e["edge_moments"], 2)   # both ticks clear the EV threshold
        self.assertEqual(e["stable"], 1)         # tick 2 has a matching prior; tick 1 has none
        self.assertEqual(e["moving"], 1)
        self.assertAlmostEqual(e["stable_fraction"], 0.5, places=6)
        self.assertEqual(e["per_sport"]["baseball_mlb"]["stable"], 1)

    def test_gate_e_moving_when_hr_price_changed(self):
        rows, conn = self._rows([
            {"ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.00, "hr_away_dec": 1.90,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45},
            {"ts_utc": "2026-07-06T02:10:15.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45},
        ])
        e = LC.compute_gates(rows, LIVE_CFG)["gate_e_hr_stability"]
        conn.close()
        # tick 2 is an edge-moment but its prior HR price (2.00) differs -> MOVING
        self.assertEqual(e["stable"], 0)
        self.assertEqual(e["moving"], e["edge_moments"])

    def test_gate_e_ordering_and_window_respected(self):
        # a matching prior OUTSIDE the 30s window must not count as stable
        rows, conn = self._rows([
            {"ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45},
            {"ts_utc": "2026-07-06T02:11:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45},
        ])
        e = LC.compute_gates(rows, LIVE_CFG)["gate_e_hr_stability"]  # lookback 30s
        conn.close()
        # 60s apart -> prior is outside the window -> neither counts as stable
        self.assertEqual(e["stable"], 0)

    def test_gate_e_empty_and_single_row_no_crash(self):
        rows, conn = self._rows([
            {"ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45},
        ])
        e = LC.compute_gates(rows, LIVE_CFG)["gate_e_hr_stability"]
        conn.close()
        self.assertEqual(e["stable"], 0)  # single row, no prior
        self.assertEqual(e["edge_moments"], 1)

    def test_maker_fill_when_ask_reaches_resting_in_window(self):
        # edge-moment at t0 (ask 0.60, no immediate fill); a later in-window
        # snapshot's away ask drops to 0.46 (<= fair 0.45 + offset 0.01) -> maker FILL
        rows, conn = self._rows([
            {"ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45,
             "kalshi_status": "active", "kalshi_away_depth": json.dumps([[0.60, 100]])},
            {"ts_utc": "2026-07-06T02:10:30.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "SUSPENDED", "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45,
             "kalshi_status": "active", "kalshi_away_depth": json.dumps([[0.46, 100]])},
        ])
        gb = LC.compute_gates(rows, LIVE_CFG)["gate_b_maker"]
        conn.close()
        self.assertEqual(gb["maker_fillable"], 1)
        self.assertEqual(gb["taker_fillable"], 0)  # at t0 the ask (0.60) is wide

    def test_maker_no_fill_when_ask_stays_wide(self):
        rows, conn = self._rows([
            {"ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45,
             "kalshi_status": "active", "kalshi_away_depth": json.dumps([[0.60, 100]])},
            {"ts_utc": "2026-07-06T02:10:30.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "SUSPENDED", "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45,
             "kalshi_status": "active", "kalshi_away_depth": json.dumps([[0.60, 100]])},
        ])
        gb = LC.compute_gates(rows, LIVE_CFG)["gate_b_maker"]
        conn.close()
        self.assertEqual(gb["maker_fillable"], 0)

    def test_maker_fill_window_respected(self):
        # the price only reaches resting 120s later, outside the 60s window
        rows, conn = self._rows([
            {"ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45,
             "kalshi_status": "active", "kalshi_away_depth": json.dumps([[0.60, 100]])},
            {"ts_utc": "2026-07-06T02:12:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "SUSPENDED", "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45,
             "kalshi_status": "active", "kalshi_away_depth": json.dumps([[0.46, 100]])},
        ])
        gb = LC.compute_gates(rows, LIVE_CFG)["gate_b_maker"]
        conn.close()
        self.assertEqual(gb["maker_fillable"], 0)

    def test_balance_and_hedge_side_tags(self):
        # pstar_home 0.55 -> |0.05| <= 0.15 balanced; value=home, hedge=away
        # (fair 0.45 < 0.5) -> longshot hedge
        rows, conn = self._rows([
            {"ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45,
             "kalshi_status": "active", "kalshi_away_depth": json.dumps([[0.60, 100]])},
        ])
        gb = LC.compute_gates(rows, LIVE_CFG)["gate_b_maker"]
        conn.close()
        self.assertEqual(gb["by_game_balance"]["balanced"]["n"], 1)
        self.assertEqual(gb["by_game_balance"]["lopsided"]["n"], 0)
        self.assertEqual(gb["by_hedge_side"]["longshot"]["n"], 1)
        self.assertEqual(gb["by_hedge_side"]["favorite"]["n"], 0)

    def test_joint_capturable_taker_and_maker(self):
        # two identical ticks 15s apart (2nd is STABLE), both-open, kalshi active,
        # away ask 0.46 <= fair+offset 0.46 and <= fair+slip 0.48 -> both fill
        depth = json.dumps([[0.46, 100]])
        rows, conn = self._rows([
            {"ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45,
             "kalshi_status": "active", "kalshi_away_depth": depth},
            {"ts_utc": "2026-07-06T02:10:15.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "hr_home_dec": 2.10, "hr_away_dec": 1.80,
             "pin_state": "OPEN", "pin_home_pstar": 0.55, "pin_away_pstar": 0.45,
             "kalshi_status": "active", "kalshi_away_depth": depth},
        ])
        j = LC.compute_gates(rows, LIVE_CFG)["joint_capturable"]
        conn.close()
        # only the 2nd tick is STABLE (has a matching prior) -> joint == 1
        self.assertEqual(j["taker_joint"], 1)
        self.assertEqual(j["maker_joint"], 1)

    def test_gate_d_simultaneous_availability(self):
        rows, conn = self._rows([
            {"ts_utc": "2026-07-06T02:10:00.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "OPEN", "pin_state": "OPEN", "kalshi_status": "active"},
            {"ts_utc": "2026-07-06T02:10:03.000Z", "sport": "baseball_mlb", "event_key": "g1",
             "hr_state": "SUSPENDED", "pin_state": "OPEN", "kalshi_status": "active"},
        ])
        res = LC.compute_gates(rows, LIVE_CFG)
        conn.close()
        self.assertEqual(res["gate_d_availability"]["live_ticks"], 2)
        self.assertEqual(res["gate_d_availability"]["all_three_open"], 1)
        self.assertAlmostEqual(res["gate_d_availability"]["simultaneous_fraction"], 0.5, places=6)


class HrReadBackoffTests(unittest.TestCase):
    """HR-403 (2026-07-08): the live collector must stop attempting the HR read
    every 15s while HR is failing, and auto-resume on recovery. Pure state
    machine — no network, no DB."""

    def test_should_skip_counts_down(self):
        st = {"skips_left": 2}
        self.assertTrue(LC._hr_should_skip(st))
        self.assertEqual(st["skips_left"], 1)
        self.assertTrue(LC._hr_should_skip(st))
        self.assertFalse(LC._hr_should_skip(st))   # exhausted -> attempt

    def test_record_failure_grows_streak_and_holds(self):
        st: dict = {}
        hold1 = LC._hr_record(st, failed=True)      # streak 1 -> 2**1 = 2
        self.assertEqual(st["streak"], 1)
        self.assertEqual(hold1, 2)
        self.assertEqual(st["skips_left"], 1)
        hold2 = LC._hr_record(st, failed=True)      # streak 2 -> 4
        self.assertEqual((st["streak"], hold2, st["skips_left"]), (2, 4, 3))

    def test_record_success_resets(self):
        st = {"streak": 5, "skips_left": 30}
        self.assertEqual(LC._hr_record(st, failed=False), 0)
        self.assertEqual(st["streak"], 0)
        self.assertEqual(st["skips_left"], 0)

    def test_hold_off_is_capped(self):
        st = {"streak": 19}
        hold = LC._hr_record(st, failed=True)       # streak 20; 2**20 capped
        self.assertEqual(hold, LC._HR_MAX_BACKOFF_PASSES)

    def test_full_cycle_skips_then_probes_then_resumes(self):
        st: dict = {}
        attempts = passes = 0
        outcomes = []
        recovered_after = 3   # HR fails 3 attempts (streak->3, holds grow), then up
        for _ in range(60):
            passes += 1
            if LC._hr_should_skip(st):
                outcomes.append("skip")
                continue
            attempts += 1
            failed = attempts <= recovered_after
            LC._hr_record(st, failed=failed)
            outcomes.append("fail" if failed else "ok")
            if not failed:
                break
        # hammering stopped: far fewer attempts than passes; and it did resume
        self.assertLessEqual(attempts, recovered_after + 1)
        self.assertGreater(passes, attempts * 2)
        self.assertEqual(outcomes[-1], "ok")
        self.assertEqual(st["streak"], 0)


if __name__ == "__main__":
    unittest.main()
