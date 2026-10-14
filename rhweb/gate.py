"""The door of the sign-in page. With invitations on, nobody gets an account without an access code:
the code is typed first, a correct one leaves a short-lived pass in the visitor's session, and the
GitHub sign-in that follows makes an account only for a session that holds one. Accounts that already
exist, and the logins on the allow-list, sign in as before.

Wrong codes are counted here, in the database, apart from the owner's code (rhweb/security.py): per
address, and for all addresses together, so that changing address does not buy more guesses."""
from __future__ import annotations

import time

from . import invites, security
from .db import DB

SCHEMA = "CREATE TABLE IF NOT EXISTS gate_attempts (ip TEXT NOT NULL, ts REAL NOT NULL);\nCREATE INDEX IF NOT EXISTS gate_attempts_ts ON gate_attempts(ts);"
PER_ADDRESS = (8, 900)                 # wrong codes one address may send in 15 minutes
PER_ADDRESS_DAY = (20, 86400)          # and in a day
EVERYONE = ((200, 900), (1500, 86400)) # all addresses together. With a hundred unused codes out, a day's worth of
                                       # guesses from everywhere finds one with a chance of about one in a thousand
PASS_S = 1800                          # how long a correct code keeps the door open for the GitHub sign-in
MESSAGES = {"wrong": "That access code is not right. Check it and try again.",
            "used": "That access code was already used. Each code works once.",
            "expired": f"That access code has run out. Codes work for {invites.INVITE_DAYS} days. Ask for a new invitation.",
            "locked": "Too many attempts. Wait 15 minutes.",
            "locked_day": "Too many attempts today. Try again tomorrow.",
            "needed": "Enter your access code first. New accounts need one.",
            "taken": "That access code was used while you were signing in. Ask for a new invitation.",
            "link_wrong": "That invitation link is not right. Open it from your invitation mail again.",
            "link_used": "That invitation was already used. Each one works once. If the account is yours, log in with GitHub.",
            "link_expired": f"That invitation has run out. Invitations work for {invites.INVITE_DAYS} days. Ask for a new one."}


def ensure(db: DB) -> None:
    with db.conn() as c:
        c.executescript(SCHEMA)


def locked(db: DB, ip: str, t: float | None = None) -> str | None:
    """Why codes are not being checked right now ("locked", "locked_day"), or None."""
    t, ip = time.time() if t is None else t, security.code_key(ip)
    db.run("DELETE FROM gate_attempts WHERE ts < ?", (t - 86400,))
    for (limit, window), why in ((PER_ADDRESS, "locked"), (PER_ADDRESS_DAY, "locked_day")):
        if db.one("SELECT COUNT(*) AS n FROM gate_attempts WHERE ip=? AND ts > ?", (ip, t - window))["n"] >= limit:
            return why
    for (limit, window), why in zip(EVERYONE, ("locked", "locked_day")):
        if db.one("SELECT COUNT(*) AS n FROM gate_attempts WHERE ts > ?", (t - window,))["n"] >= limit:
            return why
    return None


def wrong(db: DB, ip: str, t: float | None = None) -> None:
    db.run("INSERT INTO gate_attempts(ip, ts) VALUES (?,?)", (security.code_key(ip), time.time() if t is None else t))


def try_code(db: DB, ip: str, code: str, t: float | None = None) -> str:
    """Check one typed code for one address: "ok", or the key of the message to show. A code that is not
    good counts against the address whatever the reason, and nothing is looked up while it is locked."""
    why = locked(db, ip, t)
    if why:
        return why
    what = invites.state(db, code, t)
    if what != "ok":
        wrong(db, ip, t)
    return what


def open_pass(session, code: str) -> None:
    session["door"] = {"h": invites.code_digest(code), "t": int(time.time())}


def open_pass_hash(session, code_hash: str) -> None:
    """The same pass, for an invitation link (rhweb/invites.py: link_digest)."""
    session["door"] = {"h": code_hash, "t": int(time.time())}


def held(session) -> str | None:
    """The hash of the code this session came in with, while its pass lasts. Anything that is not a pass is none."""
    door = session.get("door")
    try:
        if not isinstance(door, dict) or not isinstance(door.get("h"), str) or time.time() - float(door.get("t") or 0) > PASS_S:
            return None
    except (TypeError, ValueError):
        return None
    return door["h"]
