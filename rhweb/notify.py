"""A mail when a queued study ends, so nobody has to keep the page open (rhweb/mail.py sends it).

Where the address comes from: the request for an invitation that the account redeemed (`access_requests`),
or for the owner (`RH_QUOTA_EXEMPT`), `RH_MAIL_NOTIFY`. An account with neither gets no mail; the study
page says the same thing whenever they come back. Nothing here raises: a study's end must not fail
because a mail did."""
from __future__ import annotations

import logging

from .db import DB

log = logging.getLogger("rhweb.notify")


def address_for(db: DB, settings, user: dict | None) -> str:
    login = str((user or {}).get("login") or "").lower()
    if not login:
        return ""
    try:
        row = db.one("SELECT email FROM access_requests WHERE lower(login)=? AND status='redeemed' ORDER BY id DESC LIMIT 1", (login,))
    except Exception:                           # a database from before the invitations: no such columns
        row = None
    if row and row.get("email"):
        return str(row["email"])
    if login in getattr(settings, "quota_exempt", set()):
        return str(getattr(settings, "mail_notify", "") or "")
    return ""


def message(settings, project: dict) -> tuple[str, str]:
    brand, title = settings.brand, " ".join(str(project.get("title") or "Your study").split())[:120]
    link = f"{settings.public_url}/p/{project['id']}" if getattr(settings, "public_url", "") else ""
    status = project.get("status")
    if status == "done":
        subject = f"{brand}: your study is finished"
        body = [f"\"{title}\" has finished and passed the platform's checks.", "The paper is ready to read and to publish."]
    elif status == "cancelled":
        subject = f"{brand}: your study was stopped"
        body = [f"\"{title}\" was stopped before it finished. Nothing more runs for it unless you start it again."]
    else:
        subject = f"{brand}: your study did not finish"
        body = [f"\"{title}\" ended without a paper that passes the checks.", "The study page says why, and it can be run again from there."]
    if link:
        body += ["", link]
    body += ["", f"You get this because you started the study on {brand}. Nobody reads replies to this address."]
    return subject, "\n".join(body) + "\n"


def study_ended(db: DB, settings, mailer, project_id: str) -> bool:
    """Tell the study's owner how it ended. True when a mail went out."""
    try:
        if mailer is None or not mailer.enabled:
            return False
        p = db.project(project_id)
        if not p or p["status"] not in ("done", "failed"):       # a run the person stopped themselves needs no mail
            return False
        user = db.one("SELECT * FROM users WHERE id=?", (p["user_id"],))
        to = address_for(db, settings, user)
        if not to:
            return False
        subject, text = message(settings, p)
        sent = bool(mailer.send(to, subject, text))
        if sent:
            db.event(project_id, "log", "A mail about this result was sent to the study's owner")
        return sent
    except Exception as e:
        log.warning("no mail for study %s: %s", project_id, type(e).__name__)
        return False
