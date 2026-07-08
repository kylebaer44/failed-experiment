from __future__ import annotations

import json
import sys
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, TextIO

import requests

from config import Config, require_api_key
from db import DEFAULT_DB_PATH, connect_db, init_db, insert_snapshot, log_fetch, utc_now_iso
from edge import MIN_COMMENCE_LEAD, parse_utc
from locks import scan_locks
from matching import DEFAULT_SPORTS_PATH
from signals import scan_latest


EVENT_ODDS_URL = "https://api.the-odds-api.com/v4/sports/{sport}/events/{event_id}/odds"


class FastPoller:
    """Flagged-event fast polling (design §4.1).

    The 30-minute base scan stays the wide-net finder; when it flags a
    candidate, this poller re-fetches just that event via the per-event odds
    endpoint on a fast cadence and re-runs the existing evaluate/scan path so
    a fresh qualifying candidate surfaces (and pushes) between base ticks.

    Bounded by hard request budgets; every failure path falls back to
    base-scan-only — an error or an exhausted budget must never turn into
    retry-hammering the API.
    """

    def __init__(
        self,
        cfg: Config,
        db_path: str = DEFAULT_DB_PATH,
        config_path: str = "config.json",
        sports_path: str = DEFAULT_SPORTS_PATH,
        session: Any = requests,
        kalshi_session: Any = requests,
        push_session: Any = requests,
        api_key: str | None = None,
        out: TextIO = sys.stdout,
        odds_source: str = "oddsapi",
        local_collector: Any = None,
    ):
        self.cfg = cfg
        self.out = out
        self.odds_source = odds_source
        self.local_collector = local_collector
        self.db_path = db_path
        self.config_path = config_path
        self.sports_path = sports_path
        self.session = session
        self.kalshi_session = kalshi_session
        self.push_session = push_session
        self.api_key = api_key
        # event_id -> {"sport", "commence_time", "expires"}
        self.flags: dict[str, dict[str, Any]] = {}
        # timestamps of attempted fast requests; in-memory, so budgets re-arm
        # on poller restart (bounded impact: the daily cap still limits a day)
        self.request_times: deque[datetime] = deque()
        self._budget_logged = False

    def active(self) -> bool:
        return bool(self.flags)

    def _flag_worthy(self, row: dict[str, Any]) -> bool:
        if row.get("status") != "candidate":
            return False
        if row.get("decision") == "pass":
            return True
        if (row.get("predicted_lock") or 0) > 0:
            return True
        value_ev = row.get("value_leg_ev")
        return value_ev is not None and float(value_ev) >= self.cfg.ev_threshold

    def update_flags(
        self, rows: list[dict[str, Any]], now: datetime | None = None
    ) -> list[str]:
        """Promote flag-worthy scan rows to fast polling, best lock first so
        the concurrency cap keeps the strongest events."""
        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        expires = now_dt + timedelta(minutes=self.cfg.fast_flag_ttl_minutes)
        worthy = sorted(
            (row for row in rows if self._flag_worthy(row)),
            key=lambda row: float(row.get("predicted_lock") or 0),
            reverse=True,
        )
        for row in worthy:
            event_id = str(row.get("event_id") or "")
            commence = row.get("commence_time")
            if not event_id or not commence:
                continue
            if parse_utc(str(commence)) <= now_dt + MIN_COMMENCE_LEAD:
                continue
            if event_id in self.flags:
                self.flags[event_id]["expires"] = expires
            elif len(self.flags) < self.cfg.fast_max_flagged:
                self.flags[event_id] = {
                    "sport": str(row.get("sport") or self.cfg.sport),
                    "commence_time": str(commence),
                    "expires": expires,
                }
        return sorted(self.flags)

    def _budget_free(self, now_dt: datetime) -> bool:
        day_ago = now_dt - timedelta(hours=24)
        while self.request_times and self.request_times[0] < day_ago:
            self.request_times.popleft()
        hour_ago = now_dt - timedelta(hours=1)
        hour_count = sum(1 for ts in self.request_times if ts >= hour_ago)
        return (
            hour_count < self.cfg.fast_requests_per_hour
            and len(self.request_times) < self.cfg.fast_requests_per_day
        )

    def _log(
        self,
        status: str,
        message: str,
        requests_remaining: str | None = None,
        requests_used: str | None = None,
    ) -> None:
        conn = connect_db(self.db_path)
        init_db(conn)
        try:
            log_fetch(
                conn,
                utc_now_iso(),
                status,
                requests_remaining=requests_remaining,
                requests_used=requests_used,
                message=message,
            )
        finally:
            conn.close()

    def _fetch_event_local(self, sport: str, event_id: str) -> None:
        """Local-feed fast poll: re-collect the flagged event's sport and store
        just that event as a one-event snapshot. NOTE (audit L4): the shared
        request budget in ``service()`` still applies to local-mode servicing
        — a local collect is not free (it hits the books' public endpoints);
        local mode RAISES the budget caps in config.json rather than
        bypassing the check."""
        from localodds import collect_snapshot

        events, status = collect_snapshot(
            [sport],
            config_path=self.config_path,
            sports_path=self.sports_path,
            collector=self.local_collector,
        )
        match = next((e for e in events if str(e.get("id")) == event_id), None)
        conn = connect_db(self.db_path)
        init_db(conn)
        try:
            if match is None:
                # the spread event dropped off the local slate; let the base
                # scan re-flag it next tick rather than fabricate a snapshot
                log_fetch(
                    conn,
                    utc_now_iso(),
                    "fast_poll",
                    message=f"event={event_id} absent from local feed",
                )
                return
            insert_snapshot(conn, utc_now_iso(), json.dumps([match]))
            status_msg = " ".join(
                f"{name}={st['state']}({st['events']})" for name, st in sorted(status.items())
            )
            log_fetch(
                conn,
                utc_now_iso(),
                "fast_poll",
                message=f"event={event_id} local {status_msg}",
            )
        finally:
            conn.close()

    def _fetch_event(self, sport: str, event_id: str) -> None:
        if self.odds_source == "local":
            self._fetch_event_local(sport, event_id)
            return
        # late import: fetcher imports this module at load time
        from fetcher import _header, build_params

        key = self.api_key or require_api_key()
        response = self.session.get(
            EVENT_ODDS_URL.format(sport=sport, event_id=event_id),
            params=build_params(key),
            timeout=30,
        )
        response.raise_for_status()
        event = json.loads(response.text)
        if not isinstance(event, dict):
            raise ValueError("per-event odds payload must be a JSON event object")
        headers = getattr(response, "headers", None)
        conn = connect_db(self.db_path)
        init_db(conn)
        try:
            # a one-event snapshot: the existing evaluate/scan path runs on it
            # unchanged; the next base tick replaces it with the full slate
            insert_snapshot(conn, utc_now_iso(), json.dumps([event]))
            log_fetch(
                conn,
                utc_now_iso(),
                "fast_poll",
                requests_remaining=_header(headers, "x-requests-remaining"),
                requests_used=_header(headers, "x-requests-used"),
                message=f"event={event_id}",
            )
        finally:
            conn.close()

    def service(self, now: datetime | None = None) -> int:
        """One fast-poll pass over the flagged events. Returns events polled."""
        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        # unflag on TTL or game start even when the budget is spent
        for event_id in list(self.flags):
            flag = self.flags[event_id]
            if flag["expires"] <= now_dt or parse_utc(
                str(flag["commence_time"])
            ) <= now_dt + MIN_COMMENCE_LEAD:
                del self.flags[event_id]

        polled = 0
        for event_id in list(self.flags):
            if not self._budget_free(now_dt):
                if not self._budget_logged:
                    self._log(
                        "fast_poll",
                        "budget exhausted; falling back to base scan only",
                    )
                    self._budget_logged = True
                break
            self._budget_logged = False
            self.request_times.append(now_dt)
            try:
                self._fetch_event(self.flags[event_id]["sport"], event_id)
            except Exception as exc:
                # fail safe: drop the flag, no retry — the base scan re-flags
                # the event next tick if the spread is still there
                del self.flags[event_id]
                self._log("failure", f"fast poll failed for {event_id}: {exc}")
                continue
            polled += 1
            try:
                scan_latest(
                    db_path=self.db_path,
                    config_path=self.config_path,
                    now=now_dt,
                    out=self.out,
                )
                lock_rows = scan_locks(
                    db_path=self.db_path,
                    config_path=self.config_path,
                    sports_path=self.sports_path,
                    now=now_dt,
                    kalshi_session=self.kalshi_session,
                    push_session=self.push_session,
                    out=self.out,
                )
            except Exception as exc:
                self._log("failure", f"fast re-eval failed for {event_id}: {exc}")
                continue
            still_worthy = any(
                str(row.get("event_id")) == event_id and self._flag_worthy(row)
                for row in lock_rows
            )
            if still_worthy:
                self.flags[event_id]["expires"] = now_dt + timedelta(
                    minutes=self.cfg.fast_flag_ttl_minutes
                )
            else:
                # spread gone: stop spending on this event
                del self.flags[event_id]
        return polled
