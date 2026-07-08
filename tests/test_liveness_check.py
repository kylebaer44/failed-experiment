from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools.liveness_check import (
    check_and_alert,
    is_stale,
    latest_source_ok_age_minutes,
    latest_success_age_minutes,
)


NOW = datetime(2026, 7, 5, 20, 0, tzinfo=timezone.utc)
ALL_OK = "localodds draftkings=disabled(0) fanduel=ok(69) hardrockbet=ok(42) pinnacle=ok(43)"
HR_DOWN = "localodds draftkings=disabled(0) fanduel=ok(69) hardrockbet=failed(0) pinnacle=ok(43)"


def _make_db(path: Path, rows: list[tuple]) -> None:
    """rows: (ts, status) or (ts, status, message)."""
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE fetch_log (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                 " ts TEXT, status TEXT, message TEXT)")
    conn.executemany(
        "INSERT INTO fetch_log(ts, status, message) VALUES (?, ?, ?)",
        [r if len(r) == 3 else (r[0], r[1], None) for r in rows])
    conn.commit()
    conn.close()


class IsStaleTests(unittest.TestCase):
    def test_missing_row_is_stale(self):
        self.assertTrue(is_stale(None, poll_minutes=30))

    def test_recent_is_fresh(self):
        self.assertFalse(is_stale(45.0, poll_minutes=30))  # < 2x30

    def test_at_threshold_is_fresh(self):
        self.assertFalse(is_stale(60.0, poll_minutes=30))  # exactly 2x30

    def test_beyond_threshold_is_stale(self):
        self.assertTrue(is_stale(61.0, poll_minutes=30))


class AgeTests(unittest.TestCase):
    def test_reads_latest_success_only(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "t.sqlite3"
            _make_db(
                db,
                [
                    ("2026-07-05T19:00:00Z", "success"),
                    ("2026-07-05T19:45:00Z", "failure"),  # later but not a success
                    ("2026-07-05T19:50:00Z", "success"),  # newest success -> 10 min old
                ],
            )
            self.assertAlmostEqual(latest_success_age_minutes(db, NOW), 10.0, places=3)

    def test_no_success_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "t.sqlite3"
            _make_db(db, [("2026-07-05T19:50:00Z", "failure")])
            self.assertIsNone(latest_success_age_minutes(db, NOW))


class SourceAgeTests(unittest.TestCase):
    def test_finds_latest_ok_for_source(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "t.sqlite3"
            _make_db(db, [
                ("2026-07-05T19:00:00Z", "success", ALL_OK),      # HR ok, 60m old
                ("2026-07-05T19:50:00Z", "success", HR_DOWN),     # HR failed, 10m old
            ])
            self.assertAlmostEqual(
                latest_source_ok_age_minutes(db, "hardrockbet", NOW), 60.0, places=3)
            self.assertAlmostEqual(
                latest_source_ok_age_minutes(db, "pinnacle", NOW), 10.0, places=3)

    def test_never_ok_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "t.sqlite3"
            _make_db(db, [("2026-07-05T19:50:00Z", "success", HR_DOWN)])
            self.assertIsNone(latest_source_ok_age_minutes(db, "hardrockbet", NOW))


class CheckAndAlertTests(unittest.TestCase):
    def _run(self, rows):
        pushes: list[tuple] = []
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "t.sqlite3"
            cfg = Path(d) / "config.json"
            cfg.write_text(json.dumps({"poll_minutes": 30, "ntfy_topic": "test-topic"}))
            _make_db(db, rows)
            alarmed = check_and_alert(
                config_path=cfg, db_path=db, now=NOW,
                push=lambda *a, **k: pushes.append((a, k)) or True,
            )
        return alarmed, pushes

    def test_fresh_all_sources_ok_does_not_alarm(self):
        alarmed, pushes = self._run([("2026-07-05T19:50:00Z", "success", ALL_OK)])
        self.assertFalse(alarmed)
        self.assertEqual(pushes, [])

    def test_stale_alarms_with_topic(self):
        alarmed, pushes = self._run([("2026-07-05T18:00:00Z", "success", ALL_OK)])  # 120m
        self.assertTrue(alarmed)
        self.assertEqual(len(pushes), 1)
        (topic, message), _kwargs = pushes[0][0], pushes[0][1]
        self.assertEqual(topic, "test-topic")
        self.assertIn("STALE", message)

    def test_no_success_alarms(self):
        alarmed, pushes = self._run([("2026-07-05T19:55:00Z", "failure")])
        self.assertTrue(alarmed)
        self.assertEqual(len(pushes), 1)
        self.assertIn("NO successful fetch", pushes[0][0][1])

    def test_dead_source_inside_green_pipeline_alarms(self):
        # Audit H1: poller fresh (success 10m ago) but HR failed for the whole
        # lookback -> per-source alarm fires and names hardrockbet.
        alarmed, pushes = self._run([
            ("2026-07-05T19:20:00Z", "success", HR_DOWN),
            ("2026-07-05T19:50:00Z", "success", HR_DOWN),
        ])
        self.assertTrue(alarmed)
        self.assertEqual(len(pushes), 1)
        self.assertIn("hardrockbet", pushes[0][0][1])

    def test_recently_recovered_source_does_not_alarm(self):
        alarmed, pushes = self._run([
            ("2026-07-05T19:20:00Z", "success", HR_DOWN),
            ("2026-07-05T19:50:00Z", "success", ALL_OK),  # HR back, 10m ago
        ])
        self.assertFalse(alarmed)
        self.assertEqual(pushes, [])


class DiagnosticsTests(unittest.TestCase):
    """Audit M8(b): failure of the alarm system itself must be visible."""

    def test_failed_push_prints_diagnostic(self):
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "t.sqlite3"
            cfg = Path(d) / "config.json"
            cfg.write_text(json.dumps({"poll_minutes": 30, "ntfy_topic": "test-topic"}))
            _make_db(db, [("2026-07-05T18:00:00Z", "success", ALL_OK)])  # stale
            buf = io.StringIO()
            with redirect_stdout(buf):
                alarmed = check_and_alert(
                    config_path=cfg, db_path=db, now=NOW,
                    push=lambda *a, **k: False,  # delivery fails
                )
        self.assertTrue(alarmed)
        self.assertIn("ALERT PUSH FAILED", buf.getvalue())

    def test_successful_push_prints_nothing(self):
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "t.sqlite3"
            cfg = Path(d) / "config.json"
            cfg.write_text(json.dumps({"poll_minutes": 30, "ntfy_topic": "test-topic"}))
            _make_db(db, [("2026-07-05T18:00:00Z", "success", ALL_OK)])  # stale
            buf = io.StringIO()
            with redirect_stdout(buf):
                check_and_alert(config_path=cfg, db_path=db, now=NOW,
                                push=lambda *a, **k: True)
        self.assertEqual(buf.getvalue(), "")

    def test_main_internal_failure_prints_and_never_raises(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch

        import tools.liveness_check as lc

        buf = io.StringIO()
        with patch.object(lc, "check_and_alert", side_effect=RuntimeError("db locked")), \
             redirect_stdout(buf):
            lc.main()  # must not raise
        self.assertIn("INTERNAL FAILURE", buf.getvalue())
        self.assertIn("db locked", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
