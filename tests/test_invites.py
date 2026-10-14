"""The invitation flow with mail: a request is acknowledged and the owner is told; the owner's link
sends a code; the code lets one GitHub account start studies. Nothing here reaches a mail server."""
from __future__ import annotations

import re
import smtplib

import pytest

from rhweb import github, invites, mail
from rhweb.cli import main as cli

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


@pytest.fixture
def github_login(monkeypatch):
    monkeypatch.setattr(github, "oauth_exchange", lambda cid, secret, code, redirect: f"tok-{code}")
    monkeypatch.setattr(github.GitHub, "user", lambda self: {"login": self.token.removeprefix("tok-"), "name": "", "avatar_url": ""})

    def go(client, login):
        state = client.get("/auth/github", follow_redirects=False).headers["location"].split("state=")[1].split("&")[0]
        return client.get(f"/auth/github/callback?code={login}&state={state}", follow_redirects=False)
    return go


def known(db, login):
    """An account from before the access code was asked for at the door: it signs in as it always did."""
    db.run("INSERT INTO users(login, auth, created) VALUES (?,?,?)", (login, "github", "2026-10-01T00:00:00Z"))


def invite_only(make_client, **more):
    return make_client(allowed_users={"mihir-chauhan"}, github_client_id="id", github_client_secret="secret", **{**MAIL, **more})


def ask(c, email="ada@example.org", idea="Does a curriculum help a small transformer?"):
    return c.post("/access", data={"email": email, "idea": idea}, follow_redirects=False)


def approval_token(outbox):
    return re.search(r"/access/approve\?t=([\w-]+)", outbox.to("owner@example.org")[-1]["text"]).group(1)


def test_a_request_is_acknowledged_and_the_owner_gets_an_approval_link(make_client, outbox):
    c = invite_only(make_client, public_url=SITE)
    assert ask(c, "Ada@Example.org").headers["location"] == "/access?sent=1"
    assert "we will email you if you have been accepted at your email listed." in c.get("/access?sent=1").text
    (ack,), (note,) = outbox.to("ada@example.org"), outbox.to("owner@example.org")
    assert ack["from"] == "Stemma <invites@stemma.example>" and "reply_to" not in ack
    assert ack["subject"] == "You're on the Stemma waitlist" and ack["text"].startswith("Thanks, you're on the Stemma waitlist. We'll email you if you're accepted.")
    assert "on the waitlist" in ack["html"] and "ll email you if you" in ack["html"]
    assert "reply_to" not in note and "curriculum" in note["text"]         # a reply to the note must not carry its link to the visitor
    assert f"{SITE}/access/approve?t=" in note["text"]
    assert note["text"].index("/access/approve?t=") < note["text"].index("----") < note["text"].index("curriculum")   # the site's link, then their words
    row = c.app_ref.state.db.one("SELECT * FROM access_requests")
    token = approval_token(outbox)
    assert row["approve_hash"] == invites.digest(token) and token not in str(row)       # the token itself is stored nowhere
    assert row["acked_ts"]
    ask(c, "ada@example.org", "another idea")                # asking again mails nobody
    ask(c, "ADA@example.org")
    assert len(outbox.sent) == 2


def test_an_address_whose_confirmation_never_went_out_gets_it_once_when_it_asks_again(make_client, outbox):
    c = invite_only(make_client, public_url=SITE)
    db = c.app_ref.state.db
    # a request from before confirmations were counted (or one whose mail the provider refused): the row is there, unconfirmed
    db.run("INSERT INTO access_requests(email, idea, ip, ts) VALUES ('old@example.org', '', '', 1)")
    ask(c, "old@example.org")
    (ack,) = outbox.to("old@example.org")
    assert "on the Stemma waitlist" in ack["text"] and not outbox.to("owner@example.org")       # the owner was told the first time
    ask(c, "old@example.org")
    assert len(outbox.to("old@example.org")) == 1                                              # and never twice
    # a send the provider refuses leaves the address unconfirmed, so the next request tries again
    outbox.status = 500
    ask(c, "bea@example.org")
    assert db.one("SELECT acked_ts FROM access_requests WHERE email='bea@example.org'")["acked_ts"] is None
    outbox.status = 200
    ask(c, "bea@example.org")
    assert len(outbox.to("bea@example.org")) == 1 and db.one("SELECT acked_ts FROM access_requests WHERE email='bea@example.org'")["acked_ts"]
    # an address that is already invited is not told it is waiting
    db.run("INSERT INTO access_requests(email, idea, ip, ts, status) VALUES ('inv@example.org', '', '', 1, 'invited')")
    ask(c, "inv@example.org")
    assert not outbox.to("inv@example.org")


def test_the_privacy_policy_is_a_page_linked_from_every_page_and_from_the_form(make_client):
    c = invite_only(make_client, public_url=SITE)
    r = c.get("/privacy-policy")
    assert r.status_code == 200
    for needle in ("<h1>Privacy policy</h1>", "email address", "Stripe", "Resend", "as long as necessary", "We may change this policy",
                   'href="mailto:invites@stemma.example"', "not legal advice"):
        assert needle in r.text, needle
    for path in ("/", "/access", "/how", "/library", "/privacy-policy"):
        assert 'href="/privacy-policy"' in c.get(path).text, path
    assert c.get("/access").text.count('href="/privacy-policy"') == 2          # by the form, and in the footer


def test_without_mail_settings_nothing_is_sent_and_the_page_says_so(make_client, outbox):
    c = make_client(allowed_users={"mihir-chauhan"})
    assert ask(c).headers["location"] == "/access?sent=1" and outbox.sent == []
    assert "we will email you if you have been accepted at your email listed." in c.get("/access?sent=1").text      # the page says the same with or without a mailer
    assert c.app_ref.state.db.one("SELECT COUNT(*) AS n FROM access_requests")["n"] == 1


def test_without_a_public_address_the_note_has_no_link(make_client, outbox):
    c = invite_only(make_client)
    ask(c)
    text = outbox.to("owner@example.org")[0]["text"]
    assert "http" not in text and "rhweb invite ada@example.org" in text


def test_the_host_header_never_reaches_a_mail(make_client, outbox):
    c = invite_only(make_client, public_url=SITE)
    c.post("/access", data={"email": "ada@example.org"}, headers={"x-forwarded-host": "evil.example"})
    assert outbox.sent and not [m for m in outbox.sent if "evil.example" in m["text"]]


def test_approving_sends_a_code_that_one_account_uses_once(make_client, outbox, github_login):
    c = invite_only(make_client, public_url=SITE)
    ask(c)
    token, db = approval_token(outbox), c.app_ref.state.db
    page = c.get(f"/access/approve?t={token}")
    assert page.status_code == 200 and "ada@example.org" in page.text and "Send the invitation" in page.text
    assert page.headers["cache-control"] == "no-store" and page.headers["referrer-policy"] == "no-referrer"
    assert db.one("SELECT status FROM access_requests")["status"] is None and not outbox.to("ada@example.org")[1:]   # opening the link sends nothing
    assert c.post("/access/approve", data={"t": token}, headers={"origin": "https://evil.example"}).status_code == 403
    done = c.post("/access/approve", data={"t": token})
    assert done.status_code == 200 and "Invitation sent" in done.text
    invitation = outbox.to("ada@example.org")[1]
    link = re.search(rf"{SITE}(/i/[\w-]+)\n", invitation["text"]).group(1)
    secret = link.removeprefix("/i/")
    assert "Start Researching" in invitation["html"] and secret not in done.text
    row = db.one("SELECT * FROM access_requests")
    assert row["status"] == "invited" and row["code_hash"] == invites.link_digest(secret) and secret not in str(row) and row["approve_hash"] is None
    assert c.get(f"/access/approve?t={token}").status_code == 404           # the approval link is spent
    assert c.post("/access/approve", data={"t": token}).status_code == 404 and len(outbox.sent) == 3

    # the invitation comes first (rhweb/gate.py): without it GitHub's answer makes no account
    can_run = c.app_ref.state.can_run
    assert github_login(c, "ada").headers["location"] == "/login?error=code_needed"
    assert db.one("SELECT 1 AS x FROM users WHERE login='ada'") is None
    assert c.post("/auth/code", data={"code": "abc-def"}, follow_redirects=False).headers["location"] == "/login?error=code_wrong"
    assert c.post("/auth/code", data={"code": "abc-def"}, headers={"origin": "https://evil.example"}).status_code == 403
    # the mail's link opens the door; the sign-in that follows spends the invitation and keeps the token a study's repository needs
    assert c.get(link, follow_redirects=False).headers["location"] == "/login"
    assert db.one("SELECT status FROM access_requests")["status"] == "invited"          # not spent before an account takes it
    assert github_login(c, "ada").headers["location"] == "/"
    assert db.one("SELECT token_enc FROM users WHERE login='ada'")["token_enc"]
    assert can_run({"login": "Ada"}) and "You are in" in c.get("/invite").text
    assert db.one("SELECT status, login FROM access_requests") == {"status": "redeemed", "login": "ada"}
    assert c.post("/api/projects", json={"seed": "Does a curriculum help a small transformer learn?"}).status_code == 200
    c.app_ref.state.runner.wait_idle(30)

    other = invite_only(make_client, public_url=SITE)                       # a second person with the same link
    assert other.get(link, follow_redirects=False).headers["location"] == "/login?error=code_link_used"
    assert github_login(other, "eve").headers["location"] == "/login?error=code_needed"
    assert not other.app_ref.state.can_run({"login": "eve"})


def test_an_address_the_mailer_would_refuse_is_refused_on_the_form(make_client, outbox):
    c = invite_only(make_client, public_url=SITE)
    for bad in ('a"b@example.org', "a,b@example.org", "<a@example.org>", "a;b@example.org"):
        assert ask(c, bad).headers["location"] == "/access?error=email", bad
    assert outbox.sent == [] and c.app_ref.state.db.one("SELECT COUNT(*) AS n FROM access_requests")["n"] == 0


def test_without_the_web_flow_an_invited_account_logs_in_once_more(make_client, outbox, github_login):
    c = invite_only(make_client, public_url=SITE)
    db, settings = c.app_ref.state.db, c.app_ref.state.settings
    ask(c)
    code = invites.new_code()
    invites.issue(db, "ada@example.org", code)
    known(db, "ada")
    github_login(c, "ada")
    settings.github_client_secret = ""                      # only the code-based GitHub sign-in is left
    assert c.post("/invite", data={"code": code}, follow_redirects=False).headers["location"] == "/login"
    assert invites.is_invited(db, "ada") and "Log in first" in c.get("/invite").text        # invited, and signed out


def test_requests_from_strangers_cannot_use_up_the_invitations(make_client, outbox):
    c = invite_only(make_client, public_url=SITE, mail_daily=1)
    ask(c)
    token = approval_token(outbox)
    ask(c, "bob@example.org")
    assert not outbox.to("bob@example.org")                                 # the day's one acknowledgement is spent
    assert "Invitation sent" in c.post("/access/approve", data={"t": token}).text and len(outbox.to("ada@example.org")) == 2


def test_an_approval_link_runs_out_and_an_unfinished_approval_can_be_repeated(make_client, outbox):
    import time
    c = invite_only(make_client, public_url=SITE)
    ask(c)
    token, db, now = approval_token(outbox), c.app_ref.state.db, time.time()
    assert invites.waiting(db, token, now + 29 * 86400) and invites.waiting(db, token, now + 31 * 86400) is None
    assert invites.claim(db, "ada@example.org") and not invites.claim(db, "ada@example.org")     # a second click finds it taken
    assert invites.waiting(db, token) is None and c.get(f"/access/approve?t={token}").status_code == 404
    later = now + invites.SENDING_S + 5                                     # the server stopped before the mail went out
    assert invites.waiting(db, token, later)["email"] == "ada@example.org" and invites.claim(db, "ada@example.org", later)
    invites.release(db, "ada@example.org")
    assert "Invitation sent" in c.post("/access/approve", data={"t": token}).text


def test_a_code_runs_out_and_guesses_are_limited(make_client, outbox, github_login):
    c = invite_only(make_client, public_url=SITE)
    db = c.app_ref.state.db
    ask(c)
    code = invites.new_code()
    invites.issue(db, "ada@example.org", code, t=0)                         # sent long ago
    assert not invites.redeem(db, code, "ada") and not invites.is_invited(db, "ada")
    invites.issue(db, "ada@example.org", code)
    known(db, "mallory")
    github_login(c, "mallory")
    answers = [c.post("/invite", data={"code": invites.new_code()}, follow_redirects=False).headers["location"] for _ in range(9)]
    assert answers == ["/invite?error=code"] * 8 + ["/invite?error=attempts"]
    assert c.post("/invite", data={"code": code}, follow_redirects=False).headers["location"] == "/invite?error=attempts"   # locked: not even the right one
    assert "Too many attempts" in c.get("/invite?error=attempts").text
    assert invites.redeem(db, code, "ada") and not invites.redeem(db, code, "ada")


def test_a_failed_mail_changes_nothing_and_says_no_secret(make_client, outbox, caplog):
    c = invite_only(make_client, public_url=SITE)
    ask(c)
    token = approval_token(outbox)
    for broken in ("refused", "down"):
        outbox.status, outbox.error = (401, None) if broken == "refused" else (200, OSError(f"connect failed with {KEY}"))
        r = c.post("/access/approve", data={"t": token})
        assert r.status_code == 503 and "was not sent" in r.text and KEY not in r.text
        assert c.app_ref.state.db.one("SELECT status, code_hash FROM access_requests") == {"status": "pending", "code_hash": None}
    assert "event=mail_failed" in caplog.text and "status=401" in caplog.text and KEY not in caplog.text
    outbox.status, outbox.error = 200, None
    assert "Invitation sent" in c.post("/access/approve", data={"t": token}).text       # the same link works once the mail does

    outbox.error = OSError(KEY)                              # the request page does not depend on the mail
    assert ask(c, "bob@example.org").headers["location"] == "/access?sent=1"
    assert c.app_ref.state.db.one("SELECT COUNT(*) AS n FROM access_requests")["n"] == 2 and KEY not in caplog.text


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


def test_the_owner_invites_from_the_terminal(settings, outbox, monkeypatch, capsys):
    from rhweb import config
    from rhweb.db import DB
    monkeypatch.setattr(config, "load_settings", lambda env=None: settings)
    cli(["invite", "Grace@Example.org"])                    # no mail configured: the code is printed to pass on
    code = re.search(r": ([a-z]{3}-[a-z]{3})$", capsys.readouterr().out.strip()).group(1)
    db = DB(settings.db_path)
    assert db.one("SELECT code_hash FROM access_requests")["code_hash"] == invites.code_digest(code) != invites.digest(code)    # keyed, as the site looks it up
    assert invites.redeem(db, code, "grace") and invites.is_invited(db, "GRACE")
    with pytest.raises(SystemExit, match="already used"):
        cli(["invite", "grace@example.org"])
    for k, v in MAIL.items():
        setattr(settings, k, v)
    cli(["invite", "linus@example.org"])
    assert "invitation sent to linus@example.org" in capsys.readouterr().out and "Your access code" in outbox.to("linus@example.org")[0]["text"]
    outbox.status = 500
    with pytest.raises(SystemExit, match="not sent"):
        cli(["invite", "ken@example.org"])
    assert db.one("SELECT status FROM access_requests WHERE email='ken@example.org'")["status"] is None
    cli(["requests"])
    out = capsys.readouterr().out
    assert "redeemed" in out and "invited" in out and "3 requests" in out


def test_an_older_database_gains_the_invitation_columns(tmp_path):
    import sqlite3

    from rhweb.db import DB
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE access_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, idea TEXT, login TEXT, ip TEXT, ts REAL NOT NULL)")
        c.execute("INSERT INTO access_requests(email, idea, ts) VALUES ('old@example.org', 'kept', strftime('%s', 'now'))")
    db = DB(path)
    assert db.one("SELECT email, idea, status, approve_hash, code_hash, invited_ts FROM access_requests") == {
        "email": "old@example.org", "idea": "kept", "status": None, "approve_hash": None, "code_hash": None, "invited_ts": None}
    token = invites.new_token(db, "old@example.org")        # a request from before this change can be approved
    assert invites.waiting(db, token)["email"] == "old@example.org" and invites.waiting(db, "x") is None
