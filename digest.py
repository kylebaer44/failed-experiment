from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone

from alerts import send_push
from config import Config, load_config
from db import DEFAULT_DB_PATH, connect_db, init_db
from edge import iso_utc
from locks import format_lock_ticket, open_shadow_positions


GATE1_TARGET_LOCKS = 10


def build_digest(conn, cfg: Config, now_dt: datetime) -> str:
    day_ago = iso_utc(now_dt - timedelta(hours=24))
    lines = [f"SPORT BET digest | {iso_utc(now_dt)}"]

    scanned = conn.execute(
        """
        SELECT COUNT(*) AS evaluated, COALESCE(SUM(decision = 'pass'), 0) AS passes
        FROM trades WHERE ts > ? AND status = 'candidate'
        """,
        (day_ago,),
    ).fetchone()
    lines.append(f"24h scan: {scanned['evaluated']} sides evaluated, {scanned['passes']} passing locks")

    top = conn.execute(
        """
        SELECT * FROM trades
        WHERE ts > ? AND decision = 'pass' AND predicted_lock IS NOT NULL
        ORDER BY predicted_lock DESC LIMIT 3
        """,
        (day_ago,),
    ).fetchall()
    for row in top:
        lines.append("  " + format_lock_ticket(dict(row)))

    near = conn.execute(
        """
        SELECT * FROM trades
        WHERE ts > ? AND decision = 'fail' AND predicted_lock IS NOT NULL
        ORDER BY predicted_lock DESC LIMIT 3
        """,
        (day_ago,),
    ).fetchall()
    if near:
        lines.append("Near misses (best failed locks, live-watch candidates):")
        for row in near:
            lines.append(
                f"  {row['hr_side']} lock ${row['predicted_lock']:.2f} - {row['reject_reasons']}"
            )

    positions = open_shadow_positions(conn, iso_utc(now_dt - timedelta(hours=6)))
    outlay = sum(float(p["outlay"] or 0) for p in positions.values())
    hr_committed = sum(
        float(p["stake"] or 0)
        for p in positions.values()
        if (p.get("stake_type") or "cash") == "cash"
    )
    kalshi_committed = sum(
        float(p["kalshi_cost"] or 0) + float(p["kalshi_fee"] or 0) for p in positions.values()
    )
    venue_float = cfg.bankroll / 2
    lines.append(
        f"Open shadow positions: {len(positions)} | outlay ${outlay:.2f} | "
        f"HR ${hr_committed:.2f}/{venue_float:.0f} | Kalshi ${kalshi_committed:.2f}/{venue_float:.0f}"
    )

    # §6.2: rebalancing is manual but prompted when a venue's available float
    # drifts below the band
    band = cfg.rebalance_band_pct * cfg.bankroll
    low_venues = [
        name
        for name, committed in (("HR", hr_committed), ("Kalshi", kalshi_committed))
        if venue_float - committed < band
    ]
    if low_venues:
        lines.append(
            f"REBALANCE: {' and '.join(low_venues)} available float below "
            f"{cfg.rebalance_band_pct:.0%} of combined bankroll (${band:.2f}) - "
            "move money between venues (design §6.2)"
        )

    lines.append(
        "Halt conditions: no automated halt monitors yet (design §11, lands with "
        "Phase 2 execution); kill criteria are manual until then"
    )

    checks = conn.execute(
        "SELECT COUNT(*) AS n FROM trades WHERE status = 'go_check' AND ts > ?", (day_ago,)
    ).fetchone()["n"]
    errors = conn.execute(
        "SELECT COUNT(*) AS n FROM trades WHERE status = 'error' AND ts > ?", (day_ago,)
    ).fetchone()["n"]
    fetch_failures = conn.execute(
        "SELECT COUNT(*) AS n FROM fetch_log WHERE status = 'failure' AND ts > ?", (day_ago,)
    ).fetchone()["n"]
    lines.append(f"24h ops: {checks} go-checks, {errors} evaluation errors, {fetch_failures} fetch failures")

    credits = conn.execute(
        """
        SELECT requests_remaining FROM fetch_log
        WHERE requests_remaining IS NOT NULL ORDER BY id DESC LIMIT 1
        """
    ).fetchone()
    if credits:
        lines.append(f"Odds API credits remaining: {credits['requests_remaining']}")

    clv = conn.execute(
        """
        SELECT COUNT(*) AS total,
               COALESCE(SUM(closing_odds IS NOT NULL), 0) AS closed,
               COALESCE(SUM(result IS NOT NULL), 0) AS graded
        FROM signals
        """
    ).fetchone()
    lines.append(f"CLV pipeline: {clv['total']} signals, {clv['closed']} with closing odds, {clv['graded']} graded")

    # Gate 1 counts locks that SURVIVE re-check (active_work.md): a pair is
    # surviving only if it has both a passing candidate and a passing go-check
    gate = conn.execute(
        """
        SELECT COUNT(*) AS pairs, MIN(first_ts) AS first_ts
        FROM (
            SELECT c.event_id, c.hr_side, MIN(c.ts) AS first_ts
            FROM trades AS c
            WHERE c.decision = 'pass' AND c.status = 'candidate'
              AND EXISTS (
                SELECT 1 FROM trades AS g
                WHERE g.status = 'go_check' AND g.decision = 'pass'
                  AND g.event_id = c.event_id AND g.hr_side = c.hr_side
              )
            GROUP BY c.event_id, c.hr_side
        )
        """
    ).fetchone()
    since = f" since {str(gate['first_ts'])[:10]}" if gate["first_ts"] else ""
    lines.append(
        f"Gate 1 progress: {gate['pairs']}/{GATE1_TARGET_LOCKS} locks surviving re-check{since}, "
        f"{checks} go-checks in 24h (target: 2+ weeks; surviving = passing candidate + passing go-check)"
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Morning digest of shadow trading state.")
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--push", action="store_true", help="also send the digest via ntfy")
    args = parser.parse_args()

    cfg = load_config(args.config)
    conn = connect_db(args.db)
    init_db(conn)
    try:
        text = build_digest(conn, cfg, datetime.now(timezone.utc))
    finally:
        conn.close()
    print(text)
    if args.push:
        if send_push(cfg.ntfy_topic, text, title="SPORT BET digest"):
            print("digest pushed")
        else:
            print("digest push failed (is ntfy_topic set in config.json?)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
