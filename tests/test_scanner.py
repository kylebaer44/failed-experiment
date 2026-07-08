from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import requests

from config import Config
from db import connect_db, init_db, insert_snapshot
from edge import devig_two_way, evaluate_latest_snapshot, evaluate_payload, expected_value
from fetcher import (
    BOOKMAKERS,
    MARKETS,
    ODDS_FORMAT,
    _sports_to_poll,
    fetch_once,
    fetch_with_retries,
    poll_forever,
)
from hedge import outcome_profits, recommend_hedge
from signals import grade_results, print_qualifying, scan_payload, update_closing_odds, write_signals
from validate import log_validation


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "fixtures" / "sample_payload.json"
REAL_FIXTURE_PATH = ROOT / "fixtures" / "real_payload_2026-07-03.json"
FIXED_NOW = datetime(2026, 6, 12, 22, 0, tzinfo=timezone.utc)
CFG = Config(
    bankroll=500,
    flat_stake=5,
    ev_threshold=0.02,
    poll_minutes=10,
    sport="baseball_mlb",
)


def load_fixture_text() -> str:
    return FIXTURE_PATH.read_text(encoding="utf-8")


def positive_ev_payload(last_update: str, commence_time: str) -> list[dict[str, object]]:
    return [
        {
            "id": "positive-guardrail",
            "commence_time": commence_time,
            "bookmakers": [
                {
                    "key": "pinnacle",
                    "last_update": last_update,
                    "markets": [
                        {
                            "key": "h2h",
                            "last_update": last_update,
                            "outcomes": [
                                {"name": "Team A", "price": 1.8181818182},
                                {"name": "Team B", "price": 2.2222222222},
                            ],
                        }
                    ],
                },
                {
                    "key": "hardrockbet",
                    "last_update": last_update,
                    "markets": [
                        {
                            "key": "h2h",
                            "last_update": last_update,
                            "outcomes": [
                                {"name": "Team A", "price": 2.00},
                                {"name": "Team B", "price": 1.80},
                            ],
                        }
                    ],
                },
            ],
        }
    ]


def signal_row(
    event_id: str,
    market: str,
    side: str,
    point: float | None = None,
    commence_time: str = "2026-06-12T23:00:00Z",
) -> dict[str, object]:
    return {
        "event_id": event_id,
        "commence_time": commence_time,
        "market": market,
        "point": point,
        "side": side,
        "hr_feed_odds": 2.0,
        "pinn_odds": 1.9,
        "p_star": 0.5,
        "ev": 0.0,
        "stake": 5,
        "ts": "2026-06-12T22:00:00Z",
        "qualifying_flag": 0,
    }


class FakeResponse:
    def __init__(self, text: str, headers: dict[str, str] | None = None):
        self.text = text
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        return None


class FakeSession:
    def __init__(self, response: FakeResponse):
        self.response = response
        self.calls: list[dict[str, object]] = []

    def get(self, url, params, timeout):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        return self.response


class FailingSession:
    def __init__(self):
        self.calls = 0

    def get(self, url, params, timeout):
        self.calls += 1
        raise requests.ConnectionError("offline test connection drop")


class MultiSportSession:
    """Routes each sport's odds URL to its own payload; None -> error."""

    def __init__(self, payloads_by_sport: dict[str, list | None]):
        self.payloads = payloads_by_sport
        self.calls: list[str] = []

    def get(self, url, params, timeout):
        self.calls.append(url)
        for sport, payload in self.payloads.items():
            if f"/{sport}/" in url:
                if payload is None:
                    raise requests.ConnectionError(f"{sport} endpoint down")
                return FakeResponse(
                    json.dumps(payload),
                    headers={"x-requests-remaining": "400", "x-requests-used": "100"},
                )
        raise AssertionError(f"unrouted url: {url}")


class ScannerTests(unittest.TestCase):
    def test_numeric_fixtures(self):
        probabilities = devig_two_way([2.27, 1.73])
        self.assertAlmostEqual(probabilities[0], 0.43249, places=4)
        self.assertAlmostEqual(probabilities[1], 0.56751, places=4)
        self.assertAlmostEqual(expected_value(probabilities[0], 2.25), -0.02690, places=4)
        self.assertAlmostEqual(expected_value(probabilities[1], 1.67), -0.05226, places=4)
        self.assertAlmostEqual(expected_value(0.55, 2.00), 0.10)

    def test_fetch_once_records_snapshot_and_credit_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            session = FakeSession(
                FakeResponse(
                    load_fixture_text(),
                    headers={"x-requests-remaining": "497", "x-requests-used": "3"},
                )
            )

            snapshot_id = fetch_once(conn, CFG, api_key="test-key", session=session)

            self.assertEqual(snapshot_id, 1)
            call = session.calls[0]
            self.assertIn("/v4/sports/baseball_mlb/odds/", call["url"])
            self.assertEqual(call["params"]["markets"], MARKETS)
            self.assertEqual(call["params"]["oddsFormat"], ODDS_FORMAT)
            self.assertEqual(call["params"]["bookmakers"], BOOKMAKERS)
            log = conn.execute("SELECT * FROM fetch_log").fetchone()
            self.assertEqual(log["requests_remaining"], "497")
            self.assertEqual(log["requests_used"], "3")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 1)
            conn.close()

    def test_fetch_retry_logs_persistent_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            session = FailingSession()

            result = fetch_with_retries(
                conn,
                CFG,
                api_key="test-key",
                session=session,
                max_attempts=3,
                sleep=lambda seconds: None,
            )

            self.assertIsNone(result)
            self.assertEqual(session.calls, 3)
            log = conn.execute("SELECT status, message FROM fetch_log").fetchone()
            self.assertEqual(log["status"], "failure")
            self.assertIn("persistent fetch failure", log["message"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 0)
            conn.close()

    def test_poll_forever_updates_closing_odds_after_successful_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            with patch("fetcher.fetch_with_retries", return_value=1), patch(
                "fetcher.update_closing_odds", return_value=3
            ):
                poll_forever(db_path=db_path, once=True)

            conn = connect_db(db_path)
            row = conn.execute(
                "SELECT status, message FROM fetch_log WHERE status = 'closing_odds'"
            ).fetchone()
            self.assertEqual(row["status"], "closing_odds")
            self.assertEqual(row["message"], "closing_odds_updated=3")
            conn.close()

    def test_poll_forever_runs_lock_scan_and_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            with patch("fetcher.fetch_with_retries", return_value=1), patch(
                "fetcher.update_closing_odds", return_value=0
            ), patch(
                "fetcher.scan_locks",
                return_value=[{"decision": "pass"}, {"decision": "fail"}],
            ) as scan:
                poll_forever(db_path=db_path, once=True)

            self.assertTrue(scan.called)
            conn = connect_db(db_path)
            row = conn.execute(
                "SELECT message FROM fetch_log WHERE status = 'lock_scan'"
            ).fetchone()
            self.assertEqual(row["message"], "evaluated=2 passes=1")
            conn.close()

    def test_poll_forever_scales_closing_window_to_cadence(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            config_path = str(Path(tmp) / "config.json")
            Path(config_path).write_text(json.dumps({"poll_minutes": 30}), encoding="utf-8")
            with patch("fetcher.fetch_with_retries", return_value=1), patch(
                "fetcher.update_closing_odds", return_value=0
            ) as closing:
                poll_forever(db_path=db_path, config_path=config_path, once=True)

            self.assertEqual(closing.call_args.kwargs["window"], timedelta(minutes=32))

    def test_fetch_once_multi_sport_merges_one_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            session = MultiSportSession(
                {
                    "baseball_mlb": [{"id": "evt-mlb", "commence_time": "x"}],
                    "basketball_wnba": [{"id": "evt-wnba", "commence_time": "y"}],
                }
            )

            snapshot_id = fetch_once(
                conn,
                CFG,
                api_key="test-key",
                session=session,
                sports=["baseball_mlb", "basketball_wnba"],
            )

            self.assertEqual(snapshot_id, 1)
            self.assertEqual(len(session.calls), 2)
            payload = json.loads(
                conn.execute("SELECT payload FROM snapshots").fetchone()["payload"]
            )
            self.assertEqual([e["id"] for e in payload], ["evt-mlb", "evt-wnba"])
            log = conn.execute("SELECT * FROM fetch_log WHERE status = 'success'").fetchone()
            self.assertEqual(log["requests_remaining"], "400")
            conn.close()

    def test_fetch_once_multi_sport_isolates_one_sport_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            session = MultiSportSession(
                {
                    "baseball_mlb": [{"id": "evt-mlb", "commence_time": "x"}],
                    "basketball_wnba": None,  # this sport's endpoint is down
                }
            )

            snapshot_id = fetch_once(
                conn,
                CFG,
                api_key="test-key",
                session=session,
                sports=["baseball_mlb", "basketball_wnba"],
            )

            self.assertEqual(snapshot_id, 1)
            payload = json.loads(
                conn.execute("SELECT payload FROM snapshots").fetchone()["payload"]
            )
            self.assertEqual([e["id"] for e in payload], ["evt-mlb"])
            failure = conn.execute(
                "SELECT message FROM fetch_log WHERE status = 'failure'"
            ).fetchone()
            self.assertIn("fetch failed for basketball_wnba", failure["message"])
            conn.close()

    def test_fetch_once_single_sport_stores_raw_text_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            session = FakeSession(FakeResponse(load_fixture_text()))

            fetch_once(conn, CFG, api_key="test-key", session=session, sports=["baseball_mlb"])

            stored = conn.execute("SELECT payload FROM snapshots").fetchone()["payload"]
            self.assertEqual(stored, load_fixture_text())
            conn.close()

    def test_sports_to_poll_derives_from_sports_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            sports_path = str(Path(tmp) / "sports.json")
            Path(sports_path).write_text(
                json.dumps(
                    {
                        "sport_b": {"stage": "shadow"},
                        "sport_a": {"stage": "shadow"},
                        "sport_off": {"stage": "off"},
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                _sports_to_poll(CFG, sports_path), ["sport_a", "sport_b"]
            )

            Path(sports_path).write_text("{}", encoding="utf-8")
            self.assertEqual(_sports_to_poll(CFG, sports_path), ["baseball_mlb"])

            Path(sports_path).write_text(
                json.dumps({"sport_bad": {"stage": "armd"}}), encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                _sports_to_poll(CFG, sports_path)

    def test_poll_forever_polls_all_gated_sports(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            sports_path = str(Path(tmp) / "sports.json")
            Path(sports_path).write_text(
                json.dumps({"s1": {"stage": "shadow"}, "s2": {"stage": "shadow"}}),
                encoding="utf-8",
            )
            with patch("fetcher.fetch_with_retries", return_value=None) as fetch:
                poll_forever(db_path=db_path, sports_path=sports_path, once=True)

            self.assertEqual(fetch.call_args.kwargs["sports"], ["s1", "s2"])

    def test_poll_forever_falls_back_to_cfg_sport_on_bad_sports_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            sports_path = str(Path(tmp) / "sports.json")
            Path(sports_path).write_text(
                json.dumps({"sport_bad": {"stage": "armd"}}), encoding="utf-8"
            )
            with patch("fetcher.fetch_with_retries", return_value=None) as fetch:
                poll_forever(db_path=db_path, sports_path=sports_path, once=True)

            self.assertEqual(fetch.call_args.kwargs["sports"], ["baseball_mlb"])
            conn = connect_db(db_path)
            failure = conn.execute(
                "SELECT message FROM fetch_log WHERE status = 'failure'"
            ).fetchone()
            conn.close()
            self.assertIn("sports config invalid", failure["message"])

    def test_poll_forever_writes_signal_rows_each_tick(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            config_path = str(Path(tmp) / "config.json")
            Path(config_path).write_text("{}", encoding="utf-8")
            conn = connect_db(db_path)
            init_db(conn)
            insert_snapshot(conn, "2026-06-12T22:00:00Z", load_fixture_text())
            conn.close()

            with patch("fetcher.fetch_with_retries", return_value=1), patch(
                "fetcher.scan_locks", return_value=[]
            ):
                poll_forever(db_path=db_path, config_path=config_path, once=True)

            conn = connect_db(db_path)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0], 8
            )
            row = conn.execute(
                "SELECT message FROM fetch_log WHERE status = 'signal_scan'"
            ).fetchone()
            # evaluated against the real clock the 2026-06 fixture is stale,
            # so rows persist but nothing qualifies
            self.assertEqual(row["message"], "signals_written=8 qualifying=0")
            conn.close()

    def test_poll_forever_isolates_signal_scan_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            with patch("fetcher.fetch_with_retries", return_value=1), patch(
                "fetcher.scan_latest", side_effect=RuntimeError("signal boom")
            ), patch("fetcher.update_closing_odds", return_value=0), patch(
                "fetcher.scan_locks", return_value=[]
            ):
                poll_forever(db_path=db_path, once=True)

            conn = connect_db(db_path)
            failure = conn.execute(
                "SELECT message FROM fetch_log WHERE status = 'failure'"
            ).fetchone()
            self.assertIn("signal scan failed: signal boom", failure["message"])
            self.assertIsNotNone(
                conn.execute(
                    "SELECT id FROM fetch_log WHERE status = 'closing_odds'"
                ).fetchone()
            )
            self.assertIsNotNone(
                conn.execute(
                    "SELECT id FROM fetch_log WHERE status = 'lock_scan'"
                ).fetchone()
            )
            conn.close()

    def test_scan_payload_offline_gate_runs_in_memory(self):
        out = io.StringIO()

        rows = scan_payload(FIXTURE_PATH, db_path=":memory:", now=FIXED_NOW, out=out)

        self.assertEqual(len(rows), 8)
        text = out.getvalue()
        self.assertIn(
            "BET: Los Angeles Stars h2h - @ 2.00 | EV +10.0% | stake $5", text
        )
        self.assertIn("rows=8 qualifying=1 db=:memory:", text)

    def test_edge_signal_rows_tuple_join_and_spread_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            insert_snapshot(conn, "2026-06-12T22:00:00Z", load_fixture_text())

            rows = evaluate_latest_snapshot(conn, CFG, now=FIXED_NOW)
            inserted = write_signals(conn, rows)
            out = io.StringIO()
            printed = print_qualifying(rows, out=out)

            self.assertEqual(inserted, 8)
            self.assertEqual(printed, 1)
            self.assertIn(
                "BET: Los Angeles Stars h2h - @ 2.00 | EV +10.0% | stake $5",
                out.getvalue(),
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(DISTINCT event_id) FROM signals WHERE market = 'h2h'"
                ).fetchone()[0],
                3,
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM comparison_log WHERE reason = 'point_mismatch'").fetchone()[0],
                2,
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM signals WHERE market = 'totals'").fetchone()[0],
                0,
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM signals WHERE market = 'spreads'").fetchone()[0],
                2,
            )
            self.assertEqual(
                conn.execute("SELECT SUM(qualifying_flag) FROM signals WHERE market = 'spreads'").fetchone()[0],
                0,
            )
            self.assertGreater(
                conn.execute("SELECT COUNT(*) FROM signals WHERE ev < 0").fetchone()[0],
                conn.execute("SELECT COUNT(*) FROM signals WHERE ev >= 0").fetchone()[0],
            )
            conn.close()

    def test_real_payload_2026_07_03_regression(self):
        # fixture extracted from the live snapshots table (id=1, fetched
        # 2026-07-03T19:58:52Z) after the original 2026-06-12 payload was
        # lost to a database reset
        self.assertTrue(
            REAL_FIXTURE_PATH.exists(),
            f"missing provided fixture: {REAL_FIXTURE_PATH}",
        )
        rows, logs = evaluate_payload(
            REAL_FIXTURE_PATH.read_text(encoding="utf-8"),
            CFG,
            now=datetime(2026, 7, 3, 20, 1, tzinfo=timezone.utc),
        )

        h2h_totals = [row for row in rows if row["market"] in {"h2h", "totals"}]
        spreads = [row for row in rows if row["market"] == "spreads"]
        h2h_total_evs = [row["ev"] for row in h2h_totals]
        mismatch_events = {
            log["event_id"]
            for log in logs
            if log["reason"] == "point_mismatch" and log["market"] == "totals"
        }

        self.assertEqual(len(h2h_totals), 40)
        self.assertEqual(len(spreads), 22)
        self.assertAlmostEqual(max(h2h_total_evs), -0.0249, places=4)
        self.assertAlmostEqual(min(h2h_total_evs), -0.0699, places=4)
        self.assertEqual(len(mismatch_events), 6)
        self.assertEqual(sum(row["qualifying_flag"] for row in rows), 0)

    def test_stale_pinnacle_update_suppresses_but_writes_positive_ev_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            rows, _logs = evaluate_payload(
                positive_ev_payload(
                    last_update="2026-06-12T21:40:00Z",
                    commence_time="2026-06-12T23:00:00Z",
                ),
                CFG,
                now=FIXED_NOW,
            )
            inserted = write_signals(conn, rows)

            row = conn.execute(
                "SELECT ev, qualifying_flag FROM signals WHERE side = 'Team A'"
            ).fetchone()
            self.assertEqual(inserted, 2)
            self.assertAlmostEqual(row["ev"], 0.10)
            self.assertEqual(row["qualifying_flag"], 0)
            conn.close()

    def test_stale_hardrock_suppresses_but_writes_positive_ev_row(self):
        payload = positive_ev_payload(
            last_update="2026-06-12T21:55:00Z",
            commence_time="2026-06-12T23:00:00Z",
        )
        # Pinnacle stays fresh; only the Hard Rock quote goes stale
        payload[0]["bookmakers"][1]["last_update"] = "2026-06-12T21:40:00Z"
        payload[0]["bookmakers"][1]["markets"][0]["last_update"] = "2026-06-12T21:40:00Z"

        rows, _logs = evaluate_payload(payload, CFG, now=FIXED_NOW)

        team_a = next(row for row in rows if row["side"] == "Team A")
        self.assertAlmostEqual(team_a["ev"], 0.10)
        self.assertEqual(team_a["qualifying_flag"], 0)

    def test_near_commence_time_suppresses_but_writes_positive_ev_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            rows, _logs = evaluate_payload(
                positive_ev_payload(
                    last_update="2026-06-12T21:55:00Z",
                    commence_time="2026-06-12T22:20:00Z",
                ),
                CFG,
                now=FIXED_NOW,
            )
            inserted = write_signals(conn, rows)

            row = conn.execute(
                "SELECT ev, qualifying_flag FROM signals WHERE side = 'Team A'"
            ).fetchone()
            self.assertEqual(inserted, 2)
            self.assertAlmostEqual(row["ev"], 0.10)
            self.assertEqual(row["qualifying_flag"], 0)
            conn.close()

    def test_skips_three_way_markets(self):
        payload = [
            {
                "id": "three-way",
                "commence_time": "2026-06-13T01:30:00Z",
                "bookmakers": [
                    {
                        "key": "pinnacle",
                        "last_update": "2026-06-12T21:55:00Z",
                        "markets": [
                            {
                                "key": "h2h",
                                "last_update": "2026-06-12T21:55:00Z",
                                "outcomes": [
                                    {"name": "A", "price": 2.1},
                                    {"name": "Draw", "price": 3.2},
                                    {"name": "B", "price": 2.8},
                                ],
                            }
                        ],
                    },
                    {
                        "key": "hardrockbet",
                        "last_update": "2026-06-12T21:55:00Z",
                        "markets": [
                            {
                                "key": "h2h",
                                "last_update": "2026-06-12T21:55:00Z",
                                "outcomes": [
                                    {"name": "A", "price": 2.2},
                                    {"name": "Draw", "price": 3.1},
                                    {"name": "B", "price": 2.7},
                                ],
                            }
                        ],
                    },
                ],
            }
        ]

        rows, logs = evaluate_payload(payload, CFG, now=FIXED_NOW)

        self.assertEqual(rows, [])
        self.assertEqual(logs[0]["reason"], "skip_non_two_way_market")

    def test_closing_odds_updates_from_latest_pinnacle_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            insert_snapshot(conn, "2026-06-12T22:00:00Z", load_fixture_text())
            rows = evaluate_latest_snapshot(conn, CFG, now=FIXED_NOW)
            write_signals(conn, rows)
            conn.close()

            updated = update_closing_odds(
                db_path=db_path,
                now=datetime(2026, 6, 13, 1, 25, tzinfo=timezone.utc),
            )

            conn = connect_db(db_path)
            self.assertEqual(updated, 4)
            self.assertEqual(
                conn.execute(
                    """
                    SELECT closing_odds
                    FROM signals
                    WHERE event_id = 'evt-alpha-2026-06-13'
                      AND market = 'h2h'
                      AND side = 'Los Angeles Stars'
                    """
                ).fetchone()[0],
                2.27,
            )
            conn.close()

    def test_grade_results_updates_completed_h2h_and_totals(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            write_signals(
                conn,
                [
                    signal_row("score-event", "h2h", "Home"),
                    signal_row("score-event", "h2h", "Away"),
                    signal_row("score-event", "totals", "Over", point=8.5),
                    signal_row("score-event", "totals", "Under", point=9.0),
                    signal_row("score-event", "spreads", "Home", point=-1.5),
                ],
            )
            conn.close()
            session = FakeSession(
                FakeResponse(
                    json.dumps(
                        [
                            {
                                "id": "score-event",
                                "completed": True,
                                "scores": [
                                    {"name": "Home", "score": "5"},
                                    {"name": "Away", "score": "4"},
                                ],
                            }
                        ]
                    ),
                    headers={"x-requests-remaining": "495", "x-requests-used": "5"},
                )
            )

            updated = grade_results(db_path=db_path, api_key="test-key", session=session)

            conn = connect_db(db_path)
            self.assertEqual(updated, 4)
            results = {
                (row["market"], row["side"], row["point"]): row["result"]
                for row in conn.execute("SELECT market, side, point, result FROM signals").fetchall()
            }
            self.assertEqual(results[("h2h", "Home", None)], "win")
            self.assertEqual(results[("h2h", "Away", None)], "loss")
            self.assertEqual(results[("totals", "Over", 8.5)], "win")
            self.assertEqual(results[("totals", "Under", 9.0)], "push")
            self.assertIsNone(results[("spreads", "Home", -1.5)])
            log = conn.execute("SELECT requests_remaining, requests_used FROM fetch_log").fetchone()
            self.assertEqual(log["requests_remaining"], "495")
            self.assertEqual(log["requests_used"], "5")
            conn.close()

    def test_grade_results_leaves_unmatched_h2h_side_ungraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            write_signals(
                conn,
                [signal_row("score-event", "h2h", "Home Renamed")],
            )
            conn.close()
            session = FakeSession(
                FakeResponse(
                    json.dumps(
                        [
                            {
                                "id": "score-event",
                                "completed": True,
                                "scores": [
                                    {"name": "Home", "score": "5"},
                                    {"name": "Away", "score": "4"},
                                ],
                            }
                        ]
                    ),
                    headers={"x-requests-remaining": "495", "x-requests-used": "5"},
                )
            )

            updated = grade_results(db_path=db_path, api_key="test-key", session=session)

            conn = connect_db(db_path)
            self.assertEqual(updated, 0)
            self.assertIsNone(
                conn.execute("SELECT result FROM signals").fetchone()["result"]
            )
            conn.close()

    def test_validation_logger(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "odds.sqlite3")
            log_validation(
                db_path=db_path,
                event_id="evt-alpha-2026-06-13",
                market="h2h",
                side="Los Angeles Stars",
                feed_odds=2.25,
                app_odds=2.25,
                match_class="exact",
            )
            conn = connect_db(db_path)
            row = conn.execute("SELECT vendor, match_class FROM validation").fetchone()
            self.assertEqual(row["vendor"], "oddsapi")
            self.assertEqual(row["match_class"], "exact")
            conn.close()

    def test_hedge_calculator_balances_bonus_bet(self):
        result = recommend_hedge(hr_odds=2.50, stake=10, kalshi_price=0.40, stake_type="bonus")
        self.assertEqual(result.contracts, 15)
        self.assertAlmostEqual(result.hard_rock_wins_profit, result.kalshi_wins_profit, places=9)
        manual = outcome_profits(
            hr_odds=2.50, stake=10, kalshi_price=0.40, contracts=15, stake_type="bonus"
        )
        self.assertAlmostEqual(manual.locked_profit, result.locked_profit)


if __name__ == "__main__":
    unittest.main()
