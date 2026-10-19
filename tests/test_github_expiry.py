"""A GitHub sign-in that has expired or was revoked is found out before a study is made or started, not when its
repository cannot be created: the token is dropped, the account's sessions end and the person signs in with GitHub
again (and lands back where they were). A token that dies while a study waits or runs ends that run with a plain
"sign in with GitHub again", nothing charged. Google and email accounts, whose repositories are the platform's,
never meet this gate."""
from __future__ import annotations

import time

import pytest

from conftest import confirmed, wait_for
from rhweb import github
from test_google import CID, google_login  # noqa: F401  (the fixture)

SITE = "https://stemma.example"
J = {"origin": SITE}
SEED = "Does heavy-ball momentum help on badly conditioned least squares problems?"


class FakeResponse:
    def __init__(self, status, body=None, headers=None, text=None):
        self.status_code, self._body, self.headers = status, body or {}, headers or {}
        self.text = text if text is not None else str(self._body)

    def json(self):
        return self._body


@pytest.fixture
def gh_state(monkeypatch):
    """GitHub, faked by token: the OAuth `code` is the login and the token is `tok-<login>-<n>`; a revoked token is
    refused (401) by /user and by repository creation, as GitHub does."""
    st = {"revoked": set(), "user_calls": 0, "created": [], "n": 0}

    def exchange(cid, secret, code, redirect):
        st["n"] += 1
        return f"tok-{code}-{st['n']}"

    def user(self):
        st["user_calls"] += 1
        if self.token in st["revoked"]:
            raise github.GitHubAuthError("GitHub /user returned 401")
        return {"login": self.token.split("-")[1], "name": "", "avatar_url": ""}

    def create_repo(self, name, description="", private=True):
        if self.token in st["revoked"]:
            raise github.GitHubAuthError("could not create repository: GitHub refused the sign-in (401)")
        st["created"].append(name)
        return {"full_name": f"grace/{name}", "html_url": f"https://github.com/grace/{name}"}

    monkeypatch.setattr(github, "oauth_exchange", exchange)
    monkeypatch.setattr(github.GitHub, "user", user)
    monkeypatch.setattr(github.GitHub, "create_repo", create_repo)
    monkeypatch.setattr(github.GitHub, "mirror", lambda self, ws, url, expected=None, branch="main":
                        {"sha": None, "pushed": True, "tampered": False, "rejected": None, "moved_back": None, "restored": False, "other_branches": []})
    return st


@pytest.fixture
def site(settings, resolver, gh_state):
    """The site with its real GitHub client per account (the token in the database), not a stand-in."""
    from fastapi.testclient import TestClient

    from rhweb.app import create_app
    for k, v in {"github_client_id": "id", "github_client_secret": "secret", "public_url": SITE, "signup_credits": 5000,
                 "dev_login": False}.items():
        setattr(settings, k, v)
    app = create_app(settings, resolver=resolver)
    c = TestClient(app, base_url="https://testserver")
    c.app_ref = app
    return c


def sign_in(c, login="grace"):
    state = c.get("/auth/github", follow_redirects=False).headers["location"].split("state=")[1].split("&")[0]
    return c.get(f"/auth/github/callback?code={login}&state={state}", follow_redirects=False)


def token_of(c, login="grace"):
    from cryptography.fernet import Fernet
    u = c.app_ref.state.db.one("SELECT token_enc FROM users WHERE login=?", (login,))
    return Fernet(c.app_ref.state.settings.token_key.encode()).decrypt(u["token_enc"].encode()).decode() if u["token_enc"] else None


def revoke(c, st, login="grace"):
    st["revoked"].add(token_of(c, login))


def to_approval(c, pid):
    s = wait_for(c, pid, {"awaiting_answers"})
    answers = {q["id"]: q["options"][0] for q in s["questions"]["questions"]}
    assert c.post(f"/api/projects/{pid}/answers", json={"answers": answers}, headers=J).status_code == 200
    return wait_for(c, pid, {"awaiting_approval"})


# ------------------------------------------------------------------ up front: before a study exists
def test_a_revoked_token_is_caught_when_a_study_is_created_and_the_person_signs_in_again(site, gh_state):
    assert sign_in(site).status_code == 303
    revoke(site, gh_state)
    r = site.post("/api/projects", json={"seed": SEED}, headers=J)
    assert r.status_code == 401 and r.json()["login"] == "/login?error=github_expired"
    assert "Sign in with GitHub again" in r.json()["error"]
    db = site.app_ref.state.db
    assert db.one("SELECT COUNT(*) AS n FROM projects")["n"] == 0                 # nothing was made
    assert token_of(site) is None                                                  # the dead token is gone
    assert db.one("SELECT COUNT(*) AS n FROM sessions")["n"] == 0                 # and every session of the account
    assert site.get("/projects", follow_redirects=False).status_code == 303       # signed out
    page = site.get("/login?error=github_expired").text
    assert "Your GitHub sign-in has expired or was revoked. Sign in with GitHub again" in page
    # signing in again gives a new token, and studies can be made
    sign_in(site)
    assert token_of(site) and token_of(site) not in gh_state["revoked"]
    assert site.post("/api/projects", json={"seed": SEED}, headers=J).status_code == 200


def test_the_home_page_form_with_a_revoked_token_keeps_the_idea_and_starts_it_after_signing_in_again(site, gh_state):
    sign_in(site)
    revoke(site, gh_state)
    r = site.post("/start", data={"seed": SEED}, headers=J, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?error=github_expired"
    assert "Your seed is saved" in site.get("/login?error=github_expired").text
    r = sign_in(site)
    assert r.headers["location"].startswith("/p/")                                # the saved idea became the study
    assert site.app_ref.state.db.one("SELECT seed FROM projects")["seed"] == SEED


def test_a_working_token_is_checked_with_github_and_passes(site, gh_state):
    sign_in(site)
    before = gh_state["user_calls"]
    assert site.post("/api/projects", json={"seed": SEED}, headers=J).status_code == 200
    assert gh_state["user_calls"] == before + 1                                    # GET /user, once, before the study is made


def test_github_that_cannot_be_reached_does_not_hold_the_person_up(site, gh_state, monkeypatch):
    sign_in(site)
    monkeypatch.setattr(github.GitHub, "user", lambda self: (_ for _ in ()).throw(github.GitHubError("GitHub /user returned 502")))
    assert site.post("/api/projects", json={"seed": SEED}, headers=J).status_code == 200
    assert token_of(site)                                                          # kept: GitHub did not refuse it


# ------------------------------------------------------------------ at the start of the run
def test_a_token_revoked_before_the_run_is_started_blocks_the_start_with_nothing_held(site, gh_state):
    sign_in(site)
    pid = site.post("/api/projects", json={"seed": SEED}, headers=J).json()["id"]
    to_approval(site, pid)
    ledger, uid = site.app_ref.state.ledger, site.app_ref.state.db.one("SELECT id FROM users")["id"]
    before = ledger.balance(uid)
    revoke(site, gh_state)
    r = site.post(f"/api/projects/{pid}/start", json=confirmed(site, pid), headers=J)
    assert r.status_code == 401 and r.json()["login"] == "/login?error=github_expired"
    assert ledger.balance(uid) == before and gh_state["created"] == []
    db = site.app_ref.state.db
    assert db.project(pid)["status"] == "awaiting_approval"
    # back to the study after signing in again, and it starts
    assert sign_in(site).headers["location"] == f"/p/{pid}"
    assert site.post(f"/api/projects/{pid}/start", json=confirmed(site, pid), headers=J).status_code == 200
    s = wait_for(site, pid, {"done", "failed"}, timeout=420)
    assert gh_state["created"] and "GitHub" not in (s["error"] or "")


# ------------------------------------------------------------------ in the middle: the token dies after the start
def test_a_token_that_dies_while_the_run_waits_ends_it_with_a_sign_in_prompt_not_a_raw_failure(site, gh_state, monkeypatch):
    sign_in(site)
    pid = site.post("/api/projects", json={"seed": SEED}, headers=J).json()["id"]
    to_approval(site, pid)
    db, ledger = site.app_ref.state.db, site.app_ref.state.ledger
    uid = db.one("SELECT id FROM users")["id"]
    before = ledger.balance(uid)
    # the start's check passes; GitHub refuses the token a moment later, when the repository is made
    checks = iter([True])
    monkeypatch.setattr(github.GitHub, "check", lambda self: next(checks, None))
    tok = token_of(site)
    real = github.GitHub.create_repo

    def refuse_then(self, name, description="", private=True):
        gh_state["revoked"].add(tok)
        return real(self, name, description, private)
    monkeypatch.setattr(github.GitHub, "create_repo", refuse_then)
    assert site.post(f"/api/projects/{pid}/start", json=confirmed(site, pid), headers=J).status_code == 200
    s = wait_for(site, pid, {"failed"})
    assert "Your GitHub sign-in has expired or was revoked" in s["error"] and "Sign in with GitHub again" in s["error"]
    assert "401" not in s["error"] and "could not create repository" not in s["error"]
    assert "Nothing was charged" in s["error"] and ledger.balance(uid) == before
    assert token_of(site) is None                                                  # dropped: the next start asks for a sign-in
    # the study page says so and offers the sign-in, which comes back here
    blocked = s["start_blocked"]
    assert blocked["reason"] == "github_login" and blocked["login"] == f"/login?error=github_expired&next=/p/{pid}"
    page = site.get(blocked["login"], follow_redirects=False)
    assert page.status_code == 200 and "Sign in with GitHub again" in page.text  # signed in, but GitHub must be signed in to again
    assert sign_in(site).headers["location"] == f"/p/{pid}"
    assert (site.get(f"/api/projects/{pid}").json().get("start_blocked") or {}).get("reason") != "github_login"


def test_a_study_queued_before_its_token_was_dropped_fails_with_the_sign_in_prompt(site, gh_state):
    sign_in(site)
    pid = site.post("/api/projects", json={"seed": SEED}, headers=J).json()["id"]
    to_approval(site, pid)
    runner, db = site.app_ref.state.runner, site.app_ref.state.db
    runner.forget_github(db.one("SELECT id FROM users")["id"])                    # (another run found it refused meanwhile)
    runner.start(pid, confirmed(site, pid)["confirm_credits"])                     # (already past the start's own check)
    s = wait_for(site, pid, {"failed", "done"})
    assert s["status"] == "failed" and "Sign in with GitHub again" in s["error"] and "Nothing was charged" in s["error"]


# ------------------------------------------------------------------ Google and email accounts
@pytest.fixture
def google_site(settings, resolver, gh_state, google_login):
    from fastapi.testclient import TestClient

    from rhweb.app import create_app
    for k, v in {"github_client_id": "id", "github_client_secret": "secret", "public_url": SITE, "signup_credits": 5000, "dev_login": False,
                 "google_client_id": CID, "google_client_secret": "gsecret", "hosted_github_owner": "stemma-pub",
                 "hosted_github_token": "platform-token"}.items():
        setattr(settings, k, v)
    app = create_app(settings, resolver=resolver)
    c = TestClient(app, base_url="https://testserver")
    c.app_ref = app
    assert google_login(c, "1001", "ada@gmail.com").status_code == 303
    return c


def test_a_google_account_never_meets_the_github_gate(google_site, gh_state, monkeypatch):
    made = []
    monkeypatch.setattr(github.HostedGitHub, "create_repo", lambda self, name, description="", private=True:
                        made.append(name) or {"full_name": f"stemma-pub/ada--g-{name}", "html_url": f"https://github.com/stemma-pub/ada--g-{name}"})
    before = gh_state["user_calls"]
    pid = google_site.post("/api/projects", json={"seed": SEED}, headers=J)
    assert pid.status_code == 200, pid.text
    pid = pid.json()["id"]
    s = to_approval(google_site, pid)
    assert (s.get("start_blocked") or {}).get("reason") != "github_login"
    assert google_site.post(f"/api/projects/{pid}/start", json=confirmed(google_site, pid), headers=J).status_code == 200
    wait_for(google_site, pid, {"done", "failed"}, timeout=420)
    assert made and gh_state["user_calls"] == before                               # nobody asked GitHub about this person


def test_a_hosted_repository_refused_is_the_sites_problem_not_the_persons(google_site, monkeypatch):
    monkeypatch.setattr(github.HostedGitHub, "create_repo", lambda self, name, description="", private=True:
                        (_ for _ in ()).throw(github.GitHubAuthError("could not create repository: GitHub refused the sign-in (401)")))
    pid = google_site.post("/api/projects", json={"seed": SEED}, headers=J).json()["id"]
    to_approval(google_site, pid)
    assert google_site.post(f"/api/projects/{pid}/start", json=confirmed(google_site, pid), headers=J).status_code == 200
    s = wait_for(google_site, pid, {"failed", "done"})
    assert s["status"] == "failed" and "on our side" in s["error"] and "Sign in with GitHub" not in s["error"]
    assert (s.get("start_blocked") or {}).get("reason") != "github_login"
    assert google_site.get("/projects", follow_redirects=False).status_code == 200      # still signed in


# ------------------------------------------------------------------ the GitHub client
def test_github_answers_are_read_as_refused_or_not(monkeypatch):
    r = github._refused
    assert r(FakeResponse(401)) and r(FakeResponse(403, text="Bad credentials"))
    assert not r(FakeResponse(403, headers={"x-ratelimit-remaining": "0"})) and not r(FakeResponse(403, text="API rate limit exceeded"))
    assert not r(FakeResponse(422)) and not r(FakeResponse(500))
    calls = []
    monkeypatch.setattr(github.requests, "get", lambda url, headers=None, timeout=None: calls.append(url) or FakeResponse(401))
    assert github.GitHub("t").check() is False
    monkeypatch.setattr(github.requests, "get", lambda url, headers=None, timeout=None: FakeResponse(200, {"login": "grace"}))
    assert github.GitHub("t").check() is True
    def down(*a, **k):
        raise github.requests.ConnectionError("down")
    monkeypatch.setattr(github.requests, "get", down)
    assert github.GitHub("t").check() is None
    monkeypatch.setattr(github.requests, "post", lambda url, headers=None, timeout=None, json=None: FakeResponse(401, text="Bad credentials"))
    with pytest.raises(github.GitHubAuthError):
        github.GitHub("t").create_repo("x")
    monkeypatch.setattr(github.requests, "post", lambda url, headers=None, timeout=None, json=None: FakeResponse(500, text="oops"))
    with pytest.raises(github.GitHubError) as e:
        github.GitHub("t").create_repo("x")
    assert not isinstance(e.value, github.GitHubAuthError)


def test_an_expiring_token_keeps_its_life_and_a_refused_renewal_means_signing_in_again(monkeypatch):
    tok = github.oauth_token({"access_token": "ghu_x", "expires_in": 28800, "refresh_token": "ghr_y"})
    assert tok == "ghu_x" and tok.refresh_token == "ghr_y" and 28000 < tok.expires_at - time.time() <= 28800
    plain = github.oauth_token({"access_token": "gho_z"})
    assert plain.expires_at is None and plain.refresh_token is None
    monkeypatch.setattr(github.requests, "post", lambda url, headers=None, timeout=None, data=None: FakeResponse(200, {"error": "bad_refresh_token"}))
    with pytest.raises(github.GitHubAuthError):
        github.refresh("id", "secret", "ghr_y")
    monkeypatch.setattr(github.requests, "post", lambda url, headers=None, timeout=None, data=None: FakeResponse(503))
    with pytest.raises(github.GitHubError) as e:
        github.refresh("id", "secret", "ghr_y")
    assert not isinstance(e.value, github.GitHubAuthError)


def test_an_expired_token_is_renewed_or_the_person_signs_in_again(site, gh_state, monkeypatch):
    """GitHub App user tokens run out (expires_at); the site renews one with its refresh token, and when GitHub will
    not, the token is dropped and the next start asks for a sign-in."""
    def exchange(cid, secret, code, redirect):
        return github.oauth_token({"access_token": f"tok-{code}-old", "expires_in": 1, "refresh_token": "r1"})
    monkeypatch.setattr(github, "oauth_exchange", exchange)
    sign_in(site)
    db = site.app_ref.state.db
    u = db.one("SELECT * FROM users WHERE login='grace'")
    assert u["token_expires"] and u["refresh_enc"]
    db.run("UPDATE users SET token_expires=? WHERE id=?", (time.time() - 10, u["id"]))
    monkeypatch.setattr(github, "refresh", lambda cid, secret, ref: github.oauth_token(
        {"access_token": "tok-grace-new", "expires_in": 28800, "refresh_token": "r2"}))
    assert site.post("/api/projects", json={"seed": SEED}, headers=J).status_code == 200
    assert token_of(site) == "tok-grace-new"
    # GitHub's token endpoint down: the old token and refresh token stay, the person stays signed in and is not held up
    db.run("UPDATE users SET token_expires=? WHERE id=?", (time.time() - 10, u["id"]))
    monkeypatch.setattr(github, "refresh", lambda cid, secret, ref: (_ for _ in ()).throw(github.GitHubError("GitHub could not renew the sign-in now (503)")))
    assert site.post("/api/projects", json={"seed": SEED}, headers=J).status_code == 200
    assert token_of(site) == "tok-grace-new" and db.one("SELECT refresh_enc FROM users WHERE id=?", (u["id"],))["refresh_enc"]
    assert site.get("/projects", follow_redirects=False).status_code == 200
    monkeypatch.setattr(github, "refresh", lambda cid, secret, ref: (_ for _ in ()).throw(github.GitHubAuthError("refused")))
    r = site.post("/api/projects", json={"seed": SEED}, headers=J)
    assert r.status_code == 401 and r.json()["login"] == "/login?error=github_expired" and token_of(site) is None
