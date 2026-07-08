"""Polymarket tennis shadow probe — isolated, read-only market-data collector.

Plan D companion (docs/design/plan_d_tennis_slowwindow.md): records Polymarket
order books for main-draw Wimbledon singles so a dual-venue comparison exists
whichever way the Kalshi Phase-0 verdict goes. Analysis joins these rows to
live_probe.sqlite3's Pinnacle fair ticks offline by player pair + timestamp —
this probe reads ONLY Polymarket and writes ONLY poly_probe.sqlite3.

Isolation guarantees (mirrors livecollect.py's posture):
- Refuses to open odds.sqlite3 or live_probe.sqlite3.
- Public market-data GETs only (gamma events + CLOB books). No account, no
  credentials, no orders, no trading.
- Fail-closed match selection: strict title grammar + tennis.resolve_player;
  anything unparseable is skipped and logged, never guessed.

Endpoint shapes verified live 2026-07-07:
- https://gamma-api.polymarket.com/events?tag_slug=tennis&closed=false
  (paged; match events titled "Wimbledon ATP: <Player> vs <Player>"; one
  binary market per match, clobTokenIds = [token_side_a, token_side_b],
  outcomes = the two player names)
- https://clob.polymarket.com/book?token_id=... -> {bids:[{price,size}...],
  asks:[...]} (strings, dollars 0-1)

Run:  py -3 tools/polyprobe.py collect           # 15s loop, Ctrl+C to stop
      py -3 tools/polyprobe.py collect --once    # single pass (smoke test)
"""
from __future__ import annotations

import argparse
import json
import msvcrt
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests

import replay_poly as RP
import tennis as T

GAMMA_URL = "https://gamma-api.polymarket.com/events"
BOOK_URL = "https://clob.polymarket.com/book"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
DEFAULT_DB = "poly_probe.sqlite3"
CADENCE_S = 15
DISCOVERY_EVERY_S = 600
MAX_TRACKED = 16
TIMEOUT_S = 15

# Main-draw singles only, fail closed: tournament + tour marker + "A vs B".
# Excludes Juniors/Doubles/Qualification/ITF/Challenger by construction (they
# never match this grammar; "(Doubles)" etc. appear before the colon).
_TITLE_RE = re.compile(r"^(Wimbledon) (ATP|WTA): ([^:]+?) vs ([^:]+)$")

# Path (b) grammar: any "Tournament: A vs B" (no second colon anywhere) —
# accepted ONLY when the canonical pair is cross-validated against the main
# collector's recent live pairs (main-tour by construction). Never trusted on
# its own: Polymarket's tour-stop title format is unverified.
_ANY_TITLE_RE = re.compile(r"^([^:]+): ([^:]+?) vs ([^:]+)$")


def acquire_lock(lock_path: str):
    """Exclusive single-instance lock (dual-writer guard; see the livecollect
    2026-07-06 incident). Returns an open handle to hold for the process
    lifetime, or None if another instance holds it. The OS releases the lock
    on process exit/crash, so there is no stale-lock case."""
    fh = open(lock_path, "a")
    try:
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        fh.close()
        return None
    return fh


def parse_any_match_title(title: str | None) -> tuple[str, str] | None:
    """(canonical_a, canonical_b) for a 'Tournament: A vs B' singles title,
    or None. Deny-tier terms in the tournament segment reject; players must
    resolve; derivative markets ('Completed Match:', set/total lines) never
    match because a second colon is not allowed anywhere."""
    m = _ANY_TITLE_RE.match(str(title or "").strip())
    if not m or T._denied(m.group(1)):
        return None
    a, b = T.resolve_player(m.group(2)), T.resolve_player(m.group(3))
    if not a or not b or a == b:
        return None
    return a, b


def recent_live_pairs(live_db: str = "live_probe.sqlite3", hours: float = 48.0,
                      require_fair: bool = False) -> dict:
    """{frozenset({canonical_a, canonical_b}): sport_key} from the main
    collector's recent tennis rows — main-tour by construction (the
    HR/Pinnacle classifiers already filtered them). Read-only; returns {} on
    any failure (path (b) then simply stays closed).

    require_fair=True additionally demands Pinnacle fair on the rows — the
    correct "actually in-play" signal for the cadence check, because a
    suspended match keeps its Kalshi market open (livecollect keeps writing
    Kalshi-only rows) without being playable or joinable."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)) \
        .isoformat(timespec="seconds").replace("+00:00", "Z")
    fair = "AND pin_home_pstar IS NOT NULL" if require_fair else ""
    try:
        conn = sqlite3.connect(f"file:{live_db}?mode=ro", uri=True, timeout=10)
        rows = conn.execute(
            f"""SELECT DISTINCT sport, event_key FROM live_obs
               WHERE sport IN ('tennis_atp','tennis_wta') AND ts_utc >= ? {fair}""",
            (cutoff,)).fetchall()
        conn.close()
    except Exception:  # noqa: BLE001 - collector must not die on a read miss
        return {}
    out: dict = {}
    for sport, key in rows:
        parsed = RP.parse_live_event_key(key)
        if parsed:
            out[frozenset((parsed[0], parsed[1]))] = sport
    return out


def qualify_title(title: str | None, live_pairs: dict | None) -> tuple[str, str, str] | None:
    """Discovery qualification, fail closed. Path (a): strict Wimbledon
    grammar. Path (b): any-tournament grammar, accepted only when the
    canonical pair matches a recent main-collector live pair."""
    parsed = parse_match_title(title)
    if parsed:
        return parsed
    if not live_pairs:
        return None
    pb = parse_any_match_title(title)
    if not pb:
        return None
    sport = live_pairs.get(frozenset(pb))
    if not sport:
        return None
    return sport, pb[0], pb[1]


def parse_match_title(title: str | None) -> tuple[str, str, str] | None:
    """('tennis_atp'|'tennis_wta', canonical_a, canonical_b) or None."""
    if not title:
        return None
    m = _TITLE_RE.match(str(title).strip())
    if not m:
        return None
    if T._denied(m.group(1) + " " + m.group(3) + " " + m.group(4)):
        return None
    a = T.resolve_player(m.group(3))
    b = T.resolve_player(m.group(4))
    if not a or not b or a == b:
        return None
    sport = "tennis_atp" if m.group(2) == "ATP" else "tennis_wta"
    return sport, a, b


def best_bid(levels: list[dict]) -> float | None:
    prices = [float(x["price"]) for x in levels or [] if float(x.get("size", 0)) > 0]
    return max(prices) if prices else None


def best_ask(levels: list[dict]) -> float | None:
    prices = [float(x["price"]) for x in levels or [] if float(x.get("size", 0)) > 0]
    return min(prices) if prices else None


def open_db(path: str) -> sqlite3.Connection:
    name = Path(path).name
    if name in ("odds.sqlite3", "live_probe.sqlite3"):
        raise ValueError("polyprobe refuses to open the money or livecollect DBs")
    conn = sqlite3.connect(str(path), timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS poly_obs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_utc TEXT NOT NULL,
            sport TEXT NOT NULL,
            event_slug TEXT NOT NULL,
            title TEXT,
            player_a TEXT, player_b TEXT,
            token_a TEXT, token_b TEXT,
            best_bid_a REAL, best_ask_a REAL,
            best_bid_b REAL, best_ask_b REAL,
            bids_a TEXT, asks_a TEXT, bids_b TEXT, asks_b TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS probe_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL, status TEXT NOT NULL, message TEXT
        )"""
    )
    conn.commit()
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def log(conn: sqlite3.Connection, status: str, message: str) -> None:
    with conn:
        conn.execute("INSERT INTO probe_log(ts,status,message) VALUES (?,?,?)",
                     (_now(), status, message))


def discover(session: Any, live_pairs: dict | None = None) -> list[dict]:
    """Current main-draw singles markets, fail-closed. Returns tracked specs."""
    tracked: list[dict] = []
    seen_slugs: set = set()
    for off in range(0, 600, 100):
        r = session.get(GAMMA_URL, params={
            "tag_slug": "tennis", "closed": "false", "limit": "100",
            "offset": str(off), "order": "startDate", "ascending": "false",
        }, headers=UA, timeout=TIMEOUT_S)
        r.raise_for_status()
        evs = r.json()
        evs = evs if isinstance(evs, list) else evs.get("data", [])
        if not evs:
            break
        for e in evs:
            if e.get("slug") in seen_slugs:
                continue
            parsed = qualify_title(e.get("title"), live_pairs)
            if not parsed:
                continue
            # A match event carries the moneyline plus derivative markets
            # (set winners, totals, "Completed Match"). The moneyline is the
            # market whose question EXACTLY equals the event title — fail
            # closed if that identification is not unique.
            title = str(e.get("title") or "").strip()
            candidates = [
                mm for mm in (e.get("markets") or [])
                if str(mm.get("question") or "").strip() == title
                and not mm.get("closed")
            ]
            if len(candidates) != 1:
                continue
            m = candidates[0]
            ids = m.get("clobTokenIds")
            ids = json.loads(ids) if isinstance(ids, str) else ids
            if not ids or len(ids) != 2:
                continue
            sport, a, b = parsed
            seen_slugs.add(e.get("slug"))
            tracked.append({
                "sport": sport, "slug": e.get("slug"), "title": e.get("title"),
                "player_a": a, "player_b": b,
                "token_a": ids[0], "token_b": ids[1],
            })
        if len(tracked) >= MAX_TRACKED:
            break
    return tracked[:MAX_TRACKED]


def any_tracked_pair_inplay(tracked: list[dict],
                            live_db: str = "live_probe.sqlite3",
                            minutes: float = 15.0) -> bool:
    """Idle-politeness signal: is any tracked market's pair currently live on
    the main collector, WITH Pinnacle fair present? (Kalshi-only rows from a
    suspended match must not hold the fast cadence overnight.)"""
    pairs = recent_live_pairs(live_db, hours=minutes / 60.0, require_fair=True)
    return any(
        frozenset((s["player_a"], s["player_b"])) in pairs for s in tracked)


def fetch_book(session: Any, token: str) -> dict | None:
    r = session.get(BOOK_URL, params={"token_id": token}, headers=UA, timeout=TIMEOUT_S)
    if r.status_code != 200:
        return None
    return r.json()


def collect_pass(conn: sqlite3.Connection, session: Any, tracked: list[dict]) -> int:
    rows = 0
    for spec in tracked:
        try:
            ba = fetch_book(session, spec["token_a"])
            bb = fetch_book(session, spec["token_b"])
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            log(conn, "failure", f"book fetch {spec['slug']}: {exc}")
            continue
        if not ba and not bb:
            continue
        with conn:
            conn.execute(
                """INSERT INTO poly_obs(ts_utc, sport, event_slug, title,
                    player_a, player_b, token_a, token_b,
                    best_bid_a, best_ask_a, best_bid_b, best_ask_b,
                    bids_a, asks_a, bids_b, asks_b)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (_now(), spec["sport"], spec["slug"], spec["title"],
                 spec["player_a"], spec["player_b"],
                 spec["token_a"], spec["token_b"],
                 best_bid((ba or {}).get("bids")), best_ask((ba or {}).get("asks")),
                 best_bid((bb or {}).get("bids")), best_ask((bb or {}).get("asks")),
                 json.dumps((ba or {}).get("bids") or []),
                 json.dumps((ba or {}).get("asks") or []),
                 json.dumps((bb or {}).get("bids") or []),
                 json.dumps((bb or {}).get("asks") or [])))
        rows += 1
    return rows


IDLE_CADENCE_S = 60          # no tracked pair in-play on the main collector
FAILURE_BACKOFF_S = (15, 60, 300)  # consecutive discovery failures


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect", help="poll Polymarket tennis books")
    c.add_argument("--db", default=DEFAULT_DB)
    c.add_argument("--live-db", default="live_probe.sqlite3",
                   help="main collector DB, read-only (pair cross-check + idle signal)")
    c.add_argument("--once", action="store_true", help="single pass and exit")
    args = ap.parse_args()

    lock = acquire_lock(str(Path(args.db).with_suffix(".lock")))
    if lock is None:
        print("another polyprobe holds the lock; exiting")
        try:
            conn = open_db(args.db)
            log(conn, "lock_refused", "another polyprobe holds the lock")
            conn.close()
        except Exception:  # noqa: BLE001
            pass
        return 0  # deliberate: Task Scheduler must not thrash on restart-on-failure

    conn = open_db(args.db)
    session = requests.Session()
    tracked: list[dict] = []
    last_discovery = 0.0
    fail_streak = 0
    fast = True
    log(conn, "start", "polyprobe collect starting (lock held)")
    try:
        while True:
            now = time.monotonic()
            if not tracked or now - last_discovery > DISCOVERY_EVERY_S:
                try:
                    tracked = discover(session, recent_live_pairs(args.live_db))
                    last_discovery = now
                    fail_streak = 0
                    log(conn, "discovery", f"tracking {len(tracked)} markets: "
                        + ", ".join(s["slug"] or "?" for s in tracked[:8]))
                except Exception as exc:  # noqa: BLE001
                    fail_streak += 1
                    log(conn, "failure", f"discovery (streak {fail_streak}): {exc}")
            rows = collect_pass(conn, session, tracked)
            log(conn, "collect", f"markets={len(tracked)} rows={rows}")
            print(f"{_now()} tracked={len(tracked)} rows={rows}")
            if args.once:
                break
            if fail_streak:
                sleep_s = FAILURE_BACKOFF_S[min(fail_streak, len(FAILURE_BACKOFF_S)) - 1]
            else:
                live_now = any_tracked_pair_inplay(tracked, args.live_db)
                if live_now != fast:
                    fast = live_now
                    log(conn, "cadence", "fast (pair in-play)" if fast
                        else f"idle ({IDLE_CADENCE_S}s; no tracked pair in-play)")
                sleep_s = CADENCE_S if fast else IDLE_CADENCE_S
            time.sleep(sleep_s)
    except KeyboardInterrupt:
        log(conn, "stop", "polyprobe stopped by user")
    finally:
        conn.close()
        lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
