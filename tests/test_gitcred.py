"""A run's own GitHub login (rhweb/agent/gitcred.py): the owner's token, for one repository, in one run, gone at its end."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from conftest import sign_in
from test_queue import Gate, until
from test_redteam2 import github_users, site, to_approval  # noqa: F401  (fixtures)

from rhweb.agent import gitcred

TOKEN = "gho_" + "A1b2C3d4" * 4


def settings_for(tmp_path, mode="token"):
    (tmp_path / "data").mkdir(exist_ok=True)
    return SimpleNamespace(data_dir=tmp_path / "data", run_github=mode)


def ask(cred, path, host="github.com", protocol="https", extra_env=None):
    """What git itself gets from the run's environment for a remote (`git credential fill`)."""
    env = {"PATH": os.environ["PATH"], "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           **cred.env(), **(extra_env or {})}
    r = subprocess.run(["git", "credential", "fill"], input=f"protocol={protocol}\nhost={host}\npath={path}\n\n", env=env,
                       capture_output=True, text=True, timeout=30)
    return dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)


def test_the_login_answers_for_the_runs_own_repository_and_nothing_else(tmp_path):
    s = settings_for(tmp_path)
    cred = gitcred.issue(s, "abc123def456", TOKEN, "ada/momentum-study")
    assert cred.dir == tmp_path / "data" / "cred" / "abc123def456" and cred.repo == "ada/momentum-study"
    mode = lambda p: stat.S_IMODE(os.stat(p).st_mode)
    assert mode(cred.dir) == 0o700 and mode(cred.dir / "token") == 0o600 and mode(cred.dir.parent) == 0o700
    env = cred.env()
    assert TOKEN not in json.dumps(env) and env["RH_GITHUB_REPO"] == "ada/momentum-study"      # the environment names the helper, not the token
    for path in ("ada/momentum-study.git", "ada/momentum-study"):
        got = ask(cred, path)
        assert got.get("password") == TOKEN and got.get("username") == "x-access-token"
    for path, host, protocol in (("ada/other-repo.git", "github.com", "https"), ("ada/momentum-study-2.git", "github.com", "https"),
                                 ("eve/momentum-study.git", "github.com", "https"), ("ada/momentum-study.git/../x", "github.com", "https"),
                                 ("ada/momentum-study.git", "gist.github.com", "https"), ("ada/momentum-study.git", "evil.example", "https"),
                                 ("ada/momentum-study.git", "github.com", "http")):
        assert "password" not in ask(cred, path, host, protocol), (path, host, protocol)
    # only reading: git's "store" and "erase" do nothing
    for op in ("store", "erase"):
        subprocess.run([str(cred.dir / "helper"), op], input=f"protocol=https\nhost=github.com\npath=ada/momentum-study.git\npassword=x\n",
                       text=True, timeout=30, check=True)
    assert (cred.dir / "token").read_text() == TOKEN
    cred.close()
    assert not cred.dir.exists()
    cred.close()                                # twice: nothing to do


def test_no_login_is_made_unless_the_site_hands_them_out_and_the_names_are_plain(tmp_path):
    assert gitcred.issue(settings_for(tmp_path, "platform"), "p1", TOKEN, "ada/study") is None       # the default
    assert gitcred.issue(SimpleNamespace(data_dir=tmp_path / "data"), "p1", TOKEN, "ada/study") is None
    assert gitcred.mode(SimpleNamespace(run_github="tokens")) == "platform"
    s = settings_for(tmp_path)
    assert gitcred.issue(s, "p1", None, "ada/study") is None and gitcred.issue(s, "p1", TOKEN, None) is None
    for repo in ("ada/x'; touch /tmp/pwned; '", "ada/a b", "../etc", "ada/study/extra", "ada", "-ada/x", "ada/x\ny"):
        assert gitcred.issue(s, "p1", TOKEN, repo) is None, repo
    assert gitcred.issue(s, "../p1", TOKEN, "ada/study") is None and gitcred.issue(s, "p1", "tok\nline", "ada/study") is None
    odd = SimpleNamespace(data_dir=tmp_path / "a folder with spaces", run_github="token")
    odd.data_dir.mkdir()
    assert gitcred.issue(odd, "p1", TOKEN, "ada/study") is None          # a path git's shell would split: no login, not a broken one
    assert not (tmp_path / "data" / "cred" / "p1").exists()
    from rhweb.config import load_settings
    with pytest.raises(ValueError, match="RH_RUN_GITHUB"):
        load_settings({"RH_DATA_DIR": str(tmp_path / "d"), "RH_RUN_GITHUB": "yes"})
    assert load_settings({"RH_DATA_DIR": str(tmp_path / "d")}).run_github == "platform"


def test_each_run_has_its_own_and_start_up_removes_what_a_dead_server_left(tmp_path):
    s = settings_for(tmp_path)
    a = gitcred.issue(s, "runa", TOKEN, "ada/study-a")
    b = gitcred.issue(s, "runb", "gho_" + "Z" * 32, "bob/study-b")
    assert ask(a, "bob/study-b.git") == {k: v for k, v in ask(a, "bob/study-b.git").items() if k != "password"}     # a's login is not b's
    assert ask(b, "bob/study-b.git")["password"] == "gho_" + "Z" * 32 and "password" not in ask(b, "ada/study-a.git")
    again = gitcred.issue(s, "runa", "gho_" + "N" * 32, "ada/study-a")      # the same study again: the old folder is replaced
    assert ask(again, "ada/study-a.git")["password"] == "gho_" + "N" * 32
    (gitcred.root(s) / "stray").write_text("x")
    assert gitcred.sweep(s) == 3 and list(gitcred.root(s).iterdir()) == []


@pytest.mark.skipif(sys.platform != "darwin" or not os.access("/usr/bin/sandbox-exec", os.X_OK), reason="needs the macOS sandbox")
def test_the_sandbox_lets_a_run_read_its_own_login_and_no_other_runs(tmp_path):
    from rhweb import security
    from rhweb.agent import backends
    data = tmp_path / "data"
    s = settings_for(tmp_path)
    backends.protect(security.protected_paths(data))
    try:
        ws_a = data / "workspaces" / "ada" / "a"
        ws_b = data / "workspaces" / "bob" / "b"
        for ws in (ws_a, ws_b):
            ws.mkdir(parents=True)
        a, b = gitcred.issue(s, "runa", TOKEN, "ada/a"), gitcred.issue(s, "runb", "gho_" + "Z" * 32, "bob/b")
        guard_a = backends.run_guard(allow=[ws_a], read=[a.dir])
        cat = lambda guard, p: subprocess.run(guard + ["/bin/cat", str(p)], capture_output=True, text=True, timeout=30)
        assert cat(guard_a, a.dir / "token").stdout == TOKEN                    # its own
        other = cat(guard_a, b.dir / "token")
        assert other.returncode != 0 and "gho_" not in other.stdout             # not another run's
        r = subprocess.run(guard_a + ["/bin/sh", "-c", f"echo x > {a.dir / 'token'}"], capture_output=True, text=True, timeout=30)
        assert r.returncode != 0 and (a.dir / "token").read_text() == TOKEN     # and it cannot rewrite its own
        # a run that was given no login (a reviewer, a re-run, a run on a site that hands none out) reads none
        assert cat(backends.run_guard(allow=[ws_b]), a.dir / "token").returncode != 0
        # through git, inside the sandbox, as the agent would
        env = {"PATH": os.environ["PATH"], "HOME": str(ws_a), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, **a.env()}
        fill = subprocess.run(guard_a + ["git", "credential", "fill"], input="protocol=https\nhost=github.com\npath=ada/a.git\n\n", env=env,
                              capture_output=True, text=True, timeout=30, cwd=ws_a)
        assert f"password={TOKEN}" in fill.stdout
    finally:
        backends.protect(security.protected_paths(HARNESS_DATA))


HARNESS_DATA = __import__("pathlib").Path(__file__).resolve().parent.parent / "data"


class Watching(Gate):
    """A backend run that notes the login it was given, uses it, and holds its place until told to finish."""

    def __init__(self):
        super().__init__()
        self.seen = []

    def __call__(self, ctx):
        cred = ctx.credential
        self.seen.append(None if cred is None else (cred.repo, cred.dir, ask(cred, cred.repo + ".git").get("password"),
                                                    "password" in ask(cred, "tester/another.git")))
        return super().__call__(ctx)


def test_a_host_that_cannot_keep_logins_apart_hands_none_out(make_client, fake_github, monkeypatch):
    from rhweb import pipeline
    fake_github.token = TOKEN
    c = make_client(run_github="token")
    sign_in(c)
    runner, db, s = c.app_ref.state.runner, c.app_ref.state.db, c.app_ref.state.settings
    monkeypatch.setattr(pipeline, "signal_guard", lambda allow=None, read=None: [])        # a host without a per-run guard
    watch = Watching()
    monkeypatch.setattr(runner.backend, "run", watch)
    pid = to_approval(c)
    assert c.post(f"/api/projects/{pid}/start", json={}).status_code == 200
    assert until(lambda: len(watch.seen) == 1) and watch.seen == [None] and not gitcred.root(s).exists()
    assert any("cannot keep it from other runs" in e["message"] for e in db.events(pid))
    c.post(f"/api/projects/{pid}/cancel", json={})
    assert runner.wait_idle(60)


@pytest.mark.skipif(sys.platform != "darwin" or not os.access("/usr/bin/sandbox-exec", os.X_OK), reason="needs a per-run guard (the macOS sandbox)")
def test_a_run_gets_its_owners_login_for_its_repository_and_it_is_gone_when_the_run_ends(make_client, fake_github, monkeypatch):
    fake_github.token = TOKEN
    c = make_client(run_github="token")
    sign_in(c)
    runner, db, s = c.app_ref.state.runner, c.app_ref.state.db, c.app_ref.state.settings
    watch = Watching()
    monkeypatch.setattr(runner.backend, "run", watch)
    pid = to_approval(c)
    assert c.post(f"/api/projects/{pid}/start", json={}).status_code == 200
    assert until(lambda: len(watch.seen) == 1)
    repo, d, password, other = watch.seen[0]
    assert repo == db.project(pid)["repo_full_name"] and d == gitcred.root(s) / pid and password == TOKEN and other is False
    assert d.is_dir()                           # while the run is going
    assert any("signed in to GitHub as its owner" in e["message"] for e in db.events(pid))
    assert TOKEN not in json.dumps(db.events(pid)) and TOKEN not in json.dumps(db.project(pid), default=str)
    c.post(f"/api/projects/{pid}/cancel", json={})
    assert runner.wait_idle(60)
    assert not d.exists() and list(gitcred.root(s).iterdir()) == []      # stopped: wiped


def test_by_default_a_run_gets_no_login_and_start_up_clears_leftovers(make_client, fake_github, monkeypatch):
    fake_github.token = TOKEN
    c = make_client()
    sign_in(c)
    runner, s = c.app_ref.state.runner, c.app_ref.state.settings
    assert s.run_github == "platform"
    watch = Watching()
    monkeypatch.setattr(runner.backend, "run", watch)
    pid = to_approval(c)
    assert c.post(f"/api/projects/{pid}/start", json={}).status_code == 200
    assert until(lambda: len(watch.seen) == 1) and watch.seen == [None] and not gitcred.root(s).exists()
    c.post(f"/api/projects/{pid}/cancel", json={})
    assert runner.wait_idle(60)
    # a folder a dead server left is gone once the next one has started
    left = gitcred.root(s) / "deadrun"
    left.mkdir(parents=True)
    (left / "token").write_text(TOKEN)
    with make_client():                         # the app's start-up
        assert not left.exists()


def test_the_agent_process_finds_the_login_through_git_and_not_in_its_environment(tmp_path, monkeypatch):
    """`ClaudeBackend` against a stand-in `claude`, behind the real guard where there is one."""
    from rhweb import security
    from rhweb.agent import backends
    from rhweb.agent.backends import ClaudeBackend, RunContext
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")            # hosts without sandbox-exec
    data = tmp_path / "data"
    ws = data / "workspaces" / "tester" / "study"
    ws.mkdir(parents=True)
    s = settings_for(tmp_path)
    cred = gitcred.issue(s, "p1", TOKEN, "tester/study")
    other = gitcred.issue(s, "p2", "gho_" + "Z" * 32, "bob/b")
    script = tmp_path / "fake_claude.py"
    script.write_text(
        "import json, os, subprocess, sys\n"
        "ask = lambda path: subprocess.run(['git', 'credential', 'fill'], input='protocol=https\\nhost=github.com\\npath=' + path + '\\n\\n',"
        " capture_output=True, text=True).stdout\n"
        f"try:\n    other = open({str(other.dir / 'token')!r}).read()\nexcept OSError as e:\n    other = 'refused'\n"
        "json.dump({'own': ask('tester/study.git'), 'foreign': ask('tester/elsewhere.git'), 'other_run': other,"
        " 'env': dict(os.environ), 'prompt': sys.argv[sys.argv.index('-p') + 1]}, open('seen.json', 'w'))\n"
        "print(json.dumps({'type': 'result', 'is_error': False, 'result': 'PIPELINE_RESULT: {\"status\": \"done\", \"summary\": \"ok\"}'}))\n")
    exe = tmp_path / "claude"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    exe.chmod(0o755)
    backends.protect(security.protected_paths(data))
    try:
        ctx = RunContext(project_id="p1", seed="s", brief={}, workspace=ws, python=sys.executable, brand="Stemma", emit=lambda *a: None,
                         transcript=tmp_path / "logs" / "p1.agent.jsonl", credential=cred)
        assert ClaudeBackend(str(exe), "opus")._agent(ctx, "do the study") == {"status": "done", "summary": "ok"}
    finally:
        backends.protect(security.protected_paths(HARNESS_DATA))
    got = json.loads((ws / "seen.json").read_text())
    assert f"password={TOKEN}" in got["own"] and "password=" not in got["foreign"]
    assert TOKEN not in json.dumps(got["env"]) and got["env"]["RH_GITHUB_REPO"] == "tester/study"
    assert "tester/study" in got["prompt"] and "git push origin HEAD:main" in got["prompt"]
    if sys.platform == "darwin":
        assert got["other_run"] == "refused"    # the guard: another run's login is not this run's to read
    # without a login the agent is told nothing about pushing and git finds nothing
    (ws / "seen.json").unlink()
    backends.protect(security.protected_paths(data))
    try:
        ctx.credential = None
        ClaudeBackend(str(exe), "opus")._agent(ctx, "do the study")
    finally:
        backends.protect(security.protected_paths(HARNESS_DATA))
    got = json.loads((ws / "seen.json").read_text())
    assert "password=" not in got["own"] and "git push" not in got["prompt"] and "RH_GITHUB_REPO" not in got["env"]
