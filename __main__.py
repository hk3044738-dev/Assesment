import argparse

from . import db, seed
from .server import serve

p = argparse.ArgumentParser(description="Lockout Resolver prototype")
p.add_argument("--port", type=int, default=8000)
p.add_argument("--host", default="127.0.0.1")
p.add_argument("--reset", action="store_true", help="wipe and reseed the demo database first")
args = p.parse_args()

if args.reset:
    conn = db.connect()
    db.reset(conn)
    seed.seed(conn)
    conn.close()
    print("Demo data reset.")
serve(args.host, args.port)
