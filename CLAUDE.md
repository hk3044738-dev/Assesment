# Lockout Resolver - project context for Claude Code

A prototype that closes the loop on a **mid-rental lockout** for fleet operators, from the
operator's report through to a fee recommendation and a follow-up. Built for the 1Now Client
Success assessment; scope is intentionally one flow, done end to end including the messy edges.

## Run / test
- `python3 -m app --reset` starts the app at http://127.0.0.1:8000 with fresh demo data
- `python3 -m unittest discover -s tests -v` runs the full suite (no network, temp databases)
- Python 3.10+, standard library only. Do not add dependencies.

## Architecture (keep these boundaries)
- `app/triage.py`      pure functions: intake validation, rental verification, priority, plan building
- `app/workflow.py`    the case lifecycle and all state changes; the only place that mutates a case
- `app/integrations.py` mocked telematics / locksmith / roadside; deterministic via seed data
- `app/fees.py`        fee recommendation rules
- `app/db.py`, `seed.py` SQLite persistence and mock fleet data
- `app/server.py`      stdlib HTTP server: JSON API + static UI in `app/static/`

## Rules of the domain (do not break)
1. Never auto-unlock for an unverified caller, even for a safety (P1) report. Page a human and
   tell the operator to call 911 instead.
2. Verification failure reasons must never reveal the correct phone digits or plate.
3. Bookings are tenant-scoped: another operator's booking looks like "not found".
4. The plan always ends with a human; automated steps run in order until one has to wait.
5. Fees are recommendations. A human decides.
6. Every state change adds a timeline event with an audience: `operator` or `internal`.

## Conventions
- Add a test for every new rule or edge case in `tests/test_workflow.py` before changing behaviour.
- UI text is plain and operator-facing; escape all user text (`esc()` in `app.js`).
