# Live in-play hedge — Phase 1 measurement spec + go/no-go gates

Status: **design / planning only**. This document specifies a read-only
data-collection effort (Phase 1) that risks no money, plus the falsifiable
criteria that Phase-1 data must clear before any live-execution design (Phase 2)
begins. Nothing here authorizes trading, edits runtime config, or touches the
pre-game money pipeline. The project rule is "measure before you trade"
(AGENTS.md, Gate 1); Phase 1 applies it to live hedging.

**Automation update (2026-07-05, owner override — commit b81178b).** The original
spec assumed a **human-placed** Hard Rock leg and named that human latency as the
leading feasibility risk. The owner has overridden the human-only stance: **both
legs (Hard Rock + Kalshi) will be automated** for live play. This revision
rewrites the affected gates. Two consequences:
1. Automating the HR leg **collapses the leg-in window from human speed (tens of
   seconds) to machine speed (sub-second)** — which removes the *old* leading
   risk and is much of what makes live hedging viable.
2. It introduces a **new, co-equal make-or-break**: can Hard Rock bets be placed
   *programmatically* at all (the authenticated bet-slip flow)? Phase 1's
   read-only odds collector cannot answer this; it needs a separate **HR-placement
   feasibility spike** (gate (e), §4). A successful automated model requires BOTH
   a real edge AND a workable HR placement path.

Grounding probes were run read-only on 2026-07-06 (~00:56Z a live WNBA game,
Las Vegas Aces vs Indiana Fever; ~01:37Z live MLB games) and are cited inline.

---

## 1. The 3-phase arc (Phase 1 framed by the end goal)

**Phase 1 — Measure (this spec).** A separate, read-only collector records the
three venues' *in-play* moneylines + the Kalshi order book + precise timestamps
for live games, into an isolated store. It answers gates (a)–(d) (§3) with real
data: is there a live edge, is there Kalshi depth to hedge it, does the line hold
within the automated leg-in window, and are both legs bettable at once. Run
alongside it a separate **HR-placement feasibility spike** for gate (e). Phase 1
must be able to return **"do not proceed."**

**Phase 2 — Design execution (only if the gates clear).** *Deferred — do not
design here.* Phase 2 would need: an **automated both-legs-or-abort execution
engine** (place both legs or unwind, never leave a live HR bet unhedged),
in-play leg sequencing at machine speed, live lock-floor recomputation on
confirmed prices, mid-window abort/unwind rules, and the **hard safety rails**
AGENTS.md now requires (max-stake cap, kill switch, live risk cap). None of that
is justified until the gates pass.

**Phase 3 — Build (only if Phase 2 produces a safe design).** *Deferred.* Phase 3
would need the HR + Kalshi order paths, live execution hardening, and its own
shadow→armed rollout mirroring the pre-game gate discipline. Naming only; stop.

---

## 2. Phase 1 — implementation-ready data-collection spec

### 2.1 What to record (per live event, per tick)

For every game currently in-play, at each observation tick, capture a single
row carrying all three venues + timestamps so leg-in windows can be
reconstructed offline:

- **Hard Rock in-game moneyline** — both teams' decimal prices, plus the HR
  market **state** (OPEN / SUSPENDED / absent). Source confirmed below.
- **Pinnacle in-game moneyline** — both teams' decimal prices, the **de-vigged
  fair value** (`edge.devig_two_way`, read-only reuse), and the Pinnacle
  **hold/overround** (in-game vig, needed to net the edge). Plus market state.
- **Kalshi in-game market** — the matched ticker per team, market **status**
  (active/suspended), the **executable taker price** on each side
  (`kalshi.ask_levels`), and the **full resting depth** (all levels, both sides,
  from `kalshi.get_orderbook`) — depth is the liquidity gate's core evidence.
- **Timestamps** — a millisecond UTC stamp on the row, plus the collector's
  round-trip fetch latency, so the observation's freshness and skew across
  venues are known.
- **Game context** — game clock / period and score from the venues' live
  scoreboard nodes, so edges can be correlated with game state (e.g. edges that
  only appear right after a scoring run).

**Line velocity is the collector's key contribution to the leg-in gate (c).**
Because both legs are now automated, the leg-in window `T` is a machine
round-trip (measured by the placement spike, §4), not a human latency. The
collector's job for (c) is to measure **how fast the Pinnacle fair line drifts**
at seconds resolution, so that once `T` is known, gate (c) = "does the line move
enough within `T` to break the lock, and how often." No human-latency logging is
needed.

### 2.2 Where the live odds live per venue (probe-grounded)

- **Hard Rock — CONFIRMED (odds read).** The same `betSync` GraphQL feed the
  pre-game collector uses also carries in-play games with a live moneyline. The
  pre-game path deliberately drops them (`localodds.fetch_hardrock` skips
  `inplay` events, ~line 371). Phase 1 inverts that **in a separate reader** —
  keep `inplay:true` events whose full-game moneyline market (`type` endswith
  `:ML`, subtype `M`) is `state=="OPEN"`. Probe 00:56Z: WNBA Aces/Fever
  `inplay=true`, ML `OPEN`. CONFIRMED. (This is odds only — *placing* on HR is a
  separate, unconfirmed problem: gate (e).)
- **Pinnacle — CONFIRMED.** Live games appear as **child matchups**
  (`isLive=true`, `parentId` set, under a market-less scoreboard parent) with a
  period-0 moneyline — the same nesting the Summer League workaround handles.
  Probe 00:56Z: WNBA matchup `1632353407`, `isLive=true`, `parentId=1632207742`,
  live moneyline home 1062 / away −1948. The pre-game reader's parentId filter
  would exclude these, so Phase 1's reader must read live child matchups
  explicitly. CONFIRMED.
- **Kalshi — CONFIRMED market exists; depth SPORT-DEPENDENT.** The in-game
  market is the same `KX<SPORT>GAME` series, status `active` during play. Probe
  00:56Z: `KXWNBAGAME-26JUL05INDLV-*` active but book EMPTY. Follow-up 01:37Z:
  **live MLB games showed deep in-game books ($70k–$224k resting/side)**. So
  in-game depth is real for MLB, thin for Summer League, uncertain for WNBA —
  gate (b) measures it per sport.

### 2.3 Cadence, duration, sports

- **Cadence:** seconds-level. Basketball scoring/suspension events fire every
  ~20–30s; propose **3 s** per live game (ASSUMED — owner to tune against venue
  rate-limits and the good-citizen posture the pre-game feed already keeps).
- **Sports:** basketball (**NBA Summer League + WNBA**) as the fast, frequently
  suspended stress case, plus **MLB** as the slow, between-pitch easier case for
  contrast. July gives dense concurrent live samples across all three.
- **Duration / sample size:** enough live games for the gate metrics to be
  statistically meaningful, not anecdotal. Propose **≥ 30 completed live games
  per sport across ≥ 10 days** (ASSUMED — owner to set; the leg-in and liquidity
  gates need enough *edge-moments*, which are rarer than games, so this may need
  to grow if edges are sparse).

### 2.4 Storage + isolation (hard requirement)

Phase 1 must be provably unable to contaminate the Gate-1 record or the money
pipeline:

- **Separate store.** Write to a new `live_probe.sqlite3`, **never** to
  `odds.sqlite3`. Do not write the `snapshots` or `signals` tables (those *are*
  the Gate-1 record) anywhere.
- **Separate process.** A standalone script/scheduled task. It must **not** call
  `fetcher.fetch_once` / `localodds.collect_snapshot` (those persist snapshots),
  and must **not** touch or restart the running poller or its watchdog.
- **Read-only reuse only.** Import and call `edge.devig_two_way`,
  `kalshi.get_orderbook` / `ask_levels` / `book_depth`, and `matching` for
  team↔ticker resolution — **read-only, unmodified**. Do not weaken any pre-game
  safety check (`MIN_COMMENCE_LEAD`, the `inplay` skip, the parentId filter) —
  Phase 1's live reader is additive and separate, it does not edit those.
- **The placement spike (gate e) stays read-only too.** Investigating HR's
  authenticated bet flow must **place no real bet** — inspect the flow, do not
  submit. No exception.
- **Independent health log** in `live_probe.sqlite3`, not `fetch_log`.

### 2.5 Minimal schema (sufficient to compute every gate)

```sql
-- one row per live game per tick (live_probe.sqlite3, NOT odds.sqlite3)
CREATE TABLE live_obs (
  id                INTEGER PRIMARY KEY,
  ts_utc            TEXT NOT NULL,      -- ms-precision observation time
  fetch_latency_ms  INTEGER,           -- 3-venue round-trip for this row
  sport             TEXT NOT NULL,
  event_key         TEXT NOT NULL,      -- sport+away+home+date (stable game id)
  -- Hard Rock in-game
  hr_state          TEXT,              -- OPEN | SUSPENDED | ABSENT
  hr_home_dec       REAL, hr_away_dec  REAL,
  -- Pinnacle in-game (referee, read-only)
  pin_state         TEXT,
  pin_home_dec      REAL, pin_away_dec REAL,
  pin_home_pstar    REAL, pin_away_pstar REAL,  -- devig_two_way
  pin_hold          REAL,              -- overround = sum(1/dec) - 1
  -- Kalshi in-game
  kalshi_ticker_home TEXT, kalshi_ticker_away TEXT,
  kalshi_status      TEXT,             -- active | suspended | absent
  kalshi_home_ask    REAL, kalshi_away_ask REAL,  -- ask_levels best executable
  kalshi_home_depth  TEXT, kalshi_away_depth TEXT, -- JSON: all (price,contracts)
  -- context
  period            TEXT, clock TEXT, score_home INTEGER, score_away INTEGER
);

-- automated round-trip latency, captured by the HR-placement feasibility spike
-- (§4). NOT real bets: dry-run/observed timings for the authenticated flow, so
-- gate (c)'s window T is grounded in machine speed, not guessed.
CREATE TABLE place_latency_probe (
  id             INTEGER PRIMARY KEY,
  venue          TEXT,    -- hardrock | kalshi
  ts_request     TEXT,    -- ms: order/slip submitted (dry-run or sandbox)
  ts_ack         TEXT,    -- ms: venue accepted / would-accept response
  round_trip_ms  INTEGER,
  outcome        TEXT,    -- ok | rejected | suspended | needs_auth | blocked
  note           TEXT
);
```

Every §3 metric is computable from these: edge = `pstar*hr_dec - 1` net of
`pin_hold`; liquidity = depth JSON vs required contracts; leg-in (c) = observed
Pinnacle line drift over windows of length `T` (T from `place_latency_probe`);
suspension (d) = fraction of ticks with all of `hr_state=OPEN`, `pin_state=OPEN`,
`kalshi_status=active`.

---

## 3. GO/NO-GO gates (falsifiable; thresholds ASSUMED → owner sets)

"NO-GO on any gate" is a **successful** Phase-1 outcome — it prevents building
execution on an unmeasured premise. Gates (a)–(d) come from the read-only
collector; **gate (e)** comes from the placement spike. All must pass to justify
Phase 2.

### (a) Live edge existence
- **Metric:** per edge-moment, `EV = pin_pstar_side * hr_dec_side − 1` on the HR
  value side, **net of the in-game round-trip vig** (`pin_hold` + HR hold + the
  Kalshi taker fee the hedge pays). Count edge-moments per game and their
  **persistence** (how many seconds `EV ≥ threshold` holds continuously).
- **Proposed threshold (ASSUMED):** net `EV ≥ 0.03` (higher than the pre-game
  `ev_threshold=0.02`, because in-game vig is wider and lines move faster),
  occurring on average **≥ 1×/game**, and persisting **≥ the automated leg-in
  window `T`** from (c) — now sub-second, so this persistence bar is far easier
  to clear than under a human leg.
- **Disqualifying:** edges rarely clear the in-game vig, or exist only for a
  blink far shorter than even the machine round-trip. UNKNOWN pending data.

### (b) Kalshi in-game liquidity
- **Metric:** at each edge-moment, executable resting depth on the hedge side
  within an acceptable distance of fair — contracts available at `ask ≤ fair +
  slippage_budget` (via `ask_levels`/`book_depth`), vs the contracts needed to
  hedge the `trade_stake` (default $25).
- **Proposed threshold (ASSUMED):** enough depth to fill the hedge at
  **≤ 3 ¢ slippage in ≥ 80 %** of edge-moments.
- **Disqualifying:** in-game books empty/thin at edge-moments. **Sport-dependent,
  not a universal blocker:** live MLB books are deep ($70k–$224k/side, probe
  01:37Z); Summer League is thin (~$100–180/side); WNBA in-game had one empty
  book (00:56Z, not re-probable). Likely **PASS for MLB, at-risk for Summer
  League, UNKNOWN for WNBA** — measure per sport.

### (c) Leg-in risk (now machine-speed)
- **Metric:** the leg-in window `T` = automated **HR place→confirm** round-trip +
  automated **Kalshi order→fill** round-trip (both measured in
  `place_latency_probe`, §4). Then over windows of length `T`, measure adverse
  Pinnacle-fair drift and how often it pushes the recomputed lock below the floor
  (`min_lock_pct=0.015` / `min_lock_abs=1.5`, `veto_tolerance=−0.005`).
- **Proposed threshold (ASSUMED):** post-move lock stays **≥ floor in ≥ 90 %** of
  edge-moments (a higher bar than the old human-leg 70 %, because the sub-second
  machine window should make blow-throughs rare — if they're still common at
  machine speed, the edge is genuinely too fragile).
- **Disqualifying:** even within a sub-second window the line moves through the
  floor too often — i.e. the edge is real but structurally un-lockable. UNKNOWN
  until the collector's line-velocity data meets the spike's measured `T`.

### (d) Simultaneous availability (suspension frequency)
- **Metric:** fraction of live-play ticks where **all three** are usable at once:
  `hr_state=OPEN` AND `pin_state=OPEN` AND `kalshi_status=active`.
- **Proposed threshold (ASSUMED):** **≥ 60 %** simultaneous availability during
  live play.
- **Disqualifying:** legs are rarely bettable together (basketball books suspend
  on nearly every scoring event) — you cannot hedge what you cannot place.
  UNKNOWN. (Automation does not help here: a suspended market can't be hit at any
  speed.)

### (e) Hard Rock programmatic-placement feasibility (NEW — co-equal make-or-break)
- **Why it exists:** we reverse-engineered only HR's *read* (odds) frontend.
  Automated betting requires driving the **authenticated bet-slip flow**:
  session/auth, stake entry, live odds-acceptance, submit, fill confirmation —
  the most anti-bot-protected part of the site. If this can't be automated
  reliably and fast, no edge matters.
- **Metric (read-only spike, NO real bets):** determine whether a programmatic
  placement path exists (private API vs headless browser driving the slip),
  whether it survives the anti-bot layer, and its **round-trip latency and
  reliability** (`place_latency_probe`, dry-run/observed only). Same for the
  Kalshi order side (expected tractable — Kalshi has a real API).
- **Proposed bar (ASSUMED):** a placement path exists, accepts a live-odds bet
  end-to-end in a **dry run** with round-trip **≤ 1–2 s** and high reliability,
  without tripping account lockouts during observation.
- **Disqualifying:** no reliable programmatic HR placement path (or one so
  brittle/slow it can't hit live lines) — the automated model is infeasible
  regardless of gates (a)–(d).
- **ASSESSED 2026-07-05 → NARROW WORKAROUND, provisional** (assessment:
  `hr_placement_gate_e_assessment.md`; workaround:
  `hr_placement_overask_workaround.md`). A real `placeBets` endpoint exists.
  Over-Ask first looked fatal (human trader review on moved lines), BUT its
  triggers are **specific coded reasons**, not a blanket sharp-flag:
  `LIVE_ODDS_INCREASE` (odds moved in your favor between select and submit) and
  `MAX_STAKE`. Both are legitimately avoidable — bet **under the stake limit** and
  **fast on a websocket-fresh, currently-stable price** — and HR MLB lines are
  stable ~91% of 17s intervals (OPEN ~94%). Key reframe: **place HR first, fire
  Kalshi only on HR-ACCEPTED**, so Over-Ask becomes an *abort* (missed hedge), not
  a naked leg. This is legitimate (NOT evading anti-fraud/geo controls — that's
  refused).
- **The crux that ties (e) back to (a):** the narrow path only works if profitable
  edges exist while HR is **stable** (Pinnacle-led, HR lagging). If the edge only
  appears when HR is mid-move, avoiding Over-Ask avoids the edge → collapses to NO
  WORKAROUND. This is measurable: the collector must tag edge-moments by whether
  HR was stable vs moving. Also unresolved: real accept-vs-Over-Ask rate (needs
  owner HAR) and an unpatchable longevity risk (a trader can manually limit a
  consistently sharp account; the only "fix" would be circumvention — refused).

---

## 4. Automated execution: what changed, and the HR-placement gate

The owner override (commit b81178b) removes the manual HR leg. Net effect on
feasibility:

- **Leg-in risk drops sharply (good).** The killer under the old spec was a
  human's tens-of-seconds see→tap→confirm latency against seconds-scale line
  movement. A machine round-trip is sub-second, so the line has far less time to
  move against the lock. Gate (c)'s bar is raised accordingly (≥90 %).
- **A new gate appears (gate e).** The binding question shifts from "can a human
  place fast enough" to "**can we place on HR programmatically at all**." This is
  not something the read-only odds collector measures — it needs a dedicated
  **HR-placement feasibility spike** that inspects the authenticated bet flow
  **without submitting a real bet**, records whether a path exists, and times its
  round-trip into `place_latency_probe`.
- **Suspensions (d) still bite regardless of speed.** If basketball books suspend
  on nearly every scoring play, no automation speed helps — you can't hit a
  suspended market. This remains a real disqualifier for fast sports and argues
  for MLB-first.
- **The two independent make-or-breaks are now (a) does the edge exist and (e)
  can HR be automated.** Both must be true. Kalshi liquidity (b) is a per-sport
  filter (MLB looks fine); leg-in (c) is much relaxed by automation; suspension
  (d) is a per-sport filter.
- **Recommendation:** run the read-only collector (a–d) and the placement spike
  (e) in parallel. Because (e) can sink the whole automated approach on its own,
  de-risk it early — a few days of investigation may settle go/no-go before a
  full 10-day collection completes.

---

## 5. Open questions / decisions for the owner

1. **HR-placement path (gate e) — highest priority.** How far do we push the
   placement spike (private-API discovery vs headless-browser automation), and
   what reliability/latency bar makes it a "go"? This is now the biggest call,
   replacing the old "attempt with a manual leg" question.
2. **Which sports first** — MLB looks most viable (deep Kalshi in-game books,
   slower lines, fewer suspensions); basketball (Summer League/WNBA) is the
   harder, suspension-heavy case. Recommend **MLB-first**.
3. **Net-edge threshold** for (a) (ASSUMED 0.03) and the **live lock floor** for
   (c) — keep pre-game `min_lock_pct/min_lock_abs`, or widen for live variance?
4. **Acceptable leg-in loss** — the max adverse move tolerated on the value leg
   if the hedge misses (defines the (c) pass bar and the Phase-2 abort rule).
5. **Liquidity bar** for (b) — slippage budget (ASSUMED 3¢) and hedge size
   (default `trade_stake=$25`); include Kalshi taker fees in "fair distance."
6. **Safety-rail limits** for Phase 3 — max stake per bet, daily loss cap, and
   kill-switch trigger (AGENTS.md now mandates these before any real placement).
7. **Sample size / duration** (ASSUMED ≥30 games/sport, ≥10 days) and cadence
   (ASSUMED 3 s) — trade off statistical power vs venue politeness.

---

## 6. Claim discipline

- HR exposes live in-play moneylines via `betSync` (`inplay` + OPEN ML) —
  **CONFIRMED** (probe 00:56Z, WNBA Aces/Fever OPEN). *Reading* odds only.
- HR bets can be placed **programmatically fast enough to lock a live line** —
  **NARROW / provisional** (gate e assessed 2026-07-05). Over-Ask triggers are
  specific coded reasons (`LIVE_ODDS_INCREASE`, `MAX_STAKE`), legitimately avoided
  by small+fast bets on stable, websocket-fresh HR lines (stable ~91% in MLB), with
  HR-first/Kalshi-on-accept making Over-Ask an abort not a naked leg. Hinges on
  whether edges exist while HR is stable (ties to gate (a)) + an owner HAR for the
  real accept rate. See `hr_placement_overask_workaround.md`.
- Pinnacle exposes live in-game moneylines as `isLive` child matchups —
  **CONFIRMED** (probe: matchup 1632353407, isLive, live ML 1062/−1948).
- Kalshi in-game market exists (`KX…GAME`, status active) — **CONFIRMED**
  (probe: `KXWNBAGAME-26JUL05INDLV-*` active).
- Kalshi in-game order book depth — **SPORT-DEPENDENT.** **Deep for live MLB**
  (probe 01:37Z, BOSLAA/SDLAD $70k–$224k/side); **empty for the one WNBA market**
  (00:56Z, settled, not re-probable); **thin for Summer League** (~$100–180/side).
  Per-sport filter, not a universal blocker.
- Automating the HR leg reduces leg-in risk vs a human leg — **CONFIRMED by
  construction** (sub-second machine round-trip ≪ tens-of-seconds human latency);
  the exact `T` is **UNKNOWN** until the placement spike measures it.
- Phase 1 (and the placement spike) can be isolated from money/state —
  **CONFIRMED** (separate DB + process + read-only reuse; the spike submits no
  real bet).
- Reusable read-only primitives exist — **CONFIRMED** (`edge.devig_two_way`,
  `kalshi.get_orderbook`/`ask_levels`/`book_depth`, `matching`, config thresholds).

**Bottom line (updated 2026-07-05):** the two independent make-or-breaks are
**(a) does a live edge exist net of vig** and **(e) can Hard Rock be placed
programmatically fast enough to lock a live line**. Gate (e) has now been
assessed twice: Over-Ask first looked fatal, but a follow-up found a **NARROW,
provisional workaround** — Over-Ask's triggers are specific/avoidable
(`LIVE_ODDS_INCREASE`, `MAX_STAKE`), so small+fast bets on stable HR lines,
placed HR-first with Kalshi only on accept (Over-Ask = abort, not naked leg), are
a legitimate path (no anti-fraud circumvention). **The whole thing now hinges on
one measurable question that ties (e) back to (a): do profitable edges exist while
HR is *stable* (Pinnacle-led)?** If the edge lives only on HR moves, avoiding
Over-Ask avoids the edge and it collapses to no workaround. The collector must
therefore tag edge-moments by HR-stable-vs-moving; that plus an owner HAR (real
accept rate) resolves go/no-go. Remaining hard limit: a trader can manually limit
a persistently sharp account over time — unpatchable without circumvention
(refused). The spec did its job: it turned a "probably dead" into a precise,
measurable, narrow question before any execution code was written.
