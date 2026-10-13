"""A study that joins the line when its answers arrive (RH_AUTO_START), first come first served, and what a
restart does to the questions and the brief (rhweb/pipeline.py, docs/QUEUE.md)."""
from __future__ import annotations

import threading
import time

from conftest import needs_tex, sign_in, wait_for
from test_redteam2 import github_users, site  # noqa: F401  (fixtures)

SEED = "Does weight decay change the double descent curve of random feature regression on synthetic data?"


class Gate:
    """Stands in for the agent: records who started, and holds them until `go`."""

    def __init__(self):
        self.started, self.go = [], threading.Event()

    def __call__(self, ctx):
        self.started.append(ctx.project_id)
        while not self.go.wait(0.05):
            if ctx.cancel.is_set():
                from rhweb.agent.backends import Cancelled
                raise Cancelled("cancelled")
        from rhweb.agent.backends import AgentError
        raise AgentError("the gate lets nobody through")


def until(cond, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def answer(c, seed=SEED):
    pid = c.post("/api/projects", json={"seed": seed}).json()["id"]
    s = wait_for(c, pid, {"awaiting_answers"})
    r = c.post(f"/api/projects/{pid}/answers", json={"answers": {q["id"]: q["options"][0] for q in s["questions"]["questions"]}})
    return pid, r


@needs_tex
def test_answers_put_the_study_in_line_and_it_runs_to_the_end_with_nobody_watching(make_client):
    c = make_client(auto_start=True)
    sign_in(c)
    box = []
    c.app_ref.state.runner.mailer = type("M", (), {"enabled": True, "send": lambda self, *a, **k: box.append(a) or True})()
    c.app_ref.state.settings.quota_exempt, c.app_ref.state.settings.mail_notify = {"tester"}, "owner@example.org"
    pid, r = answer(c)
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["queued"] is True
    # nothing else is asked of the person: no approval, no Start
    done = wait_for(c, pid, {"done", "failed"})
    assert done["status"] == "done", done.get("error")
    p = c.app_ref.state.db.project(pid)
    assert p["brief"] and p["title"] and p["queued_at"] and p["started_at"] >= p["queued_at"] and p["charged_credits"] > 0
    assert isinstance(p["checks"]["usage"]["seconds"], int)
    kinds = [e["message"] for e in c.app_ref.state.db.events(pid)]
    assert any(m.startswith("Answers received") for m in kinds) and any("Writing the research brief" in m for m in kinds)
    mine = c.get(f"/api/queue/{pid}").json()
    assert mine["status"] == "done" and mine["started_at"] and "position" not in mine
    assert until(lambda: len(box) == 1) and box[0][0] == "owner@example.org" and "finished" in box[0][1]      # one mail, at the end


def test_the_line_is_first_come_first_served_across_accounts(site, github_users, monkeypatch):
    c = site(auto_start=True, max_concurrent_jobs=1, max_active_studies=0, daily_studies=0, daily_starts=0, signup_credits=5000)
    runner = c.app_ref.state.runner
    gate = Gate()
    monkeypatch.setattr(runner.backend, "run", gate)
    order = []
    github_users(c, "alice")
    for _ in range(3):
        order.append(answer(c)[0])
    github_users(c, "bob")
    order.append(answer(c)[0])
    github_users(c, "alice")
    order.append(answer(c)[0])
    assert until(lambda: len(gate.started) == 1)
    q = c.get("/api/queue").json()
    assert {k: q[k] for k in ("running", "waiting", "capacity", "order", "store")} == {"running": 1, "waiting": 4, "capacity": 1, "order": "fifo", "store": "memory"}
    assert c.get(f"/api/queue/{order[4]}").json()["position"] == 4 and c.get(f"/api/queue/{order[4]}").json()["ahead"] == 3
    github_users(c, "bob")
    mine = c.get(f"/api/queue/{order[3]}").json()
    assert mine["status"] == "queued" and mine["position"] == 3            # behind alice's second and third: nobody is moved ahead
    assert c.get(f"/api/queue/{order[0]}").status_code == 404              # another account's study
    gate.go.set()
    assert until(lambda: gate.started == order, 60), (gate.started, order)
    assert runner.wait_idle(60)
    db = c.app_ref.state.db
    starts = [db.project(p)["started_at"] for p in order]
    assert starts == sorted(starts)


def test_an_account_that_cannot_pay_or_a_full_line_is_told_at_once_and_nothing_is_stored(site, github_users, monkeypatch):
    c = site(auto_start=True, signup_credits=1, max_active_studies=0, daily_studies=0, daily_starts=0)
    github_users(c, "carol")
    pid, r = answer(c)
    assert r.status_code == 402 and "credits" in r.json()["error"]
    p = c.app_ref.state.db.project(pid)
    assert p["status"] == "awaiting_answers" and not p["answers"] and p["queued_at"] is None
    c2 = site(auto_start=True, max_queue=1, max_concurrent_jobs=1, signup_credits=5000, max_active_studies=0, daily_studies=0, daily_starts=0)
    runner = c2.app_ref.state.runner
    gate = Gate()
    monkeypatch.setattr(runner.backend, "run", gate)
    github_users(c2, "dave")
    first, _ = answer(c2)
    assert until(lambda: gate.started == [first])
    second, r2 = answer(c2)
    assert r2.status_code == 200
    third, r3 = answer(c2)
    assert r3.status_code == 503 and "full" in r3.json()["error"]
    assert c2.app_ref.state.db.project(third)["status"] == "awaiting_answers"
    gate.go.set()
    assert runner.wait_idle(60)


def test_a_study_stopped_while_it_waits_leaves_the_line_uncharged(site, github_users, monkeypatch):
    c = site(auto_start=True, max_concurrent_jobs=1, signup_credits=5000, max_active_studies=0, daily_studies=0, daily_starts=0)
    runner, db = c.app_ref.state.runner, c.app_ref.state.db
    gate = Gate()
    monkeypatch.setattr(runner.backend, "run", gate)
    github_users(c, "erin")
    a, _ = answer(c)
    b, _ = answer(c)
    d, _ = answer(c)
    assert until(lambda: gate.started == [a])
    assert c.post(f"/api/projects/{b}/cancel", json={}).status_code == 200
    assert db.project(b)["status"] == "cancelled" and c.get(f"/api/queue/{d}").json()["position"] == 1
    assert db.all("SELECT * FROM ledger WHERE project_id=?", (b,)) == []          # it never got as far as an estimate
    gate.go.set()
    assert until(lambda: gate.started == [a, d], 60) and runner.wait_idle(60)


def test_a_restart_makes_the_questions_again_and_keeps_the_line_in_order(make_client, monkeypatch):
    c = make_client(auto_start=True, max_concurrent_jobs=1)
    sign_in(c)
    runner, db = c.app_ref.state.runner, c.app_ref.state.db
    gate = Gate()
    monkeypatch.setattr(runner.backend, "run", gate)
    first, _ = answer(c)
    second, _ = answer(c)
    assert until(lambda: gate.started == [first])
    # an idea whose questions were being written when the server died
    slow = threading.Event()
    real = runner.backend.clarify
    monkeypatch.setattr(runner.backend, "clarify", lambda seed: (slow.wait(30), real(seed))[1])
    third = c.post("/api/projects", json={"seed": SEED}).json()["id"]
    assert db.project(third)["status"] == "clarifying"
    runner.shutdown(timeout=10)                 # the server stops: the agent is stopped, the line is kept
    assert db.project(first)["status"] == "queued" and db.project(second)["status"] == "queued" and db.project(third)["status"] == "clarifying"

    c2 = make_client(auto_start=True, max_concurrent_jobs=1)
    r2 = c2.app_ref.state.runner
    gate2 = Gate()
    monkeypatch.setattr(r2.backend, "run", gate2)
    with c2:                                    # the server starts: its start-up code puts everything back
        sign_in(c2)
        assert until(lambda: gate2.started == [first])                 # the run that was going goes first again
        assert c2.get(f"/api/queue/{second}").json()["position"] == 1
        assert wait_for(c2, third, {"awaiting_answers"})["questions"]["questions"]      # made again from the stored idea
        gate2.go.set()
        assert until(lambda: gate2.started == [first, second], 60)
        assert r2.wait_idle(60)
    slow.set()                                  # (the dead server's thread, let go)


def test_a_folder_whose_scaffold_was_cut_short_is_made_again_and_no_other_folder_is_ever_removed(tmp_path):
    import subprocess

    from rhweb.pipeline import _scaffold_mark, discard_half_made, fresh_scaffold
    half = tmp_path / "u" / "half"
    try:
        with fresh_scaffold(half):
            (half / "paper").mkdir(parents=True)
            (half / "state.json").write_text("{}")
            raise KeyboardInterrupt                   # the server is killed between two steps of the scaffold
    except KeyboardInterrupt:
        pass
    assert _scaffold_mark(half).is_file()
    assert discard_half_made(half) is True and not half.exists() and not _scaffold_mark(half).exists()
    # a scaffold that finished leaves no note, and the folder stays
    whole = tmp_path / "u" / "whole"
    with fresh_scaffold(whole):
        whole.mkdir(parents=True)
        (whole / "a.txt").write_text("x")
    assert not _scaffold_mark(whole).exists() and discard_half_made(whole) is False and (whole / "a.txt").exists()
    # without the note nothing is removed, whatever the folder looks like: no repository, an empty one, a broken one
    plain = tmp_path / "u" / "plain"
    (plain / "paper").mkdir(parents=True)
    empty_repo = tmp_path / "u" / "empty"
    empty_repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=empty_repo, check=True)
    broken = tmp_path / "u" / "broken"
    (broken / ".git").mkdir(parents=True)
    (broken / ".git" / "HEAD").write_text("not a ref")
    for d in (plain, empty_repo, broken):
        assert discard_half_made(d) is False and d.is_dir()
    assert discard_half_made(tmp_path / "u" / "nothing") is False
    # a note that is a link, or a folder that is one, removes nothing
    _scaffold_mark(plain).symlink_to(tmp_path / "u" / "whole" / "a.txt")
    assert discard_half_made(plain) is False and plain.is_dir()
