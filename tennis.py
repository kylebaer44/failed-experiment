"""Main-tour tennis (ATP / WTA singles) shared helpers.

Pure, dependency-free logic shared by the pre-game feed (``localodds.py``) and
the live collector (``livecollect.py``): fail-closed player-name resolution and
main-tour-vs-noise tier classification. Nothing here does I/O.

Why exact-full-name resolution (GATE 0 finding, 2026-07-06, see
``docs/status/tennis_gate0_findings.md``): both Pinnacle (guest API, sport 33)
and Hard Rock (betSync sport "TENNIS") emit FULL player names for main-tour
singles ("Jannik Sinner", "Felix Auger-Aliassime") — the abbreviated
"Zverev A." form does not occur on either feed. So the cross-book join is
exact normalized-full-name identity: no fuzzy matching, no last-name+initial
expansion, no curated registry. Fail-closed by construction —

  * a name that differs across books in ANY letter simply never joins (that
    match is seen per-book but produces no cross-book pair, hence no edge);
  * doubles ("A / B" pairs), abbreviated/initialed forms, derivative entries
    ("Jannik Sinner (Games)") and empty rows resolve to ``None`` (skipped);
  * same-LAST-name players (Alexander vs Mischa Zverev) are safe because the
    full names differ; identical full names would collide only if two distinct
    main-tour players shared an entire normalized name on the same day, which
    the adapters additionally guard against by dropping colliding pair keys.

A wrong player pairing would fabricate an edge against real money, so every
unresolvable case must return ``None`` — never a guess.
"""

from __future__ import annotations

import unicodedata


TENNIS_SPORT_KEYS = ("tennis_atp", "tennis_wta")


def is_tennis(sport_key: str) -> bool:
    return sport_key in TENNIS_SPORT_KEYS


# Tiers that are never main tour. Matched case-insensitively as substrings of
# the book's competition / league label. "125" catches both Pinnacle's
# "WTA 125K Newport" and Hard Rock's "WTA125 Newport"; "qual" catches
# "Qualifiers" / "Qual." (main-DRAW matches only — Kalshi lists no qualifying).
_TIER_DENY = (
    "doubles", "challenger", "itf", "utr", "125", "qual",
    "boys", "girls", "junior", "wheelchair", "legends", "mixed", "exhibition",
)


def _denied(label: str) -> bool:
    lowered = label.lower()
    return any(term in lowered for term in _TIER_DENY)


def classify_hr_comp(comp: str | None) -> str | None:
    """Map a Hard Rock ``compName`` to a tennis sport key, or None (= skip).

    Observed live 2026-07-06: majors are "<Major> Men's/Women's Singles"
    ("Wimbledon Men's Singles", "US Open Women's Singles"); noise is
    "Challenger <city>", "Challenger Qual. <city>", "ITF Men/Women <city>",
    "WTA125 <city>", "UTR Pro Tennis Series <...>", "... Doubles". Regular
    tour stops are ASSUMED to be "ATP <City>" / "WTA <City>" (not observable
    during Wimbledon; re-verify when the tour resumes) — an unrecognized comp
    fails closed here, costing coverage, never correctness.
    """
    if not comp:
        return None
    label = str(comp).strip()
    if _denied(label):
        return None
    lowered = label.lower()
    # order matters: "women's singles" contains the substring "men's singles"
    if "women's singles" in lowered:
        return "tennis_wta"
    if "men's singles" in lowered:
        return "tennis_atp"
    if lowered.startswith("atp "):
        return "tennis_atp"
    if lowered.startswith("wta "):
        return "tennis_wta"
    return None


def classify_pinnacle_league(league_name: str | None) -> str | None:
    """Map a Pinnacle tennis league name to a tennis sport key, or None.

    Observed live 2026-07-06 (sport id 33): league ids churn per ROUND
    ("ATP Wimbledon - R16" / "ATP Wimbledon - QF" are different ids), so
    classification is by NAME: main tour = "ATP <event>" / "WTA <event>";
    noise = "ATP Challenger <city>", "ITF Men/Women <city>", "WTA 125K/125k
    <city>", "... Doubles", "... Qualifiers".
    """
    if not league_name:
        return None
    label = str(league_name).strip()
    if _denied(label):
        return None
    lowered = label.lower()
    if lowered.startswith("atp "):
        return "tennis_atp"
    if lowered.startswith("wta "):
        return "tennis_wta"
    return None


def resolve_player(name: str | None) -> str | None:
    """Resolve a book's player label to the canonical identity, fail-closed.

    Returns the canonical form (title-cased, diacritics folded, punctuation
    dropped — "Jan-Lennard Struff" -> "Jan Lennard Struff") used as BOTH the
    team-code and the display name for tennis, or ``None`` when the label is
    not confidently a single full player name:

      * empty / missing
      * doubles pairs ("Harri Heliovaara / Henry Patten", "S. Hunter/C. Mcnally")
      * parenthetical derivative entries ("Jannik Sinner (Games)")
      * abbreviated forms ("Zverev A.", "A. Zverev") — any single-letter token
      * fewer than two name tokens
    """
    if not name:
        return None
    raw = str(name).strip()
    if not raw or "/" in raw or "(" in raw or ")" in raw:
        return None
    folded = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    # apostrophes elide rather than split: "O'Connell" is one token
    # ("Oconnell"), not an abbreviated single letter + "Connell". Every feed
    # (HR, Pinnacle, Kalshi yes_sub_title) writes the apostrophe, so the fold
    # stays consistent across books.
    folded = folded.replace("'", "")
    cleaned = "".join(ch if ch.isalpha() else " " for ch in folded)
    tokens = cleaned.split()
    if len(tokens) < 2 or any(len(t) == 1 for t in tokens):
        return None
    return " ".join(t.capitalize() for t in tokens)


def pinnacle_singles_matchup(mu: dict) -> tuple[str, str, str] | None:
    """Classify a Pinnacle matchup: main-tour singles -> (sport_key, home
    canonical, away canonical); anything else -> None.

    Tennis matches are ``type="matchup"``, ``units="Sets"`` (NOT the team
    sports' "Regular"; "Games" units are derivative children and "Place 1st"
    specials are outrights). Does NOT inspect live/parent status — the
    pre-game feed and the live reader apply their own opposite filters.
    """
    if mu.get("type") != "matchup" or mu.get("units") != "Sets":
        return None
    sport_key = classify_pinnacle_league((mu.get("league") or {}).get("name"))
    if sport_key is None:
        return None
    parts = mu.get("participants") or []
    if len(parts) != 2 or {p.get("alignment") for p in parts} != {"home", "away"}:
        return None
    by_align = {p.get("alignment"): p.get("name") for p in parts}
    home = resolve_player(by_align.get("home"))
    away = resolve_player(by_align.get("away"))
    if not home or not away or home == away:
        return None
    return sport_key, home, away


# parsed by hand like matching.py: strptime's %b is locale-dependent
_KALSHI_MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}


def _kalshi_event_date(event_ticker: str) -> str | None:
    """ISO date from a Kalshi tennis event ticker's YYMONDD token, or None.

    Grammar confirmed on all 3,854 live KXATPMATCH/KXWTAMATCH markets
    (docs/status/tennis_gateb_findings.md): <SERIES>-<YYMONDD><CODES>. The
    token is the US-Eastern date of the ORIGINALLY SCHEDULED start (a
    postponed match keeps its original token). CAVEAT (observed 2026-07-07,
    audit M2 — comment-only correction; the matcher is frozen mid-Plan-D):
    this does NOT always match how the collector dates its games. When a
    suspended match resumes and the source venue re-dates its commence time
    (Zverev–Lehecka, Wimbledon curfew: event_key date flipped 07-06→07-07 at
    resumption), the collector's eastern_date moves while the Kalshi token
    keeps the original date — the resumed day's rows then fail to pair here
    (fail-closed coverage loss, never a wrong pairing).
    """
    _, sep, token = str(event_ticker or "").partition("-")
    if not sep or len(token) < 7:
        return None
    month = _KALSHI_MONTHS.get(token[2:5].upper())
    if month is None:
        return None
    try:
        year, day = 2000 + int(token[:2]), int(token[5:7])
        return f"{year:04d}-{month:02d}-{day:02d}"
    except ValueError:
        return None


def match_kalshi_markets(
    home: str | None,
    away: str | None,
    eastern_date: str,
    markets: list[dict],
) -> dict[str, tuple[str, str]] | None:
    """Fail-closed Kalshi pairing for one tennis match. I/O-free.

    Given the two CANONICAL player identities (from ``resolve_player``), the
    match's US-Eastern date, and one series' open markets, return
    ``{canonical_player: (market_ticker, "yes")}`` for both players — the
    market whose YES pays if that player wins — or ``None``. This is a
    MEASUREMENT path (the isolated live collector's gate-b depth read); it is
    deliberately not part of ``matching.match_game``, whose team-code path and
    lock-pipeline callers stay sentinel-blocked for tennis.

    Identity comes from each market's ``yes_sub_title`` (the full player name;
    ``rules_primary`` opens "If <yes_sub_title> wins ..." on 3,852/3,852 live
    markets) resolved through the same exact-full-name ``resolve_player`` the
    odds feeds use. The opaque ticker player-codes (variable length, digit
    disambiguators like "BLA2") are never decoded — they proved underivable.

    Returns None (never guesses) on: no same-date event resolving to exactly
    this pair; TWO same-date events resolving to this pair; an event with
    other than 2 markets, an unresolvable/duplicate ``yes_sub_title``, a
    missing ticker, or a ``rules_primary`` that does not name that market's
    own ``yes_sub_title`` (side-semantics integrity check); and on any
    malformed same-date event that touches either requested player (it could
    be a competing listing of this match, so it poisons the lookup).
    """
    if not home or not away or home == away:
        return None
    want = {home, away}
    by_event: dict[str, list[dict]] = {}
    for market in markets or []:
        event_ticker = str(market.get("event_ticker") or "")
        if _kalshi_event_date(event_ticker) != eastern_date:
            continue
        by_event.setdefault(event_ticker, []).append(market)

    matched: dict[str, tuple[str, str]] | None = None
    for group in by_event.values():
        players: dict[str, tuple[str, str]] = {}
        clean = len(group) == 2
        touches_pair = False
        for market in group:
            raw = str(market.get("yes_sub_title") or "")
            player = resolve_player(raw)
            ticker = str(market.get("ticker") or "")
            if player in want:
                touches_pair = True
            if (
                player is None
                or not ticker
                or player in players
                or raw not in str(market.get("rules_primary") or "")
            ):
                clean = False
                continue
            players[player] = (ticker, "yes")
        if clean and set(players) == want:
            if matched is not None:
                return None  # two same-date events claim this pair: ambiguous
            matched = players
        elif touches_pair and not clean:
            # a MALFORMED same-date event involving one of these players could
            # be a competing listing of this match whose other side we cannot
            # read — refuse to pair at all this pass. (A clean, fully-resolved
            # event for a DIFFERENT pair — the same player's other match on a
            # rain-backlog day — does not poison.)
            return None
    return matched


def hardrock_singles_event(ev: dict) -> tuple[str, str, str] | None:
    """Classify a Hard Rock betSync event: main-tour singles -> (sport_key,
    home canonical, away canonical); anything else -> None.

    Hard Rock lists the player Pinnacle calls home at position 0 and away at
    position 1 (verified on every co-listed match, GATE 0). Tournament-winner
    outrights live in the same comps but have empty participants, so they
    fail the two-participant requirement.
    """
    sport_key = classify_hr_comp(ev.get("compName"))
    if sport_key is None:
        return None
    parts = {p.get("position"): p.get("name") for p in ev.get("participants") or []}
    if set(parts) != {0, 1}:
        return None
    home = resolve_player(parts.get(0))
    away = resolve_player(parts.get(1))
    if not home or not away or home == away:
        return None
    return sport_key, home, away
