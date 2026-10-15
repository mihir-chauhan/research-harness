"""The site's half of the hand-over to an executor (rhweb/remote.py): the job table and folders in transit."""
import io
import json
import subprocess
import tarfile
import threading
import time
from types import SimpleNamespace

import pytest

from rhweb import remote
from rhweb.db import DB

TOKEN = "t" * 40


@pytest.fixture
def rem(tmp_path):
    return remote.Remote(DB(tmp_path / "platform.db"), SimpleNamespace(data_dir=tmp_path, remote_max_mb=64))


def git(ws, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=ws, capture_output=True, text=True, check=True).stdout


def make_ws(p):
    p.mkdir(parents=True)
    (p / "paper").mkdir()
    (p / "paper" / "main.tex").write_text("hello")
    (p / "data").mkdir()
    (p / "data" / "x.bin").write_bytes(b"\0" * 10)
    git(p, "init", "-q", "-b", "main")
    (p / ".gitignore").write_text("data/\n")
    git(p, "add", "-A")
    git(p, "commit", "-q", "-m", "one")
    return p


def test_the_token_is_compared_by_hash_and_short_or_missing_ones_never_pass():
    s = SimpleNamespace(executor_token=TOKEN, executor_token_sha256="")
    assert remote.token_ok(s, TOKEN) and not remote.token_ok(s, "x" * 40) and not remote.token_ok(s, "") and not remote.token_ok(s, "t" * 8)
    only_hash = SimpleNamespace(executor_token="", executor_token_sha256=remote.token_hash(TOKEN).upper())
    assert remote.token_ok(only_hash, TOKEN) and not remote.token_ok(only_hash, "u" * 40)
    assert not remote.token_ok(SimpleNamespace(executor_token="", executor_token_sha256=""), TOKEN)       # no executor configured


def test_a_folder_goes_out_and_comes_back_with_its_history_and_without_its_git_folder(tmp_path):
    ws = make_ws(tmp_path / "site" / "ws")
    out = remote.pack(tmp_path / "t" / "a.tar.gz", ws)
    with tarfile.open(out) as t:
        names = t.getnames()
    assert "tree/paper/main.tex" in names and "tree/data/x.bin" in names and "repo.bundle" in names
    assert not any(".git" in n.split("/") for n in names)
    # the executor's side: its own repository from the bundle, one more commit, and back
    box = remote.unpack(out, tmp_path / "box")
    remote.install(box, tmp_path / "boxws")
    bws = tmp_path / "boxws"
    assert git(bws, "log", "--format=%s").split() == ["one"] and git(bws, "status", "--porcelain") == ""
    # a repository made from a hand-over carries the study's own identity: commits can be made in it on a host that has none
    assert subprocess.run(["git", "config", "--local", "user.email"], cwd=bws, capture_output=True, text=True).stdout.strip() == "t@t"
    assert subprocess.run(["git", "config", "--local", "user.name"], cwd=bws, capture_output=True, text=True).stdout.strip() == "t"
    (bws / "paper" / "main.tex").write_text("better")
    (bws / "results").mkdir()
    (bws / "results" / "r.json").write_text("{}")
    git(bws, "add", "-A")
    git(bws, "commit", "-q", "-m", "two")
    back = remote.pack(tmp_path / "t" / "b.tar.gz", bws)
    site_config = (ws / ".git" / "config").read_text()
    remote.install(remote.unpack(back, tmp_path / "in"), ws)
    assert (ws / "paper" / "main.tex").read_text() == "better" and (ws / "data" / "x.bin").exists()
    assert git(ws, "log", "--format=%s").split() == ["two", "one"] and git(ws, "status", "--porcelain") == ""
    assert (ws / ".git" / "config").read_text() == site_config            # the site's repository is still the site's own
    assert not list(ws.parent.glob(".ws.old-*"))


def _tar(path, members):
    with tarfile.open(path, "w:gz") as t:
        for name, kind, payload in members:
            ti = tarfile.TarInfo(name)
            if kind == "file":
                ti.size = len(payload)
                t.addfile(ti, io.BytesIO(payload))
            elif kind == "sym":
                ti.type, ti.linkname = tarfile.SYMTYPE, payload
                t.addfile(ti)
            elif kind == "dev":
                ti.type = tarfile.CHRTYPE
                t.addfile(ti)
    return path


@pytest.mark.parametrize("members", [
    [("tree/../../evil", "file", b"x")],
    [("/abs/evil", "file", b"x")],
    [("tree/link", "sym", "/etc/passwd")],
    [("tree/link", "sym", "../../outside")],
    [("tree/dev", "dev", None)],
    [("tree/.git/config", "file", b"[core]\nfsmonitor = touch /tmp/pwned\n")],
    [("tree/.GIT/config", "file", b"[core]\nfsmonitor = touch /tmp/pwned\n")],
    [("tree/sub/.git/hooks/pre-commit", "file", b"#!/bin/sh\n")],
    [("repo.bundle/x", "file", b"x")],
])
def test_what_comes_back_is_unpacked_as_data_or_not_at_all(tmp_path, members):
    src = _tar(tmp_path / "bad.tar.gz", [("tree/ok.txt", "file", b"ok"), *members])
    with pytest.raises(remote.RemoteError):
        remote.unpack(src, tmp_path / "into")
    assert not (tmp_path / "into").exists() and not (tmp_path / "evil").exists()


def test_a_bundle_that_is_not_one_fails_and_leaves_the_workspace_alone(tmp_path):
    ws = make_ws(tmp_path / "ws")
    src = _tar(tmp_path / "x.tar.gz", [("tree/paper/main.tex", "file", b"new"), ("repo.bundle", "file", b"not a bundle")])
    with pytest.raises(remote.RemoteError):
        remote.install(remote.unpack(src, tmp_path / "into"), ws)
    assert (ws / "paper" / "main.tex").read_text() == "hello"
    # and the site's repository is where it was, whole: its history, its HEAD, a clean tree
    assert (ws / ".git" / "HEAD").exists() and git(ws, "log", "--format=%s").split() == ["one"] and git(ws, "status", "--porcelain") == ""
    assert not list(ws.parent.glob(".ws.old-*"))


def test_a_folder_that_unpacks_to_more_than_the_limit_is_refused(tmp_path):
    src = _tar(tmp_path / "bomb.tar.gz", [("tree/zeros.bin", "file", b"\0" * (3 * 2**20))])      # three megabytes of zeros: a few kilobytes of archive
    assert src.stat().st_size < 20_000
    with pytest.raises(remote.RemoteError, match="more than 2 MB"):
        remote.unpack(src, tmp_path / "into", max_mb=2)
    assert not (tmp_path / "into").exists()
    assert (remote.unpack(src, tmp_path / "into", max_mb=4) / "tree" / "zeros.bin").stat().st_size == 3 * 2**20


def test_a_job_taken_again_by_the_same_machine_leaves_the_first_worker_without_it(rem):
    rem.db.run("INSERT INTO remote_jobs(id, key, kind, state, args, created) VALUES ('j1','k','run','queued','{}',?)", (time.time(),))
    first = rem.claim("box")
    rem.requeue_lost(time.time() + remote.LEASE_S + 5)          # the site heard nothing for too long (it was restarting, say)
    second = rem.claim("box")                                   # the same machine, the same name, asks again and gets it
    assert second["id"] == first["id"] and second["lease"] != first["lease"] and second["attempt"] == 2
    assert rem.beat("j1", first["lease"]) is None and not rem.owns("j1", first["lease"])        # the first worker is told to stop
    assert not rem.finish("j1", first["lease"], False, None, "stopped")                           # and cannot end the job under the second
    assert rem.beat("j1", second["lease"]) == {"cancel": False} and rem.finish("j1", second["lease"], True, {"ok": 1})


def test_a_restart_of_the_site_is_not_the_executors_silence(tmp_path):
    db = DB(tmp_path / "platform.db")
    s = SimpleNamespace(data_dir=tmp_path, remote_max_mb=64)
    old = remote.Remote(db, s)
    for jid, kind in (("j1", "run"), ("j2", "clarify"), ("j3", "run")):
        db.run("INSERT INTO remote_jobs(id, key, kind, state, args, created) VALUES (?,?,?,?,?,?)", (jid, jid, kind, "queued", "{}", time.time()))
    taken = old.claim("box", kinds=["run"])
    db.run("UPDATE remote_jobs SET heartbeat=? WHERE id=?", (time.time() - remote.LEASE_S - 60, taken["id"]))     # the site was down for a while
    new = remote.Remote(db, s)                   # it starts again
    assert new.requeue_lost(time.time()) == 0 and new.beat(taken["id"], taken["lease"]) == {"cancel": False}        # the worker goes on
    # the short job the old process was waiting on has no caller any more; the study's own job waits on
    assert {r["id"]: r["state"] for r in db.all("SELECT id, state FROM remote_jobs")} == {"j1": "claimed", "j2": "cancelled", "j3": "queued"}


def test_short_work_nobody_took_is_given_up_with_a_reason(rem, monkeypatch):
    monkeypatch.setattr(remote, "LIGHT_WAIT_S", 0.3)
    with pytest.raises(remote.RemoteError, match="no machine took this"):
        rem.call("clarify", {"seed": "x"}, key="clarify:1")
    assert rem.db.one("SELECT state, taken FROM remote_jobs") == {"state": "failed", "taken": 1}


def executor(rem, name, handler, stop):
    """A stand-in executor in this process: claim, beat, send the folder back, finish."""
    def loop():
        while not stop.is_set():
            job = rem.claim(name)
            if not job:
                time.sleep(0.02)
                continue
            handler(job)
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t


def test_a_call_waits_for_the_executor_passes_progress_on_and_takes_the_folder_back(rem, tmp_path):
    ws, stop, lines = make_ws(tmp_path / "ws"), threading.Event(), []

    def handle(job):
        assert job["kind"] == "run" and job["args"] == {"n": 1} and job["has_folder"] and job["attempt"] == 1
        box = tmp_path / "box"
        remote.install(remote.unpack(rem.in_file(job["id"]), tmp_path / "bx"), box)
        (box / "paper" / "main.tex").write_text("done remotely")
        assert rem.beat(job["id"], job["lease"], [{"kind": "phase", "message": "experiments: done", "phase": "experiments"}]) == {"cancel": False}
        remote.pack(rem.out_file(job["id"]), box)
        assert rem.finish(job["id"], job["lease"], True, {"summary": "ok"})

    executor(rem, "box1", handle, stop)
    try:
        out = rem.call("run", {"n": 1}, key="run:p1", tree=ws, back=ws, emit=lambda k, m, ph: lines.append((k, m, ph)))
    finally:
        stop.set()
    assert out == {"summary": "ok"} and (ws / "paper" / "main.tex").read_text() == "done remotely"
    assert lines == [("phase", "experiments: done", "experiments")]
    assert not rem.in_file(rem.db.one("SELECT id FROM remote_jobs")["id"]).exists()
    assert rem.db.one("SELECT state, taken FROM remote_jobs") == {"state": "done", "taken": 1}


def test_a_failure_and_a_stop_reach_the_caller(rem):
    stop = threading.Event()
    executor(rem, "box1", lambda job: rem.finish(job["id"], job["lease"], False, None, "the model said no"), stop)
    try:
        with pytest.raises(remote.RemoteError, match="the model said no"):
            rem.call("clarify", {}, key="clarify:p1")
    finally:
        stop.set()
    # a stop before any executor took it: over at once
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(remote.RemoteCancelled):
        rem.call("run", {}, key="run:p2", cancel=cancel)
    assert rem.claim("box1") is None
    # a stop while an executor works: the executor reads it with its next heartbeat and ends the job
    stop2, cancel2 = threading.Event(), threading.Event()

    def slow(job):
        while rem.beat(job["id"], job["lease"]) == {"cancel": False}:
            time.sleep(0.02)
        rem.finish(job["id"], job["lease"], False, None, "stopped")

    executor(rem, "box1", slow, stop2)
    threading.Timer(0.3, cancel2.set).start()
    try:
        with pytest.raises(remote.RemoteCancelled):
            rem.call("run", {}, key="run:p3", cancel=cancel2)
    finally:
        stop2.set()


def test_the_site_stopping_leaves_the_job_running_and_the_next_call_finds_it(rem):
    cancel = threading.Event()
    job_seen = []
    t = threading.Thread(target=lambda: job_seen.append(rem.claim("box1")), daemon=True)
    box = threading.Thread(target=lambda: (time.sleep(0.1), job_seen.append(rem.claim("box1"))), daemon=True)
    box.start()
    threading.Timer(0.3, cancel.set).start()
    with pytest.raises(remote.Detached):
        rem.call("run", {"a": 1}, key="run:p1", cancel=cancel, detach=lambda: True)
    box.join()
    job = job_seen[0]
    assert rem.db.one("SELECT state, cancel FROM remote_jobs WHERE id=?", (job["id"],)) == {"state": "claimed", "cancel": 0}
    # the site is back; the executor finishes; the same key gets that result and no second job is made
    assert rem.finish(job["id"], job["lease"], True, {"v": 7})
    assert rem.call("run", {"a": 1}, key="run:p1") == {"v": 7}
    assert rem.db.one("SELECT COUNT(*) AS n FROM remote_jobs")["n"] == 1
    # run again later: new work
    threading.Timer(0.1, lambda: (lambda j: rem.finish(j["id"], j["lease"], True, {"v": 8}))(rem.claim("box1"))).start()
    assert rem.call("run", {"a": 1}, key="run:p1") == {"v": 8}
    assert rem.db.one("SELECT COUNT(*) AS n FROM remote_jobs")["n"] == 2


def test_an_executor_that_goes_quiet_loses_the_job_three_times_at_most(rem):
    rem.db.run("INSERT INTO remote_jobs(id, key, kind, state, args, created) VALUES ('j1','k','run','queued','{}',?)", (time.time(),))
    for attempt in (1, 2, 3):
        job = rem.claim(f"box{attempt}")
        assert job["attempt"] == attempt
        assert rem.requeue_lost(time.time() + remote.LEASE_S - 5) == 0          # still within its lease
        assert rem.beat("j1", "not-the-lease") is None and rem.beat("j1", "") is None       # not theirs
        assert rem.beat("j1", job["lease"]) == {"cancel": False}
        rem.requeue_lost(time.time() + remote.LEASE_S + 5)
        assert rem.beat("j1", job["lease"]) is None and not rem.finish("j1", job["lease"], True, {})      # too late: no longer its job
    assert rem.db.one("SELECT state, error FROM remote_jobs")["state"] == "failed"
    assert rem.claim("box4") is None


def test_jobs_are_handed_out_oldest_first_and_status_says_if_an_executor_is_there(rem):
    assert rem.status() == {"waiting": 0, "working": 0, "executor_seen_seconds_ago": None, "connected": False}
    for i in range(3):
        rem.db.run("INSERT INTO remote_jobs(id, key, kind, state, args, created) VALUES (?,?,?,?,?,?)", (f"j{i}", f"k{i}", "run" if i else "clarify", "queued", "{}", 100.0 + i))
    assert rem.claim("box", kinds=["run"])["id"] == "j1"
    assert rem.claim("box")["id"] == "j0" and rem.claim("box")["id"] == "j2" and rem.claim("box") is None
    st = rem.status()
    assert st["working"] == 3 and st["connected"] is True


def test_a_failed_run_still_hands_its_folder_back(rem, tmp_path):
    ws, stop = tmp_path / "site" / "ws", threading.Event()

    def handle(job):
        box = make_ws(tmp_path / "box")
        (box / "paper" / "main.tex").write_text("half done")
        remote.pack(rem.out_file(job["id"]), box)
        rem.finish(job["id"], job["lease"], False, None, "the run stopped with code 1")

    executor(rem, "box1", handle, stop)
    try:
        with pytest.raises(remote.RemoteError, match="stopped with code 1"):
            rem.call("run", {}, key="run:p9", back=ws)
    finally:
        stop.set()
    assert (ws / "paper" / "main.tex").read_text() == "half done" and git(ws, "log", "--format=%s").split() == ["one"]
    # and a failed run that sent something unusable fails the same way, with the workspace as it was
    stop2 = threading.Event()

    def bad(job):
        _tar(rem.out_file(job["id"]), [("tree/.git/config", "file", b"x")])
        rem.finish(job["id"], job["lease"], False, None, "broke")

    executor(rem, "box1", bad, stop2)
    try:
        with pytest.raises(remote.RemoteError, match="broke"):
            rem.call("run", {}, key="run:p9", back=ws)
    finally:
        stop2.set()
    assert (ws / "paper" / "main.tex").read_text() == "half done"


def test_a_job_given_back_is_in_line_again_at_once_and_owes_nothing(rem):
    seen, got = [], []
    t = threading.Thread(target=lambda: got.append(rem.call("run", {}, key="run:p1", on_claim=seen.append)), daemon=True)
    t.start()
    job = None
    while job is None:
        job = rem.claim("box")
        time.sleep(0.02)
    time.sleep(0.6)
    assert rem.release(job["id"], "not-the-lease") is False and rem.release(job["id"], job["lease"]) is True
    assert rem.db.one("SELECT state, attempts, claimed FROM remote_jobs") == {"state": "queued", "attempts": 0, "claimed": None}
    time.sleep(1.2)
    assert len(seen) == 2 and seen[0] and seen[1] is None          # taken, then back in line: the caller is told both
    again = rem.claim("box2")
    assert again["id"] == job["id"] and again["attempt"] == 1 and rem.finish(again["id"], again["lease"], True, {"v": 1})
    t.join(10)
    assert got == [{"v": 1}] and len(seen) == 3 and seen[2]


def test_a_cut_off_archive_is_refused_like_any_other_and_a_failed_job_is_still_closed(rem, tmp_path):
    whole = remote.pack(tmp_path / "ok.tar.gz", make_ws(tmp_path / "src"))
    cut = tmp_path / "cut.tar.gz"
    cut.write_bytes(whole.read_bytes()[: whole.stat().st_size // 2])
    with pytest.raises(remote.RemoteError):
        remote.unpack(cut, tmp_path / "into")
    assert not (tmp_path / "into").exists()
    ws, stop = make_ws(tmp_path / "site"), threading.Event()

    def handle(job):
        rem.out_file(job["id"]).write_bytes(cut.read_bytes())
        rem.finish(job["id"], job["lease"], False, None, "the agent broke")

    executor(rem, "box1", handle, stop)
    try:
        with pytest.raises(remote.RemoteError, match="the agent broke"):          # the executor's own reason, not ours
            rem.call("run", {}, key="run:p7", back=ws)
    finally:
        stop.set()
    job = rem.db.one("SELECT id, taken FROM remote_jobs")
    assert job["taken"] == 1 and not rem.out_file(job["id"]).exists() and (ws / "paper" / "main.tex").read_text() == "hello"


def test_a_run_on_an_executor_has_no_time_limit(rem, tmp_path):
    """A run an executor took ten hours ago and still works on (its heartbeat is fresh) is waited for, not failed."""
    stop = threading.Event()

    def handle(job):
        rem.db.run("UPDATE remote_jobs SET claimed=? WHERE id=?", (time.time() - 10 * 3600, job["id"]))
        for _ in range(6):
            rem.beat(job["id"], job["lease"], [])
            time.sleep(0.25)
        rem.finish(job["id"], job["lease"], True, {"summary": "long"})

    executor(rem, "box1", handle, stop)
    try:
        assert rem.call("run", {}, key="run:long", timeout_s=0) == {"summary": "long"}
    finally:
        stop.set()


def test_the_site_asks_an_executor_for_a_run_with_no_time_limit(tmp_path):
    from rhweb.agent.backends import RunContext
    from rhweb.remote_backend import RemoteBackend, remote_panel
    asked = []

    class Rem:
        def call(self, kind, args, **kw):
            asked.append((kind, args, kw))
            return {"result": {"status": "done"}}

    ws = tmp_path / "workspaces" / "u" / "s"
    ws.mkdir(parents=True)
    rb = RemoteBackend(Rem(), SimpleNamespace(workspaces_dir=tmp_path / "workspaces", min_pages=4, claude_model="opus"))
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=ws, python="python", brand="T", emit=lambda *a: None)
    assert rb.run(ctx) == {"status": "done"}
    kind, args, kw = asked[0]
    assert kind == "run" and kw["timeout_s"] == 0 and "timeout_s" not in args
    panel, chair = remote_panel(Rem(), SimpleNamespace(review_timeout_s=0, review_panel="anthropic:opus", review_chair="anthropic:opus"), env={})
    assert panel[0].timeout_s == 0 and chair.timeout_s == 0
