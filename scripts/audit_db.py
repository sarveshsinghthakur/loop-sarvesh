"""Print the LOOP SQLite schema (read only). Used by the Rust migration audit."""

import os
import sqlite3
from pathlib import Path

root = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "loop"
db = root / "loop.db"
print("db:", db, db.exists())
con = sqlite3.connect(str(db))
tables = [r[0] for r in con.execute("select name from sqlite_master where type='table' order by name")]
print(len(tables), "tables:")
print(", ".join(tables))
for name in ("conversations", "messages", "settings", "app_settings", "providers", "tasks"):
    rows = list(con.execute(f"pragma table_info({name})"))
    if rows:
        print(f"\n{name}: " + ", ".join(f"{r[1]}:{r[2]}" for r in rows))
print("\nconversation count:", list(con.execute("select count(*) from conversations"))[0][0] if "conversations" in tables else "n/a")
con.close()
