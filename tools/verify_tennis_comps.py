"""Read-only probe: are post-Wimbledon tour stops listed yet, and do their
labels classify?

Defuses the Plan D accrual-stall risk (docs/status/plan_d_phase0_findings.md):
the tennis classifiers fail closed, so if Hard Rock's tour-stop compName
format differs from the ASSUMED "ATP <City>" / "WTA <City>" pattern
(tennis.classify_hr_comp), tennis collection silently stops when Wimbledon
ends. Run this daily from ~2026-07-11 until the week-of-07-13 stops appear,
then extend the classifier with the OBSERVED format if needed.

Exactly two read-only requests, the same public endpoints the collector
polls: one Hard Rock GraphQL POST (TENNIS events) and one Pinnacle guest-API
GET (sport-33 leagues). No auth, no credentials, no writes, no placements.

Exit code (audit M7, 2026-07-07 — "nonzero = act"):
  0  both venues probed, every comp/league classified or known noise
  1  an UNKNOWN comp/league appeared (extend the classifier), OR a venue was
     unreachable (verification blocked — retry tomorrow)
Each venue is probed independently: one venue failing (e.g. Hard Rock 403s)
no longer hides the other's results.

Run:  py -3 tools/verify_tennis_comps.py
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests

import localodds as L
import tennis as T


def probe_hardrock() -> list[str]:
    """Print every Hard Rock TENNIS comp with its classification; return the
    UNKNOWN (unclassified, non-noise) comp names."""
    req = {"timeout": 30, "headers": {"User-Agent": L._UA}}
    variables = {
        "channel": "INTERNET", "segment": "XX", "region": "us",
        "language": "enus", "sports": ["TENNIS"],
    }
    events = L._hardrock_events(
        requests, "https://api.hardrocksportsbook.com/java-graphql/graphql",
        req, variables)
    comps: dict[str, Counter] = {}
    for ev in events:
        comp = str(ev.get("compName"))
        cls = T.classify_hr_comp(comp) or ("noise" if T._denied(comp) else "UNKNOWN")
        comps.setdefault(comp, Counter())[cls] += 1
    print(f"== Hard Rock TENNIS: {len(events)} events, {len(comps)} comps ==")
    unknown = []
    for comp in sorted(comps):
        cls = next(iter(comps[comp]))
        n = sum(comps[comp].values())
        print(f"  {comp!r:55s} -> {cls:12s} ({n} events)")
        if cls == "UNKNOWN":
            unknown.append(comp)
    _print_unknown_block("Hard Rock comps", "tennis.classify_hr_comp", unknown)
    return unknown


def probe_pinnacle() -> list[str]:
    """Print every Pinnacle sport-33 league with its classification; return
    the UNKNOWN (unclassified, non-noise) league names."""
    req = {
        "timeout": 30,
        "headers": {
            "User-Agent": L._UA,
            "X-API-Key": L.PINNACLE_GUEST_KEY,
            "Referer": "https://www.pinnacle.com/",
        },
    }
    leagues = L._pinnacle_get(
        requests,
        "https://guest.api.arcadia.pinnacle.com/0.1/sports/33/leagues?all=false",
        req)
    print(f"\n== Pinnacle sport-33 active leagues: {len(leagues)} ==")
    unknown = []
    for lg in sorted(leagues, key=lambda x: str(x.get("name"))):
        name = str(lg.get("name"))
        cls = T.classify_pinnacle_league(name) or ("noise" if T._denied(name) else "UNKNOWN")
        print(f"  {name!r:55s} -> {cls:12s} (matchups={lg.get('matchupCount', '?')})")
        if cls == "UNKNOWN":
            unknown.append(name)
    _print_unknown_block("Pinnacle leagues", "tennis.classify_pinnacle_league", unknown)
    return unknown


def _print_unknown_block(what: str, classifier: str, unknown: list[str]) -> None:
    if unknown:
        print(f"\n  !! UNRECOGNIZED {what} (not noise, not classified — these are")
        print(f"  !! the accrual-stall signature; extend {classifier}")
        print("  !! with the observed format + tests):")
        for label in unknown:
            print(f"  !!   {label!r}")
    else:
        print(f"\n  no unrecognized {what}: every listed label is classified or noise.")


def main() -> int:
    unknown_total = 0
    blocked: list[str] = []
    for venue, probe in (("Hard Rock", probe_hardrock), ("Pinnacle", probe_pinnacle)):
        try:
            unknown_total += len(probe())
        except Exception as exc:  # noqa: BLE001 - one venue down must not hide the other
            blocked.append(venue)
            print(f"\n!! {venue} UNREACHABLE ({exc})")
            print(f"!! — comp verification blocked for {venue}, retry tomorrow")

    print("\nRead-only probe complete. If a week-of-07-13 tour stop appears above")
    print("with cls UNKNOWN, the classifier needs the observed format (fail-closed")
    print("extension + fixture test) BEFORE tennis accrual can continue post-Wimbledon.")
    if unknown_total or blocked:
        reasons = []
        if unknown_total:
            reasons.append(f"{unknown_total} UNKNOWN label(s)")
        if blocked:
            reasons.append(f"{', '.join(blocked)} unreachable")
        print(f"RESULT: ACT ({'; '.join(reasons)}) -> exit 1")
        return 1
    print("RESULT: clean -> exit 0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
