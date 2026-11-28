"""Mocked third parties: vehicle telematics, locksmith network, roadside assistance.

In production these would be API calls with real timeouts and error codes. The
mocks are deterministic (driven by seed data) so every scenario is repeatable.
"""

LOCKSMITH_ETA_MIN = {"P1": 20, "P2": 40, "P3": 60}


def remote_unlock(vehicle, attempt):
    """Returns (success, detail) for one unlock attempt."""
    mode = vehicle["telematics"]
    if mode == "ok":
        return True, "Command acknowledged by vehicle."
    if mode == "flaky":
        if attempt == 1:
            return False, "Timed out waiting for the vehicle to acknowledge (weak cellular signal)."
        return True, "Command acknowledged by vehicle on retry."
    if mode == "fail":
        return False, "Telematics device did not respond (error 503). Possible hardware fault."
    return False, "Vehicle is offline."


def dispatch_locksmith(priority, after_dark):
    return {
        "type": "locksmith",
        "vendor": "QuickKey Mobile Locksmith",
        "eta_min": LOCKSMITH_ETA_MIN[priority],
        "cost": 140 if after_dark else 95,
        "currency": "USD",
    }


def dispatch_roadside(priority):
    return {
        "type": "roadside",
        "vendor": "RoadReady Assistance",
        "eta_min": 30 if priority == "P1" else 45,
        "cost": 0,  # covered by the operator's roadside plan
        "currency": "USD",
    }
