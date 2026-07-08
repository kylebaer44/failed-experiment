# Tennis gate-(b) unlock — Kalshi matcher GATE 0 findings (2026-07-06)

Live probe run 2026-07-06 to decide whether the tennis Kalshi player-code
matcher can be built fail-closed, unlocking gate (b) orderbook-depth
measurement for `tennis_atp` / `tennis_wta` in the isolated read-only
collector. Companion to `docs/status/tennis_gate0_findings.md` (the tennis
addition itself, commit `1b6bb2e`). All Kalshi access was READ-ONLY market
data (`/markets`, `/markets/{t}/orderbook`).

**VERDICT: VIABLE — and safer than the ticker-prefix problem suggested.**
Kalshi match markets carry the **full player name** in `yes_sub_title`, so the
matcher keys on exact canonical full-name identity through the existing
`tennis.resolve_player` — the ticker prefixes never need to be decoded.
Concrete counts below; every claim marked confirmed was observed on the live
pull (16 open + 3,838 settled markets = **3,854 total**).

## A. Ticker grammar (confirmed empirically, whole corpus)

`<SERIES>-<YYMONDD><CODE1><CODE2>-<SIDECODE>`, event ticker =
`<SERIES>-<YYMONDD><CODE1><CODE2>`. Verified against a strict regex on all
3,854 markets: **0 non-conforming**.

- **Date token** `YYMONDD` = the US-Eastern date of the *originally scheduled*
  start: matches the Eastern date of `occurrence_datetime` on 3,818/3,852
  (99.1%); the 34 mismatches (17 events) are **postponements/reschedules** —
  the token keeps the original date while `occurrence_datetime` moves. So an
  exact-date matcher misses a resumed postponed match (coverage loss, fail
  closed), never mispairs.
- **Player codes are NOT derivable from names.** Usually the first 3 letters
  of the last name, but observed: `KWON` (4 letters, Soonwoo Kwon), `DEJ`
  (Jesper De Jong), `OCO` (Christopher O'Connell), `SAI` (Sanchez Izquierdo),
  `MAN` (Moreno de Alboran), and **`BLA2`** — Kalshi disambiguates its own
  prefix collisions with a digit (`26JUN22BLABLA2-BLA2`). Pair-token lengths
  seen: 5 (42), 6 (3,798), 7 (14); side-code lengths 2/3/4. Conclusion:
  **prefix decoding is rejected as the resolution mechanism** — it would be
  guessing. The codes are treated as opaque.
- **The real identity carrier is `yes_sub_title`** (full player name, e.g.
  "Jan-Lennard Struff"), present on every market. `tennis.resolve_player`
  accepts 3,849/3,854 — the only rejections are 5 markets for one player,
  "Christopher O'Connell" (the apostrophe folds to a single-letter token).
  Fixed in this change (apostrophes now elide: → "Christopher Oconnell");
  both odds feeds fold identically, so this was pure coverage loss, never a
  mispairing risk.
- **No doubles, qualifiers, or non-match markets** exist in either series
  (0 in the whole corpus). The series are main-draw singles only.

## B. Resolvability + collisions (confirmed)

- **Live slate:** all **16 open markets (8 events)** resolve uniquely through
  `resolve_player`; every event has exactly 2 markets with distinct canonical
  players; all 8 (canonical pair, Eastern date) keys match today's HR/Pinnacle
  match pool exactly (the two Wednesday WTA QFs match HR's date 07-08; note
  Pinnacle posted those with an 07-07 placeholder start — the matcher keys on
  the collector's per-game Eastern date, and at in-play time both venues
  converge on the actual day).
- **Corpus collision scan:** across all ~1,927 events, **0 instances** of two
  same-date events in a series sharing the same canonical player pair. If one
  ever occurs, it is **detectable by construction** (group candidate events by
  pair+date, require exactly one) and the matcher returns None for all copies.
- **Structural invariants held corpus-wide:** every event has exactly 2
  markets (1,927/1,927) and no event's two markets share a `yes_sub_title`.

## C. Side mapping (confirmed)

`yes_sub_title` names the player whose win resolves that market's YES:
`rules_primary` begins `"If <yes_sub_title> wins …"` on **3,852/3,852** markets
(both series, open + settled). The matcher additionally verifies the
`yes_sub_title` appears in that market's `rules_primary` as a cheap integrity
check, so a silent semantic change in the feed degrades to no-pair (absent),
never to a reversed hedge side.

## D. HR comp re-verification (deferred — nothing listed yet)

Enumerated all 37 compNames in HR's TENNIS feed including future-dated events:
**no post-Wimbledon ATP/WTA tour stops are listed yet** (week-of-2026-07-13
events absent; the only future main-tour entries are the US Open outrights,
Sept 5–6, which classify correctly and are skipped as outrights by the empty-
participant rule). The assumed "ATP <City>" / "WTA <City>" tour-stop comp
format therefore **remains unverified**; the classifier stays fail-closed
(unknown comps are skipped + debug-logged). Re-check live when the tour
resumes ~2026-07-13.

## What was built on this verdict (Phase 1)

`tennis.match_kalshi_markets(home, away, eastern_date, markets)` — I/O-free,
unit-testable, returns `{canonical_player: (market_ticker, "yes")}` for both
players or **None**. It returns None on: a candidate event count ≠ 1 for the
(pair, date) key; an event with ≠ 2 markets; any unresolvable or duplicate
`yes_sub_title`; a resolved pair ≠ the requested pair; a malformed/undated
event ticker; date mismatch; or a `rules_primary` that does not name the
market's own `yes_sub_title`. `livecollect.read_kalshi_live` uses it for
tennis sports only, reading the series from **`kalshi_series_actual`** —
the measurement-only unlock. The shared `kalshi_series` sentinel and the
`settlement_verified:false` guard are untouched, so the Model-B lock pipeline
(`locks.py`) stays exactly as blocked as before.

## Owner settlement brief (evidence pulled 2026-07-06 — decision is the owner's)

Actual `rules_primary` / `rules_secondary` from the live markets (identical
phrasing across KXATPMATCH and KXWTAMATCH):

> **rules_primary:** "If <player> wins the <X> vs <Y> professional tennis
> match in the <tournament/round> **after a ball has been played**, then the
> market resolves to Yes."
>
> **rules_secondary:** "… If the match does not occur (signaled by a ball
> being played) due to a player injury, walkover, forfeiture, or any other
> cancellation (all before the match starts), the market will **resolve to a
> fair price** in accordance with the rules. If this match is postponed or
> delayed, the market will **remain open** and close after the rescheduled
> match has finished (within two weeks)."

### Hard Rock side — AUTHORITATIVE (owner-provided HR Section 8, 2026-07-06)

The owner supplied the actual Hard Rock in-app tennis
house rules, Section 8. This SUPERSEDES an earlier Claude web-research note that
claimed HR voids with no completion threshold — that was WRONG for this book. The
authoritative HR Money Line rule on retirement has a **one-completed-set
threshold**:

> "In case of retirement, defaulting or disqualification of any player during a
> match: **Money Line wagers: If the first set has been completed, the player
> advancing to the next round will be graded as win. The player not advancing
> will be graded as loss.** If the first set has not been completed, all Money
> Line bets will be cancelled."
>
> Suspension/delay: "In case of any delay in the start of an event or a
> suspension (rain, darkness etc.) **all markets remain ungraded, and all bets
> will be graded after the event is resumed and completed.**"

**Corrected divergence (narrower than first reported):**

| Retirement timing | Hard Rock (Section 8) | Kalshi (pulled) | Hedge outcome |
|---|---|---|---|
| **After 1st set completed** | advancing player = **win** | advancing player settles **Yes** | ✅ **agree — hedge holds** |
| **Before 1st set completes** (ball played) | Money Line **cancelled** (refund) | advancing player settles **Yes** | ⚠️ HR refunds, Kalshi pays → **naked Kalshi leg** |
| Pre-match walkover (no ball played) | cancelled / futures rules | "fair price" | minor mismatch |
| Suspension / rain / darkness | graded after resume + completion | market open up to 2 weeks | ✅ compatible if it resumes within ~2 weeks |

So the naked-leg exposure is confined to **retirements before the first set
completes** — most tennis retirements occur later, and those are hedge-safe
(both venues pay the advancing player). Postponements: our exact-date Kalshi
matcher drops a resumed match (coverage loss, never a mispair); HR holds the bet
until completion, so this is a data-coverage gap, not a settlement mismatch.

**OWNER DECISION (2026-07-06): risk ACCEPTED.** The owner reviewed the Section 8
rules above and explicitly accepted the residual pre-first-set retirement tail.
`settlement_verified` is therefore set **true** for `tennis_atp` / `tennis_wta`.

**This verifies settlement; it does NOT enable trading.** Trading tennis remains
OFF and requires separate, deliberate steps the owner has NOT authorized here:
`kalshi_series` stays the `*_UNVERIFIED_DO_NOT_PAIR` sentinel (so the Model-B
lock pipeline still computes no tennis locks), and `stage` stays `shadow`. The
live gate-(b) depth measurement is settlement-independent and was already
running regardless of this flag.
