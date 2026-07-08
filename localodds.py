"""Self-hosted local odds feed.

Collects moneyline (h2h) odds directly from the sportsbooks' own public,
pre-authentication web frontends and normalizes them into the exact The Odds
API v4 event-array shape that ``fetcher.py`` already consumes. This lets the
poller source odds locally instead of paying The Odds API per request.

Scope (owner-authorized, see AGENTS.md / the build brief):
  * Only public, pre-login odds each site's own frontend already serves.
  * Moneyline only, for the gated sports in ``sports.json``.
  * No betting-account login, no credentials, no bet placement.

Per-source status (honest coverage — see ``docs/design/local_odds_feed.md``):
  * pinnacle    — guest Arcadia JSON API (American odds).      Verified live: MLB.
  * hardrockbet — Amelco ``betSync`` GraphQL + root-ladder.    Verified live: MLB.
  * fanduel     — public sbapi content-managed-page (decimal). Optional/secondary.
  * draftkings  — public v5 eventgroups; Akamai-blocked from a US datacenter IP,
                  needs an owner-supplied residential/proxy egress. Off by default.

The two make-or-break sources for the strategy are Pinnacle (fair-value
referee) and Hard Rock (candidate finder); both are on by default. FanDuel and
DraftKings are extra confirmation books and are opt-in.
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import requests

import tennis as T
from db import DEFAULT_DB_PATH, connect_db, init_db, insert_snapshot, log_fetch, utc_now_iso
from matching import DEFAULT_SPORTS_PATH, load_sports


# Debug-level only (silent unless the operator enables logging), so it never
# disturbs the poller's output — used to make skipped events visible when a
# book lists a game whose teams do not resolve (e.g. Summer League split-squad
# "Golden State Warriors Blue/Gold", select teams, or empty participant rows).
logger = logging.getLogger("localodds")


# ---------------------------------------------------------------------------
# Per-sport source identifiers.
#
# Pinnacle league ids and the Hard Rock competition labels below were harvested
# live from the public frontends on 2026-07-05. MLB is in season and was
# verified end-to-end; the WNBA/CFL/NFL ids are wired the same generalized way
# and activate when those leagues have listed games. All of these are override-
# able from config (``localodds.sports``) without a code change.
# ---------------------------------------------------------------------------
SPORT_SOURCES: dict[str, dict[str, Any]] = {
    "baseball_mlb": {
        "pinnacle_league": 246,
        "hr_sport": "BASEBALL",
        "hr_comp": "MLB",
        "fanduel_page": "mlb",
    },
    "basketball_wnba": {
        "pinnacle_league": 578,
        "hr_sport": "BASKETBALL",
        "hr_comp": "WNBA",
        "fanduel_page": "wnba",
    },
    "basketball_nba_summer": {
        # NBA Summer League (Las Vegas / California Classic). Wired like WNBA.
        # Pinnacle league id 197215 and Hard Rock compName "NBA Summer League"
        # confirmed live 2026-07-05. No fanduel_page: FanDuel has no dedicated
        # Summer League content page (all slugs 404); the league only appears as
        # a competition inside the shared "nba" page, which the page-level
        # adapter cannot isolate from regular-season NBA, so FanDuel is omitted
        # for this sport rather than risk pulling regular-season games.
        "pinnacle_league": 197215,
        "hr_sport": "BASKETBALL",
        "hr_comp": "NBA Summer League",
        # Pinnacle nests the Summer League game as a CHILD matchup: the bettable
        # matchup (2 home/away participants + a period-0 moneyline) points at a
        # parent grouping/scoreboard node that itself carries no market
        # (hasMarkets=false). The other four sports list real games top-level
        # (parentId=None) with children being props/alternates, so their
        # parentId skip stays on. This opt-in (Summer League only) lets
        # fetch_pinnacle keep child matchups; the 2-home/away + period-0
        # moneyline requirements still gate out non-game children.
        "pinnacle_allow_child_matchups": True,
    },
    "tennis_atp": {
        # Main-tour ATP singles (tour stops + majors). SHADOW measurement sport
        # added 2026-07-06 after the GATE 0 referee test passed (see
        # docs/status/tennis_gate0_findings.md). Tennis has no static roster and
        # no stable Pinnacle league id (ids churn per ROUND), so instead of
        # pinnacle_league it uses the sport-level endpoint via pinnacle_sport
        # and classifies matchups by league NAME; players resolve through
        # tennis.resolve_player (exact full-name identity, fail-closed), not
        # resolve_team. No fanduel_page: tennis is out of scope for FanDuel.
        "pinnacle_sport": 33,
        "hr_sport": "TENNIS",
    },
    "tennis_wta": {
        # Main-tour WTA singles. Same sport-level fetch as tennis_atp (one
        # Pinnacle pass covers both keys); split into its own key because it
        # has its own Kalshi series (KXWTAMATCH vs KXATPMATCH) and tour filter.
        "pinnacle_sport": 33,
        "hr_sport": "TENNIS",
    },
    "americanfootball_cfl": {
        "pinnacle_league": 876,
        "hr_sport": "AMERICANFOOTBALL",
        "hr_comp": "CFL",
        "fanduel_page": "cfl",
    },
    "americanfootball_nfl": {
        "pinnacle_league": 889,
        "hr_sport": "AMERICANFOOTBALL",
        "hr_comp": "NFL",
        "fanduel_page": "nfl",
    },
}

# A public, static, pre-auth key embedded in Pinnacle's own web frontend (not a
# user credential). Override via config if Pinnacle rotates it.
PINNACLE_GUEST_KEY = "CmX2KcMrXuFmNg6YFbmTxE0y9CIrOi0R"

# Same US Eastern offsets matching.py uses; date bucketing for the cross-book
# join must line up with how Kalshi tickers are matched downstream.
EASTERN_OFFSETS_HOURS = (4, 5)

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36"
)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SourceConfig:
    enabled: bool
    proxy: str = ""
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LocalOddsConfig:
    sources: dict[str, SourceConfig]
    cache_ttl_minutes: float = 20.0
    min_interval_seconds: float = 15.0
    timeout_seconds: float = 30.0
    sport_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)


# Books that are reachable, pre-auth, and free of a residential-IP requirement
# from a typical US host are on by default. DraftKings is Akamai-blocked from a
# datacenter IP, so it is off until the owner points it at a proxy egress.
_DEFAULT_SOURCE_ENABLED = {
    "pinnacle": True,
    "hardrockbet": True,
    "fanduel": False,
    "draftkings": False,
}


def load_localodds_config(path: str | Path = "config.json") -> LocalOddsConfig:
    raw: dict[str, Any] = {}
    config_path = Path(path)
    if config_path.exists():
        loaded = json.loads(config_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw = loaded.get("localodds") or {}
    sources_raw = raw.get("sources") or {}
    sources: dict[str, SourceConfig] = {}
    for name, default_enabled in _DEFAULT_SOURCE_ENABLED.items():
        entry = sources_raw.get(name) or {}
        sources[name] = SourceConfig(
            enabled=bool(entry.get("enabled", default_enabled)),
            proxy=str(entry.get("proxy") or ""),
            options={k: v for k, v in entry.items() if k not in ("enabled", "proxy")},
        )
    return LocalOddsConfig(
        sources=sources,
        cache_ttl_minutes=float(raw.get("cache_ttl_minutes", 20.0)),
        min_interval_seconds=float(raw.get("min_interval_seconds", 15.0)),
        timeout_seconds=float(raw.get("timeout_seconds", 30.0)),
        sport_overrides=raw.get("sports") or {},
    )


def sport_source_ids(sport_key: str, cfg: LocalOddsConfig) -> dict[str, Any]:
    base = dict(SPORT_SOURCES.get(sport_key) or {})
    base.update(cfg.sport_overrides.get(sport_key) or {})
    return base


# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------
def american_to_decimal(price: float) -> float:
    price = float(price)
    if price == 0:
        raise ValueError("american odds cannot be 0")
    if price > 0:
        return 1.0 + price / 100.0
    return 1.0 + 100.0 / abs(price)


def _team_index(teams: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """Return (canonical full-name per code, resolver support).

    ``teams`` maps full team name -> code. Multiple full names can share a code
    (e.g. "Athletics"/"Oakland Athletics" -> ATH); the canonical is the
    shortest then alphabetically-first, and is always a valid key in ``teams``
    so downstream Kalshi matching still resolves it.
    """
    canonical: dict[str, str] = {}
    for full, code in teams.items():
        cur = canonical.get(code)
        if cur is None or (len(full), full) < (len(cur), cur):
            canonical[code] = full
    return canonical, teams


def resolve_team(name: str, teams: dict[str, str]) -> str | None:
    """Resolve a book's team label to the sport's team code.

    Pinnacle/FanDuel emit full names (exact match). Hard Rock emits nicknames
    ("Mariners", "Blue Jays") which are a unique suffix of exactly one full
    name within a league.
    """
    if not name:
        return None
    if name in teams:
        return teams[name]
    lowered = name.strip().lower()
    hits = {
        code
        for full, code in teams.items()
        if full.lower() == lowered or full.lower().endswith(" " + lowered)
    }
    if len(hits) == 1:
        return next(iter(hits))
    return None


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _eastern_date(commence_utc: datetime) -> str:
    # the earlier Eastern offset gives the calendar date a US listing carries
    return (commence_utc - timedelta(hours=EASTERN_OFFSETS_HOURS[0])).date().isoformat()


@dataclass
class BookEvent:
    """One book's moneyline for one game, teams resolved to codes."""

    sport_key: str
    commence_time: str  # ISO-8601 Z
    home_code: str
    away_code: str
    book_key: str
    outcomes: dict[str, float]  # code -> decimal price
    last_update: str


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------
class SourceError(RuntimeError):
    """A source could not be collected; caller isolates and falls back to cache."""


def _session_kwargs(source_cfg: SourceConfig, timeout: float) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"timeout": timeout, "headers": {"User-Agent": _UA}}
    if source_cfg.proxy:
        kwargs["proxies"] = {"http": source_cfg.proxy, "https": source_cfg.proxy}
    return kwargs


def fetch_pinnacle(
    sport_keys: list[str],
    teams_by_sport: dict[str, dict[str, str]],
    source_cfg: SourceConfig,
    cfg: LocalOddsConfig,
    session: Any = requests,
    now: datetime | None = None,
) -> list[BookEvent]:
    now = now or datetime.now(timezone.utc)
    opts = source_cfg.options
    base = str(opts.get("base_url") or "https://guest.api.arcadia.pinnacle.com").rstrip("/")
    key = str(opts.get("api_key") or PINNACLE_GUEST_KEY)
    req = _session_kwargs(source_cfg, cfg.timeout_seconds)
    req["headers"] = {**req["headers"], "X-API-Key": key, "Referer": "https://www.pinnacle.com/"}
    events: list[BookEvent] = []
    failures: list[str] = []
    succeeded = 0
    for sport_key in sport_keys:
        ids = sport_source_ids(sport_key, cfg)
        if ids.get("pinnacle_sport"):
            continue  # tennis: handled by the sport-level pass below
        league = ids.get("pinnacle_league")
        if not league:
            continue
        teams = teams_by_sport.get(sport_key) or {}
        # Summer League nests the bettable game under a market-less parent node;
        # opt that sport (only) into keeping child matchups. The four working
        # sports leave this off, so their parentId skip is unchanged.
        allow_child = bool(ids.get("pinnacle_allow_child_matchups"))
        # Audit M8(c) (2026-07-07): one bad league id must degrade THAT league
        # only — fail-closed per league, fail-open across leagues. Previously
        # a single league error aborted the whole Pinnacle fetch, blinding the
        # referee for every sport at once.
        try:
            matchups = _pinnacle_get(session, f"{base}/0.1/leagues/{league}/matchups?brandId=0", req)
            markets = _pinnacle_get(session, f"{base}/0.1/leagues/{league}/markets/straight", req)
        except SourceError as exc:
            failures.append(f"{sport_key}: {exc}")
            logger.warning("pinnacle league fetch failed for %s (league %s): %s",
                           sport_key, league, exc)
            continue
        succeeded += 1
        ml_by_matchup = {
            m.get("matchupId"): m
            for m in markets
            if m.get("type") == "moneyline" and m.get("period") == 0
        }
        for mu in matchups:
            if mu.get("units") != "Regular":
                continue
            if mu.get("parentId") is not None and not allow_child:
                continue
            parts = mu.get("participants") or []
            aligns = {p.get("alignment") for p in parts}
            if len(parts) != 2 or aligns != {"home", "away"}:
                continue
            market = ml_by_matchup.get(mu.get("id"))
            if not market:
                continue
            by_align = {p.get("alignment"): p.get("name") for p in parts}
            home_code = resolve_team(str(by_align.get("home")), teams)
            away_code = resolve_team(str(by_align.get("away")), teams)
            if not home_code or not away_code:
                continue
            outcomes: dict[str, float] = {}
            for price in market.get("prices", []):
                designation = price.get("designation")
                code = home_code if designation == "home" else away_code if designation == "away" else None
                if code is None or price.get("price") is None:
                    continue
                try:
                    outcomes[code] = american_to_decimal(price["price"])
                except ValueError:
                    continue
            if len(outcomes) != 2:
                continue
            events.append(
                BookEvent(
                    sport_key=sport_key,
                    commence_time=_iso_z(_parse_iso(mu["startTime"])),
                    home_code=home_code,
                    away_code=away_code,
                    book_key="pinnacle",
                    outcomes=outcomes,
                    last_update=_iso_z(now),
                )
            )
    tennis_requested = any(
        sport_source_ids(k, cfg).get("pinnacle_sport") for k in sport_keys
    )
    if tennis_requested:
        # same isolation for the tennis sport-level pass (one unit: its
        # league ids churn per round, so it is fetched per sport id, not
        # per league)
        try:
            events.extend(_fetch_pinnacle_tennis(sport_keys, cfg, session, req, base, now))
            succeeded += 1
        except SourceError as exc:
            failures.append(f"tennis: {exc}")
            logger.warning("pinnacle tennis fetch failed: %s", exc)
    if failures and not succeeded:
        # every requested league failed: that is a SOURCE failure — surface it
        # so the collector falls back to cache instead of caching emptiness
        raise SourceError("all pinnacle league fetches failed: " + "; ".join(failures))
    return events


def _fetch_pinnacle_tennis(
    sport_keys: list[str],
    cfg: LocalOddsConfig,
    session: Any,
    req: dict[str, Any],
    base: str,
    now: datetime,
) -> list[BookEvent]:
    """Pre-game main-tour tennis via Pinnacle's SPORT-level endpoint.

    Tennis league ids churn per round ("ATP Wimbledon - R16" and "- QF" are
    different ids), so the per-league fetch model cannot work. One sport-level
    pass (2 requests) covers every tennis key; matchups classify to a key by
    league NAME. Pre-game = top-level (parentId None) and not isLive — in-play
    tennis re-nests as a child matchup, which the live collector reads instead.
    """
    requested: dict[str, int] = {}
    for sport_key in sport_keys:
        sport_id = sport_source_ids(sport_key, cfg).get("pinnacle_sport")
        if sport_id:
            requested[sport_key] = int(sport_id)
    if not requested:
        return []
    events: list[BookEvent] = []
    for sport_id in sorted(set(requested.values())):
        matchups = _pinnacle_get(session, f"{base}/0.1/sports/{sport_id}/matchups?brandId=0", req)
        markets = _pinnacle_get(session, f"{base}/0.1/sports/{sport_id}/markets/straight", req)
        ml_by_matchup = {
            m.get("matchupId"): m
            for m in markets
            if m.get("type") == "moneyline" and m.get("period") == 0
        }
        for mu in matchups:
            resolved = T.pinnacle_singles_matchup(mu)
            if resolved is None:
                if mu.get("units") == "Sets" and mu.get("parentId") is None:
                    logger.debug(
                        "pinnacle tennis: skipped matchup %r - not main-tour singles %r",
                        (mu.get("league") or {}).get("name"),
                        [p.get("name") for p in mu.get("participants") or []],
                    )
                continue
            sport_key, home_code, away_code = resolved
            if sport_key not in requested:
                continue
            if mu.get("parentId") is not None or mu.get("isLive"):
                continue  # in-play (child) matchups belong to the live collector
            market = ml_by_matchup.get(mu.get("id"))
            if not market or not mu.get("startTime"):
                continue
            outcomes: dict[str, float] = {}
            for price in market.get("prices", []):
                designation = price.get("designation")
                code = home_code if designation == "home" else away_code if designation == "away" else None
                if code is None or price.get("price") is None:
                    continue
                try:
                    outcomes[code] = american_to_decimal(price["price"])
                except ValueError:
                    continue
            if len(outcomes) != 2:
                continue
            events.append(
                BookEvent(
                    sport_key=sport_key,
                    commence_time=_iso_z(_parse_iso(mu["startTime"])),
                    home_code=home_code,
                    away_code=away_code,
                    book_key="pinnacle",
                    outcomes=outcomes,
                    last_update=_iso_z(now),
                )
            )
    return _dedupe_tennis_events(events)


def _dedupe_tennis_events(events: list[BookEvent]) -> list[BookEvent]:
    """Fail-closed pair-key guard for tennis (players have no fixed roster).

    Within one book's slate, the same (sport, player-pair, Eastern date) key
    appearing more than once is either a duplicate listing of the same match
    (identical commence time — keep the first, mirroring the team sports'
    main/alternate-node handling) or an ambiguity (two matchups, different
    times, same two names — e.g. a name collision). Ambiguity would let one
    book's match merge against the other's DIFFERENT match and fabricate an
    edge, so all copies are dropped (debug log)."""
    grouped: dict[tuple[str, frozenset[str], str], list[BookEvent]] = {}
    for be in events:
        if not T.is_tennis(be.sport_key):
            continue
        key = (be.sport_key, frozenset({be.home_code, be.away_code}),
               _eastern_date(_parse_iso(be.commence_time)))
        grouped.setdefault(key, []).append(be)
    keep: list[BookEvent] = [be for be in events if not T.is_tennis(be.sport_key)]
    for key, group in grouped.items():
        if len(group) == 1 or len({be.commence_time for be in group}) == 1:
            keep.append(group[0])
        else:
            logger.debug("tennis: dropped ambiguous pair key %r (%d matchups, differing times)",
                         key, len(group))
    keep.sort(key=lambda be: (be.sport_key, be.commence_time, be.home_code))
    return keep


def _pinnacle_get(session: Any, url: str, req: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        resp = session.get(url, **req)
        resp.raise_for_status()
        data = json.loads(resp.text)
    except Exception as exc:  # noqa: BLE001 - normalized to SourceError for isolation
        raise SourceError(f"pinnacle GET failed: {exc}") from exc
    if not isinstance(data, list):
        raise SourceError("pinnacle response was not a JSON array")
    return data


def fetch_hardrock(
    sport_keys: list[str],
    teams_by_sport: dict[str, dict[str, str]],
    source_cfg: SourceConfig,
    cfg: LocalOddsConfig,
    session: Any = requests,
    now: datetime | None = None,
) -> list[BookEvent]:
    now = now or datetime.now(timezone.utc)
    opts = source_cfg.options
    graphql_url = str(
        opts.get("graphql_url")
        or "https://api.hardrocksportsbook.com/java-graphql/graphql"
    )
    ladder_url = str(
        opts.get("ladder_url")
        or "https://api.hardrocksportsbook.com/sportsbook/v1/api/getRootLadder"
    )
    variables_base = {
        "channel": str(opts.get("channel") or "INTERNET"),
        "segment": str(opts.get("segment") or "XX"),
        "region": str(opts.get("region") or "us"),
        "language": str(opts.get("language") or "enus"),
    }
    req = _session_kwargs(source_cfg, cfg.timeout_seconds)
    ladder = _hardrock_ladder(session, ladder_url, req)

    events: list[BookEvent] = []
    # group requested sports by the Hard Rock sport filter so each backend sport
    # is queried once, then split back out by competition label
    by_hr_sport: dict[str, list[str]] = {}
    for sport_key in sport_keys:
        hr_sport = sport_source_ids(sport_key, cfg).get("hr_sport")
        if hr_sport:
            by_hr_sport.setdefault(str(hr_sport), []).append(sport_key)

    for hr_sport, keys in by_hr_sport.items():
        data = _hardrock_events(session, graphql_url, req, {**variables_base, "sports": [hr_sport]})
        comp_to_sport = {
            str(sport_source_ids(k, cfg).get("hr_comp")): k
            for k in keys
            if sport_source_ids(k, cfg).get("hr_comp")
        }
        tennis_keys = [k for k in keys if T.is_tennis(k)]
        for ev in data:
            sport_key = comp_to_sport.get(str(ev.get("compName")))
            tennis_players: tuple[str, str] | None = None
            if not sport_key and tennis_keys:
                # tennis has no single hr_comp label: comps are per tournament
                # ("Wimbledon Men's Singles", "ATP <City>"); classify + resolve
                # players fail-closed. Non-main-tour tiers (ITF / Challenger /
                # UTR / 125 / doubles) and outrights (empty participants)
                # return None and are skipped like any unresolved event.
                resolved = T.hardrock_singles_event(ev)
                if resolved and resolved[0] in tennis_keys:
                    sport_key = resolved[0]
                    tennis_players = (resolved[1], resolved[2])
            if not sport_key:
                continue
            if ev.get("inplay"):
                continue
            teams = teams_by_sport.get(sport_key) or {}
            if tennis_players:
                home_code, away_code = tennis_players
            else:
                parts = {p.get("position"): p.get("name") for p in ev.get("participants") or []}
                # Hard Rock lists home (position 0) then away (position 1)
                home_code = resolve_team(str(parts.get(0)), teams)
                away_code = resolve_team(str(parts.get(1)), teams)
            if not home_code or not away_code:
                # Skip (never misresolve) any event whose two teams don't both
                # map to a franchise: Summer League split-squads ("Golden State
                # Warriors Blue/Gold"), select/exhibition teams, or empty rows.
                # Logged at debug so the drop is visible without touching output.
                logger.debug(
                    "hardrock %s: skipped event %r - unresolved team(s) %r",
                    sport_key,
                    ev.get("name"),
                    [p.get("name") for p in ev.get("participants") or []],
                )
                continue
            market = _hardrock_moneyline(ev.get("markets") or [])
            if not market:
                continue
            outcomes: dict[str, float] = {}
            for sel in market.get("selection") or []:
                if tennis_players:
                    code = T.resolve_player(sel.get("name"))
                    if code not in (home_code, away_code):
                        code = None
                else:
                    code = resolve_team(str(sel.get("name")), teams)
                entry = ladder.get(sel.get("rootIdx"))
                if code is None or entry is None:
                    continue
                outcomes[code] = entry
            if len(outcomes) != 2:
                continue
            commence = datetime.fromtimestamp(float(ev["eventTime"]) / 1000.0, tz=timezone.utc)
            events.append(
                BookEvent(
                    sport_key=sport_key,
                    commence_time=_iso_z(commence),
                    home_code=home_code,
                    away_code=away_code,
                    book_key="hardrockbet",
                    outcomes=outcomes,
                    last_update=_iso_z(now),
                )
            )
    return _dedupe_tennis_events(events)


def _hardrock_ladder(session: Any, url: str, req: dict[str, Any]) -> dict[int, float]:
    try:
        resp = session.get(url, **req)
        resp.raise_for_status()
        data = json.loads(resp.text)
    except Exception as exc:  # noqa: BLE001
        raise SourceError(f"hardrock ladder GET failed: {exc}") from exc
    rows = (data.get("PriceAdjustmentDetailsResponse") or {}).get("rootLadder") or data.get("rootLadder")
    if not isinstance(rows, list):
        raise SourceError("hardrock ladder missing rootLadder")
    ladder: dict[int, float] = {}
    for row in rows:
        try:
            ladder[int(row["rootIndex"])] = float(row["decimal"])
        except (KeyError, TypeError, ValueError):
            continue
    if not ladder:
        raise SourceError("hardrock ladder empty")
    return ladder


_HR_QUERY = (
    "query betSync($channel: String!, $segment: String, $region: String, "
    "$language: String, $sports: [String]) { "
    "betSync(channel: $channel, cmsSegment: $segment, region: $region, language: $language) { "
    "events(sports: $sports) { data { id compName eventTime sport inplay name "
    "participants { name position } "
    "markets { id name type subtype state selection { id name type rootIdx } } } count } } }"
)


def _hardrock_events(
    session: Any, url: str, req: dict[str, Any], variables: dict[str, Any]
) -> list[dict[str, Any]]:
    body = {"query": _HR_QUERY, "variables": variables}
    headers = {
        **req["headers"],
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Origin": "https://app.hardrock.bet",
        "Referer": "https://app.hardrock.bet/",
    }
    post_kwargs = {k: v for k, v in req.items() if k != "headers"}
    try:
        resp = session.post(url, json=body, headers=headers, **post_kwargs)
        resp.raise_for_status()
        data = json.loads(resp.text)
    except Exception as exc:  # noqa: BLE001
        raise SourceError(f"hardrock graphql POST failed: {exc}") from exc
    try:
        return list(data["data"]["betSync"]["events"]["data"] or [])
    except (KeyError, TypeError) as exc:
        raise SourceError(f"hardrock graphql shape unexpected: {exc}") from exc


def _hardrock_moneyline(markets: list[dict[str, Any]]) -> dict[str, Any] | None:
    for market in markets:
        mtype = str(market.get("type") or "")
        # full-game moneyline: e.g. BASEBALL:FTEI:ML, subtype "M", two selections
        if mtype.endswith(":ML") and str(market.get("subtype")) == "M":
            sels = market.get("selection") or []
            if len(sels) == 2 and str(market.get("state") or "OPEN").upper() == "OPEN":
                return market
    return None


def fetch_fanduel(
    sport_keys: list[str],
    teams_by_sport: dict[str, dict[str, str]],
    source_cfg: SourceConfig,
    cfg: LocalOddsConfig,
    session: Any = requests,
    now: datetime | None = None,
) -> list[BookEvent]:
    now = now or datetime.now(timezone.utc)
    opts = source_cfg.options
    base = str(opts.get("base_url") or "https://sbapi.nj.sportsbook.fanduel.com").rstrip("/")
    api_key = str(opts.get("api_key") or "FhMFpcPWXMeyZxOx")
    req = _session_kwargs(source_cfg, cfg.timeout_seconds)
    req["headers"] = {
        **req["headers"],
        "Accept": "application/json",
        "Referer": "https://sportsbook.fanduel.com/",
    }
    events: list[BookEvent] = []
    for sport_key in sport_keys:
        page = sport_source_ids(sport_key, cfg).get("fanduel_page")
        if not page:
            continue
        teams = teams_by_sport.get(sport_key) or {}
        url = (
            f"{base}/api/content-managed-page?page=CUSTOM&customPageId={page}"
            f"&_ak={api_key}&timezone=America%2FNew_York"
        )
        try:
            resp = session.get(url, **req)
            resp.raise_for_status()
            data = json.loads(resp.text)
        except Exception as exc:  # noqa: BLE001
            raise SourceError(f"fanduel GET failed for {sport_key}: {exc}") from exc
        att = data.get("attachments") or {}
        ev_by_id = att.get("events") or {}
        for market in (att.get("markets") or {}).values():
            if market.get("marketType") != "MONEY_LINE":
                continue
            ev = ev_by_id.get(str(market.get("eventId")))
            if not ev or not ev.get("openDate"):
                continue
            commence = _parse_iso(ev["openDate"])
            # FanDuel's content-managed page keeps in-play games live with
            # degenerate in-play prices (e.g. 31.0/1.002); Pinnacle and Hard
            # Rock drop them at the source. Skip games that have already
            # started so every book contributes pre-game moneylines only.
            if commence <= now:
                continue
            outcomes: dict[str, float] = {}
            home_code = away_code = None
            for runner in market.get("runners") or []:
                code = resolve_team(str(runner.get("runnerName")), teams)
                dec = (((runner.get("winRunnerOdds") or {}).get("trueOdds") or {}).get("decimalOdds") or {}).get("decimalOdds")
                if code is None or dec is None:
                    continue
                outcomes[code] = float(dec)
                side = ((runner.get("result") or {}).get("type") or "").upper()
                if side == "HOME":
                    home_code = code
                elif side == "AWAY":
                    away_code = code
            if len(outcomes) != 2 or not home_code or not away_code:
                continue
            events.append(
                BookEvent(
                    sport_key=sport_key,
                    commence_time=_iso_z(commence),
                    home_code=home_code,
                    away_code=away_code,
                    book_key="fanduel",
                    outcomes=outcomes,
                    last_update=_iso_z(now),
                )
            )
    return events


def fetch_draftkings(
    sport_keys: list[str],
    teams_by_sport: dict[str, dict[str, str]],
    source_cfg: SourceConfig,
    cfg: LocalOddsConfig,
    session: Any = requests,
    now: datetime | None = None,
) -> list[BookEvent]:
    """DraftKings public v5 eventgroups adapter.

    Reachable JSON shape, but the endpoint is Akamai bot-protected and returns
    403 from datacenter IPs. It only produces data through an owner-supplied
    residential/proxy egress (``localodds.sources.draftkings.proxy``); left off
    by default so a guaranteed block never masquerades as coverage.
    """
    now = now or datetime.now(timezone.utc)
    opts = source_cfg.options
    base = str(opts.get("base_url") or "https://sportsbook.draftkings.com").rstrip("/")
    groups = opts.get("event_groups") or {
        "baseball_mlb": 84240,
    }
    req = _session_kwargs(source_cfg, cfg.timeout_seconds)
    req["headers"] = {**req["headers"], "Accept": "application/json"}
    events: list[BookEvent] = []
    for sport_key in sport_keys:
        group = groups.get(sport_key)
        if not group:
            continue
        teams = teams_by_sport.get(sport_key) or {}
        url = f"{base}/sites/US-SB/api/v5/eventgroups/{group}?format=json"
        try:
            resp = session.get(url, **req)
            resp.raise_for_status()
            data = json.loads(resp.text)
        except Exception as exc:  # noqa: BLE001
            raise SourceError(f"draftkings GET failed for {sport_key}: {exc}") from exc
        events.extend(_draftkings_parse(data, sport_key, teams, now))
    return events


def _draftkings_parse(
    data: dict[str, Any], sport_key: str, teams: dict[str, str], now: datetime
) -> list[BookEvent]:
    eg = data.get("eventGroup") or {}
    events_by_id = {str(e.get("eventId")): e for e in eg.get("events") or []}
    out: list[BookEvent] = []
    for cat in eg.get("offerCategories") or []:
        if (cat.get("name") or "").lower() not in ("game lines", "popular"):
            continue
        for sub in cat.get("offerSubcategoryDescriptors") or []:
            subcat = sub.get("offerSubcategory") or {}
            for offer_group in subcat.get("offers") or []:
                for offer in offer_group:
                    if (offer.get("label") or "").lower() not in ("moneyline", "money line"):
                        continue
                    ev = events_by_id.get(str(offer.get("eventId")))
                    if not ev or not ev.get("startDate"):
                        continue
                    home_name = ev.get("teamName2") or ev.get("homeTeamName")
                    away_name = ev.get("teamName1") or ev.get("awayTeamName")
                    home_code = resolve_team(str(home_name), teams)
                    away_code = resolve_team(str(away_name), teams)
                    if not home_code or not away_code:
                        continue
                    outcomes: dict[str, float] = {}
                    for oc in offer.get("outcomes") or []:
                        code = resolve_team(str(oc.get("label")), teams)
                        odds = oc.get("oddsDecimal") or oc.get("oddsAmerican")
                        if code is None or odds is None:
                            continue
                        try:
                            dec = float(odds) if oc.get("oddsDecimal") else american_to_decimal(float(odds))
                        except ValueError:
                            continue
                        outcomes[code] = dec
                    if len(outcomes) != 2:
                        continue
                    out.append(
                        BookEvent(
                            sport_key=sport_key,
                            commence_time=_iso_z(_parse_iso(ev["startDate"])),
                            home_code=home_code,
                            away_code=away_code,
                            book_key="draftkings",
                            outcomes=outcomes,
                            last_update=_iso_z(now),
                        )
                    )
    return out


ADAPTERS: dict[str, Callable[..., list[BookEvent]]] = {
    "pinnacle": fetch_pinnacle,
    "hardrockbet": fetch_hardrock,
    "fanduel": fetch_fanduel,
    "draftkings": fetch_draftkings,
}

_BOOK_TITLES = {
    "pinnacle": "Pinnacle",
    "hardrockbet": "Hard Rock Bet",
    "fanduel": "FanDuel",
    "draftkings": "DraftKings",
}


# ---------------------------------------------------------------------------
# Merge — assemble the Odds-API-shaped event array
# ---------------------------------------------------------------------------
def merge_events(
    book_events: list[BookEvent],
    teams_by_sport: dict[str, dict[str, str]],
) -> list[dict[str, Any]]:
    """Group per-book moneylines into The Odds API v4 event objects.

    Cross-book join key: (sport, away_code, home_code, Eastern date). Within a
    bucket, events are clustered by commence time (<=90 min apart) so a
    doubleheader stays two events while the same game from different books
    merges into one. Outcome names are rewritten to the sport's canonical full
    team name so downstream string matching lines up exactly across books.
    """
    canon_by_sport = {
        sport: _team_index(teams)[0] for sport, teams in teams_by_sport.items()
    }
    buckets: dict[tuple[str, str, str, str], list[BookEvent]] = {}
    for be in book_events:
        key = (be.sport_key, be.away_code, be.home_code, _eastern_date(_parse_iso(be.commence_time)))
        buckets.setdefault(key, []).append(be)

    merged: list[dict[str, Any]] = []
    for (sport_key, away_code, home_code, _date), group in buckets.items():
        canon = canon_by_sport.get(sport_key, {})
        home_name = canon.get(home_code, home_code)
        away_name = canon.get(away_code, away_code)
        # TENNIS: a pair plays at most once per Eastern date, but the books
        # disagree on start time by HOURS (Pinnacle posts the session-start
        # placeholder, e.g. Wimbledon 09:00Z, while Hard Rock posts the
        # estimated actual start of the sequenced match) — so the doubleheader
        # window would wrongly split one match into two events. Same pair +
        # same date = same match: cluster the whole day.
        window = 24.0 * 60 if T.is_tennis(sport_key) else 90.0
        for cluster in _cluster_by_time(group, window_minutes=window):
            times = {be.book_key: be.commence_time for be in cluster}
            if T.is_tennis(sport_key):
                # Hard Rock's estimated start tracks the real (sequenced)
                # start; Pinnacle's placeholder can be hours early
                commence = times.get("hardrockbet") or times.get("pinnacle") or sorted(times.values())[0]
            else:
                # Pinnacle's commence time is the reference when present
                commence = times.get("pinnacle") or sorted(times.values())[0]
            bookmakers = []
            for be in sorted(cluster, key=lambda b: b.book_key):
                outcomes = [
                    {"name": home_name, "price": round(be.outcomes[home_code], 6)},
                    {"name": away_name, "price": round(be.outcomes[away_code], 6)},
                ]
                bookmakers.append(
                    {
                        "key": be.book_key,
                        "title": _BOOK_TITLES.get(be.book_key, be.book_key),
                        "last_update": be.last_update,
                        "markets": [
                            {"key": "h2h", "last_update": be.last_update, "outcomes": outcomes}
                        ],
                    }
                )
            event_id = _event_id(sport_key, commence, away_code, home_code)
            merged.append(
                {
                    "id": event_id,
                    "sport_key": sport_key,
                    "sport_title": sport_key,
                    "commence_time": commence,
                    "home_team": home_name,
                    "away_team": away_name,
                    "bookmakers": bookmakers,
                }
            )
    merged.sort(key=lambda e: (e["commence_time"], e["id"]))
    return merged


def _cluster_by_time(group: list[BookEvent], window_minutes: float = 90.0) -> list[list[BookEvent]]:
    ordered = sorted(group, key=lambda b: b.commence_time)
    clusters: list[list[BookEvent]] = []
    for be in ordered:
        t = _parse_iso(be.commence_time)
        target = None
        for cluster in clusters:
            anchor = _parse_iso(cluster[0].commence_time)
            if abs((t - anchor).total_seconds()) <= window_minutes * 60:
                target = cluster
                break
        if target is None:
            clusters.append([be])
        elif any(c.book_key == be.book_key for c in target):
            # a book lists the same game more than once (Hard Rock exposes a
            # main and an alternate node); keep the first, drop the duplicate
            continue
        else:
            target.append(be)
    return clusters


def _event_id(sport_key: str, commence: str, away_code: str, home_code: str) -> str:
    stamp = commence.replace("-", "").replace(":", "").replace("Z", "")
    # tennis "codes" are canonical player names ("Jannik Sinner") — strip the
    # spaces so ids stay whitespace-free; team codes pass through unchanged
    pair = "".join((away_code + home_code).split())
    return f"local-{sport_key}-{stamp}-{pair}"


# ---------------------------------------------------------------------------
# Collector — caching, rate-limiting, failure isolation
# ---------------------------------------------------------------------------
@dataclass
class _CacheEntry:
    events: list[BookEvent]
    fetched_at: datetime


# Failure backoff cap (HR-403, 2026-07-08): a source that keeps failing is
# attempted at most this often (seconds). Stops the collector hammering a
# blocking/broken source — which wastes requests and, for a rate-triggered
# block, can keep it alive — while still probing often enough to catch recovery.
_MAX_BACKOFF_SECONDS = 600


class LocalOddsCollector:
    """Collects and merges the enabled sources, isolating per-source failure.

    A source that raises (blocked, down, malformed) does not blind the others;
    its last good snapshot is reused until the cache TTL expires, and the
    staleness is logged. A source that returns nothing surfaces as stale, never
    as fabricated zeros.
    """

    def __init__(
        self,
        cfg: LocalOddsConfig,
        sports_path: str = DEFAULT_SPORTS_PATH,
        session: Any = requests,
        sessions: dict[str, Any] | None = None,
    ):
        self.cfg = cfg
        self.sports_path = sports_path
        self.session = session
        self.sessions = sessions or {}
        self._cache: dict[str, _CacheEntry] = {}
        self._last_attempt: dict[str, datetime] = {}
        self._fail_streak: dict[str, int] = {}
        self.status: dict[str, dict[str, Any]] = {}

    def _teams_by_sport(self, sport_keys: list[str]) -> dict[str, dict[str, str]]:
        sports_cfg = load_sports(self.sports_path)
        return {
            sport_key: (sports_cfg.get(sport_key) or {}).get("teams") or {}
            for sport_key in sport_keys
        }

    def collect(
        self, sport_keys: list[str], now: datetime | None = None
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        teams_by_sport = self._teams_by_sport(sport_keys)
        all_events: list[BookEvent] = []
        status: dict[str, dict[str, Any]] = {}
        for name, source_cfg in self.cfg.sources.items():
            if not source_cfg.enabled:
                status[name] = {"state": "disabled", "events": 0}
                continue
            events, st = self._collect_source(name, source_cfg, sport_keys, teams_by_sport, now)
            all_events.extend(events)
            status[name] = st
        self.status = status
        return merge_events(all_events, teams_by_sport), status

    def _collect_source(
        self,
        name: str,
        source_cfg: SourceConfig,
        sport_keys: list[str],
        teams_by_sport: dict[str, dict[str, str]],
        now: datetime,
    ) -> tuple[list[BookEvent], dict[str, Any]]:
        # rate-limit + failure backoff. Honor a minimum interval between live
        # attempts; and after consecutive failures (streak k) wait up to
        # base*2**k, capped, before re-attempting — so a blocking/broken source
        # (HR-403, 2026-07-08) is not hammered every tick. Backoff is per source
        # and only engages for a source with a live failure streak; a healthy
        # source is unaffected. Recovery resets the streak, restoring cadence.
        last = self._last_attempt.get(name)
        streak = self._fail_streak.get(name, 0)
        base = timedelta(seconds=self.cfg.min_interval_seconds)
        ttl = timedelta(minutes=self.cfg.cache_ttl_minutes)
        interval = base if streak == 0 else min(
            base * (2 ** streak), timedelta(seconds=_MAX_BACKOFF_SECONDS))
        if last is not None:
            elapsed = now - last
            if elapsed < base:
                cached = self._cache.get(name)
                if cached is not None:
                    age = now - cached.fetched_at
                    # Audit M8(d) (2026-07-07): label TTL-expired cache honestly.
                    state = "cached" if age <= ttl else "expired"
                    return cached.events, {"state": state, "events": len(cached.events),
                                           "age_seconds": int(age.total_seconds())}
            if streak > 0 and elapsed < interval:
                # failure-backoff window: deliberately not re-attempting a
                # failing source yet, and not re-injecting a possibly-stale
                # price — contribute nothing this pass, resume when it lapses.
                return [], {"state": "backoff", "events": 0, "fail_streak": streak,
                            "retry_in_s": int((interval - elapsed).total_seconds())}
        self._last_attempt[name] = now
        adapter = ADAPTERS[name]
        session = self.sessions.get(name, self.session)
        try:
            events = adapter(sport_keys, teams_by_sport, source_cfg, self.cfg, session=session, now=now)
        except Exception as exc:  # noqa: BLE001 - one book must not blind the rest
            self._fail_streak[name] = streak + 1
            cached = self._cache.get(name)
            if cached is not None and now - cached.fetched_at <= ttl:
                age = int((now - cached.fetched_at).total_seconds())
                return cached.events, {"state": "stale", "events": len(cached.events),
                                       "age_seconds": age, "error": str(exc)}
            return [], {"state": "failed", "events": 0, "error": str(exc)}
        self._fail_streak[name] = 0
        self._cache[name] = _CacheEntry(events=events, fetched_at=now)
        state = "ok" if events else "empty"
        return events, {"state": state, "events": len(events)}


# ---------------------------------------------------------------------------
# Public entry point used by fetcher.py
# ---------------------------------------------------------------------------
def collect_snapshot(
    sport_keys: list[str],
    config_path: str = "config.json",
    sports_path: str = DEFAULT_SPORTS_PATH,
    collector: LocalOddsCollector | None = None,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    if collector is None:
        collector = LocalOddsCollector(load_localodds_config(config_path), sports_path=sports_path)
    return collector.collect(sport_keys, now=now)


def _format_status(status: dict[str, dict[str, Any]]) -> str:
    parts = []
    for name, st in sorted(status.items()):
        seg = f"{name}={st['state']}({st['events']})"
        if "age_seconds" in st:
            seg += f"@{st['age_seconds']}s"
        parts.append(seg)
    return " ".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect a local odds snapshot from the sportsbooks' public feeds.")
    parser.add_argument("command", nargs="?", choices=("snapshot",), default="snapshot")
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--sports", default=DEFAULT_SPORTS_PATH)
    parser.add_argument(
        "--sport",
        action="append",
        help="sport key to collect (repeatable); defaults to all gated sports",
    )
    parser.add_argument("--db", default=None, help="persist the snapshot to this DB (default: print only)")
    parser.add_argument("--out", default=None, help="write the event array to this JSON file")
    args = parser.parse_args()

    sport_keys = args.sport or list(SPORT_SOURCES.keys())
    events, status = collect_snapshot(sport_keys, config_path=args.config, sports_path=args.sports)
    payload = json.dumps(events)
    print(f"events={len(events)} sources: {_format_status(status)}")
    if args.out:
        Path(args.out).write_text(payload, encoding="utf-8")
        print(f"wrote {args.out}")
    if args.db:
        conn = connect_db(args.db)
        init_db(conn)
        try:
            snapshot_id = insert_snapshot(conn, utc_now_iso(), payload)
            log_fetch(conn, utc_now_iso(), "success", message=f"localodds {_format_status(status)}")
            print(f"snapshot_id={snapshot_id} db={args.db}")
        finally:
            conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
