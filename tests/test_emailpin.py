"""Signing in with an email address and a 6-digit PIN: open to any address, the PIN kept as a hash, short-lived,
few tries, one a minute."""
from __future__ import annotations

import re

import pytest

from rhweb import emailpin, mail

SITE = "https://stemma.example"
J = {"origin": SITE}


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mail.Mailer, "_resend", lambda self, to, subject, text, reply_to, html="": sent.append((to, subject, text)))
    return sent


def pin_in(outbox, to):
    for t, subject, text in reversed(outbox):
        if t == to and "sign-in PIN" in subject:
            return re.search(r"PIN: (\d{3}) (\d{3})", text).group(0)[5:].replace(" ", "")
    raise AssertionError(f"no PIN mail to {to}")


@pytest.fixture
def site(make_client):
    def make(**more):
        c = make_client(**{"allowed_users": {"mihir-chauhan"}, "github_client_id": "id", "github_client_secret": "secret", "public_url": SITE,
                           "signup_credits": 500, "dev_login": False, "mail_from": "Stemma <invites@stemma.example>", "resend_api_key": "re_test",
                           **more})
        c.base_url = "https://testserver"
        return c
    return make


def test_the_login_page_offers_email_when_mail_works(site):
    assert "Continue with email" in site().get("/login").text
    off = site(resend_api_key="")
    assert "Continue with email" not in off.get("/login").text and off.get("/auth/email").status_code == 404


def test_a_new_address_signs_up_and_the_pin_works_once(site, outbox):
    c = site()
    db, ledger = c.app_ref.state.db, c.app_ref.state.ledger
    page = c.get("/auth/email").text
    assert 'id="pin-email"' in page and "invitation" not in page
    r = c.post("/auth/email/send", json={"email": "Ada@Example.org"}, headers=J)
    assert r.status_code == 200 and r.json()["to"].endswith("@example.org") and [m[0] for m in outbox] == ["ada@example.org"]
    pin = pin_in(outbox, "ada@example.org")
    assert db.one("SELECT COUNT(*) AS n FROM email_pins WHERE pin_hash LIKE ?", (f"%{pin}%",))["n"] == 0    # only a keyed hash is kept
    r = c.post("/auth/email/verify", json={"pin": pin}, headers=J)
    assert r.status_code == 200 and r.json()["next"] == "/"
    u = db.one("SELECT * FROM users")
    assert (u["login"], u["provider"], u["ext_id"], u["token_enc"]) == ("ada--e", "email", "ada@example.org", None)
    assert ledger.balance(u["id"]) == 500
    c.get("/logout")
    assert c.post("/auth/email/verify", json={"pin": pin}, headers=J).status_code == 400
    assert c.post("/auth/email/verify", json={"pin": "123456"}, headers={"origin": "https://evil.example"}).status_code == 403


def test_an_existing_email_account_signs_in_again_by_typing_its_address(site, outbox):
    c = site()
    db = c.app_ref.state.db
    c.post("/auth/email/send", json={"email": "ada@example.org"}, headers=J)
    c.post("/auth/email/verify", json={"pin": pin_in(outbox, "ada@example.org")}, headers=J)
    other = site()
    assert other.post("/auth/email/send", json={"email": " ADA@Example.org "}, headers=J).status_code == 200
    assert other.post("/auth/email/verify", json={"pin": pin_in(outbox, "ada@example.org")}, headers=J).json()["next"] == "/"
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == 1 and db.one("SELECT login FROM users")["login"] == "ada--e"


def test_wrong_pins_kill_the_pin_and_a_new_one_waits_a_minute(site, outbox):
    c = site()
    assert c.post("/auth/email/send", json={"email": "bob@example.org"}, headers=J).status_code == 200
    pin = pin_in(outbox, "bob@example.org")
    again = c.post("/auth/email/send", json={"email": "bob@example.org"}, headers=J)
    assert again.status_code == 429 and again.json()["wait"] > 0 and len(outbox) == 1
    bad = f"{(int(pin) + 1) % 10 ** 6:06d}"
    answers = [c.post("/auth/email/verify", json={"pin": bad}, headers=J).json() for _ in range(5)]
    assert [a.get("resend") for a in answers] == [False] * 4 + [True]
    assert c.post("/auth/email/verify", json={"pin": pin}, headers=J).status_code == 400              # dead: even the right one
    assert c.app_ref.state.db.one("SELECT COUNT(*) AS n FROM users")["n"] == 0


def test_pins_run_out_and_an_hour_holds_five(settings):
    from rhweb.db import DB
    db = DB(settings.db_path)
    emailpin.ensure(db)
    pin, wait = emailpin.issue(db, "k", "a@b.co", t=1000)
    assert wait == 0 and len(pin) == 6
    assert emailpin.check(db, "k", "a@b.co", pin, t=1000 + emailpin.VALID_S + 1) == "expired"
    t = 1000
    for _ in range(4):
        t += emailpin.RESEND_S + 1
        assert emailpin.issue(db, "k", "a@b.co", t=t)[0]
    assert emailpin.issue(db, "k", "a@b.co", t=t + emailpin.RESEND_S + 1) == (None, pytest.approx(3600 - (t + emailpin.RESEND_S + 1 - 1000) + 1, abs=2))
    assert emailpin.normal(" A@B.CO ") == "a@b.co" and emailpin.normal("not an address") == ""
    assert emailpin.email_login("Ada.L@x.co", lambda n: n == "ada-l--e") == "ada-l--e2"


def test_a_form_from_a_no_referrer_page_counts_as_this_site_only_when_the_browser_says_so():
    from starlette.requests import Request
    from rhweb import security

    def req(**h):
        return Request({"type": "http", "method": "POST", "path": "/auth/email/send", "client": ("203.0.113.9", 1), "server": ("x", 443),
                        "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in {"host": "stemma.example", **h}.items()]})
    assert security.cross_site(req(origin="null", sec_fetch_site="same-origin"), SITE) is None        # a form on a no-referrer page of this site
    assert security.cross_site(req(origin="null", sec_fetch_site="cross-site"), SITE) == "sec-fetch-site"
    assert security.cross_site(req(origin="null"), SITE) == "origin"                                   # no word from the browser: refused
    assert security.cross_site(req(origin="https://evil.example", sec_fetch_site="same-origin"), SITE) == "origin"


def test_a_used_up_hour_or_day_says_so_and_not_a_moment_ago(site, outbox, monkeypatch):
    c = site()
    for wait, words in ((30, "a moment ago"), (1800, "this hour. Try again in 30 minutes"), (40000, "today. Try again tomorrow")):
        monkeypatch.setattr(emailpin, "issue", lambda *a, w=wait, **k: (None, w))
        r = c.post("/auth/email/send", json={"email": "bob@example.org"}, headers=J)
        assert r.status_code == 429 and words in r.json()["error"] and r.json()["wait"] == wait
