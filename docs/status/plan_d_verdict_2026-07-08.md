# Plan D Phase-0 verdict — FAIL on both venues (2026-07-08)

**Bottom line: Plan D is DEAD per the pre-committed rule.** The Polymarket
Phase-0 verdict (PRIMARY, BINDING per the 2026-07-07 venue-priority
amendment) is **FAIL** on a sufficient sample. Per
`docs/design/plan_d_tennis_slowwindow.md` ("Executing without Fable" table):
"FAIL → Plan D dead; no further venue is licensed — the venue-shopping
ladder ends here, by this pre-commitment."

The Kalshi diagnostic verdict, run the same day on its own sufficient
sample, is also **FAIL on the same bar** — the result is cross-venue
consistent, not a venue artifact.

## How the verdict landed

Sufficiency arrived ~2 days ahead of the ~07-12 projection because the
Wimbledon quarterfinal slate (07-08) added 4 captured matches in one day.
Both rules bind on sufficiency thresholds (frozen, UNTOUCHABLE), not on the
projected date. Both tools were run read-only on 2026-07-08 (~17:30Z);
verdicts are their printed output, unedited.

## Polymarket (PRIMARY, BINDING) — `py -3 tools/replay_poly.py`

Sufficiency: **9/8 matches, 4,439/1,500 joined ticks** — MET.

| Bar (frozen 2026-07-07) | Threshold | Measured | Result |
|---|---|---|---|
| events/match | ≥ 1.0 | 24.89 | OK |
| **reversion rate** | **≥ 0.60** | **0.496** | **MISS** |
| venue-led fraction | < 0.25 | 0.045 | OK |
| power-de-vig survival | ≥ 0.50 | 0.696 | OK |
| match-consistency | ≥ 0.5 of qualifying | 5/9 | OK |

Per-match reversion (events ≥3 qualify for consistency):
Struff@Sinner 0.25 (12) · Zverev@Lehecka 0.70 (20) · Gauff@Pegula 0.385 (26)
· Muchova@Osaka 0.643 (28) · Djokovic@Auger-Aliassime 0.50 (66) ·
Mertens@Noskova 0.60 (30) · Paolini@Kostyuk 0.50 (10) · Fery@Cobolli 0.312
(16) · Zverev@Fritz 0.312 (16).

Adverse detail: the **balanced stratum — the thesis's core habitat — was
worse (0.474) than lopsided (0.512)**, over 97/127 events respectively.

## Kalshi (DIAGNOSTIC) — `py -3 tools/replay_slowwindow.py`

Sufficiency: **9/8 matches, 3,949/1,500 joint-usable ticks** — MET.

| Bar | Threshold | Measured | Result |
|---|---|---|---|
| events/match | ≥ 1.0 | 23.11 | OK |
| **reversion rate** | **≥ 0.60** | **0.538** | **MISS** |
| Kalshi-led fraction | < 0.25 | 0.034 | OK |
| power-de-vig survival | ≥ 0.50 | 0.745 | OK |
| match-consistency | ≥ 0.5 of qualifying | 5/9 | OK |

## What the data says

The thesis's object — "existence of harvestable reversion on balanced
tennis" (listed UNKNOWN in the design doc's claim discipline) — is now
measured: deviations from Pinnacle fair revert at ~coin-flip rates (0.496
poly / 0.538 Kalshi vs the 0.60 bar) on 224 / 208 events across 9 matches
each. Notably this is NOT the adverse-selection failure mode the design
feared: venue-led fractions were tiny (0.034–0.045 vs the 0.25 kill bar).
Prices on both venues wander from fair without reliably coming back —
there is no edge at the pre-registered bar, and no informed-flow story
either. The two venues agree independently.

Anti-appeal note (binding discipline, `plan_d_tennis_slowwindow.md`):
verdicts are arithmetic, frozen rules are not reopened after data lands,
and no third venue is licensed. Waiting for more matches in the hope the
rate rises past 0.60 would be exactly the drift the rule exists to prevent.

## What this does and does not decide

- DECIDED: Plan D is dead. No Phase-1, no paper trading, no Polymarket
  onboarding, no venue shopping.
- The 2026-07-20 arb decision row (`bounded_final_test.md` §6) was already
  resolved STOP early (2026-07-07) and is unaffected.

## Owner decision (2026-07-08, same day): full wind-down

Owner accepted the verdict and directed a full stop:

1. **Collectors stopped.** Tasks "SPORT BET livecollect autostart" and
   "SPORT BET polyprobe autostart" DISABLED and their processes terminated
   2026-07-08 ~17:45Z. Verified: zero python processes and zero enabled
   project tasks remain. `live_probe.sqlite3` and `poly_probe.sqlite3` are
   now static records (final: 9 tennis matches each side, plus the MLB
   methodology block).
2. **Market Scout successor thesis DECLINED.** Owner reasoning: with Plan D
   failed, low confidence the weather shortlist would fare differently. The
   census (`docs/design/market_scout.md`, `scout.sqlite3`) remains as a
   static record; its measurement gates are moot.
3. **Nothing is running anymore.** All models/plans are shut down: Model A
   (live hedge, stopped 07-07), Model B (pre-game arb, stopped 07-07),
   Plan D (failed 07-08), Market Scout measurement (declined 07-08). The
   repo is a closed record; no scheduled task, poller, or collector is
   active.
