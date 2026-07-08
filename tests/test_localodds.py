from __future__ import annotations

import json
import tempfile
import unittest
import unittest.mock
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import Config
from db import connect_db, init_db, latest_snapshot
from edge import evaluate_payload
from matching import load_sports
import localodds as L
from localodds import (
    LocalOddsCollector,
    LocalOddsConfig,
    SourceConfig,
    american_to_decimal,
    load_localodds_config,
    merge_events,
    resolve_team,
)


ROOT = Path(__file__).resolve().parents[1]
FX = ROOT / "fixtures" / "localodds"
NOW = datetime(2026, 7, 5, 17, 0, tzinfo=timezone.utc)


def _read(name: str) -> str:
    return (FX / name).read_text(encoding="utf-8")


class _Resp:
    def __init__(self, text: str, status: int = 200):
        self.text = text
        self.status_code = status
        self.headers: dict[str, str] = {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise Exception(f"HTTP {self.status_code}")


class _PinnacleSession:
    def get(self, url, **kwargs):
        if "matchups" in url:
            return _Resp(_read("pinnacle_mlb_matchups.json"))
        if "markets/straight" in url:
            return _Resp(_read("pinnacle_mlb_markets.json"))
        raise AssertionError(f"unexpected pinnacle url {url}")


class _HardRockSession:
    def get(self, url, **kwargs):
        return _Resp(_read("hardrock_rootladder.json"))

    def post(self, url, **kwargs):
        return _Resp(_read("hardrock_baseball_events.json"))


class _FanDuelSession:
    def get(self, url, **kwargs):
        return _Resp(_read("fanduel_mlb.json"))


class _BlockedSession:
    """Simulates the DraftKings Akamai 403."""

    def __init__(self, status: int = 403):
        self.status = status

    def get(self, url, **kwargs):
        return _Resp(_read("draftkings_blocked.html"), status=self.status)


def _all_sessions(dk=None):
    return {
        "pinnacle": _PinnacleSession(),
        "hardrockbet": _HardRockSession(),
        "fanduel": _FanDuelSession(),
        "draftkings": dk or _BlockedSession(),
    }


def _config_all_enabled() -> LocalOddsConfig:
    cfg = load_localodds_config(str(ROOT / "config.json"))
    return replace(cfg, sources={n: replace(sc, enabled=True) for n, sc in cfg.sources.items()})


MLB_TEAMS = {
    "Kansas City Royals": "KC",
    "Philadelphia Phillies": "PHI",
    "Houston Astros": "HOU",
    "Tampa Bay Rays": "TB",
    "Seattle Mariners": "SEA",
    "Toronto Blue Jays": "TOR",
    "Athletics": "ATH",
    "Oakland Athletics": "ATH",
    "Boston Red Sox": "BOS",
    "Chicago White Sox": "CWS",
    "Chicago Cubs": "CHC",
}


class NormalizationTests(unittest.TestCase):
    def test_american_to_decimal(self):
        self.assertAlmostEqual(american_to_decimal(100), 2.0)
        self.assertAlmostEqual(american_to_decimal(-120), 1.8333333, places=5)
        self.assertAlmostEqual(american_to_decimal(135), 2.35)
        with self.assertRaises(ValueError):
            american_to_decimal(0)

    def test_resolve_full_name(self):
        self.assertEqual(resolve_team("Kansas City Royals", MLB_TEAMS), "KC")

    def test_resolve_nickname_suffix(self):
        # Hard Rock emits nicknames that are a unique suffix of one full name
        self.assertEqual(resolve_team("Blue Jays", MLB_TEAMS), "TOR")
        self.assertEqual(resolve_team("Mariners", MLB_TEAMS), "SEA")
        self.assertEqual(resolve_team("Red Sox", MLB_TEAMS), "BOS")

    def test_resolve_exact_athletics(self):
        self.assertEqual(resolve_team("Athletics", MLB_TEAMS), "ATH")

    def test_resolve_unknown_returns_none(self):
        self.assertIsNone(resolve_team("Sox", MLB_TEAMS))  # ambiguous suffix
        self.assertIsNone(resolve_team("Not A Team", MLB_TEAMS))


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.cfg = _config_all_enabled()
        self.teams = {"baseball_mlb": MLB_TEAMS}

    def test_pinnacle_adapter_normalizes_moneyline(self):
        events = L.fetch_pinnacle(
            ["baseball_mlb"], self.teams, self.cfg.sources["pinnacle"], self.cfg,
            session=_PinnacleSession(), now=NOW,
        )
        self.assertTrue(events)
        by_key = {(e.away_code, e.home_code): e for e in events}
        phi_kc = by_key[("PHI", "KC")]
        self.assertEqual(phi_kc.book_key, "pinnacle")
        # home 116, away -126 -> decimal
        self.assertAlmostEqual(phi_kc.outcomes["KC"], american_to_decimal(116), places=6)
        self.assertAlmostEqual(phi_kc.outcomes["PHI"], american_to_decimal(-126), places=6)

    def test_hardrock_adapter_uses_ladder(self):
        events = L.fetch_hardrock(
            ["baseball_mlb"], self.teams, self.cfg.sources["hardrockbet"], self.cfg,
            session=_HardRockSession(), now=NOW,
        )
        self.assertTrue(events)
        for e in events:
            self.assertEqual(e.book_key, "hardrockbet")
            self.assertEqual(len(e.outcomes), 2)
            for price in e.outcomes.values():
                self.assertGreater(price, 1.0)

    def test_fanduel_adapter_decimal_inline(self):
        events = L.fetch_fanduel(
            ["baseball_mlb"], self.teams, self.cfg.sources["fanduel"], self.cfg,
            session=_FanDuelSession(), now=NOW,
        )
        self.assertTrue(events)
        for e in events:
            self.assertEqual(e.book_key, "fanduel")
            self.assertEqual(len(e.outcomes), 2)

    def test_fanduel_adapter_skips_in_play_games(self):
        # FanDuel keeps in-play games in the content-managed page with
        # degenerate live prices. The 19:01Z game must be dropped once the
        # clock passes its commence time; future games must remain.
        in_play_now = datetime(2026, 7, 5, 19, 15, tzinfo=timezone.utc)
        events = L.fetch_fanduel(
            ["baseball_mlb"], self.teams, self.cfg.sources["fanduel"], self.cfg,
            session=_FanDuelSession(), now=in_play_now,
        )
        self.assertTrue(events)
        for e in events:
            self.assertGreater(L._parse_iso(e.commence_time), in_play_now)

    def test_draftkings_block_raises_source_error(self):
        with self.assertRaises(L.SourceError):
            L.fetch_draftkings(
                ["baseball_mlb"], self.teams, self.cfg.sources["draftkings"], self.cfg,
                session=_BlockedSession(), now=NOW,
            )


# NBA franchise names/codes come from the real sports.json entry so the test
# tracks the shipped map (not a private copy).
NBA_SUMMER_TEAMS = load_sports(str(ROOT / "sports.json"))["basketball_nba_summer"]["teams"]


class _SummerLeagueSession:
    """Replays the recorded Hard Rock NBA Summer League response + ladder."""

    def __init__(self, events_file: str = "hardrock_nba_summer_events.json"):
        self.events_file = events_file

    def get(self, url, **kwargs):
        return _Resp(_read("hardrock_rootladder.json"))

    def post(self, url, **kwargs):
        return _Resp(_read(self.events_file))


class _PinnacleFilesSession:
    """Replays recorded Pinnacle matchups/markets fixtures by filename."""

    def __init__(self, matchups_file: str, markets_file: str):
        self.matchups_file = matchups_file
        self.markets_file = markets_file

    def get(self, url, **kwargs):
        if "matchups" in url:
            return _Resp(_read(self.matchups_file))
        if "markets/straight" in url:
            return _Resp(_read(self.markets_file))
        raise AssertionError(f"unexpected pinnacle url {url}")


class PinnacleChildMatchupTests(unittest.TestCase):
    """Summer League's game is nested as a Pinnacle child matchup (parentId set,
    parent carries no market). A per-sport opt-in lets fetch_pinnacle keep child
    matchups for that sport ONLY; the four working sports are unaffected."""

    def setUp(self):
        self.cfg = _config_all_enabled()

    def test_collects_summer_league_child_matchup_with_optin(self):
        events = L.fetch_pinnacle(
            ["basketball_nba_summer"], {"basketball_nba_summer": NBA_SUMMER_TEAMS},
            self.cfg.sources["pinnacle"], self.cfg,
            session=_PinnacleFilesSession(
                "pinnacle_nba_summer_matchups.json", "pinnacle_nba_summer_markets.json"),
        )
        self.assertEqual(len(events), 1)
        e = events[0]
        self.assertEqual((e.away_code, e.home_code), ("MIA", "LAL"))
        # home 157 / away -213 (American) -> decimal
        self.assertAlmostEqual(e.outcomes["LAL"], american_to_decimal(157), places=6)
        self.assertAlmostEqual(e.outcomes["MIA"], american_to_decimal(-213), places=6)

    def test_child_matchup_requires_optin(self):
        # same fixture, opt-in overridden off -> the child is skipped (0 events),
        # proving the flag is what enables collection
        cfg_off = replace(
            self.cfg,
            sport_overrides={"basketball_nba_summer": {"pinnacle_allow_child_matchups": False}},
        )
        events = L.fetch_pinnacle(
            ["basketball_nba_summer"], {"basketball_nba_summer": NBA_SUMMER_TEAMS},
            cfg_off.sources["pinnacle"], cfg_off,
            session=_PinnacleFilesSession(
                "pinnacle_nba_summer_matchups.json", "pinnacle_nba_summer_markets.json"),
        )
        self.assertEqual(events, [])

    def test_working_sport_mlb_unchanged_by_optin(self):
        # REGRESSION GATE: MLB (no opt-in flag) still returns exactly its two
        # top-level games; the child-matchup path must not touch it.
        teams = {"baseball_mlb": load_sports(str(ROOT / "sports.json"))["baseball_mlb"]["teams"]}
        events = L.fetch_pinnacle(
            ["baseball_mlb"], teams, self.cfg.sources["pinnacle"], self.cfg,
            session=_PinnacleFilesSession(
                "pinnacle_mlb_matchups.json", "pinnacle_mlb_markets.json"),
        )
        got = sorted((e.away_code, e.home_code, tuple(sorted(e.outcomes.items()))) for e in events)
        self.assertEqual(
            got,
            sorted([
                ("PHI", "KC", (("KC", american_to_decimal(116)), ("PHI", american_to_decimal(-126)))),
                ("TB", "HOU", (("HOU", american_to_decimal(-111)), ("TB", american_to_decimal(103)))),
            ]),
        )

    def test_no_double_count_if_game_appears_as_parent_and_child(self):
        # If the same game were listed both top-level (parentId None) and as a
        # child, both with a moneyline, fetch_pinnacle yields two BookEvents but
        # merge_events collapses them to a single pinnacle bookmaker.
        mus = json.loads(_read("pinnacle_nba_summer_matchups.json"))
        mks = json.loads(_read("pinnacle_nba_summer_markets.json"))
        top = json.loads(json.dumps(mus[0]))
        top["id"], top["parentId"] = 999999, None
        mk_top = json.loads(json.dumps(mks[0]))
        mk_top["matchupId"] = 999999

        class _S:
            def get(self_inner, url, **kwargs):
                if "matchups" in url:
                    return _Resp(json.dumps([top, mus[0]]))
                return _Resp(json.dumps([mks[0], mk_top]))

        teams = {"basketball_nba_summer": NBA_SUMMER_TEAMS}
        events = L.fetch_pinnacle(
            ["basketball_nba_summer"], teams, self.cfg.sources["pinnacle"], self.cfg, session=_S(),
        )
        self.assertEqual(len(events), 2)
        merged = merge_events(events, teams)
        pin = [b for e in merged for b in e["bookmakers"] if b["key"] == "pinnacle"]
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(pin), 1)


class NBASummerLeagueTests(unittest.TestCase):
    """New shadow sport: team resolution + split-squad/empty safety on the real
    California Classic response recorded 2026-07-05."""

    def setUp(self):
        self.cfg = _config_all_enabled()
        self.teams = {"basketball_nba_summer": NBA_SUMMER_TEAMS}

    def test_team_map_covers_30_franchises(self):
        self.assertEqual(len(set(NBA_SUMMER_TEAMS.values())), 30)

    def test_standard_names_resolve_across_book_formats(self):
        # Hard Rock nicknames and Pinnacle/FanDuel full names both resolve
        for name, code in [
            ("Lakers", "LAL"), ("Heat", "MIA"), ("Kings", "SAC"), ("Spurs", "SAS"),
            ("Los Angeles Lakers", "LAL"), ("Miami Heat", "MIA"),
            ("Golden State Warriors", "GSW"), ("Trail Blazers", "POR"),
        ]:
            self.assertEqual(resolve_team(name, NBA_SUMMER_TEAMS), code, name)

    def test_split_squad_and_junk_never_misresolve(self):
        # the two Warriors summer squads must NOT collapse into the franchise
        for name in [
            "Golden State Warriors Blue", "Golden State Warriors Gold",
            "Select Team", "", "None",
        ]:
            self.assertIsNone(resolve_team(name, NBA_SUMMER_TEAMS), name)

    def test_recorded_response_skips_all_traps_without_crashing(self):
        # the live California Classic slate was 2 in-play (suspended ML) + 1
        # split-squad (Warriors Gold) + 1 empty-participant row: every one is
        # skipped, leaving a clean (here empty) slate and no exception.
        events = L.fetch_hardrock(
            ["basketball_nba_summer"], self.teams, self.cfg.sources["hardrockbet"],
            self.cfg, session=_SummerLeagueSession(),
        )
        self.assertEqual(events, [])

    def test_pregame_open_standard_game_resolves_clean(self):
        # Represent the collectible state: take the recorded Lakers/Heat game and
        # set it pre-game + OPEN (it was live/SUSPENDED when recorded). It must
        # resolve to exactly one clean two-team event with sane ladder prices.
        raw = json.loads(_read("hardrock_nba_summer_events.json"))
        for ev in raw["data"]["betSync"]["events"]["data"]:
            names = {p.get("name") for p in ev.get("participants") or []}
            if names == {"Lakers", "Heat"}:
                ev["inplay"] = False
                for m in ev["markets"]:
                    m["state"] = "OPEN"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pregame.json"
            path.write_text(json.dumps(raw), encoding="utf-8")

            class _S(_SummerLeagueSession):
                def post(self_inner, url, **kwargs):
                    return _Resp(path.read_text(encoding="utf-8"))

            events = L.fetch_hardrock(
                ["basketball_nba_summer"], self.teams, self.cfg.sources["hardrockbet"],
                self.cfg, session=_S(),
            )
        self.assertEqual(len(events), 1)
        e = events[0]
        self.assertEqual((e.away_code, e.home_code), ("MIA", "LAL"))
        self.assertEqual(set(e.outcomes), {"MIA", "LAL"})
        for price in e.outcomes.values():
            self.assertGreater(price, 1.0)
            self.assertLess(price, 50.0)


class MergeTests(unittest.TestCase):
    def test_merge_produces_odds_api_shape(self):
        cfg = _config_all_enabled()
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"), sessions=_all_sessions())
        events, status = col.collect(["baseball_mlb"], now=NOW)
        self.assertTrue(events)
        for e in events:
            self.assertIn("id", e)
            self.assertEqual(e["sport_key"], "baseball_mlb")
            self.assertIn("commence_time", e)
            self.assertIn("home_team", e)
            for book in e["bookmakers"]:
                self.assertIn(book["key"], {"pinnacle", "hardrockbet", "fanduel", "draftkings"})
                market = book["markets"][0]
                self.assertEqual(market["key"], "h2h")
                self.assertEqual(len(market["outcomes"]), 2)
                for oc in market["outcomes"]:
                    self.assertIn("name", oc)
                    self.assertGreater(oc["price"], 1.0)

    def test_pinnacle_and_hardrock_merge_on_same_event(self):
        cfg = _config_all_enabled()
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"), sessions=_all_sessions())
        events, _ = col.collect(["baseball_mlb"], now=NOW)
        both = [e for e in events if {b["key"] for b in e["bookmakers"]} >= {"pinnacle", "hardrockbet"}]
        self.assertGreaterEqual(len(both), 1)
        # outcome names must match exactly across books so edge.py can pair them
        e = both[0]
        by_book = {b["key"]: {o["name"] for o in b["markets"][0]["outcomes"]} for b in e["bookmakers"]}
        self.assertEqual(by_book["pinnacle"], by_book["hardrockbet"])


# ---------------------------------------------------------------------------
# Tennis (tennis_atp / tennis_wta) — shadow measurement sport added 2026-07-06.
# Fixtures are the real Wimbledon-week responses recorded during GATE 0
# (docs/status/tennis_gate0_findings.md). Players, not teams: resolution is
# tennis.resolve_player exact-full-name identity, fail-closed.
# ---------------------------------------------------------------------------
import tennis as TN  # noqa: E402


class TennisResolverTests(unittest.TestCase):
    def test_full_names_resolve_to_canonical(self):
        self.assertEqual(TN.resolve_player("Alexander Zverev"), "Alexander Zverev")
        # diacritics fold and hyphens split so both books' spellings converge
        self.assertEqual(TN.resolve_player("Jiří Lehečka"), "Jiri Lehecka")
        self.assertEqual(TN.resolve_player("Jan-Lennard Struff"), "Jan Lennard Struff")
        self.assertEqual(TN.resolve_player("Felix Auger-Aliassime"), "Felix Auger Aliassime")
        # apostrophes elide into one token (the only name the 3,854-market
        # Kalshi corpus rejected before this rule), and every feed writes the
        # apostrophe the same way, so the fold stays cross-book consistent
        self.assertEqual(TN.resolve_player("Christopher O'Connell"), "Christopher Oconnell")
        self.assertEqual(TN.resolve_player("Christopher O’Connell"), "Christopher Oconnell")

    def test_same_last_name_players_stay_distinct(self):
        # the Zverev-brothers trap: full names differ, so they can never
        # cross-resolve; equality is the ONLY join
        a = TN.resolve_player("Alexander Zverev")
        m = TN.resolve_player("Mischa Zverev")
        self.assertIsNotNone(a)
        self.assertIsNotNone(m)
        self.assertNotEqual(a, m)

    def test_abbreviated_forms_fail_closed(self):
        # Pinnacle was feared to emit "Zverev A." — it does not (GATE 0), and
        # if any feed ever does, the single-letter token must NOT be expanded
        # into a guess ("Zverev A." could be Alexander or Mischa)
        for name in ("Zverev A.", "A. Zverev", "Zverev A", "S. Hunter"):
            self.assertIsNone(TN.resolve_player(name), name)

    def test_doubles_and_junk_fail_closed(self):
        for name in (
            "Harri Heliovaara / Henry Patten",   # Pinnacle doubles
            "S. Hunter/C. Mcnally",              # Hard Rock doubles
            "Jannik Sinner (Games)",             # Pinnacle derivative child
            "Sinner",                            # single token
            "", None,
        ):
            self.assertIsNone(TN.resolve_player(name), repr(name))


class TennisClassifierTests(unittest.TestCase):
    def test_hardrock_comps_observed_live(self):
        for comp, want in [
            ("Wimbledon Men's Singles", "tennis_atp"),
            ("Wimbledon Women's Singles", "tennis_wta"),
            ("US Open Men's Singles", "tennis_atp"),
            ("US Open Women's Singles", "tennis_wta"),
            # assumed tour-stop form (re-verify when the tour resumes)
            ("ATP Bastad", "tennis_atp"),
            ("WTA Prague", "tennis_wta"),
            # noise tiers observed live: every one must fail closed
            ("Wimbledon Men's Doubles", None),
            ("Wimbledon Mixed Doubles", None),
            ("Challenger Newport", None),
            ("Challenger Qual. Newport", None),
            ("ITF Men Tokyo", None),
            ("ITF Women Qual. Columbus, OH", None),
            ("UTR Pro Tennis Series Vietnam", None),
            ("WTA125 Newport", None),
            (None, None),
        ]:
            self.assertEqual(TN.classify_hr_comp(comp), want, comp)

    def test_pinnacle_leagues_observed_live(self):
        for league, want in [
            ("ATP Wimbledon - QF", "tennis_atp"),
            ("ATP Wimbledon - R16", "tennis_atp"),
            ("WTA Wimbledon - QF", "tennis_wta"),
            ("ATP Challenger Bogota - R1", None),
            ("ATP Challenger Bogota - Qualifiers", None),
            ("WTA 125K Newport - R1", None),
            ("WTA 125k Bastad - Doubles", None),
            ("ITF Men Roda De Bara - R1", None),
            ("ATP Wimbledon Doubles", None),
            (None, None),
        ]:
            self.assertEqual(TN.classify_pinnacle_league(league), want, league)


class _TennisHardRockSession:
    """Replays the real Hard Rock TENNIS response recorded 2026-07-06."""

    def get(self, url, **kwargs):
        return _Resp(_read("hardrock_rootladder.json"))

    def post(self, url, **kwargs):
        return _Resp(_read("hardrock_tennis_events.json"))


TENNIS_KEYS = ["tennis_atp", "tennis_wta"]
TENNIS_TEAMS = {k: {} for k in TENNIS_KEYS}  # players resolve, no roster


class TennisPinnacleFetchTests(unittest.TestCase):
    """Sport-level fetch (league ids churn per round) on the real Wimbledon-week
    snapshot: only pre-game main-tour SINGLES survive; the in-play children,
    the (Games) derivative, doubles, Challenger/ITF/125K and the outright
    special are all skipped."""

    def setUp(self):
        self.cfg = _config_all_enabled()
        self.session = _PinnacleFilesSession(
            "pinnacle_tennis_matchups.json", "pinnacle_tennis_markets.json")

    def test_pregame_main_tour_singles_only(self):
        events = L.fetch_pinnacle(
            TENNIS_KEYS, TENNIS_TEAMS, self.cfg.sources["pinnacle"], self.cfg,
            session=self.session, now=NOW,
        )
        got = sorted((e.sport_key, e.away_code, e.home_code) for e in events)
        self.assertEqual(got, [
            ("tennis_atp", "Jan Lennard Struff", "Jannik Sinner"),
            ("tennis_atp", "Novak Djokovic", "Felix Auger Aliassime"),
            ("tennis_wta", "Coco Gauff", "Jessica Pegula"),
            ("tennis_wta", "Karolina Muchova", "Naomi Osaka"),
        ])
        for e in events:
            self.assertEqual(e.book_key, "pinnacle")
            self.assertEqual(len(e.outcomes), 2)
            for price in e.outcomes.values():
                self.assertGreater(price, 1.0)
                self.assertLess(price, 50.0)

    def test_requesting_one_key_returns_only_that_tour(self):
        events = L.fetch_pinnacle(
            ["tennis_wta"], {"tennis_wta": {}}, self.cfg.sources["pinnacle"], self.cfg,
            session=self.session, now=NOW,
        )
        self.assertEqual({e.sport_key for e in events}, {"tennis_wta"})
        self.assertEqual(len(events), 2)

    def test_team_sports_unaffected_by_tennis_pass(self):
        # REGRESSION GATE: an MLB-only request must never hit the sport-level
        # endpoint (the tennis session would raise on a /leagues/ URL).
        teams = {"baseball_mlb": MLB_TEAMS}
        events = L.fetch_pinnacle(
            ["baseball_mlb"], teams, self.cfg.sources["pinnacle"], self.cfg,
            session=_PinnacleSession(), now=NOW,
        )
        self.assertTrue(events)
        self.assertEqual({e.sport_key for e in events}, {"baseball_mlb"})


class TennisHardRockFetchTests(unittest.TestCase):
    """The real HR TENNIS slate: 15 recorded events -> exactly the 7 pre-game
    main-tour singles; in-play, outrights (empty participants), doubles,
    ITF/UTR/WTA125/Challenger-Qual all skipped, never misresolved."""

    def setUp(self):
        self.cfg = _config_all_enabled()

    def test_recorded_response_keeps_only_pregame_main_singles(self):
        events = L.fetch_hardrock(
            TENNIS_KEYS, TENNIS_TEAMS, self.cfg.sources["hardrockbet"], self.cfg,
            session=_TennisHardRockSession(), now=NOW,
        )
        got = sorted((e.sport_key, e.away_code, e.home_code) for e in events)
        self.assertEqual(got, [
            ("tennis_atp", "Alexander Zverev", "Jiri Lehecka"),
            ("tennis_atp", "Jan Lennard Struff", "Jannik Sinner"),
            ("tennis_atp", "Novak Djokovic", "Felix Auger Aliassime"),
            ("tennis_wta", "Coco Gauff", "Jessica Pegula"),
            ("tennis_wta", "Elise Mertens", "Linda Noskova"),
            ("tennis_wta", "Jasmine Paolini", "Marta Kostyuk"),
            ("tennis_wta", "Karolina Muchova", "Naomi Osaka"),
        ])
        for e in events:
            # HR position 0 is the player Pinnacle calls home (GATE 0)
            self.assertEqual(set(e.outcomes), {e.home_code, e.away_code})
            for price in e.outcomes.values():
                self.assertGreater(price, 1.0)
                self.assertLess(price, 50.0)

    def test_other_sports_do_not_classify_tennis_comps(self):
        # an MLB-only request over the tennis payload resolves nothing
        events = L.fetch_hardrock(
            ["baseball_mlb"], {"baseball_mlb": MLB_TEAMS}, self.cfg.sources["hardrockbet"],
            self.cfg, session=_TennisHardRockSession(), now=NOW,
        )
        self.assertEqual(events, [])


class TennisMergeRefereeTests(unittest.TestCase):
    """The referee property GATE 0 proved live: every match listed by BOTH
    books merges into one event by exact-name identity + Eastern date."""

    def _merged(self):
        cfg = _config_all_enabled()
        pin = L.fetch_pinnacle(
            TENNIS_KEYS, TENNIS_TEAMS, cfg.sources["pinnacle"], cfg,
            session=_PinnacleFilesSession(
                "pinnacle_tennis_matchups.json", "pinnacle_tennis_markets.json"),
            now=NOW,
        )
        hr = L.fetch_hardrock(
            TENNIS_KEYS, TENNIS_TEAMS, cfg.sources["hardrockbet"], cfg,
            session=_TennisHardRockSession(), now=NOW,
        )
        return merge_events(pin + hr, TENNIS_TEAMS)

    def test_colisted_matches_pair_despite_start_time_skew(self):
        # Pinnacle posts the session-start placeholder (09:00Z) while HR posts
        # the estimated actual start (12:00-13:40Z) — hours apart. Same pair +
        # same Eastern date must still be ONE event with both bookmakers.
        merged = self._merged()
        both = [e for e in merged if {b["key"] for b in e["bookmakers"]} == {"hardrockbet", "pinnacle"}]
        self.assertEqual(len(both), 4)  # the 4 co-listed pre-game matches
        for e in both:
            by_book = {b["key"]: {o["name"] for o in b["markets"][0]["outcomes"]}
                       for b in e["bookmakers"]}
            self.assertEqual(by_book["pinnacle"], by_book["hardrockbet"])

    def test_hr_only_matches_stay_single_book(self):
        # Pinnacle had not posted Wednesday's QFs (nor the fixture's Lehecka
        # match): those must surface as HR-only events, never force-paired.
        merged = self._merged()
        hr_only = [e for e in merged if {b["key"] for b in e["bookmakers"]} == {"hardrockbet"}]
        pairs = sorted((e["away_team"], e["home_team"]) for e in hr_only)
        self.assertEqual(pairs, [
            ("Alexander Zverev", "Jiri Lehecka"),
            ("Elise Mertens", "Linda Noskova"),
            ("Jasmine Paolini", "Marta Kostyuk"),
        ])

    def test_merged_commence_prefers_hardrock_estimate(self):
        # HR's sequenced-start estimate is the better tennis commence time
        merged = self._merged()
        sinner = next(e for e in merged if e["home_team"] == "Jannik Sinner")
        self.assertEqual(sinner["commence_time"], "2026-07-07T12:00:00Z")

    def test_event_ids_have_no_whitespace(self):
        for e in self._merged():
            self.assertNotIn(" ", e["id"])


class TennisAmbiguityGuardTests(unittest.TestCase):
    """Two matchups producing the same (sport, pair, Eastern date) key with
    DIFFERENT start times could cross-merge two different real matches, so all
    copies are dropped; an identical duplicate listing keeps the first."""

    def _be(self, commence: str, home_dec: float = 1.5) -> L.BookEvent:
        return L.BookEvent(
            sport_key="tennis_atp", commence_time=commence,
            home_code="Jannik Sinner", away_code="Jan Lennard Struff",
            book_key="pinnacle",
            outcomes={"Jannik Sinner": home_dec, "Jan Lennard Struff": 2.5},
            last_update="2026-07-06T17:00:00Z",
        )

    def test_conflicting_times_drop_all_copies(self):
        events = [self._be("2026-07-07T12:00:00Z"), self._be("2026-07-07T18:00:00Z")]
        self.assertEqual(L._dedupe_tennis_events(events), [])

    def test_identical_duplicate_keeps_first(self):
        first = self._be("2026-07-07T12:00:00Z", home_dec=1.4)
        events = [first, self._be("2026-07-07T12:00:00Z", home_dec=1.6)]
        kept = L._dedupe_tennis_events(events)
        self.assertEqual(len(kept), 1)
        self.assertAlmostEqual(kept[0].outcomes["Jannik Sinner"], 1.4)

    def test_non_tennis_events_pass_through(self):
        be = L.BookEvent(
            sport_key="baseball_mlb", commence_time="2026-07-07T00:00:00Z",
            home_code="LAD", away_code="SD", book_key="pinnacle",
            outcomes={"LAD": 1.5, "SD": 2.6}, last_update="2026-07-06T17:00:00Z",
        )
        self.assertEqual(L._dedupe_tennis_events([be, be]), [be, be])

    def test_hardrock_duplicate_listing_deduped(self):
        # the fixture lists each game twice (main + alternate node)
        cfg = replace(
            _config_all_enabled(),
            sources={n: replace(sc, enabled=(n == "hardrockbet")) for n, sc in _config_all_enabled().sources.items()},
        )
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"), sessions=_all_sessions())
        events, _ = col.collect(["baseball_mlb"], now=NOW)
        keys = [(e["away_team"], e["home_team"], e["commence_time"]) for e in events]
        self.assertEqual(len(keys), len(set(keys)), "duplicate games were not deduped")
        for e in events:
            books = [b["key"] for b in e["bookmakers"]]
            self.assertEqual(len(books), len(set(books)), "a book appears twice on one event")


class FailureIsolationTests(unittest.TestCase):
    def test_one_source_down_does_not_blind_others(self):
        cfg = _config_all_enabled()
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"), sessions=_all_sessions())
        events, status = col.collect(["baseball_mlb"], now=NOW)
        self.assertEqual(status["draftkings"]["state"], "failed")
        self.assertEqual(status["pinnacle"]["state"], "ok")
        self.assertEqual(status["hardrockbet"]["state"], "ok")
        # the feed still has pinnacle+hardrock events despite DK being blocked
        self.assertTrue(events)

    def test_failed_source_never_emits_zeros(self):
        cfg = _config_all_enabled()
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"), sessions=_all_sessions())
        events, _ = col.collect(["baseball_mlb"], now=NOW)
        # no draftkings bookmaker should appear anywhere (it was blocked)
        for e in events:
            self.assertNotIn("draftkings", {b["key"] for b in e["bookmakers"]})

    def test_stale_cache_reused_when_source_later_fails(self):
        cfg = _config_all_enabled()
        sessions = _all_sessions()
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"), sessions=sessions)
        col.collect(["baseball_mlb"], now=NOW)
        self.assertEqual(col.status["pinnacle"]["state"], "ok")
        # pinnacle now breaks; a later collect past the rate-limit window reuses cache
        sessions["pinnacle"] = _BlockedSession(status=500)
        later = NOW.replace(minute=NOW.minute + 5)
        events, status = col.collect(["baseball_mlb"], now=later)
        self.assertEqual(status["pinnacle"]["state"], "stale")
        self.assertGreater(status["pinnacle"]["events"], 0)
        self.assertTrue(any("pinnacle" in {b["key"] for b in e["bookmakers"]} for e in events))

    def test_rate_limited_ttl_expired_cache_labeled_expired(self):
        # Audit M8(d): the <=15s rate-limit path used to serve TTL-expired
        # cache under the state "cached". It may still serve it (downstream
        # 10-min freshness gates keep it money-safe) but must say "expired".
        cfg = _config_all_enabled()
        sessions = _all_sessions()
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"), sessions=sessions)
        col.collect(["baseball_mlb"], now=NOW)
        sessions["pinnacle"] = _BlockedSession(status=500)
        t1 = NOW + timedelta(minutes=21)          # beyond the 20-min cache TTL
        col.collect(["baseball_mlb"], now=t1)     # live attempt fails; cache too old
        events, status = col.collect(["baseball_mlb"], now=t1 + timedelta(seconds=5))
        self.assertEqual(status["pinnacle"]["state"], "expired")
        self.assertGreater(status["pinnacle"]["events"], 0)

    def test_one_bad_pinnacle_league_degrades_that_league_only(self):
        # Audit M8(c): a failing league endpoint must not blind the whole
        # Pinnacle source for every sport.
        cfg = _config_all_enabled()
        ok_league = str(L.sport_source_ids("baseball_mlb", cfg)["pinnacle_league"])

        class _PartialPinnacleSession:
            def get(self, url, **kwargs):
                if f"/leagues/{ok_league}/" in url:
                    if "matchups" in url:
                        return _Resp(_read("pinnacle_mlb_matchups.json"))
                    if "markets/straight" in url:
                        return _Resp(_read("pinnacle_mlb_markets.json"))
                return _Resp("boom", status=500)

        events = L.fetch_pinnacle(
            ["baseball_mlb", "basketball_wnba"],
            {"baseball_mlb": MLB_TEAMS, "basketball_wnba": {}},
            cfg.sources["pinnacle"], cfg,
            session=_PartialPinnacleSession(), now=NOW,
        )
        self.assertTrue(events)
        self.assertEqual({e.sport_key for e in events}, {"baseball_mlb"})

    def test_all_pinnacle_leagues_failing_still_raises_source_error(self):
        # ...so the collector serves cache instead of caching emptiness.
        cfg = _config_all_enabled()
        with self.assertRaises(L.SourceError):
            L.fetch_pinnacle(
                ["baseball_mlb"], {"baseball_mlb": MLB_TEAMS},
                cfg.sources["pinnacle"], cfg,
                session=_BlockedSession(status=500), now=NOW,
            )


class FailureBackoffTests(unittest.TestCase):
    """HR-403 (2026-07-08): a persistently-failing source must be attempted
    geometrically less often (stop hammering a block), then auto-resume."""

    def _collector_with_counting_hardrock(self):
        cfg = replace(
            _config_all_enabled(),
            sources={n: replace(sc, enabled=(n == "hardrockbet"))
                     for n, sc in _config_all_enabled().sources.items()},
        )
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"),
                                 sessions=_all_sessions())
        calls = {"n": 0}
        real = L.ADAPTERS["hardrockbet"]
        return col, calls, real

    def test_blocked_source_backs_off_then_resumes(self):
        cfg = replace(
            _config_all_enabled(),
            sources={n: replace(sc, enabled=(n == "hardrockbet"))
                     for n, sc in _config_all_enabled().sources.items()},
        )
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"))
        calls = {"n": 0}
        raising = {"on": True}

        def flaky_adapter(sport_keys, teams, source_cfg, c, session=None, now=None):
            calls["n"] += 1
            if raising["on"]:
                raise L.SourceError("403 Forbidden")
            return []  # reachable, no games -> success (empty)

        base = cfg.min_interval_seconds
        with unittest.mock.patch.dict(L.ADAPTERS, {"hardrockbet": flaky_adapter}):
            t = NOW
            # first attempt fails -> streak 1 -> backoff window opens (2*base)
            col._collect_source("hardrockbet", cfg.sources["hardrockbet"],
                                ["baseball_mlb"], {"baseball_mlb": {}}, t)
            self.assertEqual(calls["n"], 1)
            # a pass one base later is INSIDE the 2*base backoff -> no new call
            t2 = t + timedelta(seconds=base + 1)
            _ev, st = col._collect_source("hardrockbet", cfg.sources["hardrockbet"],
                                          ["baseball_mlb"], {"baseball_mlb": {}}, t2)
            self.assertEqual(calls["n"], 1)
            self.assertEqual(st["state"], "backoff")
            self.assertEqual(st["events"], 0)
            # past the backoff window it attempts again (still failing -> streak 2)
            t3 = t + timedelta(seconds=2 * base + 1)
            col._collect_source("hardrockbet", cfg.sources["hardrockbet"],
                                ["baseball_mlb"], {"baseball_mlb": {}}, t3)
            self.assertEqual(calls["n"], 2)
            self.assertEqual(col._fail_streak["hardrockbet"], 2)
            # recovery: next attempt (past the grown 4*base window) succeeds,
            # streak resets, cadence restored
            raising["on"] = False
            t4 = t3 + timedelta(seconds=4 * base + 1)
            _ev, st4 = col._collect_source("hardrockbet", cfg.sources["hardrockbet"],
                                           ["baseball_mlb"], {"baseball_mlb": {}}, t4)
            self.assertEqual(calls["n"], 3)
            self.assertEqual(col._fail_streak["hardrockbet"], 0)
            self.assertIn(st4["state"], ("ok", "empty"))

    def test_backoff_interval_capped(self):
        cfg = _config_all_enabled()
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"))
        col._fail_streak["hardrockbet"] = 20  # 2**20 * base would be enormous
        col._last_attempt["hardrockbet"] = NOW

        def always_raise(*a, **k):
            raise L.SourceError("403")

        with unittest.mock.patch.dict(L.ADAPTERS, {"hardrockbet": always_raise}):
            # just past the cap it retries; just before it holds off
            t_hold = NOW + timedelta(seconds=L._MAX_BACKOFF_SECONDS - 5)
            _ev, st = col._collect_source("hardrockbet", cfg.sources["hardrockbet"],
                                          ["baseball_mlb"], {"baseball_mlb": {}}, t_hold)
            self.assertEqual(st["state"], "backoff")
            t_go = NOW + timedelta(seconds=L._MAX_BACKOFF_SECONDS + 5)
            _ev, st2 = col._collect_source("hardrockbet", cfg.sources["hardrockbet"],
                                           ["baseball_mlb"], {"baseball_mlb": {}}, t_go)
            self.assertEqual(st2["state"], "failed")  # attempted, failed again

    def test_healthy_source_never_backs_off(self):
        # a source that succeeds keeps streak 0 -> normal cadence, no backoff state
        cfg = _config_all_enabled()
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"))

        def ok_adapter(*a, **k):
            return []

        with unittest.mock.patch.dict(L.ADAPTERS, {"hardrockbet": ok_adapter}):
            col._collect_source("hardrockbet", cfg.sources["hardrockbet"],
                                ["baseball_mlb"], {"baseball_mlb": {}}, NOW)
        self.assertEqual(col._fail_streak.get("hardrockbet", 0), 0)


class ScannerCompatibilityTests(unittest.TestCase):
    def test_edge_devig_sane_on_local_feed(self):
        cfg = _config_all_enabled()
        col = LocalOddsCollector(cfg, sports_path=str(ROOT / "sports.json"), sessions=_all_sessions())
        events, _ = col.collect(["baseball_mlb"], now=NOW)
        scan_cfg = Config(bankroll=500, flat_stake=5, ev_threshold=0.02, poll_minutes=10, sport="baseball_mlb")
        rows, logs = evaluate_payload(events, scan_cfg, now=NOW)
        self.assertTrue(rows)
        for row in rows:
            self.assertFalse(row["p_star"] != row["p_star"], "NaN p_star")
            self.assertTrue(0.0 < row["p_star"] < 1.0)
            self.assertTrue(row["ev"] == row["ev"])  # not NaN
        # de-vig sums to 1 for each two-way game
        by_event: dict[str, float] = {}
        for row in rows:
            by_event.setdefault(row["event_id"], 0.0)
            by_event[row["event_id"]] += row["p_star"]
        for total in by_event.values():
            self.assertAlmostEqual(total, 1.0, places=6)


class SourceSwitchTests(unittest.TestCase):
    def _config_file(self, tmp: str, source: str, fallback: str = "oddsapi") -> str:
        path = Path(tmp) / "config.json"
        base = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        base["odds_source"] = source
        base["odds_source_fallback"] = fallback
        path.write_text(json.dumps(base), encoding="utf-8")
        return str(path)

    def test_fetch_once_local_stores_snapshot(self):
        from fetcher import fetch_once

        cfg = Config(
            bankroll=500, flat_stake=5, ev_threshold=0.02, poll_minutes=10,
            sport="baseball_mlb", odds_source="local",
        )
        lcfg = _config_all_enabled()
        collector = LocalOddsCollector(lcfg, sports_path=str(ROOT / "sports.json"), sessions=_all_sessions())
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect_db(str(Path(tmp) / "odds.sqlite3"))
            init_db(conn)
            try:
                snap_id = fetch_once(
                    conn, cfg, sports=["baseball_mlb"], collector=collector,
                    sports_path=str(ROOT / "sports.json"),
                )
                self.assertIsInstance(snap_id, int)
                payload = json.loads(latest_snapshot(conn)["payload"])
                self.assertTrue(payload)
                self.assertEqual(payload[0]["sport_key"], "baseball_mlb")
            finally:
                conn.close()

    def test_local_empty_falls_back_to_oddsapi(self):
        from fetcher import fetch_once

        cfg = Config(
            bankroll=500, flat_stake=5, ev_threshold=0.02, poll_minutes=10,
            sport="baseball_mlb", odds_source="local", odds_source_fallback="oddsapi",
        )
        # collector with every source disabled -> empty local feed -> fallback
        empty_cfg = replace(
            _config_all_enabled(),
            sources={n: replace(sc, enabled=False) for n, sc in _config_all_enabled().sources.items()},
        )
        collector = LocalOddsCollector(empty_cfg, sports_path=str(ROOT / "sports.json"))

        class _OddsApiSession:
            def get(self, url, params=None, timeout=None):
                return _Resp(json.dumps([]))

        with tempfile.TemporaryDirectory() as tmp:
            conn = connect_db(str(Path(tmp) / "odds.sqlite3"))
            init_db(conn)
            try:
                # fallback path calls the oddsapi branch with our fake session
                snap_id = fetch_once(
                    conn, cfg, api_key="test-key", session=_OddsApiSession(),
                    sports=["baseball_mlb"], collector=collector,
                    sports_path=str(ROOT / "sports.json"),
                )
                self.assertIsInstance(snap_id, int)
                logs = conn.execute(
                    "SELECT message FROM fetch_log WHERE message LIKE '%falling back to oddsapi%'"
                ).fetchall()
                self.assertTrue(logs, "fallback was not logged")
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
