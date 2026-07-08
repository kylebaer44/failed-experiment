"""Polymarket Phase-0 replay — the contingent venue-transfer instrument.

Applies the PRE-REGISTERED Polymarket rule (docs/design/plan_d_tennis_slowwindow.md,
"Polymarket Phase-0 rule", 2026-07-07) to poly_probe.sqlite3 books joined
with live_probe.sqlite3's Pinnacle fair ticks. The rule is the frozen Kalshi
rule with EXACTLY ONE substitution: fee_rate 0.03 (Polymarket sports taker).
This tool's verdict is BINDING only via the activation clause: a
frequency-only Kalshi FAIL (contingency) or as the Polymarket arm of a
dual-venue Phase 1 after a Kalshi PASS. A behavior FAIL on Kalshi voids it.

One machinery, two venues: everything analytic is imported from
replay_slowwindow (Tick, find_events, analyze, verdict, dedup, power de-vig)
— this file only adapts Polymarket rows into Ticks. In Polymarket runs the
`kalshi_led` output fields read as "venue-led" (Pinnacle moved toward
Polymarket).

Join, fail closed at every step: poly players are canonical (polyprobe
resolves at capture); live_obs event_key names are canonicalized here; a
poly row maps onto exactly one Pinnacle event by unordered player pair with
tick times within 36h, sides by name identity, fair from the nearest
Pinnacle tick within 20s — any ambiguity or miss drops the row.

Run:  py -3 tools/replay_poly.py [--db-poly poly_probe.sqlite3]
      [--db-live live_probe.sqlite3] [--json] [--compare]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import replay_slowwindow as rw
import tennis as T

# The pre-registered Polymarket rule: Kalshi CONFIG with ONLY fee_rate swapped.
POLY_CONFIG = dict(rw.CONFIG, fee_rate=0.03)

JOIN_TOL_S = 20.0        # poly row must find Pinnacle fair within this window
PAIR_WINDOW_H = 36.0     # poly tick must fall within this of the live event's ticks


def normalize_levels(levels: list | None) -> list:
    """Polymarket [{'price': '0.55', 'size': '100'}, ...] -> [[0.55, 100.0], ...]."""
    out = []
    for lv in levels or []:
        try:
            p, s = float(lv["price"]), float(lv["size"])
        except (KeyError, TypeError, ValueError):
            continue
        if s > 0 and 0 < p < 1:
            out.append([p, s])
    return out


def map_side_a(player_a: str, player_b: str, home: str, away: str) -> str | None:
    """Which Pinnacle side is poly side A? 'home'/'away', or None (fail closed)."""
    pair_poly = {player_a, player_b}
    if pair_poly != {home, away} or player_a == player_b:
        return None
    return "home" if player_a == home else "away"


def parse_live_event_key(event_key: str) -> tuple[str, str, str] | None:
    """sport:Away Name@Home Name:date -> (canonical_home, canonical_away, date)."""
    parts = event_key.split(":")
    if len(parts) != 3 or "@" not in parts[1]:
        return None
    away_raw, home_raw = parts[1].split("@", 1)
    home = T.resolve_player(home_raw)
    away = T.resolve_player(away_raw)
    if not home or not away or home == away:
        return None
    return home, away, parts[2]


def nearest(ts, pin_ticks: list, tol_s: float = JOIN_TOL_S):
    """Nearest Pinnacle tick (sorted by ts) within tol, else None."""
    best, best_dt = None, tol_s + 1
    for pt in pin_ticks:  # lists are small (per event); linear scan is fine
        dt = abs((pt["ts"] - ts).total_seconds())
        if dt < best_dt:
            best, best_dt = pt, dt
    return best if best_dt <= tol_s else None


def load_pinnacle(conn: sqlite3.Connection) -> dict:
    """{(frozenset({home,away})): [{'ts','key','home','away','ph_dec','pa_dec','ph','pa'}...]}"""
    out: dict = {}
    for key, ts, phd, pad, ph, pa in conn.execute(
        """SELECT event_key, ts_utc, pin_home_dec, pin_away_dec,
                  pin_home_pstar, pin_away_pstar
           FROM live_obs WHERE sport IN ('tennis_atp','tennis_wta')
             AND pin_home_pstar IS NOT NULL AND pin_away_pstar IS NOT NULL
           ORDER BY ts_utc"""):
        parsed = parse_live_event_key(key)
        if not parsed:
            continue
        home, away, _date = parsed
        out.setdefault(frozenset((home, away)), []).append({
            "ts": rw.parse_ts(ts), "key": key, "home": home, "away": away,
            "ph_dec": phd, "pa_dec": pad, "ph": ph, "pa": pa,
        })
    return out


def build_ticks(poly_rows: list, pin_by_pair: dict) -> tuple[dict, dict]:
    """Join poly rows to Pinnacle fair -> {live_event_key: [rw.Tick]}, coverage."""
    ticks_by: dict = {}
    cov = {"poly_rows": len(poly_rows), "joined": 0, "no_pair": 0,
           "no_fair_within_tol": 0, "side_mismatch": 0, "dts": []}
    for r in poly_rows:
        pair = frozenset((r["player_a"], r["player_b"]))
        pin_ticks = pin_by_pair.get(pair)
        if not pin_ticks:
            cov["no_pair"] += 1
            continue
        ts = rw.parse_ts(r["ts_utc"])
        if not any(abs((pt["ts"] - ts).total_seconds()) <= PAIR_WINDOW_H * 3600
                   for pt in (pin_ticks[0], pin_ticks[-1])):
            cov["no_pair"] += 1
            continue
        pt = nearest(ts, pin_ticks)
        if pt is None:
            cov["no_fair_within_tol"] += 1
            continue
        side_a = map_side_a(r["player_a"], r["player_b"], pt["home"], pt["away"])
        if side_a is None or r["best_ask_a"] is None or r["best_ask_b"] is None:
            cov["side_mismatch"] += 1
            continue
        if side_a == "home":
            ask_h, ask_a = r["best_ask_a"], r["best_ask_b"]
            dep_h, dep_a = normalize_levels(r["asks_a"]), normalize_levels(r["asks_b"])
        else:
            ask_h, ask_a = r["best_ask_b"], r["best_ask_a"]
            dep_h, dep_a = normalize_levels(r["asks_b"]), normalize_levels(r["asks_a"])
        ticks_by.setdefault(pt["key"], []).append(rw.Tick(
            ts, pt["ph_dec"], pt["pa_dec"], pt["ph"], pt["pa"],
            ask_h, ask_a, dep_h, dep_a))
        cov["joined"] += 1
        cov["dts"].append(abs((pt["ts"] - ts).total_seconds()))
    for ticks in ticks_by.values():
        ticks.sort(key=lambda t: t.ts)
    dts = sorted(cov.pop("dts"))
    cov["median_join_dt_s"] = round(dts[len(dts) // 2], 2) if dts else None
    return ticks_by, cov


def load_poly_rows(conn: sqlite3.Connection) -> list:
    rows = []
    for r in conn.execute(
        """SELECT ts_utc, player_a, player_b, best_ask_a, best_ask_b, asks_a, asks_b
           FROM poly_obs ORDER BY ts_utc"""):
        rows.append({
            "ts_utc": r[0], "player_a": r[1], "player_b": r[2],
            "best_ask_a": r[3], "best_ask_b": r[4],
            "asks_a": json.loads(r[5] or "[]"), "asks_b": json.loads(r[6] or "[]"),
        })
    return rows


def compare_venues(conn_live: sqlite3.Connection, ticks_by: dict) -> dict:
    """Head-to-head DIAGNOSTIC (feeds no bar): Kalshi vs Polymarket spreads and
    deviation-from-fair on the same events at overlapping times."""
    out = {}
    for key, poly_ticks in ticks_by.items():
        krows = [
            {"ts": rw.parse_ts(ts), "ask_h": kh, "ask_a": ka}
            for ts, kh, ka in conn_live.execute(
                """SELECT ts_utc, kalshi_home_ask, kalshi_away_ask FROM live_obs
                   WHERE event_key = ? AND kalshi_home_ask IS NOT NULL
                     AND kalshi_away_ask IS NOT NULL ORDER BY ts_utc""", (key,))
        ]
        if not krows:
            continue
        pspreads, kspreads, pdevs, kdevs = [], [], [], []
        for t in poly_ticks:
            pspreads.append(t.ask_home + t.ask_away - 1.0)
            pdevs.append(max(t.pstar_home - t.ask_home, t.pstar_away - t.ask_away))
            kn = nearest(t.ts, krows)
            if kn:
                kspreads.append(kn["ask_h"] + kn["ask_a"] - 1.0)
                kdevs.append(max(t.pstar_home - kn["ask_h"], t.pstar_away - kn["ask_a"]))
        med = lambda xs: round(sorted(xs)[len(xs) // 2], 4) if xs else None
        out[key] = {
            "overlap_ticks": len(kspreads),
            "poly_median_spread": med(pspreads), "kalshi_median_spread": med(kspreads),
            "poly_median_best_dev": med(pdevs), "kalshi_median_best_dev": med(kdevs),
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db-poly", default="poly_probe.sqlite3")
    ap.add_argument("--db-live", default="live_probe.sqlite3")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--compare", action="store_true",
                    help="also print the Kalshi-vs-Polymarket head-to-head diagnostic")
    ap.add_argument("--no-dedup", action="store_true")
    args = ap.parse_args()

    conn_poly = sqlite3.connect(f"file:{args.db_poly}?mode=ro", uri=True, timeout=30)
    conn_live = sqlite3.connect(f"file:{args.db_live}?mode=ro", uri=True, timeout=30)
    try:
        ticks_by, coverage = build_ticks(load_poly_rows(conn_poly),
                                         load_pinnacle(conn_live))
        metrics = rw.analyze(ticks_by, POLY_CONFIG, dedup=not args.no_dedup)
        v, reasons = rw.verdict(metrics, POLY_CONFIG)
        out = {
            "config_note": "pre-registered Polymarket rule = Kalshi CONFIG with "
                           "fee_rate=0.03 ONLY; kalshi_led fields read as venue-led",
            "join_coverage": coverage,
            "polymarket": {k: v2 for k, v2 in metrics.items() if k != "events"},
            "polymarket_events": metrics["events"],
            "polymarket_verdict": v,
            "polymarket_verdict_reasons": reasons,
        }
        if args.compare:
            out["head_to_head_diagnostic_no_bar"] = compare_venues(conn_live, ticks_by)
    finally:
        conn_poly.close()
        conn_live.close()

    print(json.dumps(out, indent=2))
    if not args.json:
        print(f"\nPOLYMARKET PHASE-0 VERDICT (pre-registered rule; binding only per "
              f"activation clause): {v}")
        for r in reasons:
            print(f"  - {r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
