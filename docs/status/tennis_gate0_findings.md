# Tennis GATE 0 findings — Pinnacle referee test (2026-07-06)

Live probe run 2026-07-06 (Wimbledon QF week) to decide whether main-tour
tennis (ATP/WTA singles) can be added as a shadow measurement sport. GATE 0
question: does Pinnacle referee the same main-tour matches Hard Rock lists,
and can the two players be resolved to a common identity fail-closed?

**VERDICT: VIABLE.** Every main-tour singles match listed by BOTH books paired
exactly by normalized full name — 7 of 7, 0 ambiguous, 0 mispaired. Details
and concrete counts below. All facts marked confirmed were observed live on
the 2026-07-06 slate; assumptions are labeled.

## A. Pinnacle tennis API shape (confirmed live)

- Tennis is **sport id 33** (`GET /0.1/sports`, name "Tennis", 108 matchups).
- The prior session's "0 leagues" was a filter artifact: `GET
  /0.1/sports/33/leagues?all=false` returns **24 active leagues** (only
  leagues with `matchups > 0`); `all=true` returns 21,433 historical shells.
- **League ids are per-tournament AND per-round** ("ATP Wimbledon - R16" id
  3334, "ATP Wimbledon - QF" id 3332, "WTA Wimbledon - QF" id 3820...), so the
  static single `pinnacle_league` id model the team sports use cannot work —
  ids churn every round.
- **The correct fetch shape is sport-level** (confirmed working):
  - `GET /0.1/sports/33/matchups?brandId=0` → 187 matchups (~0.5 MB)
  - `GET /0.1/sports/33/markets/straight` → 2,127 markets (~1.1 MB), of which
    99 are `type=moneyline, period=0`, keyed by `matchupId` exactly like the
    per-league endpoint.
- **Real tennis matches are `type="matchup"`, `units="Sets"`** (NOT
  `"Regular"` — the team-sport `units=="Regular"` filter drops all of tennis):
  - Pre-game main draw: top-level (`parentId=None`), 2 participants with
    `home`/`away` alignments, period-0 moneyline present.
  - **In-play: the live match is a CHILD matchup** (`parentId` set → a parent
    grouping node, `isLive=true`, `status="started"`) that still carries
    `units="Sets"`, full-name participants, and a live period-0 moneyline
    (observed in-play: Dimitrov -721 / Fery +513). Same child-nesting pattern
    NBA Summer League had. Derivative children are `units="Games"` and
    participant names carry a "(Games)" suffix.
  - Doubles matchups look identical but participants are "A / B" pairs
    (slash-joined) and the league name contains "Doubles" — both detectable.
  - `state` was `{}` on live tennis matchups — no score/clock context via this
    endpoint (the live collector's period/clock/score fields will be None).
- **Player-name form: FULL NAMES** — "Jannik Sinner", "Alexander Zverev",
  "Felix Auger-Aliassime", "Jan-Lennard Struff". The feared abbreviated
  "Zverev A." form does NOT appear anywhere in the guest-API tennis feed
  (matchups or markets). Abbreviation risk was a false alarm.
- Main tour is distinguishable from noise by league name: main = `ATP <event>`
  / `WTA <event>`; noise = "ATP Challenger …", "ITF Men/Women …", "WTA 125K
  …", "UTR …", "… Doubles", "… Qualifiers".

## B. Hard Rock tennis (confirmed live)

- betSync sport key `"TENNIS"` → 89 events. `compName` cleanly separates
  tiers: main tour on today's slate = "Wimbledon Men's Singles" / "Wimbledon
  Women's Singles" (+ far-future "US Open Men's/Women's Singles" outrights);
  noise = "Challenger <city>", "Challenger Qual. <city>", "ITF Men/Women
  <city>", "WTA125 <city>", "UTR Pro Tennis Series <…>", "Wimbledon
  Men's/Women's/Mixed Doubles".
- **Player-name form: FULL NAMES** in singles ("Jiri Lehecka vs Alexander
  Zverev"), position 0 = the player Pinnacle calls **home**, position 1 = away
  (verified on all 5 co-listed matches). Doubles use abbreviated slash pairs
  ("S. Hunter/C. Mcnally") — skippable by the "/" alone.
- **Moneyline is the standard shape**: `TENNIS:FT:ML`, `subtype="M"`, 2
  selections, state OPEN, prices via the shared root ladder — the existing
  `_hardrock_moneyline` filter works unchanged.
- Tournament-winner outrights live in the SAME comps ("Wimbledon 2026",
  `TENNIS:FT:OTW`/`TBIS`) but have **empty participants** — naturally skipped.
- ASSUMED (not observable during Wimbledon): regular tour-stop comp names
  follow "ATP <City>" / "WTA <City>" (consistent with "WTA125 Newport" /
  "Challenger Newport" naming). Re-verify when the tour resumes the week of
  2026-07-13 (Bastad, Gstaad, Los Cabos...); unrecognized comps fail closed
  (skipped + debug log), so a naming surprise costs coverage, never
  correctness.

## C. The referee test (confirmed live, 2026-07-06 slate)

Main-tour singles with an open/priced full-match moneyline:

| venue | ATP | WTA | total |
|---|---|---|---|
| Hard Rock | 5 (2 in-play) | 4 | **9** |
| Pinnacle | 5 (2 in-play) | 2 | **7** |
| Kalshi (open match markets) | 5 | 4 | **9** |

- **Paired HR↔Pinnacle: 7 of 7 co-listed matches** — every match present on
  both books resolved by exact normalized-full-name equality (NFKD → ascii →
  lowercase → letters-only). **0 ambiguous, 0 mispaired, 0 same-last-name
  collisions.** In-play matches paired as cleanly as pre-game.
- The 2 unpaired HR matches (Kostyuk–Paolini, Noskova–Mertens, Wednesday QFs)
  are a **listing-lead-time gap, not a pairing failure**: Pinnacle had not
  posted Wednesday's matchups yet (the players appear only in its
  tournament-winner outright). Expected to pair when posted.
- **Kalshi lists exactly the HR slate**: KXATPMATCH 10 open markets = the 5
  ATP matches; KXWTAMATCH 8 = the 4 WTA matches. Ticker shape is
  `KXATPMATCH-26JUL06DIMFER-DIM`: date token `YYMONDD` (date format, like
  WNBA) + **3-letter last-name prefixes, listed-first player first** (DIMFER =
  Dimitrov/Fery) + `-CODE` per side. Player-coded, so the team-code
  `match_game` cannot pair it as-is; 3-letter last-name prefixes will collide
  eventually — Kalshi pairing stays sentinel-disabled (see decision docs).

## Fail-closed resolution mechanism (what C proves demonstrable)

Both books emit full names for main-tour singles, so resolution is **exact
normalized full-name identity** — not fuzzy matching, not last-name+initial
expansion, no curated registry needed for correctness. Fail-closed by
construction: a name that differs across books in ANY letter simply never
joins (the match is measured per-book but produces no cross-book edge — no
fabricated pairing possible); doubles ("/" in the name), outrights (no
participants), and noise tiers (comp/league-name deny-list) are skipped at the
source; a duplicate normalized pair key within one book's slate drops both
copies. Same-last-name collisions (Alexander vs Mischa Zverev) are safe
because the FULL names differ; two distinct main-tour players with identical
full normalized names on the same date is the residual risk and is treated as
the ambiguity case (skip) via the duplicate-key guard.

## Decision

GATE 0 **PASSES** → proceed to Phase 1 (shadow measurement wiring, two sport
keys `tennis_atp` / `tennis_wta`, Kalshi pairing sentinel-disabled,
settlement UNVERIFIED with retirement/walkover as owner-confirm item #1).
Raw probe responses were captured for fixtures.
