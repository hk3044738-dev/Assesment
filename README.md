# Lockout Resolver

A working prototype that closes the loop on a **mid-rental lockout** for a fleet operator: from
the moment they report it, through triage, remote or on-site fix, confirmation and a fee
recommendation, to a scheduled follow-up. It handles the messy cases as well as the happy path.

Built for the 1Now Client Success & Support assessment, using Claude and Claude Code.

## The problem

A renter is locked out mid-rental. The operator is the one stuck in the middle: they have an
angry or stranded renter, a vehicle that may or may not respond to remote commands, and no
clear answer to *"what happens next, who is handling it, and who pays?"*

Support teams usually resolve this with a mix of phone calls, guesswork and memory. The failure
modes are the expensive ones:

- someone is treated like any other ticket when a child or pet is inside the car
- a car is unlocked for someone who isn't the renter
- the remote unlock "worked" but the renter is still stuck, and nobody notices
- the operator never learns what the fix cost or whether the renter should be charged
- the same renter keeps locking themselves out and nobody connects the dots

## What it does

1. **Intake** - operator reports booking, caller's phone digits, what's wrong, location and safety flags.
2. **Verify** - checks the booking belongs to this operator, is active, matches the plate and the
   caller's phone digits. If not, the case is held with specific, safe-to-share reasons.
3. **Triage** - P1 (person/pet inside, medical), P2 (weather, unsafe location, after dark), P3.
   Each priority has a first-action target (5 / 15 / 60 min) that the UI tracks.
4. **Plan and act automatically** - tries remote unlock (with one retry), falls back to a locksmith,
   always ends with a human. Roadside assistance for "won't start".
5. **Confirm** - the operator confirms the renter is back in the car, or says it's still locked, which
   moves the case to the next option.
6. **Resolve** - recommends who pays and how much, with the reasoning, and flags repeat lockouts.
7. **Follow up** - schedules a check-in; the case only closes once it's done.

Two views: **Operator** (report, live updates, confirm) and **Support agent** (queue, handoff
summary, manual verification, resolve, internal notes).

```mermaid
flowchart TD
    A[Operator reports lockout] --> B{Rental verified?}
    B -- no, safety P1 --> H[Page human + 'call 911' advice<br/>never auto-unlock]
    B -- no --> C[Hold: ask operator to correct<br/>3 failures -> human]
    C --> B
    B -- yes --> D{Remote unlock possible?}
    D -- yes --> E[Remote unlock, 1 retry]
    D -- no --> F[Locksmith]
    E -- fails --> F
    E -- works --> G{Renter confirms?}
    F --> G
    G -- still locked --> N[Next option] --> H2[Human specialist]
    F -- still locked --> H2
    G -- yes --> R[Resolve + fee recommendation]
    H --> R
    H2 --> R
    R --> U[Follow-up, then close]
```

## Run it

Requires Python 3.10+. No dependencies, no build step.

```bash
python3 -m app --reset        # http://127.0.0.1:8000
python3 -m unittest discover -s tests -v
```

Use the scenario buttons at the top of the form to fill it in, then switch between **Operator** and
**Support agent** (top right) to see both sides. "Reset demo data" is in the footer.

## Scenarios to try

| Scenario | What it shows |
|---|---|
| Keys locked inside | Happy path: remote unlock, confirm, first-incident admin fee waived, follow-up, close |
| App won't unlock | Telematics times out, auto-retry succeeds; fault is the vehicle's, so the renter isn't charged |
| Device failure | Remote unlock fails twice, falls back to a locksmith with ETA and cost |
| Offline car, after dark | Remote option isn't offered, P2, after-dark locksmith surcharge |
| Child inside | P1: support paged immediately, 911 advice, remote unlock still attempted |
| Unverified caller + child | P1 but identity doesn't match: **no automatic unlock**, human takes over |
| Wrong phone digits | Case held; correcting the digits releases it; 3 failures escalate |
| Repeat lockout | Two prior incidents in 30 days: full fee and a repeat flag |
| Rental just ended | Helped anyway (grace window), but fee goes to human review |
| Upcoming booking | Held: rental hasn't started, probably the wrong booking |

Also try: submitting the same booking twice (merged as a duplicate), pressing "Still locked" after a
remote unlock (moves to the locksmith), "Still locked" after the locksmith (escalates with a handoff
summary), and reporting `BK-2001` as Harbor City (another operator's booking looks like "not found").

## Decisions worth knowing about

- **Rules, not an LLM, make the decisions.** Verification, priority, fees and escalation are
  deterministic, tested and explainable to an operator. This is the part that can't be wrong
  or non-repeatable when a child is in a car. An LLM is better suited to the edges: drafting
  messages, summarising long histories, reading free-text descriptions (see next steps).
- **Safety beats paperwork, but not security.** A P1 report with a failed verification pages a human and
  tells the operator to call 911; it never unlocks a car on its own.
- **Failure reasons are safe to show.** They say *that* digits don't match, never what they should be.
- **The plan always ends with a human**, and the handoff summary tells that human exactly what
  was tried and what to do next, so the operator never has to repeat themselves.
- **Fees are recommendations.** The system explains its reasoning; the operator decides.
- **Two audiences on one timeline.** Every event is tagged operator-facing or internal.

## Fee rules

| Cause | Responsible | Notes |
|---|---|---|
| Keys locked inside, lost key | Renter | Locksmith cost passed through. $25 admin fee, waived for a first incident in 30 days |
| App / keyless failure, won't start | Operator | No charge to the renter |
| Rental already ended | Review | No automatic charge |
| 2+ prior incidents in 30 days | Renter, flagged repeat | Full fee, and a nudge to talk to the renter |

## What is mocked

Vehicle telematics, the locksmith and roadside networks, phone/SMS notifications and
authentication are all stubbed. Each vehicle's mock behaviour (`ok`, `flaky`, `fail`, `offline`) is set in
`app/seed.py`, so every scenario is repeatable. In the UI, "Operator" and "Support agent" are a
demo switch, not real access control.

## Known limits and next steps

- Real telematics / dispatch APIs with proper timeouts, idempotency keys and webhooks
- Send the operator updates over SMS/email instead of only showing them in the UI
- Real auth and roles; audit log export
- Use Claude to read the free-text description (e.g. spot a safety issue the operator didn't tick)
  and to draft renter-facing messages, with the rules engine keeping the final say
- A scheduler that actually fires SLA and follow-up reminders (they are tracked, not yet pushed)
- Per-operator policy settings for fees, grace windows and SLA targets

## Layout

```
app/triage.py        pure triage logic: validation, verification, priority, plan
app/workflow.py      case lifecycle and actions
app/integrations.py  mocked telematics / locksmith / roadside
app/fees.py          fee recommendation rules
app/db.py, seed.py   SQLite persistence and mock fleet data
app/server.py        stdlib HTTP server (JSON API + UI)
app/static/          single-page UI (no build step)
tests/               26 tests: domain rules and end-to-end over HTTP
```
