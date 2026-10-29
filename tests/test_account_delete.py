"""Deleting one's own account (rhweb/account.py, /account/delete), and the account link in the sidebar: the picture,
the name and the balance all lead to the credits page."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest

from conftest import confirmed, needs_tex, sign_in, wait_for
from test_redteam2 import add_paper, github_users, site, to_approval  # noqa: F401  (fixtures)

from rhweb import account
from rhweb.db import now


def me(c):
    return c.app_ref.state.db.one("SELECT * FROM users WHERE login='tester'")


def own_paper(db, n, user_id, project_id=None, settings=None, **more):
    pid = add_paper(db, n=n, title=f"Paper {n}", user_id=user_id, project_id=project_id, **more)
    if settings is not None:
        d = Path(settings.library_dir) / pid
        d.mkdir(parents=True, exist_ok=True)
        (d / "metadata.json").write_text(json.dumps({"id": pid}))
        (d / "paper.txt").write_text("text")
    db.add_review_row(pid, 1, "direction", {"login": "tester", "name": "Test Researcher"}, {"text": "Run one more seed."})
    return pid


def delete(c, papers=None, confirm="tester"):
    return c.post("/api/account/delete", json={"confirm": confirm, "papers": papers or {}})


# ------------------------------------------------------------------ the sidebar's account link
def test_the_picture_the_name_and_the_balance_are_one_link_to_the_credits_page(client):
    sign_in(client)
    html = client.get("/library").text
    foot = html[html.index('<div class="side-foot">'):]
    foot = foot[:foot.index("</aside>")]
    links = re.findall(r'<a [^>]*href="([^"]+)"', foot)
    assert links == ["/credits", "/logout"], links
    link = foot[foot.index('<a class="who-link"'):foot.index("</a>")]
    for part in ('class="avatar"', 'class="name"', 'class="credits-pill"', "500 credits"):
        assert part in link, part
    assert 'aria-current="page"' in client.get("/credits").text.split('class="who-link"')[1].split(">")[0]


def test_the_credits_page_leads_to_the_deletion_page(client):
    sign_in(client)
    assert 'href="/account/delete"' in client.get("/credits").text
    page = client.get("/account/delete").text
    assert "Delete your account" in page and 'data-login="tester"' in page and "cannot be undone" in page
    assert 'id="go" disabled' in page                   # the button waits for the typed name


def test_the_deletion_page_lists_each_public_paper_with_no_choice_made(client, settings):
    sign_in(client)
    db = client.app_ref.state.db
    a, b = own_paper(db, 1, me(client)["id"]), own_paper(db, 2, me(client)["id"], status="withdrawn")
    page = client.get("/account/delete").text
    for pid in (a, b):
        assert f'data-paper="{pid}"' in page and f'name="p-{pid}" value="keep"' in page and f'name="p-{pid}" value="delete"' in page
    assert "checked" not in page.split('<fieldset class="del-papers">')[1].split("</fieldset>")[0]


# ------------------------------------------------------------------ what is refused
def test_only_a_signed_in_person_from_this_site_can_delete_and_only_with_the_name_typed(client, make_client):
    assert delete(client).status_code == 401
    assert client.get("/account/delete", follow_redirects=False).status_code == 303          # to the log-in page
    sign_in(client)
    uid = me(client)["id"]
    assert client.post("/api/account/delete", data={"confirm": "tester"}).status_code in (403, 415)        # a form post: not JSON
    assert client.post("/api/account/delete", json={"confirm": "tester"}, headers={"Origin": "https://evil.example"}).status_code == 403
    for wrong in ("", "teste", "tester2", "someone-else"):
        r = delete(client, confirm=wrong)
        assert r.status_code == 400 and "account name" in r.json()["error"]
    assert me(client)["id"] == uid and client.get("/credits").status_code == 200        # nothing happened
    assert delete(client, confirm="  TESTER ").status_code == 200        # the name as shown, any letter case


def test_every_public_paper_needs_a_choice_and_nobody_elses_can_be_named(client):
    sign_in(client)
    db = client.app_ref.state.db
    uid = me(client)["id"]
    a, b = own_paper(db, 1, uid), own_paper(db, 2, uid)
    db.run("INSERT INTO users(login, name, auth, created) VALUES ('other', 'Other', 'github', ?)", (now(),))
    theirs = own_paper(db, 3, db.one("SELECT id FROM users WHERE login='other'")["id"])
    for papers in ({}, {a: "keep"}, {a: "keep", b: "maybe"}, {a: "keep", b: "delete", theirs: "delete"}, {a: "keep", b: "keep", "lib-2610-99999": "delete"}):
        r = delete(client, papers)
        assert r.status_code == 400, papers
    assert me(client) and db.one("SELECT user_id FROM papers WHERE id=?", (theirs,))["user_id"] is not None
    assert delete(client, {a: "keep", b: "delete"}).status_code == 200
    assert db.one("SELECT 1 AS x FROM papers WHERE id=?", (theirs,))                 # the other account's paper is untouched


# ------------------------------------------------------------------ what it does
def test_the_account_and_everything_of_it_goes_and_kept_papers_stay_public_as_they_are(client, settings):
    sign_in(client)
    db = client.app_ref.state.db
    pid = to_approval(client)                           # a study with questions, answers, a brief, chat and activity
    client.post(f"/api/projects/{pid}/chat", json={"message": "hello"})
    u = me(client)
    p = db.project(pid)
    ws = Path(p["workspace"]) if p["workspace"] else None
    keep = own_paper(db, 1, u["id"], project_id=pid, settings=settings)
    gone = own_paper(db, 2, u["id"], settings=settings)
    before = db.one("SELECT * FROM papers WHERE id=?", (keep,))
    db.run("INSERT INTO payments(id, user_id, pack, credits, amount, session_id, status, livemode, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?)",
           ("a" * 32, u["id"], "starter", 1000, 1000, "cs_test_paid", "paid", 0, now(), now()))
    db.run("INSERT INTO access_requests(email, idea, login, ts, status) VALUES ('t@example.org', 'an idea', 'tester', ?, 'redeemed')", (time.time(),))
    db.run("INSERT INTO invited_users(login, ts) VALUES ('tester', ?)", (time.time(),))
    # a database from before open sign-up still has the invitation mail log
    db.run("CREATE TABLE IF NOT EXISTS invite_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, email TEXT NOT NULL, how TEXT NOT NULL, ok INTEGER NOT NULL, run_id INTEGER)")
    db.run("INSERT INTO invite_log(ts, email, how, ok) VALUES (?, 't@example.org', 'auto', 1)", (time.time(),))
    # someone else's account: none of it may move
    db.run("INSERT INTO users(login, name, auth, created) VALUES ('other', 'Other', 'github', ?)", (now(),))
    other = db.one("SELECT id FROM users WHERE login='other'")["id"]
    db.run("INSERT INTO ledger(user_id, ts, delta, kind, note) VALUES (?,?,?,?,?)", (other, now(), 300, "grant", "x"))
    theirs = own_paper(db, 3, other, settings=settings)
    db.run("INSERT INTO access_requests(email, idea, login, ts) VALUES ('o@example.org', '', 'other', ?)", (time.time(),))
    assert db.all("SELECT 1 FROM events WHERE project_id=?", (pid,)) and db.all("SELECT 1 FROM ledger WHERE user_id=?", (u["id"],))

    r = delete(client, {keep: "keep", gone: "delete"})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "studies": 1, "papers_deleted": 1, "papers_kept": 1}

    # the account and its rows
    assert not db.one("SELECT 1 AS x FROM users WHERE login='tester'")
    for table, col in (("projects", "user_id"), ("ledger", "user_id"), ("payments", "user_id"), ("sessions", "user_id"),
                       ("quota_events", "user_id"), ("activity", "user_id")):
        assert not db.all(f"SELECT 1 FROM {table} WHERE {col}=?", (u["id"],)), table
    for table in ("events", "messages"):
        assert not db.all(f"SELECT 1 FROM {table} WHERE project_id=?", (pid,)), table
    assert not db.all("SELECT 1 FROM access_requests WHERE email='t@example.org'") and not db.all("SELECT 1 FROM invited_users WHERE login='tester'")
    assert not db.all("SELECT 1 FROM invite_log WHERE email='t@example.org'")
    # signed out, here and on the server
    assert client.get("/credits", follow_redirects=False).status_code == 303 and client.get(f"/api/projects/{pid}").status_code == 401
    assert "Your account was deleted" in client.get("/account/delete?done=1").text
    # the paper chosen for deletion, with its reviews and files
    assert not db.one("SELECT 1 AS x FROM papers WHERE id=?", (gone,)) and not db.review_rows(gone)
    assert not (Path(settings.library_dir) / gone).exists() and client.get(f"/papers/{gone}").status_code == 404
    # the paper kept: public, as it was, and no one's
    after = db.one("SELECT * FROM papers WHERE id=?", (keep,))
    assert after["user_id"] is None and after["project_id"] is None
    assert {k: v for k, v in after.items() if k not in ("user_id", "project_id", "former_owner")} == \
        {k: v for k, v in before.items() if k not in ("user_id", "project_id", "former_owner")}
    # a coded former owner, so the S-index still treats the kept papers as one (deleted) author's; never the login
    assert after["former_owner"] and len(after["former_owner"]) == 64 and "tester" not in after["former_owner"].lower()
    assert db.review_rows(keep) and (Path(settings.library_dir) / keep / "metadata.json").is_file()
    assert client.get(f"/papers/{keep}").status_code == 200 and "Ada Person" in client.get(f"/papers/{keep}").text
    # files of the study
    if ws is not None:
        assert not ws.exists()
    # the books: the paid payment, without the account
    kept_pay = db.all("SELECT * FROM payments_kept")
    assert len(kept_pay) == 1 and kept_pay[0]["amount"] == 1000 and "user_id" not in kept_pay[0]
    # only a keyed hash of the login is left
    hashes = db.all("SELECT * FROM deleted_accounts")
    assert len(hashes) == 1 and "tester" not in json.dumps(hashes) and account.was_deleted(db, settings.token_key, "Tester")
    # the other account is untouched
    assert db.one("SELECT 1 AS x FROM users WHERE id=?", (other,)) and db.one("SELECT 1 AS x FROM papers WHERE id=? AND user_id=?", (theirs, other))
    assert db.one("SELECT SUM(delta) AS n FROM ledger WHERE user_id=?", (other,))["n"] == 300 and db.all("SELECT 1 FROM access_requests WHERE login='other'")
    assert (Path(settings.library_dir) / theirs).is_dir()


def test_an_account_made_again_under_the_same_name_gets_no_second_welcome(client):
    sign_in(client)
    assert client.get("/credits").status_code == 200 and me(client)
    old = me(client)["id"]
    assert delete(client).status_code == 200
    sign_in(client)
    new = me(client)
    assert new["id"] != old
    assert client.app_ref.state.db.one("SELECT COALESCE(SUM(delta), 0) AS n FROM ledger WHERE user_id=?", (new["id"],))["n"] == 0


def test_a_grant_in_the_settings_does_not_make_a_deleted_account_again(client, make_client, settings):
    sign_in(client)
    assert delete(client).status_code == 200
    c2 = make_client(pending_grants="tester=700,someone=50")
    db = c2.app_ref.state.db
    assert not db.one("SELECT 1 AS x FROM users WHERE login='tester'") and db.one("SELECT 1 AS x FROM users WHERE login='someone'")


def test_what_is_still_running_is_stopped_first_and_the_page_asks_again(client):
    sign_in(client)
    db = client.app_ref.state.db
    pid = to_approval(client)
    db.update_project(pid, status="running")            # a run with nothing behind it to stop: it stays "running"
    r = delete(client)
    assert r.status_code == 409 and r.json()["busy"] and any("running" in x for x in r.json()["items"])
    assert me(client) and db.project(pid)                # nothing was deleted
    db.update_project(pid, status="cancelled")
    paper = own_paper(db, 1, me(client)["id"], decision=json.dumps({"pending": True, "round": 1}))
    r = delete(client, {paper: "keep"})
    assert r.status_code == 409 and any("reviewed" in x for x in r.json()["items"])
    db.update_paper(paper, decision={"decision": "revise", "round": 1})
    assert delete(client, {paper: "keep"}).status_code == 200


def test_a_queued_study_is_taken_out_of_the_line_and_the_account_deleted_at_once(client):
    sign_in(client)
    db = client.app_ref.state.db
    pid = to_approval(client)
    db.update_project(pid, status="queued")
    assert delete(client).status_code == 200 and not db.project(pid)


def test_a_run_that_starts_between_the_check_and_the_rows_stops_the_deletion(client, settings):
    sign_in(client)
    db = client.app_ref.state.db
    u = me(client)
    pid = to_approval(client)
    db.update_project(pid, status="running")
    with pytest.raises(account.DeleteError) as e:
        account.purge_rows(db, settings.token_key, u, {})
    assert e.value.code == 409 and me(client) and db.project(pid) and db.all("SELECT 1 FROM ledger WHERE user_id=?", (u["id"],))
    db.update_project(pid, status="done")
    with pytest.raises(account.DeleteError):            # a study being submitted right now
        account.purge_rows(db, settings.token_key, u, {}, working={pid})
    paper = own_paper(db, 1, u["id"])
    with pytest.raises(account.DeleteError):            # a paper that appeared after the choices were made
        account.purge_rows(db, settings.token_key, u, {})
    assert account.purge_rows(db, settings.token_key, u, {paper: "delete"})["studies"] == 1


def test_open_payment_pages_are_closed_saved_cards_removed_and_the_github_access_taken_back(site, github_users, monkeypatch):
    calls = []
    monkeypatch.setattr(account, "_post", lambda url, key, post=None: calls.append(("post", url)) or 200)
    monkeypatch.setattr(account, "_delete", lambda url, key: calls.append(("delete", url)) or 200)
    monkeypatch.setattr(account, "_gh_delete", lambda url, auth, body: calls.append(("github", url, auth, body)) or 204)
    c = site(stripe_secret_key="sk_test_x", stripe_webhook_secret="whsec_x")
    github_users(c, "ada")
    db = c.app_ref.state.db
    u = db.one("SELECT * FROM users WHERE login='ada'")
    assert u["token_enc"]
    db.run("INSERT INTO payments(id, user_id, pack, credits, amount, session_id, status, livemode, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?)",
           ("b" * 32, u["id"], "starter", 1000, 1000, "cs_test_open1", "open", 0, now(), now()))
    db.run("CREATE TABLE IF NOT EXISTS stripe_customers (user_id INTEGER NOT NULL, livemode INTEGER NOT NULL, customer TEXT NOT NULL, created TEXT NOT NULL, PRIMARY KEY (user_id, livemode))")
    db.run("INSERT INTO stripe_customers VALUES (?, 0, 'cus_Test123', ?)", (u["id"], now()))
    r = c.post("/api/account/delete", json={"confirm": "ada", "papers": {}})
    assert r.status_code == 200, r.text
    assert ("post", "https://api.stripe.com/v1/checkout/sessions/cs_test_open1/expire") in calls
    assert ("delete", "https://api.stripe.com/v1/customers/cus_Test123") in calls
    gh = [x for x in calls if x[0] == "github"]
    assert gh and gh[0][1] == "https://api.github.com/applications/cid/grant" and gh[0][2] == ("cid", "csecret") and gh[0][3] == {"access_token": "tok-ada"}
    assert not db.all("SELECT 1 FROM stripe_customers") and not db.all("SELECT 1 FROM payments_kept")     # an open page is no payment


def test_a_service_that_does_not_answer_does_not_keep_the_account(site, github_users, monkeypatch):
    def down(*a, **k):
        raise ConnectionError("down")
    for name in ("_post", "_delete", "_gh_delete"):
        monkeypatch.setattr(account, name, down)
    c = site(stripe_secret_key="sk_test_x", stripe_webhook_secret="whsec_x")
    github_users(c, "ada")
    db = c.app_ref.state.db
    u = db.one("SELECT * FROM users WHERE login='ada'")
    db.run("INSERT INTO payments(id, user_id, pack, credits, amount, session_id, status, livemode, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?)",
           ("c" * 32, u["id"], "starter", 1000, 1000, "cs_test_open2", "open", 0, now(), now()))
    assert c.post("/api/account/delete", json={"confirm": "ada", "papers": {}}).status_code == 200
    assert not db.one("SELECT 1 AS x FROM users WHERE login='ada'")


def test_a_payment_completed_after_the_deletion_gives_no_credits_to_anyone(site, github_users):
    from rhweb import billing
    c = site()
    github_users(c, "ada")
    db = c.app_ref.state.db
    uid = db.one("SELECT id FROM users WHERE login='ada'")["id"]
    assert c.post("/api/account/delete", json={"confirm": "ada", "papers": {}}).status_code == 200
    stripe = billing.StripeCheckout(billing.Ledger(db), "sk_test_x", "whsec_x")
    ev = {"id": "evt_1", "type": "checkout.session.completed", "livemode": False, "data": {"object": {
        "id": "cs_test_late", "mode": "payment", "payment_status": "paid", "amount_subtotal": 1000, "currency": "usd",
        "metadata": {"user_id": str(uid), "pack": "starter", "payment": "d" * 32}}}}
    assert stripe.fulfil(ev) == 0 and not db.all("SELECT 1 FROM ledger")


@needs_tex
def test_a_whole_study_published_then_the_account_deleted_with_the_paper_kept_or_deleted(make_client, settings):
    """End to end with the demo pipeline: a study run, its paper submitted (a review round starts), then the account
    deleted while the round may still run: the page is told to ask again until it has ended."""
    for choice in ("keep", "delete"):
        login = f"tester-{choice}"                      # a name made again would get no welcome credits to run on
        c = make_client(login=login)
        sign_in(c)
        db = c.app_ref.state.db
        pid = to_approval(c)
        assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 200
        state = wait_for(c, pid, {"done", "failed"}, timeout=600)
        assert state["status"] == "done", state.get("error")
        ws = Path(db.project(pid)["workspace"])
        r = c.post(f"/api/projects/{pid}/publish", json={})
        assert r.status_code == 200, r.text
        paper = r.json()["paper_id"]
        end = time.time() + 300
        while True:
            r = delete(c, {paper: choice}, confirm=login)
            if r.status_code != 409 or time.time() > end:
                break
            time.sleep(0.5)
        assert r.status_code == 200, r.text
        assert not ws.exists() and not db.one("SELECT 1 AS x FROM users WHERE login=?", (login,))
        if choice == "keep":
            assert c.get(f"/papers/{paper}").status_code == 200 and c.get(f"/papers/{paper}/pdf").status_code == 200
            assert db.one("SELECT user_id FROM papers WHERE id=?", (paper,))["user_id"] is None
        else:
            assert c.get(f"/papers/{paper}").status_code == 404 and not (Path(settings.library_dir) / paper).exists()


def test_only_the_accounts_own_executor_jobs_go_never_another_accounts_that_mentions_its_ids(client, settings):
    from rhweb import remote
    sign_in(client)
    db = client.app_ref.state.db
    with db.conn() as c:
        c.executescript(remote.SCHEMA)
    pid = to_approval(client)
    paper = own_paper(db, 1, me(client)["id"])
    rdir = Path(settings.data_dir) / "remote"
    rdir.mkdir(parents=True, exist_ok=True)

    def job(jid, key, state, args):
        db.run("INSERT INTO remote_jobs(id, key, kind, state, args, created) VALUES (?,?,?,?,?,?)", (jid, key, "run", state, json.dumps(args), time.time()))
        db.run("INSERT INTO remote_events(job_id, kind, message) VALUES (?, 'log', 'x')", (jid,))
        (rdir / f"{jid}.in.tar.gz").write_bytes(b"x")
    mine, theirs, theirs2 = "1" * 32, "2" * 32, "3" * 32
    job(mine, f"run:{pid}", "done", {"project_id": pid, "seed": "mine"})
    job(theirs, "run:abcdefabcdef", "claimed", {"project_id": "abcdefabcdef", "seed": f"extend {paper} and {pid}"})
    job(theirs2, f"chat:{'f' * 32}", "done", {"history": f"about {pid}"})
    assert delete(client, {paper: "delete"}).status_code == 200
    left = {r["id"] for r in db.all("SELECT id FROM remote_jobs")}
    assert left == {theirs, theirs2} and not (rdir / f"{mine}.in.tar.gz").exists()
    assert (rdir / f"{theirs}.in.tar.gz").exists() and (rdir / f"{theirs2}.in.tar.gz").exists()
    assert {r["job_id"] for r in db.all("SELECT job_id FROM remote_events")} == {theirs, theirs2}


def test_a_stripe_customers_table_of_another_shape_does_not_stop_a_deletion(client, settings, monkeypatch):
    monkeypatch.setattr(account, "_delete", lambda url, key: pytest.fail("no customer to delete"))
    sign_in(client)
    db = client.app_ref.state.db
    db.run("DROP TABLE IF EXISTS stripe_customers")             # the site makes its own (rhweb/db.py): this is a table of another shape
    db.run("CREATE TABLE stripe_customers (account INTEGER, cus TEXT)")
    db.run("INSERT INTO stripe_customers VALUES (1, 'cus_x')")
    assert delete(client).status_code == 200 and not me(client)
