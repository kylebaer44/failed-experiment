from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_CONFIG = {
    "bankroll": 500.0,
    "flat_stake": 5.0,
    "ev_threshold": 0.02,
    "poll_minutes": 10,
    "sport": "baseball_mlb",
    "trade_stake": 25.0,
    "min_lock_pct": 0.015,
    "min_lock_abs": 1.50,
    "per_trade_cap_pct": 0.20,
    "max_concurrent_pct": 0.60,
    "veto_tolerance": -0.005,
    "bonus_conversion_floor": 0.60,
    "rebalance_band_pct": 0.35,
    "fast_poll_seconds": 60,
    "fast_flag_ttl_minutes": 15,
    "fast_max_flagged": 3,
    "fast_requests_per_hour": 120,
    "fast_requests_per_day": 240,
    "ntfy_topic": "",
    "odds_source": "oddsapi",
    "odds_source_fallback": "oddsapi",
}


@dataclass(frozen=True)
class Config:
    bankroll: float
    flat_stake: float
    ev_threshold: float
    poll_minutes: int
    sport: str
    trade_stake: float = 25.0
    min_lock_pct: float = 0.015
    min_lock_abs: float = 1.50
    per_trade_cap_pct: float = 0.20
    max_concurrent_pct: float = 0.60
    veto_tolerance: float = -0.005
    bonus_conversion_floor: float = 0.60
    rebalance_band_pct: float = 0.35
    fast_poll_seconds: int = 60
    fast_flag_ttl_minutes: float = 15.0
    fast_max_flagged: int = 3
    fast_requests_per_hour: int = 120
    fast_requests_per_day: int = 240
    ntfy_topic: str = ""
    odds_source: str = "oddsapi"
    odds_source_fallback: str = "oddsapi"


# keys legal in config.json beyond DEFAULT_CONFIG: the nested localodds block
# is consumed by localodds.load_localodds_config, not this dataclass
_EXTRA_KNOWN_KEYS = {"localodds"}


def load_config(path: str | Path = "config.json") -> Config:
    values: dict[str, Any] = dict(DEFAULT_CONFIG)
    config_path = Path(path)
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if not isinstance(loaded, dict):
            raise ValueError("config file must contain a JSON object")
        # audit L14: a typo'd key used to be ignored silently (the intended
        # override then quietly ran on the default). Warn — never raise.
        unknown = sorted(set(loaded) - set(DEFAULT_CONFIG) - _EXTRA_KNOWN_KEYS)
        if unknown:
            print(f"config: ignoring unknown key(s) in {config_path}: "
                  f"{', '.join(unknown)}", file=sys.stderr)
        values.update(loaded)

    return Config(
        bankroll=float(values["bankroll"]),
        flat_stake=float(values["flat_stake"]),
        ev_threshold=float(values["ev_threshold"]),
        poll_minutes=int(values["poll_minutes"]),
        sport=str(values["sport"]),
        trade_stake=float(values["trade_stake"]),
        min_lock_pct=float(values["min_lock_pct"]),
        min_lock_abs=float(values["min_lock_abs"]),
        per_trade_cap_pct=float(values["per_trade_cap_pct"]),
        max_concurrent_pct=float(values["max_concurrent_pct"]),
        veto_tolerance=float(values["veto_tolerance"]),
        bonus_conversion_floor=float(values["bonus_conversion_floor"]),
        rebalance_band_pct=float(values["rebalance_band_pct"]),
        fast_poll_seconds=int(values["fast_poll_seconds"]),
        fast_flag_ttl_minutes=float(values["fast_flag_ttl_minutes"]),
        fast_max_flagged=int(values["fast_max_flagged"]),
        fast_requests_per_hour=int(values["fast_requests_per_hour"]),
        fast_requests_per_day=int(values["fast_requests_per_day"]),
        ntfy_topic=str(values["ntfy_topic"]),
        odds_source=str(values["odds_source"]),
        odds_source_fallback=str(values["odds_source_fallback"]),
    )


def require_api_key(env_name: str = "ODDS_API_KEY") -> str:
    api_key = os.environ.get(env_name)
    if not api_key:
        raise RuntimeError(f"{env_name} is not set")
    return api_key
