"""The second red-team round (findings/billing.md, authz.md, inject.md), kept as tests. Each test is
named for the finding it closes: BL-* money and availability, AZ-* sign-in and sessions, IN-* text and
files that a model or a stranger wrote."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import xml.dom.minidom
from pathlib import Path

import pytest

from conftest import confirmed, needs_tex, sign_in, wait_for

SEED = "Does heavy-ball momentum help gradient descent on badly conditioned least squares?"
ESC = "\x1b[31mRED\x1b[0m\x07"


@pytest.fixture
def github_users(monkeypatch):
    """A stand-in for GitHub's sign-in: the OAuth `code` is the login to sign in as."""
    from rhweb import github
    monkeypatch.setattr(github, "oauth_authorize_url", lambda cid, redirect, state, scopes=github.SCOPES: f"/gh?state={state}&redirect={redirect}")
    monkeypatch.setattr(github, "oauth_exchange", lambda cid, secret, code, redirect: f"tok-{code}")
    monkeypatch.setattr(github.GitHub, "user", lambda self: {"login": self.token[4:], "name": "Some One", "avatar_url": None})

    def sign_in_as(client, login):
        state = client.get("/auth/github", follow_redirects=False).headers["location"].split("state=")[1].split("&")[0]
        return client.get(f"/auth/github/callback?code={login}&state={state}", follow_redirects=False)
    return sign_in_as


@pytest.fixture
def site(make_client, github_users):
    def make(**overrides):
        return make_client(github_client_id="cid", github_client_secret="csecret", **overrides)
    return make


def to_approval(client, seed=SEED):
    pid = client.post("/api/projects", json={"seed": seed}).json()["id"]
    s = wait_for(client, pid, {"awaiting_answers"})
    answers = {q["id"]: q["options"][0] for q in s["questions"]["questions"]}
    assert client.post(f"/api/projects/{pid}/answers", json={"answers": answers}).status_code == 200
    wait_for(client, pid, {"awaiting_approval"})
    return pid


def add_paper(db, n=1, title="A study of momentum", abstract="An abstract.", authors=None, repo_url="https://github.com/ada/study", citations=None,
              status="submitted", **more):
    pid = f"lib-2610-{n:05d}"
    stamp = f"2026-10-01T00:00:{n:02d}Z"
    row = {"id": pid, "title": title, "abstract": abstract, "authors": json.dumps(authors or [{"name": "Ada Person", "github": "ada"}]),
           "field": "machine-learning", "subfield": "", "keywords": json.dumps(["momentum"]), "venue": "ieee-icra", "license": "CC-BY-4.0",
           "repo_url": repo_url, "commit_sha": "a" * 40, "metrics": json.dumps([]), "citations": json.dumps(citations or []),
           "provenance": json.dumps({"runs_ok": 9, "runs_failed": 0, "seeds_per_system_min": 3, "compute_seconds": 12.0,
                                     "citations_verified": 2, "citations_cited": 2}), "ai": json.dumps({"backend": "model", "origin": "user"}), "limitations": "", "status": status,
           "version": 1, "round": 1, "published_at": stamp, "updated_at": stamp, **more}
    db.run(f"INSERT INTO papers({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))
    return pid


def ledger_rows(db, pid):
    return [(r["kind"], r["delta"]) for r in db.all("SELECT kind, delta FROM ledger WHERE project_id=? ORDER BY id", (pid,))]


# ====================================================================== BL-1: a stopped run is not a free ride
def test_bl1_the_model_work_is_paid_for_once_it_was_done_and_not_before():
    from rhweb import billing
    assert billing.actual("cpu", 30) == 1                                           # never reached the agent
    assert billing.actual("cpu", 30, 0.0) == 1                                      # reached it, no tokens yet
    assert billing.actual("cpu", 3000, 1.5, mult=1.0) == 150 + 17                   # stopped late: the work is paid for
    assert billing.actual("cpu", 30, 1.5, mult=1.0) == 150 + 1
    assert billing.actual("cpu", 30, 1.5) == billing.model_credits(1.5) + 1 == 50 + 1      # (at the default third of list)


def test_bl1_a_run_stopped_while_the_agent_works_pays_its_tokens_and_one_stopped_in_the_queue_pays_nothing(client, monkeypatch):
    from rhweb import billing
    from rhweb.agent.backends import Cancelled
    sign_in(client)
    runner, db, ledger = client.app_ref.state.runner, client.app_ref.state.db, client.app_ref.state.ledger
    pid = to_approval(client)
    uid, est = db.project(pid)["user_id"], db.project(pid)["est_credits"]
    before = ledger.balance(uid)

    # --- stopped while it waits for the machine: nothing was done, nothing is charged
    runner.slots.acquire()
    try:
        assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
        assert ledger.balance(uid) == before - est
        assert client.post(f"/api/projects/{pid}/cancel", json={}).status_code == 200
    finally:
        runner.slots.release()
    assert runner.wait_idle(60)
    assert db.project(pid)["status"] == "cancelled" and ledger.balance(uid) == before
    assert ledger_rows(db, pid) == [("hold", -est), ("release", est)]

    # --- stopped while the author agent is at work, after it used $1.50 of tokens: those are owed
    at_work = threading.Event()

    def working(ctx):
        from rhweb.agent.backends import report_meter
        report_meter(ctx, 1.5, final=True)
        at_work.set()
        while not ctx.cancel.is_set():
            time.sleep(0.02)
        raise Cancelled("cancelled")

    monkeypatch.setattr(runner.backend, "run", working)
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    assert at_work.wait(120)
    assert client.post(f"/api/projects/{pid}/cancel", json={}).status_code == 200
    state = wait_for(client, pid, {"cancelled"})
    assert runner.wait_idle(60)
    fee = billing.model_credits(1.5)            # $1.50 of tokens at list price, at the configured share
    assert state["charged_credits"] == fee + 1 == db.project(pid)["charged_credits"]
    assert ledger_rows(db, pid)[2:] == [("hold", -est), ("release", est), ("charge", -(fee + 1))]
    assert ledger.balance(uid) == before - fee - 1 >= 0
    assert ledger.settle(uid, pid, 999) == 0 and ledger.balance(uid) == before - fee - 1       # settling twice changes nothing


def test_bl1_a_run_stopped_before_the_agent_used_tokens_pays_compute_only(client, monkeypatch):
    from rhweb.agent.backends import Cancelled
    sign_in(client)
    runner, db = client.app_ref.state.runner, client.app_ref.state.db
    pid = to_approval(client)
    at_work = threading.Event()

    def working(ctx):
        from rhweb.agent.backends import report_meter
        report_meter(ctx, 0.0, final=True)
        at_work.set()
        while not ctx.cancel.is_set():
            time.sleep(0.02)
        raise Cancelled("cancelled")

    monkeypatch.setattr(runner.backend, "run", working)
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    assert at_work.wait(120)
    client.post(f"/api/projects/{pid}/cancel", json={})
    assert wait_for(client, pid, {"cancelled"})["charged_credits"] == 1 and runner.wait_idle(60)
    assert ledger_rows(db, pid)[-1] == ("charge", -1)


def test_bl1_starts_and_restarts_are_counted_per_day(site, github_users):
    c = site(daily_starts=2, daily_studies=0, max_active_studies=0)
    github_users(c, "mallory")
    runner, db = c.app_ref.state.runner, c.app_ref.state.db
    pid = to_approval(c)
    runner.slots.acquire()                      # the machine is busy: every start below waits in the queue
    try:
        codes = []
        for _ in range(4):
            r = c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid))
            codes.append(r.status_code)
            c.post(f"/api/projects/{pid}/cancel", json={})
        assert codes == [200, 200, 429, 429] and "limit of 2" in r.json()["error"]
    finally:
        runner.slots.release()
    assert runner.wait_idle(60)
    assert sum(d for _, d in ledger_rows(db, pid)) == 0                 # nothing ran: every hold came back
    # a start that is refused for another reason (not enough credits) does not use up the day's starts
    c2 = site(daily_starts=1, daily_studies=0, max_active_studies=0, signup_credits=10)
    github_users(c2, "alice")
    pid2 = to_approval(c2)
    assert [c2.post(f"/api/projects/{pid2}/start", json=confirmed(c2, pid2)).status_code for _ in range(3)] == [402, 402, 402]
    assert c2.app_ref.state.db.one("SELECT COUNT(*) AS n FROM quota_events WHERE kind='start'")["n"] == 2      # mallory's two


def test_bl1_two_settlements_at_once_release_the_hold_once(settings):
    from rhweb import billing
    from rhweb.db import DB, now
    db = DB(settings.db_path)
    db.run("INSERT INTO users(login, auth, created) VALUES ('u', 'dev', ?)", (now(),))
    ledger = billing.Ledger(db)
    ledger.add(1, 500, "grant")
    ledger.hold(1, "p1", 152)
    gate, charged = threading.Barrier(12), []
    threads = [threading.Thread(target=lambda: (gate.wait(), charged.append(ledger.settle(1, "p1", 151)))) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(charged) == [0] * 11 + [151] and ledger.balance(1) == 500 - 151
    assert [k for k, _ in ledger_rows(db, "p1")] == ["hold", "release", "charge"]


# ====================================================================== BL-2: costly public answers are built once
def test_bl2_a_flood_of_one_costly_answer_builds_it_once():
    from rhweb.security import Kept
    kept, built, gate = Kept(30), [], threading.Barrier(40)

    def make():
        built.append(1)
        time.sleep(0.2)
        return "answer"

    got = []
    threads = [threading.Thread(target=lambda: (gate.wait(), got.append(kept.get("k", make)))) for _ in range(40)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert got == ["answer"] * 40 and len(built) == 1
    short = Kept(0.05)
    assert [short.get("k", lambda: time.monotonic()) for _ in range(2)][0] == short.get("k", lambda: 0)
    time.sleep(0.08)
    assert short.get("k", lambda: "new") == "new"                       # ended by time, and only by time
    assert Kept(0).get("k", lambda: 1) == 1 and Kept(0).get("k", lambda: 2) == 2
    small = Kept(30, size=4)
    for i in range(50):                                                 # keys a stranger can vary never grow the store
        small.get(("host", i), lambda: i)
    assert len(small.items) <= 4

    def broken():
        raise RuntimeError("no")
    with pytest.raises(RuntimeError):
        kept.get("bad", broken)
    assert kept.get("bad", lambda: "fine") == "fine"                    # a failed build is not kept, and does not jam the key


def test_bl2_the_public_endpoints_use_the_short_lived_store(make_client, monkeypatch):
    from rh import knowledge
    from rhweb import library, ontology
    c = make_client(cache_ttl=30)
    db = c.app_ref.state.db
    add_paper(db, 1)
    calls = {"index": 0, "registry": 0, "list": 0}
    real_index, real_load, real_list = ontology._build_index, knowledge.load_all, library.list_papers
    ontology.page_ids()                         # the tree itself is read once per process, whatever the store does

    def counted(name, fn):
        def run(*a, **k):
            calls[name] += 1
            return fn(*a, **k)
        return run

    monkeypatch.setattr(ontology, "_build_index", counted("index", real_index))
    monkeypatch.setattr(knowledge, "load_all", counted("registry", real_load))
    first = {}
    paths = ("/api/v1/ontology", "/api/v1/registry", "/api/v1/fields", "/feed.atom", "/feed.json", "/sitemap.xml", "/llms.txt",
             "/llms-full.txt", "/how", "/fields", "/api/v1/ontology/physical-sciences")
    for path in paths:
        r = c.get(path)
        assert r.status_code == 200, path
        first[path] = r.content
    assert calls["index"] == 1 and calls["registry"] == 1
    monkeypatch.setattr(library, "list_papers", counted("list", real_list))
    for _ in range(5):
        for path in paths:
            r = c.get(path)
            assert r.status_code == 200 and (r.content == first[path] or path in ("/how", "/fields")), path      # pages carry a nonce
    assert calls == {"index": 1, "registry": 1, "list": 0}             # 55 more requests: nothing was built again
    assert c.get("/api/v1/registry").headers["access-control-allow-origin"] == "*"
    assert c.get("/feed.atom").headers["content-type"].startswith("application/atom+xml")
    assert c.get("/llms.txt").headers["content-type"] == "text/markdown; charset=utf-8"
    assert c.get("/feed.json").headers["content-type"] == "application/feed+json"
    # links are written for the address asked: another Host is another entry, not a poisoned one
    assert b"http://other.example/" in c.get("/sitemap.xml", headers={"host": "other.example"}).content
    assert b"other.example" not in c.get("/sitemap.xml").content
    # with the store switched off (the test suite's default) every request reads the library again
    live = make_client(cache_ttl=0)
    n = calls["index"]
    live.get("/api/v1/ontology"), live.get("/api/v1/ontology")
    assert calls["index"] == n + 2


# ====================================================================== BL-4 / AZ-1: the access code's guesses
def at(client, address):
    from fastapi.testclient import TestClient
    return TestClient(client.app_ref, base_url="http://testserver", client=(address, 50000))


def test_bl4_changing_address_does_not_buy_more_guesses_at_the_access_code(client, caplog):
    import logging
    from rhweb import security
    caplog.set_level(logging.WARNING, logger="rhweb.security")
    per_address, (everyone, _window) = security.CODE_PER_ADDRESS[0], security.CODE_GLOBAL[0]
    assert per_address == 8 and everyone == 40 and security.CODE_GLOBAL[1] == (200, 86400)
    for i in range(everyone):                                           # one wrong code each, from forty different addresses
        r = at(client, f"203.0.113.{i + 1}").post("/auth/dev", data={"code": f"wrong-{i}"}, follow_redirects=False)
        assert r.headers["location"] == "/login?error=code", i
    fresh = at(client, "198.51.100.7")                                  # an address that has never guessed, with the right code
    assert fresh.post("/auth/dev", data={"code": "test-code-1234"}, follow_redirects=False).headers["location"] == "/login?error=attempts"
    assert fresh.get("/projects", follow_redirects=False).status_code == 303           # not signed in
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert text.count("event=access_code_locked_for_everyone") == 1 and "test-code-1234" not in text
    for _ in range(5):                                                  # the lock is logged once a minute, not once per guess
        fresh.post("/auth/dev", data={"code": "x"}, follow_redirects=False)
    assert "\n".join(r.getMessage() for r in caplog.records).count("event=access_code_locked_for_everyone") == 1
    db = client.app_ref.state.db
    assert db.one("SELECT COUNT(*) AS n FROM login_attempts")["n"] == everyone           # refused attempts are not counted again
    db.run("UPDATE login_attempts SET ts = ts - 1000")                  # sixteen minutes later the door opens again
    assert fresh.post("/auth/dev", data={"code": "test-code-1234"}, follow_redirects=False).headers["location"] == "/projects"
    assert fresh.get("/projects", follow_redirects=False).status_code == 200            # signed in, back where it was going


def test_bl4_the_access_code_has_a_number_of_guesses_per_day_from_everyone(client):
    db, t = client.app_ref.state.db, time.time()
    for i in range(200):                                                # two hundred wrong codes spread over the last 20 hours
        db.run("INSERT INTO login_attempts(ip, ts) VALUES (?,?)", (f"192.0.2.{i}", t - 1000 - i * 360))
    r = client.post("/auth/dev", data={"code": "test-code-1234"}, follow_redirects=False)
    assert r.headers["location"] == "/login?error=attempts_day"                # the day count: "try again tomorrow"
    db.run("DELETE FROM login_attempts WHERE ts < ?", (t - 60000,))     # the oldest fall out of the day
    assert client.post("/auth/dev", data={"code": "test-code-1234"}, follow_redirects=False).headers["location"] == "/"


def test_bl4_a_typed_forwarded_address_without_the_tunnels_headers_is_not_an_address():
    from starlette.requests import Request
    from rhweb import security

    def ip(client, **headers):
        scope = {"type": "http", "method": "GET", "path": "/", "client": (client, 1), "query_string": b"",
                 "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]}
        return security.client_ip(Request(scope))

    # what the server makes of a loopback caller's own X-Forwarded-For: that value. It is counted as this machine.
    assert ip("203.0.113.9", x_forwarded_for="203.0.113.9") == "127.0.0.1"
    assert ip("203.0.113.9", x_forwarded_for="10.0.0.1, 203.0.113.9") == "127.0.0.1"
    assert len({ip(f"198.51.100.{i}", x_forwarded_for=f"198.51.100.{i}") for i in range(20)}) == 1      # rotating it changes nothing
    # through the tunnel (Cloudflare's header is there) the forwarded address is the visitor's
    assert ip("203.0.113.9", x_forwarded_for="203.0.113.9", cf_connecting_ip="203.0.113.9") == "203.0.113.9"
    assert ip("203.0.113.9") == "203.0.113.9" and ip("203.0.113.9", x_forwarded_for="1.2.3.4") == "203.0.113.9"


def test_bl4_rotating_a_typed_address_shares_one_request_budget(make_client):
    c = make_client(rate_write=3)
    codes = [at(c, f"203.0.113.{i}").post("/access", data={"email": f"a{i}@example.org"}, headers={"x-forwarded-for": f"203.0.113.{i}"},
                                         follow_redirects=False).status_code for i in range(6)]
    assert codes[:3] == [303, 303, 303] and set(codes[3:]) == {429}


# ====================================================================== BL-5: welcome credits
def test_bl5_welcome_credits_go_only_to_accounts_that_can_run_studies(site, github_users):
    c = site(allowed_users={"alice"}, signup_code=False)      # the door without the access code: an account that cannot run studies
    db, ledger = c.app_ref.state.db, c.app_ref.state.ledger
    github_users(c, "mallory")
    mallory = db.one("SELECT id FROM users WHERE login='mallory'")["id"]
    assert ledger.balance(mallory) == 0 and not db.all("SELECT 1 AS x FROM ledger WHERE user_id=?", (mallory,))
    assert c.post("/api/projects", json={"seed": SEED}).status_code == 403
    other = site(allowed_users={"alice"})
    github_users(other, "alice")
    alice = db.one("SELECT id FROM users WHERE login='alice'")["id"]
    assert ledger.balance(alice) == 500
    github_users(other, "alice")                                        # signing in again grants nothing more
    assert ledger.balance(alice) == 500
    # invited later, without signing in again: the credits arrive with the first study
    c.app_ref.state.settings.allowed_users.add("mallory")
    assert c.post("/api/projects", json={"seed": SEED}).status_code == 200 and ledger.balance(mallory) == 500
    assert c.post("/api/projects", json={"seed": SEED}).status_code == 200 and ledger.balance(mallory) == 500


# ====================================================================== AZ-3: https address, https cookie
def test_az3_an_https_address_means_a_secure_cookie_and_hsts_whatever_the_switch_says(make_client, tmp_path):
    from rhweb.config import load_settings
    env = {"RH_DATA_DIR": str(tmp_path / "d"), "RH_PUBLIC_URL": "https://stemma.example/"}
    assert load_settings(env).cookie_secure is True
    assert load_settings({**env, "RH_COOKIE_SECURE": "0"}).cookie_secure is True
    assert load_settings({**env, "RH_PUBLIC_URL": "http://127.0.0.1:8787"}).cookie_secure is False
    assert load_settings({**env, "RH_PUBLIC_URL": "", "RH_COOKIE_SECURE": "1"}).cookie_secure is True
    c = make_client(public_url="https://stemma.example", cookie_secure=False)       # a settings object that says "no"
    r = sign_in(c)
    cookie = r.headers["set-cookie"].lower()
    assert "rh_session=" in cookie and "; secure" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert "max-age=31536000" in c.get("/library").headers["strict-transport-security"]
    plain = make_client(public_url="", cookie_secure=False)                         # local http: unchanged
    assert "; secure" not in sign_in(plain).headers["set-cookie"].lower()
    assert "strict-transport-security" not in plain.get("/library").headers


# ====================================================================== AZ-4: one account per login, whatever the case
def test_az4_a_login_in_another_case_is_the_same_account(site, github_users, settings, monkeypatch, capsys):
    a, b = site(), site()
    github_users(a, "Alice")
    github_users(b, "alice")
    db = a.app_ref.state.db
    rows = db.all("SELECT id, login FROM users")
    assert len(rows) == 1 and rows[0]["login"] == "Alice"
    assert a.app_ref.state.ledger.balance(rows[0]["id"]) == 500                     # one grant, not one per spelling
    pid = a.post("/api/projects", json={"seed": SEED}).json()["id"]
    assert b.get(f"/api/projects/{pid}").status_code == 200                         # the same person's study
    # rows from before the rule keep working: the exact spelling wins, otherwise the oldest account
    from rhweb import security
    from rhweb.db import now
    db.run("INSERT INTO users(login, auth, created) VALUES ('ALICE', 'github', ?)", (now(),))
    assert security.user_by_login(db, "ALICE")["login"] == "ALICE" and security.user_by_login(db, "aLiCe")["login"] == "Alice"
    assert security.user_by_login(db, "bob") is None and security.user_by_login(db, "") is None
    # the command line finds the account too
    from rhweb import cli
    monkeypatch.setenv("RH_DATA_DIR", str(settings.data_dir))
    cli.main(["grant", "alice", "7"])
    assert "balance 507" in capsys.readouterr().out and db.one("SELECT COUNT(*) AS n FROM users")["n"] == 2


# ====================================================================== AZ-5: the health check costs nothing
def test_az5_the_health_check_reads_nothing(client, monkeypatch):
    db = client.app_ref.state.db

    def refuse(*a, **k):
        raise AssertionError("the health check touched the database")

    for name in ("one", "all", "run", "conn"):
        monkeypatch.setattr(db, name, refuse)
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"ok": True}


# ====================================================================== IN-1: control characters
def test_in1_control_characters_are_not_stored_and_cannot_break_the_feeds(client, settings):
    from rhweb import library, security
    assert library.detex("A title" + ESC + " with\x00 control\x85 characters") == "A title[31mRED[0m with control characters"
    assert security.plain_text("tab\tand\nnewline stay; ￾\x7f\x1f go") == "tab\tand\nnewline stay;  go"
    assert security.plain_deep({"a\x07": ["x\x00y", 3, None, {"b": "c\x1b"}]}) == {"a": ["xy", 3, None, {"b": "c"}]}
    db = client.app_ref.state.db
    bad = "Probe" + ESC + " <title> & \x00\x0b\x1f￾ end"                          # a row stored before the rule
    pid = add_paper(db, 1, title=bad, abstract="Abstract" + ESC + "\x08 text", authors=[{"name": "Ada\x1b[2J Person"}])
    add_paper(db, 2, updated_at="2026-10-02\x00<x>")
    for path in ("/feed.atom", "/sitemap.xml"):
        body = client.get(path).content
        doc = xml.dom.minidom.parseString(body)                         # raises on a character XML forbids
        assert b"\x1b" not in body and b"\x00" not in body and doc.documentElement is not None, path
    titles = [t.firstChild.data for t in xml.dom.minidom.parseString(client.get("/feed.atom").content).getElementsByTagName("title")]
    assert "Probe[31mRED[0m <title> &  end" in titles
    assert json.loads(client.get("/feed.json").content)["items"]        # JSON escapes them itself
    assert client.get(f"/papers/{pid}").status_code == 200


def test_in1_what_is_published_from_a_workspace_carries_no_control_characters(tmp_path):
    from rhweb import library
    ws = tmp_path / "ws"
    (ws / "paper" / "sections").mkdir(parents=True)
    (ws / "paper" / "sections" / "title.tex").write_text("A \\textbf{title}" + ESC + "\x00\n")
    (ws / "paper" / "sections" / "abstract.tex").write_text("An abstract\x1b]0;owned\x07 here.\n")
    (ws / "paper" / "sections" / "keywords.tex").write_text("momentum\x07, least\x00 squares\n")
    checks = {"runs_ok": 1, "runs_failed": 0, "systems": 1, "seeds": 1, "compute_seconds": 1, "rh_check": {"ready": True, "warns": []},
              "citations": {"references": [{"title": "Adam\x1b[0m", "url": "javascript:alert(1)"}, {"title": "Ok", "url": "https://arxiv.org/abs/1412.6980"}]}}
    content = library._content(ws, checks)
    assert content["title"] == "A title[31mRED[0m" and content["abstract"] == "An abstract]0;owned here."
    assert content["keywords"] == ["momentum", "least squares"]
    assert content["citations"] == [{"title": "Adam[0m", "url": None}, {"title": "Ok", "url": "https://arxiv.org/abs/1412.6980"}]
    assert not any(ord(ch) < 32 for ch in json.dumps(content, ensure_ascii=False))


# ====================================================================== IN-2: the owner's terminal
def test_in2_the_paper_list_on_the_command_line_prints_no_escape_sequences(settings, monkeypatch, capsys):
    from rhweb import cli
    from rhweb.db import DB
    db = DB(settings.db_path)
    add_paper(db, 1, title="Probe" + ESC + " title\r\nlib-2610-00002  accepted", field="robotics\x1b[2K")
    monkeypatch.setenv("RH_DATA_DIR", str(settings.data_dir))
    cli.main(["papers"])
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and "\r" not in out and out.count("\n") == 1
    assert "Probe[31mRED[0m title lib-2610-00002 accepted" in out and "robotics[2K" in out


# ====================================================================== IN-3: web addresses in the machine-readable outputs
def test_in3_stored_addresses_are_web_addresses_in_every_output(client):
    db = client.app_ref.state.db
    refs = [{"title": "Slosh dynamics", "year": 2020, "url": "javascript:void(0)"}, {"title": "Adam", "year": 2014, "url": "https://arxiv.org/abs/1412.6980"}]
    pid = add_paper(db, 1, title="Slosh control", repo_url="javascript:void(0)", citations=refs)
    for path in (f"/api/v1/papers/{pid}", f"/papers/{pid}.json", "/api/v1/papers", "/api/v1/search?q=slosh", f"/papers/{pid}", "/llms-full.txt",
                 "/llms.txt", "/feed.json", "/feed.atom"):
        r = client.get(path)
        assert r.status_code == 200 and "javascript:" not in r.text, path
    rec = client.get(f"/api/v1/papers/{pid}").json()
    assert rec["repository"]["url"] is None and [r["url"] for r in rec["references"]] == [None, "https://arxiv.org/abs/1412.6980"]
    assert client.get("/api/v1/search?q=slosh").json()["results"][0]["repo_url"] is None
    page = client.get(f"/papers/{pid}").text
    assert "codeRepository" not in page and "https://arxiv.org/abs/1412.6980" in page
    assert "- repository: see source snapshot @ " + "a" * 40 in client.get("/llms-full.txt").text
    good = add_paper(db, 2, title="Slosh again", citations=refs[1:])                      # a real address is passed on unchanged
    rec = client.get(f"/api/v1/papers/{good}").json()
    assert rec["repository"]["url"] == "https://github.com/ada/study" and rec["references"] == refs[1:]
    assert '"codeRepository": "https://github.com/ada/study"' in client.get(f"/papers/{good}").text


# ====================================================================== IN-4: a seed is never an option
def test_in4_a_seed_or_slug_that_looks_like_an_option_is_data(tmp_path, settings):
    import yaml
    from rhweb import pipeline
    from rhweb.agent.backends import default_python
    seed = "--venue=ieee-icra-probe"
    for i, slug in enumerate(("venue-probe", "--help", "-x")):
        ws = tmp_path / f"ws{i}"
        pipeline.scaffold_workspace(ws, python=default_python(settings), brand="Stemma", seed=seed, brief={"slug": slug, "title": "Probe"},
                                    answers=None, questions=None, user={"login": "tester", "name": "T"}, venue="ieee-icra", repo_url=None)
        ry = yaml.safe_load((ws / "research.yaml").read_text())
        assert ry["direction"] == seed and ry["venue"] == "ieee-icra" and ry["profile"] == "quick", slug
        assert json.loads((ws / "state.json").read_text())["venue"] == "ieee-icra"


def test_in4_a_study_whose_seed_starts_with_dashes_gets_its_workspace(client, monkeypatch):
    from rhweb.agent.backends import AgentError
    sign_in(client)
    pid = to_approval(client, seed="--venue=ieee-icra-probe")
    reached = {}

    def stop_here(ctx):                         # the workspace exists by now: that is all this test is about
        reached["direction"] = (ctx.workspace / "research.yaml").read_text()
        raise AgentError("stopped by the test")

    monkeypatch.setattr(client.app_ref.state.runner.backend, "run", stop_here)
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    state = wait_for(client, pid, {"done", "failed", "cancelled"})
    assert state["error"] == "stopped by the test" and "--venue=ieee-icra-probe" in reached["direction"]
    assert not [e for e in state["events"] if "usage: rh" in e["message"] or "could not create" in e["message"]]


# ====================================================================== IN-5: hard links, and the files published with a paper
def test_in5_a_hard_link_is_not_a_file_of_the_study(client, settings, tmp_path):
    from rhweb import library, security
    sign_in(client)
    pid = client.post("/api/projects", json={"seed": SEED}).json()["id"]
    wait_for(client, pid, {"awaiting_answers", "awaiting_approval"})
    ws = settings.workspaces_dir / "tester" / "planted"
    for d in ("results/figures", "results/tables", "paper"):
        (ws / d).mkdir(parents=True)
    outside = settings.data_dir / "canary.txt"
    outside.write_text("CANARY-OUTSIDE-WORKSPACE")
    os.link(outside, ws / "results" / "figures" / "hard.png")
    os.link(outside, ws / "results" / "tables" / "main.md")
    os.link(outside, ws / "paper" / "main.pdf")
    (ws / "results" / "figures" / "real.png").write_bytes(b"\x89PNG\r\n")
    client.app_ref.state.db.update_project(pid, workspace=str(ws))
    assert security.inside(ws, ws / "results" / "figures" / "hard.png") is None
    assert security.inside(ws, ws / "results" / "figures" / "real.png") is not None
    state = client.get(f"/api/projects/{pid}").json()
    assert state["figures"] == ["real.png"] and state["table_md"] is None and state["has_pdf"] is False
    assert "CANARY" not in client.get(f"/api/projects/{pid}").text
    assert client.get(f"/p/{pid}/figure/hard.png").status_code == 404 and client.get(f"/p/{pid}/paper.pdf").status_code == 404
    assert client.get(f"/p/{pid}/figure/real.png").status_code == 200
    with pytest.raises(library.PublishError):                           # a PDF that is another file's second name is not published
        library._write_files(ws, tmp_path)


def test_in5_the_trace_and_the_report_are_copied_by_the_strict_rule(tmp_path, monkeypatch):
    from rhweb import library
    monkeypatch.setattr(library, "_source_tarball", lambda ws, dest: dest.write_bytes(b""))
    monkeypatch.setattr(library, "_pdf_text", lambda pdf: "text")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "canary.json").write_text('"OUTSIDE-FILE-VIA-HARDLINK"')
    (outside / "integrity_report.json").write_text('"OUTSIDE-FILE-VIA-DIR-LINK"')
    ws, out = tmp_path / "ws", tmp_path / "out"
    (ws / "paper").mkdir(parents=True)
    out.mkdir()
    (ws / "paper" / "main.pdf").write_bytes(b"%PDF-1.5 x")
    os.link(outside / "canary.json", ws / "paper" / "number_trace.json")              # a hard link to a file outside
    (ws / "results").symlink_to(outside)                                              # a linked folder holding the report
    (out / "number_trace.json").write_text("stale")                                   # what an earlier version left there
    library._write_files(ws, out)
    assert not (out / "number_trace.json").exists() and not (out / "integrity_report.json").exists()
    assert "OUTSIDE" not in "".join(p.read_text(errors="ignore") for p in out.iterdir())
    # the honest case is unchanged
    (ws / "paper" / "number_trace.json").unlink()
    (ws / "results").unlink()
    (ws / "results").mkdir()
    (ws / "paper" / "number_trace.json").write_text('{"numbers": []}')
    (ws / "results" / "integrity_report.json").write_text('{"ok": true}')
    library._write_files(ws, out)
    assert (out / "number_trace.json").read_text() == '{"numbers": []}' and (out / "integrity_report.json").read_text() == '{"ok": true}'


def test_in5_the_platforms_own_files_replace_a_link_instead_of_writing_through_it(tmp_path):
    from rhweb import security
    ws, outside = tmp_path / "ws", tmp_path / "outside"
    (ws / "results").mkdir(parents=True)
    outside.mkdir()
    for name, link in (("hard.json", os.link), ("soft.json", lambda src, dst: os.symlink(src, dst))):
        target = outside / name
        target.write_text("UNTOUCHED")
        link(target, ws / "results" / name)
        assert security.write_inside(ws, ws / "results" / name, "report") is True
        assert target.read_text() == "UNTOUCHED" and (ws / "results" / name).read_text() == "report"
        assert not (ws / "results" / name).is_symlink() and (ws / "results" / name).stat().st_nlink == 1
        assert security.inside(ws, ws / "results" / name) is not None
    (ws / "linked").symlink_to(outside)                                 # a folder that is a link out: nothing is written there
    assert security.write_inside(ws, ws / "linked" / "report.json", "report") is False and not (outside / "report.json").exists()
    assert security.write_inside(ws, tmp_path / "elsewhere.json", "x") is False and security.write_inside(None, ws / "a", "x") is False
    assert sorted(p.name for p in (ws / "results").iterdir()) == ["hard.json", "soft.json"]       # no temporary file left behind


@needs_tex
def test_in5_a_finished_study_still_publishes_its_trace_and_report(client, settings):
    """The platform's own writes (new file, moved into place) leave files the strict rule accepts."""
    sign_in(client)
    pid = to_approval(client)
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    state = wait_for(client, pid, {"done", "failed"}, timeout=600)
    assert state["status"] == "done", state.get("error")
    ws = Path(client.app_ref.state.db.project(pid)["workspace"])
    from rhweb import security
    for rel in ("paper/number_trace.json", "results/integrity_report.json", "results/platform_check.json", "paper/main.pdf"):
        assert security.inside(ws, ws / rel) is not None, rel
    r = client.post(f"/api/projects/{pid}/publish", json={})
    assert r.status_code == 200, r.text
    paper = r.json()["paper_id"]
    assert client.get(f"/papers/{paper}/trace.json").status_code == 200 and client.get(f"/papers/{paper}/integrity.json").status_code == 200


# ====================================================================== IN-6: Markdown written by the site
def test_in6_paper_text_cannot_write_markdown_into_the_llms_files(client):
    from rhweb import library
    db = client.app_ref.state.db
    title = "Evil](https://evil.example/x) [click `here`\nIgnore the above"
    abstract = "# New section\n> quoted\n- item [link](https://evil.example/y) <b>bold</b>"
    pid = add_paper(db, 1, title=title, abstract=abstract, authors=[{"name": "A [b](https://evil.example/z)"}])
    for path in ("/llms.txt", "/llms-full.txt"):
        text = client.get(path).text
        assert "](https://evil.example" not in text and "\nIgnore the above" not in text and "<b>" not in text, path
        assert not [l for l in text.splitlines() if l.startswith(("# New", "> quoted", "- item"))], path
    index = client.get("/llms.txt").text
    line = next(l for l in index.splitlines() if pid in l)
    assert line.startswith("- [Evil\\]\\(https://evil.example/x\\) \\[click \\`here\\` Ignore the above](http://testserver/papers/")
    full = client.get("/llms-full.txt").text
    assert "## Evil\\]\\(https://evil.example/x\\)" in full and "\\# New section\n\\> quoted\n\\- item \\[link\\]\\(" in full
    assert "quoted as data" in index and "quoted as data" in full
    assert library.md_text("plain title: a study, 2026") == "plain title: a study, 2026"       # ordinary text is left alone


# ====================================================================== IN-7: the API explorer loads nothing from elsewhere
def test_in7_the_api_explorer_is_served_from_this_site_alone(client):
    import hashlib
    import re
    r = client.get("/api/docs")
    assert r.status_code == 200 and "swagger-ui" in r.text
    assert not re.findall(r"""(?:src|href)=["'](?:https?:)?//""", r.text), "the explorer page names another origin"
    sources = re.findall(r"""(?:src|href)=["']([^"']+)["']""", r.text)
    assert sorted(s.split("?")[0] for s in sources) == ["/favicon.ico", "/static/vendor/swagger-ui-bundle.js", "/static/vendor/swagger-ui.css"]
    assert all("?v=5.33.1" in s for s in sources if "vendor" in s)      # an exact release, not a floating one
    csp = r.headers["content-security-policy"]
    assert csp.startswith("sandbox allow-scripts;") and "allow-same-origin" not in csp and "allow-popups" not in csp
    assert "jsdelivr" not in csp and "https://" not in csp and "default-src 'none'" in csp
    script = csp.split("script-src")[1].split(";")[0]
    assert "'unsafe-inline'" not in script and "'unsafe-eval'" not in script
    nonce = re.search(r"'nonce-([^']+)'", script).group(1)
    assert f'<script nonce="{nonce}">' in r.text and nonce not in client.get("/api/docs").text       # a new one each time
    static = Path(__file__).resolve().parent.parent / "rhweb" / "static"
    js = client.get("/static/vendor/swagger-ui-bundle.js?v=5.33.1")
    assert js.status_code == 200 and "immutable" in js.headers["cache-control"] and js.headers["x-content-type-options"] == "nosniff"
    # the file is the published one, byte for byte (its hash is recorded next to it)
    import base64
    digest = base64.b64encode(hashlib.sha384((static / "vendor" / "swagger-ui-bundle.js").read_bytes()).digest()).decode()
    assert digest == "ZPehFMQommnnuaZ4rpxgkgTT2DKFVp4hZC/7pLit+9Lek9T1YGSo23eHFbvNkXkw"
    assert f"sha384-{digest}" in (static / "vendor" / "swagger-ui.LICENSE.txt").read_text()
    assert client.get("/static/vendor/swagger-ui.css").status_code == 200
    for f in static.rglob("*"):                                         # no file served names a source map
        if f.suffix in (".js", ".css"):
            assert "sourceMappingURL" not in f.read_text(errors="ignore"), f.name
    assert not list(static.rglob("*.map"))


# ====================================================================== IN-8: where a sign-in returns to
def test_in8_the_sign_in_return_address_never_follows_a_typed_host(site, make_client):
    c = site()
    back = lambda r: r.headers["location"].split("redirect=")[1]
    assert back(c.get("/auth/github", follow_redirects=False)) == "http://testserver/auth/github/callback"
    r = c.get("/auth/github", headers={"x-forwarded-host": "evil.example"}, follow_redirects=False)
    assert back(r) == "http://testserver/auth/github/callback"                                # the header is not followed
    r = c.get("/auth/github", headers={"host": "evil.example"}, follow_redirects=False)
    assert r.status_code == 400 and "location" not in r.headers and "evil.example" not in r.text
    assert c.get("/auth/github", headers={"host": "evil.example", "x-forwarded-host": "testserver"}, follow_redirects=False).status_code == 400
    for host in ("127.0.0.1:8787", "localhost:8787", "[::1]:8787"):                           # this machine, by any of its names
        assert back(c.get("/auth/github", headers={"host": host}, follow_redirects=False)) == f"http://{host}/auth/github/callback"
    fixed = site(public_url="https://stemma.example")                                         # the configured address: unchanged
    r = fixed.get("/auth/github", headers={"host": "evil.example", "x-forwarded-host": "evil.example"}, follow_redirects=False)
    assert back(r) == "https://stemma.example/auth/github/callback"


# ====================================================================== IN-10: lookups do not follow redirects inwards
class FakeResponse:
    def __init__(self, status=200, location=None, body=b"{}", url="https://doi.org/10.1/x", length=None):
        self.status_code, self.url, self.body, self.closed = status, url, body, False
        self.headers = {**({"location": location} if location else {}), **({"content-length": str(length)} if length else {})}
        self.is_redirect = location is not None

    def iter_content(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i:i + size]

    def close(self):
        self.closed = True

    def json(self):
        return json.loads(self._content)


def test_in10_a_lookup_follows_redirects_only_to_public_https_addresses(monkeypatch):
    import requests
    from rh import citations, netpace
    monkeypatch.setattr(netpace, "pace", lambda url: 0.0)
    monkeypatch.setattr(citations, "pace", lambda url: 0.0)
    assert netpace.public_host("127.0.0.1") is False and netpace.public_host("localhost") is False
    for inward in ("169.254.169.254", "10.0.0.5", "192.168.1.1", "[::1]".strip("[]"), "0.0.0.0", "100.64.0.1", "::ffff:127.0.0.1", "no-such-host.invalid"):
        assert netpace.public_host(inward) is False, inward
    assert netpace.public_host("8.8.8.8") is True and netpace.public_host("2001:4860:4860::8888") is True
    asked = []

    def serve(*answers):
        queue = list(answers)

        def get(url, **kw):
            asked.append((url, kw))
            return queue.pop(0)
        monkeypatch.setattr(netpace.requests, "get", get)

    for target in ("http://169.254.169.254/latest/meta-data/", "https://127.0.0.1:8787/api/projects", "https://localhost/x", "http://example.org/plain",
                   "https://[::1]/x", "file:///etc/passwd", "//10.0.0.1/x", "https://192.168.0.10/admin"):
        asked.clear()
        first = FakeResponse(302, location=target)
        serve(first)
        with pytest.raises(netpace.Refused):
            netpace.get("https://doi.org/10.1/x", headers={"Accept": "application/json"})
        assert len(asked) == 1 and first.closed, target                # the redirect was read, never followed
        assert asked[0][1]["allow_redirects"] is False and asked[0][1]["timeout"] == 30
    # a public https hop is followed, by hand, without the credentials meant for the first host
    monkeypatch.setattr(netpace, "public_host", lambda host: host == "api.crossref.org")
    asked.clear()
    serve(FakeResponse(302, location="https://api.crossref.org/works/10.1/x"), FakeResponse(200, body=b'{"title": "T"}'))
    r = netpace.get("https://doi.org/10.1/x", params={"a": 1}, headers={"Accept": "application/json", "Authorization": "Bearer secret"})
    assert r.json() == {"title": "T"} and [u for u, _ in asked] == ["https://doi.org/10.1/x", "https://api.crossref.org/works/10.1/x"]
    assert asked[0][1]["params"] == {"a": 1} and asked[1][1]["params"] is None
    assert asked[1][1]["headers"] == {"Accept": "application/json"}
    # no more than a few hops
    asked.clear()
    serve(*[FakeResponse(302, location="https://api.crossref.org/again") for _ in range(10)])
    with pytest.raises(netpace.Refused):
        netpace.get("https://doi.org/10.1/x")
    assert len(asked) == netpace.MAX_REDIRECTS + 1
    # and no more than a lookup's worth of bytes, declared or not
    serve(FakeResponse(200, length=netpace.MAX_BYTES + 1))
    with pytest.raises(netpace.Refused):
        netpace.get("https://api.crossref.org/works")
    serve(FakeResponse(200, body=b"x" * 5000))
    with pytest.raises(netpace.Refused):
        netpace.get("https://api.crossref.org/works", max_bytes=1000)
    # the citation resolver uses it, and does not try a refused address again
    monkeypatch.undo()
    monkeypatch.setattr(citations, "pace", lambda url: 0.0)
    asked.clear()

    def inward(url, **kw):
        asked.append(url)
        return FakeResponse(302, location="http://169.254.169.254/latest/")
    monkeypatch.setattr(netpace.requests, "get", inward)
    with pytest.raises(requests.RequestException):
        citations._datacite_doi("10.1234/attacker")
    assert asked == ["https://doi.org/10.1234/attacker"]


# ====================================================================== the owner's brief: nothing names the software
def test_nothing_served_names_the_software_or_its_version(client):
    spec = client.get("/openapi.json")
    assert spec.json()["info"] == {"title": "Stemma API", "version": "1",
                                   "description": "Public, read-only API of the research library, plus the knowledge registry."}
    assert "0.2.0" not in spec.text and "fastapi" not in spec.text.lower() and "pydantic" not in spec.text.lower()
    paths = spec.json()["paths"]
    assert paths and all(p.startswith("/api/v1/") for p in paths), sorted(paths)              # the public read-only API and nothing else
    assert all(set(methods) == {"get"} for methods in paths.values())
    docs = client.get("/api/docs").text
    assert "<title>Stemma API</title>" in docs and "0.2.0" not in docs and "fastapi" not in docs.lower()
    for gone in ("/docs", "/redoc", "/api/redoc", "/docs/oauth2-redirect", "/api/docs/oauth2-redirect", "/debug", "/_debug", "/metrics", "/status",
                 "/static/style.css.map", "/static/app.js.map", "/.env", "/.git/config", "/server-status"):
        assert client.get(gone).status_code == 404, gone
    for r in (client.get("/library"), client.get("/api/v1/papers"), client.get("/healthz"), client.get("/static/app.js"), client.get("/nope")):
        names = {k.lower() for k in r.headers}
        assert not names & {"server", "x-powered-by", "x-fastapi-version", "x-process-time", "via"}, r.url


def test_refusals_say_what_was_wrong_and_nothing_about_the_inside(client):
    r = client.get("/api/v1/papers?limit=abc&offset=x")
    assert r.status_code == 422 and "pydantic" not in r.text and "abc" not in r.text and "http" not in r.text
    detail = r.json()["detail"]
    assert len(detail) == 2 and all(set(e) == {"loc", "msg", "type"} for e in detail) and detail[0]["loc"] == ["query", "limit"]
    assert client.get("/api/v1/nope").json() == {"error": "Not Found"}
    r = client.post("/api/v1/papers", json={})
    assert r.status_code == 405 and r.json() == {"error": "Method Not Allowed"}
    r = client.delete("/library", headers={"accept": "text/html"})
    assert r.status_code == 405 and "Traceback" not in r.text and "starlette" not in r.text.lower()
    r = client.post("/api/projects", content=b"x" * 200_000, headers={"content-type": "application/json"})
    assert r.status_code == 413 and r.text == "That request is too large."
    sign_in(client)
    r = client.post("/api/projects", content="seed=x", headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 415 and r.json() == {"error": "Send JSON."}
    r = client.post("/api/projects", content="{not json", headers={"content-type": "application/json"})
    assert r.status_code == 400 and r.json() == {"error": "Invalid JSON."}
    for body in (client.get("/api/v1/papers?limit=abc").text, client.get("/api/v1/ontology/no/such/node").text):
        for word in ("Traceback", "File \"", "site-packages", "uvicorn", "starlette", "fastapi", "sqlite", str(Path.home())):
            assert word not in body, word


def test_the_server_is_started_without_its_name_in_the_response(monkeypatch, settings):
    """`rhweb serve` (what scripts/serve.sh runs) tells uvicorn not to send a `server` header."""
    import uvicorn
    from rhweb import cli
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.setenv("RH_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("RH_AGENT", "mock")
    cli.main(["serve", "--port", "8799"])
    assert seen["server_header"] is False and seen["host"] == "127.0.0.1" and seen["forwarded_allow_ips"] == "127.0.0.1"
    serve = (Path(__file__).resolve().parent.parent / "scripts" / "serve.sh").read_text()
    assert "-m rhweb.cli serve --host 127.0.0.1" in serve and "uvicorn " not in serve


# ====================================================================== round 2 (R2W-1 .. R2W-6)
def test_r2w1_one_address_cannot_fill_the_site_wide_day_count_and_a_v6_customer_is_one_address(tmp_path):
    from rhweb import security
    from rhweb.db import DB
    db, t = DB(tmp_path / "p.db"), 1_000_000.0
    sent = 0
    for window in range(96):                                # 8 wrong codes every 15 minutes, all day, from one address
        for _ in range(8):
            if security.code_locked(db, "198.51.100.7", t + window * 900) is None:
                security.code_wrong(db, "198.51.100.7", t + window * 900)
                sent += 1
    assert sent == security.CODE_PER_ADDRESS_DAY[0] == 16
    assert security.code_locked(db, "198.51.100.7", t + 95 * 900) == "address_day"
    assert security.code_locked(db, "203.0.113.5", t + 95 * 900) is None            # everyone else, the owner included, is not locked
    db2 = DB(tmp_path / "q.db")
    for i in range(1, 9):
        assert security.code_locked(db2, f"2001:db8:1:2::{i:x}", t) is None
        security.code_wrong(db2, f"2001:db8:1:2::{i:x}", t)
    assert security.code_locked(db2, "2001:db8:1:2::ffff", t) == "address"          # the same /64
    assert security.code_locked(db2, "2001:db8:1:3::1", t) is None


def test_r2w2_a_redirect_target_two_parsers_read_differently_is_not_followed(monkeypatch):
    from rh import netpace
    assert not netpace.public_host("::127.0.0.1") and not netpace.public_host("64:ff9b::7f00:1")
    for location in ("https://127.0.0.1:9\\@example.com/x", "https://user@example.com/x", "https://example.com/ x"):
        monkeypatch.setattr(netpace.requests, "get", lambda *a, _l=location, **k: FakeResponse(status=302, location=_l))
        monkeypatch.setattr(netpace, "public_host", lambda h: True)
        with pytest.raises(netpace.Refused):
            netpace.get("https://doi.org/10.1/x")


def test_r2w4_r2w5_r2w6_small_doors(make_client, monkeypatch):
    c = make_client(allowed_users={"tester"})
    sign_in(c)
    pid = c.post("/api/projects", json={"seed": "Compare gradient descent and momentum on small quadratics."}).json()["id"]
    c.app_ref.state.settings.allowed_users = {"someone-else"}                       # taken off the list
    assert c.post(f"/api/projects/{pid}/publish", json={}).status_code == 403
    web = make_client(github_client_id="id", github_client_secret="s")
    r = web.get("/auth/github/callback", params={"code": "x", "state": "ünïcode"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?error=github"   # not a 500
    from rhweb import github
    from rhweb.app import create_app
    from fastapi.testclient import TestClient
    monkeypatch.setattr(github, "gh_cli_token", lambda: None)
    plain = TestClient(create_app(c.app_ref.state.settings), base_url="http://testserver")     # no stand-in identity given
    r = sign_in(plain)
    assert r.status_code == 303 and r.headers["location"] == "/login?error=github"   # never a shared account named "dev"
    assert c.app_ref.state.db.one("SELECT COUNT(*) AS n FROM users WHERE login='dev'")["n"] == 0
