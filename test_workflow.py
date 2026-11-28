import unittest

from app import db, seed, workflow
from app.workflow import ActionError, ValidationError

HARBOR = "op_harbor"


def report(conn, booking="BK-1001", last4="4821", issue="keys_locked_inside", **extra):
    payload = {"operator_id": HARBOR, "booking_ref": booking, "caller_last4": last4,
               "issue_type": issue, "location": "Main St & 3rd", "description": "test"}
    payload.update(extra)
    return workflow.create_case(conn, payload)


def act(conn, case, action, actor="operator", **extra):
    return workflow.apply_action(conn, case["id"], dict(
        action=action, actor=actor, operator_id=case["operator_id"], **extra))


def steps(case):
    return {s["key"]: s["status"] for s in case["plan"]}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        seed.seed(self.conn)
        self.addCleanup(self.conn.close)

    # ---- happy path -------------------------------------------------------
    def test_remote_unlock_happy_path_end_to_end(self):
        case, dup = report(self.conn)
        self.assertFalse(dup)
        self.assertEqual(case["priority"], "P3")
        self.assertEqual(case["status"], "awaiting_confirmation")
        self.assertEqual(steps(case)["remote_unlock"], "done")
        self.assertEqual(steps(case)["locksmith"], "pending")      # kept as fallback

        case = act(self.conn, case, "confirm_resolved")
        self.assertEqual(case["status"], "resolved")
        self.assertEqual(case["fee"]["responsible"], "renter")
        self.assertEqual(case["fee"]["amount"], 0)                  # first incident: waived
        self.assertFalse(case["follow_up"]["done"])

        case = act(self.conn, case, "complete_follow_up")
        self.assertEqual(case["status"], "closed")

    def test_flaky_telematics_retries_then_succeeds(self):
        case, _ = report(self.conn, "BK-1002", "7305", "cant_unlock_app")
        self.assertEqual(case["status"], "awaiting_confirmation")
        self.assertIn("attempt 2", case["plan"][0]["detail"])
        case = act(self.conn, case, "confirm_resolved")
        self.assertEqual(case["fee"]["responsible"], "operator")    # app failure is not the renter's fault

    def test_hardware_failure_falls_back_to_locksmith(self):
        case, _ = report(self.conn, "BK-1003", "1192", "cant_unlock_app")
        self.assertEqual(steps(case)["remote_unlock"], "failed")
        self.assertEqual(steps(case)["locksmith"], "done")
        self.assertEqual(case["status"], "in_progress")
        self.assertEqual(case["dispatch"]["eta_min"], 60)

    def test_offline_vehicle_skips_remote_unlock_and_after_dark_costs_more(self):
        case, _ = report(self.conn, "BK-1004", "6640", "keys_locked_inside", after_dark=True)
        self.assertNotIn("remote_unlock", steps(case))
        self.assertEqual(case["priority"], "P2")
        self.assertEqual(case["dispatch"]["cost"], 140)

    def test_wont_start_goes_to_roadside_not_locksmith(self):
        case, _ = report(self.conn, issue="vehicle_wont_start")
        self.assertEqual(steps(case).get("roadside"), "done")
        self.assertNotIn("locksmith", steps(case))

    # ---- messy edges ------------------------------------------------------
    def test_renter_says_still_locked_after_remote_unlock_moves_on(self):
        case, _ = report(self.conn)
        case = act(self.conn, case, "still_locked")
        self.assertEqual(steps(case)["remote_unlock"], "failed")
        self.assertEqual(steps(case)["locksmith"], "done")
        self.assertEqual(case["status"], "in_progress")

    def test_still_locked_after_locksmith_escalates_to_human(self):
        case, _ = report(self.conn, "BK-1003", "1192", "cant_unlock_app")
        case = act(self.conn, case, "still_locked")
        self.assertEqual(case["status"], "escalated")
        self.assertTrue(case["needs_human"])
        self.assertIn("Already tried", case["handoff_summary"])

    def test_safety_case_pages_human_but_still_tries_remote_unlock(self):
        case, _ = report(self.conn, person_or_pet_inside=True)
        self.assertEqual(case["priority"], "P1")
        self.assertTrue(case["needs_human"])
        self.assertEqual(steps(case)["notify_human"], "done")
        self.assertEqual(case["status"], "awaiting_confirmation")
        self.assertTrue(any("911" in e["text"] for e in case["events"]))
        case = act(self.conn, case, "confirm_resolved")
        self.assertFalse(case["needs_human"])

    def test_safety_case_with_unverified_caller_never_auto_unlocks(self):
        case, _ = report(self.conn, last4="0000", person_or_pet_inside=True)
        self.assertEqual(case["status"], "escalated")
        self.assertNotIn("remote_unlock", steps(case))
        self.assertTrue(any("911" in e["text"] for e in case["events"]))

        with self.assertRaises(ActionError) as cm:                  # operators can't self-verify
            act(self.conn, case, "agent_verify", note="called the renter")
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(ActionError):                        # note is mandatory
            act(self.conn, case, "agent_verify", actor="support", note="")

        case = act(self.conn, case, "agent_verify", actor="support", note="Called renter on file, confirmed")
        self.assertTrue(case["verification"]["ok"])
        self.assertEqual(case["verification"]["method"], "manual")
        self.assertEqual(steps(case)["remote_unlock"], "done")

    def test_wrong_phone_digits_hold_the_case_then_correction_proceeds(self):
        case, _ = report(self.conn, last4="9999")
        self.assertEqual(case["status"], "awaiting_info")
        self.assertEqual(case["plan"], [])
        self.assertEqual(workflow.present(case)["sla"]["state"], "paused")
        # reasons must not leak the real digits
        self.assertNotIn("4821", " ".join(case["verification"]["reasons"]))
        case = act(self.conn, case, "provide_info", caller_last4="4821")
        self.assertEqual(case["status"], "awaiting_confirmation")

    def test_three_failed_verifications_escalate(self):
        case, _ = report(self.conn, last4="1111")
        case = act(self.conn, case, "provide_info", caller_last4="2222")
        self.assertEqual(case["status"], "awaiting_info")
        case = act(self.conn, case, "provide_info", caller_last4="3333")
        self.assertEqual(case["status"], "escalated")

    def test_upcoming_booking_is_held(self):
        case, _ = report(self.conn, "BK-1007", "3374")
        self.assertEqual(case["status"], "awaiting_info")
        self.assertIn("hasn't started", case["verification"]["reasons"][0])

    def test_recently_ended_rental_is_helped_but_fee_goes_to_review(self):
        case, _ = report(self.conn, "BK-1006", "9917")
        self.assertTrue(case["verification"]["recently_ended"])
        self.assertEqual(case["status"], "awaiting_confirmation")
        case = act(self.conn, case, "confirm_resolved")
        self.assertEqual(case["fee"]["responsible"], "review")
        self.assertEqual(case["fee"]["amount"], 0)

    def test_plate_mismatch_is_caught(self):
        case, _ = report(self.conn, plate="WRONG99")
        self.assertEqual(case["status"], "awaiting_info")

    def test_duplicate_report_attaches_to_open_case(self):
        first, _ = report(self.conn)
        second, dup = report(self.conn)
        self.assertTrue(dup)
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(second["duplicate_reports"], 1)
        self.assertEqual(len([c for c in db.list_cases(self.conn) if not c["id"].startswith("LO-H")]), 1)

    def test_new_case_allowed_after_previous_one_resolved(self):
        first, _ = report(self.conn)
        act(self.conn, first, "confirm_resolved")
        second, dup = report(self.conn)
        self.assertFalse(dup)
        self.assertNotEqual(second["id"], first["id"])

    def test_repeat_lockouts_get_full_fee_and_flag(self):
        case, _ = report(self.conn, "BK-1005", "2058")            # physical key, 2 seeded priors
        self.assertEqual(steps(case)["locksmith"], "done")
        case = act(self.conn, case, "confirm_resolved")
        self.assertTrue(case["fee"]["repeat"])
        self.assertEqual(case["fee"]["amount"], 95 + 25)

    def test_operator_can_ask_for_a_human(self):
        case, _ = report(self.conn, "BK-1003", "1192", "cant_unlock_app")
        case = act(self.conn, case, "request_human", note="Renter is upset")
        self.assertEqual(case["status"], "escalated")
        case = act(self.conn, case, "agent_resolve", actor="support", note="Comped the locksmith")
        self.assertEqual(case["status"], "resolved")

    # ---- safety rails -----------------------------------------------------
    def test_operator_cannot_see_another_operators_booking(self):
        case, _ = report(self.conn, "BK-2001", "5512")
        self.assertIsNone(case["booking_id"])
        self.assertEqual(case["status"], "awaiting_info")
        self.assertIn("not found", case["verification"]["reasons"][0])

    def test_operator_cannot_act_on_another_operators_case(self):
        case, _ = report(self.conn)
        with self.assertRaises(ActionError) as cm:
            workflow.apply_action(self.conn, case["id"], {"action": "confirm_resolved",
                                                          "actor": "operator", "operator_id": "op_sunset"})
        self.assertEqual(cm.exception.status, 404)

    def test_actions_rejected_in_wrong_state(self):
        case, _ = report(self.conn)
        with self.assertRaises(ActionError):
            act(self.conn, case, "complete_follow_up")

    def test_validation_errors(self):
        with self.assertRaises(ValidationError) as cm:
            workflow.create_case(self.conn, {"operator_id": HARBOR, "caller_last4": "12", "issue_type": "nope"})
        self.assertEqual(set(cm.exception.fields), {"booking_ref", "caller_last4", "issue_type", "location"})

    def test_sla_state_is_derived(self):
        case, _ = report(self.conn)
        self.assertEqual(workflow.present(case)["sla"]["state"], "met")
        held, _ = report(self.conn, "BK-1002", "0000", "cant_unlock_app")
        self.assertEqual(workflow.present(held)["sla"]["state"], "paused")


if __name__ == "__main__":
    unittest.main()
