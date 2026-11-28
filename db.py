"""SQLite persistence.

Reference data (operators, vehicles, bookings) is relational. A case is stored
as one JSON document plus a few indexed columns - it is an append-heavy
aggregate (events, plan, fee) that is always read and written as a whole.
"""
import json
import os
import sqlite3
from datetime import timedelta

from .util import iso, now

DEFAULT_PATH = os.environ.get(
    "LOCKOUT_DB", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "lockout.db")
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS operators (
    id TEXT PRIMARY KEY, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vehicles (
    id TEXT PRIMARY KEY, operator_id TEXT NOT NULL, make_model TEXT NOT NULL,
    plate TEXT NOT NULL, keyless INTEGER NOT NULL,
    telematics TEXT NOT NULL            -- ok | flaky | fail | offline (mock behaviour)
);
CREATE TABLE IF NOT EXISTS bookings (
    id TEXT PRIMARY KEY, operator_id TEXT NOT NULL, vehicle_id TEXT NOT NULL,
    renter_id TEXT NOT NULL, renter_name TEXT NOT NULL, phone_last4 TEXT NOT NULL,
    starts_at TEXT NOT NULL, ends_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY, operator_id TEXT NOT NULL, booking_id TEXT,
    renter_id TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL
);
"""

OPEN_STATUSES = ("awaiting_info", "in_progress", "awaiting_confirmation", "escalated")


def connect(path=None):
    path = path or DEFAULT_PATH
    if path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def reset(conn):
    for table in ("cases", "bookings", "vehicles", "operators"):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()


# ---- reference data ---------------------------------------------------------
def get_operator(conn, operator_id):
    row = conn.execute("SELECT * FROM operators WHERE id=?", (operator_id,)).fetchone()
    return dict(row) if row else None


def list_operators(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM operators ORDER BY name")]


def get_booking(conn, operator_id, booking_id):
    """Bookings are tenant-scoped: another operator's booking looks like 'not found'."""
    row = conn.execute(
        "SELECT * FROM bookings WHERE id=? AND operator_id=?", (booking_id, operator_id)
    ).fetchone()
    return dict(row) if row else None


def get_vehicle(conn, vehicle_id):
    row = conn.execute("SELECT * FROM vehicles WHERE id=?", (vehicle_id,)).fetchone()
    if not row:
        return None
    v = dict(row)
    v["keyless"] = bool(v["keyless"])
    return v


def list_demo_bookings(conn):
    rows = conn.execute(
        """SELECT b.id, b.operator_id, b.renter_name, b.phone_last4, v.plate, v.make_model
           FROM bookings b JOIN vehicles v ON v.id=b.vehicle_id ORDER BY b.id"""
    )
    return [dict(r) for r in rows]


# ---- cases ------------------------------------------------------------------
def next_case_id(conn):
    n = conn.execute("SELECT COUNT(*) FROM cases WHERE id NOT LIKE 'LO-H%'").fetchone()[0]
    return f"LO-{n + 1:04d}"


def save_case(conn, case):
    conn.execute(
        """INSERT INTO cases (id, operator_id, booking_id, renter_id, status, created_at, data)
           VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET booking_id=excluded.booking_id,
             renter_id=excluded.renter_id, status=excluded.status, data=excluded.data""",
        (case["id"], case["operator_id"], case["booking_id"], case["renter_id"],
         case["status"], case["created_at"], json.dumps(case)),
    )
    conn.commit()


def load_case(conn, case_id):
    row = conn.execute("SELECT data FROM cases WHERE id=?", (case_id,)).fetchone()
    return json.loads(row["data"]) if row else None


def list_cases(conn, operator_id=None):
    sql, args = "SELECT data FROM cases", ()
    if operator_id:
        sql, args = sql + " WHERE operator_id=?", (operator_id,)
    return [json.loads(r["data"]) for r in conn.execute(sql + " ORDER BY created_at DESC", args)]


def open_case_for_booking(conn, booking_id):
    marks = ",".join("?" * len(OPEN_STATUSES))
    row = conn.execute(
        f"SELECT data FROM cases WHERE booking_id=? AND status IN ({marks}) "
        "ORDER BY created_at DESC LIMIT 1",
        (booking_id, *OPEN_STATUSES),
    ).fetchone()
    return json.loads(row["data"]) if row else None


def prior_lockouts(conn, renter_id, days, exclude_id):
    """Resolved/closed cases for this renter in the last `days` days."""
    since = iso(now() - timedelta(days=days))
    row = conn.execute(
        """SELECT COUNT(*) FROM cases WHERE renter_id=? AND id<>? AND created_at>=?
           AND status IN ('resolved','closed')""",
        (renter_id, exclude_id, since),
    ).fetchone()
    return row[0]
