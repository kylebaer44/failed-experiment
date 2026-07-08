from __future__ import annotations

import argparse
import json
import time
from datetime import timedelta
from typing import Any

import requests

from config import Config, load_config, require_api_key
from db import DEFAULT_DB_PATH, connect_db, init_db, log_fetch, utc_now_iso
from fastpoll import FastPoller
from locks import resolve_stage, scan_locks
from matching import DEFAULT_SPORTS_PATH, load_sports
from signals import scan_latest, update_closing_odds


BASE_URL = "https://api.the-odds-api.com/v4/sports/{sport}/odds/"
MARKETS = "h2h,spreads,totals"
BOOKMAKERS = "pinnacle,hardrockbet,draftkings,fanduel"
ODDS_FORMAT = "decimal"


def build_url(sport: str) -> str:
    return BASE_URL.format(sport=sport)


def build_params(api_key: str) -> dict[str, str]:
    return {
        "apiKey": api_key,
        "markets": MARKETS,
        "oddsFormat": ODDS_FORMAT,
        "bookmakers": BOOKMAKERS,
    }


def _header(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    return headers.get(name) or headers.get(name.title())


def _record_success(conn, ts: str, payload: str, response) -> int:
    remaining = _header(response.headers, "x-requests-remaining")
    used = _header(response.headers, "x-requests-used")
    with conn:
        cur = conn.execute("INSERT INTO snapshots(ts, payload) VALUES (?, ?)", (ts, payload))
        conn.execute(
            """
            INSERT INTO fetch_log(ts, status, requests_remaining, requests_used, message)
            VALUES (?, 'success', ?, ?, NULL)
            """,
            (ts, remaining, used),
        )
    return int(cur.lastrowid)


def _sports_to_poll(cfg: Config, sports_path: str = DEFAULT_SPORTS_PATH) -> list[str]:
    """Sports the base scan polls: every sports.json entry not staged off
    (stage validated). Falls back to the single cfg.sport when none exist."""
    sports_cfg = load_sports(sports_path)
    keys = [
        key
        for key, sport_cfg in sorted(sports_cfg.items())
        if resolve_stage(key, sport_cfg) != "off"
    ]
    return keys or [cfg.sport]


def _record_local(conn, payload: str, status_msg: str) -> int:
    ts = utc_now_iso()
    with conn:
        cur = conn.execute("INSERT INTO snapshots(ts, payload) VALUES (?, ?)", (ts, payload))
        conn.execute(
            """
            INSERT INTO fetch_log(ts, status, requests_remaining, requests_used, message)
            VALUES (?, 'success', NULL, NULL, ?)
            """,
            (ts, status_msg),
        )
    return int(cur.lastrowid)


def fetch_once_local(
    conn,
    cfg: Config,
    sport_keys: list[str],
    collector: Any = None,
    config_path: str = "config.json",
    sports_path: str = DEFAULT_SPORTS_PATH,
) -> int:
    """Collect a snapshot from the self-hosted local odds feed and store it in
    the same schema The Odds API path uses. Raises if the feed is empty (no
    source returned any event) so the caller can fail over to The Odds API."""
    # late import keeps fetcher importable without the collector's deps at load
    from localodds import collect_snapshot

    events, status = collect_snapshot(
        sport_keys, config_path=config_path, sports_path=sports_path, collector=collector
    )
    status_msg = "localodds " + " ".join(
        f"{name}={st['state']}({st['events']})" for name, st in sorted(status.items())
    )
    if not events:
        raise RuntimeError(f"local odds feed returned no events: {status_msg}")
    return _record_local(conn, json.dumps(events), status_msg)


def fetch_once(
    conn,
    cfg: Config,
    api_key: str | None = None,
    session=requests,
    sports: list[str] | None = None,
    collector: Any = None,
    config_path: str = "config.json",
    sports_path: str = DEFAULT_SPORTS_PATH,
) -> int:
    sport_keys = list(sports) if sports else [cfg.sport]
    if cfg.odds_source == "local":
        try:
            return fetch_once_local(
                conn, cfg, sport_keys, collector=collector,
                config_path=config_path, sports_path=sports_path,
            )
        except Exception as exc:
            if cfg.odds_source_fallback != "oddsapi":
                raise
            # a blocked/broken scraper must be able to fail over to the paid API
            log_fetch(
                conn,
                utc_now_iso(),
                "failure",
                message=f"local odds feed unavailable, falling back to oddsapi: {exc}",
            )
    key = api_key or require_api_key()
    merged: list = []
    response = None
    last_error: Exception | None = None
    for sport in sport_keys:
        try:
            sport_response = session.get(
                build_url(sport),
                params=build_params(key),
                timeout=30,
            )
            sport_response.raise_for_status()
            events = json.loads(sport_response.text)
            if not isinstance(events, list):
                raise ValueError(f"{sport}: odds payload must be a JSON event array")
        except Exception as exc:
            # one sport's bad key or outage must not blind the others
            last_error = exc
            if len(sport_keys) > 1:
                log_fetch(
                    conn,
                    utc_now_iso(),
                    "failure",
                    message=f"fetch failed for {sport}: {exc}",
                )
            continue
        merged.extend(events)
        response = sport_response
    if response is None:
        raise last_error if last_error is not None else RuntimeError("no sports to fetch")
    # single-sport stores the raw text unchanged (byte-for-byte legacy path)
    payload = response.text if len(sport_keys) == 1 else json.dumps(merged)
    return _record_success(conn, utc_now_iso(), payload, response)


def fetch_with_retries(
    conn,
    cfg: Config,
    api_key: str | None = None,
    session=requests,
    max_attempts: int = 5,
    base_delay_seconds: float = 1.0,
    sleep=time.sleep,
    sports: list[str] | None = None,
    collector: Any = None,
    config_path: str = "config.json",
    sports_path: str = DEFAULT_SPORTS_PATH,
) -> int | None:
    last_error: Exception | None = None
    for attempt in range(max_attempts):
        try:
            return fetch_once(
                conn, cfg, api_key=api_key, session=session, sports=sports,
                collector=collector, config_path=config_path, sports_path=sports_path,
            )
        except requests.RequestException as exc:
            last_error = exc
            if attempt < max_attempts - 1:
                sleep(base_delay_seconds * (2**attempt))

    message = f"persistent fetch failure after {max_attempts} attempts: {last_error}"
    log_fetch(conn, utc_now_iso(), "failure", message=message)
    return None


def poll_forever(
    db_path: str = DEFAULT_DB_PATH,
    config_path: str = "config.json",
    sports_path: str = DEFAULT_SPORTS_PATH,
    once: bool = False,
    fast_poller: Any = None,
    sleep=time.sleep,
) -> None:
    cfg = load_config(config_path)
    # one collector for the process so per-source caching and rate-limiting
    # persist across ticks; only built when the local feed is selected
    collector = None
    if cfg.odds_source == "local":
        from localodds import LocalOddsCollector, load_localodds_config

        collector = LocalOddsCollector(
            load_localodds_config(config_path), sports_path=sports_path
        )
    fast = fast_poller
    if fast is None:
        fast = FastPoller(
            cfg, db_path=db_path, config_path=config_path, sports_path=sports_path,
            odds_source=cfg.odds_source, local_collector=collector,
        )
    conn = connect_db(db_path)
    init_db(conn)
    try:
        while True:
            try:
                try:
                    poll_sports = _sports_to_poll(cfg, sports_path)
                except Exception as exc:
                    log_fetch(
                        conn,
                        utc_now_iso(),
                        "failure",
                        message=f"sports config invalid: {exc}; polling {cfg.sport} only",
                    )
                    poll_sports = [cfg.sport]
                snapshot_id = fetch_with_retries(
                    conn, cfg, sports=poll_sports, collector=collector,
                    config_path=config_path, sports_path=sports_path,
                )
                if snapshot_id is not None:
                    try:
                        # Workflow A persistence: signal rows must land every
                        # tick or the CLV pipeline has nothing to grade
                        signal_rows = scan_latest(
                            db_path=db_path, config_path=config_path
                        )
                        qualifying = sum(
                            int(row["qualifying_flag"]) for row in signal_rows
                        )
                        log_fetch(
                            conn,
                            utc_now_iso(),
                            "signal_scan",
                            message=f"signals_written={len(signal_rows)} qualifying={qualifying}",
                        )
                    except Exception as exc:
                        log_fetch(
                            conn,
                            utc_now_iso(),
                            "failure",
                            message=f"signal scan failed: {exc}",
                        )
                    try:
                        # the capture window must cover the poll cadence, or
                        # games starting between ticks never get closing odds
                        window = timedelta(minutes=max(10, cfg.poll_minutes + 2))
                        updated = update_closing_odds(db_path, window=window)
                        log_fetch(
                            conn,
                            utc_now_iso(),
                            "closing_odds",
                            message=f"closing_odds_updated={updated}",
                        )
                    except Exception as exc:
                        log_fetch(
                            conn,
                            utc_now_iso(),
                            "failure",
                            message=f"closing odds update failed: {exc}",
                        )
                    lock_rows = None
                    try:
                        lock_rows = scan_locks(
                            db_path=db_path,
                            config_path=config_path,
                            sports_path=sports_path,
                        )
                        passes = sum(1 for r in lock_rows if r["decision"] == "pass")
                        log_fetch(
                            conn,
                            utc_now_iso(),
                            "lock_scan",
                            message=f"evaluated={len(lock_rows)} passes={passes}",
                        )
                    except Exception as exc:
                        log_fetch(
                            conn,
                            utc_now_iso(),
                            "failure",
                            message=f"lock scan failed: {exc}",
                        )
                    if lock_rows:
                        try:
                            flagged = fast.update_flags(lock_rows)
                            if flagged:
                                log_fetch(
                                    conn,
                                    utc_now_iso(),
                                    "fast_poll",
                                    message=f"flagged={','.join(flagged)}",
                                )
                        except Exception as exc:
                            log_fetch(
                                conn,
                                utc_now_iso(),
                                "failure",
                                message=f"fast flag update failed: {exc}",
                            )
            except Exception as exc:
                log_fetch(conn, utc_now_iso(), "failure", message=f"unexpected poll error: {exc}")
            if once:
                break
            # §4.1: between base ticks, service flagged events on the fast
            # cadence; with nothing flagged this is the same single sleep
            total = cfg.poll_minutes * 60
            if not fast.active():
                sleep(total)
                continue
            interval = max(1, int(cfg.fast_poll_seconds))
            elapsed = 0
            while elapsed < total:
                step = min(interval, total - elapsed)
                sleep(step)
                elapsed += step
                if fast.active():
                    fast.service()
                elif elapsed < total:
                    sleep(total - elapsed)
                    break
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Poll The Odds API and append raw snapshots.")
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--sports", default=DEFAULT_SPORTS_PATH)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    poll_forever(db_path=args.db, config_path=args.config, sports_path=args.sports, once=args.once)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
