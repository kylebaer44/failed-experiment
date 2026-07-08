"""Unit tests for config loading hygiene (audit L14)."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from config import load_config


class UnknownKeyWarningTest(unittest.TestCase):
    def _load(self, payload: dict) -> tuple[object, str]:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text(json.dumps(payload), encoding="utf-8")
            buf = io.StringIO()
            with redirect_stderr(buf):
                cfg = load_config(p)
        return cfg, buf.getvalue()

    def test_typo_key_warns_and_still_loads_defaults(self):
        # a typo'd threshold used to be silently ignored — the intended
        # override then quietly ran on the default value
        cfg, err = self._load({"ev_treshold": 0.05})
        self.assertIn("unknown key(s)", err)
        self.assertIn("ev_treshold", err)
        self.assertEqual(cfg.ev_threshold, 0.02)  # default, not the typo value

    def test_known_keys_and_localodds_block_do_not_warn(self):
        cfg, err = self._load({"ev_threshold": 0.05, "localodds": {"cache_ttl_minutes": 20}})
        self.assertEqual(err, "")
        self.assertEqual(cfg.ev_threshold, 0.05)

    def test_repo_config_loads_without_warning(self):
        repo_cfg = Path(__file__).resolve().parents[1] / "config.json"
        buf = io.StringIO()
        with redirect_stderr(buf):
            load_config(repo_cfg)
        self.assertEqual(buf.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
