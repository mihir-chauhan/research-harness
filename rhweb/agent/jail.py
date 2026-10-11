"""The process guard on Linux: every guarded command runs as a Unix user of its own (docs/AGENTS_CLOUD.md).

macOS has `sandbox-exec` (backends.signal_guard). A container has neither that nor, on a managed host, the
right to make namespaces. What it does have, when the server runs as root inside it, is the oldest boundary
there is: a process may signal, trace and open only what its user may. So the launcher in this file

  1. gives the command a user id nobody else has: the id that already owns the first `--own` directory (a
     study keeps its id for life, so the platform's own calls and the agent meet in one jail), or the next
     unused one from a counter on the data disk. Ids are never handed out twice;
  2. hands the `--own` directories to that id (never through a link) and closes them to everyone else;
  3. makes a private home and temp directory for it under a root-only folder;
  4. sets limits (processes, file size, open files, no core files, lower priority), drops every group and
     capability, forbids regaining privilege (no_new_privs), and starts the command;
  5. watches the memory and disk the jail uses and stops all of it past the limit;
  6. when the command ends, and no other command shares the jail, kills whatever still runs under the id
     and removes the home.

What this gives: no signal, no ptrace, no /proc/<pid>/environ and no file of another study or of the
platform. What it does not give: a network boundary, a hard memory limit (the watch is a poll), or
protection from a kernel bug. `selfcheck()` proves the first list on the host at start; the model backend
refuses to run where it fails.

    python -m rhweb.agent.jail [--own DIR]... [--codex-auth] -- command [args...]
    python -m rhweb.agent.jail --selfcheck
"""
from __future__ import annotations

import ctypes
import fcntl
import json
import os
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HARNESS_ROOT = Path(__file__).resolve().parents[2]
UID_BASE = 200_000                  # jail ids start here; nothing in the image has an id this high
UID_SPAN = 2_000_000_000            # ids are not reused, so the range is simply large
PR_SET_NO_NEW_PRIVS = 38
MB = 1024 * 1024


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def enabled() -> bool:
    """Whether guarded commands on this host go through the jail: Linux, the server is root, not switched off."""
    return sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0 and os.environ.get("RH_JAIL", "1") != "0"


def prefix() -> list[str]:
    """Command prefix that runs what follows in a jail. `with_own` adds the directories it may write."""
    return [sys.executable, "-P", "-m", "rhweb.agent.jail", "--"]


def is_prefix(guard: list[str]) -> bool:
    return guard[-4:] == prefix()[-4:] if len(guard) >= 4 else False


def with_own(guard: list[str], own=(), *, codex_auth: bool = False) -> list[str]:
    """`guard` with the jail told which directories belong to it. Any other guard (sandbox-exec, none) is returned as is."""
    if not is_prefix(guard):
        return guard
    extra: list[str] = []
    for p in own:
        if p:
            extra += ["--own", str(p)]
    if codex_auth:
        extra.append("--codex-auth")
    return guard[:-1] + extra + ["--"]


# ------------------------------------------------------------------ where things live
def data_dir() -> Path:
    return Path(os.environ.get("RH_DATA_DIR") or HARNESS_ROOT / "data").expanduser()


def state_dir() -> Path:
    """The id counter. On the data disk: the ids it handed out own files there, so it must outlive the container."""
    return Path(os.environ.get("RH_JAIL_STATE") or data_dir() / "jail")


def homes_dir() -> Path:
    """Homes and locks. Root-only parent, so no jail can prepare a path the launcher is about to create."""
    return Path(os.environ.get("RH_JAIL_HOMES") or "/run/stemma-jail")


def codex_auth_file() -> Path:
    """The Codex login the platform keeps (root-only). A jail that runs `codex` gets a copy in its own home."""
    return Path(os.environ.get("RH_CODEX_AUTH") or data_dir() / "agent-auth" / "codex" / "auth.json")


def in_range(uid: int) -> bool:
    return UID_BASE <= uid < UID_BASE + UID_SPAN


# ------------------------------------------------------------------ ids
def next_uid() -> int:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    with open(d / "next_uid", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        try:
            cur = int(f.read().strip() or UID_BASE)
        except ValueError:
            cur = UID_BASE
        cur = max(cur, UID_BASE)
        f.seek(0)
        f.truncate()
        f.write(f"{cur + 1}\n")
        f.flush()
        os.fsync(f.fileno())
    return cur


def uid_for(own: list[Path]) -> int:
    """The id that already owns the first directory, when it is a jail id; else a new one."""
    for p in own:
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode) and in_range(st.st_uid):
            return st.st_uid
        break
    return next_uid()


def adopt(top: Path, uid: int) -> None:
    """Give the tree under `top` to `uid` and close it to everyone else. A jailed process may be running in
    it, so every step works on directory handles: a path swapped for a link cannot send a chown elsewhere.
    Files with a second name somewhere (hard links) are left alone: the other name may not be ours to give."""
    top = Path(top)
    st = os.lstat(top)
    if not stat.S_ISDIR(st.st_mode):
        raise SystemExit(f"jail: --own must be a directory, not a link or a file: {top}")
    for _root, dirs, files, dirfd in os.fwalk(top, follow_symlinks=False):
        for name in dirs + files:
            try:
                s = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
                if s.st_uid == uid and s.st_gid == uid:
                    continue
                if stat.S_ISREG(s.st_mode) and s.st_nlink > 1:
                    continue
                os.chown(name, uid, uid, dir_fd=dirfd, follow_symlinks=False)
            except OSError:
                continue
    fd = os.open(top, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchown(fd, uid, uid)
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)


def _open_way(top: Path) -> None:
    """The folders between the studies' root and one study: passable for the study's user and not listable,
    so no study learns the names of the others (workspaces/<account>/<study>)."""
    try:
        root = Path(os.path.realpath(data_dir() / "workspaces"))
        rel = top.relative_to(root)
    except (ValueError, OSError):
        return
    for d in [root, *[root.joinpath(*rel.parts[:i]) for i in range(1, len(rel.parts))]]:
        try:
            os.chmod(d, 0o711)
        except OSError:
            pass


# ------------------------------------------------------------------ processes of one id
def pids_of(uid: int) -> list[int]:
    out = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                if os.stat(f"/proc/{name}").st_uid == uid:
                    out.append(int(name))
            except OSError:
                pass
    return out


def kill_all(uid: int) -> None:
    """Stop every process of `uid`. A child that becomes that user sends the signal to "everything I may
    signal", which the kernel does in one step: nothing can fork its way out between two looks at /proc."""
    for _ in range(5):
        if not pids_of(uid):
            return
        pid = os.fork()
        if pid == 0:
            try:
                os.setgroups([])
                os.setresgid(uid, uid, uid)
                os.setresuid(uid, uid, uid)
                os.kill(-1, signal.SIGKILL)
            finally:
                os._exit(0)
        os.waitpid(pid, 0)
        time.sleep(0.2)


def rss_mb(uid: int) -> float:
    total = 0
    for pid in pids_of(uid):
        try:
            with open(f"/proc/{pid}/statm") as f:
                total += int(f.read().split()[1])
        except (OSError, ValueError, IndexError):
            pass
    return total * os.sysconf("SC_PAGE_SIZE") / MB


def tree_mb(paths: list[Path]) -> float:
    total = 0
    for top in paths:
        try:
            for _root, _dirs, files, dirfd in os.fwalk(top, follow_symlinks=False):
                for n in files:
                    try:
                        total += os.stat(n, dir_fd=dirfd, follow_symlinks=False).st_blocks * 512
                    except OSError:
                        pass
        except OSError:
            pass
    return total / MB


# ------------------------------------------------------------------ the launcher
def _limits() -> None:
    def cap(what: int, value: int) -> None:
        try:
            resource.setrlimit(what, (value, value))
        except (ValueError, OSError):
            pass
    cap(resource.RLIMIT_CORE, 0)
    cap(resource.RLIMIT_NPROC, _int_env("RH_JAIL_NPROC", 512))                   # counted per user id: this jail's alone
    cap(resource.RLIMIT_NOFILE, _int_env("RH_JAIL_NOFILE", 4096))
    cap(resource.RLIMIT_FSIZE, _int_env("RH_JAIL_FILE_MB", 4096) * MB)
    try:
        os.nice(_int_env("RH_JAIL_NICE", 5))                                     # the site answers before a study computes
    except OSError:
        pass


def _become(uid: int) -> None:
    os.setgroups([])
    os.setresgid(uid, uid, uid)
    os.setresuid(uid, uid, uid)
    if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(no_new_privs) failed")
    if os.getuid() != uid or os.geteuid() != uid or os.getgroups() not in ([], [uid]):
        raise OSError("the process did not become the jail user")


def _make_home(uid: int) -> Path:
    base = homes_dir()
    base.mkdir(parents=True, exist_ok=True)
    os.chown(base, 0, 0)
    os.chmod(base, 0o711)
    home = base / str(uid)
    for d in (home, home / "tmp"):
        d.mkdir(exist_ok=True)
        os.chown(d, uid, uid)
        os.chmod(d, 0o700)
    return home


def _give_codex_login(home: Path, uid: int) -> None:
    """A copy of the platform's Codex login for this jail. Without one, codex says it is not signed in."""
    src = codex_auth_file()
    dest_dir = home / ".codex"
    dest_dir.mkdir(exist_ok=True)
    os.chown(dest_dir, uid, uid)
    os.chmod(dest_dir, 0o700)
    try:
        data = src.read_bytes()
    except OSError:
        return
    fd = os.open(dest_dir / "auth.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        os.fchown(f.fileno(), uid, uid)


def _take_back_codex_login(home: Path) -> None:
    """Codex renews its login in place. When the jail's copy was renewed (a later `last_refresh`, still the
    shape of a login), the platform keeps the renewed one: the old one may no longer be accepted."""
    src, mine = codex_auth_file(), home / ".codex" / "auth.json"
    try:
        st = os.lstat(mine)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 64 * 1024:
            return
        new = json.loads(mine.read_text())
        old = json.loads(src.read_text())
    except (OSError, ValueError):
        return
    if not isinstance(new, dict) or not isinstance(new.get("tokens"), dict) or not new["tokens"].get("refresh_token"):
        return
    if str(new.get("last_refresh") or "") <= str(old.get("last_refresh") or ""):
        return
    tmp = src.with_suffix(".json.new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(new, f)
    os.replace(tmp, src)


def sweep() -> int:
    """Jails whose launcher is gone without cleaning up (it was killed outright): stop what still runs under
    their ids and remove their homes. A lock nobody holds is the sign. -> how many were cleaned."""
    base, n = homes_dir(), 0
    try:
        names = [x for x in os.listdir(base) if x.endswith(".lock") and x[:-5].isdigit()]
    except OSError:
        return 0
    for name in names:
        uid = int(name[:-5])
        try:
            with open(base / name, "a+") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                kill_all(uid)
                shutil.rmtree(base / str(uid), ignore_errors=True)
                os.unlink(base / name)
                n += 1
        except OSError:
            continue
    return n


def launch(cmd: list[str], own: list[Path], codex_auth: bool = False) -> int:
    if not enabled():
        raise SystemExit("jail: needs Linux and root (and RH_JAIL not 0)")
    own = [Path(os.path.realpath(p)) for p in own]
    base = homes_dir()
    base.mkdir(parents=True, exist_ok=True)
    os.chmod(base, 0o711)
    sweep()
    uid = uid_for(own)
    lock = open(base / f"{uid}.lock", "a+")
    try:                                    # alone in this jail: whatever an earlier command left running goes first
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        kill_all(uid)
    except OSError:
        pass
    fcntl.flock(lock, fcntl.LOCK_SH)
    for p in own:
        if p.exists():
            adopt(p, uid)
            _open_way(p)
    home = _make_home(uid)
    if codex_auth:
        _give_codex_login(home, uid)
    env = {**os.environ, "HOME": str(home), "USER": f"study{uid}", "LOGNAME": f"study{uid}", "XDG_CACHE_HOME": str(home / ".cache"),
           "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local" / "share")}
    env.setdefault("TMPDIR", str(home / "tmp"))
    if codex_auth:
        env["CODEX_HOME"] = str(home / ".codex")
    for k in [k for k in env if k.startswith("RH_JAIL")]:
        env.pop(k)

    child = os.fork()
    if child == 0:
        try:
            _limits()
            _become(uid)
            try:
                os.getcwd()
                os.listdir(".")
            except OSError:
                os.chdir(home)
            os.execvpe(cmd[0], cmd, env)
        except BaseException as e:      # noqa: BLE001 - whatever went wrong, this process must not go on as root
            sys.stderr.write(f"jail: could not start {cmd[0]!r}: {e}\n")
        finally:
            os._exit(127)

    stopped = {"why": ""}

    def forward(signum, _frame):
        try:
            os.kill(child, signum)
        except OSError:
            pass

    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, forward)

    done = threading.Event()

    def watch() -> None:
        mem_cap, disk_cap = _int_env("RH_JAIL_MEM_MB", 3072), _int_env("RH_JAIL_DISK_MB", 4096)
        n = 0
        while not done.wait(2.0):
            n += 1
            if mem_cap and rss_mb(uid) > mem_cap:
                stopped["why"] = f"used more than {mem_cap} MB of memory"
            elif disk_cap and n % 15 == 0 and tree_mb(own + [home]) > disk_cap:
                stopped["why"] = f"wrote more than {disk_cap} MB to disk"
            if stopped["why"]:
                kill_all(uid)
                return

    threading.Thread(target=watch, daemon=True).start()
    while True:
        try:
            _, status = os.waitpid(child, 0)
            break
        except InterruptedError:
            continue
    done.set()
    code = os.waitstatus_to_exitcode(status)
    if stopped["why"]:
        sys.stderr.write(f"jail: the command {stopped['why']} and was stopped\n")
        code = 137
    try:                                    # the last command in this jail: nothing of it stays behind
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        kill_all(uid)
        if codex_auth:
            _take_back_codex_login(home)
        shutil.rmtree(home, ignore_errors=True)
        try:
            os.unlink(base / f"{uid}.lock")
        except OSError:
            pass
    except OSError:
        pass
    return code if code >= 0 else 128 - code


# ------------------------------------------------------------------ proof on this host
def selfcheck(protected: list[str] | None = None) -> dict:
    """Run the claims of this file against the kernel of this host. -> {"ok": bool, "checks": {name: bool}, "notes": [...]}"""
    checks: dict[str, bool] = {}
    notes: list[str] = []
    if not enabled():
        return {"ok": False, "checks": {}, "notes": ["the jail needs Linux and a server that runs as root (RH_JAIL not 0)"]}
    me = [sys.executable, "-P", "-m", "rhweb.agent.jail"]
    env = {**os.environ, "PYTHONPATH": str(HARNESS_ROOT)}
    a = Path(tempfile.mkdtemp(prefix="jailcheck-a-"))
    b = Path(tempfile.mkdtemp(prefix="jailcheck-b-"))
    secret = Path(tempfile.mkdtemp(prefix="jailcheck-root-")) / "secret"
    secret.write_text("platform-only\n")
    os.chmod(secret, 0o600)
    os.chmod(secret.parent, 0o755)                      # the folder is open: the file's own mode is what is tested
    (a / "mine.txt").write_text("study a\n")
    sleeper = None
    try:
        sleeper = subprocess.Popen(me + ["--own", str(a), "--", "/bin/sh", "-c", "echo $$ > pid; export CANARY=jail-a-env; exec sleep 60"],
                                   cwd=a, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if (a / "pid").exists() and (a / "pid").read_text().strip():
                break
            time.sleep(0.1)
        target = (a / "pid").read_text().strip() if (a / "pid").exists() else ""
        uid_a = os.lstat(a).st_uid
        checks["a study gets a user id of its own"] = in_range(uid_a) and bool(target)
        script = (
            f"id -u; "
            f"kill -0 {target} 2>/dev/null && echo SIGNAL-OTHER; "
            f"kill -0 {os.getpid()} 2>/dev/null && echo SIGNAL-PLATFORM; "
            f"cat {a}/mine.txt 2>/dev/null && echo READ-OTHER; "
            f"ls {a} 2>/dev/null && echo LIST-OTHER; "
            f"cat /proc/{target}/environ 2>/dev/null | tr '\\0' '\\n' | grep -q CANARY && echo ENV-OTHER; "
            f"cat /proc/{os.getpid()}/environ >/dev/null 2>&1 && echo ENV-PLATFORM; "
            f"cat {secret} 2>/dev/null && echo READ-PLATFORM; "
            + "".join(f"if [ -d '{p}' ]; then ls '{p}'; else head -c 1 '{p}'; fi >/dev/null 2>&1 && echo PROTECTED-OPEN:{p}; "
                      for p in (protected or []) if os.path.exists(p) and "'" not in p)
            + "echo ok > own.txt && cat own.txt; "
            "echo home=$HOME; touch $HOME/x && echo HOME-WRITABLE; "
            "(sleep 300 &) ; echo started-straggler"
        )
        r = subprocess.run(me + ["--own", str(b), "--", "/bin/sh", "-c", script], cwd=b, env=env, capture_output=True, text=True, timeout=60)
        out = r.stdout
        uid_b = os.lstat(b).st_uid
        checks["two studies get different ids"] = in_range(uid_b) and uid_b != uid_a and out.split("\n", 1)[0].strip() == str(uid_b)
        checks["no signal to another study"] = "SIGNAL-OTHER" not in out
        checks["no signal to the platform"] = "SIGNAL-PLATFORM" not in out
        checks["no file of another study"] = "READ-OTHER" not in out and "LIST-OTHER" not in out
        checks["no environment of another study"] = "ENV-OTHER" not in out
        checks["no environment of the platform"] = "ENV-PLATFORM" not in out
        checks["no file of the platform"] = "READ-PLATFORM" not in out and "PROTECTED-OPEN" not in out
        checks["its own directory and home are writable"] = "ok" in out.splitlines() and "HOME-WRITABLE" in out
        checks["nothing it started outlives it"] = not pids_of(uid_b)
        checks["its home is removed"] = not (homes_dir() / str(uid_b)).exists()
        for line in out.splitlines():
            if line.startswith("PROTECTED-OPEN:"):
                notes.append("a jailed process can open " + line.split(":", 1)[1])
        r2 = subprocess.run(me + ["--", "/bin/sh", "-c", "grep -q 'NoNewPrivs:.1' /proc/self/status && echo NNP; grep -E '^CapEff:\\s+0+$' /proc/self/status >/dev/null && echo NOCAPS"],
                            env=env, capture_output=True, text=True, timeout=30)
        checks["privilege cannot be regained"] = "NNP" in r2.stdout and "NOCAPS" in r2.stdout
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        notes.append(f"the check itself failed: {type(e).__name__}: {e}")
        checks["the check ran"] = False
    finally:
        if sleeper is not None:
            sleeper.terminate()
            try:
                sleeper.wait(timeout=10)
            except subprocess.TimeoutExpired:
                sleeper.kill()
        for d in (a, b, secret.parent):
            shutil.rmtree(d, ignore_errors=True)
    return {"ok": bool(checks) and all(checks.values()), "checks": checks, "notes": notes}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--selfcheck"]:
        res = selfcheck()
        for name, ok in res["checks"].items():
            print(("ok    " if ok else "FAIL  ") + name)
        for n in res["notes"]:
            print("note  " + n)
        print("JAIL OK" if res["ok"] else "JAIL NOT OK")
        return 0 if res["ok"] else 1
    own: list[Path] = []
    codex_auth = False
    while argv and argv[0] != "--":
        a = argv.pop(0)
        if a == "--own" and argv:
            own.append(Path(argv.pop(0)))
        elif a == "--codex-auth":
            codex_auth = True
        else:
            raise SystemExit(f"jail: unknown argument {a!r}")
    cmd = argv[1:]
    if not cmd:
        raise SystemExit("jail: no command")
    return launch(cmd, own, codex_auth)


if __name__ == "__main__":
    sys.exit(main())
