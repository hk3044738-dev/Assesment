"""The case lifecycle: intake -> verify -> plan -> execute -> confirm -> resolve -> follow-up.

Statuses:
  awaiting_info          couldn't verify the rental; waiting on the operator
  in_progress            a vendor (locksmith / roadside) is on the way
  awaiting_confirmation  remote unlock worked; waiting for the operator to confirm
  escalated              a human support specialist owns it
  resolved               fixed; fee recommended; follow-up scheduled
  closed                 follow-up completed
"""
from datetime import timedelta

from . import db, fees, integrations, triage
from .util import iso, now, parse

WAITING, CONTINUE, ESCALATED = "waiting", "continue", "escalated"


class ValidationError(Exception):
    def __init__(self, fields):
        super().__init__("Invalid request")
        self.fields = fields


class ActionError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


# ---- helpers ----------------------------------------------------------------
def add_event(case, audience, kind, text):
    case["events"].append({"ts": iso(now()), "audience": audience, "kind": kind, "text": text})


def _mark_action(case):
    if not case["first_action_at"]:
        case["first_action_at"] = iso(now())


def _vehicle_label(vehicle):
    return f"{vehicle['make_model']} · {vehicle['plate']}" if vehicle else "Unknown vehicle"


# ---- step executors ---------------------------------------------------------
def _x_notify_human(case, step, vehicle):
    case["needs_human"] = True
    step.update(status="done", detail="Support specialist paged")
    _mark_action(case)
    add_event(case, "operator", "safety",
              "SAFETY: if anyone inside is in distress, call 911 now - don't wait for us. "
              "A support specialist has been paged and is watching this case.")
    add_event(case, "internal", "page", "P1 safety flag - specialist paged.")
    return CONTINUE


def _x_remote_unlock(case, step, vehicle):
    for attempt in (1, 2):
        ok, detail = integrations.remote_unlock(vehicle, attempt)
        add_event(case, "internal", "telematics", f"Remote unlock attempt {attempt}: {detail}")
        if ok:
            step.update(status="done", detail=f"Unlocked on attempt {attempt}")
            _mark_action(case)
            case["status"] = "awaiting_confirmation"
            add_event(case, "operator", "update",
                      "Doors unlocked remotely. Please confirm the renter is back in the vehicle.")
            return WAITING
    step.update(status="failed", detail="No response after 2 attempts")
    add_event(case, "operator", "update",
              "Remote unlock didn't work after 2 attempts. Moving to an on-site option.")
    return CONTINUE


def _x_vendor(kind):
    def run(case, step, vehicle):
        d = (integrations.dispatch_locksmith(case["priority"], case["intake"]["after_dark"])
             if kind == "locksmith" else integrations.dispatch_roadside(case["priority"]))
        case["dispatch"] = d
        step.update(status="done", detail=f"{d['vendor']}, ETA {d['eta_min']} min")
        _mark_action(case)
        case["status"] = "in_progress"
        cost = f" Estimated cost ${d['cost']}." if d["cost"] else ""
        add_event(case, "operator", "update",
                  f"{d['vendor']} dispatched. ETA about {d['eta_min']} minutes.{cost} "
                  "Tell us when the renter is back in the vehicle.")
        return WAITING
    return run


def _x_escalate(case, step, vehicle):
    reason = case.get("escalation_reason") or "Automated options exhausted."
    step.update(status="done", detail=reason)
    _mark_action(case)
    case["status"] = "escalated"
    case["needs_human"] = True
    case["handoff_summary"] = _handoff_summary(case)
    add_event(case, "operator", "update",
              "A support specialist now owns this case and will contact you shortly.")
    add_event(case, "internal", "handoff", f"Escalated: {reason}")
    return ESCALATED


EXECUTORS = {
    "notify_human": _x_notify_human,
    "remote_unlock": _x_remote_unlock,
    "locksmith": _x_vendor("locksmith"),
    "roadside": _x_vendor("roadside"),
    "escalate_human": _x_escalate,
}


def run_plan(case, vehicle):
    """Execute pending steps in order until something needs to wait for the outside world."""
    for step in case["plan"]:
        if step["status"] != "pending":
            continue
        if EXECUTORS[step["key"]](case, step, vehicle) != CONTINUE:
            return
    _escalate(case, "No automated options left.")


def _escalate(case, reason):
    case["escalation_reason"] = reason
    step = next((s for s in case["plan"] if s["key"] == "escalate_human" and s["status"] == "pending"), None)
    if step is None:
        step = {"key": "escalate_human", "label": triage.STEP_LABELS["escalate_human"],
                "status": "pending", "detail": ""}
        case["plan"].append(step)
    _x_escalate(case, step, None)


def _handoff_summary(case):
    i, v = case["intake"], case["verification"]
    tried = [f"{s['label']}: {s['status']}" + (f" ({s['detail']})" if s["detail"] else "")
             for s in case["plan"] if s["key"] != "escalate_human" and s["status"] != "pending"]
    if v["ok"]:
        next_step = "Call the operator, confirm the renter's situation and arrange an on-site fix."
        verified = "Verified"
    else:
        next_step = ("Identity NOT verified. Call the renter's number on file to confirm who is calling, "
                     "then use 'Verify identity' to release the plan. Do not unlock before that unless "
                     "someone is in danger - in that case advise 911.")
        verified = "NOT verified: " + " ".join(v["reasons"])
    lines = [
        f"{case['id']} | {case['priority']} | {case['operator_name']}",
        f"Renter: {case['renter_name'] or 'unknown'} | Vehicle: {case['vehicle_label']}",
        f"Issue: {triage.ISSUES[i['issue_type']]} | Location: {i['location']}",
        f"Verification: {verified}",
        f"Operator said: {i['description'] or '(no details)'}",
        "Already tried: " + ("; ".join(tried) if tried else "nothing yet"),
        f"Why escalated: {case.get('escalation_reason') or 'Automated options exhausted.'}",
        f"Suggested next step: {next_step}",
    ]
    return "\n".join(lines)


# ---- lifecycle --------------------------------------------------------------
def _verify_and_start(conn, case, booking, vehicle):
    t = now()
    v = triage.verify(booking, vehicle, case["intake"], t)
    case["verification"].update(v)
    if v["ok"]:
        case["verification"]["method"] = "auto"
        _start_plan(case, vehicle)
        return

    case["verification"]["attempts"] += 1
    reasons = " ".join(v["reasons"])
    add_event(case, "internal", "verify", f"Verification failed: {reasons}")
    if case["priority"] == "P1":
        # Safety beats paperwork: page a human now and send the operator to 911 - but never
        # unlock a car for an unverified caller automatically.
        case["needs_human"] = True
        add_event(case, "operator", "safety",
                  "SAFETY: if anyone inside is in distress, call 911 now. We couldn't verify the rental "
                  "details, so a support specialist is taking over instead of unlocking automatically.")
        _escalate(case, "P1 safety report with unverified rental details - human must verify before any unlock.")
    elif case["verification"]["attempts"] >= triage.MAX_VERIFICATION_ATTEMPTS:
        _escalate(case, "Rental details could not be verified after 3 attempts.")
    else:
        case["status"] = "awaiting_info"
        add_event(case, "operator", "update",
                  "We couldn't verify this rental yet: " + reasons + " Please check and resubmit below.")


def _start_plan(case, vehicle):
    case["plan"] = triage.build_plan(case["intake"]["issue_type"], case["priority"], vehicle)
    labels = " → ".join(s["label"] for s in case["plan"])
    note = ""
    if case["verification"]["recently_ended"]:
        note = " The rental ended less than an hour ago, so we're helping anyway; the fee needs review."
    add_event(case, "operator", "update",
              f"Rental verified ({case['vehicle_label']}). Priority {case['priority']}. Plan: {labels}.{note}")
    run_plan(case, vehicle)


def create_case(conn, raw):
    """Returns (case, is_duplicate)."""
    intake, errors = triage.clean_intake(raw)
    if errors:
        raise ValidationError(errors)
    op = db.get_operator(conn, intake["operator_id"])
    if not op:
        raise ValidationError({"operator_id": "Unknown operator account."})

    booking = db.get_booking(conn, op["id"], intake["booking_ref"])
    vehicle = db.get_vehicle(conn, booking["vehicle_id"]) if booking else None

    if booking:
        existing = db.open_case_for_booking(conn, booking["id"])
        if existing:
            existing["duplicate_reports"] += 1
            add_event(existing, "operator", "duplicate",
                      "A second report came in for this booking. We've attached it to this open case "
                      "instead of starting a new one.")
            db.save_case(conn, existing)
            return existing, True

    t = now()
    priority, why = triage.assess_priority(intake)
    case = {
        "id": db.next_case_id(conn), "operator_id": op["id"], "operator_name": op["name"],
        "booking_id": booking["id"] if booking else None,
        "vehicle_id": vehicle["id"] if vehicle else None,
        "renter_id": booking["renter_id"] if booking else None,
        "renter_name": booking["renter_name"] if booking else None,
        "vehicle_label": _vehicle_label(vehicle),
        "intake": intake, "priority": priority, "priority_reasons": why,
        "status": "new", "needs_human": False,
        "verification": {"ok": False, "reasons": [], "attempts": 0, "recently_ended": False, "method": None},
        "plan": [], "events": [], "dispatch": None, "fee": None, "follow_up": None, "resolution": None,
        "created_at": iso(t),
        "sla_due_at": iso(t + timedelta(minutes=triage.SLA_MINUTES[priority])),
        "first_action_at": None, "duplicate_reports": 0, "handoff_summary": None,
        "escalation_reason": None,
    }
    add_event(case, "internal", "opened",
              f"Case opened: {triage.ISSUES[intake['issue_type']]}. Priority {priority} ({'; '.join(why)}).")
    if intake["renter_unreachable"]:
        add_event(case, "internal", "note", "Operator says the renter cannot be reached by phone.")
    _verify_and_start(conn, case, booking, vehicle)
    db.save_case(conn, case)
    return case, False


def _resolve(conn, case, method, note=""):
    t = now()
    case["status"], case["needs_human"] = "resolved", False
    case["resolution"] = {"method": method, "note": note, "at": iso(t)}
    prior = db.prior_lockouts(conn, case["renter_id"], 30, case["id"]) if case["renter_id"] else 0
    case["fee"] = fees.recommend(case, prior)
    who = case["renter_name"] or "the renter"
    case["follow_up"] = {
        "due_at": iso(t + timedelta(hours=24)), "done": False,
        "text": f"Check in with {who}: confirm there's no repeat access problem and the app / key works.",
    }
    add_event(case, "operator", "resolved",
              f"Resolved ({method.replace('_', ' ')}). Fee recommendation: {case['fee']['rationale']} "
              "A follow-up is scheduled for tomorrow.")
    add_event(case, "internal", "fee", f"Fee recommendation: {case['fee']['responsible']}, "
                                       f"${case['fee']['amount']}. Prior incidents (30d): {prior}.")


# ---- actions ----------------------------------------------------------------
def _last_attempted_step(case):
    done = [s for s in case["plan"] if s["status"] == "done" and s["key"] in ("remote_unlock", "locksmith", "roadside")]
    return done[-1] if done else None


def apply_action(conn, case_id, payload):
    case = db.load_case(conn, case_id)
    actor = payload.get("actor", "operator")
    if not case or (actor == "operator" and case["operator_id"] != payload.get("operator_id")):
        raise ActionError("Case not found.", 404)
    action = payload.get("action")
    note = str(payload.get("note") or "").strip()[:500]
    status = case["status"]
    vehicle = db.get_vehicle(conn, case["vehicle_id"]) if case["vehicle_id"] else None

    def need(*allowed):
        if status not in allowed:
            raise ActionError(f"'{action}' isn't possible while the case is {status.replace('_', ' ')}.")

    def need_support():
        if actor != "support":
            raise ActionError("Only a support specialist can do that.", 403)

    if action == "provide_info":
        need("awaiting_info")
        raw = dict(case["intake"], **{k: payload.get(k, case["intake"][k]) for k in ("booking_ref", "plate", "caller_last4")})
        intake, errors = triage.clean_intake(raw)
        if errors:
            raise ValidationError(errors)
        case["intake"] = intake
        booking = db.get_booking(conn, case["operator_id"], intake["booking_ref"])
        vehicle = db.get_vehicle(conn, booking["vehicle_id"]) if booking else None
        case.update(booking_id=booking["id"] if booking else None, vehicle_id=vehicle["id"] if vehicle else None,
                    renter_id=booking["renter_id"] if booking else None,
                    renter_name=booking["renter_name"] if booking else None,
                    vehicle_label=_vehicle_label(vehicle))
        add_event(case, "internal", "note", "Operator resubmitted rental details.")
        _verify_and_start(conn, case, booking, vehicle)

    elif action == "agent_verify":
        need_support()
        need("escalated", "awaiting_info")
        if case["verification"]["ok"]:
            raise ActionError("Identity is already verified.")
        if not case["booking_id"]:
            raise ActionError("There is no matching booking to verify against. Ask the operator for the right booking.")
        if len(note) < 5:
            raise ActionError("Add a short note on how you verified identity (e.g. called renter on file).", 400)
        case["verification"].update(ok=True, method="manual", reasons=[])
        case["needs_human"] = False
        add_event(case, "internal", "verify", f"Identity verified manually by specialist: {note}")
        case["plan"] = []
        _start_plan(case, vehicle)

    elif action == "confirm_resolved":
        need("awaiting_confirmation", "in_progress")
        step = _last_attempted_step(case)
        _resolve(conn, case, step["key"] if step else "manual", note)

    elif action == "still_locked":
        need("awaiting_confirmation", "in_progress")
        step = _last_attempted_step(case)
        if step:
            step.update(status="failed", detail="Renter reported it did not work")
        add_event(case, "operator", "update", "Thanks - noted that it didn't work. Trying the next option.")
        case["status"] = "in_progress"
        run_plan(case, vehicle)

    elif action == "request_human":
        need("awaiting_info", "in_progress", "awaiting_confirmation")
        _escalate(case, note or "Operator asked for a human.")

    elif action == "agent_resolve":
        need_support()
        need("escalated")
        if len(note) < 5:
            raise ActionError("Add a short note on how this was resolved.", 400)
        _resolve(conn, case, "manual", note)

    elif action == "agent_note":
        need_support()
        if not note:
            raise ActionError("Note is empty.", 400)
        add_event(case, "internal", "note", f"Specialist note: {note}")

    elif action == "complete_follow_up":
        need("resolved")
        case["follow_up"].update(done=True, done_at=iso(now()))
        case["status"] = "closed"
        add_event(case, "operator", "closed", "Follow-up complete. Case closed.")

    else:
        raise ActionError(f"Unknown action '{action}'.", 400)

    db.save_case(conn, case)
    return case


# ---- presentation -----------------------------------------------------------
def present(case):
    """Adds derived fields (SLA state) without touching stored data."""
    t = now()
    out = dict(case)
    due = parse(case["sla_due_at"])
    if case["first_action_at"]:
        state = "met" if parse(case["first_action_at"]) <= due else "late"
    elif case["status"] == "awaiting_info":
        state = "paused"
    else:
        state = "breached" if t > due else "on_track"
    out["sla"] = {"due_at": case["sla_due_at"], "state": state,
                  "target_min": triage.SLA_MINUTES[case["priority"]]}
    return out
