"""Open sign-up: anyone signs in with GitHub, Google or an email PIN, gets the welcome credits once and can start a
study. There is no access code, no invitation page and no request form; the landing page is short."""
from __future__ import annotations

import re

import pytest

from rhweb import github, mail

SITE = "https://stemma.example"
J = {"origin": SITE}


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mail.Mailer, "_resend", lambda self, to, subject, text, reply_to, html="": sent.append((to, subject, text)))
    return sent


@pytest.fixture
def site(make_client, monkeypatch):
    """A public site with a model backend's rules: the case that used to be invitation-only."""
    monkeypatch.setattr(github, "oauth_exchange", lambda cid, secret, code, redirect: f"tok-{code}")
    monkeypatch.setattr(github.GitHub, "user", lambda self: {"login": self.token.removeprefix("tok-"), "name": "", "avatar_url": ""})
    c = make_client(allowed_users={"mihir-chauhan"}, github_client_id="id", github_client_secret="secret", public_url=SITE,
                    signup_credits=500, dev_login=False, mail_from="Stemma <hello@stemma.example>", resend_api_key="re_test")
    c.base_url = "https://testserver"
    return c


def github_sign_in(c, login):
    state = c.get("/auth/github", follow_redirects=False).headers["location"].split("state=")[1].split("&")[0]
    return c.get(f"/auth/github/callback?code={login}&state={state}", follow_redirects=False)


def test_a_new_github_account_signs_up_without_a_code_and_can_start_a_study(site):
    r = github_sign_in(site, "grace")
    assert r.status_code == 303 and "error" not in r.headers["location"]
    db, ledger = site.app_ref.state.db, site.app_ref.state.ledger
    u = db.one("SELECT * FROM users WHERE login='grace'")
    assert u and u["token_enc"] and ledger.balance(u["id"]) == 500       # the token is kept: it makes the study's repository
    r = site.post("/api/projects", json={"seed": "Does a curriculum help a small transformer learn addition?"}, headers=J)
    assert r.status_code == 200, r.text
    # the welcome is given once: signing in again adds nothing
    site.get("/logout")
    github_sign_in(site, "grace")
    assert ledger.balance(u["id"]) == 500


def test_anyone_signs_up_with_an_email_pin(site, outbox):
    r = site.post("/auth/email/send", json={"email": "Ada@Example.org"}, headers=J)
    assert r.status_code == 200 and [m[0] for m in outbox] == ["ada@example.org"]
    pin = re.search(r"PIN: (\d{3}) (\d{3})", outbox[-1][2])
    r = site.post("/auth/email/verify", json={"pin": pin.group(1) + pin.group(2)}, headers=J)
    assert r.status_code == 200, r.text
    db = site.app_ref.state.db
    u = db.one("SELECT * FROM users WHERE provider='email'")
    assert u["login"] == "ada--e" and site.app_ref.state.ledger.balance(u["id"]) == 500
    page = site.get("/auth/email")
    assert page.status_code in (200, 303)


@pytest.mark.parametrize("path", ["/access", "/access/approve?t=x", "/invite", "/i/abcdefabcdefabcdefabcdef", "/q/001"])
def test_old_invitation_links_and_printed_codes_lead_to_the_redeem_page(site, path):
    r = site.get(path, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/redeem"
    assert site.post("/access", data={"email": "a@b.co"}, headers=J, follow_redirects=False).headers["location"] == "/redeem"


def test_the_redeem_page_signs_in_and_gives_the_credits_once(site):
    page = site.get("/redeem").text
    assert "Redeem 500 free credits for Stemma" in page and "Login with GitHub" in page and "Continue with email" in page
    r = github_sign_in(site, "flyer-fan")
    assert r.headers["location"] == "/redeem"                                     # back to the redeem page after the sign-in
    db, ledger = site.app_ref.state.db, site.app_ref.state.ledger
    uid = db.one("SELECT id FROM users WHERE login='flyer-fan'")["id"]
    assert ledger.balance(uid) == 500
    page = site.get("/redeem").text
    assert "Your 500 free credits are in" in page and "500 credits" in page and 'href="/new"' in page
    # a second scan, a second sign-in, the page again: nothing more
    site.get("/q/002"); site.get("/logout"); site.get("/redeem"); github_sign_in(site, "flyer-fan"); site.get("/redeem")
    assert ledger.balance(uid) == 500 and db.one("SELECT COUNT(*) AS n FROM ledger WHERE user_id=?", (uid,))["n"] == 1


def test_plain_sign_up_without_a_code_gets_the_same_credits_once(site):
    assert github_sign_in(site, "walk-in").headers["location"] == "/"
    db, ledger = site.app_ref.state.db, site.app_ref.state.ledger
    uid = db.one("SELECT id FROM users WHERE login='walk-in'")["id"]
    assert ledger.balance(uid) == 500
    assert "Your 500 free credits are in" in site.get("/redeem").text and ledger.balance(uid) == 500     # redeeming later adds nothing


def test_the_welcome_grant_is_given_once_even_from_many_threads_at_once(site):
    import threading
    db, ledger = site.app_ref.state.db, site.app_ref.state.ledger
    db.run("INSERT INTO users(login, auth, created) VALUES ('racer', 'github', 'now')")
    uid = db.one("SELECT id FROM users WHERE login='racer'")["id"]
    gate, got = threading.Barrier(12), []
    threads = [threading.Thread(target=lambda: (gate.wait(), got.append(ledger.grant_signup(uid, 500)))) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert got.count(True) == 1 and ledger.balance(uid) == 500 and ledger.welcomed(uid)


def test_the_code_door_is_gone(site):
    assert site.post("/auth/code", data={"code": "ABC-DEF"}, headers=J, follow_redirects=False).status_code in (404, 405)
    page = site.get("/login").text
    for word in ("access code", "Access code", "invitation", "Invitation", "/access"):
        assert word not in page, word
    assert "Login with GitHub" in page and "Continue with email" in page


def test_the_landing_page_is_short(site):
    home = site.get("/").text
    assert "Turn a question into a reviewed paper." in home and 'href="/new"' in home and 'href="/login"' in home
    for gone in ("Nothing runs until", "An example study", "Paper submitted for review", "modular arithmetic", "invitation"):
        assert gone not in home, gone
    assert "How it works" in home
    assert "Nothing runs until" not in site.get("/new").text


def test_a_pin_mail_that_does_not_go_out_is_said_not_hidden(site, monkeypatch):
    monkeypatch.setattr(mail.Mailer, "send", lambda self, *a, **k: False)      # the day's PIN budget spent, or the provider refusing
    r = site.post("/auth/email/send", json={"email": "ada@example.org"}, headers=J)
    assert r.status_code == 503 and "GitHub or Google" in r.json()["error"]
    monkeypatch.undo()                                                         # the mail works again: asking at once is no "wait a minute"
    sent = []
    monkeypatch.setattr(mail.Mailer, "_resend", lambda self, to, subject, text, reply_to, html="": sent.append(to))
    assert site.post("/auth/email/send", json={"email": "ada@example.org"}, headers=J).status_code == 200 and sent == ["ada@example.org"]


def test_one_address_cannot_spend_the_days_pin_mail(site, outbox, monkeypatch):
    from rhweb import emailpin, security
    monkeypatch.setattr(emailpin, "issue", lambda *a, **k: ("123456", 0))      # no per-address wait: only the caller's budgets count
    now = [1000.0]
    monkeypatch.setattr(security.time, "monotonic", lambda: now[0])
    send = lambda i: site.post("/auth/email/send", json={"email": f"p{i}@example.org"}, headers=J)      # noqa: E731
    assert [send(i).status_code for i in range(11)] == [200] * 10 + [429]       # ten in 15 minutes from one caller
    now[0] += 1000
    assert [send(i).status_code for i in range(11, 22)] == [200] * 10 + [429]  # twenty in a day
    now[0] += 1000
    r = send(30)
    assert r.status_code == 429 and len(outbox) == 20


def test_an_email_sign_in_from_the_redeem_page_comes_back_to_it(site, outbox):
    site.get("/redeem")
    site.post("/auth/email/send", json={"email": "scan@example.org"}, headers=J)
    pin = re.search(r"PIN: (\d{3}) (\d{3})", outbox[-1][2])
    r = site.post("/auth/email/verify", json={"pin": pin.group(1) + pin.group(2)}, headers=J)
    assert r.status_code == 200 and r.json()["next"] == "/redeem"
    assert "Your 500 free credits are in" in site.get("/redeem").text
