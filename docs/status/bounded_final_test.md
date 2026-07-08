# Bounded final test — go/no-go decision memo

> **RESOLVED 2026-07-07 — STOP (by owner decision, ahead of the 07-20 date).**
> The HR data path was cut off (403 since 13:18Z, no paid fallback), removing
> the leg both models require. STOP was the trending outcome anyway (Model A
> 0/44 capturable, Model B 0 passing locks). See
> `docs/status/arb_thesis_stopped_2026-07-07.md`. The criteria below are kept
> for the record; they are no longer pending.

**Readiness verdict: READY.** This memo commits a hard decision date and
pre-committed, symmetric criteria that let both efforts RESOLVE to continue-or-stop
mechanically from existing tooling. STOP is a first-class outcome here.

Owner-facing. Every threshold is **ASSUMED / owner-to-confirm** — adjust the
numbers, but do so *now*, before the last data, not on the date.

## 1. The honest starting picture (real numbers, read 2026-07-06)

Both models are trending toward STOP, and this memo does not hide that.

- **Model A (live automated in-play hedge):** the joint capturable rate is **0**
  (taker and maker), from **435 rows / 44 edge-moments across ~one lopsided MLB
  game**. The binding constraint is gate (b): the Kalshi hedge first fills only at
  **~8¢ slippage** (0.614 fill at 8¢, 0.75 at 10¢; **0 at ≤5¢**) while the edge is
  ~3¢ — so when it fills, it fills at a price that no longer locks. Critically,
  **0 of 44 edge-moments were on balanced games** (all lopsided, all favorite-side
  hedges), so Model A's core case *has never been observed*, plus Over-Ask (gate e)
  is an unpatchable standing risk. Nothing here yet supports viability. CONFIRMED.
- **Model B (pre-game Gate 1):** the finder works — ~**124 signals** sit in a
  sane qualifying EV band [0.02, 0.05) — but the lock stage yields **0 passing
  locks** over the observable window (lock_scan 2026-07-04→07-06), with
  `below_lock_floor` on ~100% of ~5,200 evaluations. Near-misses exist (a few
  plausibly-priced candidates reached locks of ~$1.9–3.4 / 5–6%, i.e. above the
  abs floor) but none cleared the full composite gate. A data-artifact tail
  (7 signals EV≥0.30, implausible locks) must be excluded from any honest count.
  CONFIRMED.

Read plainly: on today's trajectory, **Model A likely resolves STOP** (structural
5¢ hedge miss + zero balanced samples), and **Model B is closer but unproven**
(near-misses, 0 passes) — it has the stronger claim to the remaining runway.

## 2. Hard decision date + horizon

**Decision date: 2026-07-20 (14 days; owner-to-confirm).** Justification by what
the window can actually gather:
- **Model B:** matches the Gate-1 horizon (≥10 surviving locks over ≥2 weeks). By
  2026-07-20 the shadow has ~2 weeks of lock runway — enough to see whether *any*
  locks pass or whether near-misses cluster, and time to model one real HR promo.
- **Model A:** 2 weeks of dense July baseball + WNBA + NBA Summer League *should*
  produce balanced and basketball live games — the samples Model A needs to become
  a rate instead of a one-game descriptive. **Honest caveat:** if that window
  still yields ~0 balanced edge-moments (as the last ~4 days did), Model A cannot
  be shown viable and **defaults to STOP** — absence of the core case by the date
  is a STOP, not grounds to extend. This is the shortest window that can decide
  both; it does not move.

## 3. Pre-committed, falsifiable, SYMMETRIC criteria (defined now)

### Model A — live automated hedge (CONTINUE requires ALL of A1–A3)
| # | Metric (from `livecollect.py analyze`) | CONTINUE | STOP | ASSUMED |
|---|---|---|---|---|
| A1 | **Balanced-game edge-moments** accumulated (`gate_b_maker.by_game_balance.balanced.n`) | **≥ 30** | **< 10** | owner-to-confirm |
| A2 | **Hedge-fillability on balanced edge-moments** (`by_game_balance.balanced.maker_frac`, the binding constraint; stable≈0.89 / avail already pass) | **≥ 0.20** | **< 0.10** | owner-to-confirm |
| A3 | **Fill economics** — `gate_b_sweep` min-slippage-to-first-fill vs the net edge on balanced games | **min-slip ≤ net edge** (fills at a price that still locks) | **min-slip > net edge** (fills only above the edge) | owner-to-confirm |

- **10–30 balanced-n or 0.10–0.20 fill** = marginal → **default STOP** (owner may override).
- **Standing qualifier (account longevity / gate e):** even if A1–A3 pass, CONTINUE
  means "build a *bounded* live pilot with a hard kill-switch and max-stake cap,"
  never "scale." If the owner's gate-(e) HAR shows Over-Ask is common or slow for
  small in-play stakes, **STOP regardless of A1–A3**.

### Model B — pre-game Gate 1 (CONTINUE requires B1 **or** (B2 **and** B3))
| # | Metric (from `signals.py scan` + `odds.sqlite3` trades, artifacts excluded) | CONTINUE | STOP | ASSUMED |
|---|---|---|---|---|
| B1 | **Passing locks** by the date (`trades.decision='pass'`, excluding EV≥0.30 artifacts) | **≥ 3** | **0** | owner-to-confirm (full bar ≥10/2wk) |
| B2 | **Near-miss clustering** — plausibly-priced candidates (`|value_leg_ev| ≤ 0.10`) with `predicted_lock ≥ 50% of floor` | **≥ 5** | **< 2** | owner-to-confirm |
| B3 | **Bonus-adjusted EV** — model one realistic HR promo (odds-boost / partial-free leg) on the best near-misses; does it move ≥1 over the passing bar? | **yes, ≥ 1** | **no** | owner-to-confirm |

- B1 ≥3 alone = CONTINUE. If B1 = 0, CONTINUE only if **both** B2 (near-misses
  cluster near the bar) **and** B3 (a real promo converts one) hold — otherwise STOP.
- **Data-quality qualifier:** any "pass" or near-miss driven by an artifact price
  (EV ≥ 0.30, implausible lock) does not count.

## 4. The hard decision rule

| Model A | Model B | Decision — specific, not "gather more" |
|---|---|---|
| CONTINUE | CONTINUE | Build the **bounded live pilot** (kill-switch, max-stake cap) **and** keep the pre-game shadow to the full Gate-1 bar. |
| CONTINUE | STOP | **Shelve the pre-game shadow** (stop the Gate-1 candidate scan / lock scan); focus remaining effort on the bounded live pilot. |
| STOP | CONTINUE | **Shelve live automation entirely** — stop `livecollect`, archive the live-hedge gate work, do **not** build placement. Keep the pre-game shadow running to ≥10/2wk; redirect all live-hedge effort into the pre-game leg (bonus modeling, threshold tuning). |
| STOP | STOP | **Stop the automated-edge thesis.** Shelve live automation; downgrade the pre-game shadow to a lightweight CLV-only monitor or kill it. The "beat retail lines by hedging at retail size" premise is unproven — redirect effort off building. Keep only the local odds feed (cheap infra) if a monitor is still wanted. |

## 5. Anti-drift clause (binding)

- **The date does not move.** The decision is made on **2026-07-20** using whatever
  data exists then, via the **existing** tooling below — *no new instrument*.
- **Named, forbidden escape hatches:** "one more tooling round"; "extend the window
  two more weeks"; "build one more measurement / a finer collector"; "the sample is
  still too small, let's wait." A too-small or all-lopsided Model-A sample on the
  date is itself a **STOP** (absence of the core case ≠ license to extend).
- **Enforcer:** this committed memo + the fixed date. The criteria are mechanical
  reads, so the call is arithmetic, not a debate. If the owner wants different
  thresholds, they change them **before** the date, in this file.

## 6. What to run on the decision date (read-only; mechanical)

```
# Model A — live gates from accumulated rows
py -3 livecollect.py analyze --db live_probe.sqlite3
#   read: joint_capturable.{taker,maker}_joint_fraction;
#         gate_b_maker.by_game_balance.balanced.{n, maker_frac, taker_frac}  (A1, A2)
#         gate_b_sweep.grid[*].min_slippage_to_first_fill vs edge ~3c        (A3)

# Model B — pre-game Gate 1
# pipeline sanity: pinned to the fixture's era (a literal decision-date --now
# correctly yields qualifying=0 because the fixture is stale); expect
# "rows=8 qualifying=1"
py -3 signals.py scan --payload fixtures/sample_payload.json --now 2026-06-12T22:00:00Z

# B1/B2 (fixed 2026-07-07 per audit C1+C2, pre-date as §5 allows: no sqlite3
# CLI exists on this host, and the original COUNT(*) counted per-poll
# evaluation ROWS — one lock persisting three 2-min ticks would read B1=3.
# The criteria's written unit is distinct locks/candidates; count that.
# status='candidate' excludes go_no_go re-check rows. Thresholds unchanged.)
py -3 - <<'EOF'
import sqlite3
c = sqlite3.connect("file:odds.sqlite3?mode=ro", uri=True)
q = lambda s: c.execute(s).fetchone()[0]
print("B1 =", q("SELECT COUNT(*) FROM (SELECT DISTINCT event_id, hr_side FROM trades"
                " WHERE decision='pass' AND status='candidate' AND value_leg_ev < 0.30)"))
print("B2 =", q("SELECT COUNT(*) FROM (SELECT DISTINCT event_id, hr_side FROM trades"
                " WHERE ABS(value_leg_ev)<=0.10 AND predicted_lock >= 0.75)"))
EOF
#   (Git Bash heredoc; in PowerShell run `py -3` and paste the block.)
#   B2's 0.75 = 50% of the 1.5 abs floor, unchanged.
#   B3: apply a modeled promo to the top near-miss predicted_locks by hand.
```

All reads are `mode=ro`; nothing here places a bet, mutates a DB, or touches the
poller/collector. The point of this memo is that on 2026-07-20 the answer is
already defined — including, on the current trajectory, a very real STOP.
