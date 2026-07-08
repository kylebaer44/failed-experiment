# Operations — the three long-running processes

Promoted from `AGENTS.md`'s poller guardrail per `doc_index.md` growth
trigger 2 (2026-07-07; three task-owned processes now run on this machine).
This is the durable home for the runtime/ops facts previously carried by the
two transient session handoffs (`local_odds_handoff.md`,
`live_hedge_handoff.md`, both folded and deleted 2026-07-07). Code and Task
Scheduler are the source of truth; this doc orients.

## The processes

| Process | What it does | Writes | Scheduled task | Single-instance guard |
|---|---|---|---|---|
| `fetcher.py` (poller) | Model B: 2-min odds snapshots from the local feed + signal scan + closing-odds capture + lock scan | `odds.sqlite3`, `poller.log` | **"SPORT BET poller watchdog"** — 30-min timer, restarts it if absent | watchdog process-presence check only |
| `livecollect.py collect` | Model A / Plan D Kalshi leg: 15s live in-play ticks (HR + Pinnacle + Kalshi books) | `live_probe.sqlite3`, `livecollect.log` | **"SPORT BET livecollect autostart"** — at-logon + restart-on-failure, Interactive | task `IgnoreNew` only — **no in-app lock** (accepted 2026-07-07; a manual second launch WILL double-write) |
| `tools/polyprobe.py collect` | Plan D Polymarket leg: 15s books (60s idle when no tracked pair is in-play with Pinnacle fair) | `poly_probe.sqlite3` | **"SPORT BET polyprobe autostart"** — at-logon + restart-on-failure, Interactive | real OS lock on `poly_probe.lock` (`msvcrt`), exits 0 if held |

(The retired spawn-based "SPORT BET livecollect watchdog" task is **Disabled**
by design — `tools/setup_livecollect_autostart.ps1` replaced it 2026-07-06
after its session-0 spawns were proven not to survive.)

Do not confuse the pythons: match CommandLine `fetcher\.py` vs
`livecollect\.py` vs `polyprobe\.py` (`Get-CimInstance Win32_Process`).

## Restart rules

- **Never kill or restart the poller without owner approval** (`AGENTS.md`),
  and never delete `poller.log`. Config changes (`config.json`) take effect at
  the poller's **next natural restart** — stop nothing; the watchdog relaunch
  (≤30 min) or the owner does it.
- The two collectors restart themselves (task restart-on-failure + at-logon).
  `livecollect_config.json` is read at process start — changes wait for the
  task's own restart; do not bounce it mid-measurement (Plan D accrues).
- Verified single-instance post-reboot 2026-07-07; re-verify with the process
  list after any manual intervention (livecollect has no lock).

## The logged-off gap (accepted)

Both collector tasks run **Interactive only**: fully logged off = not
collecting. The poller watchdog's task is S4U and claims to survive logoff,
but the identical `Start-Process` spawn pattern was proven session-0-fatal
for livecollect, so treat the logged-off poller restart as UNVERIFIED (audit
L15). Practical rule: **PC on + owner logged in = collecting** (owner keeps
09:30–20:00Z). Optional hardening exists: `tools/fix_livecollect_autostart.ps1`
(run elevated) upgrades the livecollect task to S4U with self-test/fallback.

## Alarm and health surfaces

- **ntfy push** (`ntfy_topic` in config.json): lock tickets, digest, liveness
  alarms.
- **`tools/liveness_check.py`** — runs on EVERY poller-watchdog pass (since
  2026-07-07, audit M8(a)); output appends to `watchdog.log` (M8(b): a failed
  push or internal failure prints instead of vanishing). Alarms on: no
  `success` fetch_log row within 2×`poll_minutes`, and — poller green or not —
  any critical source (`hardrockbet`, `pinnacle`) without an `=ok(` state for
  30+ min (audit H1: HR 403'd for hours behind a green poller before this
  existed).
- **`py -3 board.py`** — heartbeat, a per-source `Sources:` line parsed from
  the latest success row (flags any source not ok/disabled), fresh tickets,
  failures-last-24h. The old Odds-API "credits" readout is gone (dead since
  the paid API was retired).
- **`py -3 digest.py`** — daily summary: scan counts, near misses, ops
  counters, CLV pipeline counts (see status note in
  `docs/status/adjacent_ideas.md`: the CLV metric itself is SHELVED).
- **Daily scraper-rot check:** every tick's success message should read
  `pinnacle=ok hardrockbet=ok fanduel=ok`. A book flipping to
  `stale`/`expired`/`failed` for long = act (there is NO fallback feed — a
  dead scraper is a blind spot until fixed, by design; it fails loud, never
  fabricates). If a book starts throttling, back `poll_minutes` off (5–10).
- **From 2026-07-11 daily (Plan D):** `py -3 tools/verify_tennis_comps.py` —
  exit **nonzero = act** (UNKNOWN comp label → extend the classifier; venue
  unreachable → retry tomorrow). One venue failing no longer hides the other.

## Useful one-offs

- Manual feed snapshot: `py -3 localodds.py snapshot --sport baseball_mlb`
- Liveness by hand: `py -3 tools/liveness_check.py` (safe; read-only + push)
- Plan D verdicts: `py -3 tools/replay_slowwindow.py` /
  `py -3 tools/replay_poly.py` (both strictly read-only, `mode=ro`)
- Scout report (offline, read-only): `py -3 tools/scout.py report`

## Why there is no feed fallback

The Odds API burned its quota in ~6h of widened polling (401s since), so the
feed was self-hosted 2026-07-05 and the paid API retired outright:
`odds_source_fallback: "none"`, key never read. DraftKings is geo-blocked in
the owner's state (HR holds the exclusive license) and can never be a bet venue here; its
adapter stays off. Details: `docs/design/local_odds_feed.md`.
