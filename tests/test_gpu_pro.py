"""Paid GPU access and the Pro plan (rhweb/gpu.py, billing.entitlement, StripeCheckout's subscription; docs/GPU.md).

Unit tests drive GpuJobs with the fake provider (a local process per "box": no GPU, no money). The integration tests go
through the HTTP API: a Stripe test-mode purchase (signed webhook) makes the account a paying one, its GPU study passes
the start gate, the agent's `rh run` (rh/gpuexec.py) sends a command to /api/gpu/run, it runs on the fake GPU host,
streams back, the results land in the folder, the box is torn down and the GPU-seconds are settled once; a free account
is refused on the server."""
from __future__ import annotations

import base64
import io
import json
import math
import sys
import tarfile
import threading
import time
from types import SimpleNamespace

import pytest

from conftest import confirmed, sign_in
from test_credits import FakeStripeAPI, WHSEC, hook, make_gpu, paid_event, shop  # noqa: F401  (fixtures)
from test_redteam2 import github_users, site, to_approval  # noqa: F401  (fixtures)

from rh import gpuexec
from rhweb import billing, compute, gpu
from rhweb.db import DB, now

PY = sys.executable


def tgz(files: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def names(data: bytes) -> set:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        return set(t.getnames())


@pytest.fixture
def fake():
    p = gpu.FakeProvider()
    gpu.FakeProvider.boxes, gpu.FakeProvider.launched, gpu.FakeProvider.terminated = {}, [], []
    yield p
    for box in list(p.boxes):
        p.terminate(box)


@pytest.fixture
def env(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(gpu, "POLL_S", 0.05)
    db = DB(tmp_path / "t.db")
    for login in ("free", "buyer", "pro"):
        db.run("INSERT INTO users(login, name, auth, created) VALUES (?, ?, 'dev', ?)", (login, login, now()))
    db.run("UPDATE users SET plan='pro' WHERE login='pro'")
    led = billing.Ledger(db)
    led.grant_signup(1, 500)                                    # free: welcome credits only
    led.purchase(2, 3000, "stripe:cs_test_x")                   # buyer: bought credits
    led.record(3, 2000, "subscription", "stripe:inv:in_1")      # pro: the month's credits
    s = SimpleNamespace(gpu_backend="fake", study_classes=("cpu-mac", "gpu"), agent_backend="mock", gpu_margin=1.4, gpu_job_cap=5000,
                        gpu_user_daily_cap=20000, gpu_max_seconds=3600, gpu_max_per_user=1, gpu_max_total=4,
                        gpu_image="img", modal_app="x")
    return SimpleNamespace(db=db, ledger=led, s=s, jobs=gpu.GpuJobs(db, s, led, provider=fake), fake=fake)


OK_CMD = [PY, "-c", "import json,os; print('epoch 1 loss 0.5'); open('outputs/model.txt','w').write('w');"
                    "json.dump({'acc': 0.9}, open('metrics.json','w')); print(open('data.txt').read())"]


# ------------------------------------------------------------------ who may
def test_entitlement_is_pro_or_real_paid_credits_never_free_or_test_credits(env):
    db, led = env.db, env.ledger
    assert [billing.entitlement(db, u) for u in (1, 2, 3)] == ["basic", "paid", "pro"]
    billing.TestCheckout(led).buy(1, "starter")                 # the no-card test top-up is not money
    assert billing.entitlement(db, 1) == "basic"
    led.grant(1, 100, paid=True)                                # the owner's paid grant is
    assert billing.entitlement(db, 1) == "paid"
    assert compute.gpu_allowed(env.s, "paid") and compute.gpu_allowed(env.s, "pro") and not compute.gpu_allowed(env.s, "basic")


def test_gpu_host_opens_only_with_its_keys(monkeypatch):
    s = SimpleNamespace(gpu_backend="modal", study_classes=("cpu-mac", "gpu"), agent_backend="claude")
    monkeypatch.delenv("MODAL_TOKEN_ID", raising=False)
    monkeypatch.setattr(gpu.Path, "home", classmethod(lambda cls: gpu.Path("/nonexistent")))
    assert not compute.gpu_ready(s)
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-x")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-x")
    assert compute.gpu_ready(s)
    s.gpu_backend = "fake"                                      # the fake host never opens on a real site by accident
    monkeypatch.delenv("RH_GPU_ALLOW_FAKE", raising=False)
    assert not compute.gpu_ready(s)


def test_gpu_prices_are_cost_times_margin_and_never_below_cost():
    try:
        billing.set_gpu_margin(1.4)
        for k, usd in billing.GPU_USD_PER_HOUR.items():
            assert billing.COMPUTE_RATES[k]["credits_per_hour"] == math.ceil(round(usd * 140, 6))
        billing.set_gpu_margin(0.5)                             # a margin under 1 is read as 1: never sold below cost
        assert billing.COMPUTE_RATES["gpu-h100"]["credits_per_hour"] == math.ceil(round(billing.GPU_USD_PER_HOUR["gpu-h100"] * 100, 6))
    finally:
        billing.set_gpu_margin(1.4)
    assert billing.gpu_credits("gpu-t4", 0) == 0 and billing.gpu_credits("gpu-t4", 1) == 1     # a started second is billed
    assert billing.gpu_credits("gpu-t4", 3600) == billing.COMPUTE_RATES["gpu-t4"]["credits_per_hour"]


def test_a_job_hold_moves_from_the_study_hold_first_then_paid_balance(env):
    led = env.ledger
    led.hold(2, "study1", 1000, paid_only=True)
    assert led.balances(2)["paid"] == 2000
    assert led.move_hold(2, "study1", "gpu:a", 1500) == 1000    # all of the study's hold, 500 more from the balance
    assert led.held("study1") == 0 and led.held("gpu:a") == 1500 and led.balances(2)["paid"] == 1500
    with pytest.raises(billing.InsufficientCredits):
        led.move_hold(2, "study1", "gpu:b", 99999)
    assert led.held("gpu:b") == 0 and led.balances(2)["paid"] == 1500


# ------------------------------------------------------------------ one job
def test_paid_job_runs_streams_brings_results_back_tears_down_and_settles_once(env):
    lines = []
    out = env.jobs.run(2, "study1", OK_CMD, "gpu-t4", tgz({"data.txt": "hello-data"}), on_line=lines.append, idem="k1")
    assert out["status"] == "succeeded" and out["exit_code"] == 0
    assert "epoch 1 loss 0.5" in lines and "hello-data" in lines and lines[0].startswith("[gpu] GPU T4")
    assert {"outputs/model.txt", "metrics.json"} <= names(out["results"])
    assert env.fake.terminated == [env.fake.launched[0][0]] and not env.fake.boxes          # torn down
    j = env.jobs.job(out["job"])
    rate = billing.COMPUTE_RATES["gpu-t4"]["credits_per_hour"]
    assert j["settled"] == 1 and j["charged"] == max(1, math.ceil(rate * j["gpu_seconds"] / 3600)) or j["charged"] == math.ceil(rate * j["gpu_seconds"] / 3600)
    assert env.ledger.held(f"gpu:{out['job']}") == 0
    assert env.ledger.balances(2)["paid"] == 3000 - j["charged"]
    again = env.jobs.run(2, "study1", OK_CMD, "gpu-t4", tgz({"data.txt": "x"}), idem="k1")          # the same request again
    assert again["repeat"] and again["job"] == out["job"] and len(env.fake.launched) == 1
    assert env.jobs._settle(out["job"], "succeeded", 0, None, time.time() - 999) == 0             # a second settlement charges nothing
    assert env.ledger.balances(2)["paid"] == 3000 - j["charged"]


def test_free_account_is_refused_on_the_server_and_nothing_is_held_or_started(env):
    with pytest.raises(gpu.GpuRefused) as e:
        env.jobs.run(1, "study1", OK_CMD, "gpu-t4", tgz({}))
    assert e.value.status == 403 and "paying accounts" in str(e.value)
    assert not env.fake.launched and env.ledger.balances(1) == {"free": 500, "paid": 0, "total": 500}
    assert not env.db.all("SELECT * FROM gpu_jobs")


def test_failed_command_is_torn_down_and_charged_only_its_seconds(env):
    out = env.jobs.run(3, "s", [PY, "-c", "import sys; print('boom'); sys.exit(3)"], "gpu-a100", tgz({}))
    assert out["status"] == "failed" and out["exit_code"] == 3 and not env.fake.boxes
    j = env.jobs.job(out["job"])
    assert j["charged"] <= math.ceil(billing.COMPUTE_RATES["gpu-a100"]["credits_per_hour"] * (j["gpu_seconds"] + 1) / 3600)


def test_a_provider_that_breaks_at_launch_charges_nothing(env, monkeypatch):
    monkeypatch.setattr(env.fake, "launch", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no capacity")))
    out = env.jobs.run(2, "s", OK_CMD, "gpu-t4", tgz({}))
    assert out["status"] == "failed" and "no capacity" in out["error"] and out["charged"] == 0
    assert env.ledger.balances(2)["paid"] == 3000


def test_timeout_stops_and_tears_down(env):
    env.s.gpu_max_seconds = 1
    out = env.jobs.run(2, "s", [PY, "-c", "import time; time.sleep(30)"], "gpu-t4", tgz({}))
    assert out["status"] == "timeout" and not env.fake.boxes
    assert env.jobs.job(out["job"])["charged"] <= env.jobs.job(out["job"])["hold"]


def test_the_per_job_cap_is_a_hard_stop(env):
    env.s.gpu_job_cap = 1                                        # one credit buys ~5 s of a T4 at 1.4x
    out = env.jobs.run(2, "s", [PY, "-c", "import time; time.sleep(60)"], "gpu-t4", tgz({}))
    j = env.jobs.job(out["job"])
    assert out["status"] == "capped" and j["hold"] == 1 and j["charged"] <= 1 and not env.fake.boxes


def test_per_user_concurrency_and_daily_caps(env):
    env.db.run("INSERT INTO gpu_jobs(id, user_id, provider, tier, rate, status, hold, max_seconds, created) VALUES ('r1', 2, 'fake', 'gpu-t4', 104, 'running', 10, 60, ?)", (time.time(),))
    with pytest.raises(gpu.GpuRefused) as e:
        env.jobs.run(2, "s", OK_CMD, "gpu-t4", tgz({}))
    assert e.value.status == 429
    env.db.run("UPDATE gpu_jobs SET status='succeeded', settled=1, charged=20000 WHERE id='r1'")
    with pytest.raises(gpu.GpuRefused) as e:                     # the day's GPU spending is used up
        env.jobs.run(2, "s", OK_CMD, "gpu-t4", tgz({}))
    assert e.value.status == 429 and "limit" in str(e.value)


def test_pro_gets_two_gpus_at_once(env):
    env.db.run("INSERT INTO gpu_jobs(id, user_id, provider, tier, rate, status, hold, max_seconds, created) VALUES ('r1', 3, 'fake', 'gpu-t4', 104, 'running', 10, 60, ?)", (time.time(),))
    assert env.jobs.run(3, "s", OK_CMD, "gpu-t4", tgz({"data.txt": ""}))["status"] == "succeeded"


def test_stop_tears_the_box_down(env):
    got = {}
    t = threading.Thread(target=lambda: got.update(env.jobs.run(2, "studyX", [PY, "-c", "import time; time.sleep(60)"], "gpu-t4", tgz({}))))
    t.start()
    for _ in range(100):
        if env.fake.boxes:
            break
        time.sleep(0.05)
    env.jobs.stop_project("studyX")
    t.join(10)
    assert got["status"] == "cancelled" and not env.fake.boxes and env.jobs.job(got["job"])["settled"] == 1


def test_reaper_tears_down_orphans_and_settles_lost_jobs(env):
    orphan = env.fake.launch("nojob", "gpu-t4", "img", [PY, "-c", "import time; time.sleep(60)"], tgz({}), 60, {})
    env.ledger.hold(2, "gpu:lost", 500, paid_only=True)         # a job whose server died mid-run
    box = env.fake.launch("lost", "gpu-t4", "img", [PY, "-c", "import time; time.sleep(60)"], tgz({}), 60, {})
    t0 = time.time() - 4000
    env.db.run("INSERT INTO gpu_jobs(id, user_id, provider, instance, tier, rate, status, hold, max_seconds, created, started, deadline) "
               "VALUES ('lost', 2, 'fake', ?, 'gpu-t4', 104, 'running', 500, 3600, ?, ?, ?)", (box, t0, t0, t0 + 3600))
    done = env.jobs.reap()
    assert done["boxes"] == 2 and not env.fake.boxes and orphan in env.fake.terminated
    j = env.jobs.job("lost")
    assert j["status"] == "reaped" and j["settled"] == 1 and j["charged"] <= 500 and env.ledger.held("gpu:lost") == 0
    assert env.jobs.reap() == {"boxes": 0, "jobs": 0}          # nothing twice


# ------------------------------------------------------------------ through the site
@pytest.fixture
def gpu_site(shop, monkeypatch):
    monkeypatch.setattr(gpu, "POLL_S", 0.05)
    gpu.FakeProvider.boxes, gpu.FakeProvider.launched, gpu.FakeProvider.terminated = {}, [], []
    c = shop(gpu_backend="fake", study_classes=("cpu-mac", "gpu"))
    c.app_ref.state.settings.public_url = "https://stemma.test"     # (set after: an https address makes the test client's cookie secure)
    return c


def run_ticket(c, pid):
    runner = c.app_ref.state.runner
    return runner._gpu_env(pid, c.app_ref.state.db.project(pid))


def via_client(c):
    """rh.gpuexec's `post`, through the test client instead of the network."""
    def post(url, data, headers):
        r = c.post("/api/gpu/run", content=data, headers=headers)
        if r.status_code != 200:
            yield json.dumps({"refused": r.text, "status": r.status_code})
            return
        yield from r.text.splitlines()
    return post


def test_free_user_gpu_study_is_refused_server_side_and_offered_payment(gpu_site):
    c = gpu_site
    pid = to_approval(c)
    make_gpu(c, pid)
    st = c.get(f"/api/projects/{pid}").json()
    assert st["start_blocked"]["reason"] == "credits" and st["start_blocked"]["gpu"] and "paying accounts" in st["start_blocked"]["message"]
    r = c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid))
    assert r.status_code in (402, 409) and c.app_ref.state.db.project(pid)["status"] == "awaiting_approval"
    # even with a valid ticket and a run forced into "running", the GPU endpoint refuses a free account
    c.app_ref.state.db.update_project(pid, status="running")
    env_ = run_ticket(c, pid)
    lines = [json.loads(x) for x in c.post("/api/gpu/run", content=json.dumps({"command": ["true"], "files_b64": ""}),
                                           headers={"X-Stemma-Project": pid, "X-Stemma-Ticket": env_["RH_GPU_TICKET"]}).text.splitlines()]
    assert lines[-1]["status"] == 403 and not gpu.FakeProvider.launched
    bad = c.post("/api/gpu/run", content="{}", headers={"X-Stemma-Project": pid, "X-Stemma-Ticket": "0" * 64})
    assert bad.status_code == 403


def test_paid_user_gpu_study_end_to_end_with_stripe_test_mode_and_mock_gpu(gpu_site, tmp_path, monkeypatch):
    c = gpu_site
    pid = to_approval(c)
    db, led = c.app_ref.state.db, c.app_ref.state.ledger
    uid = db.project(pid)["user_id"]
    assert hook(c, paid_event(uid, pack="group", session="cs_test_gpu", amount=20000)).json()["credits"] == 24000   # a test-mode card purchase
    assert billing.entitlement(db, uid) == "paid"
    make_gpu(c, pid)
    assert "start_blocked" not in c.get(f"/api/projects/{pid}").json()
    assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 200
    c.post(f"/api/projects/{pid}/cancel", json={})              # (the mock agent is not what this test drives)
    assert c.app_ref.state.runner.wait_idle(60)
    db.update_project(pid, status="running")
    paid_before = led.balances(uid)["paid"]
    work = tmp_path / "ws"
    work.mkdir()
    (work / "data.txt").write_text("from-the-study")
    for k, v in run_ticket(c, pid).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("RH_METRICS_FILE", str(work / "metrics.json"))
    monkeypatch.chdir(work)
    code = gpuexec.main(["--", *OK_CMD], post=via_client(c))
    assert code == 0 and (work / "outputs" / "model.txt").read_text() == "w" and json.loads((work / "metrics.json").read_text()) == {"acc": 0.9}
    jobs = db.all("SELECT * FROM gpu_jobs WHERE project_id=?", (pid,))
    assert len(jobs) == 1 and jobs[0]["status"] == "succeeded" and jobs[0]["settled"] == 1
    assert gpu.FakeProvider.terminated and not gpu.FakeProvider.boxes                    # torn down
    assert led.balances(uid)["paid"] == paid_before - jobs[0]["charged"]
    u = c.get("/api/billing/usage").json()
    assert u["entitlement"] == "paid" and u["gpu_jobs"][0]["status"] == "succeeded" and u["gpu_open"]


# ------------------------------------------------------------------ the Pro plan
class ProStripeAPI(FakeStripeAPI):
    def __call__(self, method, url, form, key):
        path = url.split("/v1/", 1)[1]
        if method == "POST" and path == "checkout/sessions":
            self.calls.append((method, path, dict(form)))
            return 200, {"id": "cs_test_pro", "url": "https://checkout.stripe.com/c/pay/cs_test_pro"}
        if method == "GET" and path.startswith("invoice_payments"):
            self.calls.append((method, path, dict(form)))
            return 200, {"data": [{"id": "inpay_1", "payment": {"type": "payment_intent", "payment_intent": "pi_basil"}}]}
        if method == "POST" and path.startswith("subscriptions/"):
            self.calls.append((method, path, dict(form)))
            return 200, {"id": path.split("/")[1], "object": "subscription", "status": "active", "metadata": {"plan": "pro"},
                         "cancel_at_period_end": form.get("cancel_at_period_end") == "true", "current_period_end": 1900000000}
        return super().__call__(method, url, form, key)


def ev(eid, kind, obj):
    return {"id": eid, "type": kind, "livemode": False, "created": int(time.time()), "data": {"object": obj}}


def test_pro_subscription_end_to_end(shop):
    c = shop()
    c.stripe._http = api = ProStripeAPI()
    db, led = c.app_ref.state.db, c.app_ref.state.ledger
    uid = db.one("SELECT id FROM users")["id"]
    r = c.post("/api/plan/pro", json={})
    assert r.status_code == 200 and r.json()["url"].startswith("https://checkout.stripe.com/")
    form = [f for m, p, f in api.calls if p == "checkout/sessions"][0]
    assert form["mode"] == "subscription" and form["line_items[0][price_data][recurring][interval]"] == "month" and form["line_items[0][price_data][unit_amount]"] == "2000"
    meta = {"user_id": str(uid), "plan": "pro"}
    assert hook(c, ev("evt_p1", "checkout.session.completed", {"id": "cs_test_pro", "mode": "subscription", "subscription": "sub_1", "metadata": meta})).status_code == 200
    assert billing.plan_of(db, uid) == "basic"                  # completed page alone is not the plan
    hook(c, ev("evt_p2", "customer.subscription.created", {"id": "sub_1", "status": "active", "metadata": meta, "cancel_at_period_end": False,
                                                            "items": {"data": [{"current_period_end": 1900000000}]}}))
    assert billing.plan_of(db, uid) == "pro" and billing.entitlement(db, uid) == "pro"
    inv = {"id": "in_1", "amount_paid": 2000, "currency": "usd", "parent": {"subscription_details": {"subscription": "sub_1", "metadata": meta}}}
    assert hook(c, ev("evt_p3", "invoice.paid", inv)).json()["credits"] == 2000
    assert hook(c, ev("evt_p3", "invoice.paid", inv)).json()["handled"] == "duplicate"           # replay
    assert hook(c, ev("evt_p3b", "invoice.paid", inv)).json()["credits"] == 0                    # another delivery of the same invoice
    assert led.balances(uid)["paid"] == 2000
    bad = {**inv, "id": "in_2", "amount_paid": 1}
    assert hook(c, ev("evt_p4", "invoice.paid", bad)).json()["handled"] == "paid_not_fulfilled" and led.balances(uid)["paid"] == 2000
    assert c.post("/api/plan/pro", json={}).status_code == 409                                   # already Pro
    r = c.post("/api/plan/cancel", json={})
    assert r.status_code == 200 and r.json()["cancel_at_period_end"] and billing.plan_of(db, uid) == "pro"   # until the month ends
    assert c.post("/api/plan/cancel", json={"resume": True}).json()["cancel_at_period_end"] is False
    hook(c, ev("evt_p5", "customer.subscription.deleted", {"id": "sub_1", "status": "canceled", "metadata": meta}))
    assert billing.plan_of(db, uid) == "basic" and led.balances(uid)["paid"] == 2000             # credits stay
    assert billing.entitlement(db, uid) == "paid"                                                 # they were paid for
    assert c.post("/api/plan/cancel", json={}).status_code == 409


def test_subscription_event_for_an_unknown_account_is_retried_not_dropped(shop):
    c = shop()
    r = hook(c, ev("evt_u1", "customer.subscription.created", {"id": "sub_9", "status": "active", "metadata": {"plan": "pro"}}))
    assert r.status_code == 500 and not c.app_ref.state.db.one("SELECT 1 AS x FROM stripe_events WHERE id='evt_u1'")


def test_forged_subscription_webhook_is_refused(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    r = hook(c, ev("evt_f", "customer.subscription.created", {"id": "sub_f", "status": "active", "metadata": {"user_id": str(uid), "plan": "pro"}}),
             secret="whsec_wrong")
    assert r.status_code == 400 and billing.plan_of(c.app_ref.state.db, uid) == "basic"


def test_credits_page_shows_pro_and_gpu_usage(gpu_site):
    c = gpu_site
    c.stripe._http = ProStripeAPI()
    page = c.get("/credits").text
    assert 'data-pro="pro"' in page and "Go Pro: $20 a month" in page
    db = c.app_ref.state.db
    uid = db.one("SELECT id FROM users")["id"]
    db.run("INSERT INTO gpu_jobs(id, user_id, project_id, provider, tier, rate, status, hold, max_seconds, created, gpu_seconds, charged, settled) "
           "VALUES ('j1', ?, 'p1', 'fake', 'gpu-l4', 133, 'succeeded', 100, 60, ?, 42, 2, 1)", (uid, time.time()))
    db.run("INSERT INTO subscriptions(id, user_id, status, period_end, livemode, created, updated) VALUES ('sub_1', ?, 'active', 1900000000, 0, 'x', 'x')", (uid,))
    db.run("UPDATE users SET plan='pro'")
    page = c.get("/credits").text
    assert "GPU usage" in page and "GPU L4 24 GB" in page and "Cancel Pro at the end of the month" in page and "renews on" in page


def test_a_refunded_or_disputed_pro_month_takes_its_credits_back(shop):
    c = shop()
    db, led = c.app_ref.state.db, c.app_ref.state.ledger
    uid = db.one("SELECT id FROM users")["id"]
    meta = {"user_id": str(uid), "plan": "pro"}
    hook(c, ev("evt_r1", "customer.subscription.created", {"id": "sub_r", "status": "active", "metadata": meta}))
    inv = {"id": "in_r", "amount_paid": 2000, "currency": "usd", "payment_intent": "pi_inv1",
           "parent": {"subscription_details": {"subscription": "sub_r", "metadata": meta}}}
    assert hook(c, ev("evt_r2", "invoice.paid", inv)).json()["credits"] == 2000
    ch = {"id": "ch_r", "object": "charge", "payment_intent": "pi_inv1", "amount": 2000, "amount_refunded": 2000, "refunded": True}
    assert hook(c, ev("evt_r3", "charge.refunded", ch)).json()["credits"] == -2000
    assert led.balances(uid)["paid"] == 0
    # a dispute that arrives before its invoice is kept, then acted on when the invoice comes
    inv2 = {**inv, "id": "in_r2", "payment_intent": "pi_inv2"}
    hook(c, ev("evt_r4", "charge.dispute.created", {"id": "dp_1", "object": "dispute", "payment_intent": "pi_inv2", "charge": "ch_2", "amount": 2000}))
    hook(c, ev("evt_r5", "invoice.paid", inv2))
    assert led.balances(uid)["paid"] == 0


def test_after_a_restart_unsettled_jobs_are_torn_down_and_settled_at_once(env):
    env.ledger.hold(2, "gpu:old", 500, paid_only=True)
    box = env.fake.launch("old", "gpu-t4", "img", [PY, "-c", "import time; time.sleep(60)"], tgz({}), 60, {})
    t0 = time.time() - 30                                       # well inside its deadline, but no process here runs it
    env.db.run("INSERT INTO gpu_jobs(id, user_id, provider, instance, tier, rate, status, hold, max_seconds, created, started, deadline) "
               "VALUES ('old', 2, 'fake', ?, 'gpu-t4', 104, 'running', 500, 3600, ?, ?, ?)", (box, t0, t0, t0 + 3600))
    env.jobs.reap()
    j = env.jobs.job("old")
    assert not env.fake.boxes and j["status"] == "reaped" and j["settled"] == 1 and 0 < j["charged"] <= 2


def test_same_request_twice_at_once_starts_one_box(env):
    got = []
    t = threading.Thread(target=lambda: got.append(env.jobs.run(2, "s", [PY, "-c", "import time; time.sleep(1)"], "gpu-t4", tgz({}), idem="dup")))
    t.start()
    for _ in range(100):
        if env.fake.launched:
            break
        time.sleep(0.02)
    with pytest.raises(gpu.GpuRefused) as e:
        env.jobs.run(2, "s", OK_CMD, "gpu-t4", tgz({}), idem="dup")
    t.join(10)
    assert e.value.status == 409 and len(env.fake.launched) == 1 and got[0]["status"] == "succeeded"


def test_a_closed_connection_ends_the_job(env):
    stop, got = threading.Event(), {}
    t = threading.Thread(target=lambda: got.update(env.jobs.run(2, "s", [PY, "-c", "import time; time.sleep(60)"], "gpu-t4", tgz({}), stop=stop)))
    t.start()
    for _ in range(100):
        if env.fake.boxes:
            break
        time.sleep(0.05)
    stop.set()
    t.join(10)
    assert got["status"] == "cancelled" and not env.fake.boxes


def test_a_basil_invoice_without_payment_intent_is_still_refundable(shop):
    c = shop()
    c.stripe._http = ProStripeAPI()
    db, led = c.app_ref.state.db, c.app_ref.state.ledger
    uid = db.one("SELECT id FROM users")["id"]
    meta = {"user_id": str(uid), "plan": "pro"}
    hook(c, ev("evt_b1", "customer.subscription.created", {"id": "sub_b", "status": "active", "metadata": meta}))
    inv = {"id": "in_b", "amount_paid": 2000, "currency": "usd", "parent": {"subscription_details": {"subscription": "sub_b", "metadata": meta}}}
    assert hook(c, ev("evt_b2", "invoice.paid", inv)).json()["credits"] == 2000
    ch = {"id": "ch_b", "object": "charge", "payment_intent": "pi_basil", "amount": 2000, "amount_refunded": 2000, "refunded": True}
    assert hook(c, ev("evt_b3", "charge.refunded", ch)).json()["credits"] == -2000 and led.balances(uid)["paid"] == 0


def test_a_closed_connection_to_the_gpu_endpoint_stops_the_job(gpu_site, monkeypatch):
    """Over a real server socket: the client goes away after the first line, the box is torn down within seconds."""
    import socket
    import uvicorn
    c = gpu_site
    db, led = c.app_ref.state.db, c.app_ref.state.ledger
    pid = to_approval(c)
    uid = db.project(pid)["user_id"]
    led.grant(uid, 10000, paid=True)
    make_gpu(c, pid)
    db.update_project(pid, status="running")
    tk = run_ticket(c, pid)["RH_GPU_TICKET"]
    srv = uvicorn.Server(uvicorn.Config(c.app_ref, host="127.0.0.1", port=0, log_level="error", lifespan="off"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    port = srv.servers[0].sockets[0].getsockname()[1]
    body = json.dumps({"command": [PY, "-c", "print('up', flush=True); import time; time.sleep(120)"], "files_b64": base64.b64encode(tgz({})).decode()}).encode()
    s = socket.create_connection(("127.0.0.1", port))
    s.sendall(b"POST /api/gpu/run HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nX-Stemma-Project: " + pid.encode() +
              b"\r\nX-Stemma-Ticket: " + tk.encode() + b"\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
    got = b""
    while b"up" not in got:
        chunk = s.recv(4096)
        assert chunk, got
        got += chunk
    s.close()
    try:
        for _ in range(300):
            j = db.one("SELECT * FROM gpu_jobs WHERE project_id=?", (pid,))
            if j and j["settled"]:
                break
            time.sleep(0.1)
        assert j["settled"] == 1 and j["status"] == "cancelled" and not gpu.FakeProvider.boxes
    finally:
        srv.should_exit = True
        th.join(10)
