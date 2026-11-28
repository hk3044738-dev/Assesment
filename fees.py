"""Fee recommendation. The system recommends; the operator/agent decides.

Rules (documented in README):
  * Renter's responsibility: keys locked inside, lost key.
  * Operator/vehicle responsibility: keyless app failure, car won't start.
  * First renter-fault incident in 30 days: admin fee waived as a courtesy.
  * 2+ prior incidents in 30 days: full fee and a "repeat" flag for the operator.
  * Rental that had already ended: no automatic charge - needs human review.
"""
ADMIN_FEE = 25
RENTER_FAULT = {"keys_locked_inside", "key_lost"}
OPERATOR_FAULT = {"cant_unlock_app", "vehicle_wont_start"}


def recommend(case, prior_incidents):
    issue = case["intake"]["issue_type"]
    method = (case.get("resolution") or {}).get("method")
    vendor_cost = 0
    if method in ("locksmith", "roadside") and case.get("dispatch"):
        vendor_cost = case["dispatch"]["cost"]

    out = {"prior_incidents_30d": prior_incidents, "repeat": prior_incidents >= 2,
           "responsible": "review", "amount": 0, "breakdown": [], "rationale": ""}

    if case["verification"].get("recently_ended"):
        out["rationale"] = ("The rental had already ended when this was reported. "
                            "No automatic charge - operator to review.")
        return out

    if issue in RENTER_FAULT:
        out["responsible"] = "renter"
        if vendor_cost:
            out["breakdown"].append({"item": "Locksmith call-out (pass-through)", "amount": vendor_cost})
        if prior_incidents == 0:
            out["breakdown"].append({"item": "Admin fee waived (first incident)", "amount": 0})
            out["rationale"] = "Renter-caused lockout. First incident in 30 days, so the admin fee is waived."
        else:
            out["breakdown"].append({"item": "Lockout admin fee", "amount": ADMIN_FEE})
            out["rationale"] = (f"Renter-caused lockout. {prior_incidents} prior incident(s) in 30 days, "
                                "so the standard admin fee applies.")
            if out["repeat"]:
                out["rationale"] += " Repeat pattern - consider a conversation with the renter."
    elif issue in OPERATOR_FAULT:
        out["responsible"] = "operator"
        out["rationale"] = "Vehicle/platform-side issue, not caused by the renter. No charge to the renter."
        if vendor_cost:
            out["breakdown"].append({"item": "Vendor cost absorbed by operator", "amount": vendor_cost})
    else:
        out["rationale"] = "Cause unclear - operator to review."

    if out["responsible"] == "renter":
        out["amount"] = sum(b["amount"] for b in out["breakdown"])
    return out
