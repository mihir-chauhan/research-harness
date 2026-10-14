"""Invitations. A visitor asks on /access; the owner gets a note about it; an invitation goes out
(every evening by itself, rhweb/invitejob.py, or when the owner sends one) with a link that is the
visitor's alone; opening it and signing in with GitHub makes the account, which may start studies
from then on (table `invited_users`, read by `can_run` next to RH_ALLOWED_USERS). A code the owner
hands out (XXX-XXX) does the same, typed at the log-in page.

Neither the approval link's token nor the code is stored: the database holds their SHA-256, so a
copy of it invites nobody. Both are used once; the code also runs out after INVITE_DAYS."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

from .db import DB

INVITE_DAYS = 30
APPROVE_DAYS = 30                                  # an approval link works this long after the request it is for
SENDING_S = 120                                    # an approval that began this long ago and never finished is over
LETTERS = "abcdefghjkmnpqrstuvwxyz"                # no i, l, o: the code is typed from a mail, on a phone
ALPHABET = LETTERS + "23456789"                    # what the earlier, longer codes were drawn from
GROUPS, GROUP = 2, 3                               # XXX-XXX, six letters: about 27 bits, so guesses are counted at the door
OLD_GROUPS, OLD_GROUP = 3, 4                       # xxxx-xxxx-xxxx: codes mailed before the short form keep working


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


_pepper = b""


def configure(secret: str) -> None:
    """The server's own key for the hashes of short codes. Six letters can be tried out against a plain
    SHA-256 in seconds, so a copy of the database (a backup) would give the unused codes away; keyed with a
    secret that is not in the database, it does not."""
    global _pepper
    _pepper = hashlib.sha256(("invitation codes " + (secret or "")).encode()).digest() if secret else b""


def code_digest(code: str) -> str:
    """What is stored for a code: keyed for the short form, the plain SHA-256 the earlier long codes were stored with."""
    code = normal(code)
    if _pepper and len(code) == GROUPS * GROUP + GROUPS - 1:
        return hmac.new(_pepper, code.encode(), hashlib.sha256).hexdigest()
    return digest(code)


def new_code() -> str:
    return "-".join("".join(secrets.choice(LETTERS) for _ in range(GROUP)) for _ in range(GROUPS))


def shown(code: str) -> str:
    """The code as a person reads it: capitals."""
    return normal(code).upper()


def normal(code: str) -> str:
    """The code as it was issued, however it was typed or pasted: case, spaces and dashes do not matter.
    Six characters are a short code (XXX-XXX), anything longer one of the earlier twelve-character ones."""
    raw = "".join(ch for ch in str(code or "").lower() if ch in ALPHABET)[:OLD_GROUPS * OLD_GROUP]
    size = GROUP if len(raw) <= GROUPS * GROUP else OLD_GROUP
    return "-".join(raw[i:i + size] for i in range(0, len(raw), size))


def well_formed(code: str) -> bool:
    """True for a string that has the shape of a code that could have been issued."""
    raw = normal(code).replace("-", "")
    return (len(raw) == GROUPS * GROUP and all(ch in LETTERS for ch in raw)) or len(raw) == OLD_GROUPS * OLD_GROUP


def state(db: DB, code: str, t: float | None = None) -> str:
    """What a typed code is worth right now: "ok" (issued, unused, in time), "used", "expired" or "wrong".
    Nothing is changed: the code is spent only when an account takes it (`redeem`)."""
    t = time.time() if t is None else t
    if not well_formed(code):
        return "wrong"
    row = db.one("SELECT status, invited_ts FROM access_requests WHERE code_hash=?", (code_digest(code),))
    if not row:
        return "wrong"
    if row["status"] == "redeemed":
        return "used"
    if row["status"] != "invited":
        return "wrong"
    return "ok" if (row["invited_ts"] or 0) > t - INVITE_DAYS * 86400 else "expired"


# ---- the link in an invitation mail: a long random token, the address's alone, spent by the account it makes
def new_link() -> str:
    return secrets.token_urlsafe(24)               # 192 bits: not something to guess


def link_digest(token: str) -> str:
    """What is stored for an invitation link, in the column the codes use: a copy of the database opens no link."""
    return digest("invitation link " + str(token or ""))


def issue_link(db: DB, email: str, token: str, t: float | None = None) -> None:
    """Record that the link with `token` was sent to `email`. An approval link for the request is spent."""
    db.run("UPDATE access_requests SET status='invited', code_hash=?, invited_ts=?, approve_hash=NULL WHERE email=?",
           (link_digest(token), time.time() if t is None else t, email))


def link_state(db: DB, token: str, t: float | None = None) -> str:
    """What an opened link is worth right now: "ok", "used", "expired" or "wrong". Nothing is changed."""
    t = time.time() if t is None else t
    if not token or not (20 <= len(token) <= 80):
        return "wrong"
    row = db.one("SELECT status, invited_ts FROM access_requests WHERE code_hash=?", (link_digest(token),))
    if not row:
        return "wrong"
    if row["status"] == "redeemed":
        return "used"
    if row["status"] != "invited":
        return "wrong"
    return "ok" if (row["invited_ts"] or 0) > t - INVITE_DAYS * 86400 else "expired"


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
           (code_digest(code), time.time() if t is None else t, email))


def redeem(db: DB, code: str, login: str, t: float | None = None) -> bool:
    """`login` uses an invitation code. True once, for a code that was issued and has not run out. The
    code's hash stays on the row (a hash of a spent code invites nobody), so that typing it again can be
    answered with "already used"."""
    code, t = normal(code), time.time() if t is None else t
    if not well_formed(code) or not login:
        return False
    return redeem_hash(db, code_digest(code), login, t)


def redeem_hash(db: DB, code_hash: str, login: str, t: float | None = None) -> bool:
    """`redeem` for a code known by its SHA-256 (what the sign-in page keeps while GitHub is asked)."""
    t = time.time() if t is None else t
    if not code_hash or not login:
        return False
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            done = c.execute("UPDATE access_requests SET status='redeemed', login=?, redeemed_ts=? "
                             "WHERE code_hash=? AND status='invited' AND invited_ts > ?", (login, t, code_hash, t - INVITE_DAYS * 86400)).rowcount == 1
            if done:
                c.execute("INSERT OR IGNORE INTO invited_users(login, ts) VALUES (?,?)", (login.lower(), t))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
    return done


def handout(db: DB, label: str, t: float | None = None) -> str:
    """A code that was not asked for on the site: the owner makes one to pass on in person. It is stored like
    an invitation, under a made-up address that no mail is ever sent to, with `label` as its note."""
    code, t = new_code(), time.time() if t is None else t
    db.run("INSERT INTO access_requests(email, idea, ts, status, code_hash, invited_ts) VALUES (?,?,?,?,?,?)",
           (f"handout-{secrets.token_hex(6)}@codes.invalid", plain(label, 200), t, "invited", code_digest(code), t))
    return code


def is_invited(db: DB, login: str) -> bool:
    return bool(login) and db.one("SELECT 1 AS x FROM invited_users WHERE login=?", (login.lower(),)) is not None


# ---------------------------------------------------------------------- the mails: plain text, and the same words as HTML
def plain(text, limit: int) -> str:
    """What a stranger typed, on its way into a mail: printable characters, line breaks kept, cut."""
    return "".join(ch for ch in str(text or "") if ch.isprintable() or ch == "\n")[:limit].strip()


INK, PAPER, CARD, MUTED, RULE, RED = "#141414", "#f4f2ec", "#ffffff", "#6b6b6b", "#e2dfd6", "#c2331b"
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
SERIF = "Georgia,'Times New Roman',serif"


def esc(text) -> str:
    import html
    return html.escape(str(text or ""), quote=True)


def para(text: str) -> str:
    """One paragraph of body text. `text` is already HTML (written here, or escaped by the caller)."""
    return f'<p style="margin:0 0 16px;font:400 16px/1.55 {FONT};color:{INK};" class="ink">{text}</p>'


def button(label: str, url: str) -> str:
    """The one thing to press: a table cell with its own background, which every mail program draws."""
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:8px 0 20px;"><tr>'
            f'<td align="center" bgcolor="{INK}" class="btn" style="border-radius:999px;background:{INK};">'
            f'<a href="{esc(url)}" target="_blank" style="display:inline-block;padding:15px 30px;font:700 16px/1 {FONT};color:#ffffff;text-decoration:none;border-radius:999px;">'
            f'{esc(label)}</a></td></tr></table>')


def box(label: str, rows: list[tuple[str, str]]) -> str:
    """A framed block with a small label over it: what somebody else typed, a code, a list."""
    inner = "".join(f'<p style="margin:0 0 4px;font:700 11px/1.3 {FONT};letter-spacing:0.08em;text-transform:uppercase;color:{MUTED};" class="muted">{esc(k)}</p>'
                    f'<p style="margin:0 0 14px;font:400 15px/1.5 {FONT};color:{INK};white-space:pre-wrap;word-break:break-word;" class="ink">{v}</p>' for k, v in rows)
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:4px 0 20px;"><tr>'
            f'<td class="box" style="border:1px solid {RULE};border-left:3px solid {RED};border-radius:10px;padding:16px 18px 4px;background:{PAPER};">'
            f'<p style="margin:0 0 12px;font:400 13px/1.4 {FONT};color:{MUTED};" class="muted">{esc(label)}</p>{inner}</td></tr></table>')


def small(text: str) -> str:
    return f'<p style="margin:0 0 10px;font:400 13px/1.5 {FONT};color:{MUTED};" class="muted">{text}</p>'


def layout(brand: str, heading: str, body: str, preview: str = "", footer: str = "") -> str:
    """One mail: the wordmark, a heading, the body and a footer, in a table that mail programs lay out alike,
    with every style on its element. The few rules in <style> are for a dark screen, where a program reads them."""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">'
        f'<title>{esc(heading)}</title><style>'
        '@media (prefers-color-scheme: dark){'
        '.bg{background:#101010 !important}.card{background:#1b1b1b !important;border-color:#2e2e2e !important}'
        '.ink{color:#efefef !important}.muted{color:#a8a8a8 !important}.box{background:#141414 !important;border-color:#2e2e2e !important;border-left-color:#f2836d !important}'
        '.btn{background:#f1efe9 !important}.btn a{color:#141414 !important}.dot{color:#f2836d !important}.rule{border-color:#2e2e2e !important}}'
        '</style></head>'
        f'<body class="bg" style="margin:0;padding:0;background:{PAPER};-webkit-text-size-adjust:100%;">'
        f'<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{esc(preview)}</div>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" class="bg" bgcolor="{PAPER}" style="background:{PAPER};"><tr><td align="center" style="padding:28px 14px 36px;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:540px;">'
        f'<tr><td style="padding:0 6px 16px;font:400 30px/1 {SERIF};color:{INK};letter-spacing:0.01em;" class="ink">{esc(brand)}<span class="dot" style="color:{RED};">.</span></td></tr>'
        f'<tr><td class="card" bgcolor="{CARD}" style="background:{CARD};border:1px solid {RULE};border-radius:16px;padding:30px 28px 14px;">'
        f'<h1 style="margin:0 0 16px;font:400 27px/1.2 {SERIF};color:{INK};" class="ink">{esc(heading)}</h1>{body}</td></tr>'
        f'<tr><td style="padding:16px 8px 0;">{footer}</td></tr>'
        '</table></td></tr></table></body></html>')


def site_footer(brand: str, base: str, why: str) -> str:
    where = f'<a href="{esc(base)}" style="color:{MUTED};" class="muted">{esc(base.split("//")[-1])}</a>' if base else esc(brand)
    return small(f"{esc(why)}") + small(f"{esc(brand)}: research run by agents, published with its code and its reviews. {where}")


def acknowledgement(brand: str, base: str = "") -> tuple[str, str, str]:
    subject = f"Your request for an invitation to {brand}"
    text = (f"Thank you for asking for an invitation to {brand}.\n\n"
            "Your request is saved. Running a study uses real compute, so places are given out a few at a time. "
            "When there is one for you, an invitation comes to this address.\n\n"
            "If you did not ask for this, ignore this message: nothing else is sent.\n\n"
            f"{brand}\n")
    body = (para(f"Thank you for asking for an invitation to {esc(brand)}. Your request is saved.")
            + para("Running a study uses real compute, so places are given out a few at a time. When there is one for you, an invitation comes to this address.")
            + (button("Read the library", base + "/library") + small("Every paper, its code and its reviews are open to read while you wait.") if base else ""))
    return subject, text, layout(brand, "You are on the list", body, "Your request is saved. An invitation comes to this address.",
                                 site_footer(brand, base, "If you did not ask for this, ignore this message: nothing else is sent."))


def notification(brand: str, email: str, idea: str, link: str, when: str = "") -> tuple[str, str, str]:
    """The owner's note about a request. With `when` (the next automatic invitations) it is for information only
    and the link is a way to invite sooner; without, the link is how the invitation gets sent."""
    email, idea = plain(email, 254), plain(idea, 1200)
    if when:
        lead = f"Nothing to do: they are invited automatically {when}."
        how = f"{lead}\n\n" + (f"To invite them sooner (one more tap on the page confirms; the link works for {APPROVE_DAYS} days):\n{link}\n" if link else "")
        label = "Invite now"
    else:
        lead = "Approve it and the invitation is sent."
        how = (f"Approve it (one more tap on the page confirms, then the invitation is sent; the link works for {APPROVE_DAYS} days):\n{link}\n" if link else
               f"To send the invitation, run on the server:\n  rhweb invite {email}\n")
        label = "Approve"
    subject = f"{brand}: invitation request from {plain(email, 100)}"
    text = (f"Someone asked for an invitation to {brand}.\n\n"
            f"{how}\n"
            "Do not forward this message or reply to it with its text: whoever has the link above can send the\n"
            "invitation. To write to the visitor, start a new message to their address.\n\n"
            "Everything below this line was typed by the visitor; a link in it is theirs, not the site's.\n"
            "----\n"
            f"Address: {email}\n"
            f"Idea: {idea or '(none given)'}\n")
    body = (para(f"Someone asked for an invitation to {esc(brand)}. {esc(lead)}")
            + (button(label, link) if link else para(f"To send the invitation, run on the server: <code>rhweb invite {esc(email)}</code>"))
            + box("Typed by the visitor. A link in it is theirs, not the site's.", [("Address", esc(email)), ("Idea", esc(idea) or "(none given)")])
            + small(f"Do not forward this message or reply to it with its text: whoever has the button above can send the invitation. "
                    f"It asks once more before sending and works for {APPROVE_DAYS} days. To write to the visitor, start a new message to their address."))
    return subject, text, layout(brand, "New invitation request", body, f"{email} asked for an invitation.", small(f"{esc(brand)} sends you this because you own the site."))


def invitation(brand: str, code: str, base: str) -> tuple[str, str, str]:
    """The invitation with a code to type (the owner's own sends from the terminal)."""
    where = f"{base}/login" if base else "the site's log-in page"
    subject = f"Your invitation to {brand}"
    text = (f"There is a place for you on {brand}.\n\n"
            f"Your access code: {shown(code)}\n\n"
            f"1. Open {where}\n"
            "2. Enter the code\n"
            "3. Log in with GitHub\n\n"
            f"The code works once and for {INVITE_DAYS} days. After that your account can start studies.\n\n"
            f"{brand}\n")
    body = (para(f"There is a place for you on {esc(brand)}.")
            + box("Your access code", [("Code", f'<span style="font:700 26px/1.2 Menlo,Consolas,monospace;letter-spacing:0.14em;">{esc(shown(code))}</span>')])
            + (button("Enter your code", base + "/login") if base else "")
            + para("Enter the code, then log in with GitHub. After that your account can start studies.")
            + small(f"The code works once and for {INVITE_DAYS} days."))
    return subject, text, layout(brand, "Your invitation", body, "Your access code is inside.",
                                 site_footer(brand, base, "You get this because this address asked for an invitation."))


def invitation_link(brand: str, link: str, base: str = "") -> tuple[str, str, str]:
    """The invitation: one button that is this address's alone."""
    subject = f"You're in: your invitation to {brand}"
    text = (f"You have been chosen for {brand}.\n\n"
            f"{brand} is invitation-only. Every study runs real experiments on real compute, so only a small number of places open at a time. "
            "One of them is yours.\n\n"
            f"Start Researching:\n{link}\n\n"
            "Open the link, log in with GitHub, and type the question you want answered. Agents run the experiments and write the paper; you publish it.\n\n"
            f"The link is yours alone. It works once, for {INVITE_DAYS} days.\n\n"
            f"{brand}\n")
    body = (para(f"{esc(brand)} is invitation-only. Every study runs real experiments on real compute, so only a small number of places open at a time. <b>One of them is yours.</b>")
            + button("Start Researching", link)
            + para("Log in with GitHub and type the question you want answered. Agents run the experiments and write the paper. You publish it.")
            + small(f"This link is yours alone. It works once, for {INVITE_DAYS} days. If the button does not open, copy this address into your browser:")
            + small(f'<a href="{esc(link)}" style="color:{MUTED};word-break:break-all;" class="muted">{esc(link)}</a>'))
    return subject, text, layout(brand, "You have been chosen", body, "Your place is open. Start researching.",
                                 site_footer(brand, base, "You get this because this address asked for an invitation."))


def summary(brand: str, day: str, sent: list[str], failed: list[str], left: int) -> tuple[str, str, str]:
    """The owner's note after the evening's invitations: how many went out, and to whom."""
    n = len(sent)
    subject = f"{brand}: {n} invitation{'s' if n != 1 else ''} sent today" + (f", {len(failed)} not sent" if failed else "")
    lines = "\n".join(f"  {plain(a, 254)}" for a in sent) or "  (none)"
    text = (f"Invitations for {day}: {n} sent" + (f", {len(failed)} not sent" if failed else "") + ".\n\n"
            f"Sent to:\n{lines}\n"
            + ("\nNot sent (they stay on the list and are tried again):\n" + "\n".join(f"  {plain(a, 254)}" for a in failed) + "\n" if failed else "")
            + f"\nStill waiting: {left}.\n\n{brand}\n")
    body = (para(f"All of today's invitations have gone out: <b>{n}</b> sent" + (f", {len(failed)} not sent" if failed else "") + f". Still waiting: {left}.")
            + box("Sent to", [("Addresses", "<br>".join(esc(plain(a, 254)) for a in sent) or "(none)")])
            + (box("Not sent. They stay on the list and are tried again.", [("Addresses", "<br>".join(esc(plain(a, 254)) for a in failed))]) if failed else ""))
    return subject, text, layout(brand, f"Invitations for {day}", body, f"{n} sent.", small(f"{esc(brand)} sends you this after each evening's invitations."))
