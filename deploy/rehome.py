"""After the data directory moved (the Mac's folder -> /data in the container): point the studies at their new place.

`projects.workspace` holds an absolute path. Everything else in the database is relative or history.

    python deploy/rehome.py /data/platform.db /Users/someone/old/data /data            # shows what would change
    python deploy/rehome.py /data/platform.db /Users/someone/old/data /data --apply

Run it with the server stopped. Rows whose new path does not exist are listed and, with --apply, still changed:
a study whose files were not copied cannot be revised either way.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path


def rehome(db_path: str, old: str, new: str, apply: bool = False) -> list[tuple[str, str, str, bool]]:
    """-> [(project id, old path, new path, new path exists)] for every study under `old`."""
    old, new = old.rstrip("/"), new.rstrip("/")
    con = sqlite3.connect(db_path)
    try:
        rows = con.execute("SELECT id, workspace FROM projects WHERE workspace = ? OR workspace LIKE ? ESCAPE '\\'",
                           (old, old.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%")).fetchall()
        out = [(pid, ws, new + ws[len(old):], Path(new + ws[len(old):]).is_dir()) for pid, ws in rows]
        if apply:
            with con:
                con.executemany("UPDATE projects SET workspace = ? WHERE id = ?", [(n, pid) for pid, _o, n, _e in out])
        return out
    finally:
        con.close()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--apply"]
    if len(args) != 3:
        raise SystemExit(__doc__)
    changes = rehome(*args, apply="--apply" in sys.argv)
    for pid, o, n, exists in changes:
        print(f"{pid}  {o}\n      -> {n}{'' if exists else '   (NOT THERE)'}")
    print(f"{len(changes)} studies " + ("changed" if "--apply" in sys.argv else "would change (add --apply)"))
