from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, TextIO

import requests

from config import load_config, require_api_key
from db import (
    DEFAULT_DB_PATH,
    connect_db,
    init_db,
    insert_snapshot,
    latest_snapshot,
    log_fetch,
    utc_now_iso,
)
from edge import evaluate_latest_snapshot, parse_utc


SCORES_BASE_URL = "https://api.the-odds-api.com/v4/sports/{sport}/scores/"

SIGNAL_COLUMNS = (
    "event_id",
    "commence_time",
    "market",
    "point",
    "side",
    "hr_feed_odds",
    "pinn_odds",
    "p_star",
    "ev",
    "stake",
    "ts",
    "qualifying_flag",
    "bet_odds",
    "closing_odds",
    "result",
)


def _value(row: Any, key: str) -> Any:
    return row[key] if isinstance(row, dict) else row[key]


def _money(value: float) -> str:
    return f"{value:g}"


def _point(value: float | None) -> str:
    return "-" if value is None else str(value)


def format_ticket(row: dict[str, Any]) -> str:
    return (
        f"BET: {_value(row, 'side')} {_value(row, 'market')} {_point(_value(row, 'point'))} "
        f"@ {_value(row, 'hr_feed_odds'):.2f} | EV {_value(row, 'ev'):+.1%} | "
        f"stake ${_money(float(_value(row, 'stake')))}"
    )


def write_signals(conn, rows: Iterable[dict[str, Any]]) -> int:
    prepared = []
    for row in rows:
        full_row = dict(row)
        full_row.setdefault("bet_odds", None)
        full_row.setdefault("closing_odds", None)
        full_row.setdefault("result", None)
        prepared.append(tuple(full_row[column] for column in SIGNAL_COLUMNS))

    if not prepared:
        return 0

    placeholders = ", ".join("?" for _ in SIGNAL_COLUMNS)
    columns = ", ".join(SIGNAL_COLUMNS)
    with conn:
        conn.executemany(
            f"INSERT INTO signals({columns}) VALUES ({placeholders})",
            prepared,
        )
    return len(prepared)


def print_qualifying(rows: Iterable[dict[str, Any]], out: TextIO = sys.stdout) -> int:
    printed = 0
    for row in rows:
        if int(_value(row, "qualifying_flag")):
            print(format_ticket(row), file=out)
            printed += 1
    return printed


def scan_latest(
    db_path: str = DEFAULT_DB_PATH,
    config_path: str = "config.json",
    now: datetime | None = None,
    out: TextIO = sys.stdout,
) -> list[dict[str, Any]]:
    cfg = load_config(config_path)
    conn = connect_db(db_path)
    init_db(conn)
    try:
        rows = evaluate_latest_snapshot(conn, cfg, now=now)
        write_signals(conn, rows)
        print_qualifying(rows, out=out)
        return rows
    finally:
        conn.close()


def scan_payload(
    payload_path: str | Path,
    db_path: str = ":memory:",
    config_path: str = "config.json",
    now: datetime | None = None,
    out: TextIO = sys.stdout,
) -> list[dict[str, Any]]:
    """Change-gate offline scan: load a fixture payload as the latest snapshot
    in a throwaway DB (in-memory by default, so the live odds.sqlite3 cannot
    be touched by accident) and run the scanner pipeline end-to-end."""
    cfg = load_config(config_path)
    conn = connect_db(db_path)
    init_db(conn)
    try:
        payload = Path(payload_path).read_text(encoding="utf-8")
        insert_snapshot(conn, utc_now_iso(), payload)
        rows = evaluate_latest_snapshot(conn, cfg, now=now)
        write_signals(conn, rows)
        printed = print_qualifying(rows, out=out)
        print(f"rows={len(rows)} qualifying={printed} db={db_path}", file=out)
        return rows
    finally:
        conn.close()


def _header(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    return headers.get(name) or headers.get(name.title())


def _pinnacle_price_map(payload: str) -> dict[tuple[str, str, float | None, str], float]:
    events = json.loads(payload)
    prices: dict[tuple[str, str, float | None, str], float] = {}
    for event in events:
        event_id = event.get("id")
        commence_time = event.get("commence_time")
        if not event_id or not commence_time:
            continue
        for bookmaker in event.get("bookmakers", []):
            if bookmaker.get("key") != "pinnacle":
                continue
            for market in bookmaker.get("markets", []):
                market_key = market.get("key")
                for outcome in market.get("outcomes", []):
                    point = outcome.get("point")
                    normalized_point = None if point is None else float(point)
                    prices[
                        (
                            str(event_id),
                            str(commence_time),
                            str(market_key),
                            normalized_point,
                            str(outcome.get("name")),
                        )
                    ] = float(outcome["price"])
    return prices


def update_closing_odds(
    db_path: str = DEFAULT_DB_PATH,
    now: datetime | None = None,
    window: timedelta = timedelta(minutes=10),
) -> int:
    now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    conn = connect_db(db_path)
    init_db(conn)
    try:
        candidates = conn.execute(
            """
            SELECT id, event_id, commence_time, market, point, side
            FROM signals
            WHERE closing_odds IS NULL
            """
        ).fetchall()
        if not candidates:
            return 0
        snapshot = latest_snapshot(conn)
        if snapshot is None:
            return 0
        prices = _pinnacle_price_map(snapshot["payload"])

        updates: list[tuple[float, int]] = []
        for row in candidates:
            time_to_start = parse_utc(row["commence_time"]) - now_dt
            if time_to_start < timedelta(0) or time_to_start > window:
                continue
            key = (
                row["event_id"],
                row["commence_time"],
                row["market"],
                None if row["point"] is None else float(row["point"]),
                row["side"],
            )
            closing = prices.get(key)
            if closing is not None:
                updates.append((closing, int(row["id"])))

        if updates:
            with conn:
                conn.executemany("UPDATE signals SET closing_odds = ? WHERE id = ?", updates)
        return len(updates)
    finally:
        conn.close()


def fetch_scores(cfg, api_key: str | None = None, session=requests) -> tuple[list[dict[str, Any]], dict[str, str | None]]:
    key = api_key or require_api_key()
    response = session.get(
        SCORES_BASE_URL.format(sport=cfg.sport),
        params={"apiKey": key, "daysFrom": "1"},
        timeout=30,
    )
    response.raise_for_status()
    payload = json.loads(response.text)
    if not isinstance(payload, list):
        raise ValueError("scores payload must be a JSON event array")
    headers = {
        "requests_remaining": _header(response.headers, "x-requests-remaining"),
        "requests_used": _header(response.headers, "x-requests-used"),
    }
    return payload, headers


def _score_map(event: dict[str, Any]) -> dict[str, int]:
    scores: dict[str, int] = {}
    for entry in event.get("scores") or []:
        name = entry.get("name")
        score = entry.get("score")
        if name is None or score is None:
            continue
        scores[str(name)] = int(score)
    return scores


def _winner(scores: dict[str, int]) -> str | None:
    if len(scores) < 2:
        return None
    high_score = max(scores.values())
    winners = [team for team, score in scores.items() if score == high_score]
    if len(winners) != 1:
        return None
    return winners[0]


def _grade_row(row, event: dict[str, Any]) -> str | None:
    scores = _score_map(event)
    if len(scores) < 2:
        return None

    market = row["market"]
    side = row["side"]
    if market == "h2h":
        if side not in scores:
            # side is the /odds outcome name; if it doesn't match a /scores
            # team name, leave ungraded rather than silently grading "loss"
            return None
        winner = _winner(scores)
        if winner is None:
            return "push"
        return "win" if side == winner else "loss"

    if market == "totals":
        point = row["point"]
        if point is None:
            return None
        total_runs = sum(scores.values())
        point_value = float(point)
        if total_runs == point_value:
            return "push"
        side_lower = str(side).lower()
        if side_lower == "over":
            return "win" if total_runs > point_value else "loss"
        if side_lower == "under":
            return "win" if total_runs < point_value else "loss"

    return None


def grade_results(
    db_path: str = DEFAULT_DB_PATH,
    config_path: str = "config.json",
    api_key: str | None = None,
    session=requests,
) -> int:
    cfg = load_config(config_path)
    conn = connect_db(db_path)
    init_db(conn)
    try:
        scores_payload, headers = fetch_scores(cfg, api_key=api_key, session=session)
        log_fetch(
            conn,
            utc_now_iso(),
            "scores",
            requests_remaining=headers["requests_remaining"],
            requests_used=headers["requests_used"],
            message="scores fetched for result grading",
        )
        completed_events = {
            str(event.get("id")): event
            for event in scores_payload
            if event.get("id") and event.get("completed") is True
        }
        if not completed_events:
            return 0

        rows = conn.execute(
            """
            SELECT id, event_id, market, point, side
            FROM signals
            WHERE result IS NULL
              AND market IN ('h2h', 'totals')
            """
        ).fetchall()

        updates: list[tuple[str, int]] = []
        for row in rows:
            event = completed_events.get(row["event_id"])
            if event is None:
                continue
            result = _grade_row(row, event)
            if result is not None:
                updates.append((result, int(row["id"])))

        if updates:
            with conn:
                conn.executemany("UPDATE signals SET result = ? WHERE id = ?", updates)
        return len(updates)
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate latest snapshot and write signal rows.")
    parser.add_argument("command", nargs="?", choices=("scan", "grade-closing", "grade-results"), default="scan")
    parser.add_argument(
        "--db",
        default=None,
        help=f"database path (default {DEFAULT_DB_PATH}; with --payload the default is :memory:)",
    )
    parser.add_argument("--config", default="config.json")
    parser.add_argument(
        "--payload",
        help="offline change-gate scan: path to a fixture payload (JSON event array) "
        "loaded as the snapshot instead of reading the live database",
    )
    parser.add_argument(
        "--now",
        help="ISO UTC clock override for offline replay (e.g. 2026-06-12T22:00:00Z), "
        "so a historical fixture still exercises the freshness/lead gates",
    )
    args = parser.parse_args()

    if args.payload:
        if args.command != "scan":
            parser.error("--payload only applies to the scan command")
        scan_payload(
            args.payload,
            db_path=args.db or ":memory:",
            config_path=args.config,
            now=parse_utc(args.now) if args.now else None,
        )
        return 0

    db_path = args.db or DEFAULT_DB_PATH
    if args.command == "grade-closing":
        updated = update_closing_odds(db_path=db_path)
        print(f"closing_odds_updated={updated}")
        return 0

    if args.command == "grade-results":
        updated = grade_results(db_path=db_path, config_path=args.config)
        print(f"results_updated={updated}")
        return 0

    scan_latest(db_path=db_path, config_path=args.config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
