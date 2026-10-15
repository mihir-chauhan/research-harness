"""The line for the machine's places (rhweb/queue.py) and the kernel limits of one run (rhweb/agent/limits.py)."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import confirmed, sign_in, wait_for
from test_redteam2 import github_users, ledger_rows, site, to_approval  # noqa: F401  (fixtures)

from rhweb.agent import limits
from rhweb.queue import QueueFull, RunQueue


# ---------------------------------------------------------------------- the order
def test_places_go_to_the_account_with_fewest_runs_going_then_to_the_longest_wait():
    q = RunQueue(capacity=1, order="fair")
    q.acquire()                                 # the machine is busy
    for i, (pid, user) in enumerate([("a1", 1), ("a2", 1), ("a3", 1), ("b1", 2), ("c1", 3)]):
        q.enter(pid, user, queued_at=100 + i)
    # one account queued three before the others queued one each: it gets one turn, then they get theirs
    assert [q.position(p) for p in ("a1", "b1", "c1", "a2", "a3")] == [1, 2, 3, 4, 5]
    assert q.snapshot() == {"running": 0, "waiting": 5, "capacity": 1}
    order = []
    q.release()
    for _ in range(5):
        (now,) = q.running                      # exactly one holds the place
        order.append(now)
        q.leave(now, None)
    assert order == ["a1", "b1", "c1", "a2", "a3"] and q.snapshot()["waiting"] == 0


def test_an_account_with_a_run_going_waits_behind_accounts_with_none():
    q = RunQueue(capacity=2, order="fair")
    q.enter("a1", 1, 1)
    q.enter("a2", 1, 2)                         # both places are a's
    q.enter("a3", 1, 3)
    q.enter("b1", 2, 4)
    assert q.position("b1") == 1 and q.position("a3") == 2      # b has nothing going: first, though it came later
    q.leave("a1", None)
    assert set(q.running) == {"a2", "b1"} and q.position("a3") == 1 and q.position("b1") is None


def test_a_cap_per_account_leaves_places_for_others():
    q = RunQueue(capacity=3, per_user=1)
    for i in range(3):
        q.enter(f"a{i}", 1, i)
    assert set(q.running) == {"a0"} and q.snapshot()["waiting"] == 2     # two places stay free rather than go to one account
    q.enter("b0", 2, 9)
    assert set(q.running) == {"a0", "b0"}
    q.leave("a0", None)
    assert set(q.running) == {"a1", "b0"}


def test_a_full_line_refuses_and_a_run_enters_once():
    q = RunQueue(capacity=1, max_waiting=2)
    q.enter("r", 1)
    q.enter("w1", 1)
    q.check_room()
    q.enter("w2", 2)
    q.enter("w2", 2)                            # twice: still one entry
    assert q.snapshot() == {"running": 1, "waiting": 2, "capacity": 1}
    with pytest.raises(QueueFull) as e:
        q.check_room()
    assert "2 runs are waiting" in str(e.value)


def test_waiting_ends_with_a_place_a_cancel_or_the_wait_limit():
    q = RunQueue(capacity=1)
    q.enter("r", 1)
    assert q.wait_turn("r", None, threading.Event()) == "run"
    # cancelled while waiting: out of the line, holding nothing
    q.enter("c", 2)
    gone = threading.Event()
    gone.set()
    assert q.wait_turn("c", None, gone) == "cancelled" and q.snapshot()["waiting"] == 0
    # taken out of the line (a person pressed Stop) while its thread waits: the thread is told, it does not wait forever
    q.enter("s", 2)
    stop, got = threading.Event(), []
    t = threading.Thread(target=lambda: got.append(q.wait_turn("s", None, stop)))
    t.start()
    assert q.withdraw("s") and not q.withdraw("s") and not q.withdraw("r")      # only a waiting run; the running one keeps its place
    assert set(q.running) == {"r"}
    stop.set()
    t.join(5)
    assert got == ["cancelled"]
    # taken out of the line with its switch never set: the waiting thread still learns of it at its next look
    q.enter("w", 2)
    got = []
    t = threading.Thread(target=lambda: got.append(q.wait_turn("w", None, threading.Event())))
    t.start()
    time.sleep(0.05)
    assert q.withdraw("w")
    t.join(5)
    assert got == ["cancelled"] and not t.is_alive()
    # the wait limit
    q.enter("t", 3)
    q.waiting["t"].entered -= 100
    assert q.wait_turn("t", None, threading.Event(), timeout_s=50) == "timeout" and q.snapshot()["waiting"] == 0
    # and the place, when it comes free, goes to who is left
    q.enter("n", 4)
    q.leave("r", None)
    assert q.wait_turn("n", None, threading.Event(), timeout_s=50) == "run"


def test_an_earlier_attempts_thread_cannot_touch_the_next_attempts_entry():
    """A study stopped and started again while the first attempt's thread is still unwinding: that thread neither
    takes the new attempt out of the line nor gives back its place."""
    # --- stopped while waiting, started again, still waiting
    q = RunQueue(capacity=1)
    q.acquire()
    old, new = threading.Event(), threading.Event()
    q.enter("p", 1, 1, old)
    got = []
    t = threading.Thread(target=lambda: got.append(q.wait_turn("p", old, old)))
    t.start()
    old.set()                                   # Stop ...
    assert q.withdraw("p")
    q.enter("p", 1, 2, new, new_attempt=True)   # ... and Start, before the old thread has looked again
    t.join(5)
    assert got == ["cancelled"] and q.position("p") == 1        # the new attempt is still in the line
    q.leave("p", old)                           # whatever the old thread does on its way out
    assert q.position("p") == 1
    q.release()
    assert q.wait_turn("p", new, new) == "run" and len(q.running) == 1
    q.leave("p", old)
    assert len(q.running) == 1                  # the place is the new attempt's until *it* leaves
    q.leave("p", new)
    assert q.snapshot() == {"running": 0, "waiting": 0, "capacity": 1}

    # --- the new attempt is granted at once: the old thread does not come out believing the place is its own
    q = RunQueue(capacity=1)
    q.acquire()
    old, new = threading.Event(), threading.Event()
    q.enter("p", 1, 1, old)
    old.set()
    q.withdraw("p")
    q.release()
    q.enter("p", 1, 2, new, new_attempt=True)
    assert q.wait_turn("p", old, old) == "cancelled" and q.wait_turn("p", new, new) == "run"
    q.enter("other", 2, 3, "o")
    q.leave("p", old)
    assert set(q.running) == {"p"} and q.position("other") == 1         # never two at once on one place

    # --- started again while the earlier attempt still holds its place (it is being wound up): the new one waits for it
    q = RunQueue(capacity=2)
    first, second = threading.Event(), threading.Event()
    q.enter("p", 1, 1, first)
    assert q.wait_turn("p", first, first) == "run"
    q.enter("p", 1, 2, second, new_attempt=True)
    assert q.position("p") == 1 and len(q.running) == 1         # a free place, but not two attempts of one study at once
    stop = threading.Event()
    stop.set()
    assert q.wait_turn("p", first, stop) == "run"               # the first attempt is told the truth about itself
    q.leave("p", first)
    assert q.wait_turn("p", second, second) == "run" and len(q.running) == 1
    # a thread that is not the attempt in the line or on the place gets nothing
    assert q.wait_turn("p", object(), threading.Event()) == "cancelled"
    q.enter("p", 1, 9, object())                # and entering for it changes nothing
    assert q.snapshot() == {"running": 1, "waiting": 0, "capacity": 2}


def test_after_a_restart_places_are_handed_out_by_turn_not_by_who_is_read_first():
    q = RunQueue(capacity=2, order="fair")
    with q.refilling():
        for i, (pid, user) in enumerate([("a1", 1), ("a2", 1), ("a3", 1), ("b1", 2)]):
            q.enter(pid, user, i, pid)
        assert not q.running and q.snapshot()["waiting"] == 4
    assert set(q.running) == {"a1", "b1"}


def test_fifty_at_once_and_never_more():
    q = RunQueue(capacity=50)
    lock, state, done = threading.Lock(), {"now": 0, "peak": 0}, []

    def run(pid):
        assert q.wait_turn(pid, None, threading.Event()) == "run"
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.02)
        with lock:
            state["now"] -= 1
            done.append(pid)
        q.leave(pid, None)

    threads = []
    for i in range(180):
        q.enter(f"p{i}", i % 30, i)
        threads.append(threading.Thread(target=run, args=(f"p{i}",)))
    assert q.snapshot() == {"running": 50, "waiting": 130, "capacity": 50}
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(done) == 180 and state["peak"] == 50 and q.snapshot() == {"running": 0, "waiting": 0, "capacity": 50}


# ---------------------------------------------------------------------- through the site
class Gate:
    """A backend run that holds its place until told to finish."""

    def __init__(self):
        self.started, self.go = [], threading.Event()

    def __call__(self, ctx):
        from rhweb.agent.backends import Cancelled
        self.started.append(ctx.project_id)
        while not self.go.is_set():
            if ctx.cancel.is_set():
                raise Cancelled("cancelled")
            time.sleep(0.02)
        raise Cancelled("cancelled")            # the test only needs the place to be given back


def until(cond, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_the_study_page_is_told_its_number_in_line_and_moves_up(client, monkeypatch):
    sign_in(client)
    runner, db = client.app_ref.state.runner, client.app_ref.state.db
    gate = Gate()
    monkeypatch.setattr(runner.backend, "run", gate)
    pids = [to_approval(client) for _ in range(3)]
    for pid in pids:
        assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    assert until(lambda: gate.started == [pids[0]])            # one place (RH_MAX_JOBS=1): the first runs
    s1, s2, s3 = (client.get(f"/api/projects/{p}").json() for p in pids)
    assert s1["status"] == "running" and "queue" not in s1
    assert s2["status"] == "queued" and s2["queue"] == {"position": 1, "ahead": 0, "running": 1, "waiting": 2, "capacity": 1}
    assert s3["queue"]["position"] == 2
    assert db.project(pids[1])["queued_at"] <= db.project(pids[2])["queued_at"]
    # the one ahead is stopped while it waits: the one behind moves up, and nothing is charged for the wait
    assert client.post(f"/api/projects/{pids[1]}/cancel", json={}).status_code == 200
    assert client.get(f"/api/projects/{pids[2]}").json()["queue"]["position"] == 1
    assert ledger_rows(db, pids[1]) == [("hold", -db.project(pids[1])["est_credits"]), ("release", db.project(pids[1])["est_credits"])]
    # the running one ends: the place goes to the next in line
    client.post(f"/api/projects/{pids[0]}/cancel", json={})
    assert until(lambda: gate.started == [pids[0], pids[2]])
    gate.go.set()
    assert runner.wait_idle(60) and runner.queue.snapshot() == {"running": 0, "waiting": 0, "capacity": 1}


def test_stop_then_start_of_a_queued_run_keeps_it_in_line_and_the_machine_within_its_places(client, monkeypatch):
    """The first attempt's thread is still asleep in the line when the study is started again."""
    sign_in(client)
    runner, db, ledger = client.app_ref.state.runner, client.app_ref.state.db, client.app_ref.state.ledger
    gate = Gate()
    monkeypatch.setattr(runner.backend, "run", gate)
    pid, other = to_approval(client), to_approval(client)
    uid, est = db.project(pid)["user_id"], db.project(pid)["est_credits"]
    before = ledger.balance(uid)
    runner.slots.acquire()                      # the machine is busy
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    assert client.post(f"/api/projects/{pid}/cancel", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200       # at once: within the old thread's 0.2 s nap
    assert client.post(f"/api/projects/{other}/start", json=confirmed(client, other)).status_code == 200
    time.sleep(0.6)                             # the first attempt's thread has woken and gone
    assert client.get(f"/api/projects/{pid}").json()["queue"]["position"] == 1          # still in the line, with a number
    assert db.project(pid)["status"] == "queued" and ledger.balance(uid) == before - est - db.project(other)["est_credits"]
    runner.slots.release()
    assert until(lambda: gate.started == [pid])
    time.sleep(0.5)
    assert len(runner.queue.running) == 1 and client.get(f"/api/projects/{other}").json()["queue"]["position"] == 1    # one place, one run
    for p in (pid, other):
        runner.cancel(p)
    gate.go.set()
    assert runner.wait_idle(60) and runner.queue.snapshot() == {"running": 0, "waiting": 0, "capacity": 1}


def test_a_run_stopped_between_getting_its_place_and_starting_gives_the_place_back(client, monkeypatch):
    """The machine is free, so the start is given a place at once; Stop arrives before the run's thread has looked."""
    sign_in(client)
    runner, db, ledger = client.app_ref.state.runner, client.app_ref.state.db, client.app_ref.state.ledger
    gate = Gate()
    monkeypatch.setattr(runner.backend, "run", gate)
    pid, other = to_approval(client), to_approval(client)
    before = ledger.balance(db.project(pid)["user_id"])
    for stopped_first in (True, False):
        with runner.lock:
            runner.ledger.hold(db.project(pid)["user_id"], pid, int(db.project(pid)["est_credits"]))
            cancel = runner._enqueue(pid, db.project(pid)["user_id"], phase="repo", error=None)
        assert runner.queue.snapshot()["running"] == 1 and db.project(pid)["status"] == "queued"     # the place is its own already
        if stopped_first:
            runner.cancel(pid)                  # Stop: the row says cancelled, the entry is not waiting, so nothing is withdrawn
            runner._run(pid, cancel)            # the thread, late
        else:
            db.update_project(pid, status="cancelled")      # the same, seen from a thread whose switch was never set
            runner.ledger.settle(db.project(pid)["user_id"], pid, 0)
            runner._run(pid, cancel)
        assert runner.queue.snapshot() == {"running": 0, "waiting": 0, "capacity": 1} and gate.started == []
        assert ledger.balance(db.project(pid)["user_id"]) == before
    # the place is usable, and the study can be started again
    assert client.post(f"/api/projects/{other}/start", json=confirmed(client, other)).status_code == 200
    assert until(lambda: gate.started == [other])
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    assert client.get(f"/api/projects/{pid}").json()["queue"]["position"] == 1
    for p in (pid, other):
        runner.cancel(p)
    gate.go.set()
    assert runner.wait_idle(60) and runner.queue.snapshot() == {"running": 0, "waiting": 0, "capacity": 1}


def test_an_error_while_joining_the_line_leaves_nothing_behind(client, monkeypatch):
    sign_in(client)
    runner, db = client.app_ref.state.runner, client.app_ref.state.db
    pid = to_approval(client)
    with runner.lock:
        cancel = runner._enqueue(pid, db.project(pid)["user_id"], phase="repo", error=None)
    assert runner.queue.snapshot()["running"] == 1
    monkeypatch.setattr(runner.queue, "wait_turn", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        runner._take_place(pid, cancel)
    assert runner.queue.snapshot() == {"running": 0, "waiting": 0, "capacity": 1}


def test_several_run_at_once_up_to_the_cap_and_accounts_take_turns(site, github_users, monkeypatch):
    c = site(max_concurrent_jobs=2, queue_order="fair", max_active_studies=0, daily_studies=0, daily_starts=0, signup_credits=5000)
    runner = c.app_ref.state.runner
    gate = Gate()
    monkeypatch.setattr(runner.backend, "run", gate)
    github_users(c, "alice")
    alice = [to_approval(c) for _ in range(4)]
    for pid in alice:
        assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 200
    assert until(lambda: sorted(gate.started) == sorted(alice[:2]))      # two places, both taken
    github_users(c, "bob")
    bob = to_approval(c)
    assert c.post(f"/api/projects/{bob}/start", json=confirmed(c, bob)).status_code == 200
    assert c.get(f"/api/projects/{bob}").json()["queue"] == {"position": 1, "ahead": 0, "running": 2, "waiting": 3, "capacity": 2}   # ahead of alice's third and fourth
    runner.cancel(alice[0])
    assert until(lambda: bob in gate.started) and len(runner.queue.running) == 2
    gate.go.set()
    for pid in alice[2:]:
        runner.cancel(pid)
    assert runner.wait_idle(60)


def test_a_full_queue_refuses_the_start_and_takes_nothing(site, github_users):
    c = site(max_queue=1, max_active_studies=0, daily_studies=0, daily_starts=2)
    github_users(c, "alice")
    runner, db, ledger = c.app_ref.state.runner, c.app_ref.state.db, c.app_ref.state.ledger
    first, second = to_approval(c), to_approval(c)
    uid = db.project(first)["user_id"]
    runner.slots.acquire()                      # the machine is busy
    try:
        assert c.post(f"/api/projects/{first}/start", json=confirmed(c, first)).status_code == 200
        before = ledger.balance(uid)
        r = c.post(f"/api/projects/{second}/start", json=confirmed(c, second))
        assert r.status_code == 503 and "queue is full" in r.json()["error"]
        assert db.project(second)["status"] == "awaiting_approval" and ledger.balance(uid) == before      # no hold
        c.post(f"/api/projects/{first}/cancel", json={})
        assert c.post(f"/api/projects/{second}/start", json=confirmed(c, second)).status_code == 200      # the refused start did not use up the day's starts
        c.post(f"/api/projects/{second}/cancel", json={})
    finally:
        runner.slots.release()
    assert runner.wait_idle(60)


def test_a_run_that_waits_too_long_fails_uncharged(site, github_users):
    c = site(queue_timeout_s=1, max_active_studies=0)
    github_users(c, "alice")
    runner, db, ledger = c.app_ref.state.runner, c.app_ref.state.db, c.app_ref.state.ledger
    pid = to_approval(c)
    before = ledger.balance(db.project(pid)["user_id"])
    runner.slots.acquire()
    try:
        assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 200
        state = wait_for(c, pid, {"failed"}, timeout=30)
    finally:
        runner.slots.release()
    assert "waited" in state["error"] and "Nothing was charged" in state["error"]
    assert runner.wait_idle(30) and ledger.balance(db.project(pid)["user_id"]) == before
    assert runner.queue.snapshot()["waiting"] == 0 and pid not in runner.cancels


def test_after_a_restart_the_line_is_in_the_same_order(make_client, monkeypatch):
    c = make_client()
    sign_in(c)
    runner, db = c.app_ref.state.runner, c.app_ref.state.db
    pids = [to_approval(c) for _ in range(3)]
    runner.slots.acquire()
    for pid in pids:
        assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 200
    runner.shutdown(timeout=10)                 # the server stops: the three stay queued in the database
    assert [db.project(p)["status"] for p in pids] == ["queued"] * 3
    c2 = make_client()                          # the next server on the same data
    r2 = c2.app_ref.state.runner
    gate = Gate()
    monkeypatch.setattr(r2.backend, "run", gate)
    r2.slots.acquire()
    assert r2.resume_interrupted() == 3
    assert [r2.queue.position(p) for p in pids] == [1, 2, 3]
    r2.slots.release()
    assert until(lambda: gate.started == [pids[0]])
    for pid in pids:
        r2.cancel(pid)
    assert r2.wait_idle(60)


# ---------------------------------------------------------------------- kernel limits of one run
def fake_cgroup(tmp_path, controllers="cpu memory pids io"):
    root = tmp_path / "cg"
    root.mkdir()
    (root / "cgroup.controllers").write_text(controllers + "\n")
    (root / "cgroup.subtree_control").write_text("")
    return root


def limit_settings(root, mode="auto", **more):
    return SimpleNamespace(cgroup_root=str(root) if root else "", run_limits=mode, run_cpus=1.5, run_memory_mb=2048, run_pids=256, **more)


def test_a_run_gets_its_own_group_with_the_configured_limits(tmp_path):
    root = fake_cgroup(tmp_path)
    s = limit_settings(root)
    assert limits.active(s) and "1.5 CPU, 2048 MB" in limits.describe(s)
    cage = limits.open_cage(s, "abc123/../x")
    assert cage.path.parent == root and cage.path.name == "run-abc123_.._x"       # one directory under the root, whatever the name
    assert (root / "cgroup.subtree_control").read_text() == "+cpu +memory +pids"
    assert (cage.path / "cpu.max").read_text() == "150000 100000"
    assert (cage.path / "memory.max").read_text() == str(2048 * 2**20)
    assert (cage.path / "pids.max").read_text() == "256"
    # the run's first process writes itself into the group before it becomes the command
    out = subprocess.run(cage.wrap([sys.executable, "-c", "import os; print(os.getpid())"]), capture_output=True, text=True, timeout=30)
    assert out.returncode == 0 and (cage.path / "cgroup.procs").read_text().strip() == out.stdout.strip()
    # a group that cannot be entered: the command does not run at all
    (cage.path / "cgroup.procs").unlink()
    (cage.path / "cgroup.procs").mkdir()
    marker = tmp_path / "ran"
    r = subprocess.run(cage.wrap([sys.executable, "-c", f"open({str(marker)!r}, 'w')"]), capture_output=True, text=True, timeout=30)
    assert r.returncode != 0 and not marker.exists()


def test_without_a_group_runs_go_unlimited_unless_limits_are_required(tmp_path):
    assert limits.open_cage(limit_settings(None), "x") is None and "not applied" in limits.describe(limit_settings(None))
    assert limits.open_cage(limit_settings(fake_cgroup(tmp_path), "off"), "x") is None
    lacking = tmp_path / "other"
    lacking.mkdir()
    (lacking / "cgroup.controllers").write_text("cpu io\n")
    assert "memory, pids" in limits.problem(limit_settings(lacking))
    assert limits.open_cage(limit_settings(lacking), "x") is None
    for root in (None, lacking, tmp_path / "missing"):
        with pytest.raises(limits.LimitsUnavailable):
            limits.open_cage(limit_settings(root, "require"), "x")
    assert "runs are refused" in limits.describe(limit_settings(None, "require"))


def test_a_mistyped_limits_mode_is_refused_not_read_as_auto(tmp_path):
    from rhweb.config import load_settings
    with pytest.raises(ValueError, match="RH_RUN_LIMITS"):
        load_settings({"RH_DATA_DIR": str(tmp_path / "d"), "RH_RUN_LIMITS": "required"})
    assert load_settings({"RH_DATA_DIR": str(tmp_path / "d"), "RH_RUN_LIMITS": " Require "}).run_limits == "require"
    assert limits.mode(SimpleNamespace(run_limits="required")) == "require"          # and a settings object built by hand fails closed


def test_required_limits_that_cannot_be_applied_refuse_the_agent_run(tmp_path, monkeypatch):
    from rhweb.agent.backends import AgentError, ClaudeBackend, RunContext
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")       # (Linux: the other refusal, of a host without a process guard, is not the one under test)
    backend = ClaudeBackend(bin_path="/bin/echo")
    backend.settings = limit_settings(None, "require")
    ws = tmp_path / "data" / "workspaces" / "u" / "study"
    ws.mkdir(parents=True)
    ctx = RunContext(project_id="p1", seed="s", brief={}, workspace=ws, python=sys.executable, brand="x", emit=lambda *a: None,
                     transcript=tmp_path / "logs" / "p1.agent.jsonl")
    with pytest.raises(AgentError, match="per-run limits are required"):
        backend._agent(ctx, "prompt")


@pytest.mark.skipif(not (sys.platform == "linux" and os.environ.get("RH_TEST_CGROUP")), reason="needs a real cgroup v2 directory in RH_TEST_CGROUP")
def test_the_kernel_enforces_memory_cpu_and_process_limits():
    """Run in a Linux container with a writable cgroup directory: the limits are the kernel's, not ours."""
    s = SimpleNamespace(cgroup_root=os.environ["RH_TEST_CGROUP"], run_limits="require", run_cpus=0.5, run_memory_mb=64, run_pids=20)
    assert limits.problem(s) == ""
    # memory: a process that takes 300 MB is stopped by the kernel; one beside it in another group is not
    cage, other = limits.open_cage(s, "hog"), limits.open_cage(s, "neighbour")
    quiet = subprocess.Popen(other.wrap([sys.executable, "-c", "import time; time.sleep(30)"]))
    hog = subprocess.run(cage.wrap([sys.executable, "-c", "x = bytearray(300 * 2**20); print('survived')"]), capture_output=True, text=True, timeout=60)
    assert hog.returncode == -9 and "survived" not in hog.stdout
    assert quiet.poll() is None
    used = cage.close()
    assert used["oom_kills"] >= 1 and not cage.path.exists()
    # closing a group kills what is still in it
    assert other.close().get("oom_kills", 0) == 0 and quiet.wait(10) == -9 and not other.path.exists()
    # cpu: two busy seconds of wall time cost about one second of CPU at half a core
    cage = limits.open_cage(s, "spin")
    t0 = time.time()
    subprocess.run(cage.wrap([sys.executable, "-c", "import time\nt = time.time()\nwhile time.time() - t < 2: pass"]), timeout=60)
    wall, used = time.time() - t0, cage.close()
    assert 0.5 <= used["cpu_seconds"] <= 0.7 * wall + 0.3, (used, wall)
    # processes: a fork bomb stops at the cap
    cage = limits.open_cage(s, "forks")
    r = subprocess.run(cage.wrap(["/bin/sh", "-c", "for i in $(seq 1 60); do sleep 5 & done; wait"]), capture_output=True, text=True, timeout=60)
    assert int((cage.path / "pids.peak").read_text()) <= 20 if (cage.path / "pids.peak").exists() else "fork" in r.stderr.lower()
    cage.close()
    assert not cage.path.exists()
