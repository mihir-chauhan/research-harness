"""The research swarm made safe to leave on in production: the scoring folder cannot be a link out of the study, a Stop
ends a verifier at once, a steered agent's words stay private, the default study does not hillclimb, and the platform's
own limits (exploration levels, spend cap, round budget, daily and site-wide limits, the kill switch) hold whatever a
stage agent wrote into results/swarm.json. A swarm that breaks never fails its study."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import confirmed, sign_in, wait_for
from test_platform import start_project, to_approval
from test_swarm import init, set_x, ws  # noqa: F401  (the toy study fixture)

from rh import registry, swarm
from rh.paths import ProjectPaths
from rhweb import swarm as swarm_view
from rhweb.agent import backends
from rhweb.agent.backends import ClaudeBackend, RunContext


# ------------------------------------------------------------------ the scoring folder (Codex finding, critical)
def test_a_link_at_the_scoring_folder_is_removed_never_granted(tmp_path, monkeypatch):
    ws_ = tmp_path / "data" / "workspaces" / "t" / "s"
    ws_.mkdir(parents=True)
    other = tmp_path / "another-workspace"
    other.mkdir()
    (other / "precious.txt").write_text("keep me")
    (ws_ / ".swarm").mkdir()
    (ws_ / ".swarm" / "_score").symlink_to(other, target_is_directory=True)
    seen = {}

    class FakePopen:
        def __init__(self, cmd, **kw):
            seen["env"] = kw["env"]
            self.pid, self.returncode = os.getpid(), 0

        def communicate(self, timeout=None):
            return "", ""
    monkeypatch.setattr(backends.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(backends.usage, "Meter", lambda *a, **k: type("M", (), {"stop": lambda self: {}})())
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=ws_, python=sys.executable, brand="S", emit=lambda *a: None)
    ClaudeBackend("claude")._swarm_rh(ctx, "swarm", "status")
    score = ws_ / ".swarm" / "_score"
    assert score.is_dir() and not score.is_symlink()                  # the link is gone, a real folder of the study is there
    assert (other / "precious.txt").read_text() == "keep me"            # nothing was written through it
    guard = seen["env"].get("RH_SWARM_VERIFY_GUARD", "")
    assert str(other) not in guard and str(other.resolve()) not in guard


def test_a_linked_swarm_folder_is_replaced_too(tmp_path):
    root = tmp_path / "study"
    root.mkdir()
    out = tmp_path / "out"
    out.mkdir()
    (root / ".swarm").symlink_to(out, target_is_directory=True)
    got = swarm.safe_scoring_root(ProjectPaths(root))
    assert got == root / ".swarm" / "_score" and not (root / ".swarm").is_symlink() and not list(out.iterdir())
    (root / ".swarm" / "_score").rmdir()
    (root / ".swarm" / "_score").write_text("a file")                  # anything that is not a folder is replaced
    assert swarm.safe_scoring_root(ProjectPaths(root)).is_dir()


# ------------------------------------------------------------------ Stop ends a verifier (Codex finding)
def _slow_verifier(monkeypatch):
    real = subprocess.Popen

    def slow(cmd, **kw):                                                # the verifier: 60 s of work (ps and the like as they are)
        if "rh.cli" not in cmd:
            return real(cmd, **kw)
        return real([sys.executable, "-c", "import time; time.sleep(60)"], **{**kw, "env": os.environ.copy()})
    monkeypatch.setattr(backends.subprocess, "Popen", slow)
    monkeypatch.setattr(backends.usage, "Meter", lambda *a, **k: type("M", (), {"stop": lambda self: {}})())


@pytest.mark.parametrize("how", ["cancel", "halt"])
def test_a_stop_or_the_kill_switch_ends_a_scoring_run_at_once(tmp_path, monkeypatch, how):
    ws_ = tmp_path / "data" / "workspaces" / "t" / "s"
    ws_.mkdir(parents=True)
    _slow_verifier(monkeypatch)
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=ws_, python=sys.executable, brand="S", emit=lambda *a: None)
    switched = threading.Event()
    threading.Timer(1.0, (ctx.cancel if how == "cancel" else switched).set).start()
    t0 = time.time()
    r = ClaudeBackend("claude")._swarm_rh(ctx, "swarm", "finish", "n1", "x", halt=switched.is_set)
    assert time.time() - t0 < 15 and r.returncode == 130 and "stopped" in r.stderr


def test_bookkeeping_is_not_cut_short_by_a_stop(tmp_path, monkeypatch):
    ws_ = tmp_path / "data" / "workspaces" / "t" / "s"
    ws_.mkdir(parents=True)
    real = subprocess.Popen
    monkeypatch.setattr(backends.subprocess, "Popen", lambda cmd, **kw: real(cmd, **kw) if "rh.cli" not in cmd else
                        real([sys.executable, "-c", "import time; time.sleep(2)"], **{**kw, "env": os.environ.copy()}))
    monkeypatch.setattr(backends.usage, "Meter", lambda *a, **k: type("M", (), {"stop": lambda self: {}})())
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=ws_, python=sys.executable, brand="S", emit=lambda *a: None)
    ctx.cancel.set()
    assert ClaudeBackend("claude")._swarm_rh(ctx, "swarm", "abandon").returncode == 0      # abandon/freeze finish their work


def test_an_interrupted_round_does_not_leave_ok_rows(ws):  # noqa: F811
    init(ws, "--agents", "2", "--rounds", "4")
    pp = ProjectPaths(ws)
    job = swarm.plan(pp, 1)[0]
    st = swarm.load(pp)
    # a verifier that logged one seed and was then stopped
    registry.append(pp.runs, {"run_id": "half", "kind": "method", "name": st["name"], "group": swarm.GROUP, "status": "ok",
                              "task": "toy", "seed": 0, "metrics": {"acc": 99.0}, "tags": ["swarm", f"swarm-{job['node']}"],
                              "config": {"split": "val", "swarm_node": job["node"]}, "logged": "2026-10-28T00:00:00"})
    assert swarm.abandon_running(pp) == [job["node"]]
    row = [r for r in registry.read_rows(pp.runs) if r.get("run_id") == "half"][0]
    assert row["status"] == "superseded"


# ------------------------------------------------------------------ the owner's words stay private (Codex finding)
def test_a_steered_agents_words_reach_no_committed_or_public_file(ws):  # noqa: F811
    phrase = "zebra-quokka-7731"
    init(ws, "--agents", "2", "--rounds", "8")
    pp = ProjectPaths(ws)
    rec = swarm.steer(pp, "n0", f"please try {phrase}", "follow")
    jobs = swarm.plan(pp, 3)
    job = next(j for j in jobs if j["agent"] == rec["agent"])
    assert phrase in job["bias"]["prompt"]                              # the steered agent itself is told
    set_x(job["worktree"], 4)
    nd = swarm.finish(pp, job["node"], f"set X to 4 as asked: {phrase}")
    assert nd["kept"] and nd["change"] == swarm.STEERED_CHANGE
    assert phrase in swarm.change_text(pp, nd)                         # its own history keeps it, privately
    for j in jobs:
        if j is not job:
            swarm.finish(pp, j["node"], "nothing")
    swarm.freeze(pp)
    for f in ("results/swarm.json", "results/runs.jsonl", "results/SWARM.md"):
        assert phrase not in (ws / f).read_text(), f
    log = subprocess.run(["git", "log", "--all", "--format=%B"], cwd=ws, capture_output=True, text=True).stdout
    assert phrase not in log
    tracked = subprocess.run(["git", "ls-files"], cwd=ws, capture_output=True, text=True).stdout
    assert swarm.PRIVATE not in tracked


# ------------------------------------------------------------------ the default study does not hillclimb (Codex finding)
def test_the_default_study_prompt_has_no_hillclimb():
    default, focused = backends.study_prompt(False), backends.study_prompt(True)
    assert "rh climb" not in default and "<!--climb" not in default
    assert "rh climb init" in focused and "Climb before you measure" in focused and "<!--" not in focused
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=Path("/tmp"), python=sys.executable, brand="S", emit=lambda *a: None)
    assert "rh climb" not in ClaudeBackend("claude")._run_prompt(ctx)
    ctx.climb = True
    assert "rh climb init" in ClaudeBackend("claude")._run_prompt(ctx)


# ------------------------------------------------------------------ the platform's limits hold
def _orchestrate(ws_, **kw):
    pp = ProjectPaths(ws_)
    calls = []

    def call(*args):
        calls.append(args)
        return subprocess.run([sys.executable, "-m", "rh.cli", *args], cwd=ws_, capture_output=True, text=True,
                              env={**os.environ, "RH_PROJECT": str(ws_)})

    def propose(job):
        set_x(job["worktree"], 2 + int(job["node"][1:]) % 3)
        return {"change": "X moved"}
    events = []
    swarm_view.Orchestrator(ws_, propose, lambda k, m, p=None: events.append((k, m)), threading.Event(), call=call,
                            parallel=2, poll_s=0.05, **kw).run()
    return swarm.load(pp), events


def test_the_platform_round_budget_holds_whatever_swarm_json_says(ws):  # noqa: F811
    init(ws, "--agents", "3", "--rounds", "100")                        # a stage agent asked for 100 rounds
    st, events = _orchestrate(ws, max_rounds=5)
    assert swarm.tries(st) == 5
    assert any("round budget used (5/5)" in m for k, m in events if k == "log")


def test_the_spend_cap_stops_new_rounds(ws):  # noqa: F811
    init(ws, "--agents", "3", "--rounds", "100")
    spent = {"usd": 0.0}

    def spend():
        spent["usd"] += 1.0                                             # each look: another dollar used
        return spent["usd"]
    st, events = _orchestrate(ws, max_rounds=50, spent=spend, max_usd=3.0)
    assert 0 < swarm.tries(st) < 10
    assert any("spend cap reached" in m for k, m in events if k == "log")


def test_the_kill_switch_stops_the_swarm_and_a_broken_switch_counts_as_off(ws):  # noqa: F811
    init(ws, "--agents", "3", "--rounds", "100")
    st, events = _orchestrate(ws, max_rounds=50, halt=lambda: True)
    assert swarm.tries(st) == 0 and any("switched off" in m for k, m in events if k == "log")

    def broken():
        raise RuntimeError("database locked")
    st, _ = _orchestrate(ws, max_rounds=50, halt=broken)
    assert swarm.tries(st) == 0


def test_a_broken_round_is_closed_and_the_swarm_goes_on(ws):  # noqa: F811
    init(ws, "--agents", "2", "--rounds", "100")
    pp = ProjectPaths(ws)
    n = {"k": 0}

    def call(*args):
        if args[:2] == ("swarm", "finish"):
            n["k"] += 1
            if n["k"] == 1:
                raise OSError("disk hiccup")
        return subprocess.run([sys.executable, "-m", "rh.cli", *args], cwd=ws, capture_output=True, text=True,
                              env={**os.environ, "RH_PROJECT": str(ws)})
    swarm_view.Orchestrator(ws, lambda job: set_x(job["worktree"], 3) or {"change": "x"}, lambda *a: None, threading.Event(),
                            call=call, parallel=1, poll_s=0.05, max_rounds=3).run()
    st = swarm.load(pp)
    assert swarm.tries(st) == 3 and not [x for x in st["nodes"] if x.get("state") == "running"]


def test_discard_puts_a_swarm_aside(ws):  # noqa: F811
    init(ws, "--agents", "2", "--rounds", "4")
    pp = ProjectPaths(ws)
    swarm.plan(pp, 1)
    assert "discarded" in swarm.discard(pp, "nothing could be scored")
    assert swarm.load(pp) is None and not (ws / ".swarm").exists()
    assert json.loads((ws / "results" / "swarm_discarded.json").read_text())["discarded"]["why"] == "nothing could be scored"
    assert swarm.check_problems(pp) == []                               # rh check does not wait for a freeze


# ------------------------------------------------------------------ levels, limits and the switch on the site
def test_levels_are_offered_only_with_the_swarm_on(make_client):
    client = make_client(swarm="off")
    sign_in(client)
    pid = start_project(client)
    to_approval(client, pid)
    st = client.get(f"/api/projects/{pid}").json()
    assert st["explore"] is None                                        # the page shows nothing new
    r = client.post(f"/api/projects/{pid}/explore", json={"level": "wide"})
    assert r.status_code == 409
    assert client.post(f"/api/projects/{pid}/explore", json={"level": "single"}).status_code == 200


def test_daily_limit_pro_five_times_site_places_and_switch(make_client):
    client = make_client(swarm="on", swarm_daily=1, swarm_max_active=3)
    sign_in(client)
    app = client.app_ref
    db = app.state.db if hasattr(app.state, "db") else None
    pid = start_project(client)
    to_approval(client, pid)
    assert client.post(f"/api/projects/{pid}/explore", json={"level": "balanced"}).status_code == 200
    from rhweb.config import load_settings  # noqa: F401
    s = app.state.settings if hasattr(app.state, "settings") else None
    db = db or app.state.runner.db
    s = s or app.state.runner.s
    user = db.one("SELECT * FROM users WHERE login='tester'")
    swarm_view.note_start(db, user["id"], "other-study", "wide")        # one swarm study already today
    why = swarm_view.levels_for(db, s, user, "basic", pid)
    assert why["balanced"] and "a day" in why["balanced"] and why["single"] is None and why["focused"] is None
    assert swarm_view.levels_for(db, s, user, "pro", pid)["balanced"] is None      # Pro: five a day
    r = client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid))
    assert r.status_code == 409 and "not available" in r.json()["error"]
    # the kill switch: no exploring level, Single pass still works
    swarm_view.set_halt(db, True, "test")
    st = client.get(f"/api/projects/{pid}").json()
    assert st["explore"]["halted"] and not [lv for lv in st["explore"]["levels"] if lv["available"] and lv["key"] != "single"]
    assert client.post(f"/api/projects/{pid}/explore", json={"level": "focused"}).status_code == 409
    assert client.post(f"/api/projects/{pid}/explore", json={"level": "single"}).status_code == 200
    swarm_view.set_halt(db, False, "test")
    assert not swarm_view.halted(db)


def test_site_wide_places(make_client):
    client = make_client(swarm="on", swarm_daily=0, swarm_max_active=1)
    sign_in(client)
    runner = client.app_ref.state.runner
    db, s = runner.db, runner.s
    user = db.one("SELECT * FROM users WHERE login='tester'")
    pid = start_project(client)
    to_approval(client, pid)
    db.run("INSERT INTO projects(id, user_id, seed, status, created, updated, explore, backend) VALUES ('aaaaaaaaaaaa', ?, 's', 'running', 'x', 'x', 'wide', 'mock')",
           (user["id"],))
    assert "place" in swarm_view.levels_for(db, s, user, "basic", pid)["wide"]


def test_a_swarm_that_breaks_does_not_fail_its_study(make_client, monkeypatch):
    client = make_client(swarm="on", swarm_rounds=4, swarm_parallel=1)
    sign_in(client)
    pid = start_project(client)
    to_approval(client, pid)
    assert client.post(f"/api/projects/{pid}/explore", json={"level": "balanced"}).status_code == 200

    def boom(self):
        raise RuntimeError("the allocator broke")
    monkeypatch.setattr(swarm_view.Orchestrator, "run", boom)
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    st = wait_for(client, pid, ("done", "failed"))
    assert st["status"] == "done", st.get("error")


def test_a_kill_switch_before_the_start_runs_a_single_pass(make_client):
    client = make_client(swarm="on", swarm_rounds=4, swarm_parallel=1)
    sign_in(client)
    runner = client.app_ref.state.runner
    pid = start_project(client)
    to_approval(client, pid)
    assert client.post(f"/api/projects/{pid}/explore", json={"level": "balanced"}).status_code == 200
    plan = runner._explore(runner.db.project(pid))
    assert plan["swarm"] and plan["swarm_rounds"] == 4 and plan["swarm_agents"] == 3 and plan["swarm_max_usd"] > 0
    swarm_view.set_halt(runner.db, True)
    assert runner._explore(runner.db.project(pid))["swarm"] is False
    swarm_view.set_halt(runner.db, False)


def test_steering_is_rate_limited(make_client):
    client = make_client(swarm="on")
    sign_in(client)
    runner = client.app_ref.state.runner
    pid = start_project(client)
    to_approval(client, pid)
    runner.db.update_project(pid, status="running")
    ok = client.post(f"/api/projects/{pid}/swarm/steer", json={"node": "n0", "action": "follow", "text": "try this"})
    assert ok.status_code == 200, ok.text
    again = client.post(f"/api/projects/{pid}/swarm/steer", json={"node": "n0", "action": "follow", "text": "and this"})
    assert again.status_code == 429 and "seconds" in again.json()["error"]
    runner.db.update_project(pid, status="cancelled")


def test_the_heartbeat_carries_the_switch_and_the_executor_obeys(tmp_path):
    from rhweb.executor import Site
    halt = threading.Event()

    class R:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"cancel": False, "swarm_halt": True}
    site = Site.__new__(Site)
    site._post = lambda *a, **k: R()
    assert site.beat("j", "l", [], [], halt) is True and halt.is_set()


def test_the_estimate_follows_the_level_and_the_cap_follows_the_estimate():
    b = {"hardware": "cpu", "est_minutes": 30}
    totals = [swarm_view.estimate_for(b, k)["total"] for k in swarm_view.LEVELS]
    assert totals == sorted(totals) and len(set(totals)) == 4
    s = type("S", (), {"swarm_max_usd": 25.0})()
    assert swarm_view.spend_cap_usd(s, "balanced") == pytest.approx(45 * 0.10 * 2)
    assert swarm_view.spend_cap_usd(s, "wide") == pytest.approx(20.0)
    assert swarm_view.spend_cap_usd(type("S", (), {"swarm_max_usd": 5.0})(), "wide") == 5.0


# ------------------------------------------------------------------ gate round 1 (review)
def test_the_budget_and_the_spend_hold_across_attempts(ws):  # noqa: F811
    init(ws, "--agents", "3", "--rounds", "100")                        # an oversized swarm.json
    st, _ = _orchestrate(ws, max_rounds=4, spent=lambda: 2.0, max_usd=5.0)
    assert swarm.tries(st) == 4
    led = swarm_view.read_ledger(ProjectPaths(ws))
    assert led["given"] == 4 and led["usd"] == 2.0
    st, events = _orchestrate(ws, max_rounds=4)                          # a resumed attempt: no fresh allowance
    assert swarm.tries(st) == 4 and any("round budget used (4/4)" in m for k, m in events if k == "log")
    st, events = _orchestrate(ws, max_rounds=10, spent=lambda: 3.5, max_usd=5.0)      # 2.0 before + 3.5 now is over 5
    assert swarm.tries(st) == 4 and any("spend cap reached" in m for k, m in events if k == "log")
    assert ".swarm_platform.json" in (ws / ".gitignore").read_text()


def test_the_spend_cap_stops_a_session_that_is_going(tmp_path, monkeypatch):
    ws_ = tmp_path / "data" / "workspaces" / "t" / "s"
    ws_.mkdir(parents=True)
    stopped = {}

    def fake_tier(self, sub, make_prompt, round_dir=None):
        t0 = time.time()
        while not sub.cancel.is_set() and time.time() - t0 < 20:      # a session that keeps spending
            sub.emit("meter", json.dumps({"model_usd": 1.0 + time.time() - t0}))
            time.sleep(0.2)
        stopped["after"] = time.time() - t0
        raise backends.Cancelled("cancelled")
    monkeypatch.setattr(ClaudeBackend, "_on_a_tier", fake_tier)
    from rh import swarm as engine
    monkeypatch.setattr(engine, "load", lambda pp: {"agents": [{"id": "a1", "bias": {"key": "mechanism"}, "head_score": 0}],
                                                    "nodes": [], "metric": "m", "higher_is_better": True, "task": "t", "seeds": [0],
                                                    "command": ["x"], "scope": ["method"]})
    monkeypatch.setattr(engine, "agent", lambda st, aid: st["agents"][0])
    monkeypatch.setattr(engine, "best_node", lambda st: None)
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=ws_, python=sys.executable, brand="S", emit=lambda *a: None,
                     swarm_max_usd=2.0)
    pool = backends._MeterPool(ctx)
    monkeypatch.setattr(backends, "report_meter", lambda *a, **k: None)
    ClaudeBackend("claude")._swarm_round(ctx, {"node": "n1", "agent": "a1", "worktree": str(ws_), "bias": {"key": "mechanism"}}, pool)
    assert stopped["after"] < 6                                          # stopped near $2, not at the 20-minute limit


# ------------------------------------------------------------------ gate round 1 (QA)
def test_the_private_file_is_ignored_even_when_gitignore_had_the_swarm_folder(ws):  # noqa: F811
    (ws / ".gitignore").write_text(".swarm/\n")                          # an older swarm wrote only this line
    subprocess.run(["git", "add", ".gitignore"], cwd=ws, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "ignore"], cwd=ws, check=True)
    init(ws, "--agents", "2", "--rounds", "4")
    swarm.steer(ProjectPaths(ws), "n0", "the secret words go here", "follow")
    subprocess.run(["git", "add", "-A"], cwd=ws, check=True)
    staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=ws, capture_output=True, text=True).stdout
    assert swarm.PRIVATE not in staged and ".swarm_platform.json" not in staged


def test_a_halt_switch_that_raises_stops_the_verifier(tmp_path, monkeypatch):
    ws_ = tmp_path / "data" / "workspaces" / "t" / "s"
    ws_.mkdir(parents=True)
    _slow_verifier(monkeypatch)
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=ws_, python=sys.executable, brand="S", emit=lambda *a: None)

    def broken():
        raise RuntimeError("database locked")
    t0 = time.time()
    r = ClaudeBackend("claude")._swarm_rh(ctx, "swarm", "finish", "n1", "x", halt=broken)
    assert time.time() - t0 < 15 and r.returncode == 130


# Gate round 2: interrupted attempts, live setup halt, and malformed setup output.
def test_cancelled_attempt_keeps_final_spend_and_resume_cannot_reuse_it(ws):
    init(ws, "--agents", "2", "--rounds", "100")
    cancel = threading.Event()
    spend = {"usd": 0.0}

    def call(*args):
        return subprocess.run([sys.executable, "-m", "rh.cli", *args], cwd=ws, capture_output=True, text=True,
                              env={**os.environ, "RH_PROJECT": str(ws)})

    def propose(job):
        spend["usd"] = 3.0
        # The orchestrator checkpoints while the model is still running.
        deadline = time.monotonic() + 3
        while swarm_view.read_ledger(ProjectPaths(ws)).get("usd", 0) < 3 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert swarm_view.read_ledger(ProjectPaths(ws))["usd"] == 3.0
        cancel.set()
        time.sleep(0.1)
        spend["usd"] = 4.0       # final usage arrives while the executor joins this worker
        raise backends.Cancelled("lost lease")

    with pytest.raises(backends.Cancelled):
        swarm_view.Orchestrator(ws, propose, lambda *a: None, cancel, call=call, parallel=1, poll_s=0.02,
                                spent=lambda: spend["usd"], max_usd=5, max_rounds=10).run()
    led = swarm_view.read_ledger(ProjectPaths(ws))
    assert led["usd"] == 4.0 and led["given"] == 1
    st, events = _orchestrate(ws, spent=lambda: 2.0, max_usd=5, max_rounds=10)
    assert swarm_view.read_ledger(ProjectPaths(ws))["given"] == 1
    assert any("spend cap reached" in msg for kind, msg in events if kind == "log")


@pytest.mark.parametrize("mode", ["halt", "broken_switch", "cancel", "malformed"])
def test_setup_halt_and_bad_output_leave_a_usable_single_study(ws, monkeypatch, mode):
    switch = threading.Event()
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=ws, python=sys.executable,
                     brand="S", emit=lambda *a: None, swarm=True)

    def halt():
        if switch.is_set() and mode == "broken_switch":
            raise OSError("switch unavailable")
        return switch.is_set()
    ctx.swarm_halt = halt
    calls = []

    def tier(self, sub, prompt, round_dir=None):
        calls.append(prompt(sub))
        if len(calls) == 1:
            (ws / "results" / "swarm.json").write_text("{broken")
            sub.usage = {"cpu_seconds": 1.25, "model_usd": 0.5}
            if mode == "malformed":
                return {}
            (ctx.cancel if mode == "cancel" else switch).set()
            assert sub.cancel.wait(3), "setup was not stopped"
            raise backends.Cancelled("setup stopped")
        assert not sub.cancel.is_set()
        assert swarm.check_problems(ProjectPaths(ws)) == []
        assert not (ws / "results" / "swarm.json").exists()
        sub.usage = {"cpu_seconds": 0.75}
        return {"summary": "single study completed"}

    def call(self, context, *args, **kw):
        return subprocess.run([sys.executable, "-m", "rh.cli", *args], cwd=ws, capture_output=True, text=True,
                              env={**os.environ, "RH_PROJECT": str(ws)})
    monkeypatch.setattr(ClaudeBackend, "_on_a_tier", tier)
    monkeypatch.setattr(ClaudeBackend, "_swarm_rh", call)
    if mode == "cancel":
        with pytest.raises(backends.Cancelled):
            ClaudeBackend("claude")._swarm_study(ctx)
        assert len(calls) == 1 and ctx.usage["cpu_seconds"] == 1.25
        assert ctx.usage["model_usd"] == 0.5
    else:
        assert ClaudeBackend("claude")._swarm_study(ctx)["summary"] == "single study completed"
        assert len(calls) == 2 and ctx.usage["cpu_seconds"] == 2.0
        assert not ctx.cancel.is_set()


@pytest.mark.parametrize("raw", ['[1]', '[]', '"broken"', '1', 'null', 'false'])
@pytest.mark.parametrize("resume", [False, True])
def test_nonobject_state_is_discarded_during_setup_and_resume(ws, monkeypatch, raw, resume):
    pp = ProjectPaths(ws)
    state = swarm.state_path(pp)
    if resume:
        state.write_text(raw)
    calls = []
    backend = ClaudeBackend("unused")
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=ws, python=sys.executable,
                     brand="S", emit=lambda *a: None, swarm=True, resume=resume)

    def tier(sub, prompt, round_dir=None):
        calls.append(prompt(sub))
        if not resume and len(calls) == 1:
            state.write_text(raw)
            return {}
        assert not state.exists()
        assert swarm.check_problems(pp) == []
        return {"summary": "fallback completed"}
    monkeypatch.setattr(backend, "_on_a_tier", tier)
    assert backend._swarm_study(ctx)["summary"] == "fallback completed"
    assert len(calls) == (1 if resume else 2)
    assert (pp.results / "swarm_discarded.json").exists()


def test_real_setup_process_error_falls_back_once_and_resume_stays_single(ws, monkeypatch):
    backend = ClaudeBackend("unused")
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=ws, python=sys.executable,
                     brand="S", emit=lambda *a: None, swarm=True)
    calls = []
    monkeypatch.setattr(backend, "run_command", lambda *a, **k: [sys.executable, "-c", "raise SystemExit(7)"])
    monkeypatch.setattr(backends, "_claude_env", lambda extra=None, **k: {**os.environ, **(extra or {})})

    def tier(sub, prompt, round_dir=None):
        text = prompt(sub)
        calls.append(text)
        if len(calls) == 1:
            return backend._agent(sub, text, backends.fallback.SUBSCRIPTION)
        assert "Set the study up for the research swarm" not in text
        return {"summary": "fallback completed"}
    monkeypatch.setattr(backend, "_on_a_tier", tier)
    assert backend._swarm_study(ctx)["summary"] == "fallback completed"
    assert len(calls) == 2
    record = json.loads((ws / "results" / "swarm_discarded.json").read_text())
    assert "code 7" in record["discarded"]["why"]
    assert backend._swarm_study(ctx)["summary"] == "fallback completed"
    assert len(calls) == 3 and "rh swarm init" not in calls[-1]


def test_model_unavailability_during_setup_still_waits(ws, monkeypatch):
    backend = ClaudeBackend("unused")
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=ws, python=sys.executable,
                     brand="S", emit=lambda *a: None, swarm=True)
    def unavailable(*a, **k):
        raise backends.ModelUnavailable("model login unavailable")
    monkeypatch.setattr(backend, "_on_a_tier", unavailable)
    with pytest.raises(backends.ModelUnavailable):
        backend._swarm_study(ctx)
    assert not (ws / "results" / "swarm_discarded.json").exists()
