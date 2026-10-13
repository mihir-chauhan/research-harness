"""Invitations. A visitor asks on /access; the owner gets a note with a link that approves the
request; approving sends the visitor a code; the visitor signs in with GitHub and enters the code
on /invite, and that account may start studies from then on (table `invited_users`, read by
`can_run` next to RH_ALLOWED_USERS).

Neither the approval link's token nor the code is stored: the database holds their SHA-256, so a
copy of it invites nobody. Both are used once; the code also runs out after INVITE_DAYS."""
from __future__ import annotations

import hashlib
import secrets
import time

from .db import DB

INVITE_DAYS = 30
APPROVE_DAYS = 30                                  # an approval link works this long after the request it is for
SENDING_S = 120                                    # an approval that began this long ago and never finished is over
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"       # no 0/o, 1/i/l: the code is typed from a mail
GROUPS, GROUP = 3, 4                               # xxxx-xxxx-xxxx: about 59 bits


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_code() -> str:
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(GROUP)) for _ in range(GROUPS))


def normal(code: str) -> str:
    """The code as it was issued, however it was typed or pasted: case, spaces and dashes do not matter."""
    raw = "".join(ch for ch in str(code or "").lower() if ch in ALPHABET)[:GROUPS * GROUP]
    return "-".join(raw[i:i + GROUP] for i in range(0, len(raw), GROUP))


def new_token(db: DB, email: str) -> str:
    """A fresh approval token for a request that is still waiting (the one in an earlier note stops working)."""
    token = secrets.token_urlsafe(32)
    db.run("UPDATE access_requests SET approve_hash=? WHERE email=? AND COALESCE(status, 'pending')='pending'", (digest(token), email))
    return token


# A request is waiting while nothing was sent for it: never approved, or an approval began (status 'sending',
# invited_ts = when) and the server stopped before it finished.
WAITING = "(COALESCE(status, 'pending')='pending' OR (status='sending' AND invited_ts < ?))"


def waiting(db: DB, token: str, t: float | None = None) -> dict | None:
    """The request an approval link belongs to, while it is still waiting and the link has not run out."""
    if not token or len(token) > 200:
        return None
    t = time.time() if t is None else t
    return db.one(f"SELECT * FROM access_requests WHERE approve_hash=? AND ts > ? AND {WAITING}",
                  (digest(token), t - APPROVE_DAYS * 86400, t - SENDING_S))


def claim(db: DB, email: str, t: float | None = None) -> bool:
    """Take a waiting request for sending its invitation. False when someone else just did (a second click)."""
    t = time.time() if t is None else t
    return db.changed(f"UPDATE access_requests SET status='sending', invited_ts=? WHERE email=? AND {WAITING}", (t, email, t - SENDING_S)) == 1


def release(db: DB, email: str) -> None:
    """The mail did not go out: the request waits again, and its approval link still works."""
    db.run("UPDATE access_requests SET status='pending', invited_ts=NULL WHERE email=? AND status='sending'", (email,))


def issue(db: DB, email: str, code: str, t: float | None = None) -> None:
    """Record that `code` was sent to `email`. The approval link is spent."""
    db.run("UPDATE access_requests SET status='invited', code_hash=?, invited_ts=?, approve_hash=NULL WHERE email=?",
           (digest(normal(code)), time.time() if t is None else t, email))


def redeem(db: DB, code: str, login: str, t: float | None = None) -> bool:
    """`login` uses an invitation code. True once, for a code that was issued and has not run out."""
    code, t = normal(code), time.time() if t is None else t
    if len(code) != GROUPS * GROUP + GROUPS - 1 or not login:
        return False
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            done = c.execute("UPDATE access_requests SET status='redeemed', code_hash=NULL, login=? "
                             "WHERE code_hash=? AND status='invited' AND invited_ts > ?", (login, digest(code), t - INVITE_DAYS * 86400)).rowcount == 1
            if done:
                c.execute("INSERT OR IGNORE INTO invited_users(login, ts) VALUES (?,?)", (login.lower(), t))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
    return done


def is_invited(db: DB, login: str) -> bool:
    return bool(login) and db.one("SELECT 1 AS x FROM invited_users WHERE login=?", (login.lower(),)) is not None


# ---------------------------------------------------------------------- the three mails (plain text)
def plain(text, limit: int) -> str:
    """What a stranger typed, on its way into a mail: printable characters, line breaks kept, cut."""
    return "".join(ch for ch in str(text or "") if ch.isprintable() or ch == "\n")[:limit].strip()


def acknowledgement(brand: str) -> tuple[str, str]:
    return (f"Your request for an invitation to {brand}",
            (f"Thank you for asking for an invitation to {brand}.\n\n"
             "Your request is saved. Running a study uses real compute, so places are given out a few at a time. "
             "When there is one for you, an invitation code comes to this address.\n\n"
             "If you did not ask for this, ignore this message: nothing else is sent.\n\n"
             f"{brand}\n"))


def notification(brand: str, email: str, idea: str, link: str) -> tuple[str, str]:
    how = (f"Approve it (one more tap on the page confirms, then the code is sent; the link works for {APPROVE_DAYS} days):\n{link}\n" if link else
           f"To send the invitation code, run on the server:\n  rhweb invite {plain(email, 254)}\n")
    return (f"{brand}: invitation request from {plain(email, 100)}",
            (f"Someone asked for an invitation to {brand}.\n\n"
             f"{how}\n"
             "Do not forward this message or reply to it with its text: whoever has the link above can send the\n"
             "invitation. To write to the visitor, start a new message to their address.\n\n"
             "Everything below this line was typed by the visitor; a link in it is theirs, not the site's.\n"
             "----\n"
             f"Address: {plain(email, 254)}\n"
             f"Idea: {plain(idea, 1200) or '(none given)'}\n"))


def invitation(brand: str, code: str, base: str) -> tuple[str, str]:
    where = f"{base}/invite" if base else "the site's /invite page"
    return (f"Your invitation to {brand}",
            (f"There is a place for you on {brand}.\n\n"
             f"Your invitation code: {code}\n\n"
             f"1. Open {where}\n"
             "2. Log in with GitHub\n"
             "3. Enter the code\n\n"
             f"The code works once and for {INVITE_DAYS} days. After that your account can start studies.\n\n"
             f"{brand}\n"))
