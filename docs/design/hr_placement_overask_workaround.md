# Gate (e) follow-up: can Over-Ask be worked around for automated live HR betting?

Status: **decision-support assessment only.** No bet placed, no tool built, no
credential handled, no anti-fraud/geo/identity control touched. Extends
`hr_placement_gate_e_assessment.md`. Evidence: Hard Rock's **public** web bundle
(read-only) + the collector's accumulated `live_probe.sqlite3` (read-only, 131
in-play MLB rows, ~36 min of BOS@LAA on 2026-07-06).

## Crux measurement (added — `livecollect.py analyze`, gate (e))

The analyze step now classifies each profitable edge-moment by whether HR's line
was **STABLE** (moneyline unchanged across a ~30 s lookback ⇒ `LIVE_ODDS_INCREASE`
would not fire ⇒ legitimately capturable) or **MOVING** (price changed, or HR
suspended). Preliminary run on accumulated rows (244 rows, **2 MLB games only —
small sample, PRELIMINARY**): of **29** profitable edge-moments, **24 STABLE / 5
MOVING → 0.83 STABLE fraction** (MLB). This is the first direct evidence that the
beatable edges are *not* confined to moving HR lines — the narrow workaround's
core premise survives its first test. **Caveat:** STABLE means "unchanged at the
collector's ~15 s sampling resolution," an **upper bound** on true capturability —
HR moves faster than the cadence are invisible. An owner HAR of real in-play
placements remains the pairing evidence that confirms the actual accept-vs-Over-Ask
rate. Re-run `livecollect.py analyze` as more games accumulate.

## Gate (b) maker-fill estimate + balance/hedge-side split (added)

The binding constraint is gate (b): as a **taker** the Kalshi hedge was 0/44
fillable (ask 5–8¢ off fair vs a 3¢ budget). `analyze` now also models a **maker**
order — resting a Kalshi limit buy on the hedge side at `fair + maker_offset`
(ASSUMED 0.01) and inferring a fill if the hedge-side ask reaches that price within
`maker_fill_window_seconds` (ASSUMED 60) — and tags each edge-moment by game
balance and hedge side. Preliminary run (435 rows, **still essentially one lopsided
MLB game**): maker **0/44** as well, and the tags show **100 % lopsided / 100 %
favorite-hedge** — i.e. there are **zero balanced-game or longshot-hedge
edge-moments in the sample**, so neither taker nor maker has been tested in the
regime where it might succeed. Dual joint capturable rate: **taker 0/44, maker
0/44**. So on this sample maker does **not** fix gate (b) — but the sample cannot
answer the question (it is one price regime in one game). **Maker-fill is a PROXY**:
15 s snapshots store resting depth, not the trade tape, so a "fill" is inferred
when a later snapshot's ask crosses your resting price; it can **understate**
(misses a seller hitting your resting bid without the displayed ask crossing) and
**overstate** (ignores queue position and your own order's impact), and sees no
intra-tick executions. Necessary-but-not-sufficient, like the stable-line fraction.
Re-run once **balanced** games accumulate; the true maker rate needs live placement
or trade-tape data.

## Verdict: **NARROW WORKAROUND (limited conditions) — provisional**

There is a legitimate path, but a thin one: **small stakes, placed fast on a
websocket-fresh, currently-stable HR price, in MLB dead-ball windows, with HR as
the value leg placed first and the Kalshi hedge fired only after HR is accepted
(Over-Ask ⇒ abort, not a naked leg).** It works only where the hedge edge comes
from **Pinnacle moving while HR sits stable**, not from HR mid-move. It is
**provisional**: the decisive evidence (an owner HAR of real in-play accepted vs
Over-Asked bets) is still missing, and it is coupled to gate (a) — if edges only
appear on moving HR lines, the workaround and the edge are mutually exclusive and
the answer collapses to **NO VIABLE WORKAROUND**.

Crucially, this is NOT achieved by making automated bets "look human" or evading
any control — that is circumvention, is refused, and is out of scope. It is a
change to **when / what / how-much** is bet through the normal accepted flow.

## Reframe confirmed by evidence

Over-Ask is a **server-side** decision returned in the placeBets response. The
bundle exposes its trigger reason codes, and they are specific, not a blanket
"sharp bet" flag:
- **`LIVE_ODDS_INCREASE`** — the odds moved (longer, in the bettor's favor)
  between selection and submit → the moved-line trigger. CONFIRMED (bundle).
- **`MAX_STAKE` / stake limits** — `betsWithWagersOverStakeLimitsOverAskUnavailable`
  ties Over-Ask to bets whose wager exceeds auto-accept stake limits. CONFIRMED.
- Prices are pushed in near-real-time over the **Mercury websocket**
  (`wss://mercury.hardrocksportsbook.com/websocket`). CONFIRMED — so the client's
  displayed price tracks HR's server closely; display-lag is small.

Implication: the two code-visible Over-Ask triggers are **legitimately
avoidable** — bet **under the stake limit** (avoids `MAX_STAKE`) and bet **fast on
a websocket-current, non-moving price** (avoids `LIVE_ODDS_INCREASE`). What is
**not** legitimately avoidable is a trader **manually** Over-Asking a sharp
account, or the case where HR's own line is actively moving at submit.

## Mechanism-by-mechanism

**1. Beat-the-line-update (the core angle).** The bet must be a normal bet at
HR's *current* price, not a bet off a price HR has already moved from. Because HR
pushes prices over the Mercury websocket, a bet placed immediately on a
websocket-fresh price is usually at HR's server-current price → no
`LIVE_ODDS_INCREASE`. The hedge edge legitimately arises when **Pinnacle** has
repriced and HR has not yet — HR's line hasn't "moved," it's just slower than the
sharp market, so betting it is a normal accepted bet. **PLAUSIBLE**, but only for
Pinnacle-led edges on a stable HR price; when HR itself is mid-move,
`LIVE_ODDS_INCREASE` fires. Real accept rate UNKNOWN without a HAR.

**2. Work WITH Over-Ask (auto-accept the counter-offer).** The documented
`placeOverAskBets` handshake returns a trader counter-offer. Auto-accepting it
when it still clears the lock floor is legitimate — but it is **trader-paced
(seconds to longer)**, breaking sub-second locking, and the counter price is
usually worse (may not clear the floor). **REJECTED as a primary mechanism** for
live locking; usable only as a rare fallback on slow spots. CONFIRMED mechanism,
latency ASSUMED trader-paced.

**3. Low-trigger windows.** The line data supports this for MLB: over ~36 min the
HR moneyline was **OPEN ~94%** of ticks and its **price stayed unchanged on ~91%**
of consecutive 17s intervals (moved on only 10/110). MLB's discrete, between-pitch
structure gives long stable windows where a bet at the displayed price is a normal
bet. Small stakes stay under the `MAX_STAKE` trigger. **SUPPORTED for MLB;**
basketball (suspension-heavy) is worse (matches gate (d)). Caveat: 17s cadence
can't see sub-second move latency, and stable windows are also low-edge windows.

**4. Leg sequencing (the key risk reframe).** Place **HR (the value leg) first and
fire the Kalshi hedge only after HR returns ACCEPTED** (never on Over-Ask). Then
Over-Ask is not a naked-leg event — it's an **abort**: no Kalshi leg is placed, so
the failure mode is a *missed opportunity*, not a loss. This converts Over-Ask
from catastrophic (per the original assessment) into a **fill-rate** problem.
Leading with Kalshi instead would strand a premium insurance position if HR then
Over-Asks — worse. **SUPPORTED** (consistent with AGENTS.md "value leg first").

**Combined viable shape:** small-stake, fast, websocket-fresh HR placement in MLB
stable windows, HR-first with abort-on-Over-Ask, hedging Pinnacle-led edges. This
is the "narrow workaround."

## Latency & reliability

- Happy path (accepted): HR place→confirm **ASSUMED ~0.3–1.0 s** (read-API
  analogy) + Kalshi order (real API, sub-second) → total place→lock **~1–2 s** when
  accepted. Plausibly within budget. ASSUMED (no HAR).
- Over-Ask path: trader-paced seconds+ — used only as an **abort signal**, so it
  costs a missed hedge, not latency in the lock. CONFIRMED mechanism.
- Reliability is dominated by **fill rate**, not naked-leg loss (given sequencing):
  UNKNOWN and gate-(a)-coupled. If edges cluster on HR moves, fill rate is low.

## What it would require to build (scoped, not built)

Components: a websocket-freshness gate (only bet when HR's price is
websocket-current and unchanged for a short dwell — to avoid `LIVE_ODDS_INCREASE`);
small-stake sizing kept under the auto-accept limit; HR-value-leg-first sequencing
with **abort-on-Over-Ask** (fire Kalshi only on ACCEPTED); a counter-offer handler
that declines (or accepts only if it still clears the floor within a time budget).
Hardest part: reliably classifying "HR price is stable & current" in real time so
placements land as normal bets, and **accepting a low fill rate** as the cost of
never Over-Asking.

## Residual risks

- **Gate-(a) coupling / mutual exclusivity:** the biggest risk. If profitable HR
  edges exist only when HR is mid-move, then avoiding Over-Ask (bet only on stable
  HR) avoids the edge too → NO VIABLE WORKAROUND. Only real edge data resolves this.
- **Account flagging over time:** a trader can manually Over-Ask (or limit) a
  consistently sharp account regardless of the code triggers. The "fix" for that
  would be to look less sharp — **circumvention, refused** — so this is an
  unpatchable longevity/reliability risk, not something to engineer around.
- **Naked-leg exposure:** bounded to near-zero by HR-first + abort-on-Over-Ask,
  *provided* HR's ACCEPTED response is authoritative before Kalshi fires; a
  late HR reversal after "accepted" would strand a leg (ASSUMED rare, UNKNOWN).
- **Breakage:** websocket format, stake limits, and Over-Ask codes can change on
  app updates and silently degrade fill rate or strand hedges.

## Owner decisions + highest-value missing evidence

1. **Highest-value evidence (still missing):** an owner HAR of several **manual,
   small-stake in-play** placements — some on stable prices, some right after a
   move — showing the real **accept vs Over-Ask rate**, the actual auto-accept
   **stake limit**, counter-offer latency, and whether a manual sharp-review
   exists beyond the coded triggers. This converts every "provisional" here to a
   verdict. Owner's call (their account); tooling observes only, never places.
2. **Proceed conditionally?** Pursue the narrow workaround only if gate (a)
   independently shows enough **Pinnacle-led** (HR-stable) edges to matter —
   otherwise stop.
3. **Sports scope:** MLB only (stable windows); treat basketball as out unless
   data says otherwise.
4. **Accept the longevity risk** that a sharp account may get manually
   Over-Asked/limited over time, with no legitimate remedy.

## Claim discipline

- Over-Ask triggers include `LIVE_ODDS_INCREASE` (moved line) and `MAX_STAKE`
  (stake limit) — **CONFIRMED** (bundle reason codes).
- Prices pushed via Mercury websocket (small display-lag) — **CONFIRMED** (bundle).
- HR in-play MLB line is stable ~91% / OPEN ~94% → stable windows are common —
  **CONFIRMED** (live_probe.sqlite3, one 36-min game; small sample, ASSUMED
  representative).
- Small + fast + websocket-fresh placement avoids the two coded triggers —
  **ASSUMED** (follows from the codes; not confirmed against real accept data).
- HR-first + abort-on-Over-Ask bounds naked-leg risk, making Over-Ask a fill-rate
  problem — **CONFIRMED** (sequencing logic; AGENTS.md-consistent).
- Auto-accepting counter-offers enables fast live locking — **REJECTED**
  (trader-paced; worse price).
- A viable workaround exists in general — **NARROW / PROVISIONAL**: only under the
  combined conditions above, only if gate (a) supplies HR-stable edges, and only
  until a manual sharp-review erodes it. If edges exist only on HR moves, or if
  only anti-fraud-control circumvention would help (**refused**), the answer is
  **NO VIABLE WORKAROUND**.

No bet placed, no credential/token handled, no tool built, no anti-fraud/geo/
identity control touched, and the money pipeline and collector process were not
disturbed (live_probe.sqlite3 read strictly read-only).
