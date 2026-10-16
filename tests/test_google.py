"""Signing in with Google, the second way in: behind the same door as GitHub, one account per Google identity (its
`sub`, never its address), never the same row as a GitHub account, and the studies' repositories on the platform's
own GitHub account, whose token no run is ever given. Plus the landing page in front of the prompt page."""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path

import pytest

from rhweb import github, google, invites, pipeline

SITE = "https://stemma.example"
CID = "cid.apps.googleusercontent.com"


def id_token(claims: dict) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


@pytest.fixture
def google_login(monkeypatch):
    """Google's side, faked: the code is the person ("sub:email"), the token answers with the nonce the site sent."""
    sent = {}

    def exchange(cid, secret, code, redirect, verifier):
        assert redirect == f"{SITE}/auth/google/callback" and verifier
        sub, email = code.split(":")
        extra = sent.pop("extra", {})
        return id_token({"iss": "https://accounts.google.com", "aud": cid, "exp": time.time() + 600, "nonce": sent["nonce"],
                         "sub": sub, "email": email, "email_verified": True, "name": "Ada Lovelace", **extra})
    monkeypatch.setattr(google, "exchange", exchange)

    def go(client, who, email, **extra):
        loc = client.get("/auth/google", follow_redirects=False).headers["location"]
        q = dict(p.split("=", 1) for p in loc.split("?", 1)[1].split("&"))
        assert q["code_challenge_method"] == "S256" and q["scope"] == "openid+email+profile"
        sent["nonce"], sent["extra"] = q["nonce"], extra
        return client.get(f"/auth/google/callback?code={who}:{email}&state={q['state']}", follow_redirects=False)
    return go


@pytest.fixture
def site(make_client):
    def make(**more):
        c = make_client(**{"allowed_users": {"mihir-chauhan"}, "github_client_id": "id", "github_client_secret": "secret", "public_url": SITE,
                           "google_client_id": CID, "google_client_secret": "gsecret", "signup_credits": 500, "dev_login": False, **more})
        c.base_url = "https://testserver"
        return c
    return make


def invited(db, email="ada@example.org"):
    db.run("INSERT OR IGNORE INTO access_requests(email, idea, ts) VALUES (?,?,?)", (email, "", time.time()))
    token = invites.new_link()
    invites.issue_link(db, email, token, None)
    return token


def test_the_login_page_offers_github_first_then_google(site):
    c = site(signup_code=False)
    page = c.get("/login").text
    assert "Login with GitHub" in page and "Continue with Google" in page
    assert page.index("/auth/github") < page.index("/auth/google")
    off = site(signup_code=False, google_client_secret="")
    assert "Continue with Google" not in off.get("/login").text and off.get("/auth/google", follow_redirects=False).status_code == 404


def test_google_without_an_invitation_makes_nothing(site, google_login):
    c = site()
    assert google_login(c, "111", "stranger@gmail.com").headers["location"] == "/login?error=code_needed"
    db = c.app_ref.state.db
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == 0 and db.one("SELECT COUNT(*) AS n FROM ledger")["n"] == 0


def test_an_invitation_then_google_makes_one_account_found_by_its_sub(site, google_login):
    c = site()
    db, ledger = c.app_ref.state.db, c.app_ref.state.ledger
    c.get(f"/i/{invited(db)}")
    assert "Continue with Google" in c.get("/login").text
    assert google_login(c, "1001", "Ada.Lovelace@gmail.com").headers["location"] == "/"
    u = db.one("SELECT * FROM users")
    assert (u["login"], u["provider"], u["ext_id"], u["auth"], u["token_enc"]) == ("ada-lovelace--g", "google", "1001", "google", None)
    assert ledger.balance(u["id"]) == 500 and c.app_ref.state.can_run(u)
    c.get("/logout")
    # the same Google account with a new address is the same account; nothing more is given
    assert google_login(c, "1001", "ada@newmail.example").headers["location"] == "/"
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == 1 and ledger.balance(u["id"]) == 500
    # another Google account that once had that address is someone else, and needs its own invitation
    other = site()
    assert google_login(other, "2002", "Ada.Lovelace@gmail.com").headers["location"] == "/login?error=code_needed"


def test_a_google_login_is_never_a_github_account(site, google_login, monkeypatch):
    c = site()
    db = c.app_ref.state.db
    c.get(f"/i/{invited(db)}")
    google_login(c, "1001", "ada@gmail.com")
    assert security_login(db) == "ada--g"
    # GitHub never gives a login with "--"; if it ever did, the GitHub sign-in still does not land on the Google row
    monkeypatch.setattr(github, "oauth_exchange", lambda cid, secret, code, redirect: "tok")
    monkeypatch.setattr(github.GitHub, "user", lambda self: {"login": "ada--g", "name": "", "avatar_url": ""})
    gh = site()
    state = gh.get("/auth/github", follow_redirects=False).headers["location"].split("state=")[1].split("&")[0]
    r = gh.get(f"/auth/github/callback?code=x&state={state}", follow_redirects=False)
    assert r.status_code == 409 and db.one("SELECT token_enc, auth FROM users WHERE login='ada--g'") == {"token_enc": None, "auth": "google"}
    # and two Google accounts with the same name before "@" get two logins
    c2 = site()
    c2.get(f"/i/{invited(db, 'ada2@example.org')}")
    google_login(c2, "3003", "ada@company.example")
    assert {r["login"] for r in db.all("SELECT login FROM users")} == {"ada--g", "ada--g2"}


def security_login(db):
    return db.one("SELECT login FROM users")["login"]


@pytest.mark.parametrize("bad", [{"aud": "someone-else"}, {"iss": "https://evil.example"}, {"exp": 1}, {"nonce": "replayed"},
                                 {"email_verified": False}, {"sub": "../x"}])
def test_a_token_that_fails_a_check_signs_nobody_in(site, google_login, bad):
    c = site()
    db = c.app_ref.state.db
    c.get(f"/i/{invited(db)}")
    r = google_login(c, "1001", "ada@gmail.com", **bad)
    assert r.headers["location"] in ("/login?error=google", "/login?error=google_email")
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == 0


def test_the_callback_needs_this_browsers_state(site, google_login):
    c = site()
    for url in ("/auth/google/callback", "/auth/google/callback?code=1:a@b.c", "/auth/google/callback?code=1:a@b.c&state=guess"):
        assert c.get(url, follow_redirects=False).headers["location"] == "/login?error=google", url


def test_google_logins_are_github_safe_names():
    taken = {"ada--g"}
    assert google.google_login("Ada@x.com", taken.__contains__) == "ada--g2"
    assert google.google_login("..++@x.com", lambda n: False) == "user--g"
    long = google.google_login("a" * 80 + "@x.com", lambda n: False)
    from rhweb import security
    assert security.LOGIN.fullmatch(long) and len(long) <= 39


# ------------------------------------------------------------------ the repositories of an account without GitHub
class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


def test_hosted_repositories_are_private_and_named_after_the_person(monkeypatch):
    calls = []

    def post(url, headers=None, timeout=None, json=None):
        calls.append((url, json))
        if json["name"] == "ada--g-curriculum":
            return FakeResponse(422, {"message": "name already exists on this account"})
        return FakeResponse(201, {"full_name": f"stemma-pub/{json['name']}", "html_url": "u", "owner": {"login": "stemma-pub"}})
    monkeypatch.setattr(github.requests, "get", lambda url, headers=None, timeout=None: FakeResponse(200, {"type": "User"}))
    monkeypatch.setattr(github.requests, "post", post)
    gh = github.HostedGitHub("tok", "stemma-pub", "ada--g")
    repo = gh.create_repo("curriculum", "a study")
    assert repo["full_name"] == "stemma-pub/ada--g-curriculum-2"
    assert all(u.endswith("/user/repos") and j["private"] is True for u, j in calls)
    # an organisation: made under it
    monkeypatch.setattr(github.requests, "get", lambda url, headers=None, timeout=None: FakeResponse(200, {"type": "Organization"}))
    calls.clear()
    github.HostedGitHub("tok", "stemma-pub", "bob--g").create_repo("x")
    assert calls[0][0].endswith("/orgs/stemma-pub/repos")
    # a token of some other account is caught
    monkeypatch.setattr(github.requests, "post", lambda url, headers=None, timeout=None, json=None:
                        FakeResponse(201, {"full_name": "mallory/x", "owner": {"login": "mallory"}}))
    with pytest.raises(github.GitHubError):
        github.HostedGitHub("tok", "stemma-pub", "bob--g").create_repo("x")
    # only this person's repositories can be deleted through it
    monkeypatch.setattr(github.requests, "delete", lambda url, headers=None, timeout=None: FakeResponse(204, {}))
    assert gh.delete_repo("stemma-pub/ada--g-curriculum-2") and not gh.delete_repo("stemma-pub/bob--g-x") and not gh.delete_repo("other/ada--g-x")


def test_a_google_account_gets_the_hosted_account_and_its_token_is_never_a_runs(settings, resolver):
    from rhweb.app import create_app
    settings.hosted_github_owner, settings.hosted_github_token = "stemma-pub", "platform-token"
    app = create_app(settings, resolver=resolver)
    runner = app.state.runner
    gh = runner.github_for({"login": "ada--g", "provider": "google", "auth": "google", "token_enc": None})
    assert isinstance(gh, github.HostedGitHub) and gh.owner == "stemma-pub" and gh.login == "ada--g"
    settings.run_github = "token"
    runner.backend.uses_credential = True
    assert runner._credential("p1", gh, "stemma-pub/ada--g-x", {"login": "ada--g", "provider": "google"}) is None
    settings.hosted_github_token = ""
    assert create_app(settings, resolver=resolver).state.runner.github_for({"login": "ada--g", "provider": "google", "auth": "google"}) is None


def test_the_paper_of_a_google_account_names_no_github_account(tmp_path):
    tex = pipeline.author_tex("Stemma", "Ada Lovelace", pipeline.github_login({"login": "ada--g", "provider": "google"}), "https://github.com/stemma-pub/ada--g-x")
    assert "github.com/ada" not in tex and "\\url{https://github.com/stemma-pub/ada--g-x}" in tex
    assert "github.com/ada}" in pipeline.author_tex("Stemma", "Ada", pipeline.github_login({"login": "ada"}), None)


# ------------------------------------------------------------------ the landing page
def test_a_visitor_lands_on_the_landing_page_and_its_buttons_lead_to_the_prompt(client):
    home = client.get("/").text
    assert "Turn a question into a reviewed paper." in home and 'href="/new"' in home and 'id="seedform"' not in home
    assert 'id="seedform"' in client.get("/new").text
    assert 'id="seedform"' in client.get("/?error=short").text           # a message for the prompt page still reaches it
    assert 'id="seedform"' not in client.get("/?src=flyer").text            # any other address still lands on the landing page
    from conftest import sign_in
    sign_in(client)
    assert 'id="seedform"' in client.get("/").text                        # signed in: straight to the prompt


def test_deleting_a_google_account_deletes_its_hosted_repositories_and_nobody_elses(settings, resolver, google_login, monkeypatch):
    from fastapi.testclient import TestClient
    from rhweb.app import create_app
    for k, v in {"google_client_id": CID, "google_client_secret": "gsecret", "public_url": SITE, "dev_login": False, "signup_code": False,
                 "hosted_github_owner": "stemma-pub", "hosted_github_token": "platform-token"}.items():
        setattr(settings, k, v)
    gone = []
    monkeypatch.setattr(github.HostedGitHub, "delete_repo", lambda self, full: gone.append((self.login, full)) or True)
    app = create_app(settings, resolver=resolver)
    c = TestClient(app, base_url="https://testserver")
    google_login(c, "1001", "ada@gmail.com")
    db = app.state.db
    ada = db.one("SELECT id FROM users WHERE login='ada--g'")["id"]
    db.run("INSERT INTO users(login, auth, created) VALUES ('bob', 'github', 'now')")
    bob = db.one("SELECT id FROM users WHERE login='bob'")["id"]
    for pid, uid, full in (("a" * 12, ada, "stemma-pub/ada--g-one"), ("b" * 12, ada, None), ("c" * 12, bob, "bob/theirs")):
        db.run("INSERT INTO projects(id, user_id, seed, status, backend, created, updated, repo_full_name) VALUES (?,?,?,?,?,?,?,?)",
               (pid, uid, "a seed", "done", "mock", "now", "now", full))
    r = c.post("/api/account/delete", json={"confirm": "ada--g", "papers": {}}, headers={"origin": SITE})
    assert r.status_code == 200, r.text
    assert gone == [("ada--g", "stemma-pub/ada--g-one")]
    assert db.one("SELECT 1 AS x FROM users WHERE login='ada--g'") is None and db.one("SELECT 1 AS x FROM users WHERE login='bob'")
    # the freed login is not handed to the next person with that name before "@"
    c2 = TestClient(app, base_url="https://testserver")
    google_login(c2, "2002", "ada@work.example")
    assert db.one("SELECT login FROM users WHERE ext_id='2002'")["login"] == "ada--g2"
