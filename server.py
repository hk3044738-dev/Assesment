"""Tiny stdlib HTTP server: JSON API + static UI. No third-party dependencies."""
import json
import mimetypes
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import db, seed, triage, workflow

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
LOCK = threading.Lock()  # SQLite + read-modify-write cases: serialise mutating requests


def make_handler(db_path):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LockoutResolver/1.0"

        # -- plumbing --
        def log_message(self, fmt, *args):
            pass

        def _send(self, status, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _json_body(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                return body if isinstance(body, dict) else {}
            except (ValueError, json.JSONDecodeError):
                return None

        def _guard(self, fn):
            try:
                with LOCK:
                    conn = db.connect(db_path)
                    try:
                        seed.seed_if_empty(conn)
                        status, body = fn(conn)
                    finally:
                        conn.close()
                self._send(status, body)
            except workflow.ValidationError as e:
                self._send(400, {"error": "Please fix the highlighted fields.", "fields": e.fields})
            except workflow.ActionError as e:
                self._send(e.status, {"error": str(e)})
            except Exception as e:  # last-resort: never leak a stack trace to the client
                self.log_error("unhandled: %r", e)
                self._send(500, {"error": "Something went wrong on our side."})

        # -- routes --
        def do_GET(self):
            path, _, query = self.path.partition("?")
            params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)

            if path == "/api/meta":
                return self._guard(lambda c: (200, {
                    "operators": db.list_operators(c), "issues": triage.ISSUES,
                    "demo_bookings": db.list_demo_bookings(c),
                }))
            if path == "/api/cases":
                def listing(c):
                    cases = [workflow.present(x) for x in db.list_cases(c, params.get("operator_id"))]
                    return 200, {"cases": cases}
                return self._guard(listing)
            m = re.fullmatch(r"/api/cases/([\w-]+)", path)
            if m:
                def one(c):
                    case = db.load_case(c, m.group(1))
                    if not case or (params.get("operator_id") and case["operator_id"] != params["operator_id"]):
                        return 404, {"error": "Case not found."}
                    return 200, workflow.present(case)
                return self._guard(one)
            return self._static(path)

        def do_POST(self):
            body = self._json_body()
            if body is None:
                return self._send(400, {"error": "Body must be valid JSON."})
            if self.path == "/api/cases":
                def create(c):
                    case, dup = workflow.create_case(c, body)
                    return (200 if dup else 201), {"case": workflow.present(case), "duplicate": dup}
                return self._guard(create)
            m = re.fullmatch(r"/api/cases/([\w-]+)/actions", self.path)
            if m:
                return self._guard(lambda c: (200, workflow.present(workflow.apply_action(c, m.group(1), body))))
            if self.path == "/api/reset":
                def reset(c):
                    db.reset(c)
                    seed.seed(c)
                    return 200, {"ok": True}
                return self._guard(reset)
            self._send(404, {"error": "Not found."})

        def _static(self, path):
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            full = os.path.realpath(os.path.join(STATIC_DIR, rel))
            if not full.startswith(os.path.realpath(STATIC_DIR) + os.sep) or not os.path.isfile(full):
                return self._send(404, {"error": "Not found."})
            with open(full, "rb") as f:
                self._send(200, f.read(), mimetypes.guess_type(full)[0] or "application/octet-stream")

    return Handler


def serve(host="127.0.0.1", port=8000, db_path=None):
    httpd = ThreadingHTTPServer((host, port), make_handler(db_path or db.DEFAULT_PATH))
    print(f"Lockout Resolver running at http://{host}:{port}  (Ctrl+C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
