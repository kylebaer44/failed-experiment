from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, TextIO

import requests

from alerts import send_push
from config import Config, load_config
from db import DEFAULT_DB_PATH, connect_db, init_db, insert_trades, latest_snapshot
from edge import (
    MIN_COMMENCE_LEAD,
    STALE_AFTER,
    _bookmakers_by_key,
    _is_fresh,
    _market_last_update,
    _markets_by_key,
    devig_two_way,
    iso_utc,
    parse_utc,
)
from hedge import STAKE_TYPES, recommend_hedge_from_book
from kalshi import ask_levels, get_markets, get_orderbook
from matching import DEFAULT_SPORTS_PATH, load_sports, match_game


GetLevels = Callable[[str, str], list[tuple[float, float]]]

ROLLOUT_STAGES = ("off", "shadow", "armed", "auto")


def resolve_stage(sport_key: str, sport_cfg: dict[str, Any]) -> str:
    """Validated rollout stage (design §3.2/§7). An unknown stage fails loudly
    instead of silently trading, and no sport may operate above shadow without
    an owner-verified settlement matrix."""
    stage = str(sport_cfg.get("stage", "shadow"))
    if stage not in ROLLOUT_STAGES:
        raise ValueError(
            f"{sport_key}: unknown rollout stage {stage!r} (legal: {ROLLOUT_STAGES})"
        )
    if stage in ("armed", "auto") and not sport_cfg.get("settlement_verified"):
        raise ValueError(
            f"{sport_key}: stage {stage!r} requires settlement_verified=true "
            "(owner-reviewed settlement matrix, design §3.2)"
        )
    return stage


def _settlement_tie_prob(sport_cfg: dict[str, Any] | None) -> float:
    matrix = (sport_cfg or {}).get("settlement_matrix") or {}
    return float(matrix.get("tie_prob") or 0.0)


def _base_row(
    ts: str,
    sport: str,
    event_id: str,
    commence_time: str | None,
) -> dict[str, Any]:
    return {
        "ts": ts,
        "stage": "shadow",
        "status": "candidate",
        "sport": sport,
        "event_id": event_id,
        "commence_time": commence_time,
        "stake_type": "cash",
    }


def format_lock_ticket(row: dict[str, Any], stale_after: str | None = None) -> str:
    ticket_id = row.get("id")
    prefix = f"#{ticket_id} " if ticket_id else ""
    ticket = (
        f"{prefix}LOCK: {row['hr_side']} @ HR {row['hr_odds']:.2f} | "
        f"{row['contracts']}x {row['kalshi_ticker']} {str(row['kalshi_side']).upper()} "
        f"~{row['kalshi_avg_price']:.2f} | lock ${row['predicted_lock']:.2f} ({row['lock_pct']:+.1%})"
    )
    if stale_after:
        ticket += f" | stale after {stale_after[11:16]}Z"
    return ticket


def _hedge_checks(
    cfg: Config,
    hedge,
    stake: float,
    exposure: float,
    hr_committed: float,
    kalshi_committed: float,
    already_open: bool,
    tie_prob: float = 0.0,
) -> tuple[list[str], float, float, float]:
    reasons: list[str] = []
    lock = hedge.locked_profit
    if tie_prob > 0:
        # §3.2: price the matrix worst case (HR push + Kalshi leg lost) into
        # the lock as an expectation: (1 - q)·lock − q·(Kalshi cost + fee)
        lock = (1 - tie_prob) * lock - tie_prob * (hedge.kalshi_cost + hedge.fee)
    outlay = hedge.total_outlay
    lock_pct = lock / outlay if outlay > 0 else 0.0
    if lock < cfg.min_lock_abs or lock_pct < cfg.min_lock_pct:
        reasons.append("below_lock_floor")
    if hedge.stake_type == "bonus" and lock < cfg.bonus_conversion_floor * hedge.stake:
        # §2.3 / Decision 8: below this conversion, hold the bonus instead
        reasons.append("below_bonus_conversion_floor")
    if outlay > cfg.per_trade_cap_pct * cfg.bankroll:
        reasons.append("per_trade_cap")
    # a position already open from a prior scan is a continuation, not new
    # capital, so capacity checks apply only to new entries
    if not already_open:
        venue_float = cfg.bankroll / 2
        hedge_cash = hedge.kalshi_cost + hedge.fee
        if stake > venue_float - hr_committed or hedge_cash > venue_float - kalshi_committed:
            reasons.append("venue_float")
        if exposure + outlay > cfg.max_concurrent_pct * cfg.bankroll:
            reasons.append("concurrency_cap")
    return reasons, lock, outlay, lock_pct


def evaluate_snapshot_locks(
    events: list[dict[str, Any]],
    cfg: Config,
    sports_cfg: dict[str, Any],
    now_dt: datetime,
    kalshi_markets_by_sport: dict[str, list[dict[str, Any]]],
    get_levels: GetLevels,
    open_positions: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    ts = iso_utc(now_dt)
    open_positions = open_positions or {}
    exposure = sum(float(p["outlay"] or 0) for p in open_positions.values())
    hr_committed = sum(
        float(p["stake"] or 0)
        for p in open_positions.values()
        if (p.get("stake_type") or "cash") == "cash"
    )
    kalshi_committed = sum(
        float(p["kalshi_cost"] or 0) + float(p["kalshi_fee"] or 0)
        for p in open_positions.values()
    )
    rows: list[dict[str, Any]] = []

    for event in events:
        if not isinstance(event, dict):
            continue
        sport_key = str(event.get("sport_key") or cfg.sport)
        sport_cfg = sports_cfg.get(sport_key)
        if not sport_cfg:
            continue
        if resolve_stage(sport_key, sport_cfg) == "off":
            continue
        tie_prob = _settlement_tie_prob(sport_cfg)
        event_id = event.get("id")
        commence_time = event.get("commence_time")
        if not event_id or not commence_time:
            continue

        bookmakers = _bookmakers_by_key(event)
        pinnacle = bookmakers.get("pinnacle")
        hard_rock = bookmakers.get("hardrockbet")
        if not pinnacle or not hard_rock:
            continue
        pinnacle_market = _markets_by_key(pinnacle).get("h2h")
        hard_rock_market = _markets_by_key(hard_rock).get("h2h")
        if not pinnacle_market or not hard_rock_market:
            continue
        pinnacle_outcomes = pinnacle_market.get("outcomes", [])
        if len(pinnacle_outcomes) != 2:
            continue

        base = _base_row(ts, sport_key, str(event_id), str(commence_time))
        try:
            matched, match_reason = match_game(
                event, kalshi_markets_by_sport.get(sport_key) or [], sport_cfg
            )
            if matched is None:
                rows.append(
                    {**base, "status": "no_match", "decision": "fail", "reject_reasons": match_reason}
                )
                continue

            probabilities = devig_two_way([float(o["price"]) for o in pinnacle_outcomes])
            fresh = _is_fresh(_market_last_update(pinnacle, pinnacle_market), now_dt)
            hr_fresh = _is_fresh(_market_last_update(hard_rock, hard_rock_market), now_dt)
            commence_ok = parse_utc(str(commence_time)) > now_dt + MIN_COMMENCE_LEAD
            hr_by_side = {
                str(o.get("name")): float(o["price"]) for o in hard_rock_market.get("outcomes", [])
            }
            sides = [str(o.get("name")) for o in pinnacle_outcomes]

            for index, (side, p_star) in enumerate(zip(sides, probabilities)):
                if side not in hr_by_side:
                    continue
                hr_odds = hr_by_side[side]
                value_ev = p_star * hr_odds - 1.0
                other = sides[1 - index]
                hedge_market = matched.side_markets.get(other)
                if hedge_market is None:
                    continue
                ticker, kalshi_side = hedge_market
                already_open = (str(event_id), side) in open_positions

                reasons: list[str] = []
                if not fresh:
                    reasons.append("stale_pinnacle")
                if not hr_fresh:
                    reasons.append("stale_hardrock")
                if value_ev < cfg.veto_tolerance:
                    reasons.append("pinnacle_veto")
                if not commence_ok:
                    reasons.append("too_close_to_start")

                row = {
                    **base,
                    "hr_side": side,
                    "hr_odds": hr_odds,
                    "p_star": p_star,
                    "value_leg_ev": value_ev,
                    "stake": cfg.trade_stake,
                    "kalshi_ticker": ticker,
                    "kalshi_side": kalshi_side,
                }

                hedge = None
                try:
                    levels = get_levels(ticker, kalshi_side)
                    hedge = recommend_hedge_from_book(hr_odds, cfg.trade_stake, levels, "cash")
                except ValueError:
                    reasons.append("no_kalshi_depth")
                except requests.RequestException:
                    reasons.append("kalshi_fetch_error")

                if hedge is not None:
                    check_reasons, lock, outlay, lock_pct = _hedge_checks(
                        cfg,
                        hedge,
                        cfg.trade_stake,
                        exposure,
                        hr_committed,
                        kalshi_committed,
                        already_open,
                        tie_prob=tie_prob,
                    )
                    reasons.extend(check_reasons)
                    row.update(
                        {
                            "contracts": hedge.contracts,
                            "kalshi_avg_price": hedge.average_price,
                            "kalshi_cost": hedge.kalshi_cost,
                            "kalshi_fee": hedge.fee,
                            "predicted_lock": lock,
                            "outlay": outlay,
                            "lock_pct": lock_pct,
                        }
                    )

                row["decision"] = "pass" if not reasons else "fail"
                row["reject_reasons"] = ",".join(reasons) if reasons else None
                if row["decision"] == "pass" and not already_open:
                    row["_new"] = True
                    exposure += hedge.total_outlay
                    hr_committed += cfg.trade_stake
                    kalshi_committed += hedge.kalshi_cost + hedge.fee
                rows.append(row)
        except Exception as exc:
            rows.append(
                {
                    **base,
                    "status": "error",
                    "decision": "fail",
                    "reject_reasons": f"evaluation_error:{exc}",
                }
            )

    return rows


def open_shadow_positions(conn, cutoff_iso: str) -> dict[tuple[str, str], dict[str, Any]]:
    """First still-open hypothetical position per (event_id, hr_side).

    A shadow position opens at its first passing evaluation and stays open
    until settlement; until settlement tracking exists, the cutoff trails now
    by a few hours so in-progress games stay counted.
    """
    rows = conn.execute(
        """
        SELECT event_id, hr_side, stake, stake_type, kalshi_cost, kalshi_fee, outlay
        FROM trades
        WHERE decision = 'pass'
          AND commence_time > ?
          AND id IN (
            SELECT MIN(id) FROM trades
            WHERE decision = 'pass'
            GROUP BY event_id, hr_side
          )
        """,
        (cutoff_iso,),
    ).fetchall()
    return {(row["event_id"], row["hr_side"]): dict(row) for row in rows}


def scan_locks(
    db_path: str = DEFAULT_DB_PATH,
    config_path: str = "config.json",
    sports_path: str = DEFAULT_SPORTS_PATH,
    now: datetime | None = None,
    kalshi_session: Any = requests,
    push_session: Any = requests,
    out: TextIO = sys.stdout,
) -> list[dict[str, Any]]:
    cfg = load_config(config_path)
    sports_cfg = load_sports(sports_path)
    conn = connect_db(db_path)
    init_db(conn)
    try:
        snapshot = latest_snapshot(conn)
        if snapshot is None:
            return []
        events = json.loads(snapshot["payload"])
        if not isinstance(events, list):
            raise ValueError("snapshot payload must be a JSON event array")
        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        sport_keys = {
            str(event.get("sport_key") or cfg.sport)
            for event in events
            if isinstance(event, dict)
        }
        kalshi_markets_by_sport: dict[str, list[dict[str, Any]]] = {}
        for sport_key in sorted(sport_keys):
            sport_cfg = sports_cfg.get(sport_key)
            if sport_cfg and resolve_stage(sport_key, sport_cfg) != "off":
                kalshi_markets_by_sport[sport_key] = get_markets(
                    session=kalshi_session,
                    series_ticker=str(sport_cfg["kalshi_series"]),
                    status="open",
                )
        if not kalshi_markets_by_sport:
            return []

        def get_levels(ticker: str, side: str) -> list[tuple[float, float]]:
            return ask_levels(get_orderbook(ticker, session=kalshi_session), side)

        settlement_grace = timedelta(hours=6)
        rows = evaluate_snapshot_locks(
            events,
            cfg,
            sports_cfg,
            now_dt,
            kalshi_markets_by_sport,
            get_levels,
            open_positions=open_shadow_positions(conn, iso_utc(now_dt - settlement_grace)),
        )
        insert_trades(conn, rows)
        stale_after = iso_utc(now_dt + STALE_AFTER)
        for row in rows:
            if row["decision"] != "pass":
                continue
            ticket = format_lock_ticket(row, stale_after=stale_after)
            print(ticket, file=out)
            if row.get("_new") and cfg.ntfy_topic:
                sent = send_push(
                    cfg.ntfy_topic, ticket, title="LOCK candidate", session=push_session
                )
                if not sent:
                    print(f"push_failed for #{row.get('id')}", file=out)
        return rows
    finally:
        conn.close()


def go_no_go(
    ticket_id: int,
    hr_app_odds: float,
    stake: float | None = None,
    stake_type: str | None = None,
    db_path: str = DEFAULT_DB_PATH,
    config_path: str = "config.json",
    sports_path: str = DEFAULT_SPORTS_PATH,
    now: datetime | None = None,
    kalshi_session: Any = requests,
    out: TextIO = sys.stdout,
) -> dict[str, Any]:
    """Final check before placing the HR leg: recompute the lock from the
    confirmed HR app price against the live Kalshi book (design §5.2)."""
    cfg = load_config(config_path)
    sports_cfg = load_sports(sports_path)
    conn = connect_db(db_path)
    init_db(conn)
    try:
        candidate = conn.execute("SELECT * FROM trades WHERE id = ?", (ticket_id,)).fetchone()
        if candidate is None:
            raise ValueError(f"no trade ticket #{ticket_id}")
        if not candidate["kalshi_ticker"]:
            raise ValueError(f"ticket #{ticket_id} has no Kalshi market attached")

        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        stake_val = float(stake if stake is not None else (candidate["stake"] or cfg.trade_stake))
        stake_type = stake_type or candidate["stake_type"] or "cash"
        if stake_type not in STAKE_TYPES:
            raise ValueError(f"stake_type must be one of {STAKE_TYPES}")
        pair = (candidate["event_id"], candidate["hr_side"])
        settlement_grace = timedelta(hours=6)
        open_positions = open_shadow_positions(conn, iso_utc(now_dt - settlement_grace))
        already_open = pair in open_positions
        exposure = sum(float(p["outlay"] or 0) for p in open_positions.values())
        hr_committed = sum(
            float(p["stake"] or 0)
            for p in open_positions.values()
            if (p.get("stake_type") or "cash") == "cash"
        )
        kalshi_committed = sum(
            float(p["kalshi_cost"] or 0) + float(p["kalshi_fee"] or 0)
            for p in open_positions.values()
        )

        reasons: list[str] = []
        if parse_utc(candidate["commence_time"]) <= now_dt + MIN_COMMENCE_LEAD:
            reasons.append("too_close_to_start")

        hedge = None
        try:
            book = get_orderbook(candidate["kalshi_ticker"], session=kalshi_session)
            levels = ask_levels(book, candidate["kalshi_side"])
            hedge = recommend_hedge_from_book(hr_app_odds, stake_val, levels, stake_type)
        except ValueError:
            reasons.append("no_kalshi_depth")
        except requests.RequestException:
            reasons.append("kalshi_fetch_error")

        row: dict[str, Any] = {
            "ts": iso_utc(now_dt),
            "stage": "shadow",
            "status": "go_check",
            "sport": candidate["sport"],
            "event_id": candidate["event_id"],
            "commence_time": candidate["commence_time"],
            "hr_side": candidate["hr_side"],
            "hr_odds": candidate["hr_odds"],
            "hr_app_odds": hr_app_odds,
            "stake": stake_val,
            "stake_type": stake_type,
            "kalshi_ticker": candidate["kalshi_ticker"],
            "kalshi_side": candidate["kalshi_side"],
        }
        if hedge is not None:
            check_reasons, lock, outlay, lock_pct = _hedge_checks(
                cfg,
                hedge,
                stake_val,
                exposure,
                hr_committed,
                kalshi_committed,
                already_open,
                tie_prob=_settlement_tie_prob(sports_cfg.get(candidate["sport"])),
            )
            reasons.extend(check_reasons)
            row.update(
                {
                    "contracts": hedge.contracts,
                    "kalshi_avg_price": hedge.average_price,
                    "kalshi_cost": hedge.kalshi_cost,
                    "kalshi_fee": hedge.fee,
                    "predicted_lock": lock,
                    "outlay": outlay,
                    "lock_pct": lock_pct,
                }
            )
        row["decision"] = "pass" if not reasons else "fail"
        row["reject_reasons"] = ",".join(reasons) if reasons else None
        insert_trades(conn, [row])

        verdict = "GO" if row["decision"] == "pass" else "NO-GO"
        print(f"{verdict} (check #{row['id']} for ticket #{ticket_id})", file=out)
        if candidate["hr_odds"]:
            drift = hr_app_odds - float(candidate["hr_odds"])
            print(f"hr_odds: feed {float(candidate['hr_odds']):.2f} -> app {hr_app_odds:.2f} ({drift:+.2f})", file=out)
        if hedge is not None:
            print(
                f"hedge: {hedge.contracts}x {candidate['kalshi_ticker']} "
                f"{str(candidate['kalshi_side']).upper()} ~{hedge.average_price:.2f} "
                f"(cost ${hedge.kalshi_cost:.2f} + fee ${hedge.fee:.2f})",
                file=out,
            )
            print(
                f"lock ${row['predicted_lock']:.2f} ({row['lock_pct']:+.1%}) on ${row['outlay']:.2f} outlay",
                file=out,
            )
            if stake_type == "cash":
                max_cost = min(
                    hedge.contracts - hedge.fee - stake_val,
                    stake_val * (hr_app_odds - 1) - hedge.fee,
                )
            else:
                max_cost = min(
                    hedge.contracts - hedge.fee,
                    stake_val * (hr_app_odds - 1) - hedge.fee,
                )
            print(
                f"lock>=0 price floor: max total cost ${max_cost:.2f} "
                f"(~{max(0.0, max_cost) / hedge.contracts:.2f}/contract)" if hedge.contracts else "",
                file=out,
            )
        if row["reject_reasons"]:
            print(f"reasons: {row['reject_reasons']}", file=out)
        return row
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Shadow lock evaluator: scan the latest snapshot, or run a go/no-go check."
    )
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--sports", default=DEFAULT_SPORTS_PATH)
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("scan", help="evaluate the latest snapshot (default)")
    check = sub.add_parser(
        "check", help="go/no-go: recompute a ticket's lock from the confirmed HR app price"
    )
    check.add_argument(
        "--ticket", type=int, help="trades row id from the ticket (omit to pick interactively)"
    )
    check.add_argument("--hr-odds", type=float, help="actual Hard Rock app decimal odds")
    check.add_argument("--stake", type=float, help="override stake (defaults to the ticket's)")
    check.add_argument(
        "--stake-type",
        choices=STAKE_TYPES,
        help="override stake type, e.g. bonus for a promo HR leg (defaults to the ticket's)",
    )
    args = parser.parse_args()

    if args.command == "check":
        ticket = args.ticket
        hr_odds = args.hr_odds
        if ticket is None or hr_odds is None:
            conn = connect_db(args.db)
            init_db(conn)
            try:
                cutoff = iso_utc(datetime.now(timezone.utc) - STALE_AFTER)
                fresh = conn.execute(
                    """
                    SELECT * FROM trades
                    WHERE status = 'candidate' AND decision = 'pass' AND ts > ?
                    ORDER BY id DESC
                    """,
                    (cutoff,),
                ).fetchall()
            finally:
                conn.close()
            if fresh:
                print("Fresh passing tickets:")
                for row in fresh:
                    print("  " + format_lock_ticket(dict(row)))
            elif ticket is None:
                print("No fresh passing tickets; pass --ticket explicitly to check an older one.")
                return 1
            if ticket is None:
                ticket = int(input("ticket id: ").strip().lstrip("#"))
            if hr_odds is None:
                hr_odds = float(input("HR app decimal odds: ").strip())
        row = go_no_go(
            ticket,
            hr_odds,
            stake=args.stake,
            stake_type=args.stake_type,
            db_path=args.db,
            config_path=args.config,
            sports_path=args.sports,
        )
        return 0 if row["decision"] == "pass" else 1

    rows = scan_locks(db_path=args.db, config_path=args.config, sports_path=args.sports)
    passes = sum(1 for row in rows if row["decision"] == "pass")
    print(f"evaluated={len(rows)} passes={passes}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
