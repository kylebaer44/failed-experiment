# SPORT BET — Project Alignment

This document is the shared north star for every AI model working in this repo
(Claude, Codex, Fable). Read it first. It exists to keep all models in tune with
the owner's goals and intentions. Detailed design and mechanics are constructed
separately in Fable; this is the summary that frames that work.

## What this project is

A **personal, real-money betting tool** for one operator (the repo owner). Its
job is to **make money by hedging the same event across two venues** —
**Hard Rock** (a sportsbook) and **Kalshi** (a prediction market) — capturing the
spread between their prices to lock in profit.

It is not a product for other people, not a paper-trading experiment, and not a
volume play. Success is measured by real return, validated by line value.

## The core idea

When Hard Rock's price on an outcome and Kalshi's price on the opposing side
diverge far enough, you can take one side at Hard Rock and the hedging position
at Kalshi and **come out ahead no matter who wins**.

- **Pinnacle is the referee.** Pinnacle's de-vigged prices are the fair-value
  benchmark. They confirm a spread is real value and not an illusion from vig or
  a stale line. Pinnacle is never bet — it only judges.
- **Either venue can be the primary bet.** The hedge is symmetric; whichever
  venue offers the better price on its side is the one you lead with, and you
  hedge on the other. Direction is not fixed unless there's a concrete reason.
- **Hard Rock bonus bets amplify, they don't anchor.** A promo that makes the
  Hard Rock leg free raises the locked profit for the same prices. They're great
  when they appear, but they come and go at Hard Rock's discretion, so the
  strategy must stand on its own without them.

## How the two workflows combine

They are **coupled, not independent** — one feeds the other:

1. **Workflow A — the EV scanner (the finder).** Polls odds, uses Pinnacle
   de-vig to surface events where Hard Rock is pricing an outcome generously
   relative to fair value. This produces *candidates*.
2. **Workflow B — the hedge (the trade).** Takes a candidate, sizes the Kalshi
   position against the Hard Rock leg (net of Kalshi fees), and locks the
   profit. This is the trade that actually gets executed.

A is the filter that finds opportunities; B is the money.

## Execution model

- **Both legs are being automated (owner decision 2026-07-05).** The original
  design placed the Hard Rock leg by hand and judged automating it infeasible.
  The owner has **overridden that** to pursue fully-automated, simultaneous
  Hard Rock + Kalshi execution for **live in-play** hedging, where a few seconds
  of delay loses the line. Automated Hard Rock placement is now in scope.
  - **Gated, in this order:** (1) validate that a live edge actually exists
    (`docs/design/live_hedge_phase1.md`); (2) ship hard safety rails —
    max-stake caps, a kill switch, and strict **both-legs-or-abort** so a live
    Hard Rock bet is never left unhedged; only then (3) enable real-money
    automated placement. No automated placement before (1) and (2).
  - The owner has **explicitly accepted the ToS/account-risk tradeoff** of
    automating Hard Rock (bot placement can trigger account/balance closure, and
    HR is the only legal online book in the owner's state). The owner's stated priority is a
    **validated, profitable model**, not avoiding account risk.
- **Kalshi legs are executed automatically** — unchanged; still gated behind the
  owner's explicit sign-off on the order module.
- **Sequencing and leg-in risk** (one side filling before the other completes)
  stay first-class concerns. Automating the HR leg *shrinks* the leg-in window
  from human speed (tens of seconds) to machine speed (sub-second) — much of what
  makes live hedging viable at all — but the both-legs-or-abort guarantee is
  mandatory, and anything that places/sizes/authorizes a live trade still needs
  the owner's explicit sign-off (see Guardrails).

## How we measure success

- **CLV (Closing Line Value) is the health metric.** Did our price beat
  Pinnacle's closing line? In any single bet luck dominates, but consistent
  positive CLV is the reliable early proof that the edge is real — before
  win/loss variance has time to confirm it.
- **ROI / locked profit is the outcome metric.** CLV says the edge is real;
  realized return says it made money.

## Guardrails for AI models

This tool moves **real money**, and the Kalshi side is **automated**. When
working here:

- Treat anything that places, sizes, or authorizes a live Kalshi trade as
  high-stakes. Do not weaken safety checks, bypass confirmations, or ship
  order-placement changes without the owner's explicit sign-off.
- Never fabricate prices, probabilities, or edges. If data is stale, missing, or
  ambiguous, surface it — a wrong number here loses money.
- Keep Pinnacle as a read-only referee; never route a bet to it.
- When in doubt about strategy specifics, defer — the detailed mechanics are
  owned by the operator and constructed in Fable, not invented here.

## Where detail lives

This document is intentionally a summary. The specific trigger thresholds, hedge
sizing math, cash-vs-bonus modeling, and Kalshi execution design are worked out
in **Fable**. When those details and this summary disagree, this document's
intent wins; the numbers are Fable's to define.

**Once a mechanic lands in code, the code is the source of truth for it.**
Thresholds, fees, and sizing math live in `config.json`, `edge.py`, and
`hedge.py` — read them there; do not trust a doc (including this one) for a
number the code already defines.

## Working in this repo

- **Docs index:** `docs/doc_index.md` lists every active doc and the growth
  triggers for adding more. In-flight multi-session work is registered in
  `docs/status/active_work.md` — check it at session start, add a line when
  starting work that outlives your session.
- **Change gate:** a code change is done when (1) the test suite passes
  (`py -3 -m unittest discover -s tests`) and (2) the
  scanner pipeline has been exercised end-to-end offline against
  `fixtures/sample_payload.json` and still produces sane signals — one command:
  `py -3 signals.py scan --payload fixtures/sample_payload.json --now 2026-06-12T22:00:00Z`
  (`--payload` runs against an in-memory DB by default so it cannot touch the
  live `odds.sqlite3`; `--now` pins the clock to the fixture's era so the
  freshness/lead gates are exercised and the qualifying ticket surfaces). No
  live API call is required to validate a change.
- **The poller may be running live.** Do not kill or restart it, and do not
  delete `poller.log`, without the owner's approval.
- **Docs stay true:** if a behavior-changing edit affects anything a doc
  claims, update the doc in the same session or state why no update is needed.
  `py -3 tools/check_docs.py` verifies the skeleton structurally.
