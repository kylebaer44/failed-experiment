"""Market Scout — liquidity census of Kalshi + Polymarket (Track A).

Sweeps both venues' PUBLIC market-data endpoints and aggregates per-category
liquidity so the next Plan-D-style candidate starts from a map, not a hunch:
per market it records touch prices/sizes, spread, 24h volume, open interest /
liquidity, and the venue's own rules text (feeding Track C for free); per
category it reports market counts, medians and totals. Spread medians are
computed over TWO-SIDED books only, with the two-sided fraction and a
relative (spread/mid) median alongside — a one-sided book's "spread" is
ask-minus-nothing and 2c-mid ladder buckets make absolute spreads look tight
(audit H2, 2026-07-07). `updated_age_s` (Kalshi `updated_time`) measures
market DEFINITION age, not quote freshness — median ~61 days on live data
(audit KNOWN-3); it is kept as a column, never read as a refresh signal.

Units are per-venue and NOT comparable across venues: Kalshi volume/OI are
CONTRACT counts (`*_fp` fields), Polymarket's are USD (audit H3). The report
labels units and never ranks the two venues in one mixed list.

Isolation: writes ONLY scout.sqlite3 (refuses the money/measurement DBs);
`report` opens it strictly read-only. Read-only GETs, no auth, no orders.
Census, not firehose: paged sweeps (loudly noting page-cap truncation), no
per-market orderbook calls (touch sizes ride along on the market payloads),
~30 requests per run. Plan D untouched.

Run:  py -3 tools/scout.py census            # sweep both venues -> scout.sqlite3
      py -3 tools/scout.py report            # ranked per-category table
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

KALSHI_BASE = "https://api.elections.kalshi.com/trade-api/v2"
GAMMA_URL = "https://gamma-api.polymarket.com/events"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
DEFAULT_DB = "scout.sqlite3"
TIMEOUT_S = 20
PAUSE_S = 0.4          # between paged requests: census politeness

# Polymarket tag slugs that name a category (first match wins); everything
# else falls into the first tag or "other".
_POLY_CATEGORY_TAGS = (
    "politics", "sports", "crypto", "economy", "finance", "science",
    "culture", "entertainment", "weather", "tech", "world", "elections",
)

# Category hygiene (audit KNOWN-2/H2): venue tags put pandemic markets in
# "weather" (hantavirus was the category's single highest-volume market).
# Title deny-terms re-bucket such rows into "<cat> [flagged-offtopic]" so the
# pollution is VISIBLE, never silently included in the category's aggregates.
_CATEGORY_DENY_TERMS: dict[str, tuple[str, ...]] = {
    "weather": ("pandemic", "virus", "ebola", "hantavirus", "outbreak",
                "epidemic", "vaccine", "disease"),
}

# Audit H3: Kalshi `volume_24h_fp`/`open_interest_fp` are CONTRACT counts;
# Polymarket `volume24hr`/`liquidityNum` are USD. Never rank one against the
# other.
VOLUME_UNITS = {"kalshi": "contracts", "polymarket": "USD"}


def open_db(path: str) -> sqlite3.Connection:
    if Path(path).name in ("odds.sqlite3", "live_probe.sqlite3", "poly_probe.sqlite3"):
        raise ValueError("scout refuses to open the money or measurement DBs")
    conn = sqlite3.connect(str(path), timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS scout_markets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_ts TEXT NOT NULL,
            venue TEXT NOT NULL,
            category TEXT,
            market_id TEXT NOT NULL,
            title TEXT,
            bid REAL, ask REAL, spread REAL,
            touch_size_usd REAL,
            volume_24h REAL,
            open_interest_usd REAL,
            updated_age_s REAL,
            rules TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS scout_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL, venue TEXT, requests INTEGER, markets INTEGER, note TEXT
        )"""
    )
    conn.commit()
    return conn


def open_db_ro(path: str) -> sqlite3.Connection:
    """Read-only connection for `report`: never creates or migrates anything,
    and a missing snapshot fails loudly instead of yielding an empty report."""
    if Path(path).name in ("odds.sqlite3", "live_probe.sqlite3", "poly_probe.sqlite3"):
        raise ValueError("scout refuses to open the money or measurement DBs")
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _f(x: Any) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def poly_category(tags: list | None) -> str:
    """First recognized category tag, else the first tag slug, else 'other'."""
    slugs = [str(t.get("slug") or "") for t in (tags or [])]
    for cat in _POLY_CATEGORY_TAGS:
        if cat in slugs:
            return cat
    return slugs[0] if slugs else "other"


def flag_category(category: str | None, title: str | None) -> str:
    """Re-bucket a market whose title hits its category's deny-terms into a
    visible '<cat> [flagged-offtopic]' bucket (audit KNOWN-2). Idempotent."""
    cat = category or "uncategorized"
    lowered = str(title or "").lower()
    for term in _CATEGORY_DENY_TERMS.get(cat.lower(), ()):
        if term in lowered:
            return f"{cat} [flagged-offtopic]"
    return cat


def kalshi_market_row(m: dict, categories: dict, now: datetime) -> dict | None:
    """Normalize one Kalshi /markets entry; None for combo/degenerate markets."""
    if m.get("mve_collection_ticker"):
        return None  # multi-leg combos are not a Plan-D-shaped instrument
    bid, ask = _f(m.get("yes_bid_dollars")), _f(m.get("yes_ask_dollars"))
    if bid is None and ask is None:
        return None
    # Touch: None when the size fields are absent (unmeasured), a real number
    # — including a measured 0 — when they are present (audit L8: the old
    # zero-fill fabricated $0 touches into the medians).
    touch_parts: list[float] = []
    if ask:
        size = _f(m.get("yes_ask_size_fp"))
        if size is not None:
            touch_parts.append(ask * size)
    if bid:
        size = _f(m.get("yes_bid_size_fp"))
        if size is not None:
            touch_parts.append(bid * size)
    age = None
    try:
        upd = datetime.fromisoformat(str(m.get("updated_time")).replace("Z", "+00:00"))
        age = (now - upd).total_seconds()
    except (TypeError, ValueError):
        pass
    return {
        "venue": "kalshi",
        "category": categories.get(str(m.get("event_ticker")), "uncategorized"),
        "market_id": str(m.get("ticker")),
        "title": m.get("title"),
        "bid": bid, "ask": ask,
        "spread": round(ask - bid, 4) if bid is not None and ask is not None else None,
        "touch_size_usd": round(sum(touch_parts), 2) if touch_parts else None,
        "volume_24h": _f(m.get("volume_24h_fp")),
        "open_interest_usd": _f(m.get("open_interest_fp")),
        "updated_age_s": age,
        "rules": (m.get("rules_primary") or "")[:1500],
    }


def poly_market_row(mk: dict, category: str, description: str) -> dict | None:
    bid, ask = _f(mk.get("bestBid")), _f(mk.get("bestAsk"))
    if bid is None and ask is None:
        return None
    title = mk.get("question")
    return {
        "venue": "polymarket",
        "category": flag_category(category, str(title or "")),
        "market_id": str(mk.get("id") or mk.get("slug")),
        "title": title,
        "bid": bid, "ask": ask,
        "spread": _f(mk.get("spread")),
        "touch_size_usd": None,  # gamma exposes no touch size; liquidityNum is book-wide
        "volume_24h": _f(mk.get("volume24hr")),
        "open_interest_usd": _f(mk.get("liquidityNum")),
        "updated_age_s": None,
        "rules": (description or "")[:1500],
    }


def sweep_kalshi(session: Any, max_event_pages: int = 20,
                 now: datetime | None = None) -> tuple[list[dict], int, bool]:
    """Sweep via /events?with_nested_markets=true: category and markets arrive
    together, and the multi-leg combo flood in the flat /markets feed (page 1
    was 200/200 MVE combos when probed 2026-07-07) never enters the stream.

    Returns (rows, requests_made, truncated). truncated=True means the page
    cap was hit with a cursor remaining — the census is a FLOOR, and since
    /events ordering is unspecified, whole categories may be absent
    (audit finding 4: the old sweep stopped mid-stream silently)."""
    now = now or datetime.now(timezone.utc)
    requests_made = 0
    rows: list[dict] = []
    cursor = None
    for _ in range(max_event_pages):
        params = {"limit": "200", "status": "open", "with_nested_markets": "true"}
        if cursor:
            params["cursor"] = cursor
        payload = session.get(f"{KALSHI_BASE}/events", params=params,
                              headers=UA, timeout=TIMEOUT_S).json()
        requests_made += 1
        for e in payload.get("events") or []:
            cat = {str(e.get("event_ticker")): str(e.get("category") or "uncategorized")}
            for m in e.get("markets") or []:
                m.setdefault("event_ticker", e.get("event_ticker"))
                row = kalshi_market_row(m, cat, now)
                if row:
                    rows.append(row)
        cursor = payload.get("cursor")
        if not cursor:
            break
        time.sleep(PAUSE_S)
    truncated = bool(cursor)
    if truncated:
        print(f"WARNING: kalshi census truncated at {max_event_pages} pages "
              f"({len(rows)} markets, cursor remained) — totals are floors and "
              "whole categories may be missing")
    return rows, requests_made, truncated


def sweep_polymarket(session: Any, max_pages: int = 6) -> tuple[list[dict], int, bool]:
    """Top-events-by-volume slice of the gamma feed. Returns (rows,
    requests_made, truncated); truncated=True when the full page cap was
    swept without draining — i.e. the census is a top-N slice, not the whole
    venue (audit finding 4)."""
    rows: list[dict] = []
    requests_made = 0
    pages_full = 0
    for off in range(0, max_pages * 100, 100):
        payload = session.get(GAMMA_URL, params={
            "closed": "false", "limit": "100", "offset": str(off),
            "order": "volume24hr", "ascending": "false",
        }, headers=UA, timeout=TIMEOUT_S).json()
        requests_made += 1
        evs = payload if isinstance(payload, list) else payload.get("data", [])
        if not evs:
            break
        pages_full += 1
        for e in evs:
            cat = poly_category(e.get("tags"))
            desc = str(e.get("description") or "")
            for mk in e.get("markets") or []:
                if mk.get("closed"):
                    continue
                row = poly_market_row(mk, cat, desc)
                if row:
                    rows.append(row)
        time.sleep(PAUSE_S)
    truncated = pages_full == max_pages
    if truncated:
        print(f"WARNING: polymarket census is a top-{max_pages * 100}-events-"
              "by-volume slice (cap swept without draining) — the long tail "
              "is not represented")
    return rows, requests_made, truncated


def store(conn: sqlite3.Connection, rows: list[dict], venue: str,
          n_requests: int, note: str = "") -> None:
    ts = _now()
    with conn:
        for r in rows:
            conn.execute(
                """INSERT INTO scout_markets(run_ts, venue, category, market_id,
                    title, bid, ask, spread, touch_size_usd, volume_24h,
                    open_interest_usd, updated_age_s, rules)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (ts, r["venue"], r["category"], r["market_id"], r["title"],
                 r["bid"], r["ask"], r["spread"], r["touch_size_usd"],
                 r["volume_24h"], r["open_interest_usd"], r["updated_age_s"],
                 r["rules"]))
        conn.execute("INSERT INTO scout_runs(ts, venue, requests, markets, note) "
                     "VALUES (?,?,?,?,?)", (ts, venue, n_requests, len(rows), note))


def _median(xs: list) -> float | None:
    """Proper median: mean of the two central values on even n (the old
    upper-middle pick biased even-length medians upward — audit L8)."""
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    mid = len(xs) // 2
    med = xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2.0
    return round(med, 4)


def report(conn: sqlite3.Connection, min_markets: int = 5) -> tuple[list[dict], list[str]]:
    """Per (venue, category) aggregates from each venue's LATEST run, deduped
    by market_id. Returns (rows, notes); notes carry venue-level conditions
    (empty sweep, census truncation, missing runs) that used to vanish."""
    out: list[dict] = []
    notes: list[str] = []
    for venue in ("kalshi", "polymarket"):
        run = conn.execute(
            "SELECT ts, note FROM scout_runs WHERE venue=? ORDER BY ts DESC, id DESC LIMIT 1",
            (venue,)).fetchone()
        if not run:
            notes.append(f"{venue}: no census runs in the snapshot DB")
            continue
        last, run_note = run[0], run[1] or ""
        if run_note:
            notes.append(f"{venue}: census note: {run_note}")
        # Dedupe by market_id inside the run (audit KNOWN-1): offset paging
        # over a live volume-sorted list can list one market twice.
        rows = conn.execute(
            """SELECT category, spread, touch_size_usd, volume_24h,
                      open_interest_usd, updated_age_s, bid, ask, title
               FROM scout_markets
               WHERE venue=? AND run_ts=? AND id IN (
                   SELECT MAX(id) FROM scout_markets
                   WHERE venue=? AND run_ts=? GROUP BY market_id)""",
            (venue, last, venue, last)).fetchall()
        if not rows:
            notes.append(f"{venue}: VENUE SWEEP EMPTY (run {last}) — venue "
                         "omitted from the table; re-census before relying on it")
            continue
        by_cat: dict[str, list] = {}
        for r in rows:
            # flag_category also repairs categories stored by pre-fix censuses
            by_cat.setdefault(flag_category(r[0], r[8]), []).append(r)
        for cat, rs in by_cat.items():
            # flagged-offtopic buckets are diagnostic: always shown, however
            # small — hiding them would re-silence the pollution they exist
            # to expose (audit KNOWN-2)
            if len(rs) < min_markets and not cat.endswith("[flagged-offtopic]"):
                continue
            fresh = [1 for r in rs if r[5] is not None and r[5] < 3600]
            aged = [r for r in rs if r[5] is not None]
            # Two-sided = a real bid AND a real ask (Kalshi encodes "no bid"
            # as 0). One-sided books have spread = ask - nothing (audit H2).
            two_sided = [r for r in rs if (r[6] or 0) > 0 and (r[7] or 0) > 0]
            rel = [r[1] / ((r[6] + r[7]) / 2.0)
                   for r in two_sided
                   if r[1] is not None and (r[6] + r[7]) > 0]
            out.append({
                "venue": venue, "category": cat, "markets": len(rs),
                "pct_two_sided": round(len(two_sided) / len(rs), 2),
                "median_spread": _median([r[1] for r in two_sided]),
                "median_rel_spread": _median(rel),
                "median_touch_usd": _median([r[2] for r in rs]),
                "volume_24h_total": round(sum(r[3] or 0 for r in rs)),
                "volume_units": VOLUME_UNITS.get(venue, "?"),
                "oi_or_liq_total": round(sum(r[4] or 0 for r in rs)),
                "refresh_lt_1h_frac": round(len(fresh) / len(aged), 2) if aged else None,
            })
    # Venue-major sort: rows are ranked WITHIN a venue only — Kalshi volume is
    # contracts, Polymarket's is dollars (audit H3), so a cross-venue ranking
    # would compare incommensurable numbers.
    out.sort(key=lambda r: (r["venue"], -(r["volume_24h_total"] or 0)))
    return out, notes


def _print_report(rows: list[dict], notes: list[str]) -> None:
    for note in notes:
        print(f"NOTE: {note}")
    for venue in ("kalshi", "polymarket"):
        vrows = [r for r in rows if r["venue"] == venue]
        if not vrows:
            continue
        units = vrows[0]["volume_units"]
        print(f"\n== {venue} -- volume/OI in {units.upper()}; spread medians over "
              "two-sided books only ==")
        print(f"{'category':32s} {'mkts':>5s} {'2side%':>6s} {'med_spread':>10s} "
              f"{'rel_spr':>7s} {'med_touch$':>10s} {'vol24h':>12s} {'oi/liq':>12s} "
              f"{'upd<1h':>6s}")
        for r in vrows:
            pct = f"{r['pct_two_sided']:.0%}" if r["pct_two_sided"] is not None else "-"
            print(f"{r['category'][:32]:32s} {r['markets']:5d} {pct:>6s} "
                  f"{str(r['median_spread']):>10s} {str(r['median_rel_spread']):>7s} "
                  f"{str(r['median_touch_usd']):>10s} {r['volume_24h_total']:12,.0f} "
                  f"{r['oi_or_liq_total']:12,.0f} {str(r['refresh_lt_1h_frac']):>6s}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    c = sub.add_parser("census", help="sweep both venues into scout.sqlite3")
    c.add_argument("--db", default=DEFAULT_DB)
    r = sub.add_parser("report", help="ranked per-category liquidity table")
    r.add_argument("--db", default=DEFAULT_DB)
    r.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.command == "census":
        conn = open_db(args.db)
        try:
            session = requests.Session()
            k_rows, k_req, k_trunc = sweep_kalshi(session)
            store(conn, k_rows, "kalshi", k_req,
                  note="TRUNCATED at page cap (floor, not full venue)" if k_trunc else "")
            print(f"kalshi: {len(k_rows)} markets in {k_req} requests")
            p_rows, p_req, p_trunc = sweep_polymarket(session)
            store(conn, p_rows, "polymarket", p_req,
                  note="top-N-by-volume slice (cap swept)" if p_trunc else "")
            print(f"polymarket: {len(p_rows)} markets in {p_req} requests")
        finally:
            conn.close()
        return 0

    conn = open_db_ro(args.db)
    try:
        rows, notes = report(conn)
    finally:
        conn.close()
    if args.json:
        print(json.dumps({"notes": notes, "rows": rows}, indent=2))
    else:
        _print_report(rows, notes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
