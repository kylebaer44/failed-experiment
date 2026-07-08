from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


DEFAULT_DB_PATH = "odds.sqlite3"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def connect_db(path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                payload TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS fetch_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                status TEXT NOT NULL,
                requests_remaining TEXT,
                requests_used TEXT,
                message TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS comparison_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                event_id TEXT,
                commence_time TEXT,
                market TEXT,
                point REAL,
                side TEXT,
                reason TEXT NOT NULL,
                details TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL,
                commence_time TEXT NOT NULL,
                market TEXT NOT NULL,
                point REAL,
                side TEXT NOT NULL,
                hr_feed_odds REAL NOT NULL,
                pinn_odds REAL NOT NULL,
                p_star REAL NOT NULL,
                ev REAL NOT NULL,
                stake REAL NOT NULL,
                ts TEXT NOT NULL,
                qualifying_flag INTEGER NOT NULL,
                bet_odds REAL,
                closing_odds REAL,
                result TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                stage TEXT NOT NULL DEFAULT 'shadow',
                status TEXT NOT NULL,
                decision TEXT NOT NULL,
                reject_reasons TEXT,
                sport TEXT,
                event_id TEXT NOT NULL,
                commence_time TEXT,
                hr_side TEXT,
                hr_odds REAL,
                p_star REAL,
                value_leg_ev REAL,
                stake REAL,
                stake_type TEXT DEFAULT 'cash',
                kalshi_ticker TEXT,
                kalshi_side TEXT,
                contracts INTEGER,
                kalshi_avg_price REAL,
                kalshi_cost REAL,
                kalshi_fee REAL,
                predicted_lock REAL,
                outlay REAL,
                lock_pct REAL,
                hr_app_odds REAL,
                kalshi_fill_cost REAL,
                kalshi_fill_fee REAL,
                realized_lock REAL,
                result TEXT,
                settled_ts TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_trades_pair ON trades(event_id, hr_side)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS validation (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                vendor TEXT NOT NULL DEFAULT 'oddsapi',
                event_id TEXT NOT NULL,
                market TEXT NOT NULL,
                point REAL,
                side TEXT NOT NULL,
                feed_odds REAL NOT NULL,
                app_odds REAL NOT NULL,
                match_class TEXT NOT NULL CHECK (match_class IN ('exact', 'tick', 'divergent'))
            )
            """
        )


TRADES_COLUMNS = (
    "ts",
    "stage",
    "status",
    "decision",
    "reject_reasons",
    "sport",
    "event_id",
    "commence_time",
    "hr_side",
    "hr_odds",
    "p_star",
    "value_leg_ev",
    "stake",
    "stake_type",
    "kalshi_ticker",
    "kalshi_side",
    "contracts",
    "kalshi_avg_price",
    "kalshi_cost",
    "kalshi_fee",
    "predicted_lock",
    "outlay",
    "lock_pct",
    "hr_app_odds",
    "kalshi_fill_cost",
    "kalshi_fill_fee",
    "realized_lock",
    "result",
    "settled_ts",
)


def insert_trades(conn: sqlite3.Connection, rows) -> int:
    rows = list(rows)
    if not rows:
        return 0

    placeholders = ", ".join("?" for _ in TRADES_COLUMNS)
    columns = ", ".join(TRADES_COLUMNS)
    with conn:
        for row in rows:
            cur = conn.execute(
                f"INSERT INTO trades({columns}) VALUES ({placeholders})",
                tuple(row.get(column) for column in TRADES_COLUMNS),
            )
            row["id"] = int(cur.lastrowid)
    return len(rows)


def insert_snapshot(conn: sqlite3.Connection, ts: str, payload: str) -> int:
    with conn:
        cur = conn.execute("INSERT INTO snapshots(ts, payload) VALUES (?, ?)", (ts, payload))
    return int(cur.lastrowid)


def log_fetch(
    conn: sqlite3.Connection,
    ts: str,
    status: str,
    requests_remaining: str | None = None,
    requests_used: str | None = None,
    message: str | None = None,
) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO fetch_log(ts, status, requests_remaining, requests_used, message)
            VALUES (?, ?, ?, ?, ?)
            """,
            (ts, status, requests_remaining, requests_used, message),
        )


def latest_snapshot(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, ts, payload FROM snapshots ORDER BY id DESC LIMIT 1"
    ).fetchone()


def log_comparison(
    conn: sqlite3.Connection,
    ts: str,
    event_id: str | None,
    commence_time: str | None,
    market: str | None,
    point: float | None,
    side: str | None,
    reason: str,
    details: str | None = None,
) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO comparison_log(ts, event_id, commence_time, market, point, side, reason, details)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, event_id, commence_time, market, point, side, reason, details),
        )
