"""Credits: a free allowance that pays for CPU studies only, paid credits for GPU studies, and GPU
studies for paying accounts once a GPU host is connected (rhweb/billing.py, rhweb/compute.py; tests/test_gpu_pro.py)."""
from __future__ import annotations

import sqlite3
import threading

import pytest

from conftest import confirmed, sign_in, wait_for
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
    for word in ("CPU (8 cores)", "laptop", "cpu 2024 box", "8 vCPU", "AMD EPYC 4344P", "Intel 14900K", "M4 Mac"):
        assert billing.study_class(word) == "cpu-basic", word
    for word in ("gpu", "GPU-T4", "gpu-h100", "one A100", "single GPU (cuda)", "cuda", "CPU + 1 GPU", "cpu/gpu", "2 GPUs",
                 "RTX 4090", "rtx4090", "nvidia card", "V100", "A10G", "Tesla", "gpu_t4", "4gpus", "gpu1", "A6000", "L40S", "one 4090"):
        assert billing.study_class(word) == "gpu", word
    assert billing.hardware_key("gpu") == billing.DEFAULT_GPU and billing.hardware_key("gpu-a100") == "gpu-a100"
    cpu, gpu = billing.estimate("quick", "cpu", 60), billing.estimate("quick", "a gpu please", 60)
    assert cpu["study_class"] == "cpu-basic" and gpu["study_class"] == "gpu" and gpu["compute"] > cpu["compute"]
    assert billing.actual("gpu", 3600, 0) == billing.actual(billing.DEFAULT_GPU, 3600, 0) > billing.actual("cpu", 3600, 0)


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
    assert ledger.settle(1, "g1", 9999, paid_only=True) == 180      # past the hold only paid credits pay, and none are left
    assert ledger.balances(1) == {"free": 5000, "paid": 0, "total": 5000}


def test_a_run_pays_for_what_it_used_past_its_hold_and_never_below_zero(ledger):
    ledger.grant(1, 100)
    ledger.grant(1, 400, paid=True)
    ledger.hold(1, "p1", 160)                               # 100 free, 60 paid
    assert ledger.held("p1") == 160 and ledger.balances(1)["total"] == 340
    assert ledger.settle(1, "p1", 300) == 300               # 140 more than the hold: from the balance
    assert ledger.balances(1) == {"free": 0, "paid": 200, "total": 200} and ledger.held("p1") == 0
    ledger.hold(1, "p2", 150)
    assert ledger.settle(1, "p2", 10_000) == 200            # all there is, and not a credit more
    assert ledger.balances(1) == {"free": 0, "paid": 0, "total": 0}


def test_a_hold_is_topped_up_from_what_the_balance_has(ledger):
    ledger.grant(1, 300)
    ledger.hold(1, "p1", 200)
    assert ledger.top_up(1, "p1", 80) == 80 and ledger.held("p1") == 280 and ledger.balance(1) == 20
    assert ledger.top_up(1, "p1", 80) == 20 and ledger.held("p1") == 300 and ledger.balance(1) == 0      # what is left
    assert ledger.top_up(1, "p1", 80) == 0
    assert ledger.top_up(1, "g1", 50, paid_only=True) == 0  # free credits never top up a GPU run
    assert ledger.settle(1, "p1", 120) == 120 and ledger.balance(1) == 180


def test_the_charge_is_in_proportion_to_measured_use():
    one = dict(mult=1.0)                                                        # list price
    assert billing.actual("cpu", 0, 0, **one) == 0                              # never started: nothing
    assert billing.actual("cpu", 3600, 0, **one) == 20                          # an hour of CPU, no model
    assert billing.actual("cpu", 7200, 0, **one) == 2 * billing.actual("cpu", 3600, 0, **one)
    assert billing.actual("cpu", 3600, 5.0, **one) == 20 + 500                  # $5 of tokens at list price
    assert billing.actual("cpu", 7200, 10.0, **one) == 2 * billing.actual("cpu", 3600, 5.0, **one)   # twice the use, twice the cost
    assert billing.actual("cpu", 1800, 2.5, **one) < billing.actual("cpu", 3600, 5.0, **one)
    assert billing.actual("cpu", 3600, 5.0, mult=0.5) == 20 + 250               # RH_MODEL_PRICE_MULT
    assert billing.actual("cpu", 600, None, agent_seconds=600, **one) == 3 + 100     # tokens not reported: the agent's minutes
    est = billing.estimate("quick", "cpu", 60, **one)
    assert est["research_fee"] == 600 and est["compute"] == 20 and est["total"] == 620
    assert billing.estimate("quick", "cpu", 120, **one)["total"] == 2 * est["total"]
    # the default: a third of list price, for the model's work only (the hardware rates are the platform's own)
    assert billing.MODEL_PRICE_MULT == 0.33 and billing.actual("cpu", 3600, 6.0) == 20 + 198
    assert billing.estimate("quick", "cpu", 60)["total"] == 198 + 20


def test_a_gpu_hold_of_nothing_is_refused(ledger):
    ledger.grant(1, 500)
    with pytest.raises(billing.InsufficientCredits):
        ledger.hold(1, "g0", 0, paid_only=True)
    ledger.hold(1, "c0", 0)                                 # a CPU hold of nothing is what it always was
    assert rows(ledger, "g0") == []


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


# ------------------------------------------------------------------ the gate at run start
def make_gpu(client, pid, hardware="gpu-t4"):
    db = client.app_ref.state.db
    brief = {**db.project(pid)["brief"], "hardware": hardware}
    est = billing.estimate("quick", hardware, brief.get("est_minutes", 30))["total"]
    db.update_project(pid, brief=brief, est_credits=est)
    return est


def make_pro(client):
    """Put every account on the Pro plan (on the site the Stripe subscription's webhooks do this)."""
    client.app_ref.state.db.run("UPDATE users SET plan='pro'")


@pytest.fixture
def gpu_host(monkeypatch, settings):
    """A GPU host is connected and GPU studies are on the capability list (the dispatcher itself is not what these
    tests are about)."""
    monkeypatch.setitem(compute.GPU_BACKENDS, "testgpu", object())
    monkeypatch.setattr(settings, "study_classes", ("cpu-mac", "gpu"))
    return "testgpu"


def test_a_cpu_study_runs_on_the_free_allowance(client):
    sign_in(client)
    pid = to_approval(client)
    s = client.get(f"/api/projects/{pid}").json()
    assert s["estimate"]["study_class"] == "cpu-basic" and s["balances"] == {"free": 500, "paid": 0, "total": 500} and "start_blocked" not in s
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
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
        r = client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid))
        assert r.status_code == 409 and "GPU studies are not open yet" in r.json()["error"]
    assert db.project(pid)["status"] == "awaiting_approval" and rows(ledger, pid) == []
    assert ledger.balances(uid)["paid"] == 100000
    assert "not open yet" in client.get("/credits").text


def test_with_a_gpu_host_a_gpu_study_needs_paid_credits_and_is_charged_to_them(client, gpu_host):
    sign_in(client)
    make_pro(client)
    client.app_ref.state.settings.gpu_backend = gpu_host
    pid = to_approval(client)
    est = make_gpu(client, pid)
    ledger, db, runner = client.app_ref.state.ledger, client.app_ref.state.db, client.app_ref.state.runner
    uid = db.project(pid)["user_id"]
    ledger.grant(uid, 5000)                                 # plenty of free credits
    state = client.get(f"/api/projects/{pid}").json()
    assert state["estimate"]["study_class"] == "gpu" and state["start_blocked"]["reason"] == "credits"
    r = client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid))
    assert r.status_code == 402 and "purchased credits" in r.json()["error"] and f"needs {est}" in r.json()["error"]
    assert db.project(pid)["status"] == "awaiting_approval" and rows(ledger, pid) == []        # refused: nothing held, nothing queued
    ledger.grant(uid, est, paid=True)
    assert "start_blocked" not in client.get(f"/api/projects/{pid}").json()
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    assert rows(ledger, pid)[0] == ("hold", "paid", -est)
    done = wait_for(client, pid, {"done", "failed", "cancelled"})
    assert runner.wait_idle(60)
    charged = db.project(pid)["charged_credits"]
    assert done["status"] == "done" and charged > 0
    assert {r[1] for r in rows(ledger, pid)} == {"paid"}    # every row of a GPU run moves paid credits
    assert ledger.balances(uid) == {"free": 5500, "paid": est - charged, "total": 5500 + est - charged}


def test_test_topup_credits_do_not_unlock_gpu_studies_but_real_paid_credits_do(client, gpu_host):
    sign_in(client)
    client.app_ref.state.settings.gpu_backend = gpu_host     # even with a GPU host connected
    pid = to_approval(client)
    make_gpu(client, pid)
    ledger, db = client.app_ref.state.ledger, client.app_ref.state.db
    uid = db.project(pid)["user_id"]
    assert client.post("/api/credits/checkout", json={"pack": "group"}).status_code == 200      # 24000 bought credits (test top-up)
    assert billing.plan_of(db, uid) == "basic" and ledger.balances(uid)["paid"] == 24000
    state = client.get(f"/api/projects/{pid}").json()       # the no-card test top-up is not money: still a free account
    assert state["start_blocked"]["reason"] == "credits" and state["start_blocked"]["gpu"] and "paying accounts" in state["start_blocked"]["message"]
    r = client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid))
    assert r.status_code == 409 and "paying accounts" in r.json()["error"]
    assert db.project(pid)["status"] == "awaiting_approval" and rows(ledger, pid) == [] and ledger.balances(uid)["paid"] == 24000
    ledger.grant(uid, 100000, paid=True)                    # paid credits (the owner's paid grant): a paying account
    assert "start_blocked" not in client.get(f"/api/projects/{pid}").json()
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    assert rows(ledger, pid)[0] == ("hold", "paid", -db.project(pid)["est_credits"])     # held against paid credits alone
    client.post(f"/api/projects/{pid}/cancel", json={})
    assert client.app_ref.state.runner.wait_idle(60)


def test_the_pro_plan_is_a_subscription_not_a_credit_pack(shop, client):
    assert [(p["id"], p["buy"]) for p in billing.PLANS] == [("basic", True), ("pro", True)]
    assert not any("pro" in p["id"] for p in billing.PACKS)
    for c in (shop(), client):
        sign_in(c)
        page = c.get("/credits").text
        assert "<strong>Pro</strong>" in page and "GPU studies run on purchased credits or Pro" in page
        assert 'data-pack="pro"' not in page and "Your plan" in page
        assert ('data-pro="pro"' in page) == (c is not client)      # the Go Pro button only where Stripe is connected
        for pack in ("pro", "Pro", "plan-pro"):
            r = c.post("/api/credits/checkout", json={"pack": pack})
            assert r.status_code == 400 and "url" not in r.json()
    uid = shop().app_ref.state.db.one("SELECT id FROM users")["id"]
    assert billing.plan_of(shop().app_ref.state.db, uid) == "basic"


def test_a_refused_start_does_not_use_up_the_days_starts(make_client, gpu_host):
    client = make_client(daily_starts=1, gpu_backend=gpu_host)
    sign_in(client)
    make_pro(client)
    pid = to_approval(client)
    make_gpu(client, pid)
    for _ in range(3):                                      # were each refusal counted, the second would be a 429
        assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 402


def test_the_revision_of_a_gpu_study_passes_the_same_gate(client):
    sign_in(client)
    pid = to_approval(client)
    make_gpu(client, pid)
    runner, db = client.app_ref.state.runner, client.app_ref.state.db
    with pytest.raises(compute.GpuUnavailable):
        runner._hold(db.project(pid))
    client.app_ref.state.settings.gpu_backend = "testgpu"
    client.app_ref.state.settings.study_classes = ("cpu-mac", "gpu")
    compute.GPU_BACKENDS["testgpu"] = object()
    try:
        with pytest.raises(compute.GpuUnavailable):         # a GPU host alone opens nothing: the account is on Basic
            runner._hold(db.project(pid))
        make_pro(client)
        with pytest.raises(billing.InsufficientCredits) as e:
            runner._hold(db.project(pid))
        assert e.value.paid_only
    finally:
        del compute.GPU_BACKENDS["testgpu"]


def gpu_briefs(monkeypatch, runner, hardware="one A100"):
    """The agent writes a brief that asks for a GPU, in words of its own."""
    real = runner.backend.brief
    monkeypatch.setattr(runner.backend, "brief", lambda *a, **k: {**real(*a, **k), "hardware": hardware})


def test_a_gpu_brief_waits_for_its_owner_and_its_confirmed_start_is_refused_with_nothing_held(site, github_users, monkeypatch, gpu_host):
    """A brief that asks for a GPU, in the agent's own words, is priced as a GPU and waits for its owner like any
    brief. Its start, confirmed, meets the gate of every run: no Pro plan, no GPU run, whatever was bought."""
    from test_autostart import answer
    c = site(gpu_backend=gpu_host, signup_credits=5000, max_active_studies=0, daily_studies=0, daily_starts=0)
    runner, db, ledger = c.app_ref.state.runner, c.app_ref.state.db, c.app_ref.state.ledger
    gpu_briefs(monkeypatch, runner)
    ran = []
    monkeypatch.setattr(runner.backend, "run", lambda ctx: ran.append(ctx.project_id))
    github_users(c, "gina")
    uid = db.one("SELECT id FROM users WHERE login='gina'")["id"]
    pid, r = answer(c)                                      # free credits only and a connected host: no GPU run
    assert r.status_code == 409 and "paying accounts" in r.json()["error"]
    state = c.get(f"/api/projects/{pid}").json()
    assert state["status"] == "awaiting_approval" and state["start_blocked"]["reason"] == "credits" and state["start_blocked"]["gpu"]
    p = db.project(pid)
    hw = billing.hardware_key("one A100")                  # the price row the agent's words mean: a GPU, never the CPU's
    assert p["brief"]["hardware"] == hw != "cpu" and p["est_credits"] == billing.estimate("quick", hw, p["brief"].get("est_minutes", 30))["total"]
    assert rows(ledger, pid) == [] and not ran and not p["charged_credits"]        # nothing held, nothing run, nothing charged
    assert ledger.balances(uid) == {"free": 5000, "paid": 0, "total": 5000}


def test_with_pro_and_a_gpu_host_a_confirmed_gpu_study_is_held_against_paid_credits_alone(site, github_users, monkeypatch, gpu_host):
    from test_autostart import answer
    c = site(gpu_backend=gpu_host, signup_credits=5000, max_active_studies=0, daily_studies=0, daily_starts=0)
    runner, db, ledger = c.app_ref.state.runner, c.app_ref.state.db, c.app_ref.state.ledger
    gpu_briefs(monkeypatch, runner, "gpu-t4")
    from rhweb.agent.backends import AgentError

    def stop_here(ctx):
        raise AgentError("the test ends the run here")
    monkeypatch.setattr(runner.backend, "run", stop_here)
    github_users(c, "hank")
    make_pro(c)
    uid = db.one("SELECT id FROM users WHERE login='hank'")["id"]
    first, r = answer(c)                                    # 5000 free credits rent no GPU
    assert r.status_code == 402 and "purchased credits" in r.json()["error"] and rows(ledger, first) == []
    est = db.project(first)["est_credits"]
    ledger.grant(uid, est, paid=True)
    second, r = answer(c)
    assert r.status_code == 200
    state = wait_for(c, second, {"failed", "done", "cancelled"})
    assert runner.wait_idle(60)
    assert state["error"].startswith("the test ends the run here")
    got = rows(ledger, second)
    assert got[0] == ("hold", "paid", -est) and {r[1] for r in got} == {"paid"}    # every row of a GPU run moves paid credits
    assert ledger.balances(uid)["free"] == 5000


def test_with_pro_and_a_gpu_host_gpu_studies_stay_closed_until_the_capability_list_names_them(site, github_users, monkeypatch, gpu_host):
    c = site(gpu_backend=gpu_host, signup_credits=5000, study_classes=("cpu-mac",))
    runner, db, ledger = c.app_ref.state.runner, c.app_ref.state.db, c.app_ref.state.ledger
    gpu_briefs(monkeypatch, runner, "gpu-t4")
    github_users(c, "hal")
    make_pro(c)
    uid = db.one("SELECT id FROM users WHERE login='hal'")["id"]
    ledger.grant(uid, 100000, paid=True)
    pid = to_approval(c)
    assert c.get(f"/api/projects/{pid}").json()["start_blocked"]["reason"] == "gpu_closed"
    assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 409 and rows(ledger, pid) == []
    assert compute.open_classes(c.app_ref.state.settings, "pro") == ("cpu-mac",)


def test_a_confirmed_cpu_study_spends_free_credits_first(site, github_users, monkeypatch):
    from test_autostart import answer
    c = site(signup_credits=100, max_active_studies=0, daily_studies=0, daily_starts=0)
    runner, db, ledger = c.app_ref.state.runner, c.app_ref.state.db, c.app_ref.state.ledger
    monkeypatch.setattr(runner.backend, "brief", (lambda real: lambda *a, **k: {**real(*a, **k), "hardware": "a laptop"})(runner.backend.brief))
    from rhweb.agent.backends import AgentError

    def stop_here(ctx):
        raise AgentError("the test ends the run here")
    monkeypatch.setattr(runner.backend, "run", stop_here)
    github_users(c, "ivy")
    uid = db.one("SELECT id FROM users WHERE login='ivy'")["id"]
    ledger.grant(uid, 1000, paid=True)
    pid, _ = answer(c)
    wait_for(c, pid, {"failed", "done", "cancelled"})
    assert runner.wait_idle(60)
    p = db.project(pid)
    assert p["brief"]["hardware"] == "cpu"                  # a word that is not one of our price rows is stored as the row it means
    got = rows(ledger, pid)
    assert got[:2] == [("hold", "free", -100), ("hold", "paid", -(p["est_credits"] - 100))]
    assert sum(r[2] for r in got) == -p["charged_credits"] and ledger.balances(uid)["total"] == 1100 - p["charged_credits"]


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


def test_a_grant_made_before_the_first_sign_in_waits_for_it_and_comes_on_top_of_the_welcome_credits(settings, make_client, monkeypatch, capsys):
    from rhweb import cli
    monkeypatch.setenv("RH_DATA_DIR", str(settings.data_dir))
    cli.main(["grant", "tester", "500", "--note", "manual grant by the owner"])       # no such account yet
    assert "balance 500 (500 free, 0 paid)" in capsys.readouterr().out
    c = make_client()                                       # the person signs in for the first time (as "tester")
    sign_in(c)
    u = c.app_ref.state.db.one("SELECT id FROM users WHERE login='tester'")
    assert c.app_ref.state.ledger.balances(u["id"]) == {"free": 1000, "paid": 0, "total": 1000}
    notes = [r["note"] for r in c.app_ref.state.db.all("SELECT note FROM ledger WHERE user_id=? ORDER BY id", (u["id"],))]
    assert notes == ["manual grant by the owner", "welcome credits"]
    sign_in(c)                                              # and the welcome credits come once
    assert c.app_ref.state.ledger.balance(u["id"]) == 1000


def test_grants_written_into_the_settings_are_applied_once_and_wait_for_the_first_sign_in(make_client, caplog):
    c = make_client(pending_grants="tester=500, Someone-Else=2000!paid, bad entry, x=0, =5, a_b=5")
    db, ledger = c.app_ref.state.db, c.app_ref.state.ledger
    uid = db.one("SELECT id FROM users WHERE login='tester'")["id"]             # the account was made for the grant
    assert ledger.balances(uid) == {"free": 500, "paid": 0, "total": 500}
    other = db.one("SELECT id FROM users WHERE login='Someone-Else'")["id"]
    assert ledger.balances(other) == {"free": 0, "paid": 2000, "total": 2000}
    assert db.one("SELECT COUNT(*) AS n FROM users")["n"] == 2 and caplog.text.count("not understood") == 4
    row = db.one("SELECT kind, note, ref FROM ledger WHERE user_id=?", (uid,))
    assert row == {"kind": "grant", "note": "manual grant by Mihir", "ref": "owner-grant:tester:500"}
    sign_in(c)                                              # the first sign-in: the welcome credits come on top
    assert ledger.balances(uid)["free"] == 1000
    again = make_client(pending_grants="TESTER=500,someone-else=2000!paid")      # a restart, the login in another case: nothing more
    assert again.app_ref.state.ledger.balances(uid)["free"] == 1000 and again.app_ref.state.ledger.balances(other)["paid"] == 2000
    assert make_client(pending_grants="tester=250").app_ref.state.ledger.balances(uid)["free"] == 1250       # another amount is another grant


def test_a_startup_grant_does_not_repeat_a_grant_already_made_by_hand_under_the_same_note(make_client):
    c = make_client()
    db, ledger = c.app_ref.state.db, c.app_ref.state.ledger
    db.run("INSERT INTO users(login, name, auth, created) VALUES ('avikam-chauhan', 'Avikam Chauhan', 'github', ?)", (now(),))
    uid = db.one("SELECT id FROM users WHERE login='avikam-chauhan'")["id"]
    db.run("INSERT INTO ledger(user_id, ts, delta, kind, project_id, note) VALUES (?,?,?,?,?,?)", (uid, now(), 500, "grant", None, "manual grant by Mihir"))
    again = make_client(pending_grants="Avikam-Chauhan=500")                      # the same grant, named in the settings: not a second one
    assert again.app_ref.state.ledger.balances(uid)["total"] == 500
    assert db.one("SELECT COUNT(*) AS n FROM ledger WHERE user_id=?", (uid,))["n"] == 1
    assert make_client(pending_grants="avikam-chauhan=300").app_ref.state.ledger.balances(uid)["total"] == 800     # another amount is another grant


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


# ------------------------------------------------------------------ buying credits by card (Stripe Checkout)
import hashlib  # noqa: E402
import hmac  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402

WHSEC, SK, PK = "whsec_test_secret", "sk_test_abc123", "pk_test_abc123"


def signed(payload: bytes, secret=WHSEC, at=None):
    t = int(time.time() if at is None else at)
    return f"t={t},v1={hmac.new(secret.encode(), str(t).encode() + b'.' + payload, hashlib.sha256).hexdigest()}"


def paid_event(user_id, pack="starter", session="cs_test_1", amount=1000, **over):
    obj = {"id": session, "object": "checkout.session", "mode": "payment", "payment_status": "paid", "amount_total": amount,
           "currency": "usd", "metadata": {"user_id": str(user_id), "pack": pack}}
    return {"id": "evt_1", "type": "checkout.session.completed", "livemode": False, "data": {"object": {**obj, **over}}}


class FakeStripe:
    """Stands in for api.stripe.com: records what was asked, answers with a Checkout page address."""

    def __init__(self):
        self.calls, self.status, self.session = [], 200, "cs_test_1"

    def __call__(self, url, form, key):
        self.calls.append((url, form, key))
        return self.status, {"id": self.session, "url": f"https://checkout.stripe.com/c/pay/{self.session}"}


@pytest.fixture
def shop(make_client):
    """A site with Stripe test keys, signed in as the owner; `.stripe` is the fake processor."""
    def make(**over):
        c = make_client(**{"stripe_secret_key": SK, "stripe_webhook_secret": WHSEC, "stripe_publishable_key": PK, **over})
        fake = FakeStripe()
        for cell in c.app_ref.routes:                       # the app's own StripeCheckout object, reached through its webhook route
            if getattr(cell, "path", "") == "/stripe/webhook":
                stripe = next(v.cell_contents for v in cell.endpoint.__closure__ if isinstance(v.cell_contents, billing.StripeCheckout))
        stripe._post = fake
        stripe._http = c.api = FakeStripeAPI()
        c.stripe, c.fake = stripe, fake
        sign_in(c)
        return c
    return make


def hook(c, event, **kw):
    body = json.dumps(event).encode()
    return c.post("/stripe/webhook", content=body, headers={"content-type": "application/json", "stripe-signature": signed(body, **kw)})


def test_card_payments_are_off_without_both_keys_and_a_live_key_needs_the_live_switch(ledger):
    S = billing.StripeCheckout
    assert not S(ledger).ready and not S(ledger, SK).ready and not S(ledger, "", WHSEC).ready
    assert S(ledger, SK, WHSEC).ready and not S(ledger, SK, WHSEC).live
    assert not S(ledger, "sk_live_x", WHSEC).ready and S(ledger, "sk_live_x", WHSEC, allow_live=True).ready
    assert not S(ledger, "something_else", WHSEC).ready                # a key that is not plainly a test key is treated as live
    with pytest.raises(billing.PaymentError):
        S(ledger).start(1, "starter", "https://stemma.pub")


def test_buying_a_pack_sends_the_person_to_stripes_page_and_gives_no_credits_yet(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    r = c.post("/api/credits/checkout", json={"pack": "lab"})
    assert r.status_code == 200 and r.json() == {"ok": True, "url": "https://checkout.stripe.com/c/pay/cs_test_1"}
    url, form, key = c.fake.calls[0]
    assert url == "https://api.stripe.com/v1/checkout/sessions" and key == SK
    assert form["mode"] == "payment" and form["line_items[0][price_data][unit_amount]"] == "5000" and form["line_items[0][price_data][currency]"] == "usd"
    assert form["metadata[user_id]"] == str(uid) and form["metadata[pack]"] == "lab" and "/credits?paid=1&payment=" in form["success_url"]
    assert form["metadata[payment]"] == form["payment_intent_data[metadata][payment]"] and form["adaptive_pricing[enabled]"] == "false"
    assert "automatic_tax[enabled]" not in form
    assert not any("card" in k or "number" in k or "cvc" in k for k in form)       # no card field exists on this side at all
    assert c.app_ref.state.ledger.balances(uid)["paid"] == 0             # the browser coming back is not a payment
    assert c.post("/api/credits/checkout", json={"pack": "nope"}).status_code == 400
    page = c.get("/credits").text
    assert "Stripe is in test mode" in page and "data-add-credits" in page
    c.get("/credits?paid=1")
    assert c.app_ref.state.ledger.balances(uid)["paid"] == 0


def test_a_processor_that_fails_charges_nothing_and_shows_no_key(shop):
    c = shop()
    c.fake.status = 401
    r = c.post("/api/credits/checkout", json={"pack": "starter"})
    assert r.status_code == 502 and "Nothing was charged" in r.json()["error"] and SK not in r.text
    c.stripe._post = lambda *a: (_ for _ in ()).throw(RuntimeError(f"boom {SK}"))
    r = c.post("/api/credits/checkout", json={"pack": "starter"})
    assert r.status_code == 502 and SK not in r.text
    c.stripe._post = lambda *a: (200, {"url": "https://evil.example/pay"})        # only Stripe's own page is an answer
    assert c.post("/api/credits/checkout", json={"pack": "starter"}).status_code == 502


def test_a_signed_paid_event_adds_the_packs_credits_once(shop):
    c = shop()
    ledger = c.app_ref.state.ledger
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    r = hook(c, paid_event(uid))
    assert r.status_code == 200 and r.json() == {"ok": True, "handled": "checkout.session.completed", "credits": 1000}
    assert ledger.balances(uid) == {"free": 500, "paid": 1000, "total": 1500}
    for _ in range(3):                                      # Stripe sends an event again when it is unsure: counted once
        assert hook(c, paid_event(uid)).json() == {"ok": True, "handled": "duplicate", "credits": 0}       # the same event id
    # another event for the same session (Stripe sends both for some payment methods): the session is counted once
    assert hook(c, {**paid_event(uid), "id": "evt_2", "type": "checkout.session.async_payment_succeeded"}).json()["credits"] == 0
    assert ledger.balances(uid)["paid"] == 1000
    row = ledger.db.one("SELECT kind, pool, ref, note FROM ledger WHERE ref IS NOT NULL")
    assert row["kind"] == "purchase" and row["pool"] == "paid" and row["ref"] == "stripe:cs_test_1" and "test mode" in row["note"]
    assert hook(c, {**paid_event(uid, pack="lab", session="cs_test_2", amount=5000), "id": "evt_3"}).json()["credits"] == 5500       # another payment counts


def test_a_webhook_that_is_unsigned_altered_old_or_signed_with_another_secret_is_refused(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    body = json.dumps(paid_event(uid)).encode()
    post = lambda b, sig: c.post("/stripe/webhook", content=b, headers={"content-type": "application/json", **({"stripe-signature": sig} if sig else {})})  # noqa: E731
    assert post(body, None).status_code == 400
    assert post(body, "t=1,v1=00").status_code == 400
    assert post(body, signed(body, secret="whsec_other")).status_code == 400
    assert post(body.replace(b"starter", b"group "), signed(body)).status_code == 400            # the body was changed after signing
    assert post(body, signed(body, at=time.time() - 3600)).status_code == 400                    # a recorded event played again later
    assert post(b"[1]", signed(b"[1]")).status_code == 400
    assert c.app_ref.state.ledger.balances(uid)["paid"] == 0
    assert post(body, signed(body)).status_code == 200 and c.app_ref.state.ledger.balances(uid)["paid"] == 1000


def test_a_signed_event_that_is_not_a_paid_pack_at_its_price_adds_nothing(shop):
    c = shop()
    ledger = c.app_ref.state.ledger
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    ev = paid_event(uid)
    others = [paid_event(uid, payment_status="unpaid"), paid_event(uid, amount=1), paid_event(uid, pack="group"),      # $10 paid, $200 pack named
              paid_event(uid, currency="inr"), paid_event(uid, mode="subscription"), paid_event(9999), paid_event(uid, pack="nope"),
              paid_event(uid, session="pi_123"), {**ev, "type": "charge.succeeded"}, {**ev, "livemode": True},
              {"id": "evt_x", "type": "checkout.session.completed"}, paid_event(uid, metadata={"pack": "starter"}),
              paid_event(uid, metadata={"user_id": "1 OR 1=1", "pack": "starter"})]
    for i, e in enumerate(others):
        r = hook(c, {**e, "id": f"evt_o{i}"})
        assert r.status_code == 200 and r.json()["credits"] == 0, i
    assert ledger.balances(uid)["paid"] == 0


def test_money_taken_that_cannot_be_matched_to_a_pack_is_said_loudly_and_never_guessed(shop, caplog):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    for i, e in enumerate([paid_event(uid, amount=900), paid_event(uid, currency="eur"), paid_event(uid, pack="retired"), paid_event(9999)]):
        caplog.clear()
        r = hook(c, {**e, "id": f"evt_u{i}"})
        assert r.json() == {"ok": True, "handled": "paid_not_fulfilled", "credits": 0}, i
        assert "PAID BUT NOT FULFILLED" in caplog.text and "cs_test_1" in caplog.text and WHSEC not in caplog.text
    assert c.app_ref.state.ledger.balances(uid)["paid"] == 0
    caplog.clear()
    hook(c, {**paid_event(uid, payment_status="unpaid", amount=900), "id": "evt_u9"})        # nothing was paid: nothing to shout about
    assert "NOT FULFILLED" not in caplog.text


def buy(c, pack="starter", n=1):
    """A whole purchase as Stripe reports it: our checkout call, then the paid session and the charge. Returns our payment id."""
    price = next(p for p in billing.PACKS if p["id"] == pack)["usd"] * 100
    c.fake.session = f"cs_test_b{n}"
    assert c.post("/api/credits/checkout", json={"pack": pack}).status_code == 200
    form = c.fake.calls[-1][1]
    pay, uid = form["metadata[payment]"], int(form["metadata[user_id]"])
    ev = paid_event(uid, pack=pack, session=f"cs_test_b{n}", amount=price, payment_intent=f"pi_{n}")
    ev["data"]["object"]["metadata"]["payment"] = pay
    assert hook(c, {**ev, "id": f"evt_pay{n}"}).json()["credits"] > 0
    return pay, uid


def charge_event(eid, kind, pay, n=1, amount=1000, **over):
    obj = {"id": f"ch_{n}", "object": "charge", "payment_intent": f"pi_{n}", "amount": amount, "amount_refunded": 0, "refunded": False,
           "metadata": {"payment": pay}, "receipt_url": f"https://pay.stripe.com/receipts/payment/abc{n}", **over}
    return {"id": eid, "type": kind, "livemode": False, "data": {"object": obj}}


def dispute_event(eid, kind, n=1, **over):
    return {"id": eid, "type": kind, "livemode": False, "data": {"object": {"id": f"dp_{n}", "object": "dispute", "payment_intent": f"pi_{n}",
                                                                              "charge": f"ch_{n}", "status": "needs_response", **over}}}


def test_the_success_page_says_what_happened_and_links_stripes_receipt(shop):
    c = shop()
    assert c.post("/api/credits/checkout", json={"pack": "starter"}).status_code == 200
    pay = c.fake.calls[-1][1]["metadata[payment]"]
    assert "as soon as the payment is confirmed" in c.get(f"/credits?paid=1&payment={pay}").text         # Stripe has not told us yet
    assert "not completed" in c.get("/credits?paid=0").text
    pay, uid = buy(c)
    hook(c, charge_event("evt_ch1", "charge.succeeded", pay))
    page = c.get(f"/credits?paid=1&payment={pay}").text
    assert "Payment received. 1000 credits" in page and 'href="https://pay.stripe.com/receipts/payment/abc1"' in page and "Card payments" in page
    hook(c, charge_event("evt_ch2", "charge.succeeded", pay, receipt_url="javascript:alert(1)"))        # only Stripe's own address is ever a link
    assert "javascript:" not in c.get("/credits").text and "abc1" in c.get("/credits").text
    for q in ("/credits?paid=1&payment=" + "0" * 32, "/credits?paid=1&payment=x", "/credits?paid=1"):       # no payment of this account's: nothing is said
        assert "Payment received" not in c.get(q).text and "as soon as the payment is confirmed" not in c.get(q).text


def test_someone_elses_payment_is_not_shown(shop, site, github_users):
    c = shop()
    pay, uid = buy(c)
    other = billing.StripeCheckout(c.app_ref.state.ledger, SK, WHSEC)
    assert other.payment_of(uid, pay) and other.payment_of(uid + 1, pay) is None and other.payments(uid + 1) == []


def test_a_refund_takes_the_credits_back_in_proportion_and_once(shop):
    c = shop()
    ledger = c.app_ref.state.ledger
    pay, uid = buy(c)
    assert ledger.balances(uid)["paid"] == 1000
    r = hook(c, charge_event("evt_r1", "charge.refunded", pay, amount_refunded=250))                 # a quarter of the money back
    assert r.json() == {"ok": True, "handled": "charge.refunded", "credits": -250} and ledger.balances(uid)["paid"] == 750
    assert hook(c, charge_event("evt_r1", "charge.refunded", pay, amount_refunded=250)).json()["handled"] == "duplicate"
    assert hook(c, charge_event("evt_r1b", "charge.refunded", pay, amount_refunded=250)).json()["credits"] == 0      # the same refund under a new event id
    assert hook(c, charge_event("evt_r2", "charge.refunded", pay, amount_refunded=1000, refunded=True)).json()["credits"] == -750
    assert ledger.balances(uid) == {"free": 500, "paid": 0, "total": 500}
    assert hook(c, charge_event("evt_r3", "charge.refunded", pay, amount_refunded=1000, refunded=True)).json()["credits"] == 0
    kinds = [r["kind"] for r in ledger.db.all("SELECT kind FROM ledger WHERE ref LIKE 'stripe:%' ORDER BY id")]
    assert kinds == ["purchase", "refund", "refund"] and "refunded" in c.get("/credits").text
    assert hook(c, charge_event("evt_r4", "charge.refunded", "f" * 32, n=77, amount_refunded=1000)).json()["credits"] == 0           # not a payment of ours
    assert ledger.balances(uid) == {"free": 500, "paid": 0, "total": 500}


def test_refunded_credits_that_were_already_spent_leave_the_account_owing(shop):
    c = shop()
    ledger = c.app_ref.state.ledger
    pay, uid = buy(c)
    ledger.hold(uid, "p1", 1400)                            # 500 free + 900 paid
    assert ledger.settle(uid, "p1", 1400) == 1400
    hook(c, charge_event("evt_r1", "charge.refunded", pay, amount_refunded=1000, refunded=True))
    assert ledger.balances(uid) == {"free": -900, "paid": 0, "total": -900}
    with pytest.raises(billing.InsufficientCredits):
        ledger.hold(uid, "p2", 1)                           # nothing runs until the account is square again


def test_a_dispute_withdraws_the_credits_and_winning_it_returns_them(shop):
    c = shop()
    ledger = c.app_ref.state.ledger
    pay, uid = buy(c)
    r = hook(c, dispute_event("evt_d1", "charge.dispute.created"))
    assert r.json() == {"ok": True, "handled": "charge.dispute.created", "credits": -1000} and ledger.balances(uid)["paid"] == 0
    assert hook(c, dispute_event("evt_d1b", "charge.dispute.created")).json()["credits"] == 0           # told twice: withdrawn once
    assert "disputed" in c.get("/credits").text
    assert hook(c, dispute_event("evt_d2", "charge.dispute.closed", status="won")).json()["credits"] == 1000
    assert hook(c, dispute_event("evt_d2b", "charge.dispute.closed", status="won")).json()["credits"] == 0
    assert ledger.balances(uid)["paid"] == 1000
    pay2, _ = buy(c, n=2)                                    # a second payment, disputed and lost: its credits stay withdrawn
    hook(c, dispute_event("evt_d3", "charge.dispute.created", n=2))
    assert hook(c, dispute_event("evt_d4", "charge.dispute.closed", n=2, status="lost")).json()["credits"] == 0
    assert ledger.balances(uid)["paid"] == 1000


def test_a_dispute_after_a_part_refund_withdraws_only_what_is_left(shop):
    c = shop()
    ledger = c.app_ref.state.ledger
    pay, uid = buy(c)
    hook(c, charge_event("evt_r1", "charge.refunded", pay, amount_refunded=400))
    assert hook(c, dispute_event("evt_d1", "charge.dispute.created")).json()["credits"] == -600
    assert ledger.balances(uid)["paid"] == 0


def test_a_failed_or_abandoned_payment_gives_and_takes_nothing(shop):
    c = shop()
    ledger = c.app_ref.state.ledger
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    for n, kind in ((1, "checkout.session.async_payment_failed"), (2, "checkout.session.expired")):
        c.fake.session = f"cs_test_f{n}"
        c.post("/api/credits/checkout", json={"pack": "starter"})
        pay = c.fake.calls[-1][1]["metadata[payment]"]
        ev = paid_event(uid, session=f"cs_test_f{n}", payment_status="unpaid")
        ev["data"]["object"]["metadata"]["payment"] = pay
        assert hook(c, {**ev, "id": f"evt_c{n}"}).json()["credits"] == 0                        # completed, not yet paid (a slow method)
        assert hook(c, {**ev, "id": f"evt_f{n}", "type": kind}).json() == {"ok": True, "handled": kind, "credits": 0}
        assert c.stripe.payment_of(uid, pay)["status"] == ("failed" if n == 1 else "expired")
    assert ledger.balances(uid) == {"free": 500, "paid": 0, "total": 500}
    assert "did not go through" in c.get(f"/credits?paid=1&payment={c.stripe.payments(uid)[0]['id']}").text


def test_a_slow_payment_method_is_credited_when_the_money_arrives(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    assert hook(c, {**paid_event(uid, payment_status="unpaid"), "id": "evt_s1"}).json()["credits"] == 0
    assert hook(c, {**paid_event(uid), "id": "evt_s2", "type": "checkout.session.async_payment_succeeded"}).json()["credits"] == 1000


def test_two_deliveries_of_one_payment_at_once_credit_it_once(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    out = []
    ts = [threading.Thread(target=lambda i=i: out.append(c.stripe.handle({**paid_event(uid), "id": f"evt_t{i}"})["credits"])) for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(out) == [0] * 7 + [1000] and c.app_ref.state.ledger.balances(uid)["paid"] == 1000


def test_tax_is_added_by_stripe_only_when_switched_on_and_does_not_upset_the_price_check(shop):
    c = shop(stripe_tax=True)
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    c.post("/api/credits/checkout", json={"pack": "starter"})
    assert c.fake.calls[-1][1]["automatic_tax[enabled]"] == "true"
    assert hook(c, {**paid_event(uid, amount=1070, amount_subtotal=1000), "id": "evt_tax"}).json()["credits"] == 1000     # $10 + $0.70 tax


def test_a_signature_header_with_odd_characters_is_a_refusal_not_an_error(shop):
    c = shop()
    r = c.post("/stripe/webhook", content=b"{}", headers={"content-type": "application/json", "stripe-signature": "t=1,v1=\u00e9".encode("latin-1")})
    assert r.status_code == 400


def test_without_keys_there_is_no_webhook_and_the_test_top_up_is_what_it_was(client):
    sign_in(client)
    body = json.dumps(paid_event(1)).encode()
    assert client.post("/stripe/webhook", content=body, headers={"content-type": "application/json", "stripe-signature": signed(body)}).status_code == 404
    r = client.post("/api/credits/checkout", json={"pack": "starter"})
    assert r.status_code == 200 and r.json()["test_mode"] and "url" not in r.json()


def test_with_stripe_on_any_signed_in_account_may_buy_credits(site, github_users):
    c = site(stripe_secret_key=SK, stripe_webhook_secret=WHSEC, test_checkout=True, allowed_users={"ada"})
    github_users(c, "bob")                                   # signed up freely: sign-up is open
    assert c.post("/api/credits/checkout", json={"pack": "starter"}).status_code != 403


def test_with_stripe_on_the_no_card_top_up_is_closed_for_the_owner_too(shop):
    owner = shop(test_checkout=True)                         # the owner's session goes to the card page: no free paid credits
    r = owner.post("/api/credits/checkout", json={"pack": "starter"})
    assert "url" in r.json() and "credits" not in r.json()
    uid = owner.app_ref.state.db.one("SELECT id FROM users")["id"]
    assert owner.app_ref.state.ledger.balances(uid)["paid"] == 0


def test_the_stripe_keys_never_reach_an_agents_environment(monkeypatch):
    from rhweb.agent.backends import _claude_env, harness_env
    monkeypatch.setenv("RH_STRIPE_SECRET_KEY", SK)
    monkeypatch.setenv("RH_STRIPE_WEBHOOK_SECRET", WHSEC)
    env = _claude_env(harness_env({}))
    assert SK not in env.values() and WHSEC not in env.values()


# ---- the order Stripe's events arrive in must not matter: never more taken back than the pack gave, never less than is owed
def paid_of(c, uid):
    return c.app_ref.state.ledger.balances(uid)["paid"]


def test_a_refund_reported_before_the_payment_itself_still_takes_the_credits_back(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    c.post("/api/credits/checkout", json={"pack": "starter"})
    pay = c.fake.calls[-1][1]["metadata[payment]"]
    # the payment's own event got an error from us and waits for Stripe's retry; the refund's event arrives first
    assert hook(c, charge_event("evt_r1", "charge.refunded", pay, amount_refunded=1000, refunded=True)).json()["credits"] == 0
    ev = paid_event(uid, payment_intent="pi_1")
    ev["data"]["object"]["metadata"]["payment"] = pay
    assert hook(c, {**ev, "id": "evt_p1"}).json()["credits"] == 0           # granted and taken back in the same step
    assert paid_of(c, uid) == 0 and c.stripe.payment_of(uid, pay)["status"] == "refunded"
    kinds = [r["kind"] for r in c.app_ref.state.db.all("SELECT kind FROM ledger WHERE ref LIKE 'stripe:%' ORDER BY id")]
    assert kinds == ["purchase", "refund"]


def test_a_dispute_reported_before_the_payment_keeps_the_credits_withdrawn(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    c.post("/api/credits/checkout", json={"pack": "starter"})
    pay = c.fake.calls[-1][1]["metadata[payment]"]
    hook(c, charge_event("evt_c1", "charge.succeeded", pay))                # this is what tells us the payment's intent id
    assert hook(c, dispute_event("evt_d1", "charge.dispute.created")).json()["credits"] == 0
    ev = paid_event(uid, payment_intent="pi_1")
    ev["data"]["object"]["metadata"]["payment"] = pay
    hook(c, {**ev, "id": "evt_p1"})
    assert paid_of(c, uid) == 0


def test_a_dispute_settled_by_a_full_refund_takes_the_pack_back_once_not_twice(shop):
    c = shop()
    pay, uid = buy(c)
    assert hook(c, dispute_event("evt_d1", "charge.dispute.created", status="warning_needs_response")).json()["credits"] == -1000
    assert hook(c, charge_event("evt_r1", "charge.refunded", pay, amount_refunded=1000, refunded=True)).json()["credits"] == 0
    assert hook(c, dispute_event("evt_d2", "charge.dispute.closed", status="warning_closed")).json()["credits"] == 0
    assert paid_of(c, uid) == 0 and c.app_ref.state.ledger.balances(uid)["total"] == 500        # the free credits are untouched
    assert c.stripe.payment_of(uid, pay)["status"] == "refunded"


def test_a_dispute_then_a_part_refund_then_lost_or_won(shop):
    c = shop()
    pay, uid = buy(c)                                        # lost: everything stays withdrawn, nothing is taken twice
    hook(c, dispute_event("evt_d1", "charge.dispute.created"))
    assert hook(c, charge_event("evt_r1", "charge.refunded", pay, amount_refunded=250)).json()["credits"] == 0
    assert hook(c, dispute_event("evt_d2", "charge.dispute.closed", status="lost")).json()["credits"] == 0
    assert paid_of(c, uid) == 0 and c.stripe.payment_of(uid, pay)["status"] == "dispute_lost"
    assert hook(c, charge_event("evt_r2", "charge.refunded", pay, amount_refunded=1000, refunded=True)).json()["credits"] == 0
    assert hook(c, dispute_event("evt_d3", "charge.dispute.closed", status="won")).json()["credits"] == 0      # lost stays lost
    assert paid_of(c, uid) == 0
    pay2, _ = buy(c, n=2)                                    # won: the credits come back, less the quarter that was refunded
    hook(c, dispute_event("evt_e1", "charge.dispute.created", n=2))
    hook(c, charge_event("evt_s1", "charge.refunded", pay2, n=2, amount_refunded=250))
    assert hook(c, dispute_event("evt_e2", "charge.dispute.closed", n=2, status="won")).json()["credits"] == 750
    assert paid_of(c, uid) == 750 and c.stripe.payment_of(uid, pay2)["status"] == "paid"
    assert hook(c, charge_event("evt_s2", "charge.refunded", pay2, n=2, amount_refunded=1000, refunded=True)).json()["credits"] == -750
    assert paid_of(c, uid) == 0


def test_two_disputes_on_one_charge_and_a_dispute_opened_again_withdraw_the_pack_once(shop):
    c = shop()
    pay, uid = buy(c)
    hook(c, dispute_event("evt_d1", "charge.dispute.created"))
    over = {"id": "dp_other"}
    assert hook(c, dispute_event("evt_d2", "charge.dispute.created", **over)).json()["credits"] == 0
    assert paid_of(c, uid) == 0
    assert hook(c, dispute_event("evt_d3", "charge.dispute.closed", status="won")).json()["credits"] == 0        # the other one is still open
    assert hook(c, dispute_event("evt_d3b", "charge.dispute.closed", status="won", **over)).json()["credits"] == 1000
    assert hook(c, {**dispute_event("evt_d4", "charge.dispute.created"), "created": int(time.time()) + 60}).json()["credits"] == -1000    # the same dispute, opened again later
    assert hook(c, {**dispute_event("evt_d5", "charge.dispute.closed", status="won"), "created": int(time.time()) + 120}).json()["credits"] == 1000
    assert paid_of(c, uid) == 1000
    total = c.app_ref.state.db.one("SELECT SUM(delta) AS s FROM ledger WHERE ref LIKE 'stripe:%'")["s"]
    assert total == 1000


def test_part_refunds_out_of_order_and_at_once_end_at_the_larger_one(shop):
    c = shop()
    pay, uid = buy(c)
    out = []
    events = [charge_event(f"evt_r{i}", "charge.refunded", pay, amount_refunded=a) for i, a in enumerate([500, 250, 500, 100, 250, 500])]
    ts = [threading.Thread(target=lambda e=e: out.append(c.stripe.handle(e)["credits"])) for e in events]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(out) == -500 and paid_of(c, uid) == 500 and c.stripe.payment_of(uid, pay)["refunded"] == 500


def test_the_payments_row_and_the_ledger_cannot_drift_apart(shop, monkeypatch):
    c = shop()
    pay, uid = buy(c)
    hook(c, charge_event("evt_r1", "charge.refunded", pay, amount_refunded=250))
    c.app_ref.state.db.run("UPDATE payments SET refunded=0 WHERE id=?", (pay,))        # as if the row's own count had been lost
    assert hook(c, charge_event("evt_r2", "charge.refunded", pay, amount_refunded=500)).json()["credits"] == -250   # read from the ledger: 250 more, not 500
    assert paid_of(c, uid) == 500


def test_a_refused_payment_page_is_not_counted_and_an_account_cannot_open_them_without_end(site, github_users):
    c = site(stripe_secret_key=SK, stripe_webhook_secret=WHSEC, allowed_users={"ada"}, daily_card_checkouts=2)
    github_users(c, "ada")
    for cell in c.app_ref.routes:
        if getattr(cell, "path", "") == "/stripe/webhook":
            stripe = next(v.cell_contents for v in cell.endpoint.__closure__ if isinstance(v.cell_contents, billing.StripeCheckout))
    fake = stripe._post = FakeStripe()
    fake.status = 500
    for _ in range(4):                                      # Stripe is down: these do not use up the day's pages
        assert c.post("/api/credits/checkout", json={"pack": "starter"}).status_code == 502
    fake.status = 200
    assert [c.post("/api/credits/checkout", json={"pack": "starter"}).status_code for _ in range(3)] == [200, 200, 429]


def test_only_stripes_own_host_is_kept_as_a_receipt_link(shop):
    c = shop()
    pay, uid = buy(c)
    for bad in ("https://evilstripe.com/r/1", "https://stripe.com.evil.example/r", "http://pay.stripe.com/r/1", "https://pay.stripe.com/r/<script>"):
        hook(c, charge_event(f"evt_{abs(hash(bad))}", "charge.succeeded", pay, receipt_url=bad))
        assert c.stripe.payment_of(uid, pay)["receipt_url"] is None, bad
    hook(c, charge_event("evt_ok", "charge.succeeded", pay))
    assert c.stripe.payment_of(uid, pay)["receipt_url"] == "https://pay.stripe.com/receipts/payment/abc1"


def test_the_success_page_does_not_promise_credits_for_a_payment_that_will_not_get_them(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    c.post("/api/credits/checkout", json={"pack": "starter"})
    pay = c.fake.calls[-1][1]["metadata[payment]"]
    ev = paid_event(uid, amount=900)                         # paid, at a price that is not the pack's
    ev["data"]["object"]["metadata"]["payment"] = pay
    assert hook(c, {**ev, "id": "evt_u"}).json()["handled"] == "paid_not_fulfilled"
    page = c.get(f"/credits?paid=1&payment={pay}").text
    assert "added by hand" in page and "as soon as the payment is confirmed" not in page
    pay2, _ = buy(c, n=2)
    hook(c, dispute_event("evt_d", "charge.dispute.created", n=2))
    hook(c, dispute_event("evt_l", "charge.dispute.closed", n=2, status="lost"))
    page = c.get(f"/credits?paid=1&payment={pay2}").text
    assert "marked dispute lost" in page and "as soon as the payment is confirmed" not in page


def test_a_dispute_or_refund_for_a_payment_not_known_here_yet_is_kept_and_applied_when_it_is(shop, caplog):
    c = shop()
    db, uid = c.app_ref.state.db, c.app_ref.state.db.one("SELECT id FROM users")["id"]
    # 1. our row exists but has no payment intent yet (neither the paid event nor the charge has been handled): a dispute arrives
    c.post("/api/credits/checkout", json={"pack": "starter"})
    pay = c.fake.calls[-1][1]["metadata[payment]"]
    r = hook(c, dispute_event("evt_d1", "charge.dispute.created"))
    assert r.json() == {"ok": True, "handled": "charge.dispute.created", "credits": 0} and "kept until the payment is" in caplog.text
    ev = paid_event(uid, payment_intent="pi_1")
    ev["data"]["object"]["metadata"]["payment"] = pay
    assert hook(c, {**ev, "id": "evt_p1"}).json()["credits"] == 0           # granted, and withdrawn at once: the dispute is open
    assert paid_of(c, uid) == 0 and c.stripe.payment_of(uid, pay)["status"] == "disputed"
    assert hook(c, dispute_event("evt_d2", "charge.dispute.closed", status="won")).json()["credits"] == 1000
    # 2. no row at all (our note of the session was never written): a full refund arrives before the paid event
    assert hook(c, charge_event("evt_r9", "charge.refunded", "", n=9, amount_refunded=1000, refunded=True, metadata={})).json()["credits"] == 0
    assert hook(c, {**paid_event(uid, session="cs_test_9", payment_intent="pi_9"), "id": "evt_p9"}).json()["credits"] == 0
    assert paid_of(c, uid) == 1000 and db.one("SELECT COUNT(*) AS n FROM stripe_parked")["n"] == 0
    # 3. the charge is what makes the payment known: a dispute kept before it is noted then, and applied with the grant
    c.fake.session = "cs_test_7"
    c.post("/api/credits/checkout", json={"pack": "starter"})
    pay7 = c.fake.calls[-1][1]["metadata[payment]"]
    hook(c, dispute_event("evt_d7", "charge.dispute.created", n=7))
    hook(c, charge_event("evt_c7", "charge.succeeded", pay7, n=7))
    assert c.stripe.payment_of(uid, pay7)["status"] == "disputed"
    ev = paid_event(uid, session="cs_test_7", payment_intent="pi_7")
    ev["data"]["object"]["metadata"]["payment"] = pay7
    hook(c, {**ev, "id": "evt_p7"})
    assert paid_of(c, uid) == 1000
    # 4. something about a payment that is not ours at all: kept, harmless, never an error
    assert hook(c, dispute_event("evt_x", "charge.dispute.created", n=404)).status_code == 200


def test_a_dispute_whose_closing_is_reported_before_its_opening_does_not_stay_withdrawn(shop):
    c = shop()
    pay, uid = buy(c)
    assert hook(c, {**dispute_event("evt_d2", "charge.dispute.closed", status="won"), "created": 1_700_000_500}).json()["credits"] == 0
    assert hook(c, {**dispute_event("evt_d1", "charge.dispute.created"), "created": 1_700_000_000}).json()["credits"] == 0      # the late news of its opening
    assert paid_of(c, uid) == 1000 and c.stripe.payment_of(uid, pay)["status"] == "paid"


def test_an_event_with_metadata_of_the_wrong_shape_is_not_an_error(shop):
    c = shop()
    pay, uid = buy(c)
    for i, kind in enumerate(("charge.refunded", "charge.succeeded", "checkout.session.completed", "checkout.session.expired")):
        r = hook(c, charge_event(f"evt_m{i}", kind, pay, metadata="zz", amount_refunded=100))
        assert r.status_code == 200, kind


def test_a_kept_event_is_not_lost_when_acting_on_it_breaks_off(shop, monkeypatch):
    c = shop()
    db, uid = c.app_ref.state.db, c.app_ref.state.db.one("SELECT id FROM users")["id"]
    c.post("/api/credits/checkout", json={"pack": "starter"})
    pay = c.fake.calls[-1][1]["metadata[payment]"]
    hook(c, charge_event("evt_r1", "charge.refunded", "", amount_refunded=400, metadata={}))      # kept: the row has no intent id yet
    hook(c, dispute_event("evt_d1", "charge.dispute.created"))                                   # and a dispute after it
    assert db.one("SELECT COUNT(*) AS n FROM stripe_parked")["n"] == 2
    real = c.stripe._reconcile
    monkeypatch.setattr(c.stripe, "_reconcile", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("database is locked")))
    ev = paid_event(uid, payment_intent="pi_1")
    ev["data"]["object"]["metadata"]["payment"] = pay
    with pytest.raises(RuntimeError):
        c.stripe.handle({**ev, "id": "evt_p1"})             # the server answers 500: Stripe sends the event again
    assert db.one("SELECT COUNT(*) AS n FROM stripe_parked")["n"] == 2 and not db.one("SELECT 1 AS x FROM stripe_events WHERE id='evt_p1'")
    monkeypatch.setattr(c.stripe, "_reconcile", real)
    assert c.stripe.handle({**ev, "id": "evt_p1"})["credits"] == -1000           # the retry: granted before, now the kept events are applied
    assert paid_of(c, uid) == 0 and db.one("SELECT COUNT(*) AS n FROM stripe_parked")["n"] == 0
    row = c.stripe.payment_of(uid, pay)
    assert row["status"] == "disputed" and row["refunded"] == 400
    assert hook(c, dispute_event("evt_d2", "charge.dispute.closed", status="won")).json()["credits"] == 600      # back, less the refunded 400


def test_an_event_kept_in_the_moment_its_payment_becomes_known_is_still_applied(shop, monkeypatch):
    c = shop()
    pay, uid = buy(c)                                        # the payment is known (intent pi_1)
    real, seen = c.stripe._find, []

    def find_late(**kw):                                     # the dispute's first look finds nothing: the paid event lands just after
        if "payment_intent" in kw and not seen:
            seen.append(1)
            return None
        return real(**kw)
    monkeypatch.setattr(c.stripe, "_find", find_late)
    assert hook(c, dispute_event("evt_d1", "charge.dispute.created")).json()["credits"] == -1000
    assert paid_of(c, uid) == 0 and c.app_ref.state.db.one("SELECT COUNT(*) AS n FROM stripe_parked")["n"] == 0


def test_kept_events_that_never_match_are_dropped_after_a_while_and_an_oversized_one_is_refused_loudly(shop, caplog):
    c = shop()
    db = c.app_ref.state.db
    hook(c, dispute_event("evt_x1", "charge.dispute.created", n=404))
    db.run("UPDATE stripe_parked SET ts='2026-01-01T00:00:00Z'")
    hook(c, dispute_event("evt_x2", "charge.dispute.created", n=405))
    assert [r["payment_intent"] for r in db.all("SELECT payment_intent FROM stripe_parked")] == ["pi_405"]
    r = c.stripe.handle(dispute_event("evt_x3", "charge.dispute.created", n=406, evidence="x" * 70_000))
    assert r["handled"] == "ignored" and "too large to keep" in caplog.text


def test_a_disputes_opening_and_winning_handled_in_the_same_instant_never_leave_the_pack_withdrawn(shop):
    c = shop()
    for n in range(1, 13):                                   # the race is rare per try: several payments, both orders of start
        pay, uid = buy(c, n=n)
        before = paid_of(c, uid)
        opened = {**dispute_event(f"evt_o{n}", "charge.dispute.created", n=n), "created": 1_700_000_000}
        won = {**dispute_event(f"evt_w{n}", "charge.dispute.closed", n=n, status="won"), "created": 1_700_000_500}
        ts = [threading.Thread(target=c.stripe.handle, args=(e,)) for e in ((opened, won) if n % 2 else (won, opened))]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert paid_of(c, uid) == before, n
        assert c.stripe.payment_of(uid, pay)["status"] == "paid", n
    total = c.app_ref.state.db.one("SELECT SUM(delta) AS s FROM ledger WHERE ref LIKE 'stripe:%'")["s"]
    assert total == 12 * 1000


def test_what_a_dispute_does_follows_from_the_times_stripe_gives_whatever_order_they_come_in(shop):
    import itertools
    c = shop()
    T = 1_700_000_000
    facts = [("created", {}, T), ("closed", {"status": "won"}, T + 100), ("created", {}, T + 200), ("closed", {"status": "won"}, T + 300)]
    for n, order in enumerate(itertools.permutations(range(4)), start=1):       # open, won, opened again, won again: 24 orders
        pay, uid = buy(c, n=n)
        before = paid_of(c, uid)
        for i in order:
            what, over, at = facts[i]
            hook(c, {**dispute_event(f"evt_{n}_{i}", f"charge.dispute.{what}", n=n, **over), "created": at})
        assert paid_of(c, uid) == before and c.stripe.payment_of(uid, pay)["status"] == "paid", order
    pay, uid = buy(c, n=99)                                  # and one that ends open: opened, won, opened again
    before = paid_of(c, uid)
    for i in (2, 1, 0):
        what, over, at = facts[i]
        hook(c, {**dispute_event(f"evt_99_{i}", f"charge.dispute.{what}", n=99, **over), "created": at})
    assert paid_of(c, uid) == before - 1000 and c.stripe.payment_of(uid, pay)["status"] == "disputed"


def test_a_grant_in_the_settings_is_matched_to_a_hand_grant_of_the_same_kind_only(make_client, caplog):
    c = make_client()
    db = c.app_ref.state.db
    db.run("INSERT INTO users(login, name, auth, created) VALUES ('alice', 'Alice', 'github', ?)", (now(),))
    uid = db.one("SELECT id FROM users WHERE login='alice'")["id"]
    db.run("INSERT INTO ledger(user_id, ts, delta, kind, project_id, note) VALUES (?,?,?,?,?,?)", (uid, now(), 500, "grant", None, "Manual grant by Mihir (by hand)"))
    led = make_client(pending_grants="alice=500,alice=500!paid").app_ref.state.ledger
    assert led.balances(uid) == {"free": 500, "paid": 500, "total": 1000}      # the free one was there already; the paid one is another grant
    assert "pending grant skipped" in caplog.text


# ------------------------------------------------------------------ paying inside the page: the "Add credits" window, saved cards
class FakeStripeAPI:
    """Stands in for api.stripe.com's customers, payment methods and PaymentIntents."""

    def __init__(self):
        self.calls, self.cards, self.owner, self.intents, self.decline, self.n = [], [], {}, {}, False, 0

    def __call__(self, method, url, form, key):
        path = url.split("/v1/", 1)[1]
        self.calls.append((method, path, dict(form)))
        if method == "POST" and path == "customers":
            return 200, {"id": "cus_1"}
        if method == "GET" and path.startswith("customers/"):
            return 200, {"data": [{"id": c, "card": {"brand": "visa", "last4": "4242", "exp_month": 12, "exp_year": 2034}} for c in self.cards]}
        if method == "GET" and path.startswith("payment_methods/"):
            pm = path.split("/")[1]
            return (200, {"id": pm, "customer": self.owner.get(pm, "cus_1")}) if pm in self.owner or pm in self.cards else (404, {"error": {"type": "invalid_request_error"}})
        if method == "POST" and path == "payment_intents":
            if self.decline and form.get("confirm"):
                return 402, {"error": {"type": "card_error", "message": "Your card was declined."}}
            self.n += 1
            pi = {"id": f"pi_t{self.n}", "client_secret": f"pi_t{self.n}_secret_x", "amount": int(form["amount"]), "currency": "usd",
                  "status": "succeeded" if form.get("confirm") else "requires_payment_method",
                  "metadata": {k[9:-1]: v for k, v in form.items() if k.startswith("metadata[")}}
            pi["amount_received"] = pi["amount"] if pi["status"] == "succeeded" else 0
            self.intents[pi["id"]] = pi
            return 200, dict(pi)
        if method == "GET" and path.startswith("payment_intents/"):
            pi = self.intents.get(path.split("/")[1])
            return (200, dict(pi)) if pi else (404, {"error": {"type": "invalid_request_error"}})
        return 404, {"error": {"type": "invalid_request_error"}}

    def succeed(self, pi, amount=None):
        p = self.intents[pi]
        p.update(status="succeeded", amount_received=p["amount"] if amount is None else amount)
        return dict(p)


def intent_event(eid, pi_obj, kind="payment_intent.succeeded"):
    return {"id": eid, "type": kind, "livemode": False, "data": {"object": dict(pi_obj)}}


def test_an_amount_of_credits_is_5_to_1000_dollars_one_credit_per_cent():
    assert billing.credits_payment(500)["credits"] == 500 and billing.credits_payment(100_000)["usd"] == "1000.00"
    for bad in (499, 0, -500, 100_001, None, "x"):
        assert billing.credits_payment(bad) is None, bad
    assert billing._item("credits", "499") is None and billing._item("credits", "5²") is None and billing._item("study", "1²") is None


def test_buying_credits_in_the_page_with_a_new_card_credits_once_whichever_word_comes_first(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    ledger = c.app_ref.state.ledger
    w = c.get("/api/credits/wallet").json()
    assert w["open"] and w["publishable_key"] == PK and w["test_mode"] and w["cards"] == [] and w["presets"] == [500, 1000, 2500, 5000] and w["min_cents"] == 500
    r = c.post("/api/credits/pay", json={"cents": 2500})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "requires_payment_method" and out["client_secret"] == "pi_t1_secret_x" and out["credits"] == 2500
    form = [f for m, p, f in c.api.calls if p == "payment_intents"][0]
    assert form["amount"] == "2500" and form["customer"] == "cus_1" and form["setup_future_usage"] == "off_session" and form["metadata[pack]"] == "credits"
    assert "payment_method" not in form and not any("card" in k or "number" in k or "cvc" in k for k in form)
    pay = out["payment"]
    assert c.get(f"/api/credits/payments/{pay}").json()["status"] == "open" and ledger.balances(uid)["paid"] == 0      # not paid yet: nothing
    pi = c.api.succeed("pi_t1")
    c.stripe._synced.clear()
    st = c.get(f"/api/credits/payments/{pay}").json()                  # the page's question finds the money arrived
    assert st["status"] == "paid" and st["credits"] == 2500 and ledger.balances(uid)["paid"] == 2500
    assert hook(c, intent_event("evt_i1", pi)).json()["credits"] == 0      # the webhook says the same: counted once
    ch = charge_event("evt_ic", "charge.succeeded", pay, n="t1", amount=2500, paid=True, status="succeeded", currency="usd")
    assert hook(c, ch).json()["credits"] == 0 and ledger.balances(uid)["paid"] == 2500
    assert "Credits" in c.get("/credits").text and "credit purchase ($25.00) by card" in c.get("/credits").text
    # the money goes back: so do the credits
    assert hook(c, charge_event("evt_ir", "charge.refunded", pay, n="t1", amount=2500, amount_refunded=2500, refunded=True)).json()["credits"] == -2500


def test_the_webhook_alone_credits_an_in_page_payment_and_a_wrong_amount_is_never_credited(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    ledger = c.app_ref.state.ledger
    pay = c.post("/api/credits/pay", json={"cents": 1000}).json()["payment"]
    assert hook(c, intent_event("evt_w1", c.api.succeed("pi_t1"))).json() == {"ok": True, "handled": "payment_intent.succeeded", "credits": 1000}
    assert c.get(f"/api/credits/payments/{pay}").json()["status"] == "paid" and ledger.balances(uid)["paid"] == 1000
    pay2 = c.post("/api/credits/pay", json={"cents": 1000}).json()["payment"]
    assert hook(c, intent_event("evt_w2", c.api.succeed("pi_t2", amount=999))).json()["credits"] == 0
    assert c.stripe.payment_of(uid, pay2)["status"] == "unfulfilled" and ledger.balances(uid)["paid"] == 1000
    # charge.succeeded (the event the live endpoint already listens to) credits a payment the intent event never reached
    pay3 = c.post("/api/credits/pay", json={"cents": 500}).json()["payment"]
    c.api.succeed("pi_t3")
    assert hook(c, charge_event("evt_w3", "charge.succeeded", pay3, n="t3", amount=500, paid=True, status="succeeded", currency="usd")).json()["credits"] == 500
    assert ledger.balances(uid)["paid"] == 1500
    other = c.post("/api/credits/pay", json={"cents": 500}).json()["payment"]           # a charge naming our payment but another intent
    assert hook(c, charge_event("evt_w4", "charge.succeeded", other, n="zz", amount=500, paid=True, status="succeeded", currency="usd")).json()["credits"] == 0


def test_a_saved_card_pays_in_one_step_and_only_the_accounts_own_cards_can_be_used(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    ledger = c.app_ref.state.ledger
    c.post("/api/credits/pay", json={"cents": 500})                     # the first purchase makes the customer
    c.api.cards, c.api.owner = ["pm_card1", "pm_card1b"], {"pm_card1": "cus_1", "pm_card1b": "cus_1", "pm_theirs": "cus_2"}   # one card saved twice
    w = c.get("/api/credits/wallet").json()
    assert w["cards"] == [{"id": "pm_card1", "brand": "visa", "last4": "4242", "exp": "12/34"}]
    r = c.post("/api/credits/pay", json={"cents": 1000, "payment_method": "pm_card1"}).json()
    assert r["status"] == "succeeded" and ledger.balances(uid)["paid"] == 1000 and c.stripe.payment_of(uid, r["payment"])["status"] == "paid"
    form = [f for m, p, f in c.api.calls if p == "payment_intents"][-1]
    assert form["payment_method"] == "pm_card1" and form["confirm"] == "true" and form["return_url"].endswith("/credits")
    n = len([1 for m, p, f in c.api.calls if p == "payment_intents"])
    for bad in ("pm_theirs", "pm_nobody", "card_1", "pm_x y", 5):
        rr = c.post("/api/credits/pay", json={"cents": 1000, "payment_method": bad})
        assert rr.status_code in (400, 502) and "Nothing was charged" in rr.json()["error"], bad
    assert len([1 for m, p, f in c.api.calls if p == "payment_intents"]) == n and ledger.balances(uid)["paid"] == 1000
    c.api.decline = True
    r = c.post("/api/credits/pay", json={"cents": 1000, "payment_method": "pm_card1"}).json()
    assert r["status"] == "failed" and r["error"] == "Your card was declined." and ledger.balances(uid)["paid"] == 1000
    assert c.stripe.payment_of(uid, r["payment"])["status"] == "failed"


def test_what_can_be_bought_in_the_page_is_checked_on_the_server(shop, client):
    c = shop()
    for bad in ({"cents": 499}, {"cents": "1000"}, {"cents": 100_001}, {"cents": 12.5}, {"cents": True}, {}):
        r = c.post("/api/credits/pay", json=bad)
        assert r.status_code == 400 and "$5" in r.json()["error"], bad
    assert not [p for m, p, f in c.api.calls if p == "payment_intents"]
    nokey = shop(stripe_publishable_key="")
    assert nokey.post("/api/credits/pay", json={"cents": 1000}).status_code == 403 and nokey.get("/api/credits/wallet").json()["open"] is False
    livepk = shop(stripe_publishable_key="pk_live_x")                   # a key of the other mode: no card form
    assert livepk.post("/api/credits/pay", json={"cents": 1000}).status_code == 403
    sign_in(client)                                                     # no Stripe at all
    assert client.post("/api/credits/pay", json={"cents": 1000}).status_code == 403


def test_a_study_short_of_credits_is_paid_for_in_the_page_at_its_cost(shop):
    c = shop(signup_credits=100)
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    ledger = c.app_ref.state.ledger
    pid = to_approval(c)
    s = c.get(f"/api/projects/{pid}").json()
    need = s["est_credits"]
    assert s["start_blocked"]["reason"] == "credits" and s["start_blocked"]["needed"] == need and s["start_blocked"]["balance"] == 100
    assert s["pay"] == {"credits": need, "usd": f"{need / 100:.2f}", "cost": need, "extra": 0}
    assert c.post("/api/credits/pay", json={"project": pid}).status_code == 409                # the amount shown must come with it
    r = c.post("/api/credits/pay", json={"project": pid, "cents": need})
    assert r.status_code == 200 and r.json()["credits"] == need
    form = [f for m, p, f in c.api.calls if p == "payment_intents"][-1]
    assert form["amount"] == str(need) and form["metadata[pack]"] == "study" and form["metadata[project]"] == pid
    pay = r.json()["payment"]
    hook(c, intent_event("evt_s1", c.api.succeed("pi_t1")))
    assert c.get(f"/api/credits/payments/{pay}").json()["project"] == pid and ledger.balances(uid) == {"free": 100, "paid": need, "total": 100 + need}
    s = c.get(f"/api/projects/{pid}").json()
    assert "start_blocked" not in s and s["pay"] is None
    assert c.post("/api/credits/pay", json={"project": pid}).status_code == 409          # enough credits now: nothing to pay
    page = c.get("/credits").text
    assert "One study" in page and f'href="/p/{pid}"' in page
    assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 200
    assert c.post("/api/credits/pay", json={"project": pid}).status_code == 409          # running: nothing to pay for
    assert c.post("/api/credits/pay", json={"project": "0" * 12}).status_code == 404


def test_a_study_payment_is_only_for_ones_own_study_at_the_amount_shown(shop, make_client):
    c = shop(signup_credits=100)
    pid = to_approval(c)
    need = c.get(f"/api/projects/{pid}").json()["est_credits"]
    r = c.post("/api/credits/pay", json={"project": pid, "cents": need + 1})        # the page showed another amount
    assert r.status_code == 409 and "Nothing was charged" in r.json()["error"] and not c.api.calls
    assert c.post("/api/credits/pay", json={"project": pid, "cents": need}).status_code == 200
    other = make_client(login="someone-else", stripe_secret_key=SK, stripe_webhook_secret=WHSEC, stripe_publishable_key=PK)
    sign_in(other)
    assert other.post("/api/credits/pay", json={"project": pid}).status_code == 404


def test_a_study_cheaper_than_the_card_minimum_is_paid_with_the_minimum(shop):
    c = shop(signup_credits=0)
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    c.app_ref.state.ledger.grant(uid, 200)
    pid = to_approval(c)
    c.app_ref.state.db.run("UPDATE projects SET est_credits=20 WHERE id=?", (pid,))
    c.app_ref.state.ledger.grant(uid, -195)
    assert c.get(f"/api/projects/{pid}").json()["pay"] == {"credits": 50, "usd": "0.50", "cost": 20, "extra": 30}
    assert c.post("/api/credits/pay", json={"project": pid, "cents": 50}).json()["credits"] == 50
    assert [f for m, p, f in c.api.calls if p == "payment_intents"][-1]["amount"] == "50"


def test_no_study_payment_for_a_gpu_study_or_without_card_payments(shop, client):
    sign_in(client)
    pid = to_approval(client)
    client.app_ref.state.ledger.grant(client.app_ref.state.db.one("SELECT id FROM users")["id"], -10_000)
    s = client.get(f"/api/projects/{pid}").json()
    assert s["start_blocked"]["reason"] == "credits" and s["pay"] is None
    assert client.post("/api/credits/pay", json={"project": pid}).status_code == 403
    c = shop(signup_credits=100)
    pid = to_approval(c)
    db = c.app_ref.state.db
    db.update_project(pid, brief={**db.project(pid)["brief"], "hardware": "gpu-t4"})
    s = c.get(f"/api/projects/{pid}").json()
    assert s["start_blocked"]["reason"] == "gpu_closed" and s["pay"] is None
    assert c.post("/api/credits/pay", json={"project": pid}).status_code == 409 and not c.api.calls


def test_an_account_short_of_the_smallest_study_is_told_its_cost_before_it_types_its_answers(shop):
    c = shop(signup_credits=100, max_active_studies=0, daily_studies=0, daily_starts=0)
    pid = c.post("/api/projects", json={"seed": "Does momentum help small transformers on modular arithmetic?"}).json()["id"]
    s = wait_for(c, pid, {"awaiting_answers"})
    need = billing.estimate("quick", "cpu", 30)["total"]
    assert s["start_blocked"] == {"reason": "credits", "needed": need, "balance": 100, "message": f"A study needs at least {need} credits and you have 100."}
    assert s["pay"]["credits"] == need
    assert c.post("/api/credits/pay", json={"project": pid, "cents": need}).json()["credits"] == need
    # the answers still go in: the brief's real estimate is what the account is then shown, with the ways to pay it
    answers = {q["id"]: q["options"][0] for q in s["questions"]["questions"]}
    assert c.post(f"/api/projects/{pid}/answers", json={"answers": answers}).status_code == 200
    s = wait_for(c, pid, {"awaiting_approval"})
    assert s["start_blocked"]["reason"] == "credits" and s["start_blocked"]["needed"] == s["est_credits"] == s["confirm"]["credits"]
    assert c.app_ref.state.db.all("SELECT * FROM ledger WHERE project_id=? AND kind='hold'", (pid,)) == []


def test_the_credits_page_is_the_balance_one_button_and_the_tables(shop, client):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    c.app_ref.state.ledger.grant(uid, 250, paid=True)
    r = c.get("/credits")
    page = r.text
    assert page.count("data-add-credits") == 1 and "/static/credits.js" in page and 'id="bal-paid">250<' in page
    assert "Credit balance" in page and "What a study costs" in page and "History" in page and "<strong>Pro</strong>" in page
    assert "Cannot be bought yet" not in page and "Buying credits does not unlock it" not in page and "Buy for $" not in page
    csp = r.headers["content-security-policy"]
    assert "https://js.stripe.com" in csp and "connect-src 'self' https://api.stripe.com" in csp and "frame-src 'self' https://js.stripe.com" in csp
    assert "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
    sign_in(client)                                                     # no Stripe: no button, the plain word
    assert "data-add-credits" not in client.get("/credits").text
