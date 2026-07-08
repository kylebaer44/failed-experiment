"""Plan D Phase-0 replay: slow-window Kalshi-vs-Pinnacle deviation analysis.

Offline, read-only analysis of already-collected live_probe.sqlite3 ticks
(docs/design/plan_d_tennis_slowwindow.md, Phase 0). Measures, during FROZEN
game-states (Pinnacle fair unchanged), how often the executable Kalshi price
deviates from Pinnacle de-vig fair by more than the taker fee plus an edge
floor, and whether those deviations REVERT toward Pinnacle (harvestable noise)
or are KALSHI-LED (Pinnacle catches up to Kalshi = adverse selection).

Standalone by design: stdlib only, no imports from the money pipeline, no
network. The DB is opened strictly read-only (file:...?mode=ro). Never writes.

Verdict rule and thresholds are PRE-COMMITTED in CONFIG below — change them in
the plan doc first, then here, never silently.

Run:  py -3 tools/replay_slowwindow.py [--db live_probe.sqlite3] [--json]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime

CONFIG = {
    # Deviation event: net edge (fair - ask - taker fee) at or above this.
    "edge_floor": 0.015,
    # Frozen-state proxy: current tick's Pinnacle decimals equal previous
    # tick's, with the gap between ticks no larger than max_gap_s (ASSUMED
    # proxy; the collector records no tennis game clock/score).
    "max_gap_s": 45.0,
    # Reversion window: number of subsequent ticks examined per event.
    "lookahead_ticks": 8,
    # Gap considered closed when it shrinks to <= this fraction of gap0.
    "close_frac": 0.5,
    # Pinnacle move toward Kalshi beyond this = KALSHI_LED (float/tick noise
    # guard, 0.5 cent, ASSUMED).
    "pin_move_eps": 0.005,
    # Maker fill model (ASSUMED): resting buy at fair - 1 cent counts as
    # filled if a later ask within the window crosses to <= that price.
    "maker_offset": 0.01,
    # Kalshi taker fee rate (mirrors hedge.py:9; per-contract, no cent
    # rounding — fine for threshold math).
    "fee_rate": 0.07,
    # Sample-sufficiency gate for a BINDING verdict (tennis).
    "min_matches": 8,
    "min_ticks": 1500,
    # PASS requires all three; FAIL otherwise (on a sufficient sample).
    "pass_events_per_match": 1.0,
    "pass_reversion_rate": 0.60,
    "pass_max_kalshi_led": 0.25,
    # --- Pre-registered amendments (2026-07-07, sample still insufficient;
    # OWNER CONFIRMED 2026-07-07: A + B binding, C diagnostic — see plan doc
    # "Pre-registered amendments") ---
    # B: PASS additionally requires this fraction of events to survive
    # power de-vig (kills the multiplicative-longshot artifact).
    "pass_power_survival": 0.50,
    # --- Review amendments R2/R3 (pre-registered 2026-07-07, owner-confirmed,
    # adopted in the INSUFFICIENT regime: 1/8 matches at adoption time) ---
    # R2: among matches with >= consistency_min_events events, at least half
    # must individually show reversion >= pass_match_consistency (prevents a
    # single hot match carrying the pooled bar).
    "pass_match_consistency": 0.5,
    "consistency_min_events": 3,
    # R3: a deviation tick qualifies only if floor-clearing resting depth can
    # absorb a full clip (prevents phantom thin-top events). Fail closed when
    # no depth was recorded.
    "min_clip_usd": 25.0,
    # Dual-writer artifact guard: 2026-07-06 19:45-23:55Z two collector
    # instances double-wrote ticks; collapse consecutive same-event ticks
    # closer than this (keep the first). ON by default (--no-dedup to compare).
    "dedup_min_gap_s": 5.0,
    # Balance stratification: an event is "balanced" when the longshot's
    # multiplicative fair at event start is inside this band.
    "balanced_band": (0.35, 0.65),
}

TENNIS_SPORTS = ("tennis_atp", "tennis_wta")


def taker_fee(price: float, fee_rate: float = CONFIG["fee_rate"]) -> float:
    """Per-contract Kalshi taker fee in dollars (hedge.py formula, unrounded)."""
    return fee_rate * price * (1.0 - price)


def power_devig(dec_home: float, dec_away: float) -> tuple[float, float]:
    """Power-method de-vig: fair p_i = (1/d_i)^k with k solved so they sum
    to 1. Diagnostic alternative to the multiplicative devig_two_way —
    multiplicative overstates longshot fair value; power corrects for it.
    Bisection on k (f(k) = sum of powered implieds - 1 is decreasing in k)."""
    ih, ia = 1.0 / float(dec_home), 1.0 / float(dec_away)
    lo, hi = 0.25, 8.0
    for _ in range(80):
        k = (lo + hi) / 2.0
        if ih ** k + ia ** k > 1.0:
            lo = k
        else:
            hi = k
    k = (lo + hi) / 2.0
    return ih ** k, ia ** k


def dedup_ticks(ticks: list["Tick"], min_gap_s: float = CONFIG["dedup_min_gap_s"]) -> tuple[list["Tick"], int]:
    """Collapse consecutive same-event ticks closer than min_gap_s (keep the
    first). Guards against the 2026-07-06 dual-writer artifact; returns the
    kept ticks and the number dropped."""
    if not ticks:
        return ticks, 0
    kept = [ticks[0]]
    for t in ticks[1:]:
        if (t.ts - kept[-1].ts).total_seconds() >= min_gap_s:
            kept.append(t)
    return kept, len(ticks) - len(kept)


def parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


@dataclass
class Tick:
    ts: datetime
    pin_home_dec: float
    pin_away_dec: float
    pstar_home: float
    pstar_away: float
    ask_home: float
    ask_away: float
    depth_home: list | None = None  # [[price, contracts], ...] ask levels
    depth_away: list | None = None

    def pstar(self, side: str) -> float:
        return self.pstar_home if side == "home" else self.pstar_away

    def ask(self, side: str) -> float:
        return self.ask_home if side == "home" else self.ask_away

    def depth(self, side: str) -> list | None:
        return self.depth_home if side == "home" else self.depth_away


@dataclass
class Event:
    event_key: str
    side: str
    start_ts: str
    net_edge0: float      # fair - ask - fee at event start
    gap0: float           # fair - ask (fee-exclusive) at event start
    spread0: float        # ask_side + ask_opposite - 1 at event start
    run_ticks: int        # consecutive deviation ticks (dedup evidence)
    outcome: str          # REVERSION | KALSHI_LED | UNRESOLVED
    maker_filled: bool
    balanced: bool        # longshot multiplicative fair inside balanced_band
    survives_power: bool  # net edge still >= floor under power de-vig
    fillable0: float      # floor-clearing contracts at the start tick (R3)
    hold_ev: float        # entry EV/contract, no exit cost (diagnostic)
    scalp_pnl: float | None  # taker-taker P&L at first >=50% closure (diagnostic)
    soft: bool            # REVERSION with sub-eps Pinnacle move toward Kalshi


def load_ticks(conn: sqlite3.Connection, sports: tuple[str, ...]) -> dict[str, list[Tick]]:
    """Joint-usable ticks (Pinnacle fair + both Kalshi asks present) per event."""
    ph = ",".join("?" for _ in sports)
    rows = conn.execute(
        f"""SELECT event_key, ts_utc, pin_home_dec, pin_away_dec,
                   pin_home_pstar, pin_away_pstar, kalshi_home_ask, kalshi_away_ask,
                   kalshi_home_depth, kalshi_away_depth
            FROM live_obs
            WHERE sport IN ({ph})
              AND pin_home_pstar IS NOT NULL AND pin_away_pstar IS NOT NULL
              AND kalshi_home_ask IS NOT NULL AND kalshi_away_ask IS NOT NULL
            ORDER BY event_key, ts_utc""",
        sports,
    ).fetchall()
    out: dict[str, list[Tick]] = {}
    for r in rows:
        out.setdefault(r[0], []).append(
            Tick(parse_ts(r[1]), r[2], r[3], r[4], r[5], r[6], r[7],
                 json.loads(r[8]) if r[8] else None,
                 json.loads(r[9]) if r[9] else None)
        )
    return out


def fillable_contracts(tick: Tick, side: str, cfg: dict = CONFIG) -> float:
    """R3: resting contracts at ask levels still clearing the net-edge floor.
    Fail closed: no recorded depth means 0 fillable."""
    levels = tick.depth(side) or []
    fair = tick.pstar(side)
    return sum(
        float(c) for p, c in levels
        if fair - float(p) - taker_fee(float(p), cfg["fee_rate"]) >= cfg["edge_floor"]
    )


def tick_qualifies(tick: Tick, side: str, cfg: dict = CONFIG) -> bool:
    """Deviation tick = net edge over floor AND depth to absorb a full clip."""
    if net_edge(tick, side, cfg) < cfg["edge_floor"]:
        return False
    import math as _math
    need = _math.ceil(cfg["min_clip_usd"] / tick.ask(side))
    return fillable_contracts(tick, side, cfg) >= need


def is_frozen(ticks: list[Tick], i: int, cfg: dict = CONFIG) -> bool:
    """Tick i sits in a frozen window: Pinnacle decimals unchanged vs tick
    i-1 and the ticks are close enough in time to be consecutive."""
    if i == 0:
        return False
    prev, cur = ticks[i - 1], ticks[i]
    if (cur.ts - prev.ts).total_seconds() > cfg["max_gap_s"]:
        return False
    return (cur.pin_home_dec == prev.pin_home_dec
            and cur.pin_away_dec == prev.pin_away_dec)


def net_edge(tick: Tick, side: str, cfg: dict = CONFIG) -> float:
    ask = tick.ask(side)
    return tick.pstar(side) - ask - taker_fee(ask, cfg["fee_rate"])


def _classify_detail(ticks: list[Tick], i0: int, side: str, cfg: dict = CONFIG
                     ) -> tuple[str, Tick | None]:
    """(outcome, closure tick or None) for the event starting at i0."""
    gap0 = ticks[i0].pstar(side) - ticks[i0].ask(side)
    pstar0 = ticks[i0].pstar(side)
    if gap0 <= 0:
        return "UNRESOLVED", None
    for t in ticks[i0 + 1: i0 + 1 + cfg["lookahead_ticks"]]:
        gap_t = t.pstar(side) - t.ask(side)
        if gap_t <= cfg["close_frac"] * gap0:
            if t.pstar(side) <= pstar0 - cfg["pin_move_eps"]:
                return "KALSHI_LED", t
            return "REVERSION", t
    return "UNRESOLVED", None


def classify(ticks: list[Tick], i0: int, side: str, cfg: dict = CONFIG) -> str:
    """REVERSION / KALSHI_LED / UNRESOLVED for the event starting at i0."""
    return _classify_detail(ticks, i0, side, cfg)[0]


def maker_filled(ticks: list[Tick], i0: int, side: str, cfg: dict = CONFIG) -> bool:
    rest = ticks[i0].pstar(side) - cfg["maker_offset"]
    return any(
        t.ask(side) <= rest
        for t in ticks[i0 + 1: i0 + 1 + cfg["lookahead_ticks"]]
    )


def find_events(event_key: str, ticks: list[Tick], cfg: dict = CONFIG) -> list[Event]:
    """Deviation events per side: maximal runs of net_edge >= floor whose
    START tick lies in a frozen window (dedup: one event per run)."""
    events: list[Event] = []
    for side in ("home", "away"):
        opp = "away" if side == "home" else "home"
        i, n = 0, len(ticks)
        while i < n:
            if tick_qualifies(ticks[i], side, cfg) and is_frozen(ticks, i, cfg):
                j = i
                while (j + 1 < n
                       and tick_qualifies(ticks[j + 1], side, cfg)
                       and (ticks[j + 1].ts - ticks[j].ts).total_seconds() <= cfg["max_gap_s"]):
                    j += 1
                t0 = ticks[i]
                lo_band, hi_band = cfg["balanced_band"]
                pow_h, pow_a = power_devig(t0.pin_home_dec, t0.pin_away_dec)
                pow_fair = pow_h if side == "home" else pow_a
                outcome, t_close = _classify_detail(ticks, i, side, cfg)
                ask0 = t0.ask(side)
                scalp = None
                soft = False
                if t_close is not None and outcome == "REVERSION":
                    exit_bid = 1.0 - t_close.ask(opp)
                    scalp = (exit_bid - ask0) - taker_fee(ask0, cfg["fee_rate"]) \
                        - taker_fee(exit_bid, cfg["fee_rate"])
                    pin_drop = t0.pstar(side) - t_close.pstar(side)
                    soft = 0.5 * cfg["pin_move_eps"] < pin_drop <= cfg["pin_move_eps"]
                events.append(Event(
                    event_key=event_key,
                    side=side,
                    start_ts=t0.ts.isoformat(),
                    net_edge0=round(net_edge(t0, side, cfg), 4),
                    gap0=round(t0.pstar(side) - t0.ask(side), 4),
                    spread0=round(t0.ask(side) + t0.ask(opp) - 1.0, 4),
                    run_ticks=j - i + 1,
                    outcome=outcome,
                    maker_filled=maker_filled(ticks, i, side, cfg),
                    balanced=lo_band <= min(t0.pstar_home, t0.pstar_away) <= hi_band,
                    survives_power=(pow_fair - ask0
                                    - taker_fee(ask0, cfg["fee_rate"]))
                                   >= cfg["edge_floor"],
                    fillable0=round(fillable_contracts(t0, side, cfg), 1),
                    hold_ev=round(net_edge(t0, side, cfg), 4),
                    scalp_pnl=round(scalp, 4) if scalp is not None else None,
                    soft=soft,
                ))
                i = j + 1
            else:
                i += 1
    return events


def in_play_hours(ticks_by_event: dict[str, list[Tick]]) -> float:
    total = 0.0
    for ticks in ticks_by_event.values():
        if len(ticks) >= 2:
            total += (ticks[-1].ts - ticks[0].ts).total_seconds() / 3600.0
    return total


def _stratum(events: list[Event]) -> dict:
    n = len(events)
    rev = sum(1 for e in events if e.outcome == "REVERSION")
    led = sum(1 for e in events if e.outcome == "KALSHI_LED")
    return {
        "events": n,
        "reversion_rate": round(rev / n, 3) if n else None,
        "kalshi_led_fraction": round(led / n, 3) if n else None,
        "power_devig_survivors": sum(1 for e in events if e.survives_power),
    }


def analyze(ticks_by_event: dict[str, list[Tick]], cfg: dict = CONFIG,
            dedup: bool = True) -> dict:
    dropped = 0
    if dedup:
        deduped: dict[str, list[Tick]] = {}
        for key, ticks in ticks_by_event.items():
            deduped[key], d = dedup_ticks(ticks, cfg["dedup_min_gap_s"])
            dropped += d
        ticks_by_event = deduped
    events: list[Event] = []
    for key, ticks in ticks_by_event.items():
        events.extend(find_events(key, ticks, cfg))
    n_matches = len(ticks_by_event)
    n_ticks = sum(len(t) for t in ticks_by_event.values())
    hours = in_play_hours(ticks_by_event)
    n_ev = len(events)
    n_rev = sum(1 for e in events if e.outcome == "REVERSION")
    n_led = sum(1 for e in events if e.outcome == "KALSHI_LED")
    n_unr = sum(1 for e in events if e.outcome == "UNRESOLVED")
    frozen_ticks = sum(
        1 for ticks in ticks_by_event.values()
        for i in range(len(ticks)) if is_frozen(ticks, i, cfg)
    )
    return {
        "matches": n_matches,
        "joint_usable_ticks": n_ticks,
        "in_play_hours": round(hours, 2),
        "frozen_tick_fraction": round(frozen_ticks / n_ticks, 3) if n_ticks else None,
        "deviation_events": n_ev,
        "events_per_match": round(n_ev / n_matches, 2) if n_matches else None,
        "events_per_hour": round(n_ev / hours, 2) if hours else None,
        "reversion": n_rev,
        "kalshi_led": n_led,
        "unresolved": n_unr,
        "reversion_rate": round(n_rev / n_ev, 3) if n_ev else None,
        "kalshi_led_fraction": round(n_led / n_ev, 3) if n_ev else None,
        "maker_fill_fraction": round(
            sum(1 for e in events if e.maker_filled) / n_ev, 3) if n_ev else None,
        "median_net_edge0": round(
            sorted(e.net_edge0 for e in events)[n_ev // 2], 4) if n_ev else None,
        "median_spread0": round(
            sorted(e.spread0 for e in events)[n_ev // 2], 4) if n_ev else None,
        "dedup_dropped_ticks": dropped,
        # R2 input (binding): per-match event counts + reversion rates.
        "match_reversion": {
            key: {
                "events": len(evs),
                "reversion": round(
                    sum(1 for e in evs if e.outcome == "REVERSION") / len(evs), 3),
            }
            for key, evs in (
                (k, [e for e in events if e.event_key == k])
                for k in ticks_by_event
            ) if evs
        },
        "diagnostics": {
            "power_devig_survival": {
                "events": n_ev,
                "survivors": sum(1 for e in events if e.survives_power),
                "fraction": round(
                    sum(1 for e in events if e.survives_power) / n_ev, 3)
                    if n_ev else None,
            },
            "strata": {
                "balanced": _stratum([e for e in events if e.balanced]),
                "lopsided": _stratum([e for e in events if not e.balanced]),
            },
            # Non-binding (feeds no bar): round-trip economics per the
            # 2026-07-07 review. Scalp = taker-taker exit at first >=50%
            # closure; hold = entry EV with no exit cost.
            "round_trip": {
                "closed_events": len([e for e in events if e.scalp_pnl is not None]),
                "scalp_mean": round(
                    sum(e.scalp_pnl for e in events if e.scalp_pnl is not None)
                    / max(1, len([e for e in events if e.scalp_pnl is not None])), 4),
                "scalp_positive": sum(
                    1 for e in events if e.scalp_pnl is not None and e.scalp_pnl > 0),
                "hold_ev_mean": round(
                    sum(e.hold_ev for e in events) / n_ev, 4) if n_ev else None,
            },
            # Non-binding (R5 preview): reversions with a sub-eps Pinnacle
            # move toward Kalshi; high fraction => headline rate is an upper
            # bound.
            "soft_reversion": {
                "reversions": sum(1 for e in events if e.outcome == "REVERSION"),
                "soft": sum(1 for e in events if e.soft),
                "fraction": round(
                    sum(1 for e in events if e.soft)
                    / max(1, sum(1 for e in events if e.outcome == "REVERSION")), 3),
            },
        },
        "events": [e.__dict__ for e in events],
    }


def verdict(metrics: dict, cfg: dict = CONFIG) -> tuple[str, list[str]]:
    """Binding PASS / FAIL / INSUFFICIENT DATA per the pre-committed rule."""
    reasons: list[str] = []
    if (metrics["matches"] < cfg["min_matches"]
            or metrics["joint_usable_ticks"] < cfg["min_ticks"]):
        reasons.append(
            f"sample: {metrics['matches']}/{cfg['min_matches']} matches, "
            f"{metrics['joint_usable_ticks']}/{cfg['min_ticks']} joint-usable ticks")
        return "INSUFFICIENT DATA", reasons
    ok = True
    epm = metrics["events_per_match"] or 0.0
    if epm >= cfg["pass_events_per_match"]:
        reasons.append(f"events/match {epm} >= {cfg['pass_events_per_match']} OK")
    else:
        reasons.append(f"events/match {epm} < {cfg['pass_events_per_match']} MISS")
        ok = False
    rr = metrics["reversion_rate"] or 0.0
    if rr >= cfg["pass_reversion_rate"]:
        reasons.append(f"reversion rate {rr} >= {cfg['pass_reversion_rate']} OK")
    else:
        reasons.append(f"reversion rate {rr} < {cfg['pass_reversion_rate']} MISS")
        ok = False
    kl = metrics["kalshi_led_fraction"]
    kl = 1.0 if kl is None and not metrics["deviation_events"] else (kl or 0.0)
    if kl < cfg["pass_max_kalshi_led"]:
        reasons.append(f"kalshi-led fraction {kl} < {cfg['pass_max_kalshi_led']} OK")
    else:
        reasons.append(f"kalshi-led fraction {kl} >= {cfg['pass_max_kalshi_led']} MISS")
        ok = False
    # Amendment B (binding, owner-confirmed 2026-07-07): events must survive
    # power de-vig or the edge is a de-vig method artifact.
    ps = ((metrics.get("diagnostics") or {}).get("power_devig_survival") or {}).get("fraction")
    ps = ps if ps is not None else 0.0
    if ps >= cfg["pass_power_survival"]:
        reasons.append(f"power-devig survival {ps} >= {cfg['pass_power_survival']} OK")
    else:
        reasons.append(f"power-devig survival {ps} < {cfg['pass_power_survival']} MISS")
        ok = False
    # Amendment R2 (binding, pre-registered 2026-07-07, adopted in the
    # INSUFFICIENT regime): the pooled reversion bar must not be carried by a
    # single hot match. Vacuous pass if no match has enough events to judge.
    qualifying = {
        k: v for k, v in (metrics.get("match_reversion") or {}).items()
        if v.get("events", 0) >= cfg["consistency_min_events"]
    }
    if not qualifying:
        reasons.append("match-consistency: vacuous (no match with "
                       f">={cfg['consistency_min_events']} events)")
    else:
        passed = sum(1 for v in qualifying.values()
                     if v["reversion"] >= cfg["pass_match_consistency"])
        if passed * 2 >= len(qualifying):
            reasons.append(
                f"match-consistency: {passed}/{len(qualifying)} qualifying matches "
                f">= {cfg['pass_match_consistency']} OK")
        else:
            reasons.append(
                f"match-consistency: only {passed}/{len(qualifying)} qualifying "
                f"matches >= {cfg['pass_match_consistency']} MISS")
            ok = False
    return ("PASS" if ok else "FAIL"), reasons


def accrual_note(metrics: dict, cfg: dict = CONFIG) -> str:
    """Rough sufficiency projection from the observed accrual (ASSUMED linear)."""
    have_m, need_m = metrics["matches"], cfg["min_matches"]
    have_t, need_t = metrics["joint_usable_ticks"], cfg["min_ticks"]
    if have_m == 0:
        return "no tennis matches recorded yet; projection impossible"
    days_needed = max(need_m - have_m, 0)  # observed ~1 captured match/day
    return (f"at the observed ~{have_m} captured match/day and ~{have_t} "
            f"ticks/match-day, sufficiency (>= {need_m} matches, >= {need_t} ticks) "
            f"is ~{days_needed} more collection days IF slates and PC uptime "
            f"hold (ASSUMED linear accrual)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default="live_probe.sqlite3")
    ap.add_argument("--json", action="store_true", help="print full JSON only")
    ap.add_argument("--no-dedup", action="store_true",
                    help="disable the dual-writer dedup guard (comparison runs)")
    args = ap.parse_args()

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=30)
    try:
        tennis = analyze(load_ticks(conn, TENNIS_SPORTS), dedup=not args.no_dedup)
        mlb = analyze(load_ticks(conn, ("baseball_mlb",)), dedup=not args.no_dedup)
    finally:
        conn.close()

    v, reasons = verdict(tennis)
    out = {
        "config": CONFIG,
        "tennis": {k: v2 for k, v2 in tennis.items() if k != "events"},
        "tennis_events": tennis["events"],
        "tennis_verdict": v,
        "tennis_verdict_reasons": reasons,
        "mlb_methodology_only": {k: v2 for k, v2 in mlb.items() if k != "events"},
        "note": "MLB block validates the replay mechanics only; it is lopsided-"
                "game data and NEVER pools into the tennis verdict.",
    }
    if v == "INSUFFICIENT DATA":
        out["accrual_projection"] = accrual_note(tennis)

    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(json.dumps(out, indent=2))
        print(f"\nPLAN D PHASE-0 VERDICT (tennis, binding rule): {v}")
        for r in reasons:
            print(f"  - {r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
