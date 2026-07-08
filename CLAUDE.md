# SPORT BET

Read `AGENTS.md` first — it is the north star for all agents in this repo and
defines the guardrails (real money, automated Kalshi leg planned).

Codex also works in this repo. At the start of a session here:

1. Run `git log --oneline -10` and `git status` to see what Codex has changed
   recently before starting new work.
2. Check `docs/status/active_work.md` for in-flight multi-session work.

Before finishing a code change, run the change gate defined in `AGENTS.md`
("Working in this repo"): `py -3 -m unittest discover -s tests` plus an
offline scanner run against
`fixtures/sample_payload.json`. If your change affects what any doc claims,
update the doc or say why not; `py -3 tools/check_docs.py` checks structure.
