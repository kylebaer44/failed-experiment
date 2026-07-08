# Plan D — slow-window Kalshi tennis trading (phased plan)

Status: **candidate successor thesis; Phase 0 executed 2026-07-06, verdict
INSUFFICIENT DATA** (see `docs/status/plan_d_phase0_findings.md`). Phases 1–2
are design-only — nothing here authorizes trading, builds placement, or
changes any running collector.

**FIREWALL (binding):** Plan D is a separate thesis from the HR↔Kalshi arb.
Its results must NOT be cited to alter, extend, or pre-empt the 2026-07-20
bounded-test decision (`docs/status/bounded_final_test.md`) in either
direction. That decision runs exactly as committed.

## The thesis

Trade liquid Kalshi ATP/WTA match markets (no Hard Rock leg at all), priced
off the existing Pinnacle de-vig fair-value engine, acting only during
**frozen game-states** — moments when the fair value is not moving — so that
home-broadband latency does not decide outcomes. Two candidate edges:

1. **Reversion capture:** retail flow pushes the executable Kalshi price away
   from Pinnacle fair during quiet moments; buy the cheap side, exit on
   reversion or hold to settlement. UNKNOWN — this is what the phases test.
2. **Retirement-rules capture:** Kalshi settles Yes to the advancing player on
   any retirement after the first ball (CONFIRMED, pulled across all 3,854
   KXATPMATCH/KXWTAMATCH markets, `docs/status/tennis_gateb_findings.md`).
   Retail panic-selling an injured leader's contract is therefore
   systematically wrong. UNKNOWN frequency/size — measured in Phase 1.

Why this venue: Kalshi is a CFTC-regulated exchange that permits API trading
and does not limit winners — Plan D inherits neither HR Over-Ask nor HR
account-longevity risk (the two unpatchable walls of the arb thesis). Kalshi
ATP liquidity $100k–$455k/side CONFIRMED (`docs/status/live_hedge_handoff.md`).

## Fee and sizing model

- Taker fee per contract: `0.07 · P · (1−P)` (CONFIRMED, `hedge.py:9`;
  ~1.75¢ at 50¢, ~0.63¢ at 90¢). The replay uses the unrounded formula;
  real orders pay the per-order cent-ceiling.
- Maker fills: ASSUMED fee-free. The repo contains no Kalshi maker-fee
  evidence; verify against Kalshi's published fee schedule before Phase 2.
- Sizing (Phase 2 defaults, owner-tunable): ≤ $25 exposure per match,
  ≤ 3 concurrent positions — inside the existing `trade_stake`/cap posture.
  Sizing is irrelevant to Phases 0–1 (no money at risk).

## Phase 0 — offline replay (EXECUTED this session)

Tool: `tools/replay_slowwindow.py` (standalone, stdlib-only, opens
`live_probe.sqlite3` strictly `mode=ro`, no network). Re-run:

```
py -3 tools/replay_slowwindow.py --db live_probe.sqlite3
```

Pre-committed definitions (implemented as written; any change must be logged
in the findings doc, never silent):

- **Universe:** in-play ticks for `tennis_atp`/`tennis_wta` where Pinnacle
  fair (both `pstar`s) AND both executable Kalshi asks are present.
- **Frozen-state proxy (ASSUMED):** tick whose Pinnacle decimals equal the
  previous tick's, ≤45s apart (≥2-tick unchanged window at ~15s cadence).
  Failure mode: Pinnacle in-play tennis carries no clock/score (CONFIRMED,
  `tennis_gate0_findings.md`), so "fair unchanged" can misread a slow-moving
  point as frozen; it cannot distinguish changeover from mid-rally lull.
- **Deviation event:** during a frozen window, executable ask on one side
  (from recorded depth, never the mid) sits ≥1.5¢ below Pinnacle fair NET of
  taker fee. Maximal consecutive run = one event (dedup).
- **Reversion:** gap closes ≥50% within 8 ticks (~2 min) with Pinnacle NOT
  having moved toward Kalshi (>0.5¢ tolerance, ASSUMED). If Pinnacle moved
  toward Kalshi → **KALSHI_LED** (adverse-selection evidence). Else
  **UNRESOLVED**.
- **Maker variant (ASSUMED fill model):** resting buy at fair −1¢ counts
  filled if a later ask within the window crosses to ≤ that price. Depth
  snapshots are not prints; this overestimates fills.

**Binding verdict rule:**

| Verdict | Condition |
|---|---|
| INSUFFICIENT DATA | <8 distinct in-play matches OR <1,500 joint-usable ticks |
| PASS | events/match ≥1 AND reversion rate ≥0.60 AND Kalshi-led <0.25 |
| FAIL | any bar missed on a sufficient sample |

**Phase-0 kill criterion:** FAIL on a sufficient sample — especially a
Kalshi-led fraction ≥0.25, which means Kalshi tennis leads Pinnacle and every
fill is informed flow against us. That kills both edge variants; do not
proceed to Phase 1.

**PASS scope (adopted 2026-07-07, pre-registered):** A PASS certifies
entry-signal existence under HOLD-TO-SETTLEMENT economics only. Taker-exit
scalping is empirically round-trip-negative on recorded events (mean
−1.06¢/contract, 2 of 11 closed events positive, measured 2026-07-07: median
1¢ spread + two taker fees exceed the recoverable half-gap). The Phase-1
harness MUST paper-trade hold-to-settlement as the primary mode; taker-exit
is a diagnostic mode only.

### Review amendments R1–R3 (pre-registered 2026-07-07, owner-confirmed, adopted in the INSUFFICIENT regime — 1/8 matches at adoption)

From the 2026-07-07 adversarial review. All three make PASS harder or scope
it more honestly; none touches the sufficiency bars or the original four
thresholds.

- **R1 — PASS scope clause (binding interpretation):** the clause above.
- **R2 — per-match consistency guard (binding 5th check):** among matches
  with ≥3 events, at least half must individually show reversion ≥0.5, else
  FAIL ("match-consistency"). Vacuous pass if no match has ≥3 events.
  Prevents a single hot match carrying the pooled bar (at adoption, 13/13
  events came from one match). CONFIG: `pass_match_consistency`,
  `consistency_min_events`.
- **R3 — minimum fillable depth (binding event definition):** a deviation
  tick qualifies only if floor-clearing resting depth totals ≥
  ceil($25 / best ask) contracts; absent depth fails closed. Prevents
  phantom thin-top events (one 49%-fillable event observed; removing it
  shifted current descriptives to 12 events / 0.833 reversion / 0.5 power
  survival — verdict unchanged). CONFIG: `min_clip_usd`.

### Pre-registered amendments (2026-07-07 — **OWNER CONFIRMED 2026-07-07: A + B binding, C diagnostic**)

Logged while the sample sits at 1/8 matches, i.e. BEFORE the deciding data
exists — that is what makes these pre-registration rather than fitting. Once
the sample reaches 8 matches / 1,500 ticks the definitions freeze and only
what is written here applies. The sufficiency bars themselves are untouchable.
The binding PASS rule is therefore now FOUR bars — events/match ≥1, reversion
≥0.60, Kalshi-led <0.25, **and power-de-vig survival ≥0.50** (amendment B,
`pass_power_survival` in the tool's CONFIG) — plus the R2 match-consistency
guard and the R3 depth-qualified event definition adopted 2026-07-07 (see
"Review amendments R1–R3" below).

- **A — dual-writer dedup guard (ADOPTED, binding).** Two collector
  instances double-wrote ticks 2026-07-06 19:45–23:55Z (findings doc,
  capture-rate diagnosis). The tool now collapses consecutive same-event
  ticks <5s apart (keep first; `--no-dedup` to compare). This removes an
  instrument artifact — cadence-based definitions (frozen windows, 8-tick
  lookahead) assume one writer. On current data it drops 169/622 tennis
  joint ticks and shifts descriptive metrics (reversion 0.769→0.846); the
  verdict is INSUFFICIENT DATA either way.
- **B — dual de-vig robustness clause (ADOPTED, binding).** PASS
  additionally requires **≥50% of deviation events to survive power de-vig**
  (`power_devig`, diagnostic output `power_devig_survival.fraction`).
  Rationale: Phase 0's known confound is multiplicative-de-vig longshot bias;
  on current data only 7/13 events survive the corrected fair (0.538). The
  50% bar is a majority threshold chosen now, before sufficiency; the owner
  may raise it, but only before the sample lands.
- **C — balanced stratification (CONFIRMED diagnostic-only in Phase 0).** Metrics are
  reported per stratum (longshot fair within 0.35–0.65 vs outside), but the
  Phase-0 verdict does NOT bar on the balanced stratum: 8 matches cannot
  yield enough balanced events to judge, and the balanced-only requirement
  is already a Phase-1 gate. Barring on it in Phase 0 would guarantee an
  uninformative FAIL.

## Phase 1 — expanded shadow + paper harness (DESIGN ONLY; build only on a Phase-0 PASS)

Nothing in Phase 1 places orders. Two tracks, one hard date.

**Track 1 — reversion paper-trading.** Extend the replay into a walk-forward
paper harness over accruing collector data: simulated entries at the recorded
executable ask when an event fires, exits on reversion/timeout at recorded
prices, taker fees charged, one open position per match.
- **Robustness requirements** (from Phase-0 lessons, both mandatory):
  (a) **Dual de-vig:** count an event only if it clears the floor under BOTH
  multiplicative de-vig (current `devig_two_way`) and a power/probit method.
  Phase-0 data showed events clustering on the longshot side with a standing
  gap — the signature of multiplicative-de-vig longshot bias, not mispricing.
  (b) **Balance stratification:** report balanced matches (fair within
  35–65¢) separately; the thesis is only interesting if it works there.
- **Exit modes (per the PASS-scope clause):** the harness models
  hold-to-settlement as primary and taker-exit as diagnostic.
- **Maker fill model (R4, 2026-07-07 review):** a resting order counts
  filled only if the crossing ask persists ≥2 consecutive ticks; the harness
  records realized exit-side spreads at classification ticks.
- **Soft reversions (R5, 2026-07-07 review):** reversions where Pinnacle
  moved 0.25–0.5¢ toward Kalshi are reported as a separate rate; if >30% of
  reversions are soft, the headline reversion rate is treated as an upper
  bound. (Already emitted by the replay tool as a non-binding diagnostic.)
- **Gate (falsifiable):** ≥30 paper trades across ≥10 distinct matches with
  net expectancy ≥ +1¢/contract after taker fees, positive on the balanced
  stratum alone, by a hard evaluation date set at kickoff (proposal: 21 days
  after Phase-1 start; owner confirms).
- **Kill:** expectancy ≤0 overall, or ≤0 on balanced matches, or dual-de-vig
  filtering removes >70% of events (edge was method artifact).

**Track 2 — retirement-rules measurement.** From collector data only: detect
candidate injury-discount moments as ticks where the Kalshi ask on the
match leader drops ≥5¢ below fair while Pinnacle stays OPEN and frozen
(ASSUMED detector; leader = side with fair ≥0.60). Log frequency and depth.
- **Gate:** ≥2 such moments observed across the Phase-1 window with
  recoverable value ≥5¢ each; below that the edge is folklore — drop it.
- **Caveat (UNKNOWN):** Pinnacle may suspend/pull during medical timeouts,
  blinding the frozen-state proxy exactly when this edge fires. If Track 2 is
  undetectable with existing fields, record that as its kill, not a reason to
  modify the collector mid-phase.

**Phase-1 kill criteria (either track dead → Plan D dies or shrinks):** Track
1 kill triggers, or accrual stalls (post-Wimbledon HR comp names remain
unverified and tennis coverage stops — see findings doc).

## Phase 2 — bounded live pilot (NAME ONLY)

Only on a Phase-1 pass, and only with the owner's explicit sign-off: a
capped live pilot (≤$25/match, ≤3 concurrent, daily loss cap, hard
kill-switch, maker-fee schedule verified) run long enough to compare realized
fills against the paper harness's assumed fills — the fill-model gap is the
number Phase 2 exists to measure. Not designed further here.

## Venue: Kalshi now, Polymarket contingency (pre-committed 2026-07-07)

Research 2026-07-07 (labels: fee formulas CONFIRMED from venue docs/schedules;
liquidity CONFIRMED by live read-only probe): Polymarket US is available in the owner's state
(CFTC), permits API trading, and is materially cheaper — sports taker fee
0.03·P(1−P) vs Kalshi's 0.07·P(1−P) (0.75¢ vs 1.75¢ at 50¢), maker fee zero
plus a 25% taker-fee rebate to makers vs Kalshi's reported maker fee of 25%
of taker (verify against kalshi.com/docs/kalshi-fee-schedule.pdf — site
rate-limited during research). Polymarket Wimbledon singles books show 1¢
spreads and $100k+-scale volume; tennis settlement rules are effectively
identical to Kalshi's on the cases that matter (retirement after first serve
→ winner pays; pre-match walkover → fair-price/50¢).

**Phase 0 stays on Kalshi — no mid-measurement venue switch.** The frozen
instrument, matcher, and data are Kalshi's; the Phase-0 question (does retail
flow leave reverting mispricings on liquid tennis books?) is venue-behavioral.

**Pre-committed contingency (SUPERSEDED 2026-07-07 by the venue-priority
amendment below — kept for the record):** ~~a Polymarket re-measure is
licensed ONLY on a frequency-only Kalshi FAIL; any other FAIL kills the
thesis on both venues.~~ Under the venue-priority amendment (see "Polymarket
Phase-0 rule"), Polymarket is the primary venue and its verdict is binding
on its own sufficiency; Kalshi's verdict is diagnostic. The anti-venue-
shopping backstop moves to the Polymarket verdict itself: **a Polymarket
FAIL ends Plan D — no third venue is licensed.**

**Parallel shadow data (running now):** `tools/polyprobe.py` — an isolated
read-only Polymarket collector (own DB `poly_probe.sqlite3`, public
market-data GETs only, fail-closed title/name matching, zero contact with
livecollect or any frozen instrument). Analysis joins its books to
`live_probe.sqlite3`'s Pinnacle fair ticks by player pair + timestamp. If
Phase 0 PASSES, Phase 1 paper-trades BOTH venues; the Phase-2 pilot venue is
then chosen on measured fees + fills, not brochures.

## Polymarket Phase-0 rule (pre-registered 2026-07-07, contingent)

Written 2026-07-07 BEFORE any Polymarket tennis tick was analyzed (Polymarket
collection began the same day; the replay tool below was built and first run
only after this subsection was committed to the working tree). The rule
mirrors the frozen Kalshi rule EXACTLY, with **exactly one substitution:
`fee_rate` = 0.03** (Polymarket sports taker, CONFIRMED 2026-07-07 research;
re-verify at Phase 2) instead of Kalshi's 0.07. Everything else is identical
and inherited from the Kalshi CONFIG at runtime (`tools/replay_poly.py`
builds its config as `dict(CONFIG, fee_rate=0.03)` — no other key may
differ):

- The four bars: events/match ≥1, reversion ≥0.60, venue-led <0.25 (the
  code field is named `kalshi_led_fraction`; in Polymarket runs it reads
  "Pinnacle moved toward Polymarket" — venue-led), power-de-vig survival
  ≥0.50.
- R2 match-consistency guard, R3 min-depth event definition, R1
  hold-to-settlement PASS scope — all as written above.
- Sufficiency (UNTOUCHABLE): ≥8 distinct in-play matches AND ≥1,500
  joint-usable ticks of POLYMARKET data (a joint tick = a poly book row
  successfully joined to a Pinnacle fair tick within 20s).

**Activation clause (SUPERSEDED 2026-07-07, owner decision — see below):**
~~this rule becomes binding ONLY via the contingency branch (frequency-only
Kalshi FAIL) or as the Polymarket arm of a dual-venue Phase 1 after a Kalshi
PASS. A behavior FAIL on Kalshi voids it permanently.~~

**VENUE PRIORITY AMENDMENT (owner decision 2026-07-07, adopted while the
Polymarket sample was 0/8 matches — verified by live tool run, i.e. this is
pre-registration of routing, not post-hoc tuning):** **Polymarket is the
PRIMARY thesis venue.** The Polymarket Phase-0 rule above is **binding on
its own sufficiency** (8 matches / 1,500 joined ticks of Polymarket data),
independent of the Kalshi outcome. Kalshi collection and its verdict
continue unchanged — free, automated, instrument frozen — but demote to
DIAGNOSTIC status: (a) an early cross-venue read (its verdict lands first),
(b) the head-to-head comparison evidence, (c) a candidate SECOND venue for
Phase 1 if it passes on its own. Interpretive note, binding on nobody but
honest: a Kalshi behavior-FAIL (reversion or venue-led bar) is strong
adverse evidence for the thesis class on any venue — a subsequent Polymarket
PASS should be treated with heightened skepticism and the Phase-1 paper gate
is the required confirmation either way. What this amendment does NOT touch:
either rule's bars, definitions, or sufficiency thresholds (all frozen), the
Kalshi instrument, or the 2026-07-20 arb firewall.

## Executing without Fable (owner + any coding agent)

Every remaining decision is arithmetic; no step below needs a specific model.

| When | Command | Then |
|---|---|---|
| Daily through 07-12 | keep PC on 09:30–20:00Z (polyprobe now runs automatically under task "SPORT BET polyprobe autostart", alongside the livecollect task) | data accrues on both venues, unattended |
| When ≥8 tennis matches | `py -3 tools/replay_slowwindow.py` | read the printed verdict |
| Kalshi verdict (~07-10/11, DIAGNOSTIC since the 2026-07-07 venue-priority amendment) | record it; a behavior FAIL = strong adverse evidence to weigh against any later Polymarket PASS; a PASS = Kalshi is a candidate second venue for Phase 1 | Plan D is NOT decided here |
| **Polymarket verdict (PRIMARY, BINDING)** — when `py -3 tools/replay_poly.py` reports ≥8 matches / ≥1,500 joined ticks (projected ~07-12 ± 2 days) | PASS → Phase 1 paper trading, Polymarket-first (Kalshi optional second arm if it passed) | FAIL → **Plan D dead**; no further venue is licensed — the venue-shopping ladder ends here, by this pre-commitment |
| From 07-11 daily | `py -3 tools/verify_tennis_comps.py` | extend classifier only on an observed UNKNOWN comp |
| 2026-07-20 | run `docs/status/bounded_final_test.md` §6 commands | take the arb decision-table row; firewalled from Plan D |

**Polymarket Phase-2 onboarding (OWNER ACTIONS ONLY — reached only via a
Kalshi PASS or a Polymarket Phase-0 PASS; no agent creates accounts or
handles credentials):** Polymarket US account signup; pUSD collateral
funding; API key provisioning; fee-schedule re-verification (the 0.03 rate
and 25% maker rebate are 2026-07-07 research figures — Polymarket has raised
sports fees once already in 2026).

## Adverse-selection analysis (the most likely way Plan D loses)

If Kalshi tennis prices LEAD Pinnacle — because tennis-specialist firms with
courtside-fast data make Kalshi's books — then every "deviation" is
information arriving early, reversion never happens (Pinnacle catches up
instead), and both maker and taker variants systematically buy into informed
flow. This is measured, not argued: the KALSHI_LED fraction in Phase 0/1.
Bars: <0.25 to pass Phase 0; any Phase-1 stratum where Kalshi-led >
reversion is an immediate kill for that stratum. Phase-0 descriptive data
showed 0/13 Kalshi-led (encouraging, NON-BINDING — one lopsided match).

## Claim discipline summary

- Kalshi liquidity, fee formula, retirement settlement rule, frozen-proxy
  blindness (no tennis clock): CONFIRMED (files/data cited above).
- Frozen-state proxy validity, maker fill model, linear accrual projection,
  Phase-1 detector definitions: ASSUMED (labeled where used).
- Existence of harvestable reversion on balanced tennis; retirement-moment
  frequency; whether Kalshi leads Pinnacle: UNKNOWN — the object of Phases
  0–1.
