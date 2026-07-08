"""Poller liveness alarm.

Push a phone alert when the odds poller is *alive but not producing data* — a
wedged/hung process that the watchdog's process-presence check cannot catch.
Invoked by ``tools/poller_watchdog.ps1`` on EVERY watchdog pass (audit M8(a),
2026-07-07: previously skipped on the restart branch, so a crash-looping
poller was restarted forever and never liveness-checked; a stale-data alarm
right after a restart is a correct alarm, not noise).

Staleness = no ``success`` row in ``fetch_log`` within ``2 x poll_minutes``.
Never raises — a monitoring check must not be able to break the watchdog —
but it PRINTS one-line diagnostics (audit M8(b)): a failed alert push or an
internal failure lands in the watchdog transcript instead of vanishing, so
"no alert" stays distinguishable from "alert system broken".
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from alerts import send_push  # noqa: E402  (needs REPO on sys.path first)

DB_PATH = REPO / "odds.sqlite3"
CONFIG_PATH = REPO / "config.json"
STALE_FACTOR = 2.0

# Audit H1 (2026-07-07): the poller green-boards when ANY source returns, so a
# single dead source (HR served 403s for hours) stalls Model B accrual with no
# alarm. Per-source staleness is parsed from the success rows' message text
# ("hardrockbet=ok(42) pinnacle=ok(43) ..."), the only per-source record kept.
CRITICAL_SOURCES = ("hardrockbet", "pinnacle")
SOURCE_STALE_MINUTES = 30.0
_SOURCE_LOOKBACK_ROWS = 300  # ~10h at 2-min cadence


def latest_source_ok_age_minutes(db_path: str | Path, source: str,
                                 now: datetime) -> float | None:
    """Minutes since `source` last appeared as ok(...) in a success row, or
    None if it never did within the lookback window."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    try:
        rows = conn.execute(
            "SELECT ts, message FROM fetch_log WHERE status = 'success' "
            "ORDER BY id DESC LIMIT ?", (_SOURCE_LOOKBACK_ROWS,)).fetchall()
    finally:
        conn.close()
    needle = f"{source}=ok("
    for ts, msg in rows:
        if needle in (msg or ""):
            t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            return (now - t).total_seconds() / 60.0
    return None


def latest_success_age_minutes(db_path: str | Path, now: datetime) -> float | None:
    """Minutes since the most recent ``success`` fetch_log row, or None if the
    table has no successful fetch on record."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    try:
        row = conn.execute(
            "SELECT ts FROM fetch_log WHERE status = 'success' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    if not row or not row[0]:
        return None
    ts = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (now - ts).total_seconds() / 60.0


def is_stale(age_minutes: float | None, poll_minutes: float, factor: float = STALE_FACTOR) -> bool:
    """A missing row (None) or an age beyond ``factor * poll_minutes`` is stale."""
    if age_minutes is None:
        return True
    return age_minutes > factor * poll_minutes


def _push_or_report(push, topic: str, message: str, title: str) -> None:
    """Deliver an alert; if delivery reports failure, say so on stdout (audit
    M8(b) — a swallowed push failure makes a broken alert system look healthy)."""
    if not push(topic, message, title=title):
        print(f"liveness_check: ALERT PUSH FAILED (title={title!r}) — "
              "alert not delivered; alert system may be broken")


def check_and_alert(
    config_path: str | Path = CONFIG_PATH,
    db_path: str | Path = DB_PATH,
    now: datetime | None = None,
    push=send_push,
) -> bool:
    """Push an alert iff the poller has gone stale. Returns True when it alarmed."""
    now = now or datetime.now(timezone.utc)
    cfg = json.loads(Path(config_path).read_text())
    poll_minutes = float(cfg.get("poll_minutes", 30))
    topic = str(cfg.get("ntfy_topic", ""))
    age = latest_success_age_minutes(db_path, now)
    if is_stale(age, poll_minutes):
        if age is None:
            message = "SPORT BET poller: NO successful fetch on record"
        else:
            message = (
                f"SPORT BET poller STALE: no odds data in {int(age)}m "
                f"(poll interval {int(poll_minutes)}m). Check board.py."
            )
        _push_or_report(push, topic, message, "SPORT BET poller stalled")
        return True
    # Poller alive: check each critical source individually (audit H1 — a
    # dead source inside green 'success' rows must still alarm).
    alarmed = False
    for source in CRITICAL_SOURCES:
        src_age = latest_source_ok_age_minutes(db_path, source, now)
        if src_age is None or src_age > SOURCE_STALE_MINUTES:
            desc = "no ok in lookback window" if src_age is None \
                else f"last ok {int(src_age)}m ago"
            _push_or_report(
                push, topic,
                f"SPORT BET source DOWN: {source} ({desc}) while the poller "
                f"runs green — Model B accrual is stalling.",
                f"SPORT BET {source} feed down")
            alarmed = True
    return alarmed


def main() -> None:
    try:
        check_and_alert()
    except Exception as exc:  # noqa: BLE001 — a monitoring check must never crash the watchdog
        print(f"liveness_check: INTERNAL FAILURE (no liveness verdict was "
              f"reached): {exc}")


if __name__ == "__main__":
    main()
