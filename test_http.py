"""End-to-end test through the real HTTP server (temp database, random port)."""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from app.server import make_handler


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(os.path.join(cls.tmp.name, "t.db")))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def call(self, path, body=None):
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_full_flow_over_http(self):
        self.call("/api/reset", {})
        status, meta = self.call("/api/meta")
        self.assertEqual(status, 200)
        self.assertIn("keys_locked_inside", meta["issues"])

        status, out = self.call("/api/cases", {
            "operator_id": "op_harbor", "booking_ref": "bk-1001", "caller_last4": "4821",
            "issue_type": "keys_locked_inside", "location": "Pier 39"})
        self.assertEqual(status, 201)
        case = out["case"]
        self.assertEqual(case["status"], "awaiting_confirmation")

        status, out = self.call("/api/cases", {
            "operator_id": "op_harbor", "booking_ref": "BK-1001", "caller_last4": "4821",
            "issue_type": "keys_locked_inside", "location": "Pier 39"})
        self.assertEqual((status, out["duplicate"]), (200, True))

        status, done = self.call(f"/api/cases/{case['id']}/actions",
                                 {"action": "confirm_resolved", "actor": "operator", "operator_id": "op_harbor"})
        self.assertEqual((status, done["status"]), (200, "resolved"))

    def test_errors_are_clean_json(self):
        status, out = self.call("/api/cases", {"operator_id": "op_harbor"})
        self.assertEqual(status, 400)
        self.assertIn("booking_ref", out["fields"])
        status, _ = self.call("/api/cases/NOPE")
        self.assertEqual(status, 404)
        status, _ = self.call("/api/cases/NOPE/actions", {"action": "x", "operator_id": "op_harbor"})
        self.assertEqual(status, 404)

    def test_static_ui_served_and_path_traversal_blocked(self):
        with urllib.request.urlopen(self.base + "/") as r:
            self.assertIn(b"Lockout Resolver", r.read())
        status, _ = self.call("/..%2f..%2fapp/db.py")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
