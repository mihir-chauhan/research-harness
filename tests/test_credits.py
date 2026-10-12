"""Credits: a free allowance that pays for CPU studies only, paid credits for GPU studies, and GPU
studies closed until a GPU host is connected (rhweb/billing.py, rhweb/compute.py)."""
from __future__ import annotations

import sqlite3
import threading

import pytest

from conftest import sign_in, wait_for
from test_redteam2 import github_users, site, to_approval  # noqa: F401  (fixtures)

from rhweb import billing, compute
from rhweb.db import DB, now


@pytest.fixture
def ledger(tmp_path):
    db = DB(tmp_path / "t.db")
    db.run("INSERT INTO users(login, name, auth, created) VALUES ('ada', 'Ada', 'dev', ?)", (now(),))
    return billing.Ledger(db)


def rows(ledger, pid):
    return [(r["kind"], r["pool"], r["delta"]) for r in
            ledger.db.all(f"SELECT kind, {billing._POOL} AS pool, delta FROM ledger WHERE project_id=? ORDER BY id", (pid,))]


# ------------------------------------------------------------------ classes and prices
def test_a_brief_that_names_a_gpu_is_never_priced_or_classed_as_cpu():
    assert billing.study_class("cpu") == "cpu-basic" and billing.study_class(None) == "cpu-basic"
    assert billing.study_class("CPU (8 cores)") == "cpu-basic" and billing.study_class("laptop") == "cpu-basic"
    for word in ("gpu", "GPU-T4", "gpu-h100", "one A100", "single GPU (cuda)", "cuda"):
        assert billing.study_class(word) == "gpu", word
    assert billing.hardware_key("gpu") == billing.DEFAULT_GPU and billing.hardware_key("gpu-a100") == "gpu-a100"
    cpu, gpu = billing.estimate("quick", "cpu", 60), billing.estimate("quick", "a gpu please", 60)
    assert cpu["study_class"] == "cpu-basic" and gpu["study_class"] == "gpu" and gpu["compute"] > cpu["compute"]
    assert billing.actual("quick", "gpu", 3600) == billing.actual("quick", billing.DEFAULT_GPU, 3600) > billing.actual("quick", "cpu", 3600)


# ------------------------------------------------------------------ the two pools
def test_free_and_paid_credits_are_counted_apart(ledger):
    ledger.grant_signup(1, 500)
    assert ledger.balances(1) == {"free": 500, "paid": 0, "total": 500}
    ledger.grant(1, 300, paid=True)
    ledger.grant(1, 100)
    assert ledger.balances(1) == {"free": 600, "paid": 300, "total": 900} and ledger.balance(1) == 900
    billing.TestCheckout(ledger).buy(1, "starter")
    assert ledger.balances(1)["paid"] == 1300
    ledger.grant(1, -100)                                   # the owner takes credits back
    assert ledger.balances(1) == {"free": 500, "paid": 1300, "total": 1800}
    with pytest.raises(ValueError):
        ledger.add(1, 5, "grant", pool="gold")


def test_a_cpu_hold_spends_free_credits_first_and_the_charge_follows(ledger):
    ledger.grant(1, 100)
    ledger.grant(1, 500, paid=True)
    ledger.hold(1, "p1", 160)
    assert rows(ledger, "p1") == [("hold", "free", -100), ("hold", "paid", -60)]
    assert ledger.balances(1) == {"free": 0, "paid": 440, "total": 440}
    assert ledger.settle(1, "p1", 130) == 130               # 100 from the free part of the hold, 30 from the paid part
    assert rows(ledger, "p1")[2:] == [("release", "free", 100), ("release", "paid", 60), ("charge", "free", -100), ("charge", "paid", -30)]
    assert ledger.balances(1) == {"free": 0, "paid": 470, "total": 470}
    assert ledger.settle(1, "p1", 130) == 0                 # settled once


def test_a_gpu_hold_takes_paid_credits_only_and_free_credits_cannot_cover_it(ledger):
    ledger.grant(1, 5000)                                   # a large free balance still rents no GPU
    with pytest.raises(billing.InsufficientCredits) as e:
        ledger.hold(1, "g1", 180, paid_only=True)
    assert e.value.paid_only and e.value.balance == 0 and e.value.needed == 180
    assert "purchased credits" in e.value.message() and "free credits cover CPU studies only" in e.value.message()
    assert rows(ledger, "g1") == [] and ledger.balances(1)["free"] == 5000      # nothing held
    ledger.grant(1, 179, paid=True)
    with pytest.raises(billing.InsufficientCredits):
        ledger.hold(1, "g1", 180, paid_only=True)
    ledger.grant(1, 1, paid=True)
    ledger.hold(1, "g1", 180, paid_only=True)
    assert rows(ledger, "g1") == [("hold", "paid", -180)]
    assert ledger.settle(1, "g1", 9999) == 180              # never more than was held
    assert ledger.balances(1) == {"free": 5000, "paid": 0, "total": 5000}


def test_a_hold_is_refused_whole_when_the_balance_is_short(ledger):
    ledger.grant(1, 100)
    with pytest.raises(billing.InsufficientCredits) as e:
        ledger.hold(1, "p1", 101)
    assert not e.value.paid_only and e.value.message("The revision") == "The revision needs 101 credits and you have 100. Add credits to start it."
    assert rows(ledger, "p1") == []


def test_two_holds_at_once_cannot_both_spend_the_same_credits(ledger):
    ledger.grant(1, 150, paid=True)
    results = []

    def take(pid):
        try:
            ledger.hold(1, pid, 100, paid_only=True)
            results.append("held")
        except billing.InsufficientCredits:
            results.append("refused")
    ts = [threading.Thread(target=take, args=(f"p{i}",)) for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == ["held"] + ["refused"] * 7 and ledger.balances(1)["paid"] == 50


def test_a_ledger_from_before_the_pools_opens_and_reads_right(tmp_path):
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.executescript("""CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, login TEXT UNIQUE NOT NULL, name TEXT, avatar_url TEXT,
                         auth TEXT NOT NULL, token_enc TEXT, created TEXT NOT NULL);
                       CREATE TABLE ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, ts TEXT NOT NULL,
                         delta INTEGER NOT NULL, kind TEXT NOT NULL, project_id TEXT, note TEXT);
                       INSERT INTO users(login, auth, created) VALUES ('old', 'dev', 'x');
                       INSERT INTO ledger(user_id, ts, delta, kind, project_id) VALUES
                         (1,'t',500,'grant',NULL), (1,'t',1000,'purchase_test',NULL),
                         (1,'t',-160,'hold','a'), (1,'t',160,'release','a'), (1,'t',-700,'charge','a'),
                         (1,'t',-160,'hold','b');""")
    c.commit(); c.close()
    ledger = billing.Ledger(DB(path))
    # 1500 came in, 700 was spent (more than the free 500, so 200 of it was bought credits) and 160 is on hold
    assert ledger.balances(1) == {"free": 0, "paid": 640, "total": 640}
    assert ledger.settle(1, "b", 50) == 50 and ledger.balances(1)["total"] == 750      # the hold made before the upgrade settles
    ledger.hold(1, "c", 100, paid_only=True)
    assert rows(ledger, "c") == [("hold", "paid", -100)]


def test_the_card_processor_is_a_stub_that_gives_nothing(ledger):
    r = billing.StripeCheckout(ledger).buy(1, "starter")
    assert not r.ok and "not connected" in r.message and ledger.balance(1) == 0


# ------------------------------------------------------------------ the gate at run start
def make_gpu(client, pid, hardware="gpu-t4"):
    db = client.app_ref.state.db
    brief = {**db.project(pid)["brief"], "hardware": hardware}
    est = billing.estimate("quick", hardware, brief.get("est_minutes", 30))["total"]
    db.update_project(pid, brief=brief, est_credits=est)
    return est


@pytest.fixture
def gpu_host(monkeypatch):
    """A GPU host is connected (the dispatcher itself is not what these tests are about)."""
    monkeypatch.setitem(compute.GPU_BACKENDS, "testgpu", object())
    return "testgpu"


def test_a_cpu_study_runs_on_the_free_allowance(client):
    sign_in(client)
    pid = to_approval(client)
    s = client.get(f"/api/projects/{pid}").json()
    assert s["estimate"]["study_class"] == "cpu-basic" and s["balances"] == {"free": 500, "paid": 0, "total": 500} and "start_blocked" not in s
    assert client.post(f"/api/projects/{pid}/start", json={}).status_code == 200
    ledger, db = client.app_ref.state.ledger, client.app_ref.state.db
    assert rows(ledger, pid)[0] == ("hold", "free", -db.project(pid)["est_credits"])
    client.post(f"/api/projects/{pid}/cancel", json={})
    assert client.app_ref.state.runner.wait_idle(60)


def test_a_gpu_study_cannot_start_while_no_gpu_host_is_connected_whatever_the_balance(client):
    sign_in(client)
    pid = to_approval(client)
    make_gpu(client, pid)
    ledger, db, s = client.app_ref.state.ledger, client.app_ref.state.db, client.app_ref.state.settings
    uid = db.project(pid)["user_id"]
    ledger.grant(uid, 100000, paid=True)
    for name in ("", "runpod", "modal"):                    # naming a provider opens nothing: no dispatcher exists for it
        s.gpu_backend = name
        assert not compute.gpu_ready(s)
        state = client.get(f"/api/projects/{pid}").json()
        assert state["start_blocked"]["reason"] == "gpu_closed"
        r = client.post(f"/api/projects/{pid}/start", json={})
        assert r.status_code == 409 and "GPU studies are not open yet" in r.json()["error"]
    assert db.project(pid)["status"] == "awaiting_approval" and rows(ledger, pid) == []
    assert ledger.balances(uid)["paid"] == 100000
    assert "not open yet" in client.get("/credits").text


def test_with_a_gpu_host_a_gpu_study_needs_paid_credits_and_is_charged_to_them(client, gpu_host):
    sign_in(client)
    client.app_ref.state.settings.gpu_backend = gpu_host
    pid = to_approval(client)
    est = make_gpu(client, pid)
    ledger, db, runner = client.app_ref.state.ledger, client.app_ref.state.db, client.app_ref.state.runner
    uid = db.project(pid)["user_id"]
    ledger.grant(uid, 5000)                                 # plenty of free credits
    state = client.get(f"/api/projects/{pid}").json()
    assert state["estimate"]["study_class"] == "gpu" and state["start_blocked"]["reason"] == "credits"
    r = client.post(f"/api/projects/{pid}/start", json={})
    assert r.status_code == 402 and "purchased credits" in r.json()["error"] and f"needs {est}" in r.json()["error"]
    assert db.project(pid)["status"] == "awaiting_approval" and rows(ledger, pid) == []        # refused: nothing held, nothing queued
    ledger.grant(uid, est, paid=True)
    assert "start_blocked" not in client.get(f"/api/projects/{pid}").json()
    assert client.post(f"/api/projects/{pid}/start", json={}).status_code == 200
    assert rows(ledger, pid)[0] == ("hold", "paid", -est)
    done = wait_for(client, pid, {"done", "failed", "cancelled"})
    assert runner.wait_idle(60)
    charged = db.project(pid)["charged_credits"]
    assert done["status"] == "done" and charged > 0
    assert {r[1] for r in rows(ledger, pid)} == {"paid"}    # every row of a GPU run moves paid credits
    assert ledger.balances(uid) == {"free": 5500, "paid": est - charged, "total": 5500 + est - charged}


def test_a_refused_start_does_not_use_up_the_days_starts(make_client, gpu_host):
    client = make_client(daily_starts=1, gpu_backend=gpu_host)
    sign_in(client)
    pid = to_approval(client)
    make_gpu(client, pid)
    for _ in range(3):                                      # were each refusal counted, the second would be a 429
        assert client.post(f"/api/projects/{pid}/start", json={}).status_code == 402


def test_the_revision_of_a_gpu_study_passes_the_same_gate(client):
    sign_in(client)
    pid = to_approval(client)
    make_gpu(client, pid)
    runner, db = client.app_ref.state.runner, client.app_ref.state.db
    with pytest.raises(compute.GpuUnavailable):
        runner._hold(db.project(pid))
    client.app_ref.state.settings.gpu_backend = "testgpu"
    compute.GPU_BACKENDS["testgpu"] = object()
    try:
        with pytest.raises(billing.InsufficientCredits) as e:
            runner._hold(db.project(pid))
        assert e.value.paid_only
    finally:
        del compute.GPU_BACKENDS["testgpu"]


# ------------------------------------------------------------------ the owner's grant
def test_the_owner_grants_free_or_paid_credits_from_the_command_line(settings, monkeypatch, capsys):
    from rhweb import cli
    monkeypatch.setenv("RH_DATA_DIR", str(settings.data_dir))
    cli.main(["grant", "ada", "200"])
    assert "balance 200 (200 free, 0 paid)" in capsys.readouterr().out
    cli.main(["grant", "ada", "1000", "--paid", "--note", "paid by bank transfer"])
    assert "balance 1200 (200 free, 1000 paid)" in capsys.readouterr().out
    cli.main(["balance", "ada"])
    out = capsys.readouterr().out
    assert "ada: balance 1200 (200 free, 1000 paid)" in out and "grant_paid" in out and "paid by bank transfer" in out
    with pytest.raises(SystemExit):
        cli.main(["balance", "nobody"])


def test_the_credits_page_shows_both_balances(client):
    sign_in(client)
    uid = client.app_ref.state.db.one("SELECT id FROM users")["id"]
    client.app_ref.state.ledger.grant(uid, 250, paid=True)
    page = client.get("/credits").text
    assert 'id="bal-free">500<' in page and 'id="bal-paid">250<' in page and "Free credits pay for CPU studies" in page
    r = client.post("/api/credits/checkout", json={"pack": "starter"})
    assert r.status_code == 200 and r.json()["balances"] == {"free": 500, "paid": 1250, "total": 1750}     # bought credits are paid credits


def test_the_no_card_top_up_closes_once_a_gpu_host_is_connected(site, github_users, gpu_host):
    c = site(test_checkout=True, allowed_users={"ada"})
    github_users(c, "ada")
    assert c.post("/api/credits/checkout", json={"pack": "starter"}).status_code == 200
    c.app_ref.state.settings.gpu_backend = gpu_host         # from here its credits would rent a GPU
    r = c.post("/api/credits/checkout", json={"pack": "starter"})
    assert r.status_code == 403 and "not open yet" in r.json()["error"]
    uid = c.app_ref.state.db.one("SELECT id FROM users WHERE login='ada'")["id"]
    assert c.app_ref.state.ledger.balances(uid)["paid"] == 1000
