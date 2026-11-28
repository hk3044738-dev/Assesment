"""Pure triage logic: validate intake, verify the rental, set priority, build a plan.

No I/O here - everything takes plain dicts, which keeps it trivially testable.
"""
from datetime import timedelta

from .util import parse

ISSUES = {
    "cant_unlock_app": "App / keyless entry won't unlock",
    "keys_locked_inside": "Keys locked inside the vehicle",
    "key_lost": "Renter lost the key",
    "vehicle_wont_start": "Vehicle won't start (dead battery / immobilized)",
    "other": "Something else",
}
LOCKOUT_ISSUES = ("cant_unlock_app", "keys_locked_inside", "key_lost")

SAFETY_P1 = ("person_or_pet_inside", "medical_or_distress")
URGENT_P2 = ("extreme_weather", "unsafe_location", "after_dark")
FLAGS = SAFETY_P1 + URGENT_P2 + ("renter_unreachable",)

SLA_MINUTES = {"P1": 5, "P2": 15, "P3": 60}
RECENT_END_GRACE_MIN = 60
MAX_VERIFICATION_ATTEMPTS = 3


def clean_intake(raw):
    """Returns (intake, errors). Never trusts the client."""
    errors, intake = {}, {}
    text = lambda k, n: str(raw.get(k) or "").strip()[:n]

    intake["operator_id"] = text("operator_id", 40)
    intake["booking_ref"] = text("booking_ref", 20).upper()
    intake["plate"] = text("plate", 12).upper().replace(" ", "")
    intake["caller_last4"] = text("caller_last4", 4)
    intake["issue_type"] = text("issue_type", 40)
    intake["location"] = text("location", 200)
    intake["description"] = text("description", 1000)
    for f in FLAGS:
        intake[f] = bool(raw.get(f))

    if not intake["booking_ref"]:
        errors["booking_ref"] = "Booking reference is required."
    if not (intake["caller_last4"].isdigit() and len(intake["caller_last4"]) == 4):
        errors["caller_last4"] = "Enter the last 4 digits of the renter's phone number."
    if intake["issue_type"] not in ISSUES:
        errors["issue_type"] = "Choose what is happening."
    if not intake["location"]:
        errors["location"] = "Tell us where the vehicle is."
    return intake, errors


def booking_state(booking, now):
    if now < parse(booking["starts_at"]):
        return "upcoming"
    if now > parse(booking["ends_at"]):
        return "ended"
    return "active"


def verify(booking, vehicle, intake, now):
    """Decide whether we can act on this report. Reasons are operator-safe:
    they never reveal what the correct phone digits or plate are."""
    reasons, recently_ended = [], False
    if booking is None:
        reasons.append(f"Booking {intake['booking_ref']} was not found on this account.")
        return {"ok": False, "reasons": reasons, "recently_ended": False}

    state = booking_state(booking, now)
    if state == "upcoming":
        reasons.append("This booking hasn't started yet - it may be the wrong booking, or an early pickup.")
    elif state == "ended":
        ended_for = now - parse(booking["ends_at"])
        if ended_for <= timedelta(minutes=RECENT_END_GRACE_MIN):
            recently_ended = True
        else:
            reasons.append("This rental ended more than an hour ago, so the renter should no longer have the vehicle.")

    if intake["plate"] and vehicle and intake["plate"] != vehicle["plate"]:
        reasons.append("The plate you entered doesn't match the vehicle on this booking.")
    if intake["caller_last4"] != booking["phone_last4"]:
        reasons.append("The phone digits don't match the renter on this booking.")
    return {"ok": not reasons, "reasons": reasons, "recently_ended": recently_ended}


def assess_priority(intake):
    p1 = [f for f in SAFETY_P1 if intake[f]]
    if p1:
        return "P1", [f.replace("_", " ") for f in p1]
    p2 = [f for f in URGENT_P2 if intake[f]]
    if p2:
        return "P2", [f.replace("_", " ") for f in p2]
    return "P3", ["no safety or urgency flags"]


def can_remote_unlock(vehicle):
    return bool(vehicle and vehicle["keyless"] and vehicle["telematics"] != "offline")


STEP_LABELS = {
    "notify_human": "Page a support specialist",
    "remote_unlock": "Remote unlock",
    "locksmith": "Dispatch locksmith",
    "roadside": "Dispatch roadside assistance",
    "escalate_human": "Hand off to a support specialist",
}


def build_plan(issue_type, priority, vehicle):
    """Ordered list of things to try. The last step is always a human."""
    keys = []
    if priority == "P1":
        keys.append("notify_human")           # non-blocking: a human watches while we try
    if issue_type in LOCKOUT_ISSUES:
        if can_remote_unlock(vehicle):
            keys.append("remote_unlock")
        keys.append("locksmith")
    elif issue_type == "vehicle_wont_start":
        keys.append("roadside")
    keys.append("escalate_human")
    return [{"key": k, "label": STEP_LABELS[k], "status": "pending", "detail": ""} for k in keys]
