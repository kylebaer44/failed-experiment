# Adjacent money-making ideas + CLV backfill findings (2026-07-06)

Decision-support input for the 2026-07-20 bounded test. Two parts: (1) a
Fable 5 brainstorm of adjacent approaches (run 2026-07-06, key claims verified
by Claude against the repo), and (2) a first CLV backfill over the signals
already recorded in `odds.sqlite3`, run read-only the same day.

**This doc changes nothing about the bounded test.** The date (2026-07-20) and
the pre-committed criteria in `docs/status/bounded_final_test.md` stand. These
ideas are sequenced AFTER the decision; the backfill is diagnosis of
already-collected data, not a new instrument, and CLV is not a decision
criterion.

## Part 1 — Fable brainstorm (shortlist)

Full wide list was 15 ideas; the four that survived Fable's own scrutiny, each
with a cheap falsifiable first test. Verified claims are marked; everything
else is Fable's ASSUMED/UNKNOWN labeling.

### A. Promo engine (top earner candidate)
HR promos are priced above fair by construction — the edge is HR's marketing
budget, not a mispriced market. Hedge on Kalshi when the boost is large enough
to clear the ~8¢ friction; bet straight when small. Reuses the de-vig engine
and `hedge.py` conversion math (`bonus_conversion_floor: 0.6` — verified,
`config.json`). Avoids gate-(b), Over-Ask, and the lock floor; softened
account risk (promo-eligibility removal rather than limiting — ASSUMED).
**First test (post-decision):** log every promo offered for 14 days; compute
modeled EV with existing de-vig. PASS ≥ $50 modeled EV / 14 days; FAIL < $25.
**Kill:** two consecutive sub-$25 windows, or promo eligibility visibly cut.
Note: B3 of the bounded test is already a one-shot version of this idea.

### B. Kalshi futures vs Pinnacle outrights
Thin, slow, retail-driven Kalshi futures vs a Pinnacle-outrights de-vig
referee; less pro-MM competition than game markets (ASSUMED). Zero HR
exposure. **First test:** probe Pinnacle outrights availability, then 7 days
polling both venues. PASS ≥ 3 distinct futures priced ≥ 4¢ from fair net of
fee; FAIL < 2 or no Pinnacle outrights via the guest API.
**Kill:** observed gaps sit inside fee+spread.

### C. Unhedged HR value betting, CLV-gated
Take the finder's 2–5¢ deviations straight at flat micro-stakes — rational
because the measured hedge cost (~8¢) exceeds the edge (~3¢), so insurance is
the wrong buy. Fastest-limited strategy there is; bounded harvest, not a
stream. **First test:** the CLV backfill below (free, existing data).
PASS mean CLV ≥ +1.5% over ≥ 100 distinct signals; FAIL CLV ≤ 0.
**Kill:** CLV ≤ 0 — which would also retroactively explain both models'
failures (the finder never had an edge).

### D. Slow-window Kalshi tennis trading
Trade liquid Kalshi ATP books ($100k–$455k/side — verified,
`tennis_gateb_findings.md`) only in frozen game-states (changeovers, set
breaks) where latency doesn't decide. Two edges: reversion-to-Pinnacle-fair,
and the settlement rules asymmetry (Kalshi pays the advancing player Yes on
any post-first-ball retirement — verified from the pulled rules; retail sells
an injured leader's contract fearing a void). Avoids every HR wall; zero
account risk on Kalshi. **First test:** replay live_probe's synchronized
Pinnacle-fair + Kalshi depth ticks from the accruing tennis data. PASS:
deviations ≥ 1.5¢ net of fee ≥ 1×/match in stable states, reverting ≥ 60% of
the time. **Kill:** replay shows Kalshi leads Pinnacle on tennis (deviations
are information → every fill is adverse selection).

### Fable's bottom line (verbatim intent)
All four clear a higher bar than the current HR↔Kalshi thesis, but that bar is
low (0/44 capturable moments, 0 passing locks). Realistic combined ceiling
~$50–300/month (ASSUMED) — hobby-scale, bounded by one legal book's promo
budget, one exchange's retail flow, and account-longevity risk. Sequencing:
make the 2026-07-20 call exactly as committed → run C's free backfill → run
A's 14-day promo log → let those numbers decide.

## Part 2 — CLV backfill findings (run 2026-07-06, read-only)

Claude ran idea C's first test early (owner-approved): it is a read-only
aggregate over data already collected, not a new instrument, and CLV is not a
bounded-test criterion. Scripts in session scratchpad; method: decimal odds
throughout; `closing_odds` = same-side raw Pinnacle price ≤ 10 min pre-start
(`signals.update_closing_odds`); per-bet CLV measured from the ENTRY moment
(first qualifying eval, else max-EV eval) — using the last eval is wrong
because it is contemporaneous with the close capture.

**Headline: INCONCLUSIVE — the sample is far too small, and that is itself
the finding.**

- 19,780 signal rows collapse to **306 distinct bets** (rows re-evaluate the
  same bet every poll; the three qualifying basketball bets carry 302–386
  rows each). Row counts overstate evidence ~65:1.
- Of 306 distinct bets: **104 have closing odds** (window misses the rest),
  **4 ever qualified**, **3 qualified AND closed**, **6 ever showed entry
  EV ≥ 0.02 with a close**. Fable's PASS bar (≥ 100 distinct signals) is
  unreachable on current accrual.
- The 6 value-entry bets split 3 toward / 3 against, mean move −4.97pp —
  dominated by one −30.4pp MLB outlier (Pinnacle 1.30 → 2.15; almost
  certainly a listed-pitcher change or bad join, not line movement). n=6
  decides nothing.
- Baseline sanity passed: the 89 never-value bets show mean move −0.05pp ≈ 0
  and mean closing EV −2.3% ≈ the vig cost, as expected.
- **Bounded-test cross-check (2026-07-06):** B1 = 0 passing locks; B2 = 4
  distinct near-misses. ~~(`trades` is already one row per event, so the
  memo's B2 query counts correctly)~~ **CORRECTED 2026-07-07 (audit C1): that
  claim was false as a mechanism — `trades` inserts one row per side per
  2-minute poll tick, nothing dedupes, and the 4-rows-equal-4-pairs equality
  that day was single-tick luck. The memo's §6 queries were fixed the same
  day to count DISTINCT (event_id, hr_side) pairs, the criteria's written
  unit.** B2 sits between its STOP (<2) and CONTINUE (≥5) bars with two weeks
  of runway.

**Implication for 2026-07-20:** the backfill neither rescues nor kills the
finder — it shows the shadow has produced almost no independent observations
of the thing it is testing. Distinct-bet counts, not row counts, are the
honest unit for any criterion read on the date.

## Status

Post-decision options only. Nothing here is grounds to extend the date, add
tooling before it, or soften a STOP. If the 2026-07-20 call is STOP-STOP,
ideas A–D are the candidate menu for what (if anything) comes next; C's full
test would need a longer closing-odds accrual or a better close-capture
window first.

**CLV health metric: SHELVED (recorded 2026-07-07, audit M4).** The pipeline
captures inputs but has never produced a CLV number: closing odds land on
~49% of signal rows (only ~18% of QUALIFYING rows — evening starts fall
outside PC uptime), `signals.result` has never been graded (0 rows;
`grade-results` is manual and still requires the retired Odds API's
`ODDS_API_KEY` for its scores endpoint), `bet_odds` is written by no code
path, and no committed code computes a bet-vs-close comparison. This is a
recorded gap, not a work order: **revival is a post-07-20 backlog item** and
needs an owner decision on a scores source first. B1–B3 read `trades`, so
the 2026-07-20 decision does not depend on any of this. Do NOT build a new
scores integration before the date.
