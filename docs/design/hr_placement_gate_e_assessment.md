# Gate (e): Hard Rock programmatic-placement feasibility — assessment

Status: **decision-support assessment only** (docs/design/live_hedge_phase1.md
§3(e)). This does not place a bet, drive the owner's account, handle any
credential, or ship a placement tool. It characterizes — from Hard Rock's
**public** web bundle (unauthenticated, read-only) — whether the account bet-slip
flow could be automated *fast and reliably enough for live hedging*, and names
the one piece of evidence that would make the verdict definitive.

## Verdict: **INFEASIBLE for live hedging (provisional)** — a placement API exists, but the fast-and-reliable-enough bar is very likely not met

Bare programmatic placement is plausibly **FEASIBLE-WITH-EFFORT** (there is a real
authenticated JSON `placeBets` endpoint). But the mission's actual bar —
automating it *fast and reliably enough to hit live in-play lines* — is very
likely **not** met, dominated by two controls that bite precisely in the live
case: an **Over-Ask human-trader-review handshake** on any moved/large bet, and a
**GeoComply** geolocation attestation gating every online placement. Provisional
because the decisive evidence (an owner-provided authenticated network capture)
was **not supplied**; see "What would settle it."

## Key missing evidence

The safest and most decisive source — an **owner-provided HAR / devtools network
capture** of the owner manually completing a real bet-slip placement — was **not
provided** (searched the repo; none present). Without it, request *shape* and
client-side gating are readable from the public bundle (CONFIRMED), but real
round-trip latency, token lifetimes, GeoComply cadence, and Over-Ask frequency
are **ASSUMED/UNKNOWN**. I did **not** substitute account-driving to obtain it.

## 2. Placement flow shape (from the public bundle)

- **Endpoint:** `POST https://api.hardrocksportsbook.com/sportsbook/v1/api/placeBets`
  (`sportsbookApiURL + "/placeBets"`). CONFIRMED (bundle endpoint map).
- **Request body:** a `{PlaceBetsRequest: {...}}` object built from the bet-slip —
  `selections`, `stake`, `channel`, `currency`, `metadata`; the client rejects a
  payload "missing PlaceBetsRequest". CONFIRMED (bundle validates this).
- **Auth per request:** `Authorization: Bearer <session JWT>` +
  `Content-Type: application/json`; a request interceptor also injects device /
  trace headers. The JWT comes from the login/device flow (below). CONFIRMED
  (header-injection code present); token *lifetime* UNKNOWN.
- **Pre-placement gate:** for online (non-retail) users the code path is
  `if (!isRetail && !noGeoComply) { … GeoComply init/check … }` before submitting
  — i.e. a **GeoComply geolocation token is required to place**. CONFIRMED.
- **Odds-acceptance handshake = Over-Ask.** The response is parsed into
  `acceptedBets` / `rejectedBets` / `overAskBets`. When a selection's price moved
  (or the stake trips a limit), the bet enters an **Over-Ask** state:
  `overAskStage = underReview`, `traderTimerEnabled = true`, and the book may
  return a **counter-offer** (`hasCounterOffer`, "Overask presented and under
  review") that the bettor must explicitly accept via a **second** call
  (`placeOverAskBets`). CONFIRMED (bundle: over-ask state machine + trader timer).
  This is the crux: the moved-line case — the normal case in live play — is
  routed to a **human trader review with a timer**, not an instant accept/reject.

## 3. Obstacles to automation

- **Over-Ask trader review (highest impact).** Not a signing/rate hurdle — a
  *business* control that puts a human in the loop exactly when the live line has
  moved. It injects human-paced, unbounded latency and a counter-offer
  negotiation into the one scenario live hedging depends on. Raises cost from
  "engineering" to "structurally incompatible with sub-second locking." CONFIRMED
  it exists; how often it triggers for small in-play stakes is UNKNOWN (the
  capture would show this).
- **GeoComply geolocation attestation.** A dedicated compliance SDK that proves
  physical presence in a licensed state; commonly needs a native helper/plugin
  and produces a short-lived geo token per session/placement. Automating it
  headlessly is a well-known hard problem and a ToS-sensitive area. High cost.
  CONFIRMED gating; token cadence UNKNOWN.
- **MIRACL device-bound auth.** Passwordless zero-knowledge PIN / device
  registration (`miracl-device-registration`, `otp-signin`) — auth is tied to a
  registered device, so a bot must reuse a provisioned device identity rather
  than log in freely. Medium-high cost. CONFIRMED present.
- **Socure + device fingerprint / attestation.** Identity/anti-fraud SDK and
  `deviceId`/`fingerprint` signals on requests — anomalous automation risks
  flags/lockouts. Medium cost, and a reliability risk over time. CONFIRMED present.

Descriptions are neutral characterization for a go/no-go; this document does
**not** provide a way to defeat any of them.

## 4. Latency & reliability estimate

- **Happy path (no price move):** a single authenticated `placeBets` round-trip —
  **ASSUMED ~0.3–1.0 s** by analogy to the read API's observed latencies (HR
  GraphQL/ladder were ~0.3–1.6 s this session). Plausibly within the ≤1–2 s bar
  *when nothing moves*. ASSUMED (not measured — needs the capture).
- **The live path (price moved) breaks the bar:** an Over-Ask review is
  seconds-to-longer and human-gated, with a counter-offer requiring a second
  accept round-trip. For live in-play bets — which move constantly — this is the
  *expected* path, not the exception. Reliability for "hit a live line and lock"
  is therefore **low**. CONFIRMED mechanism; frequency UNKNOWN.
- **Other reliability risks:** session-JWT expiry mid-sequence, GeoComply token
  refresh stalls, and market suspension between quote and submit (gate (d) —
  a suspended market can't be hit at any speed). All ASSUMED material.

## 5. What a future placement implementation would require (scoped, not built)

Components: a provisioned/registered device identity (MIRACL), a live session-JWT
manager, a GeoComply token pipeline (likely a native helper), a bet-slip payload
builder, and — the hardest part — an **Over-Ask handler** that copes with
human-trader review + counter-offers under a live time budget. Effort: high;
fragility: high (breaks on app updates to any of auth/geo/anti-fraud/over-ask).
The Over-Ask dependency is the part most likely to make the whole effort
un-viable for live hedging regardless of engineering polish.

## 6. Risks

- **Account/ToS exposure:** automating an authenticated betting account and
  driving GeoComply/anti-fraud is squarely ToS-sensitive; realistic outcomes
  include limits, holds, or closure. The owner has accepted account/ToS risk
  (AGENTS.md 2026-07-05) — but automation raises it beyond manual play.
- **Breakage on app updates:** auth, GeoComply, Socure, and the Over-Ask flow can
  change without notice; each break silently strands the hedge automation and, if
  live money is riding, can leave a value leg unhedged.
- **Money-on-the-line failure modes:** an Over-Ask hold or a rejected price after
  the Kalshi leg fills leaves a naked position — the exact leg-in risk live
  hedging must avoid. This couples gate (e) back into gate (c).

## 7. Owner decisions

1. **Provide an authenticated capture?** A HAR of one manual placement (incl. a
   moved-line/Over-Ask case) would convert this provisional verdict to a definite
   one — the single highest-value next step. Owner's call (it's their account).
2. **How far to pursue** given the Over-Ask finding — stop at "infeasible for
   live," or scope down to slow/dead-ball spots where lines rarely move (so
   Over-Ask rarely triggers)?
3. **Appetite for a later tiny-stake, owner-run confirmation test** (owner
   places, tooling only observes) to measure real happy-path and Over-Ask latency
   — never an automated placement by this tooling.
4. **Reassess the automated-hedging premise:** if HR placement can't reliably hit
   moved live lines, the whole automated live-hedge model may not clear gate (e)
   even with a real edge (a) — consistent with §4's "two independent
   make-or-breaks."

## 8. Claim discipline

- `placeBets` authenticated JSON endpoint exists — **CONFIRMED** (public bundle
  endpoint map).
- Request carries `PlaceBetsRequest{selections,stake,…}` + `Authorization: Bearer`
  — **CONFIRMED** (bundle payload validation + header injection).
- Online placement is GeoComply-gated — **CONFIRMED** (bundle `!isRetail &&
  !noGeoComply` guard around placement).
- Odds-acceptance is an Over-Ask human-trader-review + counter-offer handshake —
  **CONFIRMED** (bundle over-ask state machine, `traderTimerEnabled`, counter-offer).
- MIRACL device-bound auth, Socure, device fingerprint present — **CONFIRMED**
  (bundle references).
- Happy-path round-trip ≤1–2 s — **ASSUMED** (analogy to read-API latency; not measured).
- Over-Ask triggers often for small live stakes / real placement latency /
  token lifetimes — **UNKNOWN** (needs the owner capture).
- "Fast and reliable enough for live hedging" is achievable — **REJECTED
  (provisional)**: the Over-Ask trader review + GeoComply make the moved-line live
  case human-paced and fragile; only an owner capture showing Over-Ask is rare
  and fast for small in-play stakes would overturn this.

No bet was placed, no credential/token value handled or copied, no account driven,
no placement tool written, and the money pipeline / collector were untouched.
