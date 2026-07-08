from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from config import Config, load_config
from db import DEFAULT_DB_PATH, connect_db, init_db, latest_snapshot, log_comparison, utc_now_iso


SIGNAL_MARKETS = {"h2h", "totals"}
STALE_AFTER = timedelta(minutes=10)
MIN_COMMENCE_LEAD = timedelta(minutes=30)


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def devig_two_way(decimal_odds: list[float]) -> list[float]:
    if len(decimal_odds) != 2:
        raise ValueError("Pinnacle de-vig requires exactly two outcomes")
    implied = [1.0 / float(odd) for odd in decimal_odds]
    total = sum(implied)
    if total <= 0:
        raise ValueError("invalid implied probability total")
    return [prob / total for prob in implied]


def expected_value(p_star: float, hard_rock_odds: float) -> float:
    return p_star * hard_rock_odds - 1.0


def _normalize_point(point: Any) -> float | None:
    if point is None:
        return None
    return float(point)


def _bookmakers_by_key(event: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(bookmaker.get("key")): bookmaker
        for bookmaker in event.get("bookmakers", [])
        if bookmaker.get("key")
    }


def _markets_by_key(bookmaker: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(market.get("key")): market
        for market in bookmaker.get("markets", [])
        if market.get("key")
    }


def _market_last_update(bookmaker: dict[str, Any], market: dict[str, Any]) -> str | None:
    return market.get("last_update") or bookmaker.get("last_update")


def _is_fresh(last_update: str | None, now: datetime) -> bool:
    if not last_update:
        return False
    updated_at = parse_utc(last_update)
    return now - updated_at < STALE_AFTER


def _comparison_log(
    ts: str,
    event_id: str | None,
    commence_time: str | None,
    market: str | None,
    point: float | None,
    side: str | None,
    reason: str,
    details: str | None = None,
) -> dict[str, Any]:
    return {
        "ts": ts,
        "event_id": event_id,
        "commence_time": commence_time,
        "market": market,
        "point": point,
        "side": side,
        "reason": reason,
        "details": details,
    }


def evaluate_payload(
    payload: str | list[dict[str, Any]],
    cfg: Config,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    events = json.loads(payload) if isinstance(payload, str) else payload
    if not isinstance(events, list):
        raise ValueError("snapshot payload must be a JSON event array")

    now_dt = now or datetime.now(timezone.utc)
    now_dt = now_dt.astimezone(timezone.utc)
    signal_ts = iso_utc(now_dt)
    rows: list[dict[str, Any]] = []
    logs: list[dict[str, Any]] = []

    for event in events:
        event_id = event.get("id")
        commence_time = event.get("commence_time")
        if not event_id or not commence_time:
            continue

        bookmakers = _bookmakers_by_key(event)
        pinnacle = bookmakers.get("pinnacle")
        hard_rock = bookmakers.get("hardrockbet")
        if not pinnacle or not hard_rock:
            continue

        pinnacle_markets = _markets_by_key(pinnacle)
        hard_rock_markets = _markets_by_key(hard_rock)
        commence_dt = parse_utc(str(commence_time))
        commence_ok = commence_dt > now_dt + MIN_COMMENCE_LEAD

        for market_key, pinnacle_market in pinnacle_markets.items():
            hard_rock_market = hard_rock_markets.get(market_key)
            if not hard_rock_market:
                continue

            pinnacle_outcomes = pinnacle_market.get("outcomes", [])
            if len(pinnacle_outcomes) != 2:
                logs.append(
                    _comparison_log(
                        signal_ts,
                        str(event_id),
                        str(commence_time),
                        market_key,
                        None,
                        None,
                        "skip_non_two_way_market",
                        f"pinnacle_outcome_count={len(pinnacle_outcomes)}",
                    )
                )
                continue

            prices = [float(outcome["price"]) for outcome in pinnacle_outcomes]
            probabilities = devig_two_way(prices)
            pinnacle_by_tuple: dict[tuple[str, float | None, str], dict[str, float]] = {}
            pinnacle_points_by_side: dict[str, set[float | None]] = {}
            for outcome, p_star in zip(pinnacle_outcomes, probabilities):
                side = str(outcome.get("name"))
                point = _normalize_point(outcome.get("point"))
                key = (market_key, point, side)
                pinnacle_by_tuple[key] = {
                    "pinn_odds": float(outcome["price"]),
                    "p_star": p_star,
                }
                pinnacle_points_by_side.setdefault(side, set()).add(point)

            fresh = _is_fresh(_market_last_update(pinnacle, pinnacle_market), now_dt)
            hr_fresh = _is_fresh(_market_last_update(hard_rock, hard_rock_market), now_dt)

            for hr_outcome in hard_rock_market.get("outcomes", []):
                side = str(hr_outcome.get("name"))
                point = _normalize_point(hr_outcome.get("point"))
                key = (market_key, point, side)
                pinnacle_match = pinnacle_by_tuple.get(key)
                if pinnacle_match is None:
                    if side in pinnacle_points_by_side and point not in pinnacle_points_by_side[side]:
                        logs.append(
                            _comparison_log(
                                signal_ts,
                                str(event_id),
                                str(commence_time),
                                market_key,
                                point,
                                side,
                                "point_mismatch",
                                f"pinnacle_points={sorted(p for p in pinnacle_points_by_side[side] if p is not None)}; hardrockbet_point={point}",
                            )
                        )
                    continue

                hr_feed_odds = float(hr_outcome["price"])
                p_star = float(pinnacle_match["p_star"])
                ev = expected_value(p_star, hr_feed_odds)
                qualifying = (
                    market_key in SIGNAL_MARKETS
                    and ev >= cfg.ev_threshold
                    and commence_ok
                    and fresh
                    and hr_fresh
                )
                rows.append(
                    {
                        "event_id": str(event_id),
                        "commence_time": str(commence_time),
                        "market": market_key,
                        "point": point,
                        "side": side,
                        "hr_feed_odds": hr_feed_odds,
                        "pinn_odds": float(pinnacle_match["pinn_odds"]),
                        "p_star": p_star,
                        "ev": ev,
                        "stake": cfg.flat_stake,
                        "ts": signal_ts,
                        "qualifying_flag": int(qualifying),
                    }
                )

    return rows, logs


def evaluate_latest_snapshot(conn, cfg: Config, now: datetime | None = None) -> list[dict[str, Any]]:
    snapshot = latest_snapshot(conn)
    if snapshot is None:
        return []
    rows, logs = evaluate_payload(snapshot["payload"], cfg, now=now)
    for entry in logs:
        log_comparison(conn, **entry)
    return rows


def main() -> int:
    cfg = load_config()
    conn = connect_db(DEFAULT_DB_PATH)
    init_db(conn)
    try:
        rows = evaluate_latest_snapshot(conn, cfg)
        print(f"evaluated_rows={len(rows)} ts={utc_now_iso()}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
