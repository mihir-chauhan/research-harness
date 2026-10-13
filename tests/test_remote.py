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
        assert rem.beat(job["id"], "box1", [{"kind": "phase", "message": "experiments: done", "phase": "experiments"}]) == {"cancel": False}
        remote.pack(rem.out_file(job["id"]), box)
        assert rem.finish(job["id"], "box1", True, {"summary": "ok"})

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
    executor(rem, "box1", lambda job: rem.finish(job["id"], "box1", False, None, "the model said no"), stop)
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
        while rem.beat(job["id"], "box1") == {"cancel": False}:
            time.sleep(0.02)
        rem.finish(job["id"], "box1", False, None, "stopped")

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
    assert rem.finish(job["id"], "box1", True, {"v": 7})
    assert rem.call("run", {"a": 1}, key="run:p1") == {"v": 7}
    assert rem.db.one("SELECT COUNT(*) AS n FROM remote_jobs")["n"] == 1
    # run again later: new work
    threading.Timer(0.1, lambda: (lambda j: rem.finish(j["id"], "box1", True, {"v": 8}))(rem.claim("box1"))).start()
    assert rem.call("run", {"a": 1}, key="run:p1") == {"v": 8}
    assert rem.db.one("SELECT COUNT(*) AS n FROM remote_jobs")["n"] == 2


def test_an_executor_that_goes_quiet_loses_the_job_three_times_at_most(rem):
    rem.db.run("INSERT INTO remote_jobs(id, key, kind, state, args, created) VALUES ('j1','k','run','queued','{}',?)", (time.time(),))
    for attempt in (1, 2, 3):
        job = rem.claim(f"box{attempt}")
        assert job["attempt"] == attempt
        assert rem.requeue_lost(time.time() + remote.LEASE_S - 5) == 0          # still within its lease
        assert rem.beat("j1", "someone-else") is None                           # not theirs
        rem.requeue_lost(time.time() + remote.LEASE_S + 5)
        assert rem.beat("j1", f"box{attempt}") is None and not rem.finish("j1", f"box{attempt}", True, {})      # too late: no longer its job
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
        rem.finish(job["id"], "box1", False, None, "the run exceeded its time limit")

    executor(rem, "box1", handle, stop)
    try:
        with pytest.raises(remote.RemoteError, match="time limit"):
            rem.call("run", {}, key="run:p9", back=ws)
    finally:
        stop.set()
    assert (ws / "paper" / "main.tex").read_text() == "half done" and git(ws, "log", "--format=%s").split() == ["one"]
    # and a failed run that sent something unusable fails the same way, with the workspace as it was
    stop2 = threading.Event()

    def bad(job):
        _tar(rem.out_file(job["id"]), [("tree/.git/config", "file", b"x")])
        rem.finish(job["id"], "box1", False, None, "broke")

    executor(rem, "box1", bad, stop2)
    try:
        with pytest.raises(remote.RemoteError, match="broke"):
            rem.call("run", {}, key="run:p9", back=ws)
    finally:
        stop2.set()
    assert (ws / "paper" / "main.tex").read_text() == "half done"
