"""One-off helper: create the `loop` database on the Neon branch and switch LOOP to it.

Run from the project root:
    python scripts/setup_neon_loop.py <base_connection_uri>

The base URI must point at the branch endpoint (any database the role owns).
Nothing secret is printed or written to the repository.
"""
from __future__ import annotations

import sys

import psycopg
from sqlalchemy.engine import make_url

from backend.database import storage


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python scripts/setup_neon_loop.py <base_connection_uri>")
        return 2
    base = sys.argv[1]
    url = make_url(base)
    admin = url.set(database="neondb")
    with psycopg.connect(admin.render_as_string(hide_password=False), autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = 'loop'")
            if cur.fetchone() is None:
                cur.execute("CREATE DATABASE loop")
                print("created database loop")
            else:
                print("database loop already exists")

    target = url.set(database="loop").render_as_string(hide_password=False)
    tested = storage.test_connection(target)
    print("test:", tested["ok"], tested["latency_ms"], "ms", tested["error"][:200])
    if not tested["ok"]:
        return 1
    result = storage.apply_choice(target)
    print("saved:", result["ok"], result.get("message", ""), result.get("error", "")[:200])
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
