"""Work handed to an executor on another machine (docs/EXECUTOR.md).

The site keeps the accounts, the queue and the library. Everything that needs a model CLI or runs
model-written code (the study agent, a revision, the paper build and the re-run check, the reviewers, the
questions and the brief) can instead happen on an executor: a machine that holds the model logins and
nothing of the site's. This module is the site's half.

- A unit of work is a row of `remote_jobs`, with the folder it works on packed next to it.
- The executor calls the site (`/internal/executor/...`, a bearer token); the site never calls the executor.
  So the executor needs no open port and no name.
- The caller (`Remote.call`) waits for the row to finish, passes the executor's progress lines on, and takes
  the folder back. A caller that is gone (the site restarted) finds its job again by `key`.
- An executor that stops calling in loses its jobs after `LEASE_S`: they go back to `queued`, three times at most.

What comes back from an executor was written by a model: it is unpacked as data (no absolute paths, no
links out of the folder, no devices), and the repository history arrives as a git bundle that is fetched,
never as a `.git` folder whose configuration git would obey."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import threading
import time
import uuid
from pathlib import Path

from .db import DB

log = logging.getLogger("rhweb.remote")

SCHEMA = """
CREATE TABLE IF NOT EXISTS remote_jobs (
  id TEXT PRIMARY KEY,
  key TEXT NOT NULL,                    -- what the work is for (run:<study>, review:<paper>:<round>:<seat>): a caller finds its job again by it
  kind TEXT NOT NULL,
  state TEXT NOT NULL,                  -- queued | claimed | done | failed | cancelled
  args TEXT NOT NULL,                   -- JSON
  result TEXT, error TEXT,
  created REAL NOT NULL, claimed REAL, heartbeat REAL, finished REAL,
  attempts INTEGER NOT NULL DEFAULT 0,  -- times an executor took it
  executor TEXT,
  lease TEXT,                           -- names one taking of the job: a worker whose lease is no longer the row's is told to stop
  cancel INTEGER NOT NULL DEFAULT 0,    -- the caller wants it stopped; the executor reads this with every heartbeat
  taken INTEGER NOT NULL DEFAULT 0      -- the caller has the result: the next call with this key is new work
);
CREATE INDEX IF NOT EXISTS remote_jobs_state ON remote_jobs(state, created);
CREATE INDEX IF NOT EXISTS remote_jobs_key ON remote_jobs(key, created);
CREATE TABLE IF NOT EXISTS remote_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL, phase TEXT
);
CREATE INDEX IF NOT EXISTS remote_events_job ON remote_events(job_id, id);
"""
LEASE_S = 90.0              # a claimed job whose executor has said nothing for this long goes back in line
LIGHT = ("clarify", "brief", "chat", "verify")      # short work somebody is waiting for at the other end of a request
LIGHT_WAIT_S = 900.0        # such a job that no executor took in this long is given up, with a reason
MAX_ATTEMPTS = 3
OPEN = ("queued", "claimed")
KEEP_S = 7 * 86400          # finished rows and their folders are removed after this
MAX_MEMBERS = 200_000
SKIP = (".git", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache")


class RemoteError(Exception):
    pass


class RemoteCancelled(RemoteError):
    pass


class Detached(RemoteError):
    """The caller stopped waiting (the site is stopping); the job goes on and is found again by its key."""


# ---------------------------------------------------------------------- the token
def token_hash(token: str) -> str:
    return hashlib.sha256(token.strip().encode()).hexdigest()


def token_ok(settings, presented: str) -> bool:
    """The executor's bearer token against what the site was given: the token itself (`RH_EXECUTOR_TOKEN`) or
    only its SHA-256 (`RH_EXECUTOR_TOKEN_SHA256`), so the site need not hold the secret at all."""
    want = (getattr(settings, "executor_token_sha256", "") or "").strip().lower()
    if not want and getattr(settings, "executor_token", ""):
        want = token_hash(settings.executor_token)
    if not want or not presented or len(presented) < 32:
        return False
    return hmac.compare_digest(want, token_hash(presented))


# ---------------------------------------------------------------------- folders in transit
def _git(args: list[str], cwd: Path, timeout: int = 300) -> subprocess.CompletedProcess:
    """git on a folder whose content a model wrote: no hooks, no configuration but ours, no prompts, no helpers."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
           "GIT_AUTHOR_NAME": "platform", "GIT_AUTHOR_EMAIL": "platform@localhost",
           "GIT_COMMITTER_NAME": "platform", "GIT_COMMITTER_EMAIL": "platform@localhost"}
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "safe.directory=*", "-c", "core.fsmonitor=false",
           "-c", "protocol.allow=never", "-c", "protocol.file.allow=always", "-c", "gc.auto=0",
           "-c", "fetch.fsckObjects=true", "-c", "transfer.fsckObjects=true", *args]
    try:
        return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"git {args[0]} did not finish in {timeout} s")
    except OSError as e:
        return subprocess.CompletedProcess(cmd, 127, "", f"git could not be run: {e}")


def pack(dest: Path, tree: Path | None = None, extra: dict[str, Path] | None = None, *, bundle: bool = True,
         max_mb: int = 2048) -> Path:
    """Write `dest` (a .tar.gz): `tree/` is the folder without its repository, `repo.bundle` the repository's
    history when it has one, and each `extra` folder under its own name. Links are stored as links; nothing is followed."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    total, limit = 0, max_mb * 2**20

    def keep(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
        nonlocal total
        parts = Path(ti.name).parts
        if any(p in SKIP for p in parts[1:]):
            return None
        if not (ti.isreg() or ti.isdir() or ti.issym()):
            return None
        total += ti.size
        if total > limit:
            raise RemoteError(f"the folder is larger than {max_mb} MB: it cannot be handed over")
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = ""
        return ti

    try:
        with tarfile.open(tmp, "w:gz", compresslevel=3) as tar:
            if tree is not None and Path(tree).is_dir():
                tar.add(str(tree), arcname="tree", filter=keep)
                if bundle and (Path(tree) / ".git").exists():
                    b = dest.with_name(dest.name + ".bundle")
                    try:
                        r = _git(["bundle", "create", str(b), "HEAD"], Path(tree))
                        if r.returncode == 0 and b.is_file():
                            tar.add(str(b), arcname="repo.bundle")
                    finally:
                        b.unlink(missing_ok=True)
            for name, folder in (extra or {}).items():
                if folder is not None and Path(folder).is_dir() and name not in ("tree", "repo.bundle"):
                    tar.add(str(folder), arcname=name, filter=keep)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def unpack(src: Path, into: Path, max_mb: int = 2048) -> Path:
    """Unpack what `pack` wrote into the new folder `into`, as data: a member that is absolute, climbs out, links
    out or is a device is refused by `tarfile`'s data filter and fails the whole unpack. So does a folder that
    unpacks to more than `max_mb` (a few megabytes of archive can hold a disk's worth of zeros)."""
    into = Path(into)
    if into.exists():
        shutil.rmtree(into)
    into.mkdir(parents=True)
    try:
        with tarfile.open(src, "r:gz") as tar:
            n, total, limit = 0, 0, int(max_mb) * 2**20
            for ti in tar:
                n += 1
                if n > MAX_MEMBERS:
                    raise RemoteError("the folder has too many files")
                total += max(0, int(ti.size))
                if total > limit:
                    raise RemoteError(f"the folder unpacks to more than {max_mb} MB")
                parts = Path(ti.name).parts
                if ti.name.startswith("/") or ".." in parts:
                    raise RemoteError("the folder names a path outside itself")
                if parts and parts[0] == "repo.bundle" and (len(parts) > 1 or not ti.isreg()):
                    raise RemoteError("the repository history is not a file")
                if any(part.lower() == ".git" for part in parts):       # a repository's own folder never travels: git would obey its configuration
                    raise RemoteError("the folder holds a .git entry")
                tar.extract(ti, into, filter="data")
    except (tarfile.TarError, OSError, EOFError, ValueError) as e:      # (a cut-off or damaged archive ends in EOFError)
        shutil.rmtree(into, ignore_errors=True)
        raise RemoteError(f"the folder that came back could not be unpacked: {type(e).__name__}: {str(e)[:200]}") from e
    except BaseException:
        shutil.rmtree(into, ignore_errors=True)
        raise
    return into


def install(unpacked: Path, workspace: Path) -> None:
    """Make `workspace` what the unpacked hand-over holds: its files, and (when a history came with it) a
    repository of our own making whose HEAD is that history. The old folder is replaced in one rename.

    Whatever fails on the way (a history that cannot be read, a full disk, git not answering), the workspace is as
    it was, with its repository: the history is fetched into the existing repository where it is, nothing but one
    ref is changed in it, and both the ref and the repository's place are put back on failure."""
    tree, bundle = Path(unpacked) / "tree", Path(unpacked) / "repo.bundle"
    if not tree.is_dir():
        raise RemoteError("nothing came back from the executor")
    workspace = Path(workspace)
    old_git = workspace / ".git"
    keep = old_git.is_dir() and not old_git.is_symlink()      # the site's own repository goes on: its remotes, its mirror state
    repo = workspace if keep else tree                          # where git works until the swap
    head = before = ""
    moved = swapped = False
    aside = workspace.with_name(f".{workspace.name}.old-{uuid.uuid4().hex[:8]}")
    try:
        if bundle.is_file():
            if not keep:
                r = _git(["init", "-q", "-b", "main"], tree)
                if r.returncode != 0:
                    raise RemoteError("the study's repository could not be made: " + r.stderr[-200:])
            r = _git(["fetch", "-q", "--no-tags", str(bundle), "HEAD"], repo)
            if r.returncode != 0:
                raise RemoteError("the study's history could not be read: " + r.stderr[-200:])
            new = _git(["rev-parse", "-q", "--verify", "FETCH_HEAD^{commit}"], repo).stdout.strip()
            if not re.fullmatch(r"[0-9a-f]{40,64}", new):
                raise RemoteError("the study's history holds no commit")
            if not keep:
                # the repository's own identity (the study's owner, as the scaffold set it): later commits here are made
                # under it, on a host that has no identity of its own. Two plain values, never a path or a command.
                who = _git(["log", "-1", "--format=%an%n%ae", new], tree).stdout.splitlines()
                name = "".join(ch for ch in (who[0] if who else "") if ch.isprintable())[:100].strip() or "study"
                mail = (who[1] if len(who) > 1 else "").strip()[:200]
                if not re.fullmatch(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,120}", mail):
                    mail = "study@users.noreply.github.com"
                _git(["config", "user.name", name], tree)
                _git(["config", "user.email", mail], tree)
            head = _git(["symbolic-ref", "-q", "--short", "HEAD"], repo).stdout.strip() or "main"
            before = _git(["rev-parse", "-q", "--verify", f"refs/heads/{head}"], repo).stdout.strip()
        if keep:
            shutil.move(str(old_git), str(tree / ".git"))
            moved = True
        if bundle.is_file():
            for args in (["update-ref", f"refs/heads/{head}", new], ["reset", "-q", "--mixed", new]):
                r = _git(args, tree)
                if r.returncode != 0:
                    raise RemoteError("the study's history could not be taken over: " + r.stderr[-200:])
        workspace.parent.mkdir(parents=True, exist_ok=True)
        if workspace.exists():
            os.replace(workspace, aside)
            swapped = True
        os.replace(tree, workspace)
    except BaseException:
        if swapped and not workspace.exists() and aside.exists():
            os.replace(aside, workspace)
        if moved and (tree / ".git").is_dir() and not old_git.exists() and workspace.is_dir():
            if before:                          # the one ref that may have been moved, back where it was
                _git(["update-ref", f"refs/heads/{head}", before], tree)
            shutil.move(str(tree / ".git"), str(old_git))
            if before:
                _git(["reset", "-q", "--mixed", before], workspace)
        raise
    shutil.rmtree(aside, ignore_errors=True)


# ---------------------------------------------------------------------- the site's half
class Remote:
    def __init__(self, db: DB, settings):
        self.db, self.s = db, settings
        self.dir = Path(settings.data_dir) / "remote"
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        with db.conn() as c:
            c.executescript(SCHEMA)
        self.lock = threading.Lock()
        now = time.time()
        # This server was away, not the executors: their leases start again from now. And the short jobs the old
        # process was waiting on have nobody waiting any more (their callers ask again with new ones).
        db.run("UPDATE remote_jobs SET heartbeat=? WHERE state='claimed'", (now,))
        db.run(f"UPDATE remote_jobs SET state='cancelled', finished=?, taken=1 WHERE state='queued' AND kind IN ({','.join('?' * len(LIGHT))})",
               (now, *LIGHT))
        self.last_seen = 0.0                    # when an executor last called in (this process)
        self._looked = 0.0                      # when lost jobs were last looked for
        self.max_mb = int(getattr(settings, "remote_max_mb", 2048))

    # ---- paths
    def in_file(self, job_id: str) -> Path:
        return self.dir / f"{job_id}.in.tar.gz"

    def out_file(self, job_id: str) -> Path:
        return self.dir / f"{job_id}.out.tar.gz"

    # ---- the caller
    def call(self, kind: str, args: dict, *, key: str, tree: Path | None = None, extra: dict[str, Path] | None = None,
             back: Path | None = None, emit=None, cancel: threading.Event | None = None, detach=None,
             timeout_s: float = 7200, on_claim=None) -> dict:
        """Have an executor do `kind` and return its result. `tree` / `extra`: folders that go with the job.
        `back`: the folder that is replaced by what comes back. `emit(kind, message, phase)` gets the executor's
        progress lines. Raises RemoteCancelled (the caller's `cancel` was set and the job stopped), Detached (the
        caller's `detach()` said the site is stopping: the job goes on), RemoteError (it failed).
        `on_claim(when)` is called when an executor takes the job, and again with None when the job goes back in line
        (its executor was lost, or gave it back): work, and what is owed for it, counts from the taking that lasted."""
        job = self._find_or_make(kind, args, key, tree, extra)
        jid, seen, started = job["id"], 0, time.time()
        asked_to_stop, said_waiting, told_claim = 0.0, False, None
        def pass_lines() -> None:
            nonlocal seen
            for ev in self.db.all("SELECT id, kind, message, phase FROM remote_events WHERE job_id=? AND id>? ORDER BY id", (jid, seen)):
                seen = ev["id"]
                if emit:
                    try:
                        emit(ev["kind"], ev["message"], ev["phase"])
                    except Exception:
                        log.exception("a progress line of job %s could not be passed on", jid)

        while True:
            pass_lines()
            job = self.db.one("SELECT * FROM remote_jobs WHERE id=?", (jid,))
            if job is None:
                raise RemoteError("the job is gone")
            if on_claim and job["claimed"] != told_claim:
                told_claim = job["claimed"]
                on_claim(float(told_claim) if told_claim else None)
            if job["state"] in ("done", "failed", "cancelled"):
                pass_lines()                    # the lines sent just before the end (the run's last usage figure among them)
            if job["state"] == "done":
                break
            if job["state"] == "failed":
                try:
                    self._back(jid, back, required=False)   # what a failed run left is still the study: its log and partial work
                finally:
                    self._take(jid)
                raise RemoteError(job["error"] or "the executor could not do it")
            if job["state"] == "cancelled":
                self._take(jid)
                raise RemoteCancelled("cancelled")
            if cancel is not None and cancel.is_set():
                if detach is not None and detach():
                    raise Detached("the site is stopping; the job goes on")
                if not asked_to_stop:
                    asked_to_stop = time.time()
                    # not taken by an executor yet: it ends here. Taken: the executor reads the flag and stops.
                    if self.db.changed("UPDATE remote_jobs SET state='cancelled', finished=?, cancel=1 WHERE id=? AND state='queued'",
                                       (time.time(), jid)) == 0:
                        self.db.run("UPDATE remote_jobs SET cancel=1 WHERE id=?", (jid,))
                elif time.time() - asked_to_stop > LEASE_S:      # the executor never answered: stopped as far as the site is concerned
                    self.db.run("UPDATE remote_jobs SET state='cancelled', finished=? WHERE id=? AND state IN ('queued','claimed')",
                                (time.time(), jid))
            elif timeout_s and job["state"] == "claimed" and time.time() - float(job["claimed"] or started) > timeout_s:
                # the limit counts from when an executor took it: waiting for an executor is not the job's fault
                self.db.run("UPDATE remote_jobs SET cancel=1 WHERE id=?", (jid,))
                self.db.run("UPDATE remote_jobs SET state='failed', error=?, finished=? WHERE id=? AND state='claimed'",
                            (f"no result within {int(timeout_s // 60)} minutes", time.time(), jid))
            elif kind in LIGHT and job["state"] == "queued" and not job["attempts"] and time.time() - float(job["created"]) > LIGHT_WAIT_S:
                # nobody is there to do it, and somebody is waiting for the answer: say so instead of waiting for ever
                if self.db.changed("UPDATE remote_jobs SET state='failed', error=?, finished=? WHERE id=? AND state='queued'",
                                   (f"no machine took this within {int(LIGHT_WAIT_S // 60)} minutes; try again in a while", time.time(), jid)) == 0:
                    continue
            else:
                self.requeue_lost()
                if emit and not said_waiting and job["state"] == "queued" and time.time() - started > 60:
                    said_waiting = True
                    try:
                        emit("log", "Waiting for a machine to take this work", None)
                    except Exception:
                        pass
            time.sleep(0.25 if time.time() - started < 5 else 1.0)
        try:
            result = json.loads(job["result"] or "{}")
        except ValueError:
            result = {}
        try:
            self._back(jid, back, required=True)
        finally:
            self._take(jid)
        return result

    def _back(self, jid: str, back: Path | None, *, required: bool) -> None:
        """Take the folder the executor sent for this job, if the caller wants one."""
        if back is None:
            return
        out = self.out_file(jid)
        if not out.is_file():
            if required:
                raise RemoteError("the executor finished without sending the folder back")
            return
        stage = self.dir / f"{jid}.unpacked"
        try:
            install(unpack(out, stage, self.max_mb), Path(back))
        except Exception as e:
            if required:
                raise e if isinstance(e, RemoteError) else RemoteError(f"the folder that came back could not be taken: {type(e).__name__}") from e
            log.warning("job %s: the folder of the failed run could not be taken (%s)", jid, type(e).__name__)
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    def _open(self, kind: str, key: str) -> dict | None:
        job = self.db.one("SELECT * FROM remote_jobs WHERE key=? AND taken=0 AND state IN ('queued','claimed','done') "
                          "ORDER BY created DESC LIMIT 1", (key,))
        return job if job is not None and job["kind"] == kind else None

    def _find_or_make(self, kind: str, args: dict, key: str, tree, extra) -> dict:
        job = self._open(kind, key)
        if job is not None:
            return job
        jid = uuid.uuid4().hex
        if tree is not None or extra:           # packed before the lock is taken: a large folder must not hold up the executors' claims
            pack(self.in_file(jid), Path(tree) if tree is not None else None, extra, max_mb=self.max_mb)
        with self.lock:
            job = self._open(kind, key)         # another caller of this key made it meanwhile
            if job is not None:
                self.in_file(jid).unlink(missing_ok=True)
                return job
            self.db.run("INSERT INTO remote_jobs(id, key, kind, state, args, created) VALUES (?,?,?,?,?,?)",
                        (jid, key, kind, "queued", json.dumps(args), time.time()))
            return self.db.one("SELECT * FROM remote_jobs WHERE id=?", (jid,))

    def _take(self, jid: str) -> None:
        self.db.run("UPDATE remote_jobs SET taken=1 WHERE id=?", (jid,))
        self.db.run("DELETE FROM remote_events WHERE job_id=?", (jid,))        # passed on already; the study's own log has them
        for f in (self.in_file(jid), self.out_file(jid)):
            f.unlink(missing_ok=True)

    def open_job(self, key: str) -> dict | None:
        """The job of this key that is still on its way, if any (a caller that restarted asks before starting over)."""
        return self.db.one("SELECT * FROM remote_jobs WHERE key=? AND taken=0 AND state IN ('queued','claimed','done') "
                           "ORDER BY created DESC LIMIT 1", (key,))

    # ---- housekeeping
    def requeue_lost(self, now: float | None = None) -> int:
        """Jobs whose executor went quiet: back in line, or failed after `MAX_ATTEMPTS`. Every waiting caller and every
        claim asks; the table is looked at once in a while (a given `now` always looks: tests, and a caller that knows)."""
        if now is None:
            if time.time() - self._looked < min(5.0, LEASE_S / 6):
                return 0
            self._looked = time.time()
        now = time.time() if now is None else now
        n = self.db.changed("UPDATE remote_jobs SET state='failed', finished=?, error='the executor was lost while working on this, "
                            "three times' WHERE state='claimed' AND heartbeat < ? AND attempts >= ?", (now, now - LEASE_S, MAX_ATTEMPTS))
        n += self.db.changed("UPDATE remote_jobs SET state='queued', executor=NULL, lease=NULL, claimed=NULL WHERE state='claimed' AND heartbeat < ?", (now - LEASE_S,))
        return n

    def sweep(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        for r in self.db.all("SELECT id FROM remote_jobs WHERE state NOT IN ('queued','claimed') AND finished < ?", (now - KEEP_S,)):
            for f in (self.in_file(r["id"]), self.out_file(r["id"])):
                f.unlink(missing_ok=True)
            self.db.run("DELETE FROM remote_events WHERE job_id=?", (r["id"],))
            self.db.run("DELETE FROM remote_jobs WHERE id=?", (r["id"],))

    def status(self) -> dict:
        rows = self.db.all("SELECT state, COUNT(*) AS n FROM remote_jobs WHERE state IN ('queued','claimed') GROUP BY state")
        n = {r["state"]: r["n"] for r in rows}
        beat = self.db.one("SELECT MAX(heartbeat) AS t FROM remote_jobs")["t"] or 0.0
        seen = max(self.last_seen, float(beat))
        return {"waiting": n.get("queued", 0), "working": n.get("claimed", 0),
                "executor_seen_seconds_ago": round(time.time() - seen) if seen else None,
                "connected": bool(seen and time.time() - seen < LEASE_S)}

    # ---- the executor's side of the table (called by the routes in rhweb/app.py)
    def claim(self, executor: str, kinds: list[str] | None = None) -> dict | None:
        """The oldest waiting job goes to `executor`, under a lease of its own. None when nothing waits."""
        self.last_seen = time.time()
        self.requeue_lost()
        with self.lock:
            sql, args = "SELECT * FROM remote_jobs WHERE state='queued' AND cancel=0", []
            if kinds:
                sql += f" AND kind IN ({','.join('?' * len(kinds))})"
                args += list(kinds)
            job = self.db.one(sql + " ORDER BY created, id LIMIT 1", tuple(args))
            if job is None:
                return None
            now, lease = time.time(), secrets.token_hex(12)
            if self.db.changed("UPDATE remote_jobs SET state='claimed', claimed=?, heartbeat=?, executor=?, lease=?, attempts=attempts+1 "
                               "WHERE id=? AND state='queued'", (now, now, executor[:80], lease, job["id"])) != 1:
                return None
        return {"id": job["id"], "kind": job["kind"], "args": json.loads(job["args"]), "has_folder": self.in_file(job["id"]).is_file(),
                "attempt": int(job["attempts"] or 0) + 1, "lease": lease}

    def owns(self, jid: str, lease: str) -> bool:
        """Is `lease` the job's current taking. A worker that lost the job (its lease ran out, and the job was taken
        again, by another machine or by its own) holds an old lease and is told to stop."""
        job = self.db.one("SELECT state, lease FROM remote_jobs WHERE id=?", (jid,))
        return bool(job and job["state"] == "claimed" and lease and job["lease"] and hmac.compare_digest(str(job["lease"]), str(lease)))

    def beat(self, jid: str, lease: str, events: list | None = None) -> dict | None:
        """The worker is alive and says what happened since. Returns {"cancel": bool}, or None when the job is no
        longer its (it was taken again, or it ended): the worker stops working on it."""
        self.last_seen = time.time()
        if not self.owns(jid, lease):
            return None
        if self.db.changed("UPDATE remote_jobs SET heartbeat=? WHERE id=? AND state='claimed' AND lease=?", (time.time(), jid, lease)) != 1:
            return None
        for ev in (events or [])[:200]:
            if isinstance(ev, dict) and ev.get("message"):
                self.db.run("INSERT INTO remote_events(job_id, kind, message, phase) VALUES (?,?,?,?)",
                            (jid, str(ev.get("kind") or "log")[:20], str(ev["message"])[:4000], (str(ev["phase"])[:40] if ev.get("phase") else None)))
        job = self.db.one("SELECT cancel, key, args FROM remote_jobs WHERE id=?", (jid,))
        out = {"cancel": bool(job and job["cancel"])}
        try:
            swarming = bool(json.loads(job["args"] or "{}").get("swarm")) if job else False
        except (ValueError, TypeError, AttributeError):
            swarming = False
        if job and swarming and str(job["key"]).startswith("run:"):     # the owner's directions for the study's research swarm
            try:
                from . import swarm
                steer = swarm.take_steer(self.db, str(job["key"]).split(":", 1)[1])
            except Exception:
                log.exception("the swarm directions of job %s could not be read", jid)
                steer = []
            if steer:
                out["steer"] = steer
            try:                                # the kill switch reaches a swarm on an executor in its next heartbeat
                from . import swarm
                if swarm.halted(self.db):
                    out["swarm_halt"] = True
            except Exception:
                log.exception("the swarm switch could not be read for job %s", jid)
                out["swarm_halt"] = True
        return out

    def release(self, jid: str, lease: str) -> bool:
        """The worker gives the job back untouched (its machine is stopping): it is in line again at once, and this
        taking does not count as an attempt."""
        self.last_seen = time.time()
        return self.db.changed("UPDATE remote_jobs SET state='queued', executor=NULL, lease=NULL, claimed=NULL, attempts=MAX(0, attempts-1) "
                               "WHERE id=? AND state='claimed' AND lease=?", (jid, str(lease or ""))) == 1

    def finish(self, jid: str, lease: str, ok: bool, result: dict | None, error: str = "") -> bool:
        self.last_seen = time.time()
        if not self.owns(jid, lease):
            return False
        job = self.db.one("SELECT cancel FROM remote_jobs WHERE id=?", (jid,))
        state = "done" if ok else ("cancelled" if job and job["cancel"] else "failed")
        return self.db.changed("UPDATE remote_jobs SET state=?, result=?, error=?, finished=? WHERE id=? AND state='claimed' AND lease=?",
                               (state, json.dumps(result or {}), (error or "")[:2000] or None, time.time(), jid, lease)) == 1
