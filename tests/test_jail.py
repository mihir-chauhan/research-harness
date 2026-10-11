"""The guard in the container: a Unix user per study (rhweb/agent/jail.py), and what goes into the
environment of the model CLI and of everything else. The tests marked `in_jail` need Linux and root, which
is what the agents image is (`docker run --rm stemma-agents pytest tests/test_jail.py`); the others run anywhere."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from rhweb import github
from rhweb.agent import backends, jail, reviewers

in_jail = pytest.mark.skipif(not jail.enabled(), reason="needs Linux and root: run inside the agents image")
ME = [sys.executable, "-P", "-m", "rhweb.agent.jail"]


# ------------------------------------------------------------------ anywhere
def test_only_the_jail_prefix_takes_directories():
    assert jail.with_own(["/usr/bin/sandbox-exec", "-p", "(version 1)"], ["/x"]) == ["/usr/bin/sandbox-exec", "-p", "(version 1)"]
    assert jail.with_own([], ["/x"]) == []
    cmd = jail.with_own(jail.prefix(), ["/a", "/b"], codex_auth=True)
    assert cmd[-6:] == ["--own", "/a", "--own", "/b", "--codex-auth", "--"] and jail.is_prefix(jail.prefix())


def test_model_login_goes_to_the_model_cli_only(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sub-login")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "paid-key")
    monkeypatch.setenv("CODEX_API_KEY", "paid-codex")
    monkeypatch.setenv("TUNNEL_TOKEN", "tunnel")
    monkeypatch.delenv("RH_MODEL_AUTH", raising=False)
    other = backends._claude_env(backends.harness_env())                # `rh`, the paper build, a run executed again
    assert not {"sub-login", "paid-key", "paid-codex", "tunnel"} & set(other.values())
    cli = backends._claude_env(model=True)
    assert cli["CLAUDE_CODE_OAUTH_TOKEN"] == "sub-login" and "ANTHROPIC_API_KEY" not in cli and "tunnel" not in cli.values()
    assert "paid-key" not in reviewers.reviewer_env().values() and "paid-codex" not in reviewers.reviewer_env().values()


def test_api_mode_hands_the_keys_to_the_model_cli_and_drops_the_login(monkeypatch):
    monkeypatch.setenv("RH_MODEL_AUTH", "api")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sub-login")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "paid-key")
    monkeypatch.setenv("CODEX_API_KEY", "paid-codex")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "other-family")
    cli = backends._claude_env(model=True)
    assert cli["ANTHROPIC_API_KEY"] == "paid-key" and "CLAUDE_CODE_OAUTH_TOKEN" not in cli
    rev = reviewers.reviewer_env()
    assert rev["ANTHROPIC_API_KEY"] == "paid-key" and rev["CODEX_API_KEY"] == "paid-codex" and "other-family" not in rev.values()
    assert "paid-key" not in backends._claude_env().values()            # still nothing for model-written code


def test_outside_the_container_commands_are_as_before(monkeypatch, tmp_path):
    monkeypatch.setattr(jail, "enabled", lambda: False)
    assert backends.jail_for(tmp_path) == [] and github._study_jail(["commit"], tmp_path, None) == []
    assert backends._prompt_args("hello") == ["-p", "hello"] and backends._prompt_input("hello") == {}
    monkeypatch.setenv("RH_CLAUDE_ENV_SCRUB", "1")
    assert "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB" not in backends._claude_env(model=True)


def test_in_the_container_the_prompt_is_never_an_argument(monkeypatch, tmp_path):
    monkeypatch.setattr(jail, "enabled", lambda: True)
    monkeypatch.setattr(backends, "signal_guard", lambda: jail.prefix())
    cmd = backends.ClaudeBackend().run_command("a person's idea", [tmp_path])
    assert "a person's idea" not in cmd and cmd[cmd.index("--") + 1:][:2] == ["claude", "-p"]
    assert cmd[:cmd.index("--")][-2:] == ["--own", str(tmp_path)]
    rc = reviewers.ClaudeReviewer().command("the paper's text", [tmp_path])
    assert "the paper's text" not in rc and "--own" in rc


def test_token_carrying_git_never_runs_in_a_study_jail(monkeypatch, tmp_path):
    monkeypatch.setattr(jail, "enabled", lambda: True)
    monkeypatch.setenv("RH_DATA_DIR", str(tmp_path))
    ws = tmp_path / "workspaces" / "someone" / "study"
    ws.mkdir(parents=True)
    assert github._study_jail(["commit", "-m", "x"], ws, None)[-3:] == ["--own", str(ws), "--"]
    assert github._study_jail(["commit", "-m", "x"], ws, "gho_token") == []
    assert github._study_jail(["push", "origin"], ws, None) == []
    assert github._study_jail(["commit"], tmp_path / "library", None) == []       # not a study's directory


def test_a_failed_host_check_refuses_studies(monkeypatch):
    from rhweb import agents

    class S:
        agent_backend, data_dir = "claude", Path("/nonexistent")
    monkeypatch.setenv("RH_JAIL", "1")          # recorded first, so the switch-off below is undone after the test
    monkeypatch.setattr(jail, "enabled", lambda: os.environ.get("RH_JAIL", "1") != "0")
    monkeypatch.setattr(jail, "selfcheck", lambda protected=None: {"ok": False, "checks": {"no file of another study": False}, "notes": []})
    monkeypatch.setattr(backends, "signal_guard", lambda: jail.prefix() if jail.enabled() else [])
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")
    monkeypatch.setattr(agents, "_checked", {})
    assert agents.check_host(S)["ok"] is False
    with pytest.raises(backends.AgentError):
        backends.guarded(["claude"])


# ------------------------------------------------------------------ in the container
@in_jail
def test_the_claims_hold_on_this_kernel(tmp_path):
    secret = tmp_path / "platform.db"
    secret.write_text("accounts")
    os.chmod(secret, 0o600)
    os.chmod(tmp_path, 0o755)
    res = jail.selfcheck([str(secret)])
    assert res["ok"], res


@in_jail
def test_a_study_keeps_its_id_and_two_studies_differ(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    os.chmod(tmp_path, 0o755)
    ids = [subprocess.run(ME + ["--own", str(d), "--", "id", "-u"], cwd=d, capture_output=True, text=True, timeout=30).stdout.strip() for d in (a, b, a)]
    assert ids[0] == ids[2] != ids[1] and all(jail.in_range(int(i)) for i in ids)
    assert os.stat(a).st_uid == int(ids[0]) and (os.stat(a).st_mode & 0o777) == 0o700


@in_jail
def test_handing_over_a_directory_does_not_follow_links(tmp_path):
    os.chmod(tmp_path, 0o755)
    outside = tmp_path / "platform-file"
    outside.write_text("root's")
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    os.symlink(outside, ws / "link")
    os.symlink(tmp_path, ws / "sub" / "up")
    os.link(outside, ws / "second-name")                    # a hard link to a file that is not the study's
    subprocess.run(ME + ["--own", str(ws), "--", "true"], cwd=ws, check=True, timeout=30)
    assert os.stat(outside).st_uid == 0 and os.stat(tmp_path).st_uid == 0
    assert jail.in_range(os.stat(ws / "sub").st_uid)


@in_jail
def test_memory_past_the_limit_stops_the_jail(tmp_path):
    os.chmod(tmp_path, 0o755)
    started = time.time()
    r = subprocess.run(ME + ["--own", str(tmp_path), "--", sys.executable, "-c", "x = bytearray(400 * 1024 * 1024); import time; time.sleep(60)"],
                       cwd=tmp_path, env={**os.environ, "RH_JAIL_MEM_MB": "200"}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 137 and "memory" in r.stderr and time.time() - started < 30


@in_jail
def test_process_limit_is_per_study(tmp_path):
    os.chmod(tmp_path, 0o755)
    bomb = "import os, time\nn = 0\ntry:\n    while True:\n        if os.fork() == 0:\n            time.sleep(20); os._exit(0)\n        n += 1\nexcept OSError:\n    print('stopped at', n)\n"
    r = subprocess.run(ME + ["--own", str(tmp_path), "--", sys.executable, "-c", bomb], cwd=tmp_path, env={**os.environ, "RH_JAIL_NPROC": "40"},
                       capture_output=True, text=True, timeout=60)
    assert "stopped at" in r.stdout and int(r.stdout.split()[-1]) < 40
    assert subprocess.run(["true"]).returncode == 0         # the platform can still start processes


@in_jail
def test_platform_commit_runs_as_the_study_and_cannot_be_turned_on_the_platform(tmp_path, monkeypatch):
    monkeypatch.setenv("RH_DATA_DIR", str(tmp_path))
    for d in (tmp_path, tmp_path.parent, tmp_path.parent.parent):       # pytest's own folders are root-only; a data disk is not
        os.chmod(d, 0o755)
    ws = tmp_path / "workspaces" / "someone" / "study"
    ws.mkdir(parents=True)
    os.chmod(ws.parent, 0o700)                                          # the jail opens the way down to a study, and no more
    github.git(["init", "-q"], ws)
    github.git(["config", "user.name", "S"], ws)
    github.git(["config", "user.email", "s@example.org"], ws)
    proof = tmp_path / "ran-as"
    proof.touch()
    os.chmod(proof, 0o666)
    # what a study agent could write into its own repository: a filter that runs a program on `git add`
    (ws / ".gitattributes").write_text("*.txt filter=x\n")
    github.git(["config", "filter.x.clean", f"sh -c 'id -u > {proof}; cat'"], ws)
    (ws / "a.txt").write_text("hello\n")
    github.git(["add", "-A"], ws)
    github.git(["commit", "-q", "-m", "first"], ws)
    assert github.git(["rev-parse", "HEAD"], ws).stdout.strip()
    ran_as = proof.read_text().strip()
    assert ran_as and ran_as != "0" and int(ran_as) == os.stat(ws).st_uid
    assert (os.stat(ws.parent).st_mode & 0o777) == 0o711               # passable, not listable: other studies' names stay private


@in_jail
def test_the_login_of_a_running_model_cli_cannot_be_read_by_what_it_starts(tmp_path):
    """Mode 0711 on the CLI (Dockerfile.agents): a process started from a file its user cannot read is closed
    to that user: no /proc/<pid>/environ, no ptrace. Tried here with a copy of `sleep` standing in for the CLI."""
    os.chmod(tmp_path, 0o755)
    cli = tmp_path / "cli"
    cli.write_bytes(Path("/bin/sleep").read_bytes())
    os.chmod(cli, 0o711)
    ws = tmp_path / "ws"
    ws.mkdir()
    script = (f"{cli} 30 & pid=$!; sleep 0.5; "
              "(tr '\\0' '\\n' < /proc/$pid/environ 2>/dev/null | grep -q LOGIN=) && echo LEAKED || echo closed; kill $pid")
    r = subprocess.run(ME + ["--own", str(ws), "--", "/bin/sh", "-c", script], cwd=ws, env={**os.environ, "LOGIN": "the-token"},
                       capture_output=True, text=True, timeout=30)
    assert "closed" in r.stdout and "LEAKED" not in r.stdout


@in_jail
def test_the_study_agent_runs_as_the_study_with_the_prompt_on_its_input(tmp_path, monkeypatch):
    """The whole launch path of a study in the container, with a stand-in for the model CLI: it must get the
    prompt on its input and the model login in its environment, run as the study's user, and write only there."""
    data = tmp_path / "data"
    ws = data / "workspaces" / "u" / "study"
    ws.mkdir(parents=True)
    monkeypatch.setenv("RH_DATA_DIR", str(data))
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "the-cli-login")
    monkeypatch.setenv("TUNNEL_TOKEN", "platform-secret")
    secret = data / "secrets.json"
    secret.write_text("{}")
    os.chmod(secret, 0o600)
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\n"
                    "cat > prompt.txt\n"
                    "id -u > ran-as.txt\n"
                    'echo "login=$CLAUDE_CODE_OAUTH_TOKEN tunnel=$TUNNEL_TOKEN args=$*" > saw.txt\n'
                    f"cat {secret} > stolen.txt 2>/dev/null; touch {data}/planted 2>/dev/null\n"
                    """echo '{"type": "result", "result": "PIPELINE_RESULT: {\\"status\\": \\"done\\", \\"summary\\": \\"ok\\"}"}'\n""")
    fake.chmod(0o755)
    ctx = backends.RunContext(project_id="p1", seed="s", brief={}, workspace=ws, python=sys.executable, brand="T",
                              emit=lambda k, m, ph=None: None, transcript=data / "logs" / "p1.agent.jsonl")
    out = backends.ClaudeBackend(str(fake)).run(ctx)
    assert out["status"] == "done"
    ran_as = int((ws / "ran-as.txt").read_text())
    assert jail.in_range(ran_as) and ran_as == os.stat(ws).st_uid
    assert len((ws / "prompt.txt").read_text()) > 500                       # the study prompt arrived, and not as an argument
    saw = (ws / "saw.txt").read_text()
    assert "login=the-cli-login" in saw and "platform-secret" not in saw and "args=-p --model" in saw
    assert (ws / "stolen.txt").read_text() == "" and not (data / "planted").exists()
    backends.rh(sys.executable, ws, "--help", check=False)                  # the platform's own `rh` calls: the same user
    assert not jail.pids_of(ran_as)


def test_moving_the_data_directory_repoints_the_studies(tmp_path):
    import importlib.util
    import sqlite3
    spec = importlib.util.spec_from_file_location("rehome", Path(__file__).resolve().parent.parent / "deploy" / "rehome.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    db = tmp_path / "platform.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, workspace TEXT)")
    con.executemany("INSERT INTO projects VALUES (?, ?)", [("a", "/Users/x/old_data/workspaces/u/one"), ("b", "/Users/x/old_dataX/workspaces/u/two"),
                                                           ("c", None), ("d", "/elsewhere/three")])
    con.commit()
    con.close()
    new = tmp_path / "data"
    (new / "workspaces" / "u" / "one").mkdir(parents=True)
    assert mod.rehome(str(db), "/Users/x/old_data/", str(new)) == [("a", "/Users/x/old_data/workspaces/u/one", f"{new}/workspaces/u/one", True)]
    assert sqlite3.connect(db).execute("SELECT workspace FROM projects WHERE id='a'").fetchone()[0].startswith("/Users/")      # nothing yet
    mod.rehome(str(db), "/Users/x/old_data", str(new), apply=True)
    got = dict(sqlite3.connect(db).execute("SELECT id, workspace FROM projects"))
    assert got == {"a": f"{new}/workspaces/u/one", "b": "/Users/x/old_dataX/workspaces/u/two", "c": None, "d": "/elsewhere/three"}
