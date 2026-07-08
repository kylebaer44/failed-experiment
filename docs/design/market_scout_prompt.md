# Market Scout — execution prompt (ARCHIVED, activation-gated)

Status: **EXECUTED EARLY 2026-07-07 by owner decision** (Fable access
expiring; the gate was a focus device, not a verdict-integrity device — the
scout touches nothing Plan D measures). Results: `docs/design/market_scout.md`
+ `tools/scout.py` + `scout.sqlite3`. What REMAINS gated: starting any
candidate's measurement requires the Plan D verdict + fresh pre-registration
+ owner sign-off. This prompt is kept for re-runs (`--recensus` seasons) and
as the template for candidate Phase-0 charters. Originally authored
2026-07-07; gate checked same day (5/8 matches — scout built, measurement
NOT licensed).

How to use: once `py -3 tools/replay_poly.py` reports a binding PASS/FAIL and
the verdict is recorded in `docs/status/plan_d_phase0_findings.md`, paste the
prompt below to the strongest available coding agent, verbatim. The agent
must re-run the activation gate itself.

---

MODEL: Claude Fable 5 if available; otherwise the strongest available coding agent. Effort:
xhigh-equivalent (broad research + synthesis whose output decides where the next months of
measurement effort go).

MISSION (one line): Build the "Market Scout" — a liquidity × referee × rules map of Kalshi
and Polymarket that finds the next Plan-D-style opportunity — and recommend 1–3 candidate
categories, each with a pre-registration template ready for a Phase-0-style measurement.

ACTIVATION GATE (binding, check first): this prompt may only run AFTER the Plan D
Polymarket Phase-0 verdict has been taken. Verify: run `py -3 tools/replay_poly.py` — if it
still reports INSUFFICIENT DATA and docs/status/ contains no recorded verdict, STOP and
return "not yet — Plan D verdict pending." Plan D itself is UNTOUCHABLE in every regime:
its collectors (livecollect.py, tools/polyprobe.py, their scheduled tasks), instruments
(tools/replay_slowwindow.py, tools/replay_poly.py, their CONFIGs), and docs keep running
and stay exactly as they are. The scout is an ADDITION beside Plan D, never a modification
of it — regardless of whether Plan D passed or failed.

WHY IT MATTERS: Plan D's deepest lesson is that the scarce inputs for this whole class of
strategy are (1) venue liquidity, (2) an independent SHARP fair-value referee, and (3)
clean settlement rules — and that the referee is the binding constraint. Pinnacle gave
tennis all three; the owner wants a systematic scout for where else that triple exists,
so the next hypothesis starts from a map instead of a hunch. The measurement machinery
already generalizes (the Tick/event/verdict engine doesn't care where "fair" comes from),
so the scout's output plugs directly into proven instruments.

WHO IT'S FOR: The owner (single-state retail operator, modest scale, real money only after
gated measurement).

────────────────────────────────────────────────────────
TRACK A — LIQUIDITY CENSUS (systematic; build `tools/scout.py` + `scout.sqlite3`):
- Sweep both venues' PUBLIC market data: Kalshi (series/markets/orderbook endpoints —
  reuse kalshi.py's read-only client) and Polymarket (gamma /events + clob /book — reuse
  polyprobe's verified patterns).
- Per market, record: best bid/ask, spread, depth at touch, depth within 5¢ of mid,
  volume/open interest where exposed, category/series/tags. Aggregate to CATEGORY level
  (e.g., weather, econ releases, crypto prices, politics, sports leagues, awards).
- Competition proxy (the feature that separates targets from traps): sample each liquid
  category's books at two spaced intervals and record quote-refresh behavior — tight
  spreads with fast refresh = professionally patrolled; deep-but-sleepy books (wide-ish
  spreads, slow refresh, retail-sized orders) are the sweet spot. Report both.
- Politeness budget: this is a census, not a firehose — cap total requests per run (e.g.,
  ≤1,000), sample within large categories rather than exhausting them, single pass with
  an optional `--recensus` mode for periodic re-runs (markets rotate seasonally; the scout
  is a repeatable instrument, not a one-shot).
- Own DB only (`scout.sqlite3` — refuse to open odds/live_probe/poly_probe for writing;
  read-only `mode=ro` if cross-referencing is ever needed).

TRACK B — REFEREE MAPPING (semi-manual research; this is the hard, load-bearing track):
- For each of the top ~10 liquid categories, answer: does an INDEPENDENT, SHARP fair-value
  source exist? Produce a curated REFEREE REGISTRY (`docs/design/referee_registry.md` or
  YAML): category → candidate referee(s), type (market-based / model-based / consensus),
  access method + cost, update frequency, sharpness label (SHARP / MODERATE / WEAK /
  NONE) with cited evidence, and known biases.
- Seed candidates to research (verify, don't assume): weather → NWS/NBM/ECMWF model
  output; econ releases → nowcasts (e.g., Cleveland Fed) + consensus; crypto prices →
  options-implied distributions (e.g., Deribit); additional sports → Pinnacle (referee
  already built; note engine fit, e.g., 2-way vs 3-way); major events → the OTHER venue
  as a mutual referee (flag honestly: cross-venue gaps are a crowded, latency-sensitive
  trade).
- Be honest that this track is judgment + research, not automation. What MAKES it
  falsifiable is the **referee-calibration harness** (design it; build only if cheap):
  score each candidate referee against actual market settlements (Brier score / log-loss)
  and against the venue's own closing mid on the same events. A referee is only usable if
  it beats or matches the venue's own price at predicting outcomes — "sharp" becomes a
  measured number, not a vibe. Settled-market history on both venues makes this
  backtestable read-only.

TRACK C — SETTLEMENT-RULES REVIEW (for the top 3–5 candidates only):
- Extract the actual rules text (both venues where co-listed). Build the edge-case matrix
  the way the tennis retirement work did: every early-termination / revision / source-of-
  truth clause, and — critically — CONTRACT-VS-REFEREE EVENT MISMATCH: does the contract
  settle on precisely the event the referee prices? (Tennis lesson: venue contracts paid
  on retirement; Pinnacle priced match-completion — a silent level offset.) Any mismatch
  gets quantified or the candidate gets marked down.

SYNTHESIS — THE SHORTLIST:
- Score every category: liquidity × referee sharpness × rules cleanliness × competition
  proxy, with an honest per-candidate CEILING estimate (realistic $/month at the owner's
  bankroll scale — Plan D's review showed ceilings must be computed before effort is
  spent, not after).
- Recommend EXACTLY 1–3 candidates (fewer is fine if fewer survive scrutiny — a weak
  third is worse than two). For each: a PRE-REGISTRATION TEMPLATE mirroring Plan D's
  structure — sufficiency bars, deviation/event definitions against the mapped referee,
  verdict bars (justify each number or mark owner-to-confirm), kill criteria, and the
  adapter spec: fair-source + venue book → the existing Tick/event/verdict machinery
  imported from tools/replay_slowwindow.py (build adapters, never duplicate analytics —
  tools/replay_poly.py is the worked example of this pattern).
- Constraints from Plan D's lessons, applied as scoring rules, not vibes: deep book often
  means professional competition (depth alone scores nothing without the sleepy-book
  signal); no referee → no candidate, however liquid; rules mismatch caps the score;
  every ceiling stated with its assumptions.

────────────────────────────────────────────────────────
EVIDENCE PACKET (do not re-derive):
- Venue endpoints verified working 2026-07-07: Polymarket gamma
  /events?tag_slug=...&closed=false (paged) + clob /book?token_id=... ({price,size}
  dicts, dollars); Kalshi read-only client in kalshi.py (markets/orderbook; dollars 0–1).
- Generalizable machinery: tools/replay_slowwindow.py (Tick, dedup, find_events, analyze,
  verdict — all venue-agnostic given a fair value + executable book);
  tools/replay_poly.py shows the adapter pattern incl. fail-closed joins and a
  CONFIG-invariant test. tools/polyprobe.py shows polite long-running collection with a
  single-instance lock.
- Plan D lessons (docs/design/plan_d_tennis_slowwindow.md,
  docs/status/plan_d_phase0_findings.md, docs/status/adjacent_ideas.md): referee >
  liquidity; settlement rules silently redefine contracts; pre-register before data;
  diagnostics feed no bar; ceilings computed honestly (the arb thesis died partly on an
  uncomputed ~$50/month ceiling).
- Fee formulas: Kalshi taker 0.07·P(1−P) (hedge.py:9; maker fee UNVERIFIED); Polymarket
  sports taker 0.03·P(1−P), maker 0 — NON-SPORTS Polymarket/Kalshi category fees UNKNOWN:
  verify per category during Track A; fees change the viability arithmetic per category.

SOURCE-OF-TRUTH ORDER: committed code (kalshi.py, tools/polyprobe.py, tools/replay_*.py)
> docs/design/* > docs/status/*. Code wins; flag disagreements.

SCOPE & BOUNDARIES (binding):
- Plan D and the arb decision are UNTOUCHABLE: no edits to their collectors, instruments,
  configs, scheduled tasks, or docs/status/bounded_final_test.md; do not restart or
  signal any running process.
- Read-only against all venues and all existing DBs; scout.sqlite3 is the only writable
  store. NO bets, NO credentials, NO account actions, NO order endpoints.
- Network: public market-data GETs on the two venues within the politeness budget, plus
  public referee-source pages/data for Track B research. Nothing authenticated.
- New docs must be indexed in docs/doc_index.md (check_docs enforces). Change gate before
  finishing: `py -3 -m unittest discover -s tests`, the scanner fixture command, and
  `py -3 tools/check_docs.py`. Leave ALL work UNCOMMITTED (verified and committed
  separately per repo convention).
- Do not begin ANY candidate's actual measurement (no new collectors, no Phase-0 runs) —
  the scout ends at the shortlist + templates; starting a measurement is a separate,
  owner-approved step with its own pre-registration.
- This is benign local software/strategy work: not a cybersecurity, exploit,
  biology/chemistry, or hidden-reasoning task. Evidence-tied findings and labels only.

CLAIM DISCIPLINE: CONFIRMED (endpoint/data/file you read) / ASSUMED (stated basis) /
UNKNOWN (needs data) / REJECTED (considered, killed, with why) on every material claim.
Liquidity numbers cite their sample timestamps; referee sharpness labels cite evidence;
no ASSUMED presented as CONFIRMED.

SUCCESS CRITERIA (falsifiable):
- Census: both venues swept within the request budget; a ranked category table with
  concrete depth/spread/volume numbers and the competition proxy per category.
- Registry: ≥10 liquid categories each carrying a referee entry with a sharpness label
  and cited evidence — including NONE entries (a category with no referee is a finding).
- Calibration harness: designed with the exact metric and data path; built only if it fit
  the budget, else spec'd for one command's execution later.
- Rules: full edge-case matrix for the top 3–5, each with an explicit contract-vs-referee
  mismatch statement.
- Shortlist: 1–3 candidates (or an argued "fewer survive"), each with ceiling math and a
  complete pre-registration template that names the adapter it needs.
- Plan D diff-clean; change gate green; everything uncommitted.

STOP CONDITIONS: stop when the shortlist and templates exist and the change gate is
green. If the activation gate fails, stop immediately as instructed. If a venue's public
data is unreachable, deliver the tracks that don't depend on it and say so plainly —
do not widen access to compensate.
