"""Mock fleet data. Times are relative to 'now' so the demo works on any day.

Each vehicle's `telematics` value drives how the mocked remote-unlock behaves:
  ok       - command always succeeds
  flaky    - first attempt times out, retry succeeds
  fail     - device never responds (hardware fault)
  offline  - no cellular connection; remote unlock is not even offered
"""
from datetime import timedelta

from . import db
from .util import iso, now

OPERATORS = [
    ("op_harbor", "Harbor City Rentals"),
    ("op_sunset", "Sunset Mobility"),
]

# id, operator, make/model, plate, keyless, telematics
VEHICLES = [
    ("V1", "op_harbor", "Tesla Model 3", "8ABC123", 1, "ok"),
    ("V2", "op_harbor", "Toyota Corolla", "7XYZ456", 1, "flaky"),
    ("V3", "op_harbor", "Honda Civic", "6QRS789", 1, "fail"),
    ("V4", "op_harbor", "Ford Escape", "5LMN321", 1, "offline"),
    ("V5", "op_harbor", "Nissan Altima", "4DEF654", 0, "offline"),   # physical key
    ("V6", "op_harbor", "Hyundai Elantra", "3GHI987", 1, "ok"),
    ("V7", "op_sunset", "Kia Niro", "2JKL246", 1, "ok"),
    ("V8", "op_harbor", "Mazda CX-5", "1MNO135", 1, "ok"),
    ("V9", "op_harbor", "Subaru Outback", "9PQR864", 1, "ok"),
]


def seed(conn):
    t = now()
    conn.executemany("INSERT INTO operators VALUES (?,?)", OPERATORS)
    conn.executemany("INSERT INTO vehicles VALUES (?,?,?,?,?,?)", VEHICLES)

    def booking(bid, op, vid, rid, name, last4, start, end):
        conn.execute(
            "INSERT INTO bookings VALUES (?,?,?,?,?,?,?,?)",
            (bid, op, vid, rid, name, last4, iso(t + start), iso(t + end)),
        )

    day = timedelta(days=1)
    booking("BK-1001", "op_harbor", "V1", "R-chen", "Maya Chen", "4821", -day, 2 * day)
    booking("BK-1002", "op_harbor", "V2", "R-ortega", "Luis Ortega", "7305", -day, 2 * day)
    booking("BK-1003", "op_harbor", "V3", "R-nair", "Priya Nair", "1192", -2 * day, day)
    booking("BK-1004", "op_harbor", "V4", "R-becker", "Tom Becker", "6640", -day, day)
    booking("BK-1005", "op_harbor", "V5", "R-khan", "Aisha Khan", "2058", -day, 2 * day)
    booking("BK-1006", "op_harbor", "V6", "R-reyes", "Dan Reyes", "9917", -3 * day,
            -timedelta(minutes=25))                                    # ended 25 min ago
    booking("BK-1007", "op_harbor", "V6", "R-wright", "Ella Wright", "3374", day, 3 * day)
    booking("BK-1008", "op_harbor", "V6", "R-park", "Noah Park", "8830", -timedelta(minutes=20),
            20 * timedelta(hours=1))
    booking("BK-1009", "op_harbor", "V8", "R-lee", "Jin Lee", "4417", -day, 2 * day)
    booking("BK-1010", "op_harbor", "V9", "R-alvarez", "Rosa Alvarez", "2290", -day, 2 * day)
    booking("BK-2001", "op_sunset", "V7", "R-diaz", "Sam Diaz", "5512", -day, day)

    # Aisha Khan already had two lockouts recently -> triggers the repeat-lockout rule.
    for i, days_ago in enumerate((5, 12), start=1):
        created = iso(t - timedelta(days=days_ago))
        case = {
            "id": f"LO-H{i:03d}", "operator_id": "op_harbor", "operator_name": "Harbor City Rentals",
            "booking_id": "BK-1005", "vehicle_id": "V5", "renter_id": "R-khan",
            "renter_name": "Aisha Khan", "vehicle_label": "Nissan Altima · 4DEF654",
            "intake": {"issue_type": "keys_locked_inside", "location": "Downtown garage",
                       "description": "Keys left on the seat.", "booking_ref": "BK-1005",
                       "plate": "", "caller_last4": "2058", "operator_id": "op_harbor"},
            "priority": "P3", "priority_reasons": ["no safety or urgency flags"],
            "status": "closed", "needs_human": False,
            "verification": {"ok": True, "reasons": [], "attempts": 0, "recently_ended": False,
                             "method": "auto"},
            "plan": [], "events": [{"ts": created, "audience": "internal", "kind": "history",
                                    "text": "Historical case (seed data)."}],
            "dispatch": None, "fee": None, "follow_up": None,
            "resolution": {"method": "locksmith", "note": "", "at": created},
            "created_at": created, "sla_due_at": created, "first_action_at": created,
            "duplicate_reports": 0, "handoff_summary": None, "escalation_reason": None,
        }
        db.save_case(conn, case)
    conn.commit()


def seed_if_empty(conn):
    if conn.execute("SELECT COUNT(*) FROM operators").fetchone()[0] == 0:
        seed(conn)
