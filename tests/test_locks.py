from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import requests

from board import build_board
from config import load_config
from db import connect_db, init_db, insert_snapshot
from digest import build_digest
from locks import go_no_go, open_shadow_positions, scan_locks


FIXED_NOW = datetime(2026, 7, 13, 18, 0, tzinfo=timezone.utc)
FRESH = "2026-07-13T17:55:00Z"
# ticker token 26JUL132040 is 20:40 US Eastern == 2026-07-14T00:40Z
COMMENCE = "2026-07-14T00:40:00Z"

SPORTS_CFG = {
    "testsport": {
        "kalshi_series": "KXTEST",
        "stage": "shadow",
        "settlement_verified": False,
        "teams": {"Team A": "TA", "Team B": "TB"},
    }
}

KALSHI_MARKETS = [
    {"ticker": "KXTEST-26JUL132040TATB-TA", "event_ticker": "KXTEST-26JUL132040TATB"},
    {"ticker": "KXTEST-26JUL132040TATB-TB", "event_ticker": "KXTEST-26JUL132040TATB"},
]

# buying YES crosses the NO bids: TB yes ask 0.55 x200, TA yes ask 0.65 x150
ORDERBOOKS = {
    "KXTEST-26JUL132040TATB-TB": {
        "yes_dollars": [["0.5300", "150.00"]],
        "no_dollars": [["0.4500", "200.00"]],
    },
    "KXTEST-26JUL132040TATB-TA": {
        "yes_dollars": [["0.3300", "150.00"]],
        "no_dollars": [["0.3500", "150.00"]],
    },
}


def snapshot_payload() -> str:
    return json.dumps(
        [
            {
                "id": "evt-1",
                "sport_key": "testsport",
                "commence_time": COMMENCE,
                "away_team": "Team A",
                "home_team": "Team B",
                "bookmakers": [
                    {
                        "key": "pinnacle",
                        "last_update": FRESH,
                        "markets": [
                            {
                                "key": "h2h",
                                "last_update": FRESH,
                                "outcomes": [
                                    {"name": "Team A", "price": 2.6},
                                    {"name": "Team B", "price": 1.55},
                                ],
                            }
                        ],
                    },
                    {
                        "key": "hardrockbet",
                        "last_update": FRESH,
                        "markets": [
                            {
                                "key": "h2h",
                                "last_update": FRESH,
                                "outcomes": [
                                    {"name": "Team A", "price": 2.7},
                                    {"name": "Team B", "price": 1.5},
                                ],
                            }
                        ],
                    },
                ],
            }
        ]
    )


class FakeResponse:
    def __init__(self, payload: object):
        self.text = json.dumps(payload)

    def raise_for_status(self) -> None:
        return None


class FakeKalshiSession:
    def __init__(self, markets, orderbooks):
        self.markets = markets
        self.orderbooks = orderbooks
        self.calls: list[str] = []

    def get(self, url, params, timeout):
        self.calls.append(url)
        if url.endswith("/orderbook"):
            ticker = url.rsplit("/", 2)[-2]
            book = self.orderbooks.get(ticker, {"yes_dollars": [], "no_dollars": []})
            return FakeResponse({"orderbook_fp": book})
        return FakeResponse({"markets": self.markets, "cursor": ""})


class ErrorBookSession(FakeKalshiSession):
    def get(self, url, params, timeout):
        if url.endswith("/orderbook"):
            raise requests.ConnectionError("kalshi down")
        return super().get(url, params, timeout)


class FakePushSession:
    def __init__(self):
        self.posts: list[dict] = []

    def post(self, url, data=None, headers=None, timeout=None):
        self.posts.append({"url": url, "data": data, "headers": headers})
        return FakeResponse({})


class LocksTests(unittest.TestCase):
    def scan(
        self,
        tmp: str,
        orderbooks=ORDERBOOKS,
        config: dict | None = None,
        session=None,
        payload: str | None = None,
        push_session=None,
        sports: dict | None = None,
    ):
        db_path = str(Path(tmp) / "locks.sqlite3")
        conn = connect_db(db_path)
        init_db(conn)
        insert_snapshot(conn, "2026-07-13T17:58:00Z", payload or snapshot_payload())
        conn.close()

        config_path = str(Path(tmp) / "config.json")
        Path(config_path).write_text(json.dumps(config or {}), encoding="utf-8")
        sports_path = str(Path(tmp) / "sports.json")
        Path(sports_path).write_text(json.dumps(sports or SPORTS_CFG), encoding="utf-8")

        session = session or FakeKalshiSession(KALSHI_MARKETS, orderbooks)
        self.out = io.StringIO()
        rows = scan_locks(
            db_path=db_path,
            config_path=config_path,
            sports_path=sports_path,
            now=FIXED_NOW,
            kalshi_session=session,
            push_session=push_session or FakePushSession(),
            out=self.out,
        )
        return db_path, rows

    def test_value_side_passes_and_premium_side_is_vetoed(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, rows = self.scan(tmp)

            by_side = {row["hr_side"]: row for row in rows}
            team_a = by_side["Team A"]
            self.assertEqual(team_a["decision"], "pass")
            self.assertIsNone(team_a["reject_reasons"])
            self.assertEqual(team_a["contracts"], 67)
            self.assertEqual(team_a["kalshi_ticker"], "KXTEST-26JUL132040TATB-TB")
            self.assertEqual(team_a["kalshi_side"], "yes")
            self.assertAlmostEqual(team_a["kalshi_fee"], 1.17)
            self.assertAlmostEqual(team_a["predicted_lock"], 3.98, places=2)
            self.assertAlmostEqual(team_a["outlay"], 63.02, places=2)
            self.assertAlmostEqual(team_a["lock_pct"], 3.98 / 63.02, places=4)

            self.assertIn(
                "#1 LOCK: Team A @ HR 2.70 | 67x KXTEST-26JUL132040TATB-TB YES ~0.55 "
                "| lock $3.98 (+6.3%) | stale after 18:10Z",
                self.out.getvalue(),
            )

            team_b = by_side["Team B"]
            self.assertEqual(team_b["decision"], "fail")
            self.assertIn("pinnacle_veto", team_b["reject_reasons"])
            self.assertIn("below_lock_floor", team_b["reject_reasons"])

            conn = connect_db(db_path)
            stored = conn.execute(
                "SELECT decision, COUNT(*) AS n FROM trades GROUP BY decision"
            ).fetchall()
            self.assertEqual({row["decision"]: row["n"] for row in stored}, {"pass": 1, "fail": 1})
            positions = open_shadow_positions(conn, "2026-07-13T18:00:00Z")
            self.assertEqual(list(positions), [("evt-1", "Team A")])
            self.assertAlmostEqual(positions[("evt-1", "Team A")]["outlay"], 63.02, places=2)
            conn.close()

    def test_unknown_rollout_stage_fails_loudly(self):
        bad = {"testsport": {**SPORTS_CFG["testsport"], "stage": "armd"}}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as ctx:
                self.scan(tmp, sports=bad)
            self.assertIn("unknown rollout stage", str(ctx.exception))

    def test_stage_above_shadow_requires_verified_matrix(self):
        # SPORTS_CFG has settlement_verified: False
        bad = {"testsport": {**SPORTS_CFG["testsport"], "stage": "armed"}}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as ctx:
                self.scan(tmp, sports=bad)
            self.assertIn("settlement_verified", str(ctx.exception))

    def test_armed_stage_with_verified_matrix_still_evaluates(self):
        ok = {
            "testsport": {
                **SPORTS_CFG["testsport"],
                "stage": "armed",
                "settlement_verified": True,
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            _, rows = self.scan(tmp, sports=ok)
            self.assertEqual(len(rows), 2)
            team_a = next(r for r in rows if r.get("hr_side") == "Team A")
            self.assertEqual(team_a["decision"], "pass")

    def test_tie_prob_reduces_predicted_lock(self):
        matrix = {
            "testsport": {
                **SPORTS_CFG["testsport"],
                "settlement_matrix": {"tie_prob": 0.01},
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            _, rows = self.scan(tmp, sports=matrix)

            team_a = next(r for r in rows if r.get("hr_side") == "Team A")
            self.assertEqual(team_a["decision"], "pass")
            # (1-q)*3.98 - q*(36.85 + 1.17) = 3.9402 - 0.3802 = 3.56
            self.assertAlmostEqual(team_a["predicted_lock"], 3.56, places=2)
            self.assertAlmostEqual(team_a["lock_pct"], 3.56 / 63.02, places=4)

    def test_zero_tie_prob_leaves_lock_unchanged(self):
        matrix = {
            "testsport": {
                **SPORTS_CFG["testsport"],
                "settlement_matrix": {"tie_prob": 0.0},
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            _, rows = self.scan(tmp, sports=matrix)

            team_a = next(r for r in rows if r.get("hr_side") == "Team A")
            self.assertAlmostEqual(team_a["predicted_lock"], 3.98, places=2)

    def test_bonus_below_conversion_floor_is_no_go(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, rows = self.scan(tmp)
            ticket_id = next(r for r in rows if r.get("hr_side") == "Team A")["id"]

            row = go_no_go(
                ticket_id,
                hr_app_odds=2.00,
                stake_type="bonus",
                db_path=db_path,
                config_path=str(Path(tmp) / "config.json"),
                now=FIXED_NOW,
                kalshi_session=FakeKalshiSession(KALSHI_MARKETS, ORDERBOOKS),
                out=io.StringIO(),
            )

            # lock $10.81 on a $25 bonus = 43% conversion, below the 60% floor
            self.assertEqual(row["decision"], "fail")
            self.assertEqual(row["reject_reasons"], "below_bonus_conversion_floor")
            self.assertAlmostEqual(row["predicted_lock"], 10.81, places=2)

    def test_stale_hardrock_feed_is_rejected(self):
        events = json.loads(snapshot_payload())
        # Pinnacle stays fresh; only the Hard Rock quote goes stale (20m old)
        events[0]["bookmakers"][1]["last_update"] = "2026-07-13T17:40:00Z"
        events[0]["bookmakers"][1]["markets"][0]["last_update"] = "2026-07-13T17:40:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            _, rows = self.scan(tmp, payload=json.dumps(events))

            team_a = next(r for r in rows if r.get("hr_side") == "Team A")
            self.assertEqual(team_a["decision"], "fail")
            self.assertEqual(team_a["reject_reasons"], "stale_hardrock")

    def test_empty_book_records_no_depth_reason(self):
        empty = {t: {"yes_dollars": [], "no_dollars": []} for t in ORDERBOOKS}
        with tempfile.TemporaryDirectory() as tmp:
            _, rows = self.scan(tmp, orderbooks=empty)

            team_a = next(row for row in rows if row["hr_side"] == "Team A")
            self.assertEqual(team_a["decision"], "fail")
            self.assertEqual(team_a["reject_reasons"], "no_kalshi_depth")
            self.assertNotIn("contracts", team_a)

    def test_oversized_stake_trips_caps(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, rows = self.scan(tmp, config={"trade_stake": 200})

            team_a = next(row for row in rows if row["hr_side"] == "Team A")
            self.assertEqual(team_a["decision"], "fail")
            reasons = team_a["reject_reasons"].split(",")
            self.assertIn("below_lock_floor", reasons)  # book depth caps the hedge
            self.assertIn("per_trade_cap", reasons)
            self.assertIn("concurrency_cap", reasons)

    def test_rescan_does_not_double_count_open_exposure(self):
        # cap = 0.6*180 = $108; outlay ~$63. Double-counting the open
        # position on re-scan would push exposure to ~$126 and falsely
        # reject with concurrency_cap.
        cfg = {"bankroll": 180, "per_trade_cap_pct": 0.5}
        with tempfile.TemporaryDirectory() as tmp:
            _, rows1 = self.scan(tmp, config=cfg)
            first = next(r for r in rows1 if r.get("hr_side") == "Team A")
            self.assertEqual(first["decision"], "pass")

            _, rows2 = self.scan(tmp, config=cfg)
            again = next(r for r in rows2 if r.get("hr_side") == "Team A")
            self.assertEqual(again["decision"], "pass")
            self.assertIsNone(again["reject_reasons"])

    def test_kalshi_fetch_error_is_contained_and_rows_persist(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, rows = self.scan(tmp, session=ErrorBookSession(KALSHI_MARKETS, {}))

            team_a = next(r for r in rows if r.get("hr_side") == "Team A")
            self.assertEqual(team_a["decision"], "fail")
            self.assertIn("kalshi_fetch_error", team_a["reject_reasons"])
            conn = connect_db(db_path)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 2)
            conn.close()

    def test_malformed_event_is_isolated_as_error_row(self):
        events = json.loads(snapshot_payload())
        bad = json.loads(snapshot_payload())[0]
        bad["id"] = "evt-bad"
        bad["bookmakers"][0]["markets"][0]["outcomes"][0] = {"name": "Team A"}  # no price
        events.append(bad)
        with tempfile.TemporaryDirectory() as tmp:
            _, rows = self.scan(tmp, payload=json.dumps(events))

            error_rows = [r for r in rows if r["status"] == "error"]
            self.assertEqual(len(error_rows), 1)
            self.assertEqual(error_rows[0]["event_id"], "evt-bad")
            self.assertTrue(error_rows[0]["reject_reasons"].startswith("evaluation_error"))
            good = [r for r in rows if r.get("hr_side") == "Team A" and r["event_id"] == "evt-1"]
            self.assertEqual(good[0]["decision"], "pass")

    def test_new_pass_pushes_once_and_rescan_stays_quiet(self):
        with tempfile.TemporaryDirectory() as tmp:
            push1 = FakePushSession()
            self.scan(tmp, config={"ntfy_topic": "unit-topic"}, push_session=push1)
            self.assertEqual(len(push1.posts), 1)
            self.assertTrue(push1.posts[0]["url"].endswith("/unit-topic"))
            self.assertIn(b"LOCK: Team A", push1.posts[0]["data"])

            # position already open: re-scan re-passes but must not re-push
            push2 = FakePushSession()
            _, rows = self.scan(tmp, config={"ntfy_topic": "unit-topic"}, push_session=push2)
            again = next(r for r in rows if r.get("hr_side") == "Team A")
            self.assertEqual(again["decision"], "pass")
            self.assertEqual(push2.posts, [])

    def test_go_no_go_pass_records_check_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, rows = self.scan(tmp)
            ticket_id = next(r for r in rows if r.get("hr_side") == "Team A")["id"]
            out = io.StringIO()

            row = go_no_go(
                ticket_id,
                hr_app_odds=2.70,
                db_path=db_path,
                config_path=str(Path(tmp) / "config.json"),
                now=FIXED_NOW,
                kalshi_session=FakeKalshiSession(KALSHI_MARKETS, ORDERBOOKS),
                out=out,
            )

            self.assertEqual(row["status"], "go_check")
            self.assertEqual(row["decision"], "pass")
            self.assertTrue(out.getvalue().startswith("GO "))
            conn = connect_db(db_path)
            checks = conn.execute(
                "SELECT hr_app_odds, decision FROM trades WHERE status = 'go_check'"
            ).fetchall()
            self.assertEqual(len(checks), 1)
            self.assertAlmostEqual(checks[0]["hr_app_odds"], 2.70)
            self.assertEqual(checks[0]["decision"], "pass")
            conn.close()

    def test_go_no_go_fails_when_app_price_kills_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, rows = self.scan(tmp)
            ticket_id = next(r for r in rows if r.get("hr_side") == "Team A")["id"]

            row = go_no_go(
                ticket_id,
                hr_app_odds=2.30,
                db_path=db_path,
                config_path=str(Path(tmp) / "config.json"),
                now=FIXED_NOW,
                kalshi_session=FakeKalshiSession(KALSHI_MARKETS, ORDERBOOKS),
                out=io.StringIO(),
            )

            self.assertEqual(row["decision"], "fail")
            self.assertIn("below_lock_floor", row["reject_reasons"])

    def test_board_lists_actionable_ticket_with_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, _ = self.scan(tmp)
            conn = connect_db(db_path)
            cfg = load_config(str(Path(tmp) / "config.json"))
            text = build_board(conn, cfg, FIXED_NOW)
            conn.close()

            self.assertIn("ACTIONABLE TICKETS", text)
            self.assertIn("#1 LOCK: Team A", text)
            self.assertIn("locks.py check --ticket 1 --hr-odds", text)
            self.assertIn("Open shadow positions: 1", text)

    def test_digest_summarizes_shadow_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, rows = self.scan(tmp)
            conn = connect_db(db_path)
            cfg = load_config(str(Path(tmp) / "config.json"))
            text = build_digest(conn, cfg, FIXED_NOW)
            conn.close()

            self.assertIn("2 sides evaluated, 1 passing locks", text)
            self.assertIn("Open shadow positions: 1", text)
            self.assertIn("Near misses", text)
            # a passing candidate alone has not survived re-check yet
            self.assertIn("Gate 1 progress: 0/10 locks surviving re-check", text)
            self.assertIn("Halt conditions:", text)
            # $500 bankroll: both venues comfortably above the 35% band
            self.assertNotIn("REBALANCE", text)

    def test_digest_prompts_rebalance_below_float_band(self):
        # bankroll 180: venue float $90, band 0.35*180 = $63. After the lock,
        # HR available = 90-25 = $65 (above), Kalshi = 90-38.02 = $51.98 (below).
        cfg_overrides = {"bankroll": 180, "per_trade_cap_pct": 0.5}
        with tempfile.TemporaryDirectory() as tmp:
            db_path, _ = self.scan(tmp, config=cfg_overrides)
            conn = connect_db(db_path)
            cfg = load_config(str(Path(tmp) / "config.json"))
            text = build_digest(conn, cfg, FIXED_NOW)
            conn.close()

            self.assertIn("REBALANCE: Kalshi available float below 35%", text)
            self.assertNotIn("REBALANCE: HR", text)

    def test_digest_counts_gate1_locks_surviving_recheck(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, rows = self.scan(tmp)
            ticket_id = next(r for r in rows if r.get("hr_side") == "Team A")["id"]
            go_no_go(
                ticket_id,
                hr_app_odds=2.70,
                db_path=db_path,
                config_path=str(Path(tmp) / "config.json"),
                now=FIXED_NOW,
                kalshi_session=FakeKalshiSession(KALSHI_MARKETS, ORDERBOOKS),
                out=io.StringIO(),
            )

            conn = connect_db(db_path)
            cfg = load_config(str(Path(tmp) / "config.json"))
            text = build_digest(conn, cfg, FIXED_NOW)
            conn.close()

            self.assertIn(
                "Gate 1 progress: 1/10 locks surviving re-check since 2026-07-13", text
            )

    def test_go_no_go_bonus_override_uses_bonus_sizing(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path, rows = self.scan(tmp)
            ticket_id = next(r for r in rows if r.get("hr_side") == "Team A")["id"]

            row = go_no_go(
                ticket_id,
                hr_app_odds=2.70,
                stake_type="bonus",
                db_path=db_path,
                config_path=str(Path(tmp) / "config.json"),
                now=FIXED_NOW,
                kalshi_session=FakeKalshiSession(KALSHI_MARKETS, ORDERBOOKS),
                out=io.StringIO(),
            )

            self.assertEqual(row["stake_type"], "bonus")
            # bonus target = stake*(d-1) = 25*1.70 = 42.5 -> 42 beats 43
            self.assertEqual(row["contracts"], 42)
            self.assertEqual(row["decision"], "pass")

    def test_unmatched_event_writes_no_match_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "locks.sqlite3")
            conn = connect_db(db_path)
            init_db(conn)
            insert_snapshot(conn, "2026-07-13T17:58:00Z", snapshot_payload())
            conn.close()

            config_path = str(Path(tmp) / "config.json")
            Path(config_path).write_text("{}", encoding="utf-8")
            sports_path = str(Path(tmp) / "sports.json")
            no_teams = {"testsport": {**SPORTS_CFG["testsport"], "teams": {}}}
            Path(sports_path).write_text(json.dumps(no_teams), encoding="utf-8")

            rows = scan_locks(
                db_path=db_path,
                config_path=config_path,
                sports_path=sports_path,
                now=FIXED_NOW,
                kalshi_session=FakeKalshiSession(KALSHI_MARKETS, ORDERBOOKS),
            )

            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status"], "no_match")
            self.assertEqual(rows[0]["decision"], "fail")
            self.assertTrue(rows[0]["reject_reasons"].startswith("unmapped_team"))


if __name__ == "__main__":
    unittest.main()
