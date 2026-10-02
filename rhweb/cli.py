"""`rhweb` command line.

  rhweb serve [--host 127.0.0.1] [--port 8787]       run the web platform
  rhweb code                                          print the owner's access code
  rhweb grant <login> <credits>                       add credits to an account
  rhweb scaffold <workspace> --seed S --title T ...   create a study workspace (same layout the site creates)
  rhweb import-paper <workspace> --login L [...]      verify a finished harness project and publish it
  rhweb papers                                        list published papers
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="rhweb", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("serve"); s.add_argument("--host", default="127.0.0.1"); s.add_argument("--port", type=int, default=8787)
    sp.add_parser("code")
    s = sp.add_parser("grant"); s.add_argument("login"); s.add_argument("credits", type=int)
    s = sp.add_parser("import-paper"); s.add_argument("workspace"); s.add_argument("--login", required=True)
    s.add_argument("--name"); s.add_argument("--field", default=""); s.add_argument("--subfield", default="")
    s.add_argument("--repo-url"); s.add_argument("--model", default=""); s.add_argument("--backend", default="claude")
    s.add_argument("--seed", default=""); s.add_argument("--note", default="")
    s.add_argument("--audited", action="store_true", help="the workspace holds an independent audit report (reviews/audit.json)")
    s.add_argument("--origin", choices=["user", "seed-corpus"], default="user"); s.add_argument("--commit")
    s = sp.add_parser("scaffold", help="create a standalone study workspace exactly as the platform does")
    s.add_argument("workspace"); s.add_argument("--seed", required=True); s.add_argument("--title", required=True)
    s.add_argument("--slug", required=True); s.add_argument("--field", default=""); s.add_argument("--subfield", default="")
    s.add_argument("--login", required=True); s.add_argument("--name"); s.add_argument("--repo-url")
    s.add_argument("--origin", choices=["user", "seed-corpus"], default="user"); s.add_argument("--venue", default="ieee-icra")
    sp.add_parser("papers")
    a = ap.parse_args(argv)

    from .config import load_settings
    settings = load_settings()
    if a.cmd == "serve":
        import uvicorn
        from .app import create_app
        os.environ["RH_PORT"] = str(a.port)
        uvicorn.run(create_app(settings), host=a.host, port=a.port, log_level="info", proxy_headers=True, forwarded_allow_ips="127.0.0.1")
        return
    if a.cmd == "code":
        print(settings.dev_code)
        return
    from . import billing, library
    from .db import DB, now
    db = DB(settings.db_path)

    def user_for(login: str, name: str | None = None) -> dict:
        u = db.one("SELECT * FROM users WHERE login=?", (login,))
        if not u:
            db.run("INSERT INTO users(login, name, auth, created) VALUES (?,?,?,?)", (login, name or login, "dev", now()))
            u = db.one("SELECT * FROM users WHERE login=?", (login,))
        elif name and u["name"] != name:
            db.run("UPDATE users SET name=? WHERE id=?", (name, u["id"]))
            u["name"] = name
        return u

    if a.cmd == "grant":
        u = user_for(a.login)
        billing.Ledger(db).add(u["id"], a.credits, "grant", note="granted from the command line")
        print(f"{a.login}: balance {billing.Ledger(db).balance(u['id'])}")
    elif a.cmd == "import-paper":
        u = user_for(a.login, a.name)
        ws = Path(a.workspace).resolve()
        extra = {"note": a.note} if a.note else {}
        if a.audited:
            import subprocess
            tracked = subprocess.run(["git", "ls-files", "--error-unmatch", "reviews/audit.json"], cwd=ws, capture_output=True).returncode == 0
            if not (ws / "reviews" / "audit.json").is_file() or not tracked:
                print("NOT PUBLISHED: --audited needs reviews/audit.json in the workspace, committed to its repository", file=sys.stderr)
                sys.exit(1)
            extra["audited"] = True
        try:
            p = library.publish_workspace(db, settings, Path(a.workspace).resolve(), user=u, repo_url=a.repo_url, field=a.field,
                                          subfield=a.subfield, backend_name=a.backend, model=a.model, seed=a.seed,
                                          extra_ai=extra, origin=a.origin, commit_sha=a.commit)
        except library.PublishError as e:
            print(f"NOT PUBLISHED: {e}", file=sys.stderr)
            sys.exit(1)
        print(json.dumps({"id": p["id"], "title": p["title"]}))
    elif a.cmd == "scaffold":
        from .agent.backends import default_python, ensure_rh_shim
        from .pipeline import commit_all, scaffold_workspace
        ws = Path(a.workspace).resolve()
        brief = {"title": a.title, "slug": a.slug, "field": a.field, "subfield": a.subfield, "question": a.seed, "hardware": "cpu", "est_minutes": 30}
        scaffold_workspace(ws, python=default_python(settings), brand=settings.brand, seed=a.seed, brief=brief, answers=None, questions=None,
                           user={"login": a.login, "name": a.name or a.login}, venue=a.venue, repo_url=a.repo_url, origin=a.origin)
        commit_all(ws, "scaffold: project, brief and paper template")
        print(json.dumps({"workspace": str(ws), "rh": str(ensure_rh_shim(settings.data_dir / "bin", default_python(settings)))}))
    elif a.cmd == "papers":
        for p in db.all("SELECT id, field, title, status FROM papers ORDER BY id"):
            print(f"{p['id']}  {p['status']:<10} {p['field']:<24} {p['title'][:80]}")


if __name__ == "__main__":
    main()
