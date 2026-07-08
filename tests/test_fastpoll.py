from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import requests

from config import load_config
from db import connect_db, init_db, insert_snapshot
from edge import parse_utc
from fastpoll import FastPoller
from fetcher import poll_forever
from test_locks import (
    COMMENCE,
    FIXED_NOW,
    KALSHI_MARKETS,
    ORDERBOOKS,
    SPORTS_CFG,
    FakeKalshiSession,
    FakePushSession,
    FakeResponse,
    snapshot_payload,
)


class FakeEventSession:
    """Per-event odds endpoint fake: returns a single event object."""

    def __init__(self, event: dict):
        self.event = event
        self.calls: list[dict] = []

    def get(self, url, params, timeout):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        return FakeResponse(self.event)


class ErrorEventSession:
    def __init__(self):
        self.calls = 0

    def get(self, url, params, timeout):
        self.calls += 1
        raise requests.ConnectionError("odds api down")


def pass_row(event_id: str = "evt-1", **overrides) -> dict:
    row = {
        "status": "candidate",
        "decision": "pass",
        "event_id": event_id,
        "commence_time": COMMENCE,
        "sport": "testsport",
        "predicted_lock": 3.98,
        "value_leg_ev": 0.03,
    }
    row.update(overrides)
    return row


def base_event() -> dict:
    return json.loads(snapshot_payload())[0]


def no_spread_event() -> dict:
    """Same game, HR repriced to fair: no pass, no positive lock, no EV."""
    event = base_event()
    hr = event["bookmakers"][1]["markets"][0]["outcomes"]
    hr[0]["price"] = 2.30  # Team A: EV -14% vs Pinnacle, lock negative
    hr[1]["price"] = 1.50  # Team B: EV -6%
    return event


class FastPollerTests(unittest.TestCase):
    def make_poller(
        self,
        tmp: str,
        config: dict | None = None,
        session=None,
        event: dict | None = None,
    ) -> tuple[str, FastPoller]:
        db_path = str(Path(tmp) / "fast.sqlite3")
        conn = connect_db(db_path)
        init_db(conn)
        insert_snapshot(conn, "2026-07-13T17:58:00Z", snapshot_payload())
        conn.close()
        config_path = str(Path(tmp) / "config.json")
        Path(config_path).write_text(json.dumps(config or {}), encoding="utf-8")
        sports_path = str(Path(tmp) / "sports.json")
        Path(sports_path).write_text(json.dumps(SPORTS_CFG), encoding="utf-8")
        poller = FastPoller(
            load_config(config_path),
            db_path=db_path,
            config_path=config_path,
            sports_path=sports_path,
            session=session or FakeEventSession(event or base_event()),
            kalshi_session=FakeKalshiSession(KALSHI_MARKETS, ORDERBOOKS),
            push_session=FakePushSession(),
            api_key="test-key",
            out=io.StringIO(),
        )
        return db_path, poller

    def test_update_flags_selects_worthy_rows_up_to_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, poller = self.make_poller(tmp, config={"fast_max_flagged": 2})
            rows = [
                pass_row("evt-pass", predicted_lock=2.0),
                pass_row("evt-near", decision="fail", predicted_lock=5.0),
                pass_row("evt-ev", decision="fail", predicted_lock=None, value_leg_ev=0.025),
                pass_row("evt-dull", decision="fail", predicted_lock=None, value_leg_ev=-0.01),
                pass_row("evt-late", commence_time="2026-07-13T18:10:00Z"),
                {**pass_row("evt-nomatch"), "status": "no_match"},
            ]

            flagged = poller.update_flags(rows, now=FIXED_NOW)

            # cap 2: best locks win (near-miss 5.0, then pass 2.0); the
            # EV-only row is worthy but over capacity; dull/late/no_match never
            self.assertEqual(flagged, ["evt-near", "evt-pass"])

    def test_service_polls_flagged_event_and_pushes_fresh_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, poller = self.make_poller(tmp, config={"ntfy_topic": "unit-topic"})
            poller.update_flags([pass_row()], now=FIXED_NOW)

            polled = poller.service(now=FIXED_NOW)

            self.assertEqual(polled, 1)
            call = poller.session.calls[0]
            self.assertIn("/events/evt-1/odds", call["url"])
            self.assertEqual(call["params"]["apiKey"], "test-key")
            self.assertIn("markets", call["params"])

            conn = connect_db(db_path)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 2)
            latest = json.loads(
                conn.execute("SELECT payload FROM snapshots ORDER BY id DESC LIMIT 1").fetchone()[0]
            )
            self.assertEqual([e["id"] for e in latest], ["evt-1"])
            burn = conn.execute(
                "SELECT message FROM fetch_log WHERE status = 'fast_poll'"
            ).fetchone()
            self.assertEqual(burn["message"], "event=evt-1")
            passes = conn.execute(
                "SELECT COUNT(*) FROM trades WHERE decision = 'pass'"
            ).fetchone()[0]
            conn.close()
            self.assertEqual(passes, 1)
            # the fresh pass pushed through the existing alerts path
            self.assertEqual(len(poller.push_session.posts), 1)
            self.assertIn(b"LOCK: Team A", poller.push_session.posts[0]["data"])
            # spread still alive: flag renewed
            self.assertTrue(poller.active())

    def test_budget_cap_halts_bursts_and_logs_fallback_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, poller = self.make_poller(tmp, config={"fast_requests_per_hour": 1})
            poller.update_flags([pass_row("evt-1"), pass_row("evt-2")], now=FIXED_NOW)

            poller.service(now=FIXED_NOW)
            poller.service(now=FIXED_NOW + timedelta(minutes=1))

            # one request ever: the second event and the second pass hit the cap
            self.assertEqual(len(poller.session.calls), 1)
            # flags survive exhaustion (fallback, not forfeiture)
            self.assertEqual(sorted(poller.flags), ["evt-1", "evt-2"])
            conn = connect_db(db_path)
            fallback = conn.execute(
                "SELECT COUNT(*) FROM fetch_log WHERE message LIKE 'budget exhausted%'"
            ).fetchone()[0]
            conn.close()
            self.assertEqual(fallback, 1)

    def test_fetch_error_unflags_without_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = ErrorEventSession()
            db_path, poller = self.make_poller(tmp, session=session)
            poller.update_flags([pass_row()], now=FIXED_NOW)

            polled = poller.service(now=FIXED_NOW)
            poller.service(now=FIXED_NOW + timedelta(minutes=1))

            self.assertEqual(polled, 0)
            self.assertEqual(session.calls, 1)
            self.assertFalse(poller.active())
            conn = connect_db(db_path)
            failure = conn.execute(
                "SELECT message FROM fetch_log WHERE status = 'failure'"
            ).fetchone()
            conn.close()
            self.assertIn("fast poll failed for evt-1", failure["message"])

    def test_unflag_on_ttl_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, poller = self.make_poller(tmp)
            poller.update_flags([pass_row()], now=FIXED_NOW)

            polled = poller.service(now=FIXED_NOW + timedelta(minutes=16))

            self.assertEqual(polled, 0)
            self.assertEqual(poller.session.calls, [])
            self.assertFalse(poller.active())

    def test_unflag_on_game_start_proximity(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, poller = self.make_poller(tmp, config={"fast_flag_ttl_minutes": 100000})
            poller.update_flags([pass_row()], now=FIXED_NOW)

            near_start = parse_utc(COMMENCE) - timedelta(minutes=10)
            polled = poller.service(now=near_start)

            self.assertEqual(polled, 0)
            self.assertEqual(poller.session.calls, [])
            self.assertFalse(poller.active())

    def test_spread_gone_unflags_after_reevaluation(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, poller = self.make_poller(tmp, event=no_spread_event())
            poller.update_flags([pass_row()], now=FIXED_NOW)

            polled = poller.service(now=FIXED_NOW)

            self.assertEqual(polled, 1)
            self.assertEqual(len(poller.session.calls), 1)
            self.assertFalse(poller.active())


class StopLoop(Exception):
    pass


class FakeFastPoller:
    def __init__(self, active: bool = False):
        self._active = active
        self.updates: list[list] = []
        self.services = 0

    def update_flags(self, rows, now=None):
        self.updates.append(rows)
        return []

    def active(self) -> bool:
        return self._active

    def service(self, now=None):
        self.services += 1


class PollForeverFastPollTests(unittest.TestCase):
    def run_loop(self, tmp: str, fake: FakeFastPoller, fail_sleep_at: int, lock_rows=None):
        db_path = str(Path(tmp) / "odds.sqlite3")
        config_path = str(Path(tmp) / "config.json")
        Path(config_path).write_text("{}", encoding="utf-8")
        sleeps: list[float] = []

        def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= fail_sleep_at:
                raise StopLoop

        with patch("fetcher.fetch_with_retries", return_value=1), patch(
            "fetcher.scan_latest", return_value=[]
        ), patch("fetcher.update_closing_odds", return_value=0), patch(
            "fetcher.scan_locks", return_value=lock_rows or []
        ):
            with self.assertRaises(StopLoop):
                poll_forever(
                    db_path=db_path,
                    config_path=config_path,
                    fast_poller=fake,
                    sleep=fake_sleep,
                )
        return db_path, sleeps

    def test_single_full_sleep_when_nothing_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeFastPoller(active=False)
            db_path, sleeps = self.run_loop(tmp, fake, fail_sleep_at=1)

            # default poll_minutes=10: one uninterrupted 600s sleep, no service
            self.assertEqual(sleeps, [600])
            self.assertEqual(fake.services, 0)
            conn = connect_db(db_path)
            fast_rows = conn.execute(
                "SELECT COUNT(*) FROM fetch_log WHERE status = 'fast_poll'"
            ).fetchone()[0]
            conn.close()
            self.assertEqual(fast_rows, 0)

    def test_fast_cadence_services_between_ticks_when_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeFastPoller(active=True)
            _, sleeps = self.run_loop(tmp, fake, fail_sleep_at=3)

            # default fast_poll_seconds=60: sleep 60, service, sleep 60, ...
            self.assertEqual(sleeps, [60, 60, 60])
            self.assertEqual(fake.services, 2)

    def test_lock_scan_rows_feed_flag_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeFastPoller(active=False)
            rows = [{"status": "candidate", "decision": "pass", "event_id": "evt-x"}]
            self.run_loop(tmp, fake, fail_sleep_at=1, lock_rows=rows)

            self.assertEqual(fake.updates, [rows])


if __name__ == "__main__":
    unittest.main()
