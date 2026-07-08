# Market Scout — census findings, referee registry, shortlist

Status: **Track A built and run 2026-07-07** (`tools/scout.py` → `scout.sqlite3`;
41,114 rows — a Kalshi page-cap FLOOR plus a Polymarket top-600-events-by-volume
slice, both now loudly labeled by the tool). Tracks B/C delivered below as a
research registry + shortlist. Executed ahead of the archived prompt's
activation gate by **owner decision 2026-07-07** (Fable access expiring);
what remains gated is unchanged: **starting any candidate's measurement
requires the Plan D verdict + a fresh pre-registration + owner sign-off.**
Plan D itself untouched.

Re-run anytime: `py -3 tools/scout.py census` then `py -3 tools/scout.py report`.

## Track A — census snapshot (2026-07-07, CONFIRMED, first run; table
regenerated 2026-07-07 with the audit-corrected report against the SAME
snapshot — no new census)

Top categories by 24h volume, ranked **within venue only** (Kalshi
volume/OI are CONTRACT counts, Polymarket's are USD — audit H3; spread
medians are over TWO-SIDED books only, with the two-sided fraction and the
relative spread/mid median alongside — audit H2):

| Venue | Category | Markets | 2-sided | Med spread (2s) | Rel spr | 24h volume | OI / liq |
|---|---|---|---|---|---|---|---|
| polymarket | sports | 3,962 | 63% | 2¢ | 0.22 | $244.3M | $208.8M |
| polymarket | politics | 2,150 | 41% | 0.4¢ | 0.15 | $25.1M | $229.6M |
| **polymarket** | **weather** (net of flagged) | **1,221** | **72%** | **0.9¢** | **0.50** | **$3.29M** | $7.1M |
| polymarket | crypto | 399 | 91% | 0.95¢ | 0.08 | $3.0M | $12.7M |
| polymarket | weather [flagged-offtopic] | 2 | 100% | 0.35¢ | 0.14 | $213K | $649K |
| kalshi | Sports | 11,076 | 41% | 7¢ | 0.64 | 7.51M contracts | 172.4M contracts |
| kalshi | Elections | 10,968 | 91% | 6¢ | 0.15 | 3.84M contracts | 251.8M contracts |
| kalshi | Crypto | 127 | 95% | 1.3¢ | 0.24 | 215K contracts | 16.3M contracts |
| kalshi | Financials | 1,189 | 84% | 4¢ | 0.10 | 180K contracts | 11.3M contracts |
| kalshi | Economics | 1,411 | 76% | 6¢ | 0.25 | 179K contracts | 9.6M contracts |
| kalshi | Climate and Weather | 222 | 61% | 5¢ | 0.29 | 7.6K contracts | 557K contracts |

**AUDIT CORRECTION (2026-07-07, findings H2/H3) — now IMPLEMENTED in
`tools/scout.py` (same day): the original 0.3¢ weather-spread headline was a
one-sided-book artifact** — 28% of "weather" rows had no bid (spread computed
against 0); the honest two-sided median is **0.9¢** on a ~2¢-mid median
market with a **0.50 median relative spread**; Polymarket depth-at-touch was
never measured (None); the category's top-volume market was a hantavirus
contract (tag pollution, now split out as `weather [flagged-offtopic]`:
hantavirus $173K + ebola $39K = $213K removed from the category line); and
the old table ranked Kalshi contract-counts against Polymarket dollars.
Weather's net volume (~$3.29M/day) and the shortlist's DIRECTION survive;
the original flagship evidence did not.

Instrument caveats, post-fix status (all from the 2026-07-07 audit):
- **Tag pollution — FLAGGED, not fixed at source:** deny-term titles in
  "weather" are re-bucketed to `[flagged-offtopic]` (census AND report time,
  so the existing snapshot benefits). Candidate work must still sub-filter to
  actual station-temperature/precipitation series.
- **Duplicates — FIXED:** report dedupes by (venue, market_id) within the
  latest run (both shipped runs had zero dupes; the risk was per-run).
- **Truncation — LABELED:** sweeps warn when a page cap truncates and record
  it in `scout_runs.note`; the report surfaces it as a NOTE line. Totals are
  floors.
- **Touch size — HONEST NULLS:** unmeasured Kalshi touch is now None (was
  zero-filled into medians); Polymarket touch remains unmeasured (None) —
  shortlist #1 still has NO depth evidence until a book-sampling pass exists.
- **Refresh proxy — DEMOTED:** Kalshi `updated_time` tracks definition
  updates, not quotes (median age ~61 days); the column stays but is not a
  signal. A real competition proxy needs two spaced book samples on top
  candidates. UNKNOWN until then.

## Track B — referee registry (labels are judgments with evidence; verify before use)

| Category | Referee candidate | Type | Sharpness | Notes |
|---|---|---|---|---|
| Weather (station temp/precip) | NWS/NBM + ECMWF/GFS model output | model | **SHARP** | Free, several updates/day; physics beats crowds at 0–48h; the classic prediction-market edge domain |
| Crypto price levels | Options-implied distributions (e.g. Deribit) | market | **SHARP** | Sharp but patrolled by crypto quants; Kalshi settles on the public CF index (clean) |
| Econ releases (CPI/Fed/jobs) | Nowcasts (Cleveland Fed) + consensus | model/consensus | MODERATE | Sharp near release dates only; sophisticated flow present |
| Sports (more leagues) | Pinnacle de-vig (already built) | market | **SHARP** | Plan D's own lane; engine fits 2-way markets; seasonal |
| Elections/politics | Poll aggregates/models | model | WEAK | Slow, biased, long capital lockup; huge OI is not edge |
| Major co-listed events | The other venue's book | market | MODERATE | Cross-venue gaps are crowded + latency-sensitive; scanner-cheap to watch |
| Entertainment/awards | None systematic | — | NONE | A finding: liquid-ish, no referee → no candidate |
| Mentions/pop-culture | None | — | NONE | No candidate |

**Referee-calibration harness (spec'd, not built):** for any candidate
referee, score its pre-settlement probability vs actual outcomes on the
venue's settled-market history (Brier / log-loss), benchmarked against the
venue's own closing mid on the same events. Usable referee = beats or
matches the venue's own price. Both venues expose settled markets read-only,
so this is a backtest, not new collection. Build this BEFORE any Phase-0
pre-registration on a new category.

## Track C + shortlist (exactly two survive; a weak third was rejected)

**#1 — Polymarket station weather (dailies).** Volume CONFIRMED ($3.29M/24h
net of flagged pollution); spread evidence CORRECTED: 0.9¢ two-sided median
on ~2¢-mid markets (median relative spread 0.50 — wide in relative terms),
72% of books two-sided, and **depth-at-touch still unmeasured** — liquidity
is only partially confirmed. Referee SHARP and free; rules for true weather
series settle on the same station observations the models forecast —
contract-vs-referee mismatch expected LOW (verify per series during
pre-registration). Open questions for its Phase-0: sub-filter beyond the
deny-term flag; run the calibration harness (NBM vs Polymarket closes);
measure competition AND depth with spaced book samples. Ceiling: UNKNOWN
until sized — compute before committing effort (Plan D lesson).

**#2 — Crypto price markets (both venues; Kalshi rules cleanest).** Liquid
(two-sided medians 0.95¢ Polymarket / 1.3¢ Kalshi at 91–95% two-sided — the
one shortlist whose spread evidence survived the audit correction nearly
unchanged), referee sharp (options-implied), Kalshi settlement on
the public CF index is CONFIRMED clean from captured rules text. Discount:
competition is presumed fierce (crypto quants camp these books) — the
sleepy-book test decides whether anything is left. Keep behind #1.

**REJECTED for now:** econ releases (episodic edge windows, sophisticated
flow, MODERATE referee — revisit if #1/#2 die); politics (WEAK referee,
capital lockup); awards/mentions (no referee); more sports (that's Plan D's
own lane — decided by its verdict, not the scout).

## What happens next (unchanged gates)

1. Plan D Polymarket verdict lands — projected **~07-09/10** on live accrual
   (2026-07-07 evening replay: 5/8 matches with both tick bars met and the
   tool projecting ~3 more collection days; the plan doc's committed window
   is ~07-12 ± 2) — nothing here runs before it.
2. If a new-category measurement is wanted: build the calibration harness,
   then a fresh Phase-0 pre-registration (bars written before data, Plan D
   template) for shortlist #1, owner sign-off, THEN measure. The census is a
   map; it licenses nothing by itself.
