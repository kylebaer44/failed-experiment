from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from edge import parse_utc


DEFAULT_SPORTS_PATH = "sports.json"
TIME_TOLERANCE = timedelta(hours=2)

# Kalshi game event tickers look like KXMLBGAME-26JUL061945MILSTL:
# series, then YYMONDDHHMM (11 chars, US Eastern local time) + away + home
# team codes. Same-matchup series games repeat on consecutive days, so
# matching must use the full datetime, not the date.
# One-game-per-day series (KXWNBAGAME, KXNFLGAME, KXCFLGAME) use a date-only
# token, YYMONDD (7 chars) + away + home — set "token_format": "date" in the
# sport config for those.
TOKEN_DATETIME_LEN = 11
TOKEN_PAIR_START = TOKEN_DATETIME_LEN
TOKEN_DATE_LEN = 7

# parsed by hand: strptime's %b is locale-dependent
MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}

# US Eastern offsets from UTC (daylight, standard) — checked as alternatives
# so no tz database is needed and both halves of the season work.
EASTERN_OFFSETS_HOURS = (4, 5)


def load_sports(path: str | Path = DEFAULT_SPORTS_PATH) -> dict[str, Any]:
    sports_path = Path(path)
    if not sports_path.exists():
        return {}
    data = json.loads(sports_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("sports config must contain a JSON object")
    return {key: value for key, value in data.items() if isinstance(value, dict)}


@dataclass(frozen=True)
class MatchedGame:
    event_id: str
    kalshi_event_ticker: str
    # team name -> (kalshi market ticker, side to buy for that team winning)
    side_markets: dict[str, tuple[str, str]]


def _event_token(event_ticker: str, series: str) -> str | None:
    prefix = f"{series}-"
    if not event_ticker.startswith(prefix):
        return None
    return event_ticker[len(prefix):]


def _token_datetime(token: str) -> datetime | None:
    if len(token) < TOKEN_DATETIME_LEN:
        return None
    month = MONTHS.get(token[2:5].upper())
    if month is None:
        return None
    try:
        return datetime(
            2000 + int(token[:2]), month, int(token[5:7]), int(token[7:9]), int(token[9:11])
        )
    except ValueError:
        return None


def _within_window(token_local: datetime, commence_utc: datetime) -> bool:
    for offset_hours in EASTERN_OFFSETS_HOURS:
        candidate_utc = token_local.replace(tzinfo=timezone.utc) + timedelta(hours=offset_hours)
        if abs(candidate_utc - commence_utc) <= TIME_TOLERANCE:
            return True
    return False


def _token_date(token: str) -> date | None:
    if len(token) < TOKEN_DATE_LEN:
        return None
    month = MONTHS.get(token[2:5].upper())
    if month is None:
        return None
    try:
        return date(2000 + int(token[:2]), month, int(token[5:7]))
    except ValueError:
        return None


def _matches_token_date(token_day: date, commence_utc: datetime) -> bool:
    """Date-only tokens carry the US Eastern calendar date of the game."""
    for offset_hours in EASTERN_OFFSETS_HOURS:
        if (commence_utc - timedelta(hours=offset_hours)).date() == token_day:
            return True
    return False


def match_game(
    event: dict[str, Any],
    kalshi_markets: list[dict[str, Any]],
    sport_cfg: dict[str, Any],
) -> tuple[MatchedGame | None, str | None]:
    teams = sport_cfg.get("teams") or {}
    series = str(sport_cfg.get("kalshi_series") or "")
    event_id = event.get("id")
    commence_time = event.get("commence_time")
    away = event.get("away_team")
    home = event.get("home_team")
    if not event_id or not commence_time or not away or not home:
        return None, "incomplete_event"
    for name in (away, home):
        if name not in teams:
            return None, f"unmapped_team:{name}"

    token_format = str(sport_cfg.get("token_format") or "datetime")
    pair_start = TOKEN_DATE_LEN if token_format == "date" else TOKEN_PAIR_START
    pair = f"{teams[away]}{teams[home]}"
    commence_utc = parse_utc(str(commence_time))
    groups: dict[str, list[dict[str, Any]]] = {}
    for market in kalshi_markets:
        event_ticker = str(market.get("event_ticker") or "")
        token = _event_token(event_ticker, series)
        if token is None or token[pair_start:] != pair:
            continue
        if token_format == "date":
            token_day = _token_date(token)
            if token_day is None or not _matches_token_date(token_day, commence_utc):
                continue
        else:
            token_local = _token_datetime(token)
            if token_local is None or not _within_window(token_local, commence_utc):
                continue
        groups.setdefault(event_ticker, []).append(market)

    if not groups:
        return None, "no_matching_event"
    if len(groups) > 1:
        return None, f"ambiguous_event:{sorted(groups)}"

    event_ticker, markets = groups.popitem()
    by_code = {str(m.get("ticker", "")).rsplit("-", 1)[-1]: str(m.get("ticker")) for m in markets}
    side_markets: dict[str, tuple[str, str]] = {}
    for name in (away, home):
        code = teams[name]
        other_code = teams[home] if name == away else teams[away]
        if code in by_code:
            side_markets[name] = (by_code[code], "yes")
        elif len(markets) == 1 and other_code in by_code:
            # single market per game, listed for the opponent: this team
            # wins when that market's YES loses
            side_markets[name] = (by_code[other_code], "no")
        else:
            return None, f"missing_side_market:{code}"

    return (
        MatchedGame(
            event_id=str(event_id),
            kalshi_event_ticker=event_ticker,
            side_markets=side_markets,
        ),
        None,
    )
