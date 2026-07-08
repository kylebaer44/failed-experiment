"""Phase-1 live in-play odds collector (read-only, isolated).

Implements docs/design/live_hedge_phase1.md §2 (spec) / §2.5 (schema) / §3
(gates a-d). For every game currently in-play it records one ``live_obs`` row
carrying the Hard Rock in-game moneyline + state, the Pinnacle in-game moneyline
+ de-vig fair + hold, and the matched Kalshi in-game market's status, executable
ask, and full resting order book, with millisecond timestamps. A separate
``analyze`` command computes gates (a)-(d) from the accumulated rows.

ISOLATION (docs §2.4 — the safety core):
  * Writes ONLY to ``live_probe.sqlite3``. Never opens or writes ``odds.sqlite3``;
    never writes ``snapshots`` / ``signals`` / ``fetch_log`` anywhere.
  * Never calls ``fetcher.fetch_once`` / ``fetch_with_retries`` /
    ``localodds.collect_snapshot`` (those persist to the live DB). It does not
    import ``fetcher`` or ``db`` at all.
  * Never touches the poller/watchdog; never edits config.json / sports.json.
  * Reuses ``localodds`` PURE parsing/adapter helpers and ``edge`` / ``kalshi`` /
    ``matching`` read-only functions only. Weakens no pre-game safety check — the
    live readers are additive and separate (they invert the in-play/parentId
    filters here, they do not edit the pre-game ones).
  * Places NO bet and calls NO order/placement endpoint. Kalshi access is limited
    to market + order-book reads. Gate (e) / Hard Rock placement is out of scope.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

# read-only reuse of the pre-game feed's PURE helpers (no persistence here)
import localodds as L
import tennis as T
from edge import devig_two_way
from kalshi import ask_levels, book_depth, get_markets, get_orderbook
from matching import DEFAULT_SPORTS_PATH, load_sports, match_game


LIVE_DB_PATH = "live_probe.sqlite3"
LIVE_CONFIG_PATH = "livecollect_config.json"

# The collector owns its OWN config (never config.json). Every gate number is
# ASSUMED / owner-to-set per docs §3 — surfaced here, not hardcoded in the math.
DEFAULT_LIVE_CONFIG: dict[str, Any] = {
    "sports": ["baseball_mlb", "basketball_wnba", "basketball_nba_summer"],
    # code fallback only (audit L11): the DEPLOYED livecollect_config.json
    # sets cadence_seconds to 15 — the "~15s cadence" every doc and analyze
    # caveat assumes. This 3 applies only if that config file is lost.
    "cadence_seconds": 3,
    "timeout_seconds": 15,
    # gate (a): net edge = pstar*hr_dec - 1 - kalshi_fee_frac
    "net_ev_threshold": 0.03,          # ASSUMED
    "kalshi_fee_frac": 0.01,           # ASSUMED round-trip taker-fee proxy
    # gate (b): fillable depth within slippage of fair vs hedge size
    "slippage_budget": 0.03,           # ASSUMED (dollars, i.e. 3 cents)
    "trade_stake": 25.0,               # collector's own copy of the hedge size
    # gate (c): lock floor the projected drift is tested against
    "lock_floor_pct": 0.015,           # ASSUMED (mirrors min_lock_pct)
    "leg_in_window_seconds": None,     # T from the placement spike; None until measured
    # gate (d)
    "sim_availability_target": 0.60,   # ASSUMED
    # gate (e) crux: an edge-moment is STABLE if HR's moneyline was unchanged
    # across this lookback (both teams' decimals equal every prior in-window
    # observation for the game). ASSUMED ~2 ticks at the 15s cadence.
    "hr_stable_lookback_seconds": 30,  # ASSUMED
    # gate (b) MAKER model: rest a Kalshi limit buy on the hedge side at
    # (fair + maker_offset) and see whether the book's ask comes down to it
    # within maker_fill_window_seconds. PROXY from 15s snapshots (see caveat).
    "maker_offset": 0.01,               # ASSUMED (dollars above fair you rest at)
    "maker_fill_window_seconds": 60,    # ASSUMED
    # game-balance bucketing: balanced if |pin_home_pstar - 0.5| <= threshold
    "balance_threshold": 0.15,          # ASSUMED (pstar in [0.35, 0.65] = balanced)
    # gate (b) sensitivity sweep: taker-fill fraction across a grid of slippage
    # budgets x hedge stakes. Answers "is there ANY reasonable config where the
    # hedge fills, and how far off is fillability?" from existing data.
    "sweep_slippage_grid": [0.01, 0.02, 0.03, 0.05, 0.08, 0.10],  # ASSUMED (dollars)
    "sweep_stake_grid": [10.0, 25.0, 50.0, 100.0],                 # ASSUMED (dollars)
}


def load_live_config(path: str | Path = LIVE_CONFIG_PATH) -> dict[str, Any]:
    cfg = dict(DEFAULT_LIVE_CONFIG)
    p = Path(path)
    if p.exists():
        loaded = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            cfg.update(loaded)
    return cfg


# ---------------------------------------------------------------------------
# Storage — a private SQLite store; schema is docs §2.5, verbatim intent.
# ---------------------------------------------------------------------------
def connect_live_db(path: str | Path = LIVE_DB_PATH) -> sqlite3.Connection:
    if Path(path).name == "odds.sqlite3":
        # defensive: this collector must never open the money DB
        raise ValueError("livecollect refuses to open odds.sqlite3")
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_live_db(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS live_obs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_utc TEXT NOT NULL,
                fetch_latency_ms INTEGER,
                sport TEXT NOT NULL,
                event_key TEXT NOT NULL,
                hr_state TEXT,
                hr_home_dec REAL, hr_away_dec REAL,
                pin_state TEXT,
                pin_home_dec REAL, pin_away_dec REAL,
                pin_home_pstar REAL, pin_away_pstar REAL,
                pin_hold REAL,
                kalshi_ticker_home TEXT, kalshi_ticker_away TEXT,
                kalshi_status TEXT,
                kalshi_home_ask REAL, kalshi_away_ask REAL,
                kalshi_home_depth TEXT, kalshi_away_depth TEXT,
                period TEXT, clock TEXT, score_home INTEGER, score_away INTEGER
            )
            """
        )
        # populated ONLY by the separate HR-placement feasibility spike (gate e,
        # out of scope here). Created so the store matches docs §2.5; never
        # written by this collector.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS place_latency_probe (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                venue TEXT, ts_request TEXT, ts_ack TEXT,
                round_trip_ms INTEGER, outcome TEXT, note TEXT
            )
            """
        )
        # the collector's own health log — NOT odds.sqlite3's fetch_log
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS collect_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL, status TEXT NOT NULL, message TEXT
            )
            """
        )


_LIVE_OBS_COLUMNS = (
    "ts_utc", "fetch_latency_ms", "sport", "event_key",
    "hr_state", "hr_home_dec", "hr_away_dec",
    "pin_state", "pin_home_dec", "pin_away_dec",
    "pin_home_pstar", "pin_away_pstar", "pin_hold",
    "kalshi_ticker_home", "kalshi_ticker_away", "kalshi_status",
    "kalshi_home_ask", "kalshi_away_ask", "kalshi_home_depth", "kalshi_away_depth",
    "period", "clock", "score_home", "score_away",
)


def insert_live_obs(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    cols = ", ".join(_LIVE_OBS_COLUMNS)
    ph = ", ".join("?" for _ in _LIVE_OBS_COLUMNS)
    with conn:
        for row in rows:
            conn.execute(
                f"INSERT INTO live_obs({cols}) VALUES ({ph})",
                tuple(row.get(c) for c in _LIVE_OBS_COLUMNS),
            )
    return len(rows)


def log_collect(conn: sqlite3.Connection, status: str, message: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO collect_log(ts, status, message) VALUES (?, ?, ?)",
            (_now_iso_ms(), status, message),
        )


def _now_iso_ms() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Per-venue live game record (before merge into a live_obs row)
# ---------------------------------------------------------------------------
@dataclass
class LiveGame:
    sport: str
    away_code: str
    home_code: str
    away_name: str
    home_name: str
    commence_time: str | None = None
    # hard rock
    hr_state: str = "ABSENT"
    hr_home_dec: float | None = None
    hr_away_dec: float | None = None
    # pinnacle
    pin_state: str = "ABSENT"
    pin_home_dec: float | None = None
    pin_away_dec: float | None = None
    pin_home_pstar: float | None = None
    pin_away_pstar: float | None = None
    pin_hold: float | None = None
    # context
    period: str | None = None
    clock: str | None = None
    score_home: int | None = None
    score_away: int | None = None

    @property
    def event_key(self) -> str:
        date = L._eastern_date(L._parse_iso(self.commence_time)) if self.commence_time else "?"
        return f"{self.sport}:{self.away_code}@{self.home_code}:{date}"


# ---------------------------------------------------------------------------
# Live readers — invert the pre-game filters in a SEPARATE reader.
# ---------------------------------------------------------------------------
def read_hardrock_live(
    session: Any, sports: list[str], lcfg: dict[str, Any], oddscfg: L.LocalOddsConfig,
    teams_by_sport: dict[str, dict[str, str]],
) -> dict[str, LiveGame]:
    """In-play HR games: keep inplay==True (the pre-game reader drops these) and
    record whether the full-game moneyline is OPEN vs SUSPENDED."""
    opts = oddscfg.sources["hardrockbet"].options
    graphql_url = str(opts.get("graphql_url") or "https://api.hardrocksportsbook.com/java-graphql/graphql")
    ladder_url = str(opts.get("ladder_url") or "https://api.hardrocksportsbook.com/sportsbook/v1/api/getRootLadder")
    variables_base = {
        "channel": str(opts.get("channel") or "INTERNET"),
        "segment": str(opts.get("segment") or "XX"),
        "region": str(opts.get("region") or "us"),
        "language": str(opts.get("language") or "enus"),
    }
    req = L._session_kwargs(oddscfg.sources["hardrockbet"], lcfg["timeout_seconds"])
    ladder = L._hardrock_ladder(session, ladder_url, req)

    by_hr_sport: dict[str, list[str]] = {}
    for sport_key in sports:
        hr_sport = L.sport_source_ids(sport_key, oddscfg).get("hr_sport")
        if hr_sport:
            by_hr_sport.setdefault(str(hr_sport), []).append(sport_key)

    out: dict[str, LiveGame] = {}
    poisoned: set[str] = set()
    for hr_sport, keys in by_hr_sport.items():
        data = L._hardrock_events(session, graphql_url, req, {**variables_base, "sports": [hr_sport]})
        comp_to_sport = {
            str(L.sport_source_ids(k, oddscfg).get("hr_comp")): k
            for k in keys
            if L.sport_source_ids(k, oddscfg).get("hr_comp")
        }
        tennis_keys = [k for k in keys if T.is_tennis(k)]
        for ev in data:
            sport_key = comp_to_sport.get(str(ev.get("compName")))
            tennis_players: tuple[str, str] | None = None
            if not sport_key and tennis_keys:
                # tennis comps are per tournament, not one hr_comp label; the
                # classifier + player resolver fail closed on non-main-tour
                # tiers, doubles, and outrights (see tennis.py / GATE 0 doc)
                resolved = T.hardrock_singles_event(ev)
                if resolved and resolved[0] in tennis_keys:
                    sport_key = resolved[0]
                    tennis_players = (resolved[1], resolved[2])
            if not sport_key or not ev.get("inplay"):
                continue
            teams = teams_by_sport.get(sport_key) or {}
            if tennis_players:
                home_code, away_code = tennis_players
                home_name, away_name = tennis_players
            else:
                parts = {p.get("position"): p.get("name") for p in ev.get("participants") or []}
                home_code = L.resolve_team(str(parts.get(0)), teams)
                away_code = L.resolve_team(str(parts.get(1)), teams)
                if not home_code or not away_code:
                    continue
                canon = L._team_index(teams)[0]
                home_name = canon.get(home_code, home_code)
                away_name = canon.get(away_code, away_code)
            commence = L._iso_z(datetime.fromtimestamp(float(ev["eventTime"]) / 1000.0, tz=timezone.utc))
            game = LiveGame(
                sport=sport_key, away_code=away_code, home_code=home_code,
                away_name=away_name, home_name=home_name,
                commence_time=commence,
            )
            if not _live_key_ok(out, poisoned, game):
                continue  # duplicate node (keep first) or ambiguous pair (drop all)
            market = L._hardrock_moneyline(ev.get("markets") or [])
            if market:  # OPEN full-game moneyline
                outcomes: dict[str, float] = {}
                for sel in market.get("selection") or []:
                    if tennis_players:
                        code = T.resolve_player(sel.get("name"))
                        if code not in (home_code, away_code):
                            code = None
                    else:
                        code = L.resolve_team(str(sel.get("name")), teams)
                    entry = ladder.get(sel.get("rootIdx"))
                    if code and entry is not None:
                        outcomes[code] = entry
                if len(outcomes) == 2:
                    game.hr_state = "OPEN"
                    game.hr_home_dec = outcomes[home_code]
                    game.hr_away_dec = outcomes[away_code]
                else:
                    game.hr_state = "SUSPENDED"
            else:
                # in-play but no OPEN full-game moneyline -> suspended
                game.hr_state = "SUSPENDED"
            out[game.event_key] = game
    return out


def _live_key_ok(out: dict[str, LiveGame], poisoned: set[str], game: LiveGame) -> bool:
    """Keep-first for duplicate listings of the same game (HR main+alternate
    nodes — same key, same commence time). For TENNIS, a key collision with a
    DIFFERENT commence time means two matches produced the same player-pair key
    (name collision): fail closed by dropping every copy — a wrong pairing
    would fabricate an edge. Team sports keep the historical keep-first."""
    key = game.event_key
    if key in poisoned:
        return False
    existing = out.get(key)
    if existing is None:
        return True
    if T.is_tennis(game.sport) and existing.commence_time != game.commence_time:
        del out[key]
        poisoned.add(key)
    return False


def read_pinnacle_live(
    session: Any, sports: list[str], lcfg: dict[str, Any], oddscfg: L.LocalOddsConfig,
    teams_by_sport: dict[str, dict[str, str]],
) -> dict[str, LiveGame]:
    """In-play Pinnacle games: the isLive child matchups (parentId set) the
    pre-game parentId filter drops. Compute de-vig fair + hold."""
    base = "https://guest.api.arcadia.pinnacle.com"
    key = str(oddscfg.sources["pinnacle"].options.get("api_key") or L.PINNACLE_GUEST_KEY)
    req = L._session_kwargs(oddscfg.sources["pinnacle"], lcfg["timeout_seconds"])
    req["headers"] = {**req["headers"], "X-API-Key": key, "Referer": "https://www.pinnacle.com/"}

    out: dict[str, LiveGame] = {}
    for sport_key in sports:
        league = L.sport_source_ids(sport_key, oddscfg).get("pinnacle_league")
        if not league:
            continue
        teams = teams_by_sport.get(sport_key) or {}
        canon = L._team_index(teams)[0]
        matchups = L._pinnacle_get(session, f"{base}/0.1/leagues/{league}/matchups?brandId=0", req)
        markets = L._pinnacle_get(session, f"{base}/0.1/leagues/{league}/markets/straight", req)
        ml_by_matchup = {
            m.get("matchupId"): m for m in markets
            if m.get("type") == "moneyline" and m.get("period") == 0
        }
        for mu in matchups:
            if not mu.get("isLive") or mu.get("units") != "Regular":
                continue
            parts = mu.get("participants") or []
            if len(parts) != 2 or {p.get("alignment") for p in parts} != {"home", "away"}:
                continue
            by_align = {p.get("alignment"): p.get("name") for p in parts}
            home_code = L.resolve_team(str(by_align.get("home")), teams)
            away_code = L.resolve_team(str(by_align.get("away")), teams)
            if not home_code or not away_code:
                continue
            game = LiveGame(
                sport=sport_key, away_code=away_code, home_code=home_code,
                away_name=canon.get(away_code, away_code), home_name=canon.get(home_code, home_code),
                commence_time=L._iso_z(L._parse_iso(str(mu.get("startTime")))) if mu.get("startTime") else None,
            )
            game.period, game.clock, game.score_home, game.score_away = _pinnacle_context(mu, by_align)
            market = ml_by_matchup.get(mu.get("id"))
            if market:
                prices = {p.get("designation"): p.get("price") for p in market.get("prices", [])}
                if prices.get("home") is not None and prices.get("away") is not None:
                    home_dec = L.american_to_decimal(prices["home"])
                    away_dec = L.american_to_decimal(prices["away"])
                    pstar = devig_two_way([home_dec, away_dec])
                    game.pin_state = "OPEN"
                    game.pin_home_dec, game.pin_away_dec = home_dec, away_dec
                    game.pin_home_pstar, game.pin_away_pstar = pstar[0], pstar[1]
                    game.pin_hold = round(1.0 / home_dec + 1.0 / away_dec - 1.0, 6)
                else:
                    game.pin_state = "SUSPENDED"
            else:
                game.pin_state = "SUSPENDED"
            out.setdefault(game.event_key, game)

    # TENNIS: league ids churn per round, so live tennis reads the SPORT-level
    # endpoint (one pass covers tennis_atp + tennis_wta) and classifies by
    # league name. In-play tennis re-nests as a CHILD matchup (parentId set)
    # that keeps units="Sets", full-name participants, and a live period-0
    # moneyline — so unlike team sports there is no parentId/units="Regular"
    # expectation; tennis.pinnacle_singles_matchup applies the tennis shape.
    tennis_keys = [k for k in sports if T.is_tennis(k)]
    sport_ids = sorted({
        int(L.sport_source_ids(k, oddscfg).get("pinnacle_sport") or 0)
        for k in tennis_keys
        if L.sport_source_ids(k, oddscfg).get("pinnacle_sport")
    })
    poisoned: set[str] = set()
    for sport_id in sport_ids:
        matchups = L._pinnacle_get(session, f"{base}/0.1/sports/{sport_id}/matchups?brandId=0", req)
        markets = L._pinnacle_get(session, f"{base}/0.1/sports/{sport_id}/markets/straight", req)
        ml_by_matchup = {
            m.get("matchupId"): m for m in markets
            if m.get("type") == "moneyline" and m.get("period") == 0
        }
        for mu in matchups:
            if not mu.get("isLive"):
                continue
            resolved = T.pinnacle_singles_matchup(mu)
            if resolved is None or resolved[0] not in tennis_keys:
                continue
            sport_key, home_code, away_code = resolved
            by_align = {p.get("alignment"): p.get("name") for p in mu.get("participants") or []}
            game = LiveGame(
                sport=sport_key, away_code=away_code, home_code=home_code,
                away_name=away_code, home_name=home_code,
                commence_time=L._iso_z(L._parse_iso(str(mu.get("startTime")))) if mu.get("startTime") else None,
            )
            if not _live_key_ok(out, poisoned, game):
                continue
            game.period, game.clock, game.score_home, game.score_away = _pinnacle_context(mu, by_align)
            market = ml_by_matchup.get(mu.get("id"))
            if market:
                prices = {p.get("designation"): p.get("price") for p in market.get("prices", [])}
                if prices.get("home") is not None and prices.get("away") is not None:
                    home_dec = L.american_to_decimal(prices["home"])
                    away_dec = L.american_to_decimal(prices["away"])
                    pstar = devig_two_way([home_dec, away_dec])
                    game.pin_state = "OPEN"
                    game.pin_home_dec, game.pin_away_dec = home_dec, away_dec
                    game.pin_home_pstar, game.pin_away_pstar = pstar[0], pstar[1]
                    game.pin_hold = round(1.0 / home_dec + 1.0 / away_dec - 1.0, 6)
                else:
                    game.pin_state = "SUSPENDED"
            else:
                game.pin_state = "SUSPENDED"
            out[game.event_key] = game
    return out


def _pinnacle_context(mu: dict[str, Any], by_align: dict[str, Any]) -> tuple[Any, Any, Any, Any]:
    state = mu.get("state") or {}
    period = state.get("quarter") or state.get("inning") or state.get("period")
    clock = state.get("timeRemainingInQtr") or state.get("clock")
    scores: dict[str, Any] = {}
    for p in mu.get("participants") or []:
        st = p.get("state") or {}
        if "score" in st:
            scores[p.get("alignment")] = st.get("score")
    return (
        str(period) if period is not None else None,
        str(clock) if clock is not None else None,
        scores.get("home"), scores.get("away"),
    )


def read_kalshi_live(
    game: LiveGame, sports_cfg: dict[str, Any], session: Any = requests,
) -> dict[str, Any]:
    """Match the game to its Kalshi in-game market (read-only) and return status,
    executable asks, and the full resting book per side. Returns ABSENT fields
    when there is no matching market (e.g. Summer League's non-pairing series).

    TENNIS (measurement-only gate-b unlock, 2026-07-06): gate (b) here is pure
    orderbook-DEPTH measurement — this collector never reads
    settlement_verified / settlement_matrix and never computes a lock — so
    tennis reads the REAL series parked in ``kalshi_series_actual`` and pairs
    via the fail-closed ``tennis.match_kalshi_markets`` (full-name identity
    from yes_sub_title; None on any ambiguity). The shared ``kalshi_series``
    sentinel is untouched: the Model-B lock pipeline (locks.py / match_game)
    stays blocked until the owner verifies settlement."""
    blank = {
        "kalshi_ticker_home": None, "kalshi_ticker_away": None, "kalshi_status": "absent",
        "kalshi_home_ask": None, "kalshi_away_ask": None,
        "kalshi_home_depth": None, "kalshi_away_depth": None,
    }
    sport_cfg = sports_cfg.get(game.sport) or {}
    tennis = T.is_tennis(game.sport)
    series_key = "kalshi_series_actual" if tennis else "kalshi_series"
    series = str(sport_cfg.get(series_key) or "")
    if not series or not game.commence_time:
        return blank
    try:
        markets = get_markets(session=session, series_ticker=series, status="open")
    except Exception:
        return blank
    if not markets:
        return blank
    if tennis:
        eastern_date = L._eastern_date(L._parse_iso(game.commence_time))
        side_markets = T.match_kalshi_markets(
            game.home_name, game.away_name, eastern_date, markets)
        if side_markets is None:
            return blank
    else:
        event = {
            "id": game.event_key, "commence_time": game.commence_time,
            "away_team": game.away_name, "home_team": game.home_name,
        }
        matched, _reason = match_game(event, markets, sport_cfg)
        if matched is None:
            return blank
        side_markets = matched.side_markets
    status_by_ticker = {str(m.get("ticker")): str(m.get("status")) for m in markets}
    result = dict(blank)
    result["kalshi_status"] = "active"
    for side_name, code_key in (("home", "home"), ("away", "away")):
        team_name = game.home_name if side_name == "home" else game.away_name
        hedge = side_markets.get(team_name)
        if not hedge:
            continue
        ticker, buy_side = hedge
        result[f"kalshi_ticker_{side_name}"] = ticker
        try:
            ob = get_orderbook(ticker, session=session)
            levels = ask_levels(ob, buy_side)
        except Exception:
            continue
        result[f"kalshi_{side_name}_ask"] = levels[0][0] if levels else None
        result[f"kalshi_{side_name}_depth"] = json.dumps(levels)
        if status_by_ticker.get(ticker):
            result["kalshi_status"] = status_by_ticker[ticker]
    return result


# ---------------------------------------------------------------------------
# Collection pass
# ---------------------------------------------------------------------------
# HR-read failure backoff (HR-403, 2026-07-08). When the HR live read keeps
# failing (e.g. a 403 block), stop attempting it every 15s: hold off for
# min(2**streak, cap) passes, then probe once. ~40 passes ≈ 10 min at the 15s
# cadence. Model-A-only — Kalshi/Pinnacle (Plan D) reads are never gated by this.
_HR_MAX_BACKOFF_PASSES = 40


def _hr_should_skip(state: dict[str, Any]) -> bool:
    """Consult the HR backoff state before a read: True = skip HR this pass
    (still in the hold-off window). Decrements the remaining-skips counter."""
    skips_left = int(state.get("skips_left", 0))
    if skips_left > 0:
        state["skips_left"] = skips_left - 1
        return True
    return False


def _hr_record(state: dict[str, Any], failed: bool) -> int:
    """Record the outcome of an HR attempt. On failure, grow the streak and
    schedule the hold-off; on success, reset. Returns the passes-to-hold count
    just scheduled (0 on success), for logging."""
    if not failed:
        state["streak"] = 0
        state["skips_left"] = 0
        return 0
    streak = int(state.get("streak", 0)) + 1
    hold = min(2 ** streak, _HR_MAX_BACKOFF_PASSES)
    state["streak"] = streak
    state["skips_left"] = hold - 1  # this pass was the attempt; hold the rest
    return hold


def collect_once(
    conn: sqlite3.Connection, lcfg: dict[str, Any], sports_path: str = DEFAULT_SPORTS_PATH,
    sessions: dict[str, Any] | None = None, now_iso: str | None = None,
    hr_backoff: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """One pass over all live games; returns the live_obs rows written.

    ``hr_backoff`` carries HR-read backoff state across passes (the collect
    loop threads one dict). Omitted (one-shot / tests) ⇒ HR is always attempted.
    """
    sessions = sessions or {}
    oddscfg = L.load_localodds_config()
    sports = list(lcfg["sports"])
    sports_cfg = load_sports(sports_path)
    teams_by_sport = {s: (sports_cfg.get(s) or {}).get("teams") or {} for s in sports}

    t0 = time.monotonic()
    hr_backoff = hr_backoff if hr_backoff is not None else {}
    if _hr_should_skip(hr_backoff):
        hr = {}  # holding off a failing HR source; contribute nothing this pass
    else:
        hr = _safe(lambda: read_hardrock_live(
            sessions.get("hardrockbet", requests), sports, lcfg, oddscfg, teams_by_sport), conn, "hardrock")
        hold = _hr_record(hr_backoff, failed=hr is None)
        if hold:
            log_collect(conn, "backoff", f"hardrock read failing "
                        f"(streak {hr_backoff['streak']}); holding off ~{hold} passes")
    pin = _safe(lambda: read_pinnacle_live(
        sessions.get("pinnacle", requests), sports, lcfg, oddscfg, teams_by_sport), conn, "pinnacle")
    hr = hr or {}
    pin = pin or {}

    # live-game universe = union of games either book marks in-play
    games: dict[str, LiveGame] = {}
    for key, g in pin.items():
        games[key] = g
    for key, g in hr.items():
        if key in games:  # fold HR fields into the Pinnacle-anchored game
            games[key].hr_state = g.hr_state
            games[key].hr_home_dec, games[key].hr_away_dec = g.hr_home_dec, g.hr_away_dec
        else:
            games[key] = g

    ts = now_iso or _now_iso_ms()
    rows: list[dict[str, Any]] = []
    for game in games.values():
        kal = _safe(lambda g=game: read_kalshi_live(g, sports_cfg, sessions.get("kalshi", requests)),
                    conn, "kalshi") or {}
        latency_ms = int((time.monotonic() - t0) * 1000)
        rows.append({
            "ts_utc": ts, "fetch_latency_ms": latency_ms, "sport": game.sport,
            "event_key": game.event_key,
            "hr_state": game.hr_state, "hr_home_dec": game.hr_home_dec, "hr_away_dec": game.hr_away_dec,
            "pin_state": game.pin_state, "pin_home_dec": game.pin_home_dec, "pin_away_dec": game.pin_away_dec,
            "pin_home_pstar": game.pin_home_pstar, "pin_away_pstar": game.pin_away_pstar, "pin_hold": game.pin_hold,
            "period": game.period, "clock": game.clock,
            "score_home": game.score_home, "score_away": game.score_away,
            **{k: kal.get(k) for k in (
                "kalshi_ticker_home", "kalshi_ticker_away", "kalshi_status",
                "kalshi_home_ask", "kalshi_away_ask", "kalshi_home_depth", "kalshi_away_depth")},
        })
    insert_live_obs(conn, rows)
    log_collect(conn, "collect", f"games={len(rows)} hr={len(hr)} pin={len(pin)}")
    return rows


def _safe(fn, conn, name):
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - one venue failing must not blind the pass
        log_collect(conn, "failure", f"{name}: {exc}")
        return None


# ---------------------------------------------------------------------------
# Gate analysis (docs §3 a-d)
# ---------------------------------------------------------------------------
def _best_value_ev(row: sqlite3.Row) -> tuple[float, str] | None:
    """The HR value side and its raw EV = pstar_side*hr_dec_side - 1, if both HR
    and Pinnacle are OPEN and priced."""
    if row["hr_state"] != "OPEN" or row["pin_state"] != "OPEN":
        return None
    if None in (row["hr_home_dec"], row["hr_away_dec"], row["pin_home_pstar"], row["pin_away_pstar"]):
        return None
    home_ev = row["pin_home_pstar"] * row["hr_home_dec"] - 1.0
    away_ev = row["pin_away_pstar"] * row["hr_away_dec"] - 1.0
    return (home_ev, "home") if home_ev >= away_ev else (away_ev, "away")


def _hr_stable_at(row: sqlite3.Row, prior_in_window: list[sqlite3.Row]) -> bool:
    """STABLE iff HR is OPEN at this edge-moment AND its moneyline is unchanged
    across the lookback — both teams' decimals equal every prior in-window
    observation for the same game. No prior in-window observation ⇒ cannot
    confirm 'unchanged' ⇒ not STABLE (STABLE is a confirmed subset). Anything
    else (price changed, or HR SUSPENDED/ABSENT) is MOVING."""
    if row["hr_state"] != "OPEN" or row["hr_home_dec"] is None or row["hr_away_dec"] is None:
        return False
    if not prior_in_window:
        return False
    return all(
        p["hr_state"] == "OPEN"
        and p["hr_home_dec"] == row["hr_home_dec"]
        and p["hr_away_dec"] == row["hr_away_dec"]
        for p in prior_in_window
    )


def _depth_at_or_below(depth_json: str | None, price: float) -> float:
    """Total contracts resting at an executable ask price <= `price`."""
    if not depth_json:
        return 0.0
    return sum(c for pr, c in json.loads(depth_json) if pr <= price)


def _hedge_fillable_taker(row: sqlite3.Row, hedge_side: str, fair: float,
                          slip: float, stake: float) -> bool:
    """TAKE the ask now: enough resting depth on the hedge side at price
    <= fair + slippage to cover the hedge stake."""
    needed = stake / fair if fair > 0 else float("inf")
    return _depth_at_or_below(row[f"kalshi_{hedge_side}_depth"], fair + slip) >= needed


def _hedge_fillable_maker(edge_row: sqlite3.Row, hedge_side: str, fair: float,
                          later_in_window: list[sqlite3.Row], offset: float,
                          stake: float) -> bool:
    """MAKER proxy: rest a limit buy at (fair + offset) and infer a fill if, in a
    later same-event snapshot within the window, the hedge-side ask reaches your
    resting price with enough depth. PROXY — see the caveat in gate_b_maker: 15s
    snapshots + resting depth (not the trade tape) cannot see intra-tick fills or
    your own order's market impact, so this is an approximate upper-ish bound."""
    resting = fair + offset
    needed = stake / fair if fair > 0 else float("inf")
    # include the edge-moment snapshot itself and every later in-window snapshot
    for snap in (edge_row, *later_in_window):
        if _depth_at_or_below(snap[f"kalshi_{hedge_side}_depth"], resting) >= needed:
            return True
    return False


def _gate_b_sweep(
    edge_moments: list[tuple[sqlite3.Row, str, float]],
    slip_grid: list[float],
    stake_grid: list[float],
) -> dict[str, Any]:
    """Taker-fill fraction across a slippage x stake grid, from existing rows.
    Answers 'is there ANY reasonable config where the hedge fills, and how far
    off is it?' Also reports, per stake, the smallest slippage that first yields
    a non-zero fill fraction (None if none in the grid do)."""
    grid: list[dict[str, Any]] = []
    for stake in stake_grid:
        by_slip: dict[str, Any] = {}
        filled_slips: list[float] = []
        for slip in slip_grid:
            fill = checked = 0
            for r, value_side, _ev in edge_moments:
                hedge_side = "away" if value_side == "home" else "home"
                pstar = r[f"pin_{hedge_side}_pstar"]
                if not r[f"kalshi_{hedge_side}_depth"] or pstar is None:
                    continue
                checked += 1
                if _hedge_fillable_taker(r, hedge_side, float(pstar), slip, stake):
                    fill += 1
            frac = round(fill / checked, 3) if checked else None
            by_slip[f"{slip:.2f}"] = frac
            if frac:
                filled_slips.append(slip)
        # true minimum over the grid, so a reordered config can't overstate it
        first_fill_slip = min(filled_slips) if filled_slips else None
        grid.append({"stake": stake, "by_slippage": by_slip,
                     "min_slippage_to_first_fill": first_fill_slip})
    return grid


def compute_gates(rows: list[sqlite3.Row], lcfg: dict[str, Any]) -> dict[str, Any]:
    fee = float(lcfg["kalshi_fee_frac"])
    ev_thr = float(lcfg["net_ev_threshold"])
    slip = float(lcfg["slippage_budget"])
    stake = float(lcfg["trade_stake"])

    total = len(rows)
    # gate (a): edge-moments net of vig+fee
    edge_moments = []
    for r in rows:
        best = _best_value_ev(r)
        if best is None:
            continue
        net_ev = best[0] - fee
        if net_ev >= ev_thr:
            edge_moments.append((r, best[1], net_ev))
    games = {r["event_key"] for r in rows}
    gate_a = {
        "edge_moments": len(edge_moments),
        "rows_with_both_open": sum(1 for r in rows if _best_value_ev(r) is not None),
        "games_seen": len(games),
        "edge_moments_per_game": round(len(edge_moments) / len(games), 3) if games else None,
        "threshold_net_ev": ev_thr, "kalshi_fee_frac": fee,
        "verdict": _verdict(len(edge_moments) > 0, total),
    }

    # gate (b): hedge-fillable as a TAKER (cross the spread now)
    fillable = 0
    checked = 0
    for r, value_side, _ev in edge_moments:
        hedge_side = "away" if value_side == "home" else "home"
        depth_json = r[f"kalshi_{hedge_side}_depth"]
        pstar = r[f"pin_{hedge_side}_pstar"]
        if not depth_json or pstar is None:
            continue
        checked += 1
        if _hedge_fillable_taker(r, hedge_side, float(pstar), slip, stake):
            fillable += 1
    gate_b = {
        "edge_moments_checked": checked, "hedge_fillable": fillable,
        "fillable_fraction": round(fillable / checked, 3) if checked else None,
        "slippage_budget": slip, "hedge_stake": stake,
        "verdict": _verdict(checked > 0, checked, insufficient_if_zero=True),
    }

    # gate (b) sensitivity sweep: taker-fill fraction across slippage x stake
    gate_b_sweep = {
        "grid": _gate_b_sweep(
            edge_moments,
            [float(s) for s in lcfg.get("sweep_slippage_grid", [])],
            [float(s) for s in lcfg.get("sweep_stake_grid", [])],
        ),
        "note": ("Taker-fill fraction per (stake, slippage). 'is there any "
                 "reasonable config where the hedge fills?' Slippage that first "
                 "fills also shows how far off fillability is; if it only fills "
                 "at slippage that exceeds the edge, that config doesn't lock."),
    }

    # gate (c): Pinnacle fair line velocity (|Δ home pstar| per second) per game
    velocities: list[float] = []
    by_game: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        if r["pin_state"] == "OPEN" and r["pin_home_pstar"] is not None:
            by_game.setdefault(r["event_key"], []).append(r)
    for grows in by_game.values():
        grows.sort(key=lambda r: r["ts_utc"])
        for a, b in zip(grows, grows[1:]):
            dt = (_parse_ms(b["ts_utc"]) - _parse_ms(a["ts_utc"])).total_seconds()
            if dt > 0:
                velocities.append(abs(b["pin_home_pstar"] - a["pin_home_pstar"]) / dt)
    T = lcfg.get("leg_in_window_seconds")
    gate_c = {
        "samples": len(velocities),
        "median_drift_per_s": round(statistics.median(velocities), 6) if velocities else None,
        "p90_drift_per_s": round(_pct(velocities, 90), 6) if velocities else None,
        "leg_in_window_seconds": T,
        "note": ("T from placement spike not yet measured; drift reported so gate (c) "
                 "can be evaluated once T is known") if T is None else
                f"projected drift over T={T}s vs lock_floor {lcfg['lock_floor_pct']}",
        "verdict": "INSUFFICIENT_DATA" if not velocities or T is None else "COMPUTED",
    }

    # gate (d): fraction of ticks with all three usable
    both_venues = [r for r in rows if r["hr_state"] != "ABSENT" or r["pin_state"] != "ABSENT"]
    simul = sum(
        1 for r in both_venues
        if r["hr_state"] == "OPEN" and r["pin_state"] == "OPEN" and r["kalshi_status"] == "active"
    )
    denom = len(both_venues)
    frac = round(simul / denom, 3) if denom else None
    gate_d = {
        "live_ticks": denom, "all_three_open": simul, "simultaneous_fraction": frac,
        "target": lcfg["sim_availability_target"],
        "verdict": ("INSUFFICIENT_DATA" if not denom else
                    "PASS" if frac >= lcfg["sim_availability_target"] else "FAIL"),
    }

    # gate (e) crux: of the profitable edge-moments, how many happened while HR
    # was STABLE (legitimately capturable — LIVE_ODDS_INCREASE would not fire)
    # vs MOVING (Over-Ask-blocked). See docs/design/hr_placement_overask_workaround.md.
    lookback = float(lcfg.get("hr_stable_lookback_seconds", 30))
    by_event: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        by_event.setdefault(r["event_key"], []).append(r)
    for lst in by_event.values():
        lst.sort(key=lambda r: r["ts_utc"])
    per_sport: dict[str, dict[str, int]] = {}
    stable_total = 0
    for r, _value_side, _net_ev in edge_moments:
        t = _parse_ms(r["ts_utc"])
        prior = [
            p for p in by_event[r["event_key"]]
            if p["ts_utc"] < r["ts_utc"]
            and 0 <= (t - _parse_ms(p["ts_utc"])).total_seconds() <= lookback
        ]
        stable = _hr_stable_at(r, prior)
        bucket = per_sport.setdefault(r["sport"], {"stable": 0, "moving": 0})
        bucket["stable" if stable else "moving"] += 1
        stable_total += int(stable)
    moving_total = len(edge_moments) - stable_total
    gate_e = {
        "edge_moments": len(edge_moments),
        "stable": stable_total,
        "moving": moving_total,
        "stable_fraction": round(stable_total / len(edge_moments), 3) if edge_moments else None,
        "lookback_seconds": lookback,
        "per_sport": {
            s: {**b, "stable_fraction": round(b["stable"] / (b["stable"] + b["moving"]), 3)
                if (b["stable"] + b["moving"]) else None}
            for s, b in per_sport.items()
        },
        "caveat": (
            "STABLE = HR moneyline unchanged at the collector's ~15s sampling "
            "resolution; HR moves faster than the cadence are invisible, so STABLE "
            "is an UPPER BOUND on true Over-Ask-free capturability. Confirm with an "
            "owner HAR capture of real in-play placements (accept vs Over-Ask)."
        ),
        "verdict": ("INSUFFICIENT_DATA" if not edge_moments else
                    "STABLE_EDGES_PRESENT" if stable_total > 0 else "NO_STABLE_EDGES"),
    }

    # gate (b) MAKER model + balance/hedge-side tagging + dual joint rate.
    # Reuses the ts-sorted `by_event` from gate (e). Answers: is the taker 0/N a
    # heavy-favorite artifact, and does resting a limit order at fair fix it?
    m_offset = float(lcfg.get("maker_offset", 0.01))
    m_window = float(lcfg.get("maker_fill_window_seconds", 60))
    bal_thr = float(lcfg.get("balance_threshold", 0.15))

    def _blank_bucket() -> dict[str, int]:
        return {"n": 0, "taker": 0, "maker": 0}

    by_balance = {"balanced": _blank_bucket(), "lopsided": _blank_bucket()}
    by_hedge = {"favorite": _blank_bucket(), "longshot": _blank_bucket()}
    maker_fillable = taker_checked = 0
    taker_joint = maker_joint = 0
    for r, value_side, _net_ev in edge_moments:
        hedge_side = "away" if value_side == "home" else "home"
        fair = r[f"pin_{hedge_side}_pstar"]
        # skip null hedge-side depth/fair identically to gate (b), so the two
        # blocks' checked-denominators never diverge for the same edge-moment
        if fair is None or not r[f"kalshi_{hedge_side}_depth"]:
            continue
        fair = float(fair)
        taker_checked += 1
        t = _parse_ms(r["ts_utc"])
        later = [
            p for p in by_event[r["event_key"]]
            if p["ts_utc"] > r["ts_utc"]
            and 0 <= (_parse_ms(p["ts_utc"]) - t).total_seconds() <= m_window
        ]
        taker_ok = _hedge_fillable_taker(r, hedge_side, fair, slip, stake)
        maker_ok = _hedge_fillable_maker(r, hedge_side, fair, later, m_offset, stake)
        maker_fillable += int(maker_ok)
        # tags
        balance = "balanced" if abs(float(r["pin_home_pstar"]) - 0.5) <= bal_thr else "lopsided"
        hedge_kind = "favorite" if fair > 0.5 else "longshot"
        for grp, key in ((by_balance, balance), (by_hedge, hedge_kind)):
            grp[key]["n"] += 1
            grp[key]["taker"] += int(taker_ok)
            grp[key]["maker"] += int(maker_ok)
        # joint = profitable (already) AND stable-OPEN-HR AND all-venues AND fillable
        prior = [
            p for p in by_event[r["event_key"]]
            if p["ts_utc"] < r["ts_utc"]
            and 0 <= (t - _parse_ms(p["ts_utc"])).total_seconds() <= lookback
        ]
        stable = _hr_stable_at(r, prior)
        available = (r["hr_state"] == "OPEN" and r["pin_state"] == "OPEN"
                     and r["kalshi_status"] == "active")
        if stable and available and taker_ok:
            taker_joint += 1
        if stable and available and maker_ok:
            maker_joint += 1

    def _frac(num: int, den: int) -> float | None:
        return round(num / den, 3) if den else None

    gate_b_maker = {
        "edge_moments_checked": taker_checked,
        "maker_fillable": maker_fillable,
        "maker_fillable_fraction": _frac(maker_fillable, taker_checked),
        "taker_fillable": fillable,
        "taker_fillable_fraction": _frac(fillable, taker_checked),
        "maker_offset": m_offset, "maker_fill_window_seconds": m_window,
        "by_game_balance": {k: {**v, "taker_frac": _frac(v["taker"], v["n"]),
                                 "maker_frac": _frac(v["maker"], v["n"])}
                            for k, v in by_balance.items()},
        "by_hedge_side": {k: {**v, "taker_frac": _frac(v["taker"], v["n"]),
                              "maker_frac": _frac(v["maker"], v["n"])}
                          for k, v in by_hedge.items()},
        "caveat": (
            "MAKER-FILL IS A PROXY. The collector samples every ~15s and stores "
            "resting depth, not the trade tape, so a 'fill' is inferred when a later "
            "snapshot's hedge-side ask reaches your resting price (fair+offset). This "
            "is approximate in BOTH directions: it can UNDERSTATE (it misses a seller "
            "market-hitting your resting bid without the displayed ask ever crossing) "
            "and OVERSTATE (it ignores queue position and your own order's impact), "
            "and it cannot see intra-tick executions at all. A positive maker signal "
            "is necessary-but-not-sufficient; the true rate needs live placement or "
            "trade-tape data. Like the stable-line fraction, treat as preliminary."
        ),
        "verdict": ("INSUFFICIENT_DATA" if not taker_checked else
                    "MAKER_FIXES_GATE_B" if maker_fillable > fillable and maker_fillable > 0 else
                    "MAKER_ALSO_NEAR_ZERO" if maker_fillable == 0 else "MAKER_PARTIAL"),
    }
    joint_capturable = {
        "edge_moments": len(edge_moments),
        "taker_joint": taker_joint, "taker_joint_fraction": _frac(taker_joint, len(edge_moments)),
        "maker_joint": maker_joint, "maker_joint_fraction": _frac(maker_joint, len(edge_moments)),
        "definition": "profitable(a) AND stable-OPEN-HR(e) AND all-venues(d) AND hedge-fillable(b)",
        "note": ("PRELIMINARY. Sample is only the accumulated live_obs rows (small, "
                 "game-biased). Maker uses the proxy above. This intersection — not "
                 "any single gate — decides viability."),
    }

    return {"rows_analyzed": total, "gate_a_edge": gate_a, "gate_b_liquidity": gate_b,
            "gate_b_maker": gate_b_maker, "gate_b_sweep": gate_b_sweep, "gate_c_leg_in": gate_c,
            "gate_d_availability": gate_d, "gate_e_hr_stability": gate_e,
            "joint_capturable": joint_capturable}


def _verdict(has_signal: bool, n: int, insufficient_if_zero: bool = False) -> str:
    if n == 0 or (insufficient_if_zero and not has_signal and n == 0):
        return "INSUFFICIENT_DATA"
    return "SIGNAL_PRESENT" if has_signal else "NO_SIGNAL"


def _parse_ms(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _pct(values: list[float], pct: float) -> float:
    s = sorted(values)
    k = min(len(s) - 1, int(round((pct / 100.0) * (len(s) - 1))))
    return s[k]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def cmd_collect(args) -> int:
    lcfg = load_live_config(args.config)
    if args.sport:
        lcfg["sports"] = args.sport
    conn = connect_live_db(args.db)
    init_live_db(conn)
    try:
        if args.once:
            rows = collect_once(conn, lcfg, sports_path=args.sports)
            print(f"collected {len(rows)} live_obs rows into {args.db}")
            return 0
        cadence = max(1, int(lcfg["cadence_seconds"]))
        deadline = time.monotonic() + args.duration if args.duration else None
        hr_backoff: dict[str, Any] = {}  # HR-read backoff state across passes
        while deadline is None or time.monotonic() < deadline:
            rows = collect_once(conn, lcfg, sports_path=args.sports, hr_backoff=hr_backoff)
            print(f"{_now_iso_ms()} collected {len(rows)} rows")
            time.sleep(cadence)
    finally:
        conn.close()
    return 0


def cmd_analyze(args) -> int:
    # Audit H4 fix (2026-07-07): analyze is a pure read — open mode=ro and
    # fail loudly on a missing DB. The old path (connect + init_live_db)
    # silently created an empty DB on a wrong cwd, which would read as
    # rows_analyzed=0 / A1 STOP on the decision date regardless of real data.
    lcfg = load_live_config(args.config)
    if not Path(args.db).exists():
        raise SystemExit(
            f"analyze: DB not found: {args.db} — wrong directory? "
            "analyze never creates a DB.")
    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM live_obs").fetchall()
    finally:
        conn.close()
    result = compute_gates(rows, lcfg)
    print(json.dumps(result, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase-1 live in-play odds collector (read-only, isolated).")
    sub = parser.add_subparsers(dest="command", required=True)

    c = sub.add_parser("collect", help="collect live_obs rows")
    c.add_argument("--db", default=LIVE_DB_PATH)
    c.add_argument("--config", default=LIVE_CONFIG_PATH)
    c.add_argument("--sports", default=DEFAULT_SPORTS_PATH)
    c.add_argument("--sport", action="append", help="sport key (repeatable)")
    c.add_argument("--once", action="store_true")
    c.add_argument("--duration", type=float, default=0.0, help="seconds to run (0 = forever)")
    c.set_defaults(func=cmd_collect)

    a = sub.add_parser("analyze", help="compute gates (a)-(d) from accumulated rows")
    a.add_argument("--db", default=LIVE_DB_PATH)
    a.add_argument("--config", default=LIVE_CONFIG_PATH)
    a.set_defaults(func=cmd_analyze)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
