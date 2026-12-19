"""Signing in with an email address and a one-time PIN, the third way in after GitHub and Google (docs/GITHUB.md,
"Accounts without GitHub").

A six-digit PIN is mailed to the address; typing it back proves the address. Only a keyed hash of the PIN is kept,
it works for ten minutes, five wrong tries kill it, a new one can be asked for once a minute (and a few times an hour),
and a new one replaces the old. Any address may be used (sign-up is open, rhweb/app.py); an existing account signs in with its own.

The account is the address (lower case) in `users.ext_id` with `users.provider = 'email'`. Its login is the part before
"@" plus "--e" (GitHub allows no "--" in a login, so it can never be a GitHub account's)."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time

from . import mail
from .db import DB

SCHEMA = """
CREATE TABLE IF NOT EXISTS email_pins (            -- the one PIN an address has right now (a keyed hash, never the PIN)
  email_hash TEXT PRIMARY KEY, pin_hash TEXT NOT NULL, sent REAL NOT NULL, expires REAL NOT NULL,
  tries INTEGER NOT NULL DEFAULT 0, sends TEXT NOT NULL DEFAULT ''
);
"""
VALID_S = 600                          # a PIN works for ten minutes
RESEND_S = 60                          # and a new one can be asked for after a minute
SENDS_PER_HOUR = 5                     # PINs one address gets in an hour, however many browsers ask
SENDS_PER_DAY = 20                     # and in a day (mail.PINS_A_DAY is the same: this limit is always met first)
TRIES = 5                              # wrong PINs before the PIN is dead (a new one must be sent)
SUFFIX = "--e"
ADDRESS = mail.ADDRESS                 # an address the mailer will send to (less <>,;")


def ensure(db: DB) -> None:
    with db.conn() as c:
        c.executescript(SCHEMA)


def normal(email: str) -> str:
    """The address as it is kept and compared: trimmed and lower case; "" when it is not one."""
    e = str(email or "").strip().lower()
    return e if len(e) <= 254 and ADDRESS.fullmatch(e) else ""


GMAIL = ("gmail.com", "googlemail.com")


def mailbox(email: str) -> str:
    """The mailbox an address delivers to, for telling one person's addresses apart from another's: the "+tag" taken
    off (every large provider delivers ada+x@ to ada@), and at Gmail the dots too and googlemail.com read as gmail.com
    (Gmail ignores them). Elsewhere dots are kept: a.da@ and ada@ may be two people. "" when it is not an address."""
    e = normal(email)
    if not e:
        return ""
    local, _, host = e.rpartition("@")
    local = local.split("+", 1)[0] or local
    if host in GMAIL:
        local, host = local.replace(".", "") or local, GMAIL[0]
    return f"{local}@{host}"


def _h(key: str, *parts: str) -> str:
    return hmac.new(("email pin " + str(key)).encode(), "\x00".join(parts).encode(), hashlib.sha256).hexdigest()


def issue(db: DB, key: str, email: str, t: float | None = None) -> tuple[str | None, int]:
    """A new PIN for `email`: (pin, 0), or (None, seconds to wait) while the last one is less than a minute old or the
    hour's or the day's PINs are used up. The new PIN replaces the old one and has five tries of its own. Every address
    asked for is counted alike, whether or not its PIN is mailed (rhweb/app.py: the answers tell nobody who has an account)."""
    t, eh = time.time() if t is None else t, _h(key, "address", email)
    pin = f"{secrets.randbelow(10 ** 6):06d}"
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            row = c.execute("SELECT sent, sends FROM email_pins WHERE email_hash=?", (eh,)).fetchone()
            day = [float(x) for x in (row["sends"].split(",") if row and row["sends"] else []) if float(x) > t - 86400]
            hour = [x for x in day if x > t - 3600]
            wait = 0
            if row and t - row["sent"] < RESEND_S:
                wait = int(RESEND_S - (t - row["sent"])) + 1
            elif len(hour) >= SENDS_PER_HOUR:
                wait = int(min(hour) + 3600 - t) + 1
            elif len(day) >= SENDS_PER_DAY:
                wait = int(min(day) + 86400 - t) + 1
            if wait:
                c.execute("COMMIT")
                return None, wait
            sends = ",".join(f"{x:.0f}" for x in day + [t])
            c.execute("INSERT INTO email_pins(email_hash, pin_hash, sent, expires, tries, sends) VALUES (?,?,?,?,0,?) "
                      "ON CONFLICT(email_hash) DO UPDATE SET pin_hash=excluded.pin_hash, sent=excluded.sent, expires=excluded.expires, "
                      "tries=0, sends=excluded.sends", (eh, _h(key, "pin", email, pin), t, t + VALID_S, sends))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
    return pin, 0


def withdraw(db: DB, key: str, email: str) -> None:
    """The PIN just issued for `email` was not mailed: it is killed and its send is not counted, so the person can ask
    again at once instead of waiting out a minute for a mail that never came."""
    eh = _h(key, "address", email)
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            row = c.execute("SELECT sends FROM email_pins WHERE email_hash=?", (eh,)).fetchone()
            if row:
                sends = (row["sends"] or "").split(",")[:-1]
                c.execute("UPDATE email_pins SET pin_hash='', sent=0, expires=0, sends=? WHERE email_hash=?", (",".join(x for x in sends if x), eh))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise


def check(db: DB, key: str, email: str, pin: str, t: float | None = None) -> str:
    """"ok" (and the PIN is spent), "wrong", "expired" (or never sent) or "dead" (five wrong tries: send a new one)."""
    t, eh = time.time() if t is None else t, _h(key, "address", email)
    pin = re.sub(r"\D", "", str(pin or ""))[:6]
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            row = c.execute("SELECT pin_hash, expires, tries FROM email_pins WHERE email_hash=?", (eh,)).fetchone()
            if not row or row["pin_hash"] == "" or row["expires"] < t:
                out = "expired"
            elif row["tries"] >= TRIES:
                out = "dead"
            elif len(pin) == 6 and hmac.compare_digest(row["pin_hash"], _h(key, "pin", email, pin)):
                # spent: the next sign-in need not wait the minute, and the hour's send times stay
                c.execute("UPDATE email_pins SET pin_hash='', tries=0, sent=0 WHERE email_hash=?", (eh,))
                out = "ok"
            else:
                c.execute("UPDATE email_pins SET tries=tries+1 WHERE email_hash=?", (eh,))
                out = "dead" if row["tries"] + 1 >= TRIES else "wrong"
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
    return out


def email_login(email: str, taken) -> str:
    """The login a new email account gets: the name before "@" in the letters a GitHub login allows, then "--e"
    (and a number when taken). `taken(login)` says whether a login is in use."""
    local = re.sub(r"[^a-z0-9]+", "-", email.split("@")[0].lower()).strip("-")
    local = re.sub(r"-{2,}", "-", local)[:30].strip("-") or "user"
    for i in range(1, 1000):
        cand = f"{local}{SUFFIX}{'' if i == 1 else i}"
        if not taken(cand):
            return cand
    return f"{local[:20]}{SUFFIX}{secrets.token_hex(4)}"


def masked(email: str) -> str:
    """The address as the page shows it back while the PIN is on its way: enough to recognise, not to copy."""
    name, _, host = email.partition("@")
    return (name[:2] + "•" * max(1, min(6, len(name) - 2)) if len(name) > 2 else name[:1] + "•") + "@" + host


def mail(brand: str, pin: str, base: str = "") -> tuple[str, str, str]:
    """The PIN mail: the six digits big, and what to do if it was not asked for."""
    from . import invites
    shown = f"{pin[:3]} {pin[3:]}"
    subject = f"{shown} is your {brand} sign-in PIN"
    text = (f"Your {brand} sign-in PIN: {shown}\n\n"
            f"Type it on the page that asked for it. It works once, for {VALID_S // 60} minutes.\n\n"
            "If you did not try to sign in, ignore this mail: without the PIN nobody can.\n\n"
            f"{brand}\n")
    body = (invites.para("Type this PIN on the page that asked for it.")
            + invites.box("Your sign-in PIN", [("PIN", f'<span style="font:700 30px/1.2 Menlo,Consolas,monospace;letter-spacing:0.18em;">{invites.esc(shown)}</span>')])
            + invites.small(f"It works once, for {VALID_S // 60} minutes. If you did not try to sign in, ignore this mail: without the PIN nobody can."))
    return subject, text, invites.layout(brand, "Your sign-in PIN", body, f"Your PIN is {shown}.",
                                         invites.site_footer(brand, base, "You get this because someone asked to sign in to this site with this address."))
