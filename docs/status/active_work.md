# Active Work Registry

One line per in-flight, multi-session effort. Add a line when you start work
that will outlive your session; delete it when the work is committed and done.
Git history and `git status` remain the ground truth — this file only names
intent so agents (Codex, Claude, Fable) don't collide.

Format: `- YYYY-MM-DD | owner | description`

## In flight

- 2026-07-07 | owner | **ARB THESIS STOPPED (Models A + B) — DONE, decided early.** HR data path cut off (403 since 13:18Z, no paid Odds-API fallback) removed the leg both models need; STOP was the trending outcome anyway. Poller (`fetcher.py`) stopped + "SPORT BET poller watchdog" DISABLED; per-source HR alarm ceases with it. `livecollect.py` KEPT RUNNING (it is Plan D's collector — do NOT stop it or its autostart task). Resolves `bounded_final_test.md` as STOP. Record: `docs/status/arb_thesis_stopped_2026-07-07.md` (+ outage detail in `hr_outage_2026-07-07.md`).

- 2026-07-07 | claude | **Plan D shadow measurement** (slow-window Kalshi tennis, no HR leg — candidate successor thesis, FIREWALLED from the 07-20 arb decision). Phase-0 verdict INSUFFICIENT DATA (1/8 matches); rule frozen 2026-07-07 (4 bars incl. power-de-vig survival ≥0.50). Collector accrues Wimbledon matches through ~07-12; re-run `py -3 tools/replay_slowwindow.py` at 8 matches / 1,500 ticks → binding PASS/FAIL (projected ~07-10/11). **POLYMARKET IS PRIMARY (owner decision 2026-07-07):** its pre-registered rule is binding on its own sufficiency via `py -3 tools/replay_poly.py` (projected ~07-12 ± 2; a Polymarket FAIL ends Plan D, no third venue); Kalshi verdict (~07-10/11) is diagnostic. Both venues collect unattended: livecollect task (Kalshi+Pinnacle) + "SPORT BET polyprobe autostart" task (Polymarket; single-instance lock; post-Wimbledon discovery via live_probe pair cross-check). **Fable access ends 2026-07-08; all remaining steps are mechanical — see plan doc "Executing without Fable" table.** Owner: PC on 09:30–20:00Z; from 07-11 daily `py -3 tools/verify_tennis_comps.py`. See docs/design/plan_d_tennis_slowwindow.md + docs/status/plan_d_phase0_findings.md.

- 2026-07-06 | owner | **[RESOLVED 2026-07-07 as STOP]** the 2026-07-20 bounded go/no-go was decided early by owner decision (HR data cutoff) — see the ARB THESIS STOPPED line above and `docs/status/arb_thesis_stopped_2026-07-07.md`. The 07-20 arithmetic is no longer pending.
- 2026-07-03 | fable | Phase 1 complete and operational: poller restarted with lock-scan wiring, ntfy push live (topic redacted), MLB settlement matrix filled and owner-verified (in-app rules 2026-07-04; suspended games ALIGNED at 48h, worst case = pre-start postponement -> unwind Kalshi at market). Views: board.py (--watch), digest.py, phone pushes; confirm flow: locks.py check (interactive or --ticket/--hr-odds). Shadow running toward Gate 1 (>=2 wks, >=10 surviving locks). Review backlog: shared edge pairing helper, fee-rate config threading, requests.Session pooling, test-double consolidation.

## Explicitly not tracked

Single-session fixes, docs edits, and anything already visible as a commit.
