# Local odds feed (`localodds.py`)

A self-hosted collector that gathers moneyline (h2h) odds directly from the
sportsbooks' own public, pre-authentication web frontends and serves them in
the exact The Odds API v4 event-array shape `fetcher.py` already consumes. It
exists to remove the marginal per-request data cost: per-request billing on The
Odds API exhausted the plan in ~6 hours, and the strategy needs to poll odds
continuously. This feed lets the poller source odds locally at no per-request
cost. **The Odds API is RETIRED, not a fallback** (corrected 2026-07-07, audit
M9: the deployed `odds_source_fallback` is `"none"`, its 401-dead key is no
longer read, and a total local blackout fails LOUDLY — there is no safety net
behind the scrapers, by owner decision).

Status: **implemented and LIVE** (`odds_source: "local"` since 2026-07-05).
Verified live for MLB on 2026-07-05 (Pinnacle + Hard Rock + FanDuel);
DraftKings is off: it hard-403s from this host because **DraftKings is not
offered in the owner's state** (geo/availability — HR holds the exclusive online
license there), so reaching it would need an out-of-state proxy egress and it can
never be a bet venue here. See "Per-source coverage" for the honest per-book,
per-sport picture.

## Scope and boundaries

- Collects **only** public, pre-login odds each site's own frontend already
  serves; **moneyline only**, for the gated sports in `sports.json`.
- **No** betting-account login or credentials, **no** bet placement, **no**
  Kalshi or order-module changes, **no** CAPTCHA/anti-bot circumvention.
- Polling stays modest (good-citizen; also avoids being blocked). Per-source
  caching and a minimum inter-fetch interval bound request rates.
- This is owner-authorized data engineering on publicly displayed odds for the
  owner's personal betting tool; the owner accepted the ToS/account-risk
  tradeoff and directed this build (see `AGENTS.md`).

## How it fits

`fetcher.py` selects the source via config `odds_source` (`oddsapi` | `local`).
The **deployed** config runs `local` (the `oddsapi` value remains only as the
code default in `config.py`). When `local` is selected, `fetch_once` calls
`localodds.collect_snapshot(...)` and stores the merged snapshot in the same
`snapshots` table, so every downstream consumer (`edge.py`, `signals.py`,
`locks.py`, `fastpoll.py`) runs unchanged.

Fallback: the code path exists (`odds_source_fallback: "oddsapi"` would fall
back to The Odds API on a fully-empty local feed), but the **deployed value is
`"none"`**: a total local blackout raises and is logged as a `failure` row —
fail-loud, never a silent empty slate, and never a call to the retired paid
API. Per-source deaths inside a non-empty feed are visible in the success
rows' message text and alarmed by `tools/liveness_check.py`'s per-source
staleness check (added 2026-07-07 after Hard Rock 403'd for hours behind a
green poller — audit H1).

## Architecture

```
collect_snapshot(sports)
  └─ LocalOddsCollector.collect
       ├─ per source (isolated try/except, cache, rate-limit):
       │    fetch_pinnacle / fetch_hardrock / fetch_fanduel / fetch_draftkings
       │      → list[BookEvent]  (teams resolved to sports.json codes)
       └─ merge_events → The Odds API v4 event array
            (cross-book join by sport+teams+Eastern-date, time-clustered;
             outcome names rewritten to canonical full team names)
```

- **Failure isolation.** Each source is collected in its own `try/except`. A
  source that raises (blocked, down, malformed) does not blind the others; its
  last good snapshot is reused until the cache TTL expires and the staleness is
  logged (`state=stale`). A source that returns nothing surfaces as `empty` /
  `failed`, never as fabricated zeros.
- **Caching + rate-limiting.** `cache_ttl_minutes` (default 20) bounds how long
  a stale cache is reused; `min_interval_seconds` (default 15) is the minimum
  gap between live attempts per source. The 30-minute base poll satisfies this
  naturally; it also throttles fast-poll re-collection.
- **Team identity.** Pinnacle and FanDuel emit full team names (exact match to
  `sports.json`); Hard Rock emits nicknames ("Mariners", "Blue Jays") resolved
  as the unique suffix of one full name. Every merged outcome name is rewritten
  to the sport's canonical full name so `edge.py`'s string pairing lines up
  exactly across books.
- **Doubleheaders / duplicate listings.** Same-team games on the same day more
  than 90 min apart stay separate events (doubleheaders); Hard Rock lists each
  game twice (a main and an alternate node) and the duplicate is dropped.
- **Pre-game only.** Pinnacle and Hard Rock drop in-play games at the source.
  FanDuel's `content-managed-page` keeps started games listed with degenerate
  live prices, so `fetch_fanduel` skips any event whose commence time has
  already passed — every book contributes pre-game moneylines only.

## Per-source coverage (honest)

| Source | Book key | Transport | Odds format | Status |
|---|---|---|---|---|
| Pinnacle | `pinnacle` | Guest Arcadia JSON API (`guest.api.arcadia.pinnacle.com`) | American → decimal | **Working, verified live (MLB).** The make-or-break fair-value referee. |
| Hard Rock | `hardrockbet` | Amelco `betSync` GraphQL (`api.hardrocksportsbook.com/java-graphql/graphql`) + `getRootLadder` price ladder | Ladder index → decimal | **Working, verified live (MLB).** The candidate finder. |
| FanDuel | `fanduel` | Public sbapi `content-managed-page` (`sbapi.nj.sportsbook.fanduel.com`) | decimal inline | **Working, verified live (MLB); pre-game filtered.** Optional confirmation book; **off by default**. |
| DraftKings | `draftkings` | Public v5 `eventgroups` (`sportsbook.draftkings.com`) | decimal/American | **Blocked (Akamai 403).** Re-tested 2026-07-05 from a residential in-state IP: it's a **geo block — DK is not offered in the owner's state** (HR holds the exclusive license there), so an in-state proxy won't help; needs an **out-of-state** (DK-legal) egress. Adapter implemented. **Off by default.** |

Sport coverage: Pinnacle league IDs and Hard Rock competition labels are wired
for the four original gated sports — MLB (`246`/`MLB`), WNBA (`578`/`WNBA`), CFL
(`876`/`CFL`), NFL (`889`/`NFL`). Only **MLB** was in season on 2026-07-05, so
only MLB was verified end-to-end live; the WNBA/CFL/NFL IDs use the identical
generalized mechanism and activate when those leagues list games. The Pinnacle
league IDs were confirmed to exist live; the Hard Rock `hr_sport`/`hr_comp`
filters for the out-of-season leagues are inferred and are override-able from
config without a code change.

A fifth shadow sport, **NBA Summer League** (`basketball_nba_summer`), was added
2026-07-05: Pinnacle league `197215`, Hard Rock comp `NBA Summer League`,
**FanDuel omitted** (no dedicated Summer League page — it only appears inside the
shared `nba` page, which the page-level adapter cannot isolate from regular-season
NBA). Its team map is the 30 NBA franchises; the resolver deliberately fails
closed on Summer League split-squad entries ("Golden State Warriors Blue/Gold"),
select teams, and empty-participant rows — they are skipped (logged at debug),
never misresolved into a franchise. `settlement_verified` is **false** (owner
must verify the draft matrix), and Kalshi pairing is intentionally disabled via a
sentinel `kalshi_series` even though Kalshi does publish a live `KXNBASUMMERGAME`
series — see the `basketball_nba_summer` entry in `sports.json`.

**Main-tour tennis** (`tennis_atp` / `tennis_wta`, ATP/WTA singles incl.
majors) was added 2026-07-06 as shadow measurement sports after the GATE 0
referee test passed live (`docs/status/tennis_gate0_findings.md`: 7/7 co-listed
HR↔Pinnacle main-tour singles paired exactly, 0 mispaired). Tennis deviates
from the team-sport template in four load-bearing ways:

- **Players, not a roster.** `sports.json` `teams` is intentionally empty.
  Both books emit full player names, so `tennis.resolve_player` resolves by
  **exact normalized full-name identity** (diacritics folded, hyphens split:
  "Jan-Lennard Struff" → "Jan Lennard Struff"), fail-closed: doubles ("A / B"),
  abbreviated forms ("Zverev A."), derivative entries ("... (Games)") and
  empty/outright rows all skip. The canonical name serves as both team code
  and display name. Same-last-name players (Alexander vs Mischa Zverev) can
  never cross-resolve because equality of the FULL name is the only join.
- **Sport-level Pinnacle fetch.** Pinnacle tennis league ids churn **per
  round** ("ATP Wimbledon - R16"/"- QF" are different ids), so `tennis_atp`/
  `tennis_wta` use `pinnacle_sport: 33` (one `/0.1/sports/33/matchups` +
  `/markets/straight` pass covers both keys, ~1.6 MB) instead of
  `pinnacle_league`. Real matches are `units="Sets"` (not `"Regular"`);
  matchups classify to a key by league NAME (`tennis.classify_pinnacle_league`).
  In-play tennis re-nests as a *child* matchup, which the pre-game feed skips
  (`parentId`/`isLive`) and `livecollect.py`'s live reader keeps.
- **Main tour only, by name.** Hard Rock comps ("Wimbledon Men's Singles" vs
  "Challenger …"/"ITF …"/"UTR …"/"WTA125 …") and Pinnacle league names pass
  through a deny-list classifier (`tennis.classify_hr_comp` /
  `classify_pinnacle_league`); everything else is skipped at debug, never
  misresolved. Non-major tour-stop comp names ("ATP <City>") are **assumed** —
  re-verify when the tour resumes post-Wimbledon.
- **Same-day merge.** Books disagree on tennis start times by hours (Pinnacle
  posts the session-start placeholder, HR the estimated sequenced start), so
  the 90-min doubleheader window would split one match in two. A tennis pair
  plays at most once per Eastern date, so tennis clusters the whole day and
  prefers HR's commence time. An ambiguous same-pair/same-date key with
  conflicting times drops ALL copies (fail closed).

Settlement is **OWNER-VERIFIED** (`settlement_verified: true` since
2026-07-06, commit `54fcc60`: the retirement/walkover grading divergence was
confirmed against HR's house rules Section 8 and the matrix corrected — this doc
previously called it the #1 open owner item; corrected 2026-07-07, audit M9).
Lock-pipeline Kalshi pairing nonetheless **remains sentinel-disabled**
(`KXATPMATCH_UNVERIFIED_DO_NOT_PAIR` / `KXWTAMATCH_...`); the real series
(`KXATPMATCH`/`KXWTAMATCH`) are parked in `kalshi_series_actual` and only the
isolated live collector reads them. See the `tennis_atp`/`tennis_wta` entries
in `sports.json`. FanDuel is omitted for tennis.

**Gate-(b) measurement unlock (2026-07-06,
`docs/status/tennis_gateb_findings.md`):** the isolated read-only collector
(`livecollect.py`) — and ONLY it — reads the real tennis series from
`kalshi_series_actual` and pairs matches via `tennis.match_kalshi_markets`, a
fail-closed, I/O-free matcher keyed on each Kalshi market's `yes_sub_title`
(the full player name, resolved through the same `tennis.resolve_player`; the
opaque ticker player-codes proved underivable and are never decoded). It
returns None on any ambiguity — wrong/duplicate event count for the
(pair, Eastern-date) key, unresolvable or duplicated names, a missing side, or
a `rules_primary` that doesn't name its own `yes_sub_title`. This measures
Kalshi orderbook **depth** only: livecollect never reads
`settlement_verified`/`settlement_matrix` and computes no lock, so the Model-B
lock pipeline (`locks.py` → `match_game`) remains fully sentinel-blocked until
the owner verifies settlement.

Notes and gaps vs. what The Odds API provided:
- The Odds API served `spreads`/`totals` too; this feed collects **moneyline
  only** (the only market the strategy uses).
- Pinnacle geo-blocks US **bet placement**; the guest **odds** API was reachable
  from this host on 2026-07-05. A proxy is still supported (`sources.pinnacle.
  proxy`) in case Pinnacle geo-blocks the odds API from the poller's egress.
- With DraftKings off, an event carries at most `pinnacle`, `hardrockbet`,
  `fanduel`. `edge.py` only needs `pinnacle` + `hardrockbet`, which the feed
  provides on every game both books list.

## Configuration

`config.json` (all optional; shown with defaults):

Code defaults shown below; the **deployed** config differs on the flagged
lines (`odds_source: "local"`, `odds_source_fallback: "none"`, FanDuel
`enabled: true` since 2026-07-05 — read `config.json` itself for the live
values; code wins over this sample):

```json
{
  "odds_source": "oddsapi",
  "odds_source_fallback": "oddsapi",
  "localodds": {
    "cache_ttl_minutes": 20,
    "min_interval_seconds": 15,
    "timeout_seconds": 30,
    "sources": {
      "pinnacle":    { "enabled": true,  "proxy": "" },
      "hardrockbet": { "enabled": true,  "proxy": "" },
      "fanduel":     { "enabled": false, "proxy": "" },
      "draftkings":  { "enabled": false, "proxy": "" }
    }
  }
}
```

Per-source `options` (any key under a source other than `enabled`/`proxy`) can
override endpoints/params, e.g. `pinnacle.api_key`, `hardrockbet.segment`,
`fanduel.base_url`, `draftkings.event_groups`. Per-sport source IDs live in
`localodds.SPORT_SOURCES` and can be overridden via `localodds.sports`.

To switch the poller to the local feed: set `"odds_source": "local"` and, when
ready, restart the poller (owner's call — see `poller-runtime` memory).

## Live smoke test

Run the collector against the real books (no DB writes):

```
py -3 localodds.py snapshot --sport baseball_mlb
```

Expected: a line like
`events=15 sources: draftkings=disabled(0) fanduel=disabled(0) hardrockbet=ok(28) pinnacle=ok(10)`.
`ok(N)` with N>0 for `pinnacle` and `hardrockbet` confirms real collection.

End-to-end (collect → scan), confirming downstream runs on the local feed:

```
py -3 localodds.py snapshot --sport baseball_mlb --out local_snap.json
py -3 signals.py scan --payload local_snap.json
```

Expected: `rows=N` with N>0 and no schema errors (qualifying count depends on
whether a real spread is live). To exercise all four sources including the ones
off by default, temporarily set their `enabled` to true in `config.json`;
DraftKings will report `failed` unless a proxy is configured.

## Change gate

Offline and green as of this change:
- `py -3 -m unittest discover -s tests` (includes `tests/test_localodds.py`,
  which runs every adapter against recorded real responses in
  `fixtures/localodds/` — no network).
- `py -3 signals.py scan --payload fixtures/sample_payload.json --now 2026-06-12T22:00:00Z`
- `py -3 tools/check_docs.py`
