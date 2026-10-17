"""Outgoing mail: the acknowledgement of a request for an invitation, the note to the owner and the
invitation itself. Each mail has a plain text and, beside it, the same words as HTML (rhweb/invites.py
builds both). Two ways out, chosen by what is configured: Resend's HTTP API
(`RH_RESEND_API_KEY`) or an SMTP account (`RH_SMTP_HOST`). With neither, or without `RH_MAIL_FROM`,
nothing is sent and the site works as before.

`send` never raises and never logs a key, a password or a server's reply: a visitor's request must
not fail because the mail did, and the log is read by more people than the settings are."""
from __future__ import annotations

import hashlib
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import parseaddr

import requests

from . import security
from .config import Settings

ADDRESS = re.compile(r"[^@\s\x00-\x1f\x7f<>,;\"]{1,64}@[^@\s.\x00-\x1f\x7f<>,;\"]{1,63}(\.[^@\s.\x00-\x1f\x7f<>,;\"]{1,63})+")
RESEND_URL = "https://api.resend.com/emails"
TIMEOUT = 15
PINS_A_DAY = 20               # sign-in PINs one address gets in 24 hours: the same as emailpin.SENDS_PER_DAY, which comes first
PER_ADDRESS_A_DAY = 4          # acknowledgements one address gets in 24 hours, whoever asks


def one_line(text, limit: int = 200) -> str:
    """A header value: one line of printable characters."""
    return "".join(ch for ch in " ".join(str(text or "").split()) if ch.isprintable())[:limit]


class Mailer:
    def __init__(self, s: Settings):
        self.sender = one_line(s.mail_from)
        self.owner = one_line(s.mail_notify)
        self.resend_key = s.resend_api_key
        self.smtp = (s.smtp_host, s.smtp_port, s.smtp_user, s.smtp_password)
        # Three counts of RH_MAIL_DAILY each, kept apart so that a flood of requests from strangers cannot use up
        # what the owner sends: acknowledgements (anyone can cause one), the owner's notes, and invitations (only
        # the owner causes one). In memory, like the site's other budgets: a restart starts them again.
        self.site = security.Budget(s.mail_daily, 86400)
        self.owner_budget = security.Budget(s.mail_daily, 86400)
        self.invitations = security.Budget(s.mail_daily, 86400)
        self.address = security.Budget(PER_ADDRESS_A_DAY, 86400)         # acknowledgements one address gets, whoever asks
        self.pins = security.Budget(s.mail_daily, 86400)                 # sign-in PINs (rhweb/emailpin.py), apart from the rest:
        self.pin_address = security.Budget(PINS_A_DAY, 86400)            # a flood of PINs cannot hold back an invitation

    @property
    def enabled(self) -> bool:
        return bool(ADDRESS.fullmatch(parseaddr(self.sender)[1]) and (self.resend_key or self.smtp[0]))

    def send(self, to: str, subject: str, text: str, html: str = "", reply_to: str = "", invitation: bool = False, pin: bool = False) -> bool:
        """True when the provider took the message. False (and one log line) for anything else.
        `invitation`: the owner decided to send this one; it is counted with the invitations only."""
        to, reply_to = (to or "").strip(), (reply_to or "").strip()
        if not self.enabled or not ADDRESS.fullmatch(to) or (reply_to and not ADDRESS.fullmatch(reply_to)):
            return False
        mine = to.lower() == self.owner.lower()
        key = hashlib.sha256(to.lower().encode()).hexdigest()            # the budgets keep no address
        if invitation:
            room, limit = self.invitations.allow("invitations"), "invitations"
        elif pin:
            room, limit = self.pin_address.allow(key) and self.pins.allow("pins"), "pins"
        elif mine:
            room, limit = self.owner_budget.allow("owner"), "owner"
        else:
            room, limit = self.address.allow(key) and self.site.allow("site"), "day"
        if not room:
            security.audit("mail_held", limit=limit)
            return False
        try:
            if self.resend_key:
                self._resend(to, one_line(subject), text, reply_to, html)
            else:
                self._smtp(to, one_line(subject), text, reply_to, html)
            # no address and no subject: what went out, and that the provider took it
            security.audit("mail_sent", via="resend" if self.resend_key else "smtp",
                           kind="invitation" if invitation else "pin" if pin else "owner" if mine else "site")
            return True
        except (Refused, requests.RequestException, smtplib.SMTPException, OSError, ValueError) as e:
            # the reason is the kind of error, never its text: a server's reply can quote the request
            security.audit("mail_failed", via="resend" if self.resend_key else "smtp", error=type(e).__name__,
                           status=getattr(e, "status", ""))
            return False

    def _resend(self, to: str, subject: str, text: str, reply_to: str, html: str = "") -> None:
        body = {"from": self.sender, "to": [to], "subject": subject, "text": text}
        if html:
            body["html"] = html                 # the plain text stays: a mail program that shows no HTML shows that
        if reply_to:
            body["reply_to"] = reply_to
        r = requests.post(RESEND_URL, json=body, headers={"Authorization": f"Bearer {self.resend_key}"}, timeout=TIMEOUT)
        if r.status_code >= 300:
            raise Refused(r.status_code)

    def _smtp(self, to: str, subject: str, text: str, reply_to: str, html: str = "") -> None:
        host, port, user, password = self.smtp
        m = EmailMessage()                      # refuses a line break in a header by itself
        m["From"], m["To"], m["Subject"] = self.sender, to, subject
        if reply_to:
            m["Reply-To"] = reply_to
        m.set_content(text)
        if html:
            m.add_alternative(html, subtype="html")
        ctx = ssl.create_default_context()
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=TIMEOUT)
        with server:
            if port != 465:
                server.starttls(context=ctx)    # no mail and no password over a connection that is not encrypted
            if user:
                server.login(user, password)
            server.send_message(m)


class Refused(Exception):
    def __init__(self, status: int):
        super().__init__("the mail provider refused the message")
        self.status = status
