# Arb thesis (Models A + B) — STOPPED by owner decision, 2026-07-07

**Decision:** the owner stopped both HR-dependent models on 2026-07-07,
ahead of the committed 2026-07-20 date. This RESOLVES
`docs/status/bounded_final_test.md` as **STOP** — a first-class,
pre-committed outcome, taken early by decision rather than by arithmetic.

## Why

- **Hard Rock data path is gone.** HR has served 403 Forbidden since
  ~2026-07-07T13:18Z (`docs/status/hr_outage_2026-07-07.md`), treated as
  terminal — the owner will not attempt anti-bot circumvention (refused, as
  always). Both Model A (live in-play hedge) and Model B (pre-game arb)
  structurally require the HR leg; with no HR feed they cannot run.
- **No paid fallback.** The Odds API (the retired paid data source,
  `odds_source_fallback: "none"`) will not be paid for. There is no alternate
  data path for the HR side.
- **Consistent with the memo's own trajectory.** The bounded test was already
  trending STOP on the evidence: Model A joint-capturable 0/44 (hedge misses
  fillability by ~5¢, 0 balanced samples), Model B 0 passing locks over
  ~5,200 evals. The anti-drift clause explicitly makes STOP a legitimate,
  likely outcome; taking it early by decision — with the data path itself
  removed — is faithful to the memo, not a violation of it. The 2026-07-20
  arithmetic is not needed; the answer is settled.

## Actions taken (2026-07-07)

- **Poller stopped:** `fetcher.py` (Model B, wrote `odds.sqlite3`) process
  killed; scheduled task **"SPORT BET poller watchdog" DISABLED** so it does
  not relaunch. The per-source HR liveness alarm ran only from that watchdog,
  so it ceases too — no more repeating HR-down alerts.
- **Model A retired as a thesis, NOT as a process.** `livecollect.py` KEEPS
  RUNNING — it is Plan D's Kalshi + Pinnacle tennis collector, isolated from
  the arb decision. Only the Model-A interpretation of its gate output is
  shelved. **Do not stop livecollect or its autostart task — that would
  starve Plan D, the living primary thesis.**
- `odds.sqlite3` is retained as a historical record (cheap, read-only from
  here); nothing reads it now.

## Explicitly UNAFFECTED

- **Plan D** (slow-window tennis on Kalshi + Polymarket) — never touched HR;
  both collectors live; binding Polymarket verdict still days away. This is
  now the project's sole active money thesis.
- **Market Scout** (Kalshi/Polymarket census) — HR-independent.
- All frozen Plan D instruments and the pre-registered rules — untouched.

## Optional future cleanup (not required)

- `config.json` `hardrockbet.enabled: false` is redundant while the poller is
  off; flip it only if the poller is ever intentionally restarted for a
  non-HR reason.
- `docs/status/hr_outage_2026-07-07.md` can be folded into this record once
  absorbed.
