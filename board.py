from __future__ import annotations

import argparse
import os
import time
from datetime import datetime, timedelta, timezone

from config import Config, load_config
from db import DEFAULT_DB_PATH, connect_db, init_db
from edge import STALE_AFTER, iso_utc, parse_utc
from locks import format_lock_ticket, open_shadow_positions


def source_status_line(message: str | None) -> str | None:
    """Board line from the latest success row's per-source states
    ('localodds fanduel=ok(69) hardrockbet=failed(0) ...'), flagging any
    source that is not ok/disabled. None for legacy (Odds API) messages.
    Audit H1/L5 lesson: the board must be able to show a dead source —
    the poller heartbeat alone reads green while a book 403s for hours."""
    if not message or not message.startswith("localodds "):
        return None
    body = message[len("localodds "):].strip()
    down = []
    for seg in body.split():
        name, eq, state = seg.partition("=")
        if eq and not (state.startswith("ok(") or state.startswith("disabled(")):
            down.append(name)
    line = f"Sources: {body}"
    if down:
        line += f"   [!! {', '.join(down)} NOT OK]"
    return line


def build_board(conn, cfg: Config, now_dt: datetime) -> str:
    lines = [f"=== SPORT BET board | {iso_utc(now_dt)} ==="]

    last_fetch = conn.execute(
        "SELECT ts, message FROM fetch_log WHERE status = 'success' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if last_fetch:
        age_min = (now_dt - parse_utc(last_fetch["ts"])).total_seconds() / 60
        beat = "OK" if age_min <= cfg.poll_minutes + 5 else "STALE - is the poller running?"
        poller_line = f"Poller: last fetch {last_fetch['ts']} ({age_min:.0f}m ago) [{beat}]"
    else:
        poller_line = "Poller: no fetches recorded yet"
    lines.append(poller_line)
    # per-source health (replaces the months-dead Odds API credits readout)
    src_line = source_status_line(last_fetch["message"] if last_fetch else None)
    if src_line:
        lines.append(src_line)

    scan = conn.execute(
        "SELECT ts, message FROM fetch_log WHERE status = 'lock_scan' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if scan:
        lines.append(f"Last scan: {scan['ts']} {scan['message']}")

    cutoff = iso_utc(now_dt - STALE_AFTER)
    fresh = conn.execute(
        """
        SELECT * FROM trades
        WHERE status = 'candidate' AND decision = 'pass' AND ts > ?
        ORDER BY id DESC
        """,
        (cutoff,),
    ).fetchall()
    lines.append("")
    if fresh:
        lines.append("ACTIONABLE TICKETS (confirm the HR app price, then run the command):")
        for row in fresh:
            lines.append("  " + format_lock_ticket(dict(row)))
            lines.append(f"    -> py -3 locks.py check --ticket {row['id']} --hr-odds <app price>")
    else:
        lines.append(
            "No actionable tickets right now "
            "(fresh passing locks appear here and push to your phone)."
        )

    positions = open_shadow_positions(conn, iso_utc(now_dt - timedelta(hours=6)))
    lines.append("")
    outlay = sum(float(p["outlay"] or 0) for p in positions.values())
    lines.append(f"Open shadow positions: {len(positions)} (outlay ${outlay:.2f})")
    for (_, side), position in positions.items():
        lines.append(f"  {side} | outlay ${float(position['outlay'] or 0):.2f}")

    checks = conn.execute(
        "SELECT * FROM trades WHERE status = 'go_check' ORDER BY id DESC LIMIT 5"
    ).fetchall()
    if checks:
        lines.append("")
        lines.append("Recent go-checks:")
        for check in checks:
            lines.append(
                f"  #{check['id']} {check['hr_side']} app {check['hr_app_odds']} "
                f"-> {check['decision']} ({check['reject_reasons'] or 'clean'})"
            )

    failures = conn.execute(
        "SELECT COUNT(*) AS n FROM fetch_log WHERE status = 'failure' AND ts > ?",
        (iso_utc(now_dt - timedelta(hours=24)),),
    ).fetchone()["n"]
    lines.append("")
    lines.append(f"Failures last 24h: {failures} | daily summary: py -3 digest.py")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Live console board of shadow trading state.")
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--config", default="config.json")
    parser.add_argument(
        "--watch", action="store_true", help="refresh every 30 seconds until Ctrl+C"
    )
    args = parser.parse_args()

    cfg = load_config(args.config)
    while True:
        conn = connect_db(args.db)
        init_db(conn)
        try:
            text = build_board(conn, cfg, datetime.now(timezone.utc))
        finally:
            conn.close()
        if args.watch:
            os.system("cls" if os.name == "nt" else "clear")
        print(text)
        if not args.watch:
            return 0
        try:
            time.sleep(30)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
