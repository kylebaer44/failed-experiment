# Doc Index

Every active doc in this repo is listed here. `tools/check_docs.py` fails if a
doc under `docs/` is missing from this index. Status labels: `implemented`
(matches code), `planned` (describes intended work), `stale` (known out of
date — fix or delete).

## Active docs

| Doc | Status | Purpose |
|---|---|---|
| `AGENTS.md` | implemented | North star: what the project is, guardrails, change gate. Read first. |
| `CLAUDE.md` | implemented | Session-start checklist for Claude. |
| `docs/doc_index.md` | implemented | This index. |
| `docs/status/active_work.md` | implemented | Registry of in-flight multi-session work across agents. |
| `docs/design/trading_design.md` | planned | Authoritative trading design: HR×Kalshi lock strategy, execution, safety, gates. |
| `docs/design/local_odds_feed.md` | implemented | Self-hosted local odds feed (`localodds.py`): per-book adapters, merge, config, per-source coverage, smoke test. |
| `docs/design/live_hedge_phase1.md` | planned | Live in-play hedge Phase-1 measurement spec + go/no-go gates (design only; no execution). |
| `docs/design/hr_placement_gate_e_assessment.md` | planned | Gate (e) feasibility assessment: can Hard Rock placement be automated fast/reliably enough for live hedging (decision-support; no placement tool). |
| `docs/design/hr_placement_overask_workaround.md` | planned | Gate (e) follow-up: whether Over-Ask can be legitimately worked around (narrow, provisional; decision-support, no tool). |
| `docs/status/bounded_final_test.md` | implemented | Committed go/no-go decision memo: hard date (2026-07-20) + pre-committed symmetric CONTINUE/STOP criteria for the live hedge and pre-game Gate-1 models. |
| `docs/operations.md` | implemented | Operations runbook (growth trigger 2): the three task-owned processes, locks/logs, restart rules, the logged-off gap, alarm surfaces, daily health checks. Absorbed the two transient handoffs (folded + deleted 2026-07-07). |
| `docs/status/tennis_gate0_findings.md` | implemented | Tennis GATE 0 live-probe findings (2026-07-06): Pinnacle sport-33 API shape, HR tier discrimination, the 7/7 referee pairing result, and the fail-closed resolution mechanism the verdict rests on. |
| `docs/status/tennis_gateb_findings.md` | implemented | Tennis gate-(b) unlock findings (2026-07-06): Kalshi ticker grammar decoded over 3,854 markets, yes_sub_title resolution + side mapping, the fail-closed matcher design, and the owner settlement brief (pulled rules text). |
| `docs/status/adjacent_ideas.md` | implemented | Decision-support for 2026-07-20: Fable brainstorm of adjacent money-making ideas (verified shortlist) + first CLV backfill findings (inconclusive — 306 distinct bets, only 6 value entries with closes; distinct-bet counts are the honest unit). Post-decision options only. |
| `docs/design/plan_d_tennis_slowwindow.md` | planned | Plan D (candidate successor thesis): slow-window Kalshi tennis trading — phased plan, pre-committed Phase-0 verdict rule, Phase-1/2 gates, adverse-selection analysis. Firewalled from the 2026-07-20 arb decision. |
| `docs/status/plan_d_phase0_findings.md` | implemented | Plan D Phase-0 replay findings (2026-07-06): INSUFFICIENT DATA verdict (1/8 matches), non-binding descriptive metrics + named confounds (longshot de-vig artifact), MLB methodology validation, accrual projection. |
| `docs/design/market_scout_prompt.md` | implemented | Archived Market Scout execution prompt (executed early 2026-07-07 by owner decision; kept for re-census runs and as the candidate Phase-0 charter template). |
| `docs/design/market_scout.md` | implemented | Market Scout results (2026-07-07): 41k-market liquidity census (tools/scout.py → scout.sqlite3), referee registry with sharpness labels, calibration-harness spec, shortlist (#1 Polymarket station weather, #2 crypto). Measurement still gated on the Plan D verdict. |
| `docs/status/audit_2026-07-07.md` | implemented | Whole-system read-only audit (pre-verdict): §6 dry-run results, severity-ranked findings with actionability tags (worst: B1/B2 row-counting + missing sqlite3 CLI; live: HR 403 feed stall), per-workstream verdicts, stale-doc sweep, top-5 actions. |
| `docs/status/hr_outage_2026-07-07.md` | implemented | HR feed 403 outage impact memo (refreshed per disposition run): timeline, B1/B2 runway lost, STOP-by-outage interpretation note, owner-decision menu, no-circumvention boundary. |
| `docs/status/arb_thesis_stopped_2026-07-07.md` | implemented | Decision record: Models A + B STOPPED by owner 2026-07-07 (HR data cutoff + no paid fallback), resolving bounded_final_test as STOP early. Poller stopped + watchdog disabled; livecollect KEPT for Plan D. |
| `docs/status/plan_d_verdict_2026-07-08.md` | implemented | Plan D Phase-0 verdict record (2026-07-08): FAIL on both venues at sufficiency (reversion 0.496 poly / 0.538 Kalshi vs the 0.60 bar) — Plan D dead per the binding Polymarket rule. Same-day owner decision: full wind-down (collectors stopped, Market Scout declined, nothing running). |

## Source of truth

Code and tests are the source of truth for all mechanics (thresholds, fees,
sizing math). Docs record intent and constraints; when a doc and code disagree
about a number, the code is right and the doc is stale.

## Growth triggers

Do not add docs ahead of these. When one fires, add what it names and extend
`tools/check_docs.py` to enforce it.

1. **Kalshi auto-execution work begins** → add an execution safety contract
   (`docs/agents/change_contracts.yml`) and an execution subsystem doc before
   any order-placement code merges.
2. **A second long-running process or live DB schema migrations** → promote the
   poller guardrail in `AGENTS.md` into an operations doc. **ACTIONED
   2026-07-07** → `docs/operations.md` (three task-owned processes existed).
3. **`docs/` grows past ~6 files** → split this index into per-area indexes.
   **Explicitly DEFERRED 2026-07-07:** 17 docs but one flat index is still
   navigable and two binding decision dates land within two weeks — split
   after them if docs keep growing.
