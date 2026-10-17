"""Outgoing mail (rhweb/mail.py): addresses, budgets, Resend and SMTP. Nothing here reaches a mail server."""
from __future__ import annotations

import smtplib

import pytest

from rhweb import mail

KEY = "re_test_SECRETKEY123"
SITE = "http://testserver"
MAIL = {"mail_from": "Stemma <invites@stemma.example>", "mail_notify": "owner@example.org", "resend_api_key": KEY}


class Outbox:
    """Stands in for Resend: keeps what was posted, answers 200 (or `status`)."""

    def __init__(self):
        self.sent, self.status, self.error = [], 200, None

    def post(self, url, json=None, headers=None, timeout=None):
        if self.error:
            raise self.error
        assert url == mail.RESEND_URL and headers == {"Authorization": f"Bearer {KEY}"} and timeout
        if self.status < 300:
            self.sent.append(json)

        class Reply:
            status_code = self.status
            text = f"invalid key {KEY}"
        return Reply()

    def to(self, address):
        return [m for m in self.sent if m["to"] == [address]]


@pytest.fixture
def outbox(monkeypatch):
    box = Outbox()
    monkeypatch.setattr(mail.requests, "post", box.post)
    return box


def test_mail_limits_and_addresses(settings, outbox):
    for k, v in {**MAIL, "mail_daily": 3}.items():
        setattr(settings, k, v)
    m = mail.Mailer(settings)
    assert m.enabled
    for bad in ("", "no-at", "a@b", "a@b.co\nBcc: x@y.zz", "a b@c.de", "<a@b.co>", "a@b.co,c@d.ee"):
        assert not m.send(bad, "s", "t"), bad
    assert not m.send("a@b.co", "s", "t", reply_to="x@y.zz\r\nBcc: z@z.zz") and outbox.sent == []
    assert m.send("a@b.co", "one\r\nBcc: evil@example.org", "t") and outbox.sent[0]["subject"] == "one Bcc: evil@example.org"
    assert [m.send("a@b.co", "s", "t") for _ in range(4)] == [True, True, False, False]        # the site's three a day
    assert not m.send("c@d.ee", "s", "t")
    assert all(m.send("owner@example.org", "s", "t") for _ in range(3))                        # the owner's notes are counted apart,
    assert [m.send("a@b.co", "s", "t", invitation=True) for _ in range(4)] == [True] * 3 + [False]    # and so are invitations
    settings.mail_daily = 0
    m = mail.Mailer(settings)
    assert [m.send("a@b.co", "s", "t") for _ in range(6)] == [True] * 4 + [False] * 2          # one address: four a day, whoever asks
    settings.mail_from = "not an address"
    assert not mail.Mailer(settings).enabled
    settings.mail_from, settings.resend_api_key = MAIL["mail_from"], ""
    assert not mail.Mailer(settings).enabled


def test_smtp_is_the_other_way_out(settings, monkeypatch):
    seen = {}

    class Server:
        def __init__(self, host, port, timeout=None):
            seen.update(host=host, port=port, steps=[])

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context=None):
            seen["steps"].append("tls")

        def login(self, user, password):
            seen["steps"].append(("login", user, password))

        def send_message(self, m):
            seen["steps"].append("send")
            seen["message"] = m

    monkeypatch.setattr(smtplib, "SMTP", Server)
    for k, v in {"mail_from": "Stemma <invites@stemma.example>", "smtp_host": "smtp.example.org", "smtp_user": "u", "smtp_password": "p"}.items():
        setattr(settings, k, v)
    m = mail.Mailer(settings)
    assert m.enabled and m.send("ada@example.org", "Hello", "Body", reply_to="owner@example.org")
    assert seen["host"] == "smtp.example.org" and seen["port"] == 587 and seen["steps"] == ["tls", ("login", "u", "p"), "send"]   # encrypted before the password
    msg = seen["message"]
    assert (msg["From"], msg["To"], msg["Subject"], msg["Reply-To"]) == ("Stemma <invites@stemma.example>", "ada@example.org", "Hello", "owner@example.org")


def test_settings_come_from_the_environment(tmp_path):
    from rhweb.config import load_settings
    s = load_settings({"RH_DATA_DIR": str(tmp_path / "d"), "RH_MAIL_FROM": " Stemma <invites@stemma.pub> ", "RH_MAIL_NOTIFY": "o@example.org",
                       "RH_RESEND_API_KEY": KEY, "RH_SMTP_HOST": "smtp.example.org", "RH_SMTP_PORT": "465", "RH_SMTP_USER": "u",
                       "RH_SMTP_PASSWORD": "p", "RH_MAIL_DAILY": "7"})
    assert (s.mail_from, s.mail_notify, s.resend_api_key, s.smtp_host, s.smtp_port, s.smtp_user, s.smtp_password, s.mail_daily) == (
        "Stemma <invites@stemma.pub>", "o@example.org", KEY, "smtp.example.org", 465, "u", "p", 7)
    assert not mail.Mailer(load_settings({"RH_DATA_DIR": str(tmp_path / "e")})).enabled


def test_an_older_database_keeps_its_requests_and_gains_the_columns(tmp_path):
    import sqlite3

    from rhweb.db import DB
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE access_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, idea TEXT, login TEXT, ip TEXT, ts REAL NOT NULL)")
        c.execute("INSERT INTO access_requests(email, idea, ts) VALUES ('old@example.org', 'kept', strftime('%s', 'now'))")
    db = DB(path)
    assert db.one("SELECT email, idea, status, approve_hash, code_hash, invited_ts FROM access_requests") == {
        "email": "old@example.org", "idea": "kept", "status": None, "approve_hash": None, "code_hash": None, "invited_ts": None}
