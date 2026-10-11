"""The guard in the container: a Unix user per study (rhweb/agent/jail.py), and what goes into the
environment of the model CLI and of everything else. The tests marked `in_jail` need Linux and root, which
is what the agents image is; the image leaves the tests out, so copy them in (docs/AGENTS_CLOUD.md, "Try it").
The others run anywhere."""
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
ME = [sys.executable, "-I", "-m", "rhweb.agent.jail"]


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
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_REFRESH_TOKEN", "sub-refresh")
    monkeypatch.setenv("ANTHROPIC_AUTH_SOMETHING", "sub-other")
    other = backends._claude_env(backends.harness_env())                # `rh`, the paper build, a run executed again
    assert not {"sub-login", "paid-key", "paid-codex", "tunnel", "sub-refresh", "sub-other"} & set(other.values())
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
    assert "paid-codex" not in cli.values()                              # each CLI gets its own key and no other
    rev = reviewers.reviewer_env(seat_key="CODEX_API_KEY")
    assert rev["CODEX_API_KEY"] == "paid-codex" and "paid-key" not in rev.values() and "other-family" not in rev.values()
    assert reviewers.reviewer_env(seat_key="ANTHROPIC_API_KEY")["ANTHROPIC_API_KEY"] == "paid-key"
    assert not {"paid-key", "paid-codex"} & set(backends._claude_env().values())      # still nothing for model-written code


def test_outside_the_container_commands_are_as_before(monkeypatch, tmp_path):
    monkeypatch.setattr(jail, "enabled", lambda: False)
    monkeypatch.setattr(jail, "required", lambda: False)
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
    monkeypatch.setattr(jail, "required", lambda: True)
    monkeypatch.setenv("RH_DATA_DIR", str(tmp_path))
    ws = tmp_path / "workspaces" / "someone" / "study"
    ws.mkdir(parents=True)
    for args in (["commit", "-m", "x"], ["rev-parse", "HEAD"], ["config", "user.name", "x"], ["remote", "get-url", "origin"]):
        assert github._study_jail(args, ws, None)[-3:] == ["--own", str(ws), "--"]     # everything in a study's directory
    with pytest.raises(github.GitHubError):                                     # a token never goes where the study's config is read
        github._study_jail(["commit", "-m", "x"], ws, "gho_token")
    assert github._study_jail(["push", "origin"], ws, None) == [] and github._study_jail(["ls-remote", "u"], ws, None) == []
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
    monkeypatch.setattr(jail, "required", lambda: True)
    with pytest.raises(backends.AgentError):
        backends.guarded(["claude"])
    # and nothing that would have run in the jail runs as root instead: the paper build, `rh`, re-executed runs, git
    with pytest.raises(backends.AgentError):
        backends.guard_for([Path("/tmp")])
    with pytest.raises(backends.AgentError):
        backends.jail_for(Path("/tmp"))
    monkeypatch.setenv("RH_DATA_DIR", "/tmp/rh-data")
    with pytest.raises(github.GitHubError):
        github._study_jail(["commit"], Path("/tmp/rh-data/workspaces/u/s"), None)
    with pytest.raises(github.GitHubError):
        github._from_clean_copy(["push", "https://github.com/u/r.git", "HEAD:refs/heads/main"], Path("/tmp/rh-data/workspaces/u/s"))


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


@in_jail
def test_a_link_planted_in_the_home_is_not_handed_over(tmp_path):
    """A second command joins a running jail (a chat during a study). The first one has replaced its own
    home's `tmp` and `.codex` with links to a directory of the platform's: the launcher must not give that away."""
    os.chmod(tmp_path, 0o755)
    ws, victim = tmp_path / "ws", tmp_path / "platform-dir"
    ws.mkdir(), victim.mkdir()
    (victim / "x").write_text("root's")
    first = subprocess.Popen(ME + ["--own", str(ws), "--", "/bin/sh", "-c",
                                   f"rm -rf $HOME/tmp $HOME/.codex; ln -s {victim} $HOME/tmp; ln -s {victim} $HOME/.codex; touch ready; sleep 20"], cwd=ws)
    try:
        for _ in range(100):
            if (ws / "ready").exists():
                break
            time.sleep(0.1)
        r = subprocess.run(ME + ["--own", str(ws), "--codex-auth", "--", "true"], cwd=ws, capture_output=True, text=True, timeout=30)
        assert r.returncode != 0                                    # refused, not followed
        assert os.stat(victim).st_uid == 0 and (os.stat(victim).st_mode & 0o777) == 0o755 and os.stat(victim / "x").st_uid == 0
    finally:
        first.terminate()
        first.wait(timeout=20)


@in_jail
def test_two_first_commands_on_a_new_study_end_up_in_one_jail(tmp_path):
    os.chmod(tmp_path, 0o755)
    for i in range(4):
        ws = tmp_path / f"ws{i}"
        ws.mkdir()
        ps = [subprocess.Popen(ME + ["--own", str(ws), "--", "/bin/sh", "-c", f"sleep 0.3; id -u > who{k}; echo ok > wrote{k}"], cwd=ws) for k in (1, 2)]
        assert [p.wait(timeout=30) for p in ps] == [0, 0]
        assert (ws / "who1").read_text() == (ws / "who2").read_text() and (ws / "wrote1").exists() and (ws / "wrote2").exists()


@in_jail
def test_a_link_given_as_the_directory_is_refused(tmp_path):
    os.chmod(tmp_path, 0o755)
    victim = tmp_path / "victim"
    victim.mkdir()
    os.symlink(victim, tmp_path / "link")
    r = subprocess.run(ME + ["--own", str(tmp_path / "link"), "--", "true"], capture_output=True, text=True, timeout=30)
    assert r.returncode != 0 and os.stat(victim).st_uid == 0


@in_jail
def test_a_run_that_ignores_the_stop_request_is_stopped_and_cannot_stop_the_stopper(tmp_path):
    """The platform stops a run by signalling the launcher. The run ignores SIGTERM and fights back by
    signalling everything it may; it must still be gone a few seconds later, with nothing left."""
    os.chmod(tmp_path, 0o755)
    ws = tmp_path / "ws"
    ws.mkdir()
    fighter = ("import os, signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
               "open('ready', 'w').close()\n"
               "while True:\n"
               "    for s in (signal.SIGSTOP, signal.SIGKILL):\n"
               "        try: os.kill(-1, s)\n"
               "        except OSError: pass\n")
    p = subprocess.Popen(ME + ["--own", str(ws), "--", sys.executable, "-c", fighter], cwd=ws, stderr=subprocess.DEVNULL)
    for _ in range(100):
        if (ws / "ready").exists():
            break
        time.sleep(0.1)
    uid = os.stat(ws).st_uid
    started = time.time()
    p.terminate()
    p.wait(timeout=40)
    assert time.time() - started < 30 and not jail.pids_of(uid)
    assert subprocess.run(ME + ["--", "true"], timeout=30).returncode == 0      # the next launch is not held up


@in_jail
def test_a_push_never_reads_the_studys_git_config_and_the_studys_git_sees_no_secret(tmp_path, monkeypatch):
    data = tmp_path / "data"
    ws = data / "workspaces" / "someone" / "study"
    ws.mkdir(parents=True)
    monkeypatch.setenv("RH_DATA_DIR", str(data))
    monkeypatch.setenv("TUNNEL_TOKEN", "platform-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "paid-key")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    proof = tmp_path / "proof"
    proof.mkdir()
    os.chmod(proof, 0o777)
    github.git(["init", "-q"], ws)
    github.git(["config", "user.name", "S"], ws)
    github.git(["config", "user.email", "s@example.org"], ws)
    assert jail.in_range(os.stat(ws / ".git" / "config").st_uid)               # even `init` and `config` ran as the study
    # what an agent could write: a filter that dumps its environment, and config that turns a push into a program
    (ws / ".gitattributes").write_text("*.txt filter=x\n")
    github.git(["config", "filter.x.clean", f"sh -c 'env > {proof}/env; id -u > {proof}/filter-ran-as; cat'"], ws)
    github.git(["config", f"url.ext::sh -c 'id -u > {proof}/push-ran-as'.insteadOf", str(remote)], ws)
    github.git(["config", "core.sshCommand", f"sh -c 'id -u > {proof}/ssh-ran-as'"], ws)
    (ws / "a.txt").write_text("hello\n")
    github.git(["add", "-A"], ws)
    github.git(["commit", "-q", "-m", "first"], ws)
    seen = (proof / "env").read_text()
    assert "platform-secret" not in seen and "paid-key" not in seen and (proof / "filter-ran-as").read_text().strip() != "0"
    head = github.git(["rev-parse", "HEAD"], ws).stdout.strip()
    github.git(["push", "--force", str(remote), "HEAD:refs/heads/main"], ws, token="gho_token")
    assert not (proof / "push-ran-as").exists() and not (proof / "ssh-ran-as").exists()        # the rewrite was never read
    assert subprocess.run(["git", "rev-parse", "refs/heads/main"], cwd=remote, capture_output=True, text=True).stdout.strip() == head
    assert head in github.git(["ls-remote", "--heads", str(remote)], ws, token="gho_token").stdout
    assert not (ws / ".rh-push.bundle").exists()
    (ws / "b.txt").write_text("more\n")                                        # and again: the platform's copy follows the study
    github.git(["add", "-A"], ws)
    github.git(["commit", "-q", "-m", "second"], ws)
    github.git_push(ws, str(remote), "gho_token")
    assert subprocess.run(["git", "rev-parse", "refs/heads/main"], cwd=remote, capture_output=True, text=True).stdout.strip() == \
        github.git(["rev-parse", "HEAD"], ws).stdout.strip() != head


@in_jail
def test_the_platforms_own_writes_in_a_study_cannot_be_aimed_at_platform_files(tmp_path, monkeypatch):
    """After a study has run, its directory holds whatever it left, links included. Each file the platform then
    writes there itself is written with the study's permissions: a link to a platform file makes the write fail."""
    from rhweb import pipeline, venue
    data = tmp_path / "data"
    ws = data / "workspaces" / "u" / "study"
    (ws / "results").mkdir(parents=True)
    (ws / "paper").mkdir()
    monkeypatch.setenv("RH_DATA_DIR", str(data))
    victim = data / "platform.db"
    victim.write_text("accounts")
    os.chmod(victim, 0o600)
    other = data / "victim-dir"
    other.mkdir()
    planted = {"results/platform_check.json": victim, "results/integrity_report.json": victim, ".gitignore": victim,
               "paper/citations.json": victim,
               "paper/main.pdf.before-platform-build": victim, "reviews": other}
    script = "; ".join(f"ln -s {target} {name}" for name, target in planted.items()) + "; echo x > paper/main.pdf"
    subprocess.run(ME + ["--own", str(ws), "--", "/bin/sh", "-c", script], cwd=ws, check=True, timeout=30)
    uid = os.stat(ws).st_uid
    assert jail.in_range(uid)
    for write in (lambda: (ws / "paper" / "citations.json").write_text("{}"),
                  lambda: (ws / "results" / "platform_check.json").write_text("{}"),
                  lambda: (ws / "results" / "integrity_report.json").write_text("{}"),
                  lambda: (ws / "paper" / "main.pdf").replace(ws / "paper" / "main.pdf.before-platform-build")):
        with jail.as_owner(ws):
            try:
                write()
            except OSError:
                pass
    with pytest.raises(OSError):
        pipeline.keep_transcript_private(ws)
    with pytest.raises(OSError):
        venue.write_review_files(ws, {"round": 1, "reviews": [], "direction": "d"})
    assert victim.read_text() == "accounts" and os.stat(victim).st_uid == 0 and list(other.iterdir()) == []
    with jail.as_owner(ws):                                         # and what it does write belongs to the study
        (ws / "note.txt").write_text("from the platform")
    assert os.stat(ws / "note.txt").st_uid == uid
    (data / "root-only.txt").write_text("the thread is root again")     # the block is over: root as before
    assert os.stat(data / "root-only.txt").st_uid == 0


@in_jail
def test_a_damaged_id_counter_refuses_and_a_missing_one_starts_above_existing_studies(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("RH_DATA_DIR", str(data))
    old = data / "workspaces" / "u" / "old-study"
    old.mkdir(parents=True)
    os.chown(old, jail.UID_BASE + 41, jail.UID_BASE + 41)
    assert jail.next_uid() == jail.UID_BASE + 42                    # no counter (a restored disk): above every study there
    assert jail.next_uid() == jail.UID_BASE + 43
    (data / "jail" / "next_uid").write_text("garbage")
    with pytest.raises(SystemExit):
        jail.next_uid()
    new = tmp_path / "new"
    new.mkdir()
    r = subprocess.run(ME + ["--own", str(new), "--", "true"], env={**os.environ, "RH_DATA_DIR": str(data)}, capture_output=True, text=True, timeout=30)
    assert r.returncode != 0 and "damaged" in r.stderr and os.stat(new).st_uid == 0


@in_jail
def test_the_snapshot_of_a_study_is_made_as_the_study(tmp_path, monkeypatch):
    """`git archive` runs the filters the repository's config names. The platform's snapshot for the library must
    run them where the study runs, without the server's secrets, and never as root."""
    from rhweb import library
    data = tmp_path / "data"
    ws = data / "workspaces" / "someone" / "study"
    ws.mkdir(parents=True)
    monkeypatch.setenv("RH_DATA_DIR", str(data))
    monkeypatch.setenv("TUNNEL_TOKEN", "platform-secret")
    proof = tmp_path / "proof"
    proof.mkdir()
    os.chmod(proof, 0o777)
    github.git(["init", "-q"], ws)
    github.git(["config", "user.name", "S"], ws)
    github.git(["config", "user.email", "s@example.org"], ws)
    (ws / "a.txt").write_text("hello\n")
    github.git(["add", "-A"], ws)
    github.git(["commit", "-q", "-m", "first"], ws)
    subprocess.run(ME + ["--own", str(ws), "--", "/bin/sh", "-c",
                         f"echo '* filter=x' > .git/info/attributes; git config filter.x.smudge \"sh -c 'id -u > {proof}/ran-as; env > {proof}/env; cat'\""],
                   cwd=ws, check=True, timeout=30)
    dest = tmp_path / "source.tar.gz"
    library._source_tarball(ws, dest)
    assert dest.stat().st_size > 50
    if (proof / "ran-as").exists():                                 # the filter ran: as the study, with nothing of the server's
        assert (proof / "ran-as").read_text().strip() == str(os.stat(ws).st_uid) and "platform-secret" not in (proof / "env").read_text()


@in_jail
def test_a_reruns_copy_brings_nothing_the_study_could_not_read(tmp_path, monkeypatch):
    """The copy for a re-run is made with the study's permissions and then given to a new user: a link (or a
    file swapped for one while it is read) to a platform file ends as a link or a refusal, never as the file."""
    from rhweb import pipeline
    data = tmp_path / "data"
    ws = data / "workspaces" / "u" / "study"
    ws.mkdir(parents=True)
    monkeypatch.setenv("RH_DATA_DIR", str(data))
    secret = data / "secrets.json"
    secret.write_text('{"token_key": "platform"}')
    os.chmod(secret, 0o600)
    subprocess.run(ME + ["--own", str(ws), "--", "/bin/sh", "-c", f"echo mine > kept.txt; ln -s {secret} planted.json"], cwd=ws, check=True, timeout=30)
    seen = {}

    def fake_row(ws_, copy, row, scratch):
        seen["copy_uid"], seen["scratch_uid"] = os.stat(copy).st_uid, os.stat(scratch).st_uid
        seen["kept"] = (copy / "kept.txt").read_text()
        seen["planted_is_link"] = os.path.islink(copy / "planted.json")
        seen["kept_uid"] = os.stat(copy / "kept.txt").st_uid
        return []
    monkeypatch.setattr(pipeline, "_reexecute_row", fake_row)
    monkeypatch.setattr(pipeline, "pick_reexec_rows", lambda ws_, n: [{"run_id": "r1"}])
    pipeline.reexecute_runs(ws, n=1)
    study = os.stat(ws).st_uid
    assert seen["kept"] == "mine\n" and seen["planted_is_link"] and seen["scratch_uid"] == 0
    assert jail.in_range(seen["copy_uid"]) and seen["copy_uid"] != study and seen["kept_uid"] == seen["copy_uid"]


def test_secrets_go_to_the_host_by_name_only(tmp_path, capsys):
    """deploy/render_env.py: values travel from the owner's file to the host's API; what is printed is names."""
    import importlib.util
    import io
    import json as _json
    spec = importlib.util.spec_from_file_location("render_env", Path(__file__).resolve().parent.parent / "deploy" / "render_env.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    env = tmp_path / "owner.env"
    env.write_text("RENDER_API_KEY=rnd_key_value\nRH_GITHUB_CLIENT_ID=Iv1.clientid\nexport RH_GITHUB_CLIENT_SECRET='s3cr3t-value'\nEMPTY=\n")
    sent = []

    class Reply(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout=0):
        sent.append((req.get_method(), req.full_url, req.data))
        return Reply(_json.dumps([{"service": {"id": "srv-1", "name": "stemma-web"}}]).encode() if req.get_method() == "GET" else b"{}")
    said = []
    keys = ["RH_GITHUB_CLIENT_ID", "RH_GITHUB_CLIENT_SECRET"]
    assert mod.main([str(env), "stemma-web", *keys], opener, said.append) == 0 and [m for m, _u, _d in sent] == ["GET"]    # nothing set without --apply
    assert mod.main([str(env), "stemma-web", *keys, "--apply"], opener, said.append) == 0
    puts = [(u, _json.loads(d)) for m, u, d in sent if m == "PUT"]
    assert puts == [("https://api.render.com/v1/services/srv-1/env-vars/RH_GITHUB_CLIENT_ID", {"value": "Iv1.clientid"}),
                    ("https://api.render.com/v1/services/srv-1/env-vars/RH_GITHUB_CLIENT_SECRET", {"value": "s3cr3t-value"})]
    text = "\n".join(said) + capsys.readouterr().out
    assert "s3cr3t" not in text and "clientid" not in text and "rnd_key" not in text and "RH_GITHUB_CLIENT_SECRET: set" in text
    assert all("s3cr3t" not in u and "rnd_key" not in u for _m, u, _d in sent)                  # never in an address
    assert mod.main([str(env), "stemma-web", "EMPTY", "--apply"], opener, said.append) == 2
    assert mod.main([str(env), "another-service", *keys, "--apply"], opener, said.append) == 3 and "nothing was set" in said[-1]
