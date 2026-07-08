# Plan D Phase-0 findings — slow-window replay (run 2026-07-06)

Companion to `docs/design/plan_d_tennis_slowwindow.md`. Analysis was fully
offline and read-only (`file:live_probe.sqlite3?mode=ro`); no running process
was touched, no bet placed, nothing committed. Reproduce with:

```
py -3 tools/replay_slowwindow.py --db live_probe.sqlite3
```

## VERDICT: **INSUFFICIENT DATA** (binding, per the pre-committed rule)

- Sample: **1 of ≥8** required in-play tennis matches; **622 of ≥1,500**
  required joint-usable ticks. CONFIRMED (DB read).
- The single recorded match is `tennis_atp:Alexander Zverev@Jiri Lehecka:
  2026-07-06` — one contiguous in-play block 20:02–22:03Z (2.01 h), median
  tick cadence ~12.9s. The other 1,093 tennis rows have Pinnacle ABSENT
  (post-match, Kalshi market still open pre-settlement) and are correctly
  excluded. CONFIRMED.
- Tennis collection began 2026-07-06 (collector picked tennis up on its
  watchdog restart), so this outcome was expected and is legitimate — the
  verdict rule forbids stretching a thin sample.

**Accrual projection (ASSUMED linear):** at the observed ~1 captured
match/day and ~622 usable ticks per match, sufficiency lands in **~7 more
collection days (~2026-07-13)** if Wimbledon slates and PC uptime hold.
Named stall risk: Wimbledon ends ~07-12 and HR comp-name formats for
post-Wimbledon tour stops are UNVERIFIED (`tennis_gateb_findings.md` §D —
classifier fails closed), so accrual may pause right at the sufficiency
boundary until the comps are re-verified. Per the plan's scope, the collector
is NOT modified to accelerate this; re-verification is an owner/next-session
decision.

## Descriptive tennis metrics (NON-BINDING — one match, three confounds)

| Metric | Value |
|---|---|
| Deviation events (net ≥1.5¢ after fee, frozen start) | 13 |
| Events/hour | 6.5 |
| Outcomes | 10 REVERSION / 0 KALSHI_LED / 3 UNRESOLVED |
| Reversion rate | 0.769 |
| Kalshi-led fraction | 0.0 |
| Median net edge at event start | 2.4¢ |
| Median book spread at event start | 1¢ |
| Frozen-tick fraction | 0.986 |
| Maker fill fraction (ASSUMED model) | 1.0 |

On their face these clear all three PASS bars. **Do not read them as a
pass.** Three named confounds:

1. **n = 1 match.** Nothing about one match is a rate. CONFIRMED.
2. **The match was lopsided** (avg fair 83/17, Zverev over Lehecka), not the
   balanced case Plan D targets. CONFIRMED (avg `pin_home_pstar` 0.166).
3. **Longshot de-vig artifact (the important one):** 9 of 13 events sit on
   the longshot (Lehecka) side, where the longshot's average fair (0.166)
   sat a standing ~1.2¢ above its average ask (0.154), and several events
   repeat identical net-edge values — the signature of **multiplicative
   de-vig overstating longshot fair value** (avg in-play hold 3.87%;
   `edge.devig_two_way` is multiplicative — CONFIRMED, edge.py:27). Part of
   the measured "edge" is plausibly method bias, not mispricing. This is why
   the Phase-1 gate requires events to survive BOTH multiplicative and
   power de-vig before they count. The 3 UNRESOLVED events (all longshot
   side, gap never closed) are consistent with a standing bias.

Encouraging, honestly labeled: 0 of 13 events were KALSHI_LED — in this one
match, Kalshi never led Pinnacle; deviations resolved by Kalshi returning to
fair, at a tight 1¢ median spread on a $100k+/side book. That is the shape
Plan D needs — observed once, proving nothing yet. ASSUMED to generalize
until ≥8 matches say otherwise.

## MLB methodology validation (mechanics only — NEVER pools into the tennis verdict)

Same tool over 9 lopsided-era MLB games (2,619 joint ticks, 13.8 in-play h):
106 events, reversion 0.255, Kalshi-led 0.123, unresolved 0.623, median
spread 1¢. The pipeline detects, dedups, and classifies at scale; and on
lopsided MLB the reversion rate (0.255) would badly FAIL the 0.60 bar —
coherent with the arb thesis's gate-(b) finding that liquid MLB books do not
hand out harvestable noise at edge-moments. CONFIRMED (this run); it says
nothing about balanced tennis either way.

## Deviations from the pre-committed definitions

None. Thresholds ran exactly as written in the plan doc (also embedded as
`CONFIG` in the tool). The 0.5¢ Pinnacle-move tolerance and the 45s
consecutive-tick gap are ASSUMED parameters declared in the plan, not
post-hoc fits.

## Next action

Re-run the same command once the sample crosses 8 matches / 1,500 ticks.
The verdict then is binding: PASS → design the Phase-1 paper harness;
FAIL → Plan D dies, cheaply. Nothing before the 2026-07-20 arb decision is
affected either way (firewall in the plan doc).

---

# Continuation appendix (2026-07-07): capture diagnosis, amendments, corrected projection

## Capture-rate diagnosis — why 1 of ~7 co-listed matches was captured on 07-06

**Cause: no tennis-capable collector existed until 19:45:11Z.** The process
running all day carried pre-tennis config; the Wimbledon day session
(~10:00–19:30Z) was played entirely under it. Evidence, all CONFIRMED from
`live_probe.sqlite3` (mode=ro):

- `collect_log` is continuous from 02:35Z with no gap >90s — the PC was on
  and a collector ran all day (hypothesis "PC off" REFUTED).
- Mid-day entries log `games=0 hr=0 pin=0` (e.g. 17:00–17:05Z) while
  Wimbledon matches were demonstrably in play (the Dimitrov–Fery in-play
  pairing was verified live that afternoon, `tennis_gateb_findings.md`) —
  the running process could not see tennis (tennis-blind config).
- The first tennis row lands at exactly **19:45:11.551Z**, the same minute
  `collect_log` flips from `games=1` to `games=2` — a tennis-capable process
  started then and saw the only match still on court (Zverev–Lehecka).
- **Dual-writer window 19:45–~23:55Z:** log rate doubles (27→~53 per 10 min)
  and 410 near-duplicate ticks (<3s apart; 187 tennis, 232 MLB + basketball)
  appear — TWO instances ran concurrently, one old-config, one (or both
  post-restart) tennis-capable. By 07-07 00:00Z the rate is back to
  single-process (~2.8/min) and tennis rows still flow (02:25Z) — **exactly
  one tennis-capable instance survived.** CONFIRMED.
- Hypotheses killed: WTA wiring gap — REFUTED (`sports.json` has
  `kalshi_series_actual: KXWTAMATCH` for tennis_wta; tennis_wta is in
  `livecollect_config.json` sports). 0 WTA rows = no WTA match in play after
  19:45Z Monday (ASSUMED from the slate; women's QFs are Wed). Pairing
  misses — REFUTED (zero tennis/ambiguous/no-match entries in collect_log).

**No-fix conclusion (Track 2):** the shortfall was restart timing, now
self-resolved; wiring and config are correct; nothing to change. A
single-instance lock in livecollect.py would prevent future dual-writer
windows but is out of this task's bounded scope — noted as future hardening,
not built.

## Amendment log (pre-registered 2026-07-07, before sufficiency)

**OWNER CONFIRMED 2026-07-07: A and B adopted as binding; C diagnostic.**
The binding PASS rule is now four bars (the fourth: power-de-vig survival
≥0.50, enforced in `verdict()`). Per the plan doc: **A** —
dedup guard ON by default (dual-writer artifact; drops 169/622 tennis joint
ticks → 453); **B** — dual de-vig robustness clause recommended binding
(only 7/13 events survive power de-vig, fraction 0.538 — the longshot
artifact flagged on 07-06 is real); **C** — balanced stratification
diagnostic only (current balanced-stratum events: 0 — the one match was
lopsided throughout). Post-amendment descriptive metrics (still NON-BINDING,
n=1): 13 events, reversion 0.846, Kalshi-led 0.0, verdict unchanged
INSUFFICIENT DATA (1/8 matches, 453/1,500 ticks).

MLB methodology rerun with dedup (never pools into tennis): 124 events,
balanced stratum 43 events at reversion 0.302 / Kalshi-led 0.07 — MLB fails
the reversion bar in BOTH strata, so the earlier "liquid MLB books don't
hand out harvestable noise" holds and is not a lopsidedness artifact.
CONFIRMED (this run).

## Corrected accrual projection (ASSUMED, basis stated)

The surviving collector is tennis+WTA-capable under the autostart task
(restart-on-failure + at-logon), so every remaining Wimbledon match played
while the PC is on should be captured. Remaining slate (ASSUMED from the
tournament calendar + HR listing 5 men's / 5 women's singles events on
07-07): ~4 QF (07-07) + ~4 QF (07-08) + 2 SF (07-09) + 2 SF (07-10) +
finals (07-11/12) ≈ **13–14 matches**. At 60–80% capture (PC-on during
09:30–20:00Z, co-listing 7/7 at gate 0, Kalshi WTA liquidity UNKNOWN):
**sufficiency (8 matches) lands ~2026-07-09/07-10; binding verdict by
~07-11**, comfortably inside Wimbledon. The week-of-07-13 stall risk only
matters if Wimbledon underdelivers — runbook below covers it.

## Post-Wimbledon comp verification (Track 4 result + runbook)

Probe run 2026-07-07 (`tools/verify_tennis_comps.py`, two read-only
requests): **no post-Wimbledon tour stops listed yet on either venue.** HR
TENNIS shows 173 events across 42 comps — every one classifies (Wimbledon
singles, US Open outrights) or is known noise (Challenger/ITF/UTR/125/
doubles); **zero unrecognized comps**. Pinnacle sport-33 active leagues:
same picture. CONFIRMED.

Runbook (owner, ~1 min/day from 07-11): run
`py -3 tools/verify_tennis_comps.py`; if every comp classifies or is noise,
nothing to do; if an UNKNOWN main-tour-looking comp appears (e.g. a
week-of-07-13 stop in an unexpected format), that exact string is the
fail-closed classifier's extension trigger — record it and extend
`tennis.classify_hr_comp` with a fixture test before expecting post-Wimbledon
accrual.

## Review amendments R1–R3 (adopted 2026-07-07, INSUFFICIENT regime — 1/8 matches)

The 2026-07-07 adversarial review produced three owner-confirmed,
pre-registered amendments, all adopted while the sample was still
insufficient (regime verified by live tool run at adoption): **R1** PASS
certifies hold-to-settlement economics only (taker-exit scalping measured
round-trip-negative: mean −1.06¢/contract, 2/11 positive); **R2** per-match
consistency guard (≥50% of matches with ≥3 events must show reversion ≥0.5);
**R3** minimum fillable depth (floor-clearing depth ≥ $25-clip contracts,
fail closed on absent depth). Tripwire re-run after implementation: verdict
unchanged (INSUFFICIENT DATA); R3 removed exactly the one predicted
49%-fillable event (13→12 events, reversion 0.833, power survival 0.5);
R2 vacuous at one match. New NON-BINDING diagnostics added (feed no bar,
test-enforced): per-event round-trip P&L (current: scalp mean −1.16¢, 2/10
positive; hold EV +3.2¢/contract) and soft-reversion rate (current: 0/10 —
no sub-epsilon Pinnacle drift among reversions). Kalshi maker-fee PDF
retried once more per plan: still HTTP 429 — maker-fee figure remains
UNVERIFIED. Suite: 232 tests green (was 225).

## Polymarket addendum (2026-07-07 — research + parallel probe)

Owner asked Kalshi-vs-Polymarket for Plan D. Verdict: **no mid-measurement
switch; Polymarket added as parallel shadow venue + pre-committed contingency**
(clause + venue economics recorded in the plan doc). Key numbers: Polymarket
sports taker fee 0.03·P(1−P) (57% below Kalshi's 0.07), maker fee 0 + 25%
rebate, available in the owner's state, bots permitted, tennis settlement rules equivalent on
our cases. On our observed events the fee gap is worth ~0.5–1¢/contract —
material on a 2–3¢ edge. CONFIRMED via venue docs + live probe; Kalshi
maker-fee figure (reported 25% of taker) still needs the official PDF.

`tools/polyprobe.py` verified live 2026-07-07: 8 Wimbledon main-draw
moneylines tracked (QFs pre-game), 1¢ spreads on balanced books, full depth
recorded to `poly_probe.sqlite3`. Discovery is fail-closed (strict
"Wimbledon ATP/WTA:" title grammar + resolve_player; derivatives like
"Completed Match"/set/totals markets excluded by exact-title moneyline
identification). Live observation: the suspended Lehecka–Zverev match still
trades on Polymarket at 7/8¢ — consistent with both venues' keep-open rules
for suspended matches.

**Venue-priority amendment (2026-07-07, owner decision):** Polymarket is now
the PRIMARY thesis venue — its pre-registered Phase-0 rule is binding on its
own sufficiency (8 matches / 1,500 joined ticks; projected ~07-12 ± 2), and
a Polymarket FAIL ends Plan D with no third venue licensed. Kalshi demotes
to diagnostic (verdict still runs ~07-10/11; a behavior FAIL there is
adverse evidence to weigh, not an auto-kill). Adopted in the verified
0/8-match Polymarket regime (pre-registration of routing, not post-hoc
tuning); no bar, definition, or sufficiency threshold changed on either
venue. Consequence worth naming: the decision date Plan D actually turns on
moves from Kalshi's ~07-10/11 to Polymarket's ~07-12 ± 2, which straddles
Wimbledon's end — the post-Wimbledon accrual path (pair cross-check
discovery + the HR comp runbook) is now on the critical path.

**Transfer package (2026-07-07):** the Kalshi→Polymarket transfer is now
branch-gated and fully built. ORDERING COMPLIED: the Polymarket Phase-0 rule
was pre-registered in the plan doc (Kalshi rule with ONLY fee_rate 0.03
substituted — enforced by a unit test comparing the two CONFIGs) BEFORE
`tools/replay_poly.py` first ran against any tennis data. Today's smoke run:
INSUFFICIENT DATA (0/8 matches; 16 poly rows, 0 joined — correct, this
morning's poly rows are pre-game while Pinnacle live ticks exist only for
yesterday's in-play window; the fail-closed join dropped 14 no-pair /
2 no-fair-in-tolerance). Real joins accrue when polyprobe runs during live
matches. The head-to-head venue diagnostic (`--compare`, feeds no bar) is
wired. Branch table in the plan doc: PASS → dual-venue Phase 1;
frequency-only FAIL → replay_poly verdict is binding; any other FAIL → no
transfer, ever.

**Fable-handoff note (2026-07-07):** owner loses Fable 5 access within 24h.
Everything decision-critical is now mechanical — see the plan doc's
"Executing without Fable" table. No remaining step requires a specific model.

## OWNER ACTIONS

1. **Keep the PC on ~09:30–20:00Z through 07-12** — that window is the whole
   accrual plan.
2. ~~Confirm or adjust amendments A/B/C~~ **DONE 2026-07-07** (A+B binding,
   C diagnostic), extended same day by review amendments R1–R3 (see the
   "Review amendments" section — adopted in the verified INSUFFICIENT
   regime). The rule is NOW frozen as written; any further change is
   post-hoc tuning and forbidden.
3. If two `livecollect.py` processes ever appear again (match CommandLine),
   stop the extra one — dual writers pollute cadence data. Do not touch the
   healthy one.
4. From 07-11: daily `py -3 tools/verify_tennis_comps.py` until the
   week-of-07-13 stops appear and classify.
5. ~~Start polyprobe manually during match hours~~ **AUTOMATED 2026-07-07**:
   task "SPORT BET polyprobe autostart" (registered via
   `tools/setup_polyprobe_autostart.ps1`, mirrors the livecollect autostart
   pattern) runs polyprobe continuously — at-logon trigger,
   restart-on-failure, single-instance lock (a manual
   `py -3 tools/polyprobe.py collect` remains valid for ad-hoc runs; the
   lock makes double-starting harmless), idle 60s cadence when no tracked
   pair is in-play, and post-Wimbledon discovery via pair cross-check
   against live_probe (fail-closed — no tournament-title guessing). The
   owner's ONLY remaining manual job is PC uptime during match hours.
