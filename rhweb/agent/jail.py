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
     and removes the home. Signals go through a helper that has the jail's id as its effective id only: a
     managed container gives root no CAP_KILL, and the jail cannot signal the helper back.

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
import re
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from contextlib import contextmanager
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


def required() -> bool:
    """A host where the jail is the only guard there could be: Linux with the server as root. If it is switched
    off there (RH_JAIL=0, or the self-check failed), commands that would have run in it are refused, not run as root."""
    return sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0


def unguarded_ok() -> bool:
    return os.environ.get("RH_ALLOW_UNGUARDED") == "1"


# What the launcher reads for itself: where the data disk (and so its id counter) is, the kept Codex login, its limits.
# The environment of a guarded command is a short list of names that leaves these out (backends._claude_env), so they
# travel with the launcher's own command, and the launcher takes them out before it starts the command (`launch`).
LAUNCHER_ENV = re.compile(r"^(RH_JAIL|RH_JAIL_(?!ARGV$)[A-Z_]+|RH_DATA_DIR|RH_CODEX_AUTH)$")


def prefix() -> list[str]:
    """Command prefix that runs what follows in a jail. `with_own` adds the directories it may write."""
    # -I: the launcher is root; nothing in the caller's environment (PYTHONPATH and the like) chooses what it imports
    mine = [f"{k}={v}" for k, v in sorted(os.environ.items()) if LAUNCHER_ENV.match(k)]
    return ([shutil.which("env") or "/usr/bin/env", *mine] if mine else []) + [sys.executable, "-I", "-m", "rhweb.agent.jail", "--"]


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


def claude_token_file() -> Path:
    """The Claude login the platform keeps: the long-lived token `claude setup-token` prints, in a file only the
    server's user can read (`rhweb agents claude-login` writes it). It reaches the model CLI's own process as
    CLAUDE_CODE_OAUTH_TOKEN and nothing else (rhweb/agent/backends.py, `_claude_env`)."""
    return Path(os.environ.get("RH_CLAUDE_TOKEN_FILE") or data_dir() / "agent-auth" / "claude" / "oauth_token")


def stored_claude_token() -> str:
    """That token, or "" when there is none or the file is not one the server made for itself (a link, another
    user's file, readable by others)."""
    f = claude_token_file()
    try:
        st = os.lstat(f)
        import stat as _stat
        if not _stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077 or st.st_size > 4096:
            return ""
        return f.read_text().strip()
    except OSError:
        return ""


def codex_auth_file() -> Path:
    """The Codex login the platform keeps (root-only). A jail that runs `codex` gets a copy in its own home."""
    return Path(os.environ.get("RH_CODEX_AUTH") or data_dir() / "agent-auth" / "codex" / "auth.json")


def in_range(uid: int) -> bool:
    return UID_BASE <= uid < UID_BASE + UID_SPAN


# ------------------------------------------------------------------ ids
def _highest_owner() -> int:
    """The highest jail id that owns a study on the data disk (0 when there is none)."""
    top = 0
    root = data_dir() / "workspaces"
    try:
        for account in os.scandir(root):
            if not account.is_dir(follow_symlinks=False):
                continue
            for study in os.scandir(account.path):
                uid = study.stat(follow_symlinks=False).st_uid
                if in_range(uid):
                    top = max(top, uid)
    except OSError:
        pass
    return top


def next_uid() -> int:
    """The next id nobody has had. The counter is replaced as a whole file, never edited. A counter that cannot
    be read is not guessed at: an id handed out twice would let a new study into an old one's files. A counter
    that is missing (a new disk, or a restored one) starts above every id that owns a study there."""
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    counter = d / "next_uid"
    with open(d / "next_uid.lock", "a+") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        try:
            text = counter.read_text().strip()
        except FileNotFoundError:
            text = ""
        if text:
            try:
                cur = int(text)
            except ValueError:
                raise SystemExit(f"jail: the id counter {counter} is damaged ({text[:40]!r}); studies are refused until it is repaired") from None
            if not in_range(cur):
                raise SystemExit(f"jail: the id counter {counter} holds {cur}, outside the jail's range")
        else:
            cur = UID_BASE
        cur = max(cur, _highest_owner() + 1)
        tmp = d / "next_uid.new"
        with open(tmp, "w") as f:
            f.write(f"{cur + 1}\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, counter)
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
def _uid_of(pid: str) -> int | None:
    """The real user id of a process. From `status`, which anyone may read: the folder /proc/<pid> itself is
    root's for a process the kernel closed to its user (the model CLIs, mode 0711)."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("Uid:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def pids_of(uid: int) -> list[int]:
    return [int(n) for n in os.listdir("/proc") if n.isdigit() and _uid_of(n) == uid]


def _kill_if_still(pid: int, uid: int, sig: int) -> None:
    """Signal `pid` only while it is still a process of `uid`. The signaller's real id is root's, so a number
    that passed to a platform process since the listing must not be signalled. (A frozen process keeps its number.)"""
    try:
        if _uid_of(str(pid)) == uid:
            os.kill(pid, sig)
    except OSError:
        pass


def _as_signaller(uid: int, fn) -> bool:
    """Run `fn` in a child that may signal the processes of `uid` and that they cannot signal back.

    A managed container gives root no CAP_KILL, so root cannot signal another user's process: the child takes
    `uid` as its effective id only. Its real and saved ids stay root's, and the kernel lets a process signal
    another only when the sender's id matches the target's real or saved id. -> whether `fn` returned true."""
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            os.setresuid(0, uid, 0)
            code = 0 if fn() else 1
        except BaseException:      # noqa: BLE001
            code = 1
        finally:
            os._exit(code)
    end = time.time() + 15
    while time.time() < end:
        try:
            done, status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return False
        if done:
            return os.waitstatus_to_exitcode(status) == 0
        time.sleep(0.02)
    try:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
    except OSError:
        pass
    return False


def signal_all(uid: int, sig: int) -> None:
    def send() -> bool:
        for p in pids_of(uid):
            _kill_if_still(p, uid, sig)
        return True
    _as_signaller(uid, send)


def kill_all(uid: int) -> bool:
    """Stop every process of `uid`: freeze what is there (so nothing forks while it is being counted), kill
    it, look again. The process limit bounds how many there can be. -> whether none is left."""
    def sweep_once() -> bool:
        for _ in range(200):
            pids = pids_of(uid)
            if not pids:
                return True
            for sig in (signal.SIGSTOP, signal.SIGKILL):
                for p in pids:
                    _kill_if_still(p, uid, sig)
            time.sleep(0.02)
        return not pids_of(uid)
    if not pids_of(uid):
        return True
    return _as_signaller(uid, sweep_once) and not pids_of(uid)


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


# ------------------------------------------------------------------ the platform's own file work in a study's directory
_fs = threading.local()


def claim(top, *, new_id: bool = False) -> int | None:
    """Make `top` a jail's directory now, by running a command that does nothing in it: the id it has, or a new
    one (`new_id`: always a new one, for a copy of a study's files that must stop being the study's).
    -> the id, or None where there is no jail."""
    if not enabled():
        return None
    guard = with_own(prefix(), [top])
    try:
        r = subprocess.run(guard[:-1] + (["--new-id"] if new_id else []) + ["--", "true"], capture_output=True, text=True, timeout=120)
    except subprocess.SubprocessError as e:
        raise OSError(f"jail: could not hand over {top}: {type(e).__name__}") from None
    if r.returncode != 0:
        raise OSError(f"jail: could not hand over {top}: {(r.stderr or r.stdout).strip()[-200:]}")
    return os.lstat(top).st_uid


@contextmanager
def as_owner(top):
    """Inside the block, this thread opens, creates, renames and removes files as the user who owns the study
    directory `top`, not as root (the kernel's per-thread filesystem id). The platform writes a few files into
    a study's directory itself; that directory is the study's to arrange, links included, and a write through
    a planted link then fails on the study's own permissions instead of landing wherever root may write.

    No effect where there is no jail, or while the directory is still root's (nothing of a study has run in it).
    Start no process and touch no platform file (the database, the library) inside the block."""
    if not enabled() or getattr(_fs, "depth", 0):
        _fs.depth = getattr(_fs, "depth", 0) + (1 if enabled() else 0)
        try:
            yield
        finally:
            if enabled():
                _fs.depth -= 1
        return
    try:
        uid = os.lstat(top).st_uid
    except OSError:
        uid = 0
    if not in_range(uid):
        yield
        return
    libc = ctypes.CDLL(None, use_errno=True)
    libc.setfsgid(uid)
    libc.setfsuid(uid)
    if libc.setfsuid(-1) != uid:                # asking for an impossible id returns the current one
        libc.setfsuid(0)
        libc.setfsgid(0)
        raise OSError("jail: this thread could not take the study's filesystem id")
    _fs.depth = 1
    try:
        yield
    finally:
        _fs.depth = 0
        libc.setfsuid(0)
        libc.setfsgid(0)
        if libc.setfsuid(-1) != 0:             # a thread that stayed a study's user must not go on serving the platform
            os._exit(70)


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


def _own_dir(parent_fd: int, name: str, uid: int) -> int:
    """A directory `name` under the open directory `parent_fd`, owned by `uid` and closed to others; returns
    it open. The jail's user owns its home, so anything in it may have been replaced by a link: the entry is
    opened without following one, and it is the opened directory that is handed over, never a path."""
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        st = os.fstat(fd)
        if st.st_uid not in (0, uid):
            raise OSError(f"{name} belongs to someone else")
        os.fchown(fd, uid, uid)
        os.fchmod(fd, 0o700)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _make_home(uid: int, codex_auth: bool) -> Path:
    base = homes_dir()
    base_fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        home_fd = _own_dir(base_fd, str(uid), uid)          # the parent is root-only: this entry is the launcher's own
        try:
            os.close(_own_dir(home_fd, "tmp", uid))
            if codex_auth:
                codex_fd = _own_dir(home_fd, ".codex", uid)
                try:
                    _give_codex_login(codex_fd, uid)
                finally:
                    os.close(codex_fd)
        finally:
            os.close(home_fd)
    finally:
        os.close(base_fd)
    return base / str(uid)


def _give_codex_login(codex_fd: int, uid: int) -> None:
    """A copy of the platform's Codex login for this jail, as a new file in the opened directory. Without
    one, codex says it is not signed in."""
    try:
        data = codex_auth_file().read_bytes()
    except OSError:
        return
    try:
        os.unlink("auth.json", dir_fd=codex_fd)
    except OSError:
        pass
    fd = os.open("auth.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=codex_fd)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        os.fchown(f.fileno(), uid, uid)


def _account(login: dict) -> str:
    return str((login.get("tokens") or {}).get("account_id") or "") if isinstance(login.get("tokens"), dict) else ""


def _take_back_codex_login(home: Path) -> None:
    """Codex renews its login in place. When the jail's copy was renewed (a later `last_refresh`, the same
    account, still the shape of a login), the platform keeps the renewed one: the old one may no longer be
    accepted. The copy is read through handles, as a plain file: it is the jail's to replace with anything."""
    src = codex_auth_file()
    try:
        dfd = os.open(home / ".codex", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open("auth.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
        finally:
            os.close(dfd)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > 64 * 1024:
                return
            new = json.loads(f.read().decode("utf-8", "replace"))
        old = json.loads(src.read_text())
    except (OSError, ValueError):
        return
    if not isinstance(new, dict) or not isinstance(old, dict) or not isinstance(new.get("tokens"), dict) or not new["tokens"].get("refresh_token"):
        return
    if _account(new) != _account(old):
        return
    if str(new.get("last_refresh") or "") <= str(old.get("last_refresh") or ""):
        return
    tmp = src.with_suffix(f".json.{os.getpid()}.new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(new, f)
    os.replace(tmp, src)


def _lock(uid: int):
    """The jail's lock file, open, and still the file of that name (a launcher that finished may have
    removed the one that was opened a moment ago)."""
    path = homes_dir() / f"{uid}.lock"
    while True:
        f = open(path, "a+")
        try:
            if os.fstat(f.fileno()).st_ino == os.stat(path).st_ino:
                return f
        except OSError:
            pass
        f.close()


def _still_named(f, uid: int) -> bool:
    try:
        return os.fstat(f.fileno()).st_ino == os.stat(homes_dir() / f"{uid}.lock").st_ino
    except OSError:
        return False


def sweep() -> int:
    """Jails whose launcher is gone without cleaning up (it was killed outright): stop what still runs under
    their ids and remove their homes. A lock nobody holds is the sign. A jail whose processes cannot be
    stopped keeps its lock file, so it is tried again. -> how many were cleaned."""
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
                if not _still_named(f, uid):
                    continue
                if kill_all(uid):
                    shutil.rmtree(base / str(uid), ignore_errors=True)
                    os.unlink(base / name)
                    n += 1
        except OSError:
            continue
    return n


def launch(cmd: list[str], own: list[Path], codex_auth: bool = False, new_id: bool = False) -> int:
    if not enabled():
        raise SystemExit("jail: needs Linux and root (and RH_JAIL not 0)")
    warnings.simplefilter("ignore", DeprecationWarning)      # fork from a process with a watch thread: said once per fork otherwise
    own = [Path(os.path.abspath(p)) for p in own]            # as given: a link is refused by `adopt`, never followed
    base = homes_dir()
    base.mkdir(parents=True, exist_ok=True)
    os.chown(base, 0, 0)
    os.chmod(base, 0o711)
    sweep()
    with open(base / "adopt.lock", "a+") as gate:           # one launcher at a time chooses an id and hands directories over:
        fcntl.flock(gate, fcntl.LOCK_EX)                     # two first commands on one new study must end up in one jail
        uid = next_uid() if new_id else uid_for(own)        # new_id: a copy of a study's files that must not stay the study's
        for p in own:
            if p.exists() or p.is_symlink():
                adopt(p, uid)
                _open_way(p)
    while True:
        lock = _lock(uid)
        try:                                # alone in this jail: whatever an earlier command left running goes first
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            kill_all(uid)
        except OSError:
            pass
        fcntl.flock(lock, fcntl.LOCK_SH)
        if _still_named(lock, uid):
            break
        lock.close()
    home = _make_home(uid, codex_auth)
    env = {**os.environ, "HOME": str(home), "USER": f"study{uid}", "LOGNAME": f"study{uid}", "XDG_CACHE_HOME": str(home / ".cache"),
           "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local" / "share")}
    env.setdefault("TMPDIR", str(home / "tmp"))
    if codex_auth:
        env["CODEX_HOME"] = str(home / ".codex")
    for k in [k for k in env if k.startswith("RH_JAIL") or LAUNCHER_ENV.match(k)]:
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
    asked = {"sig": 0, "at": 0.0}

    def on_signal(signum, _frame):          # the platform stops a run by signalling this launcher's process group
        if not asked["sig"]:
            asked["sig"], asked["at"] = signum, time.time()

    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, on_signal)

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
                return

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    forwarded = False
    while True:
        try:
            finished, status = os.waitpid(child, os.WNOHANG)
        except InterruptedError:
            continue
        if finished:
            break
        if stopped["why"]:
            kill_all(uid)
        elif asked["sig"] and not forwarded:        # pass the request on to everything in the jail, as its user may
            signal_all(uid, asked["sig"])
            forwarded = True
        elif asked["sig"] and time.time() - asked["at"] > 3.0:
            kill_all(uid)                           # it was asked; now it is stopped
        time.sleep(0.05)
    done.set()
    watcher.join(timeout=5)
    code = os.waitstatus_to_exitcode(status)
    if stopped["why"]:
        sys.stderr.write(f"jail: the command {stopped['why']} and was stopped\n")
        code = 137
    try:                                    # the last command in this jail: nothing of it stays behind
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        clean = kill_all(uid)
        if codex_auth:
            _take_back_codex_login(home)
        if clean:
            shutil.rmtree(home, ignore_errors=True)
            try:
                os.unlink(base / f"{uid}.lock")
            except OSError:
                pass
        else:                               # the lock file stays: the next launcher's sweep tries again
            sys.stderr.write(f"jail: processes of user {uid} could not be stopped\n")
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
    me = [sys.executable, "-I", "-m", "rhweb.agent.jail"]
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
        try:        # without it, a study could give a second name to a file that is not its own and have it handed over
            checks["hard links to other users' files are refused"] = Path("/proc/sys/fs/protected_hardlinks").read_text().strip() == "1"
        except OSError:
            checks["hard links to other users' files are refused"] = False
        stopper = subprocess.Popen(me + ["--", "/bin/sh", "-c", "trap '' TERM; (trap '' TERM; sleep 120) & sleep 120"], env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5)
        stopper.terminate()                 # what the platform does on a time limit or a person's stop
        try:
            stopper.wait(timeout=20)
            checks["a run that ignores a stop request is stopped"] = True
        except subprocess.TimeoutExpired:
            stopper.kill()
            checks["a run that ignores a stop request is stopped"] = False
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
    if argv[:1] != ["--hidden"]:
        # Every user can list every process with its arguments, and these name a study's folder. Start again with
        # them in the environment, which only root can read; the window in which they showed is this line.
        os.execve(sys.executable, [sys.executable, "-I", "-m", "rhweb.agent.jail", "--hidden"],
                  {**os.environ, "RH_JAIL_ARGV": json.dumps(argv)})        # -I: PYTHON* in it is for the command, not for this launcher
    try:
        argv = [str(a) for a in json.loads(os.environ.pop("RH_JAIL_ARGV", "[]"))]
    except ValueError:
        argv = []
    own: list[Path] = []
    codex_auth = new_id = False
    while argv and argv[0] != "--":
        a = argv.pop(0)
        if a == "--own" and argv:
            own.append(Path(argv.pop(0)))
        elif a == "--codex-auth":
            codex_auth = True
        elif a == "--new-id":
            new_id = True
        else:
            raise SystemExit(f"jail: unknown argument {a!r}")
    cmd = argv[1:]
    if not cmd:
        raise SystemExit("jail: no command")
    return launch(cmd, own, codex_auth, new_id)


if __name__ == "__main__":
    sys.exit(main())
