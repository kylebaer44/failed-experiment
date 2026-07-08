# Trading Design — Hard Rock × Kalshi Spread Capture

**Status:** planned (authoritative intent; code implements this incrementally)
**Owner:** repo owner (operator). Drafted in Fable, 2026-07-03, from a
decision-by-decision interview with the owner. This is the "detailed design and
mechanics" document that `AGENTS.md` points to. When this doc and `AGENTS.md`
disagree on intent, `AGENTS.md` wins; when this doc and code disagree on a
number, the code is right and this doc is stale (see `docs/doc_index.md`).

All dollar figures and thresholds in this doc are **initial config values**,
not constants. They live in `config.json`; changing them is a config edit, not
a code change.

---

## 1. Thesis and goal

Hard Rock (a retail sportsbook) and Kalshi (a CFTC-regulated prediction market)
price the same game outcomes independently. Their prices diverge because of
slow sportsbook repricing, retail order flow on Kalshi, and Hard Rock promos.
When the divergence exceeds the round-trip cost (Kalshi fees + spread), taking
opposite sides on the two venues locks a profit regardless of the game result.

**The goal, in order:**

1. **Phase 1 — evidence, not income.** Prove the pipeline converts *predicted*
   locks into *realized* cash at small size. Success is measured, not felt.
2. **Phase 2 — fund and compound.** On passing Gate 2 (§9), deliberately fund
   the bankroll up (target $2,000–5,000) and let profits compound. The binding
   constraint to watch while scaling is Hard Rock limiting stake sizes, not
   capital.
3. **Withdrawals** begin only after 6 profitable months.

Pinnacle is the referee, never a venue: its de-vigged prices are the fair-value
benchmark used to veto stale-line traps and to track CLV. No bet is ever routed
to Pinnacle.

---

## 2. The trade

### 2.1 Definitions

- **Value leg** — the leg priced *cheap* relative to Pinnacle fair value. Safe
  to hold alone (it is +EV standalone).
- **Insurance leg** — the opposing leg, bought at or above fair value to
  complete the lock. Dangerous to hold alone.
- **Lock** — the minimum profit across both settlement outcomes, after all
  fees, computed from *executable* prices (the HR app price you will actually
  bet, and the depth-weighted Kalshi book price for your size).

### 2.2 Trigger (Decision 1)

A candidate becomes a trade when **both** hold:

1. **Locked profit ≥ floor.** Pregame floor: lock ≥ 1.5% of total two-leg
   outlay AND ≥ $1.50 absolute. In-play floor: ≥ 3% (§5.3).
2. **Pinnacle veto passes.** The value leg's EV against Pinnacle de-vig is
   ≥ 0 (tolerance −0.5%), and the Pinnacle quote is fresh (< 10 min, reusing
   the scanner's `STALE_AFTER`). This kills the classic arb trap: a "cheap"
   line that is cheap because the market already moved past it and the venue
   is about to void, reprice, or settle against you.

Pinnacle-relative EV alone (the current scanner's 2% signal) never triggers a
trade. It remains a candidate-finder and a logged research stream.

### 2.3 Hedge mathematics

Notation: HR decimal odds `d` on outcome A, stake `S`. Kalshi contracts `C` on
outcome B (the opposite side) at price `p` dollars, each paying $1. Kalshi
taker fee, charged at purchase:

```
F = ceil_to_cent( fee_rate × C × p × (1 − p) )      fee_rate = 0.07 default
```

The rate is per-market config; verify Kalshi's current fee schedule at
implementation time. The ceiling rounding is part of the model; for
multi-level book fills the solver rounds up per fill level, a conservative
overestimate.

**Cash stake:**

```
A wins:  profit = S·(d − 1) − C·p − F
B wins:  profit = C·(1 − p) − F − S
Equal-profit contracts:  C* = S·d
Locked profit at C*:     S·(d·(1 − p) − 1) − F
Viability:               1/d + p + fees/S·d  <  1
```

**Bonus stake** (stake not returned on win; stake costs nothing):

```
A wins:  profit = B·(d − 1) − C·p − F
B wins:  profit = C·(1 − p) − F
Equal-profit contracts:  C* = B·(d − 1)
Locked profit at C*:     B·(d − 1)·(1 − p) − F
Conversion rate:         locked / B
```

Contracts are integers: the solver evaluates floor(C*) and ceil(C*) and keeps
the one maximizing the minimum-outcome profit (as `recommend_hedge` does
today). `C·p` above is shorthand — the real calculation walks the Kalshi book
and uses the depth-weighted cost of `C` contracts (§4.2).

**One solver, two modes (Decision 8).** `hedge.py` is a single cash-core
solver taking `stake_type: cash | bonus`; the legacy bonus-only math is the
bonus branch. Bonus floor: lock ≥ 60% of bonus face value —
below that, hold the bonus for a better spot (subject to its expiry).

### 2.4 Worked examples (illustrative prices)

*Cash:* HR posts d = 2.70 on A; Kalshi asks p = $0.55 for B (1/d + p = 0.920).
S = $25 → C* = 67.5. C = 67: cost $36.85, fee ceil(0.07·67·0.55·0.45) = $1.17.
A wins: 25·1.7 − 36.85 − 1.17 = **$4.48**. B wins: 67·0.45 − 1.17 − 25 =
**$3.98**. Lock $3.98 on $63.02 outlay = 6.3%. Passes both floors.

*Bonus:* $25 bonus at d = 3.00; Kalshi B at p = $0.68. C* = 50: cost $34.00,
fee $0.77. A wins: 50 − 34 − 0.77 = $15.23. B wins: 50·0.32 − 0.77 = $15.23.
Conversion 61% — passes the 60% bonus floor.

---

## 3. Scope

### 3.1 Markets and sports (Decision 2)

**Moneyline (game-winner) only**, across every sport both venues list — but a
sport is tradeable only after passing the settlement gate (§3.2). Totals and
spreads are out of trading scope: point-line mismatch between an HR total and
a Kalshi bracket is not a true hedge (both legs can lose). The scanner may
keep logging totals candidates for research; they never trade.

### 3.2 Settlement gate (Decision 3)

The two venues do not settle "the same game" by the same rulebook. A lock is
only locked if both legs settle as mirror images. Failure cases this gate
exists for:

- **NFL tie:** HR two-way moneyline pushes (stake refunded); the Kalshi side
  can settle as a loss → the Kalshi leg is lost outright.
- **MLB postponement:** HR voids after its cutoff; Kalshi rules may wait for
  the rescheduled game → one leg voids, leaving the other naked.
- **Soccer regulation draw:** beats both an HR side and a Kalshi "team wins"
  contract → **sports with a live draw outcome are excluded entirely.**

A sport goes live only when its **settlement matrix** is filled in config:

| Field | Meaning |
|---|---|
| `tie_hr` / `tie_kalshi` | how each venue settles a tie/draw |
| `tie_prob` | probability priced into the lock as a worst-case scenario |
| `postpone_hr_cutoff` | when HR voids a postponed game |
| `postpone_kalshi_rule` | how long Kalshi waits / what it settles on |
| `shortened_game_rule` | official-game rules (e.g. MLB 5-inning) per venue |
| `worst_case` | the modeled worst outcome, subtracted in the lock calc |

MLB's matrix ships first. Adding a sport = filling its matrix + owner review;
never a silent whitelist entry. The lock calculation prices the worst case
(e.g. NFL: ~0.4% chance of HR-push + Kalshi-loss reduces the lock accordingly).

Shipped matrices: **MLB (owner-verified 2026-07-04)**; **WNBA / CFL / NFL
owner-verified 2026-07-05** (`settlement_verified: true` in `sports.json` for
all four — this section previously said "pending owner verification";
corrected 2026-07-07 per the audit's stale-doc sweep). Kalshi-side rules
verified 2026-07-04 from the live per-market rules API: **WNBA**
(`KXWNBAGAME`, no draw by league rule; Kalshi postponement clause still
unverified — not published via API), **CFL** (`KXCFLGAME`, tie→50/50
verified; tie_prob 0.0 — CFL ratified tie elimination for 2026), **NFL**
(`KXNFLGAME`, tie→$0.50 and 48h postponement window verified; tie_prob 0.004
vs. the ~0.34% 2017–2025 empirical rate; preseason excluded). Both-venue
listing for all three confirmed live 2026-07-04. Tennis
(`settlement_verified: true` 2026-07-06, sentinel-blocked from lock pairing)
and NBA Summer League (`false`, sentinel-blocked) are shadow measurement
sports — see `sports.json` and `docs/design/local_odds_feed.md`. All stages
remain `shadow`. Soccer and all 3-way sports remain excluded outright.

**Unwind rule:** if one leg voids after placement, the default action is to
immediately close the surviving Kalshi position at market (or alert for the HR
side); holding a suddenly-naked insurance leg is never the default.

### 3.3 Trading window (Decisions 14, and §5.3)

- **Pregame:** from listing on both venues until game start, subject to the
  scanner's existing minimum-lead check.
- **In-play:** in scope as **Phase 3 only** — unlocked after all pregame
  evidence gates pass, with its own gates, stricter floor, and the watch-list
  data mode (§4.4). In-play mechanics are in §5.3.

---

## 4. Data architecture

### 4.1 Candidate finding — base scan (local odds feed)

*(Updated 2026-07-07: this section originally described a 30-minute poll of
the paid Odds API; both facts changed at the 2026-07-05 cutover.)* The
`fetcher.py` snapshot poll — now every **2 minutes** against the self-hosted
**local odds feed** (`localodds.py`, `odds_source: "local"`; The Odds API is
retired with no fallback, see `docs/design/local_odds_feed.md`) — continues
as the wide-net finder across all gated sports. When it flags a candidate
(HR generous vs Pinnacle de-vig, per the existing scanner), that event is
promoted to a **flagged** state and re-collected faster from the local feed.
Marginal request cost is zero; per-source 15s floors and the fast-poll budget
caps bound the request rate instead.

### 4.2 Kalshi prices — targeted REST orderbook (Decision 4)

No Kalshi feed exists in the repo today; this is new. The system polls
Kalshi's REST API for **full orderbooks, flagged events only** — a tight loop
(every few seconds) over ~5–20 markets, never the whole exchange. All lock
math uses the **depth-weighted executable price for the intended contract
count**, never top-of-book or last trade. A websocket book-builder is a later
optimization that must not change the math.

### 4.3 Hard Rock price truth (Decision 5)

The Odds API's `hardrockbet` prices are a delayed mirror of the app, not the
app. Therefore:

- The feed price only **finds** candidates.
- At trade time the operator types the **actual HR app price and stake** into
  the tool. The tool re-fetches the live Kalshi book, recomputes the lock with
  confirmed numbers, and issues a **go / no-go**. If the app price moves the
  lock below floor, the answer is NO — no override path in v1.
- Every trade records both feed price and confirmed app price, so feed-lag
  decay is measured, not assumed (§9 Gate 1 depends on this).

### 4.4 Live watch-list mode (Decision 15)

No 24/7 live polling. A game enters **live watch** only when toggled — by the
operator directly, or suggested by heuristics (near-miss pregame locks, high
Kalshi liquidity, operator available). While watched, the game gets active
fast refresh (live per-event Pinnacle for fair value + Kalshi book), and the
UI/digest shows the API burn rate so cost is visible while it is being spent.
Watch ends at game end or manual untoggle. *(2026-07-07: the closing "The
Odds API plan is upgraded to fit measured usage" sentence is obsolete — the
paid API is retired; watch-mode cost is bounded by the local feed's rate
floors and the fast-poll budget caps in `config.json`.)*

---

## 5. Execution

### 5.1 Sequencing — value leg first (Decisions 6, 14)

**Rule: place the value leg first; the insurance leg completes the lock.**
Rationale: if the second leg fails, you are left holding the value leg — a
Pinnacle-vetted, +EV-standalone position (tolerable variance). Sequencing the
other way strands you in a premium-priced insurance position (structurally
−EV).

- **Pregame:** value leg is typically Hard Rock → human places HR first.
- **In-play:** value leg is typically Kalshi → the automated leg leads (§5.3).

### 5.2 Pregame flow

1. Scanner flags candidate → phone push with full ticket (§10).
2. Operator opens HR app + tool; types actual app price and intended stake.
3. Tool re-checks live Kalshi book at depth → **go / no-go** against floors,
   caps, floats, and settlement matrix.
4. GO → operator places the HR bet → presses **"placed"**.
5. System immediately fires an **IOC limit order** on Kalshi. The limit price
   is the floor at which locked profit = **$0** — the order can fill worse
   than the go/no-go price but can never fill into a guaranteed loss.
6. Filled → trade recorded, both legs linked, done.
7. **Unfilled or partial after N seconds → loud alert** with an explicit menu:
   (a) retry at a worse-but-≥$0 price, (b) hold the HR bet naked (it is
   Pinnacle-vetted), (c) manually unwind. Whatever is chosen is logged with
   the outcome.

### 5.3 In-play flow (Phase 3)

1. A watched game's live fair value (fast Pinnacle) and Kalshi book are
   refreshed continuously (§4.4).
2. System detects Kalshi mispriced vs live fair value with lock potential
   ≥ 3% against HR's live line.
3. Kalshi order fires first (armed or auto, per rollout stage §7) — it is the
   value leg and the only leg fast enough for a live dislocation.
4. Operator is alerted to hedge at HR at comparative leisure. If HR's price
   has moved by then, the position held is a Pinnacle-cheap Kalshi contract —
   acceptable by the value-leg rule; the tool shows the current best available
   lock and the walk-away EV.

In-play never activates before all pregame gates (§9) pass, and has its own
gate sequence.

### 5.4 Maker vs taker (Decision 12)

v1 Kalshi orders are **taker IOC**: certainty of fill within seconds, worst
case on fees — and the floor already nets fees out, so every v1 trade is real,
just rarer. A **rest-then-cross** upgrade (post at the fee-free maker price
for N seconds, then cross the spread, still respecting the ≥ $0 floor) is
designed into the order module as a config switch, enabled only after the
stage-3 clean-trade count (§7). Maker-only (cancel if unfilled) is rejected:
every non-fill silently converts the strategy back into variance betting.

---

## 6. Sizing and bankroll

### 6.1 Per-trade sizing (Decision 7)

- Total two-leg outlay (HR stake + Kalshi cost + fees) ≤ **20% of combined
  bankroll**.
- HR stakes are **round, human-looking amounts** ($25, $50 — never $23.71).
- Concurrent open exposure ≤ **60% of combined bankroll**.
- Floors: §2.2. All values in config.

Kelly-style edge-proportional sizing is rejected: locks have ~zero variance so
Kelly barely applies, and stakes that scale with mispricing are a
book-profiling signature. Flat $5 stakes remain valid only as shadow-mode
placeholders.

### 6.2 Venue floats (Decision 13)

Config defines the combined bankroll and a **50/50 target split**. All caps
compute against **per-venue available float** (venue cash minus open-position
outlay) — the tool refuses any trade the target venue cannot fund, because a
go/no-go that approves an unfundable hedge is precisely the naked-leg scenario
this design exists to prevent. Rebalancing is manual but prompted: when either
venue drops below **35% of combined**, the morning digest says to move money.
Starting bankroll is whatever is actually funded ($500 today ≈ 3 concurrent
locks; the validation phase doubles as the sizing test).

---

## 7. Kalshi execution safety (Decision 9)

Live order placement is the sharpest edge in the system (`AGENTS.md`
guardrail). Rollout is staged; **all stages** enforce the same hard limits in
code:

| Control | Behavior |
|---|---|
| Max $ per order | order rejected above cap |
| Max open exposure | order rejected if total would exceed cap |
| Max orders per day | hard daily stop |
| Idempotency key | client-generated per intended trade; retries can never double-buy |
| Kill-switch file | if present, **no order is placed, ever**; checked immediately before send |

Caps live in config; loosening one is a deliberate owner edit, never a code
default. Order-placement code changes require explicit owner sign-off per
`AGENTS.md`.

- **Stage 1 — shadow:** orders computed and logged, never sent.
- **Stage 2 — armed (the v1 default):** order fully prepared; the operator
  presses one key to fire. Natural fit: the operator is already at the
  keyboard placing the HR leg.
- **Stage 3 — auto:** fires without confirmation. Unlocked only after N clean
  armed trades (N in config, initial 20, aligned with Gate 3).

Per `docs/doc_index.md` growth trigger 1: before any order-placement code
merges, an execution safety contract (`docs/agents/change_contracts.yml`) and
an execution subsystem doc are added.

---

## 8. What gets recorded

A new `trades` table (schema finalized at implementation) carries each trade
end-to-end; the existing `signals` table continues as the research/CLV stream.
Minimum per trade:

- candidate: feed prices, Pinnacle de-vig, predicted lock at flag time
- go/no-go: confirmed HR app price, live Kalshi depth price, recomputed lock,
  decision and reason
- legs: HR stake/odds/type (cash|bonus), Kalshi order (price, contracts,
  fee, fill status, idempotency key), timestamps
- settlement: per-venue **gross** win/loss, realized lock, settlement rule
  applied, any surprise vs the matrix
- lifecycle events: hedge-failure menu choices, unwinds, alerts

Predicted-vs-realized on every trade is the core validation instrument (§9).
CLV on the HR leg (vs Pinnacle close, already built) stays as the health stat
for the Pinnacle veto. Gross per-venue amounts also make the deferred tax
question (§12) answerable later at zero extra cost.

---

## 9. Validation — evidence gates (Decision 10)

Escalation is gated by evidence, not calendar time.

- **Gate 1 → small armed trading:** ≥ 2 weeks of shadow logging containing
  ≥ 10 would-be trades where the predicted lock **survives re-check** against
  actual Kalshi fills-at-depth and confirmed HR app prices — i.e. measured
  lock decay from feed lag stays above the profit floor.
- **Gate 2 → full config stakes (and the fund-up to $2–5k):** ≥ 20 armed
  trades with average realized profit ≥ **80% of predicted** and **zero
  settlement surprises**.
- **Gate 3 → stage-3 auto:** 20 further clean trades.
- **In-play gates (Phase 3):** the same ladder repeats for in-play trades
  starting from shadow, using the 3% floor.

---

## 10. Operations (Decision 11)

- Everything runs on the owner's Windows machine. The poller becomes an
  auto-restarting scheduled task (the `AGENTS.md` single-poller guardrail
  stands: check before starting a second one).
- **Qualifying candidates push to the operator's phone** (ntfy.sh or similar,
  free tier) with the full ticket: game, side, HR feed price, current Kalshi
  depth price, computed lock, and a **stale-after time**. Candidates carry a
  TTL and are re-verified at go/no-go anyway — a missed push is just a missed
  trade. No remote execution in v1.
- **Morning digest:** overnight candidates, open positions, settlements,
  float balance vs bands, API burn, errors, and any halt conditions.

---

## 11. Kill criteria and review (Decision 16)

**Immediate halt** (kill switch set; trading stops until the owner explicitly
re-enables):

1. Any settlement outcome the rules matrix did not predict.
2. Any unexplained order — wrong size, wrong market, duplicate.
3. HR account limited or Kalshi account restricted.
4. Negative realized lock on any trade the go/no-go approved.

**Monthly review**, written to a review log, with pre-committed thresholds:

- Fewer than 5 executed locks/month for 2 consecutive months, **or**
- realized/predicted ratio < 70% over the trailing 20 trades

→ the strategy is failing its thesis: downsize to shadow and re-examine before
continuing. Failure here looks like quiet absence of profit, not drawdown —
which is exactly why the thresholds are committed now.

---

## 12. Deferred and accepted risks

Explicit owner decisions, recorded so nobody "helpfully" builds them early:

- **Taxes (Decision 17 — deferred).** Hedged locks produce gross wins on one
  venue and gross losses on the other; the asymmetric tax treatment of those
  could materially change net economics at scale. Owner call: profitability
  first; revisit when there is profit to tax. The `trades` table's per-venue
  gross records (§8) keep this answerable retroactively.
- **HR account longevity (Decision 19 — deferred).** No camouflage rules, no
  EV spent on account preservation in v1, beyond the round-stake sizing
  already chosen for other reasons. Revisit months after profitability is
  proven. Accepted consequence: the account may be limited sooner than
  otherwise; scaling (§1) watches for this.
- **Websocket book-builder, maker orders, remote execution, second data
  vendor** — all deliberately later; each has a named unlock condition above.
- **Accepted:** a missed push is a missed trade; in-play non-fills leave
  Pinnacle-cheap positions by design; $500 starting bankroll limits
  concurrency until Gate 2.

---

## 13. Build order

Each phase lands behind the change gate in `AGENTS.md` (tests + offline
scanner run) and updates this doc's status in `docs/doc_index.md`.

**Phase 1 — pregame MLB, shadow, end-to-end**
1. Kalshi REST client: markets lookup, orderbook fetch, depth-weighted pricing
   (read-only; no auth needed for market data).
2. Rewrite `hedge.py` into the unified cash/bonus solver with fee ceiling and
   integer-contract handling (§2.3); keep the CLI.
3. Event matching: Odds API event ↔ Kalshi market mapping (team-name mapping
   table per sport, part of the settlement matrix config).
4. Lock evaluator: trigger + Pinnacle veto + floors + caps + floats → shadow
   `trades` records.
5. Config schema growth (`config.json`): floors, caps, floats, per-sport
   matrices, safety limits, rollout stage.
6. Push alerts + go/no-go CLI flow + morning digest.
7. Run shadow until Gate 1.

**Phase 2 — armed trading and expansion**
8. Execution safety contract + subsystem doc (doc_index trigger 1), then the
   Kalshi order module: auth, IOC limit orders, idempotency, caps, kill
   switch. Armed mode only. Owner sign-off before merge.
9. Trade lifecycle: fills, settlement capture, predicted-vs-realized,
   halt-condition monitors, monthly review log.
10. Gate 2 → full stakes + bankroll fund-up; add sports one settlement matrix
    at a time. Gate 3 → stage-3 auto; then rest-then-cross experiments.

**Phase 3 — in-play**
11. Watch-list mode: live per-event polling toggle, burn-rate display, plan
    upgrade sized to measured usage.
12. In-play evaluator (live fair value, 3% floor) + Kalshi-leads flow; shadow
    first, then the in-play gate ladder.

---

## 14. Decision register

Numbered decisions from the 2026-07-03 owner interview, for traceability:

| # | Decision | Section |
|---|---|---|
| 1 | Trigger = locked profit + Pinnacle veto | §2.2 |
| 2 | Moneyline only, multi-sport | §3.1 |
| 3 | Per-sport settlement gate; MLB first; no 3-way sports | §3.2 |
| 4 | Kalshi via targeted REST orderbook, depth-weighted | §4.2 |
| 5 | Feed finds, human confirms HR app price | §4.3 |
| 6 | Value-leg-first sequencing; bounded IOC auto-hedge | §5 |
| 7 | Capped %-of-bankroll sizing + $ floor, round stakes | §6.1 |
| 8 | One cash-core solver, bonus as flag, 60% conversion floor | §2.3 |
| 9 | Shadow → armed → auto; hard caps, idempotency, kill switch | §7 |
| 10 | Staged evidence gates; CLV as health stat | §9 |
| 11 | This PC + phone push + morning digest | §10 |
| 12 | Taker IOC v1; rest-then-cross later | §5.4 |
| 13 | 50/50 floats, per-venue caps, 35% drift band | §6.2 |
| 14 | In-play in scope as Phase 3; Kalshi leads; 3% floor | §5.3 |
| 15 | Live data by watch-list toggle, no 24/7 burn | §4.4 |
| 16 | Hard halts + monthly review with committed thresholds | §11 |
| 17 | Taxes deferred until profitable | §12 |
| 18 | Compound to scale; fund after Gate 2; withdraw after 6 profitable months | §1 |
| 19 | HR account preservation deferred; no EV spent on it | §12 |
