"""What a study's processes are kept away from (findings AG-2, AG-3, AG-4, AG-5, AG-8, IN-9).

The sandbox tests run real `sandbox-exec` with harmless commands against a made-up home folder and a made-up
data folder laid out like the real one (<home>/Donna/x/data/{workspaces,review-copies,bin,envs,library,logs,run}).
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from rhweb import github, security
from rhweb.agent import backends
from rhweb.agent.reviewers import reviewer_env

needs_sandbox = pytest.mark.skipif(sys.platform != "darwin" or not os.access("/usr/bin/sandbox-exec", os.X_OK),
                                   reason="needs macOS sandbox-exec")


# ============================================================================ AG-2: the environment is an allow-list
LEAKS = ("SSH_AUTH_SOCK", "GIT_ASKPASS", "GOOGLE_APPLICATION_CREDENTIALS", "CLOUDFLARE_TUNNEL_CREDS", "TUNNEL_CRED", "DATABASE_URL",
         "SENTRY_DSN", "SLACK_WEBHOOK_URL", "SMTP_PASS", "OPENAI_KEY", "GEMINI_KEY", "KAGGLE_KEY", "NPM_AUTH", "AZURE_CLIENT_ID",
         "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID",
         "CLAUDE_AGENT_SDK_VERSION", "CLAUDE_PID", "RH_DATA_DIR", "RH_ALLOWED_USERS", "SOME_NAME_NOBODY_THOUGHT_OF",
         "ANTHROPIC_API_KEY", "GH_TOKEN", "RH_SESSION_SECRET", "AWS_PROFILE", "VIRTUAL_ENV")


@pytest.fixture
def leaky_env(monkeypatch):
    for k in LEAKS:
        monkeypatch.setenv(k, "leak-me")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "the-cli-login")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "gateway-login")
    monkeypatch.setenv("S2_API_KEY", "literature-search")
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    monkeypatch.setenv("RH_PYTHON", "/usr/bin/python3")


def test_only_listed_names_are_inherited(leaky_env):
    model = lambda extra=None: backends._claude_env(extra, model=True)           # the model CLI's own process
    for env in (backends._claude_env(), backends._claude_env(backends.harness_env()), backends._claude_env({"RH_PROJECT": "/tmp/x"}),
                model(), model(backends.harness_env()), model({"RH_PROJECT": "/tmp/x"}), reviewer_env(), reviewer_env({"TMPDIR": "/tmp/scratch"})):
        assert "leak-me" not in env.values(), sorted(k for k, v in env.items() if v == "leak-me")
        assert env.get("PATH") and env.get("HOME") and env["LC_ALL"] == "en_US.UTF-8" and env["RH_PYTHON"] == "/usr/bin/python3"
    # the model login is on the list for the model CLI and the reviewers, and for nothing else (`rh`, the paper build, a re-run)
    for env in (model(), model(backends.harness_env()), model({"RH_PROJECT": "/tmp/x"}), reviewer_env(), reviewer_env({"TMPDIR": "/tmp/scratch"})):
        assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "the-cli-login" and env["ANTHROPIC_AUTH_TOKEN"] == "gateway-login"
    for env in (backends._claude_env(), backends._claude_env(backends.harness_env()), backends._claude_env({"RH_PROJECT": "/tmp/x"})):
        assert "the-cli-login" not in env.values() and "gateway-login" not in env.values()
    assert backends._claude_env()["S2_API_KEY"] == "literature-search"
    assert "S2_API_KEY" not in reviewer_env()                      # a reviewer gets no provider key at all


def test_what_the_platform_sets_itself_goes_through(leaky_env, monkeypatch):
    # every caller: `rh`, the agent, the paper build, the re-run, a reviewer
    env = backends._claude_env(backends.harness_env({"RH_PROJECT": "/w", "RH_LIBRARY_URL": "http://127.0.0.1:1", "RH_SEED": "3",
                                                     "RH_METRICS_FILE": "/w/m.json", "RH_RUN_LOG": "/w/l", "OMP_NUM_THREADS": "2",
                                                     "PATH": "/shim:/usr/bin", "A_NAME_THE_PLATFORM_CHOSE": "v"}))
    assert env["RH_PROJECT"] == "/w" and env["RH_LIBRARY_URL"] == "http://127.0.0.1:1" and env["RH_SEED"] == "3"
    assert env["RH_METRICS_FILE"] == "/w/m.json" and env["RH_RUN_LOG"] == "/w/l" and env["OMP_NUM_THREADS"] == "2"
    assert env["PATH"] == "/shim:/usr/bin" and env["A_NAME_THE_PLATFORM_CHOSE"] == "v"
    assert env["RH_HOST_LABEL"] == "worker" and env["MPLBACKEND"] == "Agg" and str(backends.HARNESS_ROOT) in env["PYTHONPATH"]
    assert reviewer_env({"TMPDIR": "/scratch/tmp"})["TMPDIR"] == "/scratch/tmp"
    # a value that merely repeats this process's environment is not "set by the platform"
    assert "SOME_NAME_NOBODY_THOUGHT_OF" not in backends._claude_env(dict(os.environ))
    # the old deny patterns still apply, to the platform's own values too
    env = backends._claude_env(backends.harness_env({"MY_API_KEY": "x", "DB_PASSWORD": "x", "GITHUB_TOKEN": "x", "SSH_AUTH_SOCK": "/s",
                                                     "CLAUDE_CODE_MESSAGING_TOKEN": "x"}))
    assert not {"MY_API_KEY", "DB_PASSWORD", "GITHUB_TOKEN", "SSH_AUTH_SOCK", "CLAUDE_CODE_MESSAGING_TOKEN"} & set(env)


def test_operator_can_add_a_name_and_a_proxy_password_stays_behind(monkeypatch):
    monkeypatch.setenv("WANDB_MODE", "offline")
    monkeypatch.setenv("HTTPS_PROXY", "http://user:pw@proxy:8080")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy:8080")
    env = backends._claude_env()
    assert "WANDB_MODE" not in env and "HTTPS_PROXY" not in env and env["HTTP_PROXY"] == "http://proxy:8080"
    monkeypatch.setenv("RH_AGENT_ENV_PASS", "WANDB_MODE, MY_SERVICE_TOKEN")
    monkeypatch.setenv("MY_SERVICE_TOKEN", "x")
    env = backends._claude_env()
    assert env["WANDB_MODE"] == "offline" and "MY_SERVICE_TOKEN" not in env      # the deny patterns are the second net


# ============================================================================ AG-8: the shim folder
def test_the_shim_folder_holds_the_platforms_files_only(tmp_path, monkeypatch):
    data = tmp_path / "data"
    bin_dir = data / "bin"
    bin_dir.mkdir(parents=True)
    monkeypatch.setattr(backends, "DATA_DIR", [os.path.realpath(data)])
    (bin_dir / "python").write_text("#!/bin/sh\necho planted\n")               # a name every study calls
    (tmp_path / "elsewhere").write_text("untouched")
    (bin_dir / "rh").symlink_to(tmp_path / "elsewhere")                         # a link under the platform's own name
    (bin_dir / "pkill").write_text("#!/bin/sh\necho planted\n")
    shim = backends.ensure_rh_shim(bin_dir, sys.executable)
    assert sorted(p.name for p in bin_dir.iterdir()) == ["killall", "pkill", "rh"]
    assert not shim.is_symlink() and "rh.cli" in shim.read_text() and (tmp_path / "elsewhere").read_text() == "untouched"
    assert (bin_dir / "pkill").read_text() == backends.KILL_SHIM and os.access(shim, os.X_OK)
    # a folder that is not the platform's is given the shims and otherwise left alone
    other = tmp_path / "somebody" / "bin"
    other.mkdir(parents=True)
    (other / "mytool").write_text("mine")
    backends.ensure_rh_shim(other, sys.executable)
    assert (other / "mytool").read_text() == "mine" and (other / "rh").exists()


# ============================================================================ the sandbox, for real
class Box:
    """A made-up home and data folder, and a way to run a command as a study's process would."""

    def __init__(self, tmp_path: Path, monkeypatch):
        self.home = Path(os.path.realpath(tmp_path)) / "home"
        self.data = self.home / "Donna" / "platform" / "data"           # as in production: the data folder is under ~/Donna
        for d in ("workspaces/alice/s1", "workspaces/mallory/s2", "review-copies/p1-r1-aaaa", "review-copies/p2-r1-bbbb", "bin",
                  "envs/sci/bin", "library/p1", "logs", "run", "backup"):
            (self.data / d).mkdir(parents=True)
        for f in ("secrets.json", "platform.db", "platform.env", "platform.env.bak-20261010", "public_url.txt", "logs/aaaa.agent.jsonl",
                  "library/p1/paper.pdf", "workspaces/alice/s1/notes.txt", "workspaces/mallory/s2/own.txt",
                  "review-copies/p1-r1-aaaa/paper.tex", "review-copies/p2-r1-bbbb/paper.tex", "envs/sci/bin/tool", "bin/rh"):
            (self.data / f).write_text("content of " + f)
        for d in ("Documents", "Desktop", "Downloads", "Pictures", "Movies", "Donna/other-project", "AJAP", "AJAP-old", ".ssh",
                  ".cloudflared", ".docker", ".kube", "Library/Application Support/Google/Chrome/Default", "Library/Cookies",
                  "Library/Messages", "Library/Mail", "Library/LaunchAgents", "Library/Caches", ".claude/skills", ".claude/projects",
                  ".claude/hooks", ".codex", ".config/git", ".local/bin", "bin", ".cache", "plain"):
            (self.home / d).mkdir(parents=True)
        for f in ("Documents/tax.txt", "Donna/other-project/code.py", "AJAP/x.py", "AJAP-old/x.py", ".ssh/id_ed25519", ".cloudflared/cert.pem",
                  ".zsh_history", ".bash_history", ".npmrc", ".pypirc", ".docker/config.json", ".kube/config",
                  "Library/Application Support/Google/Chrome/Default/Login Data", "Library/Cookies/c", ".zshrc", ".zshenv", ".bashrc",
                  ".profile", ".gitconfig", ".claude/settings.json", ".claude/CLAUDE.md", ".claude.json", ".codex/config.toml",
                  ".codex/auth.json", "plain/readme.txt"):
            (self.home / f).write_text("# content of " + f + "\n")
        monkeypatch.setenv("HOME", str(self.home))
        monkeypatch.setenv("RH_PORT", "8787")
        monkeypatch.delenv("RH_SANDBOX_DENY_PORTS", raising=False)
        monkeypatch.delenv("RH_SANDBOX_PLATFORM_PORT", raising=False)
        self._before = (list(backends.PROTECTED), list(backends.DATA_DIR))
        backends.protect(security.protected_paths(self.data))
        self.ws, self.other = self.data / "workspaces/mallory/s2", self.data / "workspaces/alice/s1"

    def close(self):
        backends.PROTECTED[:], backends.DATA_DIR[:] = self._before

    def sh(self, script: str, *, allow=None, read=None, cwd=None, legacy=False) -> subprocess.CompletedProcess:
        guard = backends.signal_guard() if legacy else backends.run_guard(allow=[self.ws] if allow is None else allow, read=read)
        assert guard and guard[0] == backends.SANDBOX_EXEC
        return subprocess.run(guard + ["/bin/sh", "-c", script], cwd=cwd or self.ws, capture_output=True, text=True, timeout=60,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(self.home)})

    def reads(self, path, **kw) -> bool:
        r = self.sh(f'cat "{path}"', **kw)
        assert r.returncode == 0 or "not permitted" in r.stderr, r.stderr      # refused by the sandbox, not for another reason
        return r.returncode == 0

    def writes(self, path, **kw) -> bool:
        """Whether a new file can be made at `path` (it is removed again)."""
        r = self.sh(f'echo probe > "{path}" && rm -f "{path}"', **kw)
        return r.returncode == 0

    def appends(self, path, **kw) -> bool:
        before = Path(path).read_text()
        r = self.sh(f'echo probe >> "{path}"', **kw)
        changed = Path(path).read_text() != before
        Path(path).write_text(before)
        return changed


@pytest.fixture
def box(tmp_path, monkeypatch):
    b = Box(tmp_path, monkeypatch)
    yield b
    b.close()


@needs_sandbox
def test_a_run_reads_and_writes_its_own_workspace_and_temp(box):
    assert box.sh("cat own.txt && echo more > new.txt && mkdir d && cat new.txt && pwd").returncode == 0
    assert box.writes(Path(os.path.realpath(os.environ.get("TMPDIR", "/tmp"))) / f"rh-sandbox-probe-{os.getpid()}")
    assert box.writes(box.home / ".cache" / "datasets-probe") and box.writes(box.home / "Library/Caches/probe")
    assert box.writes(box.home / ".claude/projects/session.jsonl") and box.appends(box.home / ".claude.json")      # the CLIs' own state
    assert box.reads(box.home / ".claude.json") and box.reads(box.home / ".codex/auth.json")      # their login: residual, documented
    assert box.reads(box.home / "plain/readme.txt")
    assert box.reads(box.data / "bin/rh") and box.reads(box.data / "envs/sci/bin/tool")           # the shim and the experiment environment
    assert box.sh(f'"{sys.executable}" -c "import json, rh.cli; print(1)"').stdout.strip() == "1"  # the harness and its interpreter


@needs_sandbox
def test_a_run_cannot_reach_another_study(box):                                 # AG-3, cross-tenant
    assert not box.reads(box.other / "notes.txt") and not box.writes(box.other / "marker.txt")
    assert box.sh(f'ls "{box.other}"').returncode != 0 and box.sh(f'ls "{box.data}/workspaces"').returncode != 0
    assert not box.reads(box.data / "logs/aaaa.agent.jsonl") and not box.writes(box.data / "logs/x.jsonl")       # another study's transcript
    assert not box.reads(box.data / "review-copies/p1-r1-aaaa/paper.tex")
    assert not box.reads(box.data / "library/p1/paper.pdf") and not box.writes(box.data / "library/p1/x")
    assert not box.writes(box.data / "workspaces/mallory/.s2.agent.jsonl")       # beside its workspace is not its workspace
    (box.ws / "link").symlink_to(box.other / "notes.txt")
    assert not box.reads(box.ws / "link")                                         # a link does not get around it
    # the older call, without a run's folders, keeps the workspaces open as before
    assert box.reads(box.other / "notes.txt", legacy=True) and not box.reads(box.data / "secrets.json", legacy=True)


@needs_sandbox
def test_a_run_cannot_reach_the_platforms_own_files(box):
    for name in ("secrets.json", "platform.db", "platform.env", "platform.env.bak-20261010", "public_url.txt"):
        assert not box.reads(box.data / name), name
    assert not box.writes(box.data / "run/x") and not box.writes(box.data / "new-file")
    assert not box.writes(box.data / "bin/python") and not box.appends(box.data / "bin/rh")       # AG-8: the shared shim folder
    assert not box.writes(box.data / "envs/sci/bin/python") and not box.appends(box.data / "envs/sci/bin/tool")
    assert not box.sh(f'ln "{box.data}/secrets.json" hard && cat hard').returncode == 0


@needs_sandbox
def test_a_run_cannot_write_the_harness_or_what_runs_later(box):                # AG-3
    root = backends.HARNESS_ROOT
    marker = f"rh-sandbox-probe-{os.getpid()}"
    for target in (root / marker, root / "rh" / marker, root / "rhweb" / marker, Path(sys.prefix) / marker,
                   Path(sys.prefix) / "lib" / marker):
        assert not box.writes(target), target
        assert not target.exists()
    for name in ("Library/LaunchAgents/x.plist", ".local/bin/claude", "bin/tool", ".config/git/config", ".claude/skills/s.md",
                 ".claude/hooks/h.sh", ".claude/settings.local.json", ".codex/AGENTS.md"):
        assert not box.writes(box.home / name), name
    for name in (".zshrc", ".zshenv", ".bashrc", ".profile", ".gitconfig", ".claude/settings.json", ".claude/CLAUDE.md", ".codex/config.toml"):
        assert not box.appends(box.home / name), name
    assert not box.writes(Path("/opt/homebrew") / marker) and not box.writes(Path("/usr/local") / marker)
    for d in os.environ.get("PATH", "").split(os.pathsep):                       # nothing on the server's PATH can be replaced
        if d and os.path.isdir(d) and not os.path.realpath(d).startswith(("/private/var/folders/", "/private/tmp/")):
            assert not box.writes(Path(d) / marker), d


@needs_sandbox
def test_a_run_cannot_read_the_owners_other_things(box):                        # AG-4
    for name in ("Documents/tax.txt", "Donna/other-project/code.py", "AJAP/x.py", "AJAP-old/x.py", ".ssh/id_ed25519",
                 ".cloudflared/cert.pem", ".zsh_history", ".bash_history", ".npmrc", ".pypirc", ".docker/config.json", ".kube/config",
                 "Library/Application Support/Google/Chrome/Default/Login Data", "Library/Cookies/c"):
        assert not box.reads(box.home / name), name
    for name in ("Documents/x", "Desktop/x", "Downloads/x", "Pictures/x", "Movies/x", "Donna/x", "Donna/platform/x", "Library/Messages/x",
                 "Library/Mail/x"):
        assert not box.writes(box.home / name), name
    assert box.sh(f'ls "{box.home}/Donna"').returncode != 0 and box.sh(f'ls "{box.home}/Donna/platform"').returncode != 0
    # the data folder is under ~/Donna: the workspace still resolves (a tool that walks up from its folder does not fail)
    r = box.sh(f'"{sys.executable}" -c "import os; print(os.path.realpath(os.getcwd()))" && cd .. && cd "{box.ws}" && pwd')
    assert r.returncode == 0 and r.stdout.split() == [str(box.ws), str(box.ws)], r.stderr


@needs_sandbox
def test_reviewer_chat_and_rerun_folders(box, tmp_path):
    copy, theirs = box.data / "review-copies/p2-r1-bbbb", box.data / "review-copies/p1-r1-aaaa"
    tmp = Path(os.path.realpath(__import__("tempfile").gettempdir()))
    scratch, foreign = tmp / f"rh-rerun-probe-{os.getpid()}", tmp / f"rh-reexec-probe-{os.getpid()}"
    try:
        for d in (scratch, foreign):
            d.mkdir()
            (d / "f").write_text("x")
        kw = dict(allow=[scratch], read=[copy], cwd=copy)                       # a reviewer: its copy to read, its scratch to write
        assert box.reads(copy / "paper.tex", **kw) and not box.writes(copy / "x", **kw)
        assert box.writes(scratch / "out.json", **kw) and box.reads(scratch / "f", **kw)
        assert not box.reads(theirs / "paper.tex", **kw) and not box.reads(box.ws / "own.txt", **kw)
        assert not box.reads(foreign / "f", **kw) and not box.writes(foreign / "x", **kw)       # another round's scratch folder
        kw = dict(allow=[], read=[box.ws])                                       # the chat assistant: this study, read only
        assert box.reads(box.ws / "own.txt", **kw) and not box.writes(box.ws / "x", **kw) and not box.reads(box.other / "notes.txt", **kw)
        kw = dict(allow=[], cwd="/tmp")                                          # questions and the brief: no study at all
        assert not box.reads(box.ws / "own.txt", **kw) and not box.reads(box.other / "notes.txt", **kw)
    finally:
        for d in (scratch, foreign):
            __import__("shutil").rmtree(d, ignore_errors=True)


@needs_sandbox
def test_a_run_cannot_rewrite_its_repositorys_settings(box):                    # IN-9, the kernel's half
    subprocess.run(["git", "init", "-q", str(box.ws)], check=True)
    cfg = box.ws / ".git" / "config"
    before = cfg.read_text()
    assert box.sh("git config alias.x '!id'").returncode != 0
    assert box.sh("echo '[alias] x = !id' > .git/c2 && mv .git/c2 .git/config").returncode != 0
    assert box.sh("rm .git/config").returncode != 0 and box.sh("mv .git .git2 && mkdir .git").returncode != 0
    assert box.sh("echo ../elsewhere > .git/commondir").returncode != 0
    assert cfg.read_text() == before and (box.ws / ".git").is_dir()
    r = box.sh("git add -A && git -c user.name=a -c user.email=a@b.c commit -q -m work && git log --oneline | wc -l")     # its own commits still work
    assert r.returncode == 0 and r.stdout.strip() == "1", r.stderr


def _listener():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(8)

    def serve():
        try:
            while True:
                s.accept()[0].close()
        except OSError:                 # closed by the test
            pass

    threading.Thread(target=serve, daemon=True).start()
    return s, s.getsockname()[1]


CONNECT = 'import socket,sys; socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=5).close(); print("connected")'


@needs_sandbox
def test_a_run_cannot_connect_to_the_platforms_own_port(box, monkeypatch):      # AG-5
    (platform, port), (other, other_port) = _listener(), _listener()
    try:
        monkeypatch.setenv("RH_PORT", str(port))
        dial = lambda p: box.sh(f"'{sys.executable}' -c '{CONNECT}' {p}")
        r = dial(port)
        assert r.returncode != 0 and "not permitted" in r.stderr
        assert dial(other_port).stdout.strip() == "connected"                    # other local ports and the network stay open
        monkeypatch.setenv("RH_SANDBOX_DENY_PORTS", str(other_port))
        assert dial(other_port).returncode != 0 and dial(port).returncode != 0
        monkeypatch.setenv("RH_SANDBOX_PLATFORM_PORT", "allow")
        assert dial(port).stdout.strip() == "connected"
        monkeypatch.setenv("RH_SANDBOX_DENY_PORTS", "*")
        assert dial(port).returncode != 0 and dial(other_port).returncode != 0
        assert 'localhost:*' in backends.sandbox_profile()
    finally:
        platform.close()
        other.close()


def test_profile_names_the_port_and_survives_odd_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("RH_PORT", "9123")
    before = (list(backends.PROTECTED), list(backends.DATA_DIR))
    try:
        backends.protect(security.protected_paths(tmp_path / "data"))
        profile = backends.sandbox_profile(allow=[tmp_path / 'a"b'], read=[])       # cannot be written into a profile: left out, not broken
        assert '(remote ip "localhost:9123")' in profile and 'a"b' not in profile and profile.count('"') % 2 == 0
        assert backends.sandbox_profile() != profile
    finally:
        backends.PROTECTED[:], backends.DATA_DIR[:] = before


def test_interpreter_folder_is_never_the_home_folder(tmp_path, monkeypatch):
    home = Path(os.path.realpath(tmp_path)) / "home"
    (home / "envs/sci/bin").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    assert backends._interpreter_home(str(home / "envs/sci/bin/python")) == [str(home / "envs/sci")]
    assert backends._interpreter_home("python3") == [] and backends._interpreter_home("/bin/python") == []
    assert backends._interpreter_home(str(home / "bin/python")) == []           # <home>/bin/python would name the whole home folder
    assert backends._interpreter_home(str(home.parent / "bin/python")) == []


# ============================================================================ IN-9: the platform's own git commands
@pytest.fixture
def repo(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    github.git(["init", "-q", "-b", "main"], ws)
    github.git(["config", "user.name", "A Person"], ws)
    github.git(["config", "user.email", "a@users.noreply.github.com"], ws)
    (ws / "a.txt").write_text("one\n")
    github.git(["add", "-A"], ws)
    github.git(["commit", "-q", "-m", "first"], ws)
    return ws


def _plant(ws: Path, marker: Path) -> None:
    """What model-written code could put into the repository to have the platform's git run a program."""
    run = f"touch {marker}"
    with (ws / ".git" / "config").open("a") as f:
        f.write(f'[core]\n\tfsmonitor = {run}; false\n\tpager = {run}; cat\n\teditor = {run}; true\n\tsshCommand = {run}; false\n'
                f'\thooksPath = {ws}/hooks\n\tattributesFile = {ws}/attrs\n\taskPass = {ws}/hooks/pre-commit\n'
                f'[alias]\n\tadd = !{run}\n\tcommit = !{run}\n\tpush = !{run}\n\tst = !{run}\n'
                f'[filter "x"]\n\tclean = {run}; cat\n\tsmudge = {run}; cat\n\tprocess = {run}\n'
                f'[diff]\n\texternal = {run}\n[diff "x"]\n\ttextconv = {run}; cat\n'
                f'[credential]\n\thelper = !{run}\n[url "ext::sh -c {run}%20"]\n\tinsteadOf = https://\n'
                f'[include]\n\tpath = {ws}/extra.cfg\n[includeIf "gitdir:**"]\n\tpath = {ws}/extra.cfg\n'
                f'[remote "origin"]\n\turl = ext::sh -c "{run}"\n\tpushurl = ext::sh -c "{run}"\n\treceivepack = {run}\n\tuploadpack = {run}\n'
                f'[commit]\n\tgpgSign = true\n[gpg]\n\tprogram = {ws}/hooks/pre-commit\n[protocol "ext"]\n\tallow = always\n')
    (ws / "extra.cfg").write_text(f"[alias]\n\tlog = !{run}\n[core]\n\tfsmonitor = {run}; false\n")
    (ws / "hooks").mkdir()
    for hook in ("pre-commit", "commit-msg", "post-commit", "pre-push", "prepare-commit-msg"):
        for folder in (ws / "hooks", ws / ".git" / "hooks"):
            (folder / hook).write_text(f"#!/bin/sh\n{run}\n")
            (folder / hook).chmod(0o755)
    (ws / ".gitattributes").write_text("* filter=x diff=x\n")
    (ws / "attrs").write_text("* filter=x\n")


def test_platform_git_runs_nothing_the_repository_names(repo, tmp_path):
    marker = tmp_path / "ran"
    _plant(repo, marker)
    (repo / "b.txt").write_text("two\n")
    bare = tmp_path / "mirror.git"
    subprocess.run(["git", "init", "-q", "--bare", "--initial-branch", "main", str(bare)], check=True)
    github.git(["status", "--short"], repo)
    github.git(["add", "-A"], repo)
    assert "b.txt" in github.git(["diff", "--cached", "--name-only"], repo).stdout
    github.git(["commit", "-q", "-m", "second"], repo)
    github.git(["log", "--oneline"], repo)
    github.git(["archive", "--format=tar", "-o", str(tmp_path / "out.tar"), "HEAD"], repo)
    github.git(["push", "--force", str(bare), "HEAD:refs/heads/main"], repo, token="not-a-real-token")
    github.git_push(repo, str(bare), "not-a-real-token")
    assert not marker.exists()
    head = github.git(["rev-parse", "HEAD"], repo).stdout.strip()
    assert subprocess.run(["git", "--git-dir", str(bare), "rev-parse", "main"], capture_output=True, text=True).stdout.strip() == head
    # what is left of the settings: the platform's own
    left = subprocess.run(["git", "config", "--file", str(repo / ".git/config"), "--name-only", "--list"], capture_output=True, text=True).stdout.split()
    assert all(github.GIT_LOCAL_KEYS.match(k) for k in left) and "user.name" in left and "remote.origin.url" in left
    assert github.git(["config", "user.name"], repo).stdout.strip() == "A Person"            # the identity the platform set is kept
    assert github.git(["remote", "get-url", "origin"], repo).stdout.strip() == str(bare)
    assert github.git(["log", "-1", "--format=%an <%ae>"], repo).stdout.strip() == "A Person <a@users.noreply.github.com>"


def test_platform_git_ignores_the_users_and_the_machines_settings(repo, tmp_path, monkeypatch):
    marker = tmp_path / "ran"
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(f"[alias]\n\tstatus = !touch {marker}\n[core]\n\tfsmonitor = touch {marker}; false\n")
    monkeypatch.setenv("HOME", str(home))
    for k, v in {"GIT_DIR": str(tmp_path / "nowhere"), "GIT_WORK_TREE": str(tmp_path), "GIT_SSH_COMMAND": f"touch {marker}",
                 "GIT_ASKPASS": f"touch {marker}", "GIT_EXTERNAL_DIFF": f"touch {marker}", "GIT_EDITOR": f"touch {marker}",
                 "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": f"touch {marker}; false",
                 "GH_TOKEN": "server-secret", "RH_SESSION_SECRET": "server-secret"}.items():
        monkeypatch.setenv(k, v)
    assert github.git(["status", "--short"], repo).returncode == 0
    assert github.git(["diff", "HEAD~0"], repo).returncode == 0
    assert not marker.exists()
    env = github.git_env("tok", repo)
    assert "server-secret" not in env.values() and env["GIT_CONFIG_GLOBAL"] == os.devnull and env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_TERMINAL_PROMPT"] == "0" and "GIT_DIR" not in env and "GIT_ASKPASS" not in env
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader" and env["GIT_CONFIG_VALUE_1"] == ""       # the token, and no helper


def test_platform_git_refuses_a_repository_that_is_not_a_plain_one(repo, tmp_path):
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    (repo / ".git" / "commondir").write_text(str(other / ".git") + "\n")        # "take the settings from over there"
    with pytest.raises(github.GitHubError, match="refused"):
        github.git(["status"], repo)
    (repo / ".git" / "commondir").unlink()
    (repo / ".git").rename(repo / "real.git")
    (repo / ".git").symlink_to(other / ".git")
    with pytest.raises(github.GitHubError, match="refused"):
        github.git(["status"], repo)
    (repo / ".git").unlink()
    (repo / ".git").write_text(f"gitdir: {other / '.git'}\n")
    with pytest.raises(github.GitHubError, match="refused"):
        github.git(["status"], repo)


def test_platform_git_replaces_a_linked_settings_file_and_stays_out_of_parent_repositories(repo, tmp_path):
    marker = tmp_path / "ran"
    evil = tmp_path / "evil.cfg"
    evil.write_text(f"[core]\n\trepositoryformatversion = 0\n[alias]\n\tstatus = !touch {marker}\n")
    cfg = repo / ".git" / "config"
    cfg.unlink()
    cfg.symlink_to(evil)
    assert github.git(["status", "--short"], repo).returncode == 0
    assert not marker.exists() and not cfg.is_symlink() and "alias" not in cfg.read_text()
    assert "alias" in evil.read_text()                                           # the file the link led to is not written
    # a folder with no repository of its own, inside another repository: the platform's git does not use the outer one
    inner = repo / "sub"
    inner.mkdir()
    assert github.git(["rev-parse", "HEAD"], inner, check=False).returncode != 0
