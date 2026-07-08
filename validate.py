from __future__ import annotations

import argparse

from db import DEFAULT_DB_PATH, connect_db, init_db, utc_now_iso


MATCH_CLASSES = {"exact", "tick", "divergent"}


def log_validation(
    db_path: str,
    event_id: str,
    market: str,
    side: str,
    feed_odds: float,
    app_odds: float,
    match_class: str,
    point: float | None = None,
    vendor: str = "oddsapi",
    ts: str | None = None,
) -> None:
    if match_class not in MATCH_CLASSES:
        raise ValueError("match_class must be one of exact, tick, divergent")

    conn = connect_db(db_path)
    init_db(conn)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO validation(
                    ts, vendor, event_id, market, point, side, feed_odds, app_odds, match_class
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts or utc_now_iso(),
                    vendor,
                    event_id,
                    market,
                    point,
                    side,
                    feed_odds,
                    app_odds,
                    match_class,
                ),
            )
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Log a manual sportsbook app spot-check.")
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--vendor", default="oddsapi")
    parser.add_argument("--event-id", required=True)
    parser.add_argument("--market", required=True, choices=("h2h", "spreads", "totals"))
    parser.add_argument("--point", type=float)
    parser.add_argument("--side", required=True)
    parser.add_argument("--feed-odds", required=True, type=float)
    parser.add_argument("--app-odds", required=True, type=float)
    parser.add_argument("--match-class", required=True, choices=sorted(MATCH_CLASSES))
    args = parser.parse_args()

    log_validation(
        db_path=args.db,
        vendor=args.vendor,
        event_id=args.event_id,
        market=args.market,
        point=args.point,
        side=args.side,
        feed_odds=args.feed_odds,
        app_odds=args.app_odds,
        match_class=args.match_class,
    )
    print("validation_logged=1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
