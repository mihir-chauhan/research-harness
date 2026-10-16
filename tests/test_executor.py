"""Model work on another machine (rhweb/remote.py, rhweb/remote_backend.py, rhweb/executor.py): a site with
RH_EXECUTOR=remote and an executor that calls it, in one process. The executor talks to the site only through
the site's own addresses, with the token."""
from __future__ import annotations

import threading
import time

import pytest

from conftest import confirmed, needs_tex, sign_in, wait_for

from rhweb import remote
from rhweb.agent import backends

TOKEN = "executor-test-token-" + "x" * 30
SEED = "Is momentum more robust than plain gradient descent to ill-conditioned least squares problems?"


class Wire:
    """`requests` as the executor uses it, carried by the test client instead of a socket."""

    def __init__(self, client):
        self.c = client

    def post(self, url, json=None, headers=None, timeout=None, allow_redirects=False):
        return self.c.post(url, json=json, headers=headers)

    def put(self, url, params=None, data=None, headers=None, timeout=None, allow_redirects=False):
        return self.c.put(url, params=params, content=data.read(), headers=headers)

    def get(self, url, params=None, headers=None, stream=False, timeout=None, allow_redirects=False):
        r = self.c.get(url, params=params, headers=headers)

        class Got:
            status_code = r.status_code

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def raise_for_status(self):
                r.raise_for_status()

            def iter_content(self, n):
                yield r.content
        return Got()


def until(cond, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def pair(make_client, tmp_path, resolver):
    """(site client, start an executor). The executor has a data folder of its own and the demo backend."""
    from rhweb.config import load_settings
    from rhweb.executor import Executor, Site
    made = []

    def site(**overrides):
        c = make_client(executor="remote", executor_token_sha256=remote.token_hash(TOKEN), **overrides)
        return c

    def box(c, name="box1", token=TOKEN, **env):
        s = load_settings({"RH_DATA_DIR": str(tmp_path / name), "RH_AGENT": "mock", "RH_MIN_PAGES": "4", "RH_MAX_JOBS": "2", **env})
        ex = Executor(s, Site("http://testserver", token, name, session=Wire(c)), resolver=resolver)
        ex.claim_wait = 0.2
        ex.thread = threading.Thread(target=ex.run_forever, daemon=True)
        ex.thread.start()
        made.append(ex)
        return ex
    yield site, box
    for ex in made:
        ex.stop(timeout=10)
    backends.refuse_local(None)


def test_the_executors_addresses_do_not_exist_without_the_token(make_client, pair):
    site, _ = pair
    c = site()
    auth = {"Authorization": f"Bearer {TOKEN}"}
    jid = "0" * 32
    calls = [("post", "/internal/executor/claim", {"json": {"executor": "x"}}),
             ("get", f"/internal/executor/jobs/{jid}/folder", {}),
             ("post", f"/internal/executor/jobs/{jid}/beat", {"json": {"executor": "x"}}),
             ("put", f"/internal/executor/jobs/{jid}/folder", {"content": b"x"}),
             ("post", f"/internal/executor/jobs/{jid}/release", {"json": {"executor": "x"}}),
             ("post", f"/internal/executor/jobs/{jid}/done", {"json": {"executor": "x", "ok": True}})]
    for method, path, kw in calls:
        assert getattr(c, method)(path, **kw).status_code == 404, path                              # no token
        assert getattr(c, method)(path, headers={"Authorization": "Bearer " + "y" * 50}, **kw).status_code == 404, path
    assert c.post("/internal/executor/claim", json={"executor": "x"}, headers=auth).status_code == 204                 # the token: nothing waits
    assert c.post(f"/internal/executor/jobs/{jid}/beat", json={"executor": "x"}, headers=auth).status_code == 410       # not a job of yours
    assert c.post("/internal/executor/jobs/not-an-id/beat", json={"executor": "x"}, headers=auth).status_code == 404
    assert c.put(f"/internal/executor/jobs/{jid}/folder", params={"executor": "x"}, content=b"x", headers=auth).status_code == 410
    # a site that has no executor configured has no such addresses at all, token or not
    backends.refuse_local(None)
    plain = make_client(executor="local", executor_token_sha256=remote.token_hash(TOKEN))
    assert plain.post("/internal/executor/claim", json={"executor": "x"}, headers=auth).status_code == 404


def test_a_site_with_an_executor_runs_no_model_written_command_itself(pair, make_client, tmp_path):
    site, _ = pair
    site()
    with pytest.raises(backends.AgentError, match="executor"):
        backends.guard_for([tmp_path])
    with pytest.raises(backends.AgentError, match="executor"):
        backends.guarded(["true"], [tmp_path])
    make_client(executor="local")                # the next app in this process is an ordinary one again
    backends.guard_for([tmp_path])


@needs_tex
def test_a_study_runs_on_the_executor_and_comes_back_whole(pair):
    site, box = pair
    c = site()
    sign_in(c)
    db, s = c.app_ref.state.db, c.app_ref.state.settings
    assert c.get("/api/queue").json()["machine"] == "away"
    pid = c.post("/api/projects", json={"seed": SEED}).json()["id"]
    time.sleep(0.5)
    assert db.project(pid)["status"] == "clarifying"            # no executor yet: the questions wait, nothing fails
    ex = box(c)
    st = wait_for(c, pid, {"awaiting_answers"})
    answers = {q["id"]: q["options"][0] for q in st["questions"]["questions"]}
    assert c.post(f"/api/projects/{pid}/answers", json={"answers": answers}).json() == {"ok": True}
    wait_for(c, pid, {"awaiting_approval"}, timeout=300)
    assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 200
    done = wait_for(c, pid, {"done", "failed"}, timeout=600)
    assert done["status"] == "done", done.get("error")
    assert c.get("/api/queue").json()["machine"] == "ready"
    p = db.project(pid)
    ws = __import__("pathlib").Path(p["workspace"])
    # the folder was made on the executor and is the site's now, with its history, under the site's workspaces
    assert ws.is_relative_to(s.workspaces_dir) and (ws / "paper" / "main.pdf").is_file() and (ws / "results" / "runs.jsonl").is_file()
    assert (ws / "results" / "platform_check.json").is_file() and p["checks"]["passed"] is True and p["checks"]["pages"] >= 1
    from rhweb.github import study_git
    log = study_git(["log", "--format=%s"], ws).stdout.decode().splitlines()
    assert log[0].startswith("checks: final verification report") and any(m.startswith("scaffold:") for m in log)
    msgs = [e["message"] for e in db.events(pid)]
    assert any("experiments: done" in m or "paper: done" in m for m in msgs), msgs       # the executor's progress lines arrived
    assert any(m.startswith("Checking the paper") for m in msgs)
    assert c.get(f"/p/{pid}/paper.pdf").status_code == 200
    # the work was done elsewhere and is charged here all the same: the estimate held at the gate, released, the usage charged
    from rhweb import billing
    led = [(r["kind"], r["pool"], r["delta"]) for r in db.all(f"SELECT kind, {billing._POOL} AS pool, delta FROM ledger WHERE project_id=? ORDER BY id", (pid,))]
    assert led[0] == ("hold", "free", -p["est_credits"]) and led[-1][0] == "charge" and sum(x[2] for x in led) == -p["charged_credits"] < 0
    assert p["brief"]["hardware"] == "cpu" and not any(e["kind"] == "meter" for e in db.events(pid))  # usage lines are not shown
    # nothing of the study is left on the executor, and the site ran none of it
    assert not any((ex.s.workspaces_dir).glob("*/*"))
    kinds = [r["kind"] for r in db.all("SELECT kind FROM remote_jobs ORDER BY created")]
    assert kinds == ["clarify", "brief", "run"] and db.one("SELECT COUNT(*) AS n FROM remote_jobs WHERE taken=0")["n"] == 0
    # publishing has the checks made on the executor too, and the paper is submitted
    r = c.post(f"/api/projects/{pid}/publish", json={})
    assert r.status_code == 200, r.text
    assert [x["kind"] for x in db.all("SELECT kind FROM remote_jobs ORDER BY created")][-1] == "verify"
    assert db.project(pid)["paper_id"]
    c.app_ref.state.runner.wait_idle(120)


def test_a_stop_reaches_the_executor_and_a_lost_executor_gives_the_job_back(pair, monkeypatch):
    site, box = pair
    monkeypatch.setattr(remote, "LEASE_S", 6.0)             # (short, but longer than a loaded machine takes between two heartbeats)
    c = site(max_concurrent_jobs=2)
    sign_in(c)
    db = c.app_ref.state.db
    ex = box(c)
    started, go = [], threading.Event()

    def held(ctx):                              # the agent, standing still until it is told to stop
        started.append(ctx.project_id)
        while not go.wait(0.05):
            if ctx.cancel.is_set():
                raise backends.Cancelled("cancelled")
        raise backends.AgentError("let through")
    monkeypatch.setattr(ex.backend, "run", held)
    monkeypatch.setattr("rhweb.executor.BEAT_S", 0.3)

    def submit():
        pid = c.post("/api/projects", json={"seed": SEED}).json()["id"]
        st = wait_for(c, pid, {"awaiting_answers"})
        assert c.post(f"/api/projects/{pid}/answers", json={"answers": {q["id"]: q["options"][0] for q in st["questions"]["questions"]}}).status_code == 200
        wait_for(c, pid, {"awaiting_approval"}, timeout=300)
        assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 200
        return pid

    a = submit()
    assert until(lambda: started == [a], 60)
    assert c.post(f"/api/projects/{a}/cancel", json={}).status_code == 200
    assert wait_for(c, a, {"cancelled"}, timeout=60)["status"] == "cancelled"
    assert db.one("SELECT state FROM remote_jobs WHERE kind='run'")["state"] == "cancelled"

    # a second study; this time the executor vanishes in the middle (no goodbye, no more heartbeats)
    b = submit()
    assert until(lambda: started == [a, b], 60)
    ex.stopping.set()
    for job in list(ex.jobs.values()):
        job.over.set()                          # its heartbeat stops, the agent thread is left hanging: a dead machine
    assert until(lambda: db.one("SELECT state FROM remote_jobs WHERE key=?", (f"run:{b}",))["state"] == "queued", 60)       # the lease ran out
    assert db.project(b)["status"] == "running"                   # the study is not failed for it
    ex2 = box(c, name="box2")
    seen = []
    monkeypatch.setattr(ex2.backend, "run", lambda ctx: (seen.append((ctx.project_id, ctx.resume)), (_ for _ in ()).throw(backends.AgentError("second machine got it")))[1])
    assert wait_for(c, b, {"failed"}, timeout=60)["error"].startswith("second machine got it")
    assert seen == [(b, False)] and db.one("SELECT attempts, executor FROM remote_jobs WHERE key=?", (f"run:{b}",)) == {"attempts": 2, "executor": "box2"}
    go.set()


def test_waiting_for_a_machine_costs_nothing(pair, monkeypatch):
    """A study that holds a place while no executor is there, and is stopped, is charged nothing: the clock starts
    when a machine takes the work."""
    site, box = pair
    c = site(max_concurrent_jobs=1)             # the person presses Start (no auto start), so the brief exists before the machine goes away
    sign_in(c)
    db, runner = c.app_ref.state.db, c.app_ref.state.runner
    ex = box(c)
    pid = c.post("/api/projects", json={"seed": SEED}).json()["id"]
    st = wait_for(c, pid, {"awaiting_answers"})
    assert c.post(f"/api/projects/{pid}/answers", json={"answers": {q["id"]: q["options"][0] for q in st["questions"]["questions"]}}).status_code == 200
    wait_for(c, pid, {"awaiting_approval"})
    ex.stop(timeout=10)                         # the machine is away
    ex.thread.join(10)
    assert not ex.thread.is_alive()
    assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 200
    assert until(lambda: db.one("SELECT state FROM remote_jobs WHERE kind='run'") == {"state": "queued"}, 60)
    time.sleep(1.2)
    assert db.project(pid)["status"] == "running" and c.get("/api/queue").json()["machine"] in ("away", "ready")
    assert c.post(f"/api/projects/{pid}/cancel", json={}).status_code == 200
    assert wait_for(c, pid, {"cancelled"}, timeout=60)["status"] == "cancelled"
    assert runner.wait_idle(30)
    kinds = [(r["kind"], r["delta"]) for r in db.all("SELECT kind, delta FROM ledger WHERE project_id=? ORDER BY id", (pid,))]
    est = db.project(pid)["est_credits"]
    assert kinds == [("hold", -est), ("release", est)] and db.project(pid)["charged_credits"] == 0      # held, given back, nothing charged
    # and the rule itself: no machine ever took it -> 0; one did -> the usual count from that moment
    class Took:
        def __init__(self, when): self.when = when
        def work_began(self, project_id): return self.when
    p = db.project(pid)
    monkeypatch.setattr(runner, "backend", Took(None))
    assert runner._used(pid, p, time.time() - 600, time.time() - 600, False) == 0
    monkeypatch.setattr(runner, "backend", Took(time.time() - 120))
    assert runner._used(pid, p, time.time() - 600, time.time() - 600, True) > 0
