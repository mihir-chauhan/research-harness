"""Signing in with an email address and a 6-digit PIN: behind the same door as GitHub and Google, a new account only
for the address its invitation went to, the PIN kept as a hash, short-lived, few tries, one a minute, and the page
never telling who has an account."""
from __future__ import annotations

import re
import time

import pytest

from rhweb import emailpin, invites, mail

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


def invited(db, email="ada@example.org"):
    db.run("INSERT OR IGNORE INTO access_requests(email, idea, ts) VALUES (?,?,?)", (email, "", time.time()))
    token = invites.new_link()
    invites.issue_link(db, email, token, None)
    return token


def test_the_login_page_offers_email_when_mail_works(site):
    assert "Continue with email" in site(signup_code=False).get("/login").text
    off = site(signup_code=False, resend_api_key="")
    assert "Continue with email" not in off.get("/login").text and off.get("/auth/email").status_code == 404


def test_an_invitation_signs_in_with_its_own_address_and_no_other(site, outbox):
    c = site()
    db, ledger = c.app_ref.state.db, c.app_ref.state.ledger
    c.get(f"/i/{invited(db)}")
    page = c.get("/auth/email").text
    assert "ada@example.org" in page and 'id="pin-email"' not in page                  # shown, not a field to change
    r = c.post("/auth/email/send", json={"email": "eve@elsewhere.example"}, headers=J)  # another address in the request is ignored
    assert r.status_code == 200 and r.json()["to"].endswith("@example.org") and [m[0] for m in outbox] == ["ada@example.org"]
    pin = pin_in(outbox, "ada@example.org")
    assert db.one("SELECT COUNT(*) AS n FROM email_pins WHERE pin_hash LIKE ?", (f"%{pin}%",))["n"] == 0    # only a keyed hash is kept
    r = c.post("/auth/email/verify", json={"pin": pin}, headers=J)
    assert r.status_code == 200 and r.json()["next"] == "/"
    u = db.one("SELECT * FROM users")
    assert (u["login"], u["provider"], u["ext_id"], u["token_enc"]) == ("ada--e", "email", "ada@example.org", None)
    assert ledger.balance(u["id"]) == 500 and db.one("SELECT status, login FROM access_requests") == {"status": "redeemed", "login": "ada--e"}
    # the PIN works once
    c.get("/logout")
    assert c.post("/auth/email/verify", json={"pin": pin}, headers=J).status_code == 400


def test_without_an_invitation_nobody_new_gets_in_and_the_page_does_not_say_who_has_an_account(site, outbox):
    c = site()
    r = c.post("/auth/email/send", json={"email": "stranger@example.org"}, headers=J)
    assert r.status_code == 200 and r.json()["to"].endswith("@example.org") and outbox == []        # the same answer, but no mail
    assert c.post("/auth/email/verify", json={"pin": "123456"}, headers=J).status_code in (400, 403)
    assert c.app_ref.state.db.one("SELECT COUNT(*) AS n FROM users")["n"] == 0
    assert c.post("/auth/email/verify", json={"pin": "123456"}, headers={"origin": "https://evil.example"}).status_code == 403


def test_an_address_with_an_account_and_one_without_get_the_same_answers(site, outbox):
    c = site()
    db = c.app_ref.state.db
    c.get(f"/i/{invited(db)}")
    c.post("/auth/email/send", json={}, headers=J)
    c.post("/auth/email/verify", json={"pin": pin_in(outbox, "ada@example.org")}, headers=J)      # ada@example.org has an account now

    def probe(address):
        p = site()
        first = p.post("/auth/email/send", json={"email": address}, headers=J)
        second = p.post("/auth/email/send", json={"email": address}, headers=J)
        wrong = p.post("/auth/email/verify", json={"pin": "000000" if "000000" != pin_in(outbox, "ada@example.org") else "111111"}, headers=J)
        js = [first.json(), {k: v for k, v in second.json().items() if k != "wait"} | {"error": second.json()["error"].split(" in ")[0]}, wrong.json()]
        js[0]["to"] = js[0]["to"].split("@")[1]
        return [first.status_code, second.status_code, wrong.status_code], js
    known, unknown = probe("ada@example.org"), probe("nobody@example.org")
    assert known == unknown and known[0] == [200, 429, 400]
    assert all(m[0] == "ada@example.org" for m in outbox)                      # and only the account's address got mail


def test_an_existing_email_account_signs_in_again_by_typing_its_address(site, outbox):
    c = site()
    db = c.app_ref.state.db
    c.get(f"/i/{invited(db)}")
    c.post("/auth/email/send", json={}, headers=J)
    c.post("/auth/email/verify", json={"pin": pin_in(outbox, "ada@example.org")}, headers=J)
    other = site()
    assert other.post("/auth/email/send", json={"email": " ADA@Example.org "}, headers=J).status_code == 200
    assert other.post("/auth/email/verify", json={"pin": pin_in(outbox, "ada@example.org")}, headers=J).json()["next"] == "/"
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == 1


def test_wrong_pins_kill_the_pin_and_a_new_one_waits_a_minute(site, outbox):
    c = site(signup_code=False)                      # the door open: any address may make an account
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
        return Request({"type": "http", "method": "POST", "path": "/access/approve", "client": ("203.0.113.9", 1), "server": ("x", 443),
                        "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in {"host": "stemma.example", **h}.items()]})
    assert security.cross_site(req(origin="null", sec_fetch_site="same-origin"), SITE) is None        # the approval page's own form
    assert security.cross_site(req(origin="null", sec_fetch_site="cross-site"), SITE) == "sec-fetch-site"
    assert security.cross_site(req(origin="null"), SITE) == "origin"                                   # no word from the browser: refused
    assert security.cross_site(req(origin="https://evil.example", sec_fetch_site="same-origin"), SITE) == "origin"


def test_a_mail_that_does_not_go_out_and_a_full_day_answer_like_an_address_without_an_account(site, outbox, monkeypatch):
    c = site()
    db = c.app_ref.state.db
    c.get(f"/i/{invited(db)}")
    c.post("/auth/email/send", json={}, headers=J)
    c.post("/auth/email/verify", json={"pin": pin_in(outbox, "ada@example.org")}, headers=J)      # ada@example.org has an account
    monkeypatch.setattr(mail.Mailer, "send", lambda self, *a, **k: False)                          # the provider refuses from now on

    def probe(address):
        p = site()
        return [p.post("/auth/email/send", json={"email": address}, headers=J).status_code for _ in range(2)]
    assert probe("ada@example.org") == probe("nobody@example.org") == [200, 429]
    # the day's limit is reached in the same place for both
    key = c.app_ref.state.settings.token_key
    counts = []
    for address in ("ada@example.org", "nobody@example.org"):
        t, n = time.time() + 2 * 86400, 0                # a day after the sends above
        for _ in range(40):                                  # one every 12 minutes for 8 hours
            n += emailpin.issue(db, key, address, t=t)[0] is not None
            t += 3600 / emailpin.SENDS_PER_HOUR + 1
        counts.append(n)
    assert counts == [emailpin.SENDS_PER_DAY] * 2 and emailpin.SENDS_PER_DAY == mail.PINS_A_DAY


def test_an_invited_address_signs_in_without_its_link_in_this_browser(site, outbox):
    # the invitation was opened in a mail app's own browser, or more than 30 minutes ago: typing the address it went to
    # gets a PIN, and that PIN (from the same inbox) starts the account and spends the invitation
    c = site()
    db = c.app_ref.state.db
    invited(db, "Ada@Example.org")
    page = c.get("/auth/email").text
    assert 'id="pin-email"' in page and "Use the address your invitation went to" in page
    r = c.post("/auth/email/send", json={"email": "ada@example.org"}, headers=J)
    assert r.status_code == 200 and [m[0] for m in outbox] == ["ada@example.org"]
    r = c.post("/auth/email/verify", json={"pin": pin_in(outbox, "ada@example.org")}, headers=J)
    assert r.status_code == 200 and r.json()["next"] == "/"
    u = db.one("SELECT * FROM users")
    assert (u["login"], u["provider"], u["ext_id"]) == ("ada--e", "email", "ada@example.org")
    assert db.one("SELECT status, login FROM access_requests") == {"status": "redeemed", "login": "ada--e"}
    # the invitation is spent: its link no longer works, and a second browser gets in only as the same account
    c.get("/logout")
    other = site()
    other.post("/auth/email/send", json={"email": "ada@example.org"}, headers=J)
    assert other.post("/auth/email/verify", json={"pin": pin_in(outbox, "ada@example.org")}, headers=J).status_code == 200
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == 1


def test_an_invitation_that_is_spent_or_too_old_or_only_asked_for_mails_no_pin(site, outbox):
    c = site()
    db = c.app_ref.state.db
    invited(db, "old@example.org")
    db.run("UPDATE access_requests SET invited_ts=? WHERE email='old@example.org'", (time.time() - (invites.INVITE_DAYS + 1) * 86400,))
    invited(db, "used@example.org")
    db.run("UPDATE access_requests SET status='redeemed', login='someone' WHERE email='used@example.org'")
    db.run("INSERT INTO access_requests(email, idea, ts) VALUES (?,?,?)", ("waiting@example.org", "", time.time()))
    code = invites.handout(db, "in person")
    hand = db.one("SELECT email FROM access_requests WHERE email LIKE 'handout-%'")["email"]
    for address in ("old@example.org", "used@example.org", "waiting@example.org", hand):
        p = site()
        assert p.post("/auth/email/send", json={"email": address}, headers=J).status_code == 200      # the same answer
        assert p.post("/auth/email/verify", json={"pin": "123456"}, headers=J).status_code in (400, 403)
    assert outbox == [] and db.one("SELECT COUNT(*) AS n FROM users")["n"] == 0 and code


def test_an_invited_address_and_a_stranger_get_the_same_answers(site, outbox):
    invited_site = site()
    invited(invited_site.app_ref.state.db, "ada@example.org")

    def probe(c, address):
        first = c.post("/auth/email/send", json={"email": address}, headers=J)
        second = c.post("/auth/email/send", json={"email": address}, headers=J)
        js = [first.json(), {k: v for k, v in second.json().items() if k != "wait"} | {"error": second.json()["error"].split(" in ")[0]}]
        js[0]["to"] = js[0]["to"].split("@")[1]
        return [first.status_code, second.status_code], js
    assert probe(invited_site, "ada@example.org") == probe(site(), "nobody@example.org")


def test_a_used_up_hour_or_day_says_so_and_not_a_moment_ago(site, outbox, monkeypatch):
    c = site(signup_code=False)
    for wait, words in ((30, "a moment ago"), (1800, "this hour. Try again in 30 minutes"), (40000, "today. Try again tomorrow")):
        monkeypatch.setattr(emailpin, "issue", lambda *a, w=wait, **k: (None, w))
        r = c.post("/auth/email/send", json={"email": "bob@example.org"}, headers=J)
        assert r.status_code == 429 and words in r.json()["error"] and r.json()["wait"] == wait
