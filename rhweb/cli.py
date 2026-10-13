"""`rhweb` command line.

  rhweb serve [--host 127.0.0.1] [--port 8787]       run the web platform
  rhweb code                                          print the owner's access code
  rhweb grant <login> <credits> [--paid] [--note N]   add credits to an account (a negative number takes them back). A login with
                                                      no account yet gets one: the grant waits there for the first sign-in,
                                                      and comes on top of the welcome credits.
                                                      --paid puts them with the bought credits. No credits open GPU studies
  rhweb balance <login>                               an account's free and paid credits and its last ledger rows
  rhweb scaffold <workspace> --seed S --title T ...   create a study workspace (same layout the site creates)
  rhweb submit <workspace> --login L [...]            verify a finished harness project and submit it to the venue
                                                      (status `submitted`; no review is started). Alias: import-paper
  rhweb review <paper_id> [--force]                   run the paper's next review round now, with the configured panel,
                                                      and print the decision (--force: run the current round again)
  rhweb reviews <paper_id>                            print the paper's review record (JSON)
  rhweb direction <paper_id> --from-file F --login L  record a direction a person wrote for the revision (the owner's
                                                      text, stored and published as written; an empty file is refused)
  rhweb revise <paper_id> [workspace]                 carry out the recorded direction with the author backend, check the
                                                      result and store it as the next version
  rhweb withdraw <paper_id> --login L                 the owner withdraws a paper that was not accepted in round 1
  rhweb papers                                        list papers: id, status, round, score
  rhweb panel                                         the review panel's seats and which are available on this host
  rhweb requests                                      people who asked for an invitation on the site (newest first)
  rhweb admin-setup [--totp]                          make the owner's dashboard password and its hash (docs/ADMIN.md)
  rhweb qr-styles <start> <count> --style S [--style S ...] [--campaign C]
                                                      write down which poster each code of a numbered run (001, 002, ...) is
                                                      printed on, the styles in turn; a code not yet on the list is added
  rhweb invite <email>                                send that address an invitation code (docs/DEPLOY.md, "Invitations")
  rhweb mirror [project_id]                           check every study repository against the platform's copy; a change made
                                                      there from outside is rejected and overwritten (docs/GITHUB.md)

docs/REVIEW.md describes the venue's process.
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
    s.add_argument("--paid", action="store_true", help="grant them as paid credits (as if bought)")
    s.add_argument("--note", default="")
    s = sp.add_parser("balance"); s.add_argument("login")
    for name in ("submit", "import-paper"):         # `import-paper` is the older name of `submit`
        s = sp.add_parser(name); s.add_argument("workspace"); s.add_argument("--login", required=True)
        s.add_argument("--name"); s.add_argument("--field", default=""); s.add_argument("--subfield", default="")
        s.add_argument("--repo-url"); s.add_argument("--model", default=""); s.add_argument("--backend", default="claude")
        s.add_argument("--seed", default=""); s.add_argument("--note", default="")
        s.add_argument("--audited", action="store_true", help="the workspace holds an independent audit report (reviews/audit.json)")
        s.add_argument("--origin", choices=["user", "seed-corpus"], default="user"); s.add_argument("--commit")
    s = sp.add_parser("review", help="run the paper's next review round synchronously and print the decision")
    s.add_argument("paper_id"); s.add_argument("--force", action="store_true", help="run the current round again, replacing its reviews and decision")
    s = sp.add_parser("reviews", help="print the paper's review record"); s.add_argument("paper_id")
    s = sp.add_parser("direction", help="record a direction a person wrote for the revision")
    s.add_argument("paper_id"); s.add_argument("--from-file", required=True); s.add_argument("--login", required=True)
    s = sp.add_parser("revise", help="carry out the recorded direction and store the next version")
    s.add_argument("paper_id"); s.add_argument("workspace", nargs="?")
    s = sp.add_parser("withdraw"); s.add_argument("paper_id"); s.add_argument("--login", required=True)
    s = sp.add_parser("scaffold", help="create a standalone study workspace exactly as the platform does")
    s.add_argument("workspace"); s.add_argument("--seed", required=True); s.add_argument("--title", required=True)
    s.add_argument("--slug", required=True); s.add_argument("--field", default=""); s.add_argument("--subfield", default="")
    s.add_argument("--login", required=True); s.add_argument("--name"); s.add_argument("--repo-url")
    s.add_argument("--origin", choices=["user", "seed-corpus"], default="user"); s.add_argument("--venue", default="ieee-icra")
    sp.add_parser("papers")
    sp.add_parser("blind", help="rewrite stored records and published files so that nothing names a model, a vendor, a tool or this machine")
    sp.add_parser("requests", help="people who asked for an invitation: when, email, the idea they typed")
    s = sp.add_parser("invite", help="send an address an invitation code; without mail configured, print the code to pass on")
    s.add_argument("email")
    s = sp.add_parser("admin-setup", help="make a password for the owner's dashboard and print it once with its hash (docs/ADMIN.md)")
    s.add_argument("--totp", action="store_true", help="also make an authenticator secret: signing in then takes its six digits too")
    s = sp.add_parser("qr-styles", help="write down which poster each code of a numbered print run is printed on (docs/ADMIN.md)")
    s.add_argument("start", type=int); s.add_argument("count", type=int)
    s.add_argument("--style", action="append", required=True, help="a poster style; give it once per style, in page order")
    s.add_argument("--campaign", default="", help="the print run's name, for codes this adds to the list")
    sp.add_parser("panel", help="the configured review panel and which seats this host can use")
    sp.add_parser("executor", help="take model work from a site elsewhere and do it here (RH_SITE_URL, RH_EXECUTOR_TOKEN; docs/EXECUTOR.md)")
    s = sp.add_parser("agents", help="where model-written code runs on this host and whether Claude and Codex are signed in")
    s.add_argument("action", nargs="?", choices=["status", "check", "codex-login", "claude-login"], default="status")
    s = sp.add_parser("mirror", help="check the study repositories against the platform's copy and overwrite outside changes")
    s.add_argument("project_id", nargs="?")
    a = ap.parse_args(argv)

    from .config import load_settings
    settings = load_settings()
    if a.cmd == "blind":
        from . import blind, library, venue
        from .db import BLIND_VERSION, DB
        db = DB(settings.db_path)
        rows = "already done when the database was opened"      # DB() migrates once; a second pass would only hold the write lock
        with db.conn() as c:
            if c.execute("PRAGMA user_version").fetchone()[0] < BLIND_VERSION:
                c.execute("BEGIN IMMEDIATE")
                rows = blind.migrate(c)
                c.execute(f"PRAGMA user_version={BLIND_VERSION}")
                c.execute("COMMIT")
        files = blind.blind_library(settings.library_dir)
        papers = db.all("SELECT * FROM papers")
        for p in papers:                        # metadata.json is the public record as of now
            library.write_metadata(settings, p, venue.rounds(db, p))
        left = []
        for table, cols in (("reviews", "author, body"), ("papers", "ai, decision"), ("events", "message"), ("projects", "backend, error")):
            for row in db.all(f"SELECT {cols} FROM {table}"):
                left += blind.leaks(json.dumps(row, default=str))
        print(f"rows rewritten: {rows}; files: {files}; metadata.json rewritten for {len(papers)} papers; "
              f"hints left in stored records: {len(left)}" + (f" {sorted(set(left))[:20]}" if left else ""))
        return
    if a.cmd == "serve":
        import uvicorn
        from .app import create_app
        os.environ["RH_PORT"] = str(a.port)
        uvicorn.run(create_app(settings), host=a.host, port=a.port, log_level="info", proxy_headers=True, forwarded_allow_ips="127.0.0.1",
                    server_header=False)      # the response does not name the server software
        return
    if a.cmd == "code":
        print(settings.dev_code)
        return
    if a.cmd == "executor":
        import logging
        from . import agents, executor
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
        from .agent import backends, limits
        from . import security
        security.lock_down(settings.data_dir)
        backends.protect(security.protected_paths(settings.data_dir))
        agents.check_host(settings)             # the container: prove the per-study users hold, or studies are refused
        logging.getLogger("rhweb.executor").info("%s", limits.describe(settings))
        raise SystemExit(executor.main(settings))
    if a.cmd == "agents":
        from . import agents
        from .agent import jail
        if a.action == "codex-login":
            raise SystemExit(agents.codex_device_login())
        if a.action == "claude-login":
            raise SystemExit(agents.claude_token_login())
        st = agents.status(settings)
        print(f"guard     {st['guard']}" + ("" if st["guard"] != "none" else "   -> model-written commands are refused on this host"))
        if st["jail_check"] is not None or (a.action == "check" and jail.enabled()):
            res = st["jail_check"] or jail.selfcheck()
            for name, ok in res["checks"].items():
                print(f"  {'ok  ' if ok else 'FAIL'}  {name}")
            for n in res["notes"]:
                print(f"  note  {n}")
        for who in ("claude", "codex"):
            row = st[who]
            print(f"{who:<9} {'signed in' if row['signed_in'] else 'NOT SIGNED IN'} ({row['mode']})  {row['detail']}")
        bad = st["guard"].startswith("none") or (st["jail_check"] is not None and not st["jail_check"]["ok"])
        raise SystemExit(1 if a.action == "check" and (bad or not st["claude"]["signed_in"]) else 0)
    if a.cmd == "panel":
        from .agent.reviewers import build_panel, panel_plan
        from .review import review_settings
        if settings.agent_backend == "mock":
            print(f"RH_AGENT=mock: three mock reviewers and a mock chair (no model), flow `{settings.mock_review}`")
            return
        for row in panel_plan(settings):
            who = row["reviewer"].label if row["reviewer"] is not None else "-"
            print(f"{row['role']:<9} {row['spec']:<28} {'available' if row['available'] else 'NOT AVAILABLE: ' + str(row['reason'])}  {who}")
        seats, chair = build_panel(settings)
        need = review_settings(settings).min_reviews
        print(f"{len(seats)} reviewer seat(s) available, {need} needed; chair: {chair.label if chair is not None else 'none'}"
              + ("" if len(seats) >= need and chair is not None else "  -> rounds cannot be decided on this host"))
        return
    from . import billing, library, security
    from .db import DB, now
    db = DB(settings.db_path)

    def clean(text) -> str:
        """Stored text on its way to the owner's terminal (a title a model wrote, an idea a stranger typed, a
        progress line): one line of printable characters, so nothing in it can recolour, move or hide output."""
        return "".join(ch for ch in " ".join(str(text or "").split()) if ch.isprintable())

    def user_for(login: str, name: str | None = None) -> dict:
        u = security.user_by_login(db, login)           # one account per login, whatever its case
        if not u:
            db.run("INSERT INTO users(login, name, auth, created) VALUES (?,?,?,?)", (login, name or login, "dev", now()))
            u = security.user_by_login(db, login)
        elif name and u["name"] != name:
            db.run("UPDATE users SET name=? WHERE id=?", (name, u["id"]))
            u["name"] = name
        return u

    if a.cmd == "mirror":
        from cryptography.fernet import Fernet, InvalidToken
        from . import github, mirror
        rows = db.all("SELECT * FROM projects WHERE workspace IS NOT NULL" + (" AND id=?" if a.project_id else "") + " ORDER BY created",
                      (a.project_id,) if a.project_id else ())
        changed = 0
        for p in rows:
            ws = Path(p["workspace"])
            u = db.one("SELECT * FROM users WHERE id=?", (p["user_id"],)) or {}
            if u.get("auth") == "dev":
                tok = github.gh_cli_token()
            else:
                try:
                    tok = Fernet(settings.token_key.encode()).decrypt(u["token_enc"].encode()).decode() if u.get("token_enc") else None
                except InvalidToken:
                    tok = None
            url = f"https://github.com/{p['repo_full_name']}.git" if p["repo_full_name"] else None
            if not (ws / ".git").exists() or not ((tok and url) or mirror.plain_url(settings, u.get("login"), p["slug"], p["id"])):
                print(f"{p['id']}  no mirror ({'no repository' if not url else 'no credential' if not tok else 'no workspace'})")
                continue
            last = (db.one("SELECT MAX(id) AS n FROM events WHERE project_id=?", (p["id"],)) or {}).get("n") or 0
            ok = mirror.mirror_project(db, settings, p["id"], ws, github.GitHub(tok) if tok and url else None, url)
            notes = [e["message"] for e in db.all("SELECT message FROM events WHERE project_id=? AND id>? ORDER BY id", (p["id"], last))]
            changed += sum("outside the platform" in n or "had been removed" in n for n in notes)
            print(f"{p['id']}  {'in line with the platform' if ok and not notes else 'REPAIRED' if ok else 'COULD NOT BE WRITTEN'}  {url or ''}")
            for n in notes:
                print(f"    {n}")
        print(f"{len(rows)} studies checked, {changed} outside change(s) undone")
    elif a.cmd == "grant":
        u = user_for(a.login)
        ledger = billing.Ledger(db)
        ledger.grant(u["id"], a.credits, paid=a.paid, note=a.note or "granted from the command line")
        b = ledger.balances(u["id"])
        print(f"{a.login}: balance {b['total']} ({b['free']} free, {b['paid']} paid)")
    elif a.cmd == "balance":
        u = db.one("SELECT * FROM users WHERE login=?", (a.login,))
        if not u:
            sys.exit(f"no account: {a.login}")
        ledger = billing.Ledger(db)
        b = ledger.balances(u["id"])
        print(f"{a.login}: balance {b['total']} ({b['free']} free, {b['paid']} paid)")
        for r in ledger.history(u["id"], 15):
            print(f"  {r['ts']}  {r['delta']:+6d}  {r['pool']:4}  {r['kind']:13}  {r['project_id'] or '':12}  {r['note'] or ''}")
    elif a.cmd in ("submit", "import-paper"):
        u = user_for(a.login, a.name)
        ws = Path(a.workspace).resolve()
        extra = {"note": a.note} if a.note else {}
        if a.audited:
            from .github import study_git
            tracked = study_git(["cat-file", "-e", "HEAD:./reviews/audit.json"], ws).returncode == 0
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
        print(json.dumps({"id": p["id"], "title": p["title"], "status": p["status"], "round": p["round"]}))
    elif a.cmd == "scaffold":
        from .agent.backends import default_python, ensure_rh_shim
        from .pipeline import commit_all, scaffold_workspace
        ws = Path(a.workspace).resolve()
        brief = {"title": a.title, "slug": a.slug, "field": a.field, "subfield": a.subfield, "question": a.seed, "hardware": "cpu", "est_minutes": 30}
        scaffold_workspace(ws, python=default_python(settings), brand=settings.brand, seed=a.seed, brief=brief, answers=None, questions=None,
                           user={"login": a.login, "name": a.name or a.login}, venue=a.venue, repo_url=a.repo_url, origin=a.origin)
        commit_all(ws, "scaffold: project, brief and paper template")
        print(json.dumps({"workspace": str(ws), "rh": str(ensure_rh_shim(settings.data_dir / "bin", default_python(settings)))}))
    elif a.cmd == "qr-styles":
        from . import admin, track
        track.Tracker(db, settings.token_key, admin.zone(settings.admin_tz))      # the tables, and the style column on an older list
        styles = [t for t in (security.plain_text(x).strip()[:track.STYLE_MAX] for x in a.style) if t]
        if not 1 <= a.count <= 2000 or a.start < 0 or not 1 <= len(styles) <= track.STYLES_MOST:
            raise SystemExit(f"qr-styles: a start of 0 or more, a count of 1 to 2000, and 1 to {track.STYLES_MOST} styles")
        codes = track.numbered(a.start, a.count)
        new = track.add_codes(db, codes, security.plain_text(a.campaign).strip())
        n = track.set_styles(db, codes, styles)
        print(f"{codes[0]}..{codes[-1]}: poster style written on {n} codes ({new} new on the list)")
        for r in db.all("SELECT style, COUNT(*) AS n, MIN(code) AS first, MAX(code) AS last FROM qr_codes WHERE style<>'' GROUP BY style ORDER BY first"):
            print(f"  {r['n']:>4}  {r['first']}..{r['last']}  {r['style']}")
    elif a.cmd == "admin-setup":
        from . import admin
        password = admin.new_passphrase(4, 5)
        print(f"password (shown once, stored nowhere): {password}\nRH_ADMIN_PASS_HASH={admin.hash_passphrase(password)}")
        if a.totp:
            secret = admin.new_totp_secret()
            print(f"RH_ADMIN_TOTP_SECRET={secret}\nauthenticator app: {admin.otpauth_uri(secret, 'owner', settings.brand + ' admin')}")
        print("Set RH_ADMIN_HOST to the dashboard's own host name and restart the server.")
    elif a.cmd == "invite":
        import time
        from . import invites
        from .mail import ADDRESS, Mailer
        email = a.email.strip().lower()
        if not ADDRESS.fullmatch(email):
            sys.exit("that is not an email address")
        row = db.one("SELECT status FROM access_requests WHERE email=?", (email,))
        if row and row["status"] == "redeemed":
            sys.exit("that invitation was already used")
        if not row:                                 # invited without having asked on the site
            db.run("INSERT INTO access_requests(email, idea, ts) VALUES (?,?,?)", (email, "", time.time()))
        invites.configure(settings.token_key)       # the code's hash is keyed as the site keys it, or the site would not know the code
        mailer, code = Mailer(settings), invites.new_code()
        if mailer.enabled and not mailer.send(email, *invites.invitation(settings.brand, code, settings.public_url), invitation=True):
            sys.exit("the mail was not sent (see the log); no code was issued")
        invites.issue(db, email, code)
        print(f"invitation sent to {email}" if mailer.enabled else
              f"mail is not configured: pass this code on yourself (works once, {invites.INVITE_DAYS} days): {code}")
    elif a.cmd == "requests":
        import time
        rows = db.all("SELECT email, idea, login, ts, status FROM access_requests ORDER BY ts DESC")
        for r in rows:
            # what a stranger typed goes to the owner's terminal: printable characters only (`clean`)
            print(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(r['ts']))}  {r['status'] or 'pending':<9} {clean(r['email']):<36} {clean(r['idea'])[:160]}")
        print(f"{len(rows)} request{'' if len(rows) == 1 else 's'}")
    elif a.cmd == "papers":
        for p in db.all("SELECT id, field, title, status, round, score, decision FROM papers ORDER BY id"):
            status = p["status"] + ("*" if library.pending(p) else "")           # *: a round is running
            score = f"{p['score']:.2f}" if p["score"] is not None else "-"
            print(f"{p['id']}  {status:<15} r{p['round'] or 1}  {score:>5}  {clean(p['field']):<24} {clean(p['title'])[:80]}")      # a model wrote these
    elif a.cmd in ("review", "reviews", "direction", "revise", "withdraw"):
        from . import venue
        from .review import ReviewError

        def stop(message: str) -> None:
            print(message, file=sys.stderr)
            sys.exit(1)

        paper = venue.get(db, a.paper_id)
        if not paper:
            stop(f"no such paper: {a.paper_id}")
        try:
            if a.cmd == "reviews":
                print(json.dumps(venue.record(db, paper, settings.public_url), indent=2))
            elif a.cmd == "review":
                out = venue.run_review(db, settings, a.paper_id, force=a.force,
                                       emit=lambda kind, message: print(f"[{clean(kind)}] {clean(message)}", file=sys.stderr))
                print(json.dumps(out, indent=2))
            elif a.cmd == "direction":
                # The text comes from a file a person wrote. This command only records it: it never composes one.
                try:
                    text = Path(a.from_file).read_text()
                except OSError as e:
                    stop(f"NOT RECORDED: cannot read {a.from_file}: {e}")
                if not text.strip():
                    stop("NOT RECORDED: the file is empty. A direction is what a person wrote; there is no default.")
                u = security.user_by_login(db, a.login)
                if not u:
                    stop(f"NOT RECORDED: no account {a.login}")
                p = venue.record_direction(db, settings, paper, u, text)
                print(json.dumps({"id": p["id"], "status": p["status"], "round": p["round"], "direction_by": a.login,
                                  "next": f"rhweb revise {p['id']} <workspace>"}))
            elif a.cmd == "withdraw":
                u = security.user_by_login(db, a.login)
                if not u:
                    stop(f"no account {a.login}")
                p = venue.withdraw(db, settings, paper, u)
                print(json.dumps({"id": p["id"], "status": p["status"]}))
            elif a.cmd == "revise":
                from .agent.backends import AgentError, default_python, make_backend
                project = db.project(paper["project_id"]) if paper.get("project_id") else None
                ws = Path(a.workspace or (project or {}).get("workspace") or "").resolve() if (a.workspace or project) else None
                if not ws or not ws.is_dir():
                    stop("NOT REVISED: name the study's workspace (rhweb revise <paper_id> <workspace>)")
                backend = make_backend(settings)
                try:
                    p, checks, _ = venue.execute_revision(
                        db, settings, backend, paper, ws, python=default_python(settings), project=project,
                        emit=lambda kind, message, phase=None: print(f"[{clean(kind)}] {clean(message)}", file=sys.stderr),
                        transcript=settings.data_dir / "logs" / f"{paper['id']}.revision.jsonl")
                except (venue.RevisionFailed, AgentError) as e:
                    venue.revision_failed(db, settings, paper["id"])
                    stop(f"NOT REVISED: {e}")
                except venue.VenueError:
                    raise
                except BaseException:
                    venue.revision_failed(db, settings, paper["id"])
                    raise
                print(json.dumps({"id": p["id"], "status": p["status"], "version": p["version"], "round": p["round"],
                                  "next": f"rhweb review {p['id']}"}))
        except venue.VenueError as e:
            stop(f"REFUSED: {e}")
        except ReviewError as e:
            stop(f"NO DECISION: {e}")


if __name__ == "__main__":
    main()
