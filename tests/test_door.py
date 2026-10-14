"""The door, tried from outside. Nobody gets an account, a GitHub token kept, or welcome credits without an
invitation of their own: not by going to GitHub directly, not by calling the callback, not with a link that
was used, ran out, was guessed or belongs to someone who already used it."""
from __future__ import annotations

import threading
import time

import pytest

from rhweb import gate, github, invitejob, invites

SITE = "https://stemma.example"
MAIL = {"mail_from": "Stemma <invites@stemma.example>", "mail_notify": "owner@example.org", "resend_api_key": "re_test"}


@pytest.fixture
def github_login(monkeypatch):
    monkeypatch.setattr(github, "oauth_exchange", lambda cid, secret, code, redirect: f"tok-{code}")
    monkeypatch.setattr(github.GitHub, "user", lambda self: {"login": self.token.removeprefix("tok-"), "name": "", "avatar_url": "",
                                                              "email": f"{self.token.removeprefix('tok-')}@elsewhere.example"})

    def go(client, login):
        state = client.get("/auth/github", follow_redirects=False).headers["location"].split("state=")[1].split("&")[0]
        return client.get(f"/auth/github/callback?code={login}&state={state}", follow_redirects=False)
    return go


@pytest.fixture
def site(make_client):
    def make(**more):
        c = make_client(**{"allowed_users": {"mihir-chauhan"}, "github_client_id": "id", "github_client_secret": "secret", "public_url": SITE,
                           "signup_credits": 500, "dev_login": False, **more})
        c.base_url = "https://testserver"
        return c
    return make


def invited(db, email="ada@example.org", t=None):
    """An invitation link for `email`, as the evening's run makes one. Returns the token of its link."""
    db.run("INSERT OR IGNORE INTO access_requests(email, idea, ts) VALUES (?,?,?)", (email, "", time.time()))
    token = invites.new_link()
    invites.issue_link(db, email, token, t)
    return token


def nothing_made(c, login):
    db, ledger = c.app_ref.state.db, c.app_ref.state.ledger
    assert db.one("SELECT 1 AS x FROM users WHERE login=?", (login,)) is None, "an account was made"
    assert db.one("SELECT COUNT(*) AS n FROM ledger")["n"] == 0, "credits were given"
    assert not c.app_ref.state.can_run({"login": login})
    assert c.get("/projects", follow_redirects=False).status_code in (401, 403, 303)        # and this browser is signed in as nobody


def test_github_without_an_invitation_makes_no_account_and_gives_no_credits(site, github_login):
    c = site()
    assert github_login(c, "stranger").headers["location"] == "/login?error=code_needed"
    nothing_made(c, "stranger")
    page = c.get("/login").text
    assert "Access code" in page and "/auth/github" not in page.split("Already have an account")[0]      # the first view offers the code, not GitHub


def test_the_callback_called_directly_makes_nothing(site, github_login):
    c = site()
    for url in ("/auth/github/callback", "/auth/github/callback?code=stranger", "/auth/github/callback?code=stranger&state=guess",
                "/auth/github/callback?code=stranger&state="):
        r = c.get(url, follow_redirects=False)
        assert r.status_code in (303, 400, 422) and r.headers.get("location", "/login?error=github").startswith("/login?error="), url
    nothing_made(c, "stranger")
    # a state that is real, but from another browser, with a pass in neither
    other = site()
    state = other.get("/auth/github", follow_redirects=False).headers["location"].split("state=")[1].split("&")[0]
    assert c.get(f"/auth/github/callback?code=stranger&state={state}", follow_redirects=False).headers["location"].startswith("/login?error=")
    nothing_made(c, "stranger")


def test_the_device_sign_in_is_behind_the_same_door(site, monkeypatch):
    c = site(github_client_secret="")                                        # only the code-based GitHub sign-in is left
    monkeypatch.setattr(github, "device_start", lambda cid, scopes="": {"device_code": "dev", "user_code": "ABCD-1234", "verification_uri": "https://github.com/login/device", "interval": 1})
    monkeypatch.setattr(github, "device_poll", lambda cid, code: {"access_token": "tok-stranger"})
    monkeypatch.setattr(github.GitHub, "user", lambda self: {"login": "stranger", "name": "", "avatar_url": ""})
    origin = {"origin": SITE}
    assert c.post("/auth/device/start", headers=origin, json={}).status_code == 200
    r = c.post("/auth/device/poll", headers=origin, json={})
    assert r.json()["status"] == "failed" and "access code" in r.json()["error"].lower()
    nothing_made(c, "stranger")


def test_an_invitation_link_then_github_makes_the_account_with_its_credits_once(site, github_login):
    c = site()
    db, ledger = c.app_ref.state.db, c.app_ref.state.ledger
    token = invited(db)
    opened = c.get(f"/i/{token}", follow_redirects=False)
    assert opened.status_code == 303 and opened.headers["location"] == "/login"
    assert opened.headers["cache-control"] == "no-store" and opened.headers["referrer-policy"] == "no-referrer"
    assert db.one("SELECT status FROM access_requests")["status"] == "invited"          # opening spends nothing: mail programs open links too
    assert "Invitation accepted" in c.get("/login").text and "Login with GitHub" in c.get("/login").text
    assert github_login(c, "ada").headers["location"] == "/"
    uid = db.one("SELECT id FROM users WHERE login='ada'")["id"]
    assert ledger.balance(uid) == 500 and db.one("SELECT COUNT(*) AS n FROM ledger WHERE user_id=?", (uid,))["n"] == 1
    assert db.one("SELECT status, login FROM access_requests") == {"status": "redeemed", "login": "ada"}
    assert c.app_ref.state.can_run({"login": "ada"}) and db.one("SELECT token_enc FROM users WHERE login='ada'")["token_enc"]
    for _ in range(3):                                                                  # signing out and in again gives nothing more
        c.get("/logout")
        assert github_login(c, "ada").headers["location"] == "/"
    assert ledger.balance(uid) == 500 and db.one("SELECT COUNT(*) AS n FROM ledger WHERE user_id=?", (uid,))["n"] == 1
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == 1


def test_a_used_link_opens_nothing_for_anyone_else(site, github_login):
    c = site()
    db = c.app_ref.state.db
    token = invited(db)
    c.get(f"/i/{token}")
    github_login(c, "ada")
    eve = site()
    again = eve.get(f"/i/{token}", follow_redirects=False)
    assert again.headers["location"] == "/login?error=code_link_used" and "already used" in eve.get(again.headers["location"]).text
    assert github_login(eve, "eve").headers["location"] == "/login?error=code_needed"
    nothing_made_for = eve.app_ref.state.db.one("SELECT 1 AS x FROM users WHERE login='eve'")
    assert nothing_made_for is None and eve.app_ref.state.db.one("SELECT COUNT(*) AS n FROM ledger")["n"] == 1      # ada's welcome row only


def test_one_link_makes_one_account_however_many_hold_it(site, github_login):
    """The link was forwarded: two people open it, both have the pass, both come back from GitHub. One gets in."""
    a, b = site(), site()
    db = a.app_ref.state.db
    token = invited(db)
    assert a.get(f"/i/{token}", follow_redirects=False).headers["location"] == "/login"
    assert b.get(f"/i/{token}", follow_redirects=False).headers["location"] == "/login"
    assert github_login(a, "ada").headers["location"] == "/"
    assert github_login(b, "eve").headers["location"] == "/login?error=code_taken"
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == 1 and db.one("SELECT COUNT(*) AS n FROM ledger")["n"] == 1
    assert db.one("SELECT login FROM access_requests")["login"] == "ada"                # the invitation is ada's now, whoever it was mailed to


def test_the_same_link_spent_at_the_same_instant_is_spent_once(settings):
    from rhweb.db import DB
    db = DB(settings.db_path)
    token = invited(db)
    wins = []
    go = threading.Barrier(12)

    def take(i):
        go.wait()
        if invites.redeem_hash(db, invites.link_digest(token), f"user{i}"):
            wins.append(i)
    threads = [threading.Thread(target=take, args=(i,)) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(wins) == 1 and db.one("SELECT COUNT(*) AS n FROM invited_users")["n"] == 1


def test_a_link_that_ran_out_or_was_made_up_opens_nothing(site, github_login):
    c = site()
    db = c.app_ref.state.db
    old = invited(db, t=time.time() - (invites.INVITE_DAYS + 1) * 86400)
    assert c.get(f"/i/{old}", follow_redirects=False).headers["location"] == "/login?error=code_link_expired"
    for forged in (invites.new_link(), old[:-1] + ("A" if old[-1] != "A" else "B"), "x" * 32, "..%2f..%2fetc%2fpasswd-----------", "a"):
        r = c.get(f"/i/{forged}", follow_redirects=False)
        assert r.status_code == 404 or r.headers["location"] in ("/login?error=code_link_wrong", "/login?error=code_locked"), forged
    assert github_login(c, "stranger").headers["location"] == "/login?error=code_needed"
    nothing_made(c, "stranger")
    assert db.one("SELECT status FROM access_requests")["status"] == "invited"          # and the real invitation was not touched


def test_guessing_links_and_codes_locks_the_address_out(site, github_login):
    c = site()
    db = c.app_ref.state.db
    token = invited(db)
    answers = [c.get(f"/i/{invites.new_link()}", follow_redirects=False).headers["location"] for _ in range(gate.PER_ADDRESS[0] + 2)]
    assert answers[:gate.PER_ADDRESS[0]] == ["/login?error=code_link_wrong"] * gate.PER_ADDRESS[0] and answers[-1] == "/login?error=code_locked"
    assert c.get(f"/i/{token}", follow_redirects=False).headers["location"] == "/login?error=code_locked"     # not even the right one, while locked
    assert c.post("/auth/code", data={"code": "abc-def"}, headers={"origin": SITE}, follow_redirects=False).headers["location"] == "/login?error=code_locked"


def test_a_pass_runs_out_and_a_made_up_session_is_no_pass(site, github_login, monkeypatch):
    c = site()
    db = c.app_ref.state.db
    token = invited(db)
    c.get(f"/i/{token}")
    real = time.time
    monkeypatch.setattr(gate.time, "time", lambda: real() + gate.PASS_S + 60)             # half an hour later
    assert github_login(c, "ada").headers["location"] == "/login?error=code_needed"
    monkeypatch.setattr(gate.time, "time", real)
    for door in ("yes", {"h": 1, "t": real()}, {"t": real()}, {"h": invites.link_digest(token)}, {"h": invites.link_digest(token), "t": "soon"}, None, 7):
        assert gate.held({"door": door}) is None, door
    nothing_made(c, "ada")


def test_the_github_account_need_not_have_the_invited_address_but_the_invitation_is_then_its_alone(site, github_login):
    """GitHub often hides a person's address, so the invitation is not matched on it: the link is what was sent to
    the invited address, and the first account that signs in with it owns it. A second account with the same
    link, whatever its address, gets nothing."""
    c = site()
    db = c.app_ref.state.db
    token = invited(db, "ada@example.org")
    c.get(f"/i/{token}")
    assert github_login(c, "ada-on-github").headers["location"] == "/"                   # her GitHub address is another one
    assert db.one("SELECT email, login, status FROM access_requests") == {"email": "ada@example.org", "login": "ada-on-github", "status": "redeemed"}
    other = site()
    other.get(f"/i/{token}")
    assert github_login(other, "ada@example.org".split("@")[0]).headers["location"] == "/login?error=code_needed"


def test_an_account_that_is_not_invited_cannot_buy_its_way_or_start_a_study(site, github_login):
    c = site(signup_code=False)                                                         # the door left open on purpose: an account, but no invitation
    github_login(c, "mallory")
    db, ledger = c.app_ref.state.db, c.app_ref.state.ledger
    uid = db.one("SELECT id FROM users WHERE login='mallory'")["id"]
    assert ledger.balance(uid) == 0 and db.one("SELECT token_enc FROM users WHERE id=?", (uid,))["token_enc"] is None
    assert c.post("/api/projects", json={"seed": "Does a curriculum help a small transformer learn?"}, headers={"origin": SITE}).status_code == 403


def test_the_evenings_link_is_what_the_door_takes(site, github_login, monkeypatch):
    """End to end: a request, the evening's run, the mail's own link, GitHub, an account with its credits."""
    sent = []

    class Answer:
        status_code = 200
    monkeypatch.setattr("rhweb.mail.requests.post", lambda url, json=None, headers=None, timeout=None: (sent.append(json), Answer())[1])
    c = site(**MAIL)
    db, s, mailer = c.app_ref.state.db, c.app_ref.state.settings, c.app_ref.state.mailer
    assert c.post("/access", data={"email": "ada@example.org", "idea": "x"}, headers={"origin": SITE}, follow_redirects=False).status_code == 303
    done = invitejob.run(db, mailer, s, "2026-10-13")
    assert done["sent"] == ["ada@example.org"]
    mail = next(m for m in sent if m["to"] == ["ada@example.org"] and "Start Researching" in m["text"])
    link = mail["text"].split("Start Researching:\n")[1].split("\n")[0]
    assert link.startswith(f"{SITE}/i/") and link in mail["html"] and "Start Researching" in mail["html"]
    assert c.get(link.removeprefix(SITE), follow_redirects=False).headers["location"] == "/login"
    assert github_login(c, "ada").headers["location"] == "/"
    uid = db.one("SELECT id FROM users WHERE login='ada'")["id"]
    assert c.app_ref.state.ledger.balance(uid) == 500


def test_an_account_from_before_the_door_opens_its_link_signed_in(site, github_login):
    """It could sign in and could not start studies. Its invitation is spent by it, where it is; a second such
    account with the same link gets nothing, and the link's token is in no log line."""
    c = site()
    db, ledger = c.app_ref.state.db, c.app_ref.state.ledger
    for login in ("old-timer", "other-old"):
        db.run("INSERT INTO users(login, auth, created) VALUES (?,?,?)", (login, "github", "2026-10-01T00:00:00Z"))
    token = invited(db)
    assert github_login(c, "old-timer").headers["location"] == "/" and not c.app_ref.state.can_run({"login": "old-timer"})
    uid = db.one("SELECT id FROM users WHERE login='old-timer'")["id"]
    assert ledger.balance(uid) == 0
    assert c.get(f"/i/{token}", follow_redirects=False).headers["location"] == "/auth/github"     # once more through GitHub, for the token a study needs
    assert c.app_ref.state.can_run({"login": "old-timer"}) and ledger.balance(uid) == 500
    assert db.one("SELECT status, login FROM access_requests") == {"status": "redeemed", "login": "old-timer"}
    assert c.get(f"/i/{token}", follow_redirects=False).headers["location"] == "/"                 # in already: nothing more happens
    assert ledger.balance(uid) == 500
    other = site()
    github_login(other, "other-old")
    assert other.get(f"/i/{token}", follow_redirects=False).headers["location"] == "/invite?error=code"
    assert not other.app_ref.state.can_run({"login": "other-old"})


def test_the_links_token_is_in_no_log_line(site, github_login, caplog):
    c = site()
    token = invited(c.app_ref.state.db)
    with caplog.at_level("DEBUG"):
        c.get(f"/i/{token}")
        c.get(f"/i/{invites.new_link()}")
        github_login(c, "ada")
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("rhweb"))       # the site's own lines (the test client logs its requests too)
    assert token not in ours and "invitation_link_ok" in ours and "invitation_link_refused" in ours
