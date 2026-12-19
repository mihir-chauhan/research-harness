"""Deleting an account, by the person who holds it (the credits page: /account/delete).

What goes: every study (its chat, activity log, questions, brief, folder, transcripts and mirrors), every paper
the person chose to delete with its review record and library folder, the sessions (every browser is signed out),
the stored GitHub token (and the site's authorization at GitHub), the credits and their history, the daily
counters, the days the account was active, the invitation and the request for it, and the account itself.

What stays, and why:
  - a public paper the person chose to keep: as it is, byline included, but no longer linked to any account
    (no owner, no study), so nobody can direct, revise or withdraw it any more;
  - a record of each card payment (what was bought, the amount, Stripe's ids, how it ended), with nothing that
    names the account: payments are accounting records (Stripe keeps its own as well);
  - a keyed hash of the login (`deleted_accounts`): an account made again under that name gets no second
    welcome grant, and no grant from the settings re-creates it. The login itself is not kept;
  - a keyed hash of the person the welcome credits went to (`welcome_claims`: the mailbox of an email account, the
    Google id, the login): signing up again, under a new login or an alias of the same address, gets no second
    welcome. Neither the address nor the id is kept.

Nothing is deleted while anything of the account is still running: `busy` says what, the running studies are
asked to stop first, and the page asks again until they have. The rows go in one transaction."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import shutil
import time
from pathlib import Path

from .db import DB

log = logging.getLogger("rhweb.account")

SCHEMA = """
CREATE TABLE IF NOT EXISTS deleted_accounts (      -- accounts their holders deleted: a keyed hash of the login, never the login
  login_hash TEXT PRIMARY KEY, ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS payments_kept (         -- card payments of deleted accounts, kept for the books without the account
  id TEXT PRIMARY KEY, pack TEXT NOT NULL, credits INTEGER NOT NULL, amount INTEGER NOT NULL,
  session_id TEXT, payment_intent TEXT, status TEXT NOT NULL, refunded INTEGER NOT NULL DEFAULT 0, livemode INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL, updated TEXT NOT NULL, deleted REAL NOT NULL
);
"""
ACTIVE = ("clarifying", "briefing", "queued", "running")     # a study in one of these has something of the platform working on it
KEEP, DELETE = "keep", "delete"
STRIPE = "https://api.stripe.com/v1"


class DeleteError(Exception):
    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


def ensure(db: DB) -> None:
    with db.conn() as c:
        c.executescript(SCHEMA)


def login_hash(key: str, login: str) -> str:
    return hmac.new(("deleted account " + str(key)).encode(), str(login or "").strip().lower().encode(), hashlib.sha256).hexdigest()


def was_deleted(db: DB, key: str, login: str) -> bool:
    return bool(login) and db.one("SELECT 1 AS x FROM deleted_accounts WHERE login_hash=?", (login_hash(key, login),)) is not None


def welcome_claim(key: str, user: dict) -> str:
    """Who an account's welcome credits are for, as a keyed hash: one person, one welcome. An email account is its
    mailbox (rhweb/emailpin.py: mailbox, so ada+x@ and a.da@gmail.com are ada@ and ada@gmail.com), a Google account
    its Google id, any other its login."""
    from .emailpin import mailbox
    provider, ext = str(user.get("provider") or ""), str(user.get("ext_id") or "")
    if provider == "email" and mailbox(ext):
        who = "email:" + mailbox(ext)
    elif provider == "google" and ext:
        who = "google:" + ext
    else:
        who = "login:" + str(user.get("login") or "").strip().lower()
    return hmac.new(("welcome " + str(key)).encode(), who.encode(), hashlib.sha256).hexdigest()


def claim_past_welcomes(db: DB, key: str) -> int:
    """Write the claim of every account that had its welcome credits before claims were kept, so that an alias of
    its address made later is not a new person. Run at every start; a claim already there is left. -> claims written."""
    from .billing import OWNER_GRANT_NOTE, WELCOME
    users = db.all("SELECT id, login, provider, ext_id FROM users WHERE id IN (SELECT user_id FROM ledger WHERE kind='grant' AND "
                   "(note=? OR (delta > 0 AND ref IS NULL AND lower(note) LIKE ?)))", (WELCOME, OWNER_GRANT_NOTE.lower() + "%"))
    t = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    rows = [(welcome_claim(key, u), t) for u in users]
    with db.conn() as c:                    # one connection and one transaction, however many accounts
        c.execute("BEGIN IMMEDIATE")
        try:
            n = c.executemany("INSERT OR IGNORE INTO welcome_claims(claim, ts) VALUES (?,?)", rows).rowcount if rows else 0
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
    return max(0, n)


def without_deleted(db: DB, key: str, spec: str) -> str:
    """RH_PENDING_GRANTS without the pairs for logins whose accounts were deleted (a grant would make the account again)."""
    keep = []
    for part in [x.strip() for x in str(spec or "").split(",") if x.strip()]:
        login = part.split("=", 1)[0].strip()
        if was_deleted(db, key, login):
            log.warning("pending grant skipped: that account was deleted by its holder")
            continue
        keep.append(part)
    return ",".join(keep)


# ------------------------------------------------------------------ what the page shows
def public_papers(db: DB, user_id: int) -> list[dict]:
    """The account's papers in the library (every status is public there, a withdrawn one too), newest first."""
    return db.all("SELECT id, title, status, published_at, round, decision FROM papers WHERE user_id=? ORDER BY published_at DESC, id",
                  (user_id,))


def summary(db: DB, user_id: int) -> dict:
    papers = public_papers(db, user_id)
    linked = {p["id"] for p in papers}
    studies = db.all("SELECT id, paper_id, status FROM projects WHERE user_id=?", (user_id,))
    return {"studies": len(studies), "private": sum(1 for p in studies if not p["paper_id"] or p["paper_id"] not in linked),
            "active": sum(1 for p in studies if p["status"] in ACTIVE), "papers": papers}


def choices(db: DB, user_id: int, given) -> dict[str, str]:
    """{paper id: keep | delete} for every public paper of the account, from what the person sent. Every one needs
    a choice; an id that is not one of the account's papers is refused, so nothing of anyone else can be named."""
    given = given if isinstance(given, dict) else {}
    mine = {p["id"] for p in public_papers(db, user_id)}
    strange = [k for k in given if k not in mine]
    if strange:
        raise DeleteError("Only your own papers can be chosen.", 400)
    out = {}
    for pid in sorted(mine):
        c = given.get(pid)
        if c not in (KEEP, DELETE):
            raise DeleteError("Choose for each public paper whether it stays public or is deleted.", 400)
        out[pid] = c
    return out


def busy(db: DB, user_id: int, working: set | None = None) -> list[str]:
    """What of the account is still being worked on, in words for the page (empty: it can be deleted now)."""
    out, working = [], set(working or ())         # a copy: the live set of every account's submissions changes meanwhile
    for p in db.all("SELECT id, title, seed, status FROM projects WHERE user_id=? AND status IN (%s)" % ",".join("?" * len(ACTIVE)),
                    (user_id, *ACTIVE)):
        out.append(f"The study “{(p['title'] or p['seed'] or '')[:80]}” is {p['status']}.")
    for p in public_papers(db, user_id):
        if isinstance(p.get("decision"), dict) and p["decision"].get("pending"):
            out.append(f"The paper “{p['title'][:80]}” is being reviewed right now.")
    for pid in working or ():
        p = db.one("SELECT title, seed FROM projects WHERE id=? AND user_id=?", (pid, user_id))
        if p:
            out.append(f"The study “{(p['title'] or p['seed'] or '')[:80]}” is being submitted.")
    return out


# ------------------------------------------------------------------ outside this server (each one best effort, and said in the log)
def expire_open_checkouts(db: DB, user_id: int, secret_key: str, post=None) -> int:
    """Close the account's Stripe payment pages that are still open, so nothing can be paid for it afterwards."""
    if not secret_key:
        return 0
    n = 0
    for row in db.all("SELECT id, session_id FROM payments WHERE user_id=? AND status='open' AND session_id IS NOT NULL", (user_id,)):
        if not re.fullmatch(r"cs_[A-Za-z0-9_]{1,250}", row["session_id"] or ""):
            continue
        try:
            status = _post(f"{STRIPE}/checkout/sessions/{row['session_id']}/expire", secret_key, post)
        except Exception as e:                  # never the key, never Stripe's own text
            log.warning("account delete: an open payment page could not be closed (%s)", type(e).__name__)
            continue
        if status == 200:
            n += 1
            db.run("UPDATE payments SET status='expired' WHERE id=? AND status='open'", (row["id"],))
        else:
            log.warning("account delete: Stripe answered %s when an open payment page was closed", status)
    return n


def stripe_customers(db: DB, user_id: int) -> list[str]:
    """The Stripe customers that keep an account's saved cards (`stripe_customers`, where the site keeps them)."""
    if not _has_table(db, "stripe_customers"):
        return []
    try:
        rows = db.all("SELECT customer FROM stripe_customers WHERE user_id=?", (user_id,))
    except Exception as e:                      # a table of another shape: the deletion goes on without it
        log.warning("account delete: stripe_customers could not be read (%s)", type(e).__name__)
        return []
    return [r["customer"] for r in rows if re.fullmatch(r"cus_[A-Za-z0-9]{1,250}", str(r.get("customer") or ""))]


def delete_stripe_customers(customers: list[str], secret_key: str, delete=None) -> int:
    """Delete those customers at Stripe, which removes the saved cards. Stripe keeps its own payment records as the law
    asks of it. Called once the account's rows are gone, so a deletion that stops before that leaves the cards alone."""
    if not secret_key:
        return 0
    n = 0
    for customer in customers:
        if not re.fullmatch(r"cus_[A-Za-z0-9]{1,250}", str(customer or "")):
            continue
        try:
            status = (delete or _delete)(f"{STRIPE}/customers/{customer}", secret_key)
        except Exception as e:
            log.warning("account delete: a Stripe customer could not be deleted (%s)", type(e).__name__)
            continue
        if status in (200, 404):                # 404: gone already
            n += 1
        else:
            log.warning("account delete: Stripe answered %s when a customer was deleted", status)
    return n


def revoke_github(client_id: str, client_secret: str, token: str | None, delete=None) -> bool:
    """Remove the site's authorization from the person's GitHub account (the token, and the grant it came from)."""
    if not (client_id and client_secret and token):
        return False
    try:
        status = (delete or _gh_delete)(f"https://api.github.com/applications/{client_id}/grant", (client_id, client_secret), {"access_token": token})
    except Exception as e:
        log.warning("account delete: the GitHub authorization could not be removed (%s)", type(e).__name__)
        return False
    if status not in (204, 404, 422):           # 404/422: the token is no longer valid there
        log.warning("account delete: GitHub answered %s when the authorization was removed", status)
        return False
    return True


def _post(url: str, key: str, post=None) -> int:
    if post is not None:
        return post(url, key)
    import requests
    return requests.post(url, auth=(key, ""), timeout=20).status_code


def _gh_delete(url: str, auth: tuple, body: dict) -> int:
    import requests
    return requests.delete(url, auth=auth, json=body, headers={"Accept": "application/vnd.github+json"}, timeout=15).status_code


def _delete(url: str, key: str) -> int:
    import requests
    return requests.delete(url, auth=(key, ""), timeout=20).status_code


def _has_table(c, name: str) -> bool:
    q = "SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name=?"
    return (c.one(q, (name,)) if isinstance(c, DB) else c.execute(q, (name,)).fetchone()) is not None


# ------------------------------------------------------------------ the rows
def purge_rows(db: DB, key: str, user: dict, chosen: dict[str, str], working=()) -> dict:
    """Every row of the account, in one transaction. What `busy` looks at is looked at again inside it, with the write
    lock held: a run that started meanwhile stops the deletion before a row is gone. `working`: studies being
    submitted right now. -> what the files step needs, and the counts."""
    uid, login = user["id"], user["login"]
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            going = c.execute("SELECT id FROM projects WHERE user_id=? AND status IN (%s)" % ",".join("?" * len(ACTIVE)), (uid, *ACTIVE)).fetchall()
            pending = c.execute("SELECT 1 FROM papers WHERE user_id=? AND json_extract(decision, '$.pending') = 1", (uid,)).fetchall()
            working = set(working or ())
            submitting = [r for r in c.execute("SELECT id FROM projects WHERE user_id=?", (uid,)).fetchall() if r["id"] in working]
            if going or pending or submitting:
                raise DeleteError("Something of your account started running again. Try once more.", 409)
            mine = {r["id"] for r in c.execute("SELECT id FROM papers WHERE user_id=?", (uid,)).fetchall()}
            if set(chosen) != mine:             # a paper came or went since the choices were made
                raise DeleteError("Your papers changed while you were choosing. Reload the page and choose again.", 409)
            gone = [p for p, what in chosen.items() if what == DELETE]
            kept = [p for p, what in chosen.items() if what == KEEP]
            projects = [dict(r) for r in c.execute("SELECT id, slug, workspace FROM projects WHERE user_id=?", (uid,)).fetchall()]
            pids = [p["id"] for p in projects]
            for p in gone:
                c.execute("DELETE FROM reviews WHERE paper_id=?", (p,))
                c.execute("DELETE FROM papers WHERE id=? AND user_id=?", (p, uid))
            for p in kept:                      # public, as it is; no longer anyone's
                c.execute("UPDATE papers SET user_id=NULL, project_id=NULL WHERE id=? AND user_id=?", (p, uid))
            c.execute("UPDATE papers SET project_id=NULL WHERE project_id IN (SELECT id FROM projects WHERE user_id=?)", (uid,))
            jobs = set()
            for pid in pids:
                c.execute("DELETE FROM events WHERE project_id=?", (pid,))
                c.execute("DELETE FROM messages WHERE project_id=?", (pid,))
            if _has_table(c, "remote_jobs"):    # the executor's jobs for the account's own studies (rhweb/remote.py): `<kind>:<study id>`
                for pid in pids:
                    for j in c.execute("SELECT id, key FROM remote_jobs WHERE key LIKE ? AND state NOT IN ('queued','claimed')", (f"%:{pid}",)).fetchall():
                        if j["key"].split(":", 1)[1] == pid:        # exactly this study's: never a job of anyone else's that mentions it
                            jobs.add(j["id"])
                for j in jobs:
                    c.execute("DELETE FROM remote_events WHERE job_id=?", (j,))
                    c.execute("DELETE FROM remote_jobs WHERE id=?", (j,))
            c.execute("DELETE FROM ledger WHERE user_id=?", (uid,))
            t = time.time()
            c.execute("INSERT OR IGNORE INTO payments_kept(id, pack, credits, amount, session_id, payment_intent, status, refunded, livemode, created, updated, deleted) "
                      "SELECT id, pack, credits, amount, session_id, payment_intent, status, refunded, livemode, created, updated, ? FROM payments "
                      "WHERE user_id=? AND status NOT IN ('open','expired','failed')", (t, uid))
            kept_payments = c.execute("SELECT changes() AS n").fetchone()["n"]
            c.execute("DELETE FROM payments WHERE user_id=?", (uid,))
            for table in ("stripe_customers", "sessions", "quota_events", "activity"):
                if _has_table(c, table) and "user_id" in {r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}:
                    c.execute(f"DELETE FROM {table} WHERE user_id=?", (uid,))
            c.execute("DELETE FROM projects WHERE user_id=?", (uid,))
            emails = [r["email"] for r in c.execute("SELECT email FROM access_requests WHERE lower(login)=lower(?)", (login,)).fetchall()]
            for e in emails:
                if _has_table(c, "invite_log"):
                    c.execute("DELETE FROM invite_log WHERE lower(email)=lower(?)", (e,))
            c.execute("DELETE FROM access_requests WHERE lower(login)=lower(?)", (login,))
            c.execute("DELETE FROM invited_users WHERE login=?", (login.lower(),))
            c.execute("DELETE FROM users WHERE id=?", (uid,))
            c.execute("INSERT OR REPLACE INTO deleted_accounts(login_hash, ts) VALUES (?,?)", (login_hash(key, login), t))
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
    return {"projects": projects, "deleted_papers": gone, "kept_papers": kept, "payments_kept": kept_payments, "studies": len(pids),
            "remote_jobs": sorted(jobs)}


# ------------------------------------------------------------------ the files
def _remove(path: Path) -> bool:
    """Remove a folder or file. A study's folder may belong to the study's own user (rhweb/agent/jail.py): what root
    may not remove there is removed as that user, then the empty folder itself."""
    path = Path(path)
    if path.is_symlink() or path.is_file():
        try:
            path.unlink()
        except OSError:
            pass
        return not path.exists() and not path.is_symlink()
    if not path.is_dir():
        return True
    shutil.rmtree(path, ignore_errors=True)
    if path.exists():
        try:
            from .agent import jail
            with jail.as_owner(path):
                for child in list(path.iterdir()):
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
            path.rmdir()
        except OSError:
            pass
    return not path.exists()


def purge_files(settings, user: dict, done: dict) -> list[str]:
    """The account's files once its rows are gone. -> the ones that could not be removed (logged; nothing points at them)."""
    from . import mirror
    left, data = [], Path(settings.data_dir)
    for p in done["projects"]:
        ws = Path(p["workspace"]) if p.get("workspace") else None
        if ws is not None:
            try:
                ws.resolve().relative_to(Path(settings.workspaces_dir).resolve())      # never anything outside the workspaces
            except ValueError:
                ws = None
        targets = [data / "logs" / f"{p['id']}.agent.jsonl"]
        if ws is not None:
            targets += [ws, data / "push" / (hashlib.sha256(os.path.realpath(ws).encode()).hexdigest()[:24] + ".git")]     # as rhweb/github.py names it
        plain = mirror.plain_url(settings, user["login"], p.get("slug") or "", p["id"])
        if plain and mirror.is_local(plain):
            targets.append(Path(os.path.expanduser(plain)))
        for t in targets:
            if not _remove(t):
                left.append(str(t))
    for jid in done.get("remote_jobs") or ():
        if re.fullmatch(r"[0-9a-f]{32}", str(jid)):
            for t in (data / "remote").glob(f"{jid}.*"):
                if not _remove(t):
                    left.append(str(t))
    for paper in done["deleted_papers"]:
        for t in (Path(settings.library_dir) / paper, data / "logs" / f"{paper}.revision.jsonl"):
            if not _remove(t):
                left.append(str(t))
    home = Path(settings.workspaces_dir) / user["login"]
    if home.is_dir() and not any(home.iterdir()):
        try:
            home.rmdir()
        except OSError:
            left.append(str(home))
    if left:
        log.warning("account delete: %d file(s) could not be removed", len(left))
    return left
