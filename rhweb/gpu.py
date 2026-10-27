"""GPU jobs: a GPU rented by the second for one command of a paid GPU study (docs/GPU.md).

A study's agent stays on the main server. When it runs an experiment with `rh run` in a GPU study, the command, with
the study's folder, is sent here (`POST /api/gpu/run`, the study's own ticket), and `GpuJobs.run`:

1. checks on the server that the account may (billing.entitlement: Pro or bought credits; compute.check) and the caps:
   GPUs at once per account (Pro: twice) and on the site, and credits per account per UTC day;
2. holds the job's credits in the paid pool, moved from the study's own hold first (Ledger.move_hold): the hold is the
   job's hard cap, `RH_GPU_JOB_CAP` at most, and the job may run only as long as the hold buys (and `RH_GPU_MAX_SECONDS`);
3. starts a box at the provider with that limit as the provider's own timeout (it dies there even if this server does),
   sends the folder in, runs the command, streams its output, fetches `outputs/` and the metrics file back;
4. always tears the box down (finished, failed, stopped, out of time, over its cap, or an error here), then settles the
   hold once: GPU-seconds from launch to teardown x the tier's rate (provider cost x RH_GPU_MARGIN), the rest released.

`reap()` (at start and every minute) tears down any box the provider still has that no running job owns, and ends jobs
whose box outlived its deadline (a restart in the middle). Billing is idempotent: a job is settled under its own hold
key `gpu:<id>` and its row's `settled` flag, so a second settlement (the reaper and the run's own end) charges nothing.
"""
from __future__ import annotations

import base64
import collections
import hashlib
import hmac
import io
import logging
import math
import os
import shlex
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import billing, compute
from .db import DB

log = logging.getLogger("rhweb.gpu")

POLL_S = 2.0
GRACE_S = 120                       # past its deadline by this, a running job is the reaper's
MAX_UPLOAD = 200 * 1024 * 1024      # the study folder sent in (compressed)
MAX_RESULTS = 200 * 1024 * 1024     # what comes back (compressed)
END = ("succeeded", "failed", "timeout", "capped", "cancelled", "reaped")
MODAL_GPU = {"gpu-t4": "T4", "gpu-l4": "L4", "gpu-a100": "A100-80GB", "gpu-h100": "H100"}


class _Ended(Exception):
    """A job that was stopped while its box was starting."""


class GpuRefused(Exception):
    """A GPU job that may not start: `status` is the HTTP answer (402 credits, 403 not paying, 409 closed, 429 a cap)."""

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def ticket(token_key: str, project_id: str) -> str:
    """The study's own ticket for `POST /api/gpu/run` (in the agent's environment as RH_GPU_TICKET)."""
    return hmac.new(f"gpu:{token_key}".encode(), project_id.encode(), hashlib.sha256).hexdigest()


def ticket_ok(token_key: str, project_id: str, given: str) -> bool:
    return bool(token_key and project_id and given) and hmac.compare_digest(ticket(token_key, project_id), str(given))


# ------------------------------------------------------------------ providers
class Provider:
    """One GPU host. `launch` returns the box's id; the box runs `command` in /work with `files` (a .tar.gz) unpacked
    there and dies by itself after `timeout_s`. `logs` returns new output since the last call; `poll` the exit code or
    None while it runs; `results` a .tar.gz of what the command left in /work/outputs and its metrics file; `terminate`
    stops and removes the box (no error when it is gone); `live` lists (box id, job id) of every box still up."""
    name = "base"

    @classmethod
    def configured(cls, settings) -> bool:
        """Its keys are there: a provider named without them opens nothing."""
        return False

    def launch(self, job_id: str, tier: str, image: str, command: list[str], files: bytes, timeout_s: int, env: dict) -> str: ...
    def logs(self, box: str) -> list[str]: ...
    def poll(self, box: str) -> int | None: ...
    def results(self, box: str) -> bytes: ...
    def terminate(self, box: str) -> None: ...
    def live(self) -> list[tuple[str, str]]: ...


class FakeProvider(Provider):
    """A GPU host on this machine for tests and staging: each box is a local process in a temporary folder (no GPU, no
    money). It keeps what was done (`launched`, `terminated`) so a test can check that every box was torn down."""
    name = "fake"

    @classmethod
    def configured(cls, settings) -> bool:      # never on a real site by accident: tests, the mock backend, or said out loud
        return getattr(settings, "agent_backend", "") == "mock" or os.environ.get("RH_GPU_ALLOW_FAKE") == "1"
    boxes: dict = {}
    launched: list = []
    terminated: list = []

    def launch(self, job_id, tier, image, command, files, timeout_s, env):
        box = f"fake-{uuid.uuid4().hex[:10]}"
        work = Path(tempfile.mkdtemp(prefix="gpubox-"))
        with tarfile.open(fileobj=io.BytesIO(files), mode="r:gz") as t:
            t.extractall(work, filter="data")
        (work / "outputs").mkdir(exist_ok=True)
        logf = open(work / ".box.log", "w+")
        proc = subprocess.Popen(command, cwd=work, stdout=logf, stderr=subprocess.STDOUT,
                                env={"PATH": "/usr/bin:/bin:/usr/local/bin", "STEMMA_GPU_TIER": tier, **env})
        self.boxes[box] = {"proc": proc, "work": work, "log": logf, "pos": 0, "job": job_id, "die": time.time() + timeout_s,
                           "metrics": env.get("RH_METRICS_FILE") or "metrics.json"}
        self.launched.append((box, job_id))
        return box

    def logs(self, box):
        b = self.boxes.get(box)
        if not b:
            return []
        if b["proc"].poll() is None and time.time() > b["die"] + 3:
            b["proc"].kill()                    # the provider's own timeout (a moment after ours, as at a real provider)
        b["log"].flush()
        with open(b["work"] / ".box.log") as f:
            f.seek(b["pos"])
            got = f.read()
            b["pos"] = f.tell()
        return got.splitlines()

    def poll(self, box):
        b = self.boxes.get(box)
        return -9 if not b else b["proc"].poll()

    def results(self, box):
        b = self.boxes[box]
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            for p in sorted((b["work"] / "outputs").rglob("*")):
                t.add(p, arcname=str(p.relative_to(b["work"])), recursive=False)
            m = b["work"] / b["metrics"]
            if m.is_file():
                t.add(m, arcname=b["metrics"])
        return buf.getvalue()

    def terminate(self, box):
        b = self.boxes.pop(box, None)
        self.terminated.append(box)
        if b:
            if b["proc"].poll() is None:
                b["proc"].kill()
                b["proc"].wait(5)
            b["log"].close()

    def live(self):
        return [(k, v["job"]) for k, v in self.boxes.items()]


class ModalProvider(Provider):
    """Modal Sandboxes (https://modal.com/docs/guide/sandbox): a container on a GPU billed by the second, with a
    server-side `timeout` that kills it even if this server is gone, and tags the reaper lists boxes by. Keys:
    MODAL_TOKEN_ID / MODAL_TOKEN_SECRET in the server's environment (the agent's environment never has them). The
    folder goes in, and results come out, through the box's stdin/stdout as base64 tar (no volume to clean up)."""
    name = "modal"

    @classmethod
    def configured(cls, settings) -> bool:
        if os.environ.get("MODAL_TOKEN_ID") and os.environ.get("MODAL_TOKEN_SECRET"):
            return True
        return (Path.home() / ".modal.toml").is_file()

    def __init__(self, app_name: str = "stemma-gpu"):
        import modal                        # only on a server that uses it
        self.modal, self.app = modal, modal.App.lookup(app_name, create_if_missing=True)
        self._procs: dict = {}
        self._metrics: dict = {}
        self._lines: dict = {}

    @staticmethod
    def _pump(stream, got) -> None:
        try:
            for line in stream:
                got.append(str(line).rstrip("\n"))     # (a deque: appends and poplefts are thread-safe)
        except Exception:
            pass

    def _sb(self, box):
        return self.modal.Sandbox.from_id(box)

    def launch(self, job_id, tier, image, command, files, timeout_s, env):
        sb = self.modal.Sandbox.create("sleep", "infinity", app=self.app, image=self.modal.Image.from_registry(image),
                                       gpu=MODAL_GPU[tier], timeout=int(timeout_s), workdir="/work",
                                       tags={"stemma_job": job_id}, env=env)
        try:
            p = sb.exec("bash", "-c", "mkdir -p /work/outputs && base64 -d | tar xz -C /work", text=False)
            p.stdin.write(base64.b64encode(files))
            p.stdin.write_eof()
            p.stdin.drain()
            if p.wait() != 0:
                raise RuntimeError("the study folder could not be unpacked in the box")
            proc = self._procs[sb.object_id] = sb.exec(*command, workdir="/work", timeout=int(timeout_s))
            got = self._lines[sb.object_id] = collections.deque(maxlen=20000)
            for stream in (proc.stdout, proc.stderr):    # read beside the job's loop, which never waits on a quiet command
                threading.Thread(target=self._pump, args=(stream, got), daemon=True).start()
            self._metrics[sb.object_id] = env.get("RH_METRICS_FILE") or "metrics.json"
        except BaseException:
            sb.terminate()
            raise
        return sb.object_id

    def logs(self, box):
        got = self._lines.get(box)
        if not got:
            return []
        out = []
        while got:
            out.append(got.popleft())
        return out

    def poll(self, box):
        p = self._procs.get(box)
        if p is not None:
            return p.poll()
        return self._sb(box).poll()

    def results(self, box):
        m = shlex.quote(self._metrics.get(box, "metrics.json"))
        p = self._sb(box).exec("bash", "-c", f"cd /work && tar cz outputs $(ls {m} 2>/dev/null) | head -c {MAX_RESULTS + 1} | base64 -w0", text=True)
        data = p.stdout.read()                  # at most MAX_RESULTS + 1 bytes, base64: cut in the box, not here
        p.wait()
        out = base64.b64decode(data)
        if len(out) > MAX_RESULTS:
            raise RuntimeError("results larger than the limit: keep checkpoints out of outputs/")
        return out

    def terminate(self, box):
        self._procs.pop(box, None)
        self._lines.pop(box, None)
        try:
            self._sb(box).terminate()
        except Exception as e:              # gone already is fine; anything else the reaper retries
            if "not found" not in str(e).lower():
                raise

    def live(self):
        out = []
        for sb in self.modal.Sandbox.list(app_id=self.app.app_id):
            try:
                out.append((sb.object_id, (sb.get_tags() or {}).get("stemma_job", "")))
            except Exception:
                out.append((sb.object_id, ""))
        return out


compute.GPU_BACKENDS.update({"fake": FakeProvider, "modal": ModalProvider})


# ------------------------------------------------------------------ jobs
def _day_start() -> float:
    d = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return d.timestamp()


class GpuJobs:
    def __init__(self, db: DB, settings, ledger: billing.Ledger, provider: Provider | None = None):
        self.db, self.s, self.ledger = db, settings, ledger
        self._provider = provider
        self._lock = threading.Lock()           # the caps are checked and the job row written as one step
        self._mine: set[str] = set()            # jobs this process is running: any other unsettled job is an orphan (a restart)

    @property
    def provider(self) -> Provider:
        if self._provider is None:
            name = (self.s.gpu_backend or "").strip().lower()
            cls = compute.GPU_BACKENDS.get(name)
            if cls is None:
                raise GpuRefused("GPU studies are not open right now.", 409)
            self._provider = cls(self.s.modal_app) if name == "modal" else cls()
        return self._provider

    # --- the gate
    def _admit(self, user_id: int, project_id: str, tier: str, idem: str) -> dict:
        tier = billing.hardware_key(tier)
        if tier == "cpu":
            tier = billing.DEFAULT_GPU
        ent = billing.entitlement(self.db, user_id)
        try:
            compute.check(self.s, ent, "gpu")
        except compute.GpuUnavailable as e:
            raise GpuRefused(str(e), 403 if e.unpaid else 409) from None
        rate = billing.COMPUTE_RATES[tier]["credits_per_hour"]
        with self._lock:
            if idem:
                old = self.db.one("SELECT * FROM gpu_jobs WHERE idem=?", (idem,))
                if old and old["status"] in ("pending", "running"):
                    raise GpuRefused("This GPU job is already running.", 409)     # the same request twice at once: one box
                if old:
                    return old
            mine = self.db.one("SELECT COUNT(*) AS n FROM gpu_jobs WHERE user_id=? AND status IN ('pending','running')", (user_id,))["n"]
            allowed = self.s.gpu_max_per_user * (2 if ent == "pro" else 1)
            if mine >= allowed:
                raise GpuRefused(f"You have {mine} GPU job(s) running, the most at once for your plan. Wait for one to end.", 429)
            total = self.db.one("SELECT COUNT(*) AS n FROM gpu_jobs WHERE status IN ('pending','running')")["n"]
            if total >= self.s.gpu_max_total:
                raise GpuRefused("All of the site's GPUs are busy. Try again in a few minutes.", 429)
            spent = self.db.one("SELECT COALESCE(SUM(CASE WHEN settled=1 THEN charged ELSE hold END), 0) AS c FROM gpu_jobs "
                                "WHERE user_id=? AND created >= ?", (user_id, _day_start()))["c"]
            room = self.s.gpu_user_daily_cap - int(spent)
            by_time = math.ceil(rate * self.s.gpu_max_seconds / 3600)
            hold = min(self.s.gpu_job_cap, room, by_time)
            if hold < 1:
                raise GpuRefused(f"Your GPU spending today has reached its limit ({self.s.gpu_user_daily_cap} credits). It resets at midnight UTC.", 429)
            jid = uuid.uuid4().hex[:16]
            try:
                self.ledger.move_hold(user_id, project_id or "", f"gpu:{jid}", hold)
            except billing.InsufficientCredits as e:
                avail = e.balance
                if avail >= 1:                              # less than the cap: hold what there is (it buys that long)
                    hold = avail
                    self.ledger.move_hold(user_id, project_id or "", f"gpu:{jid}", hold)
                else:
                    raise GpuRefused(e.message("This GPU job"), 402) from None
            max_s = min(float(self.s.gpu_max_seconds), hold * 3600.0 / rate)
            self._mine.add(jid)                 # (before its row exists: the reaper never takes it for an orphan)
            self.db.run("INSERT INTO gpu_jobs(id, user_id, project_id, idem, provider, tier, rate, status, hold, max_seconds, created) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (jid, user_id, project_id, idem or None, self.s.gpu_backend, tier, rate,
                                                           "pending", hold, max_s, time.time()))
        return self.job(jid)

    def job(self, jid: str) -> dict | None:
        return self.db.one("SELECT * FROM gpu_jobs WHERE id=?", (jid,))

    def jobs(self, user_id: int, limit: int = 50) -> list[dict]:
        return self.db.all("SELECT id, project_id, tier, status, created, started, ended, gpu_seconds, charged, hold, exit_code, error "
                           "FROM gpu_jobs WHERE user_id=? ORDER BY created DESC LIMIT ?", (user_id, limit))

    # --- one job, start to end
    def run(self, user_id: int, project_id: str, command: list[str], tier: str, files: bytes, on_line=None,
            idem: str = "", cancel: threading.Event | None = None, env: dict | None = None, stop: threading.Event | None = None) -> dict:
        """Run `command` on a GPU and return {"job", "status", "exit_code", "results" (tar.gz bytes), "charged"}.
        Raises GpuRefused before anything is held or started."""
        if not command or len(files) > MAX_UPLOAD:
            raise GpuRefused("The command is empty or the study folder is too large to send to a GPU.", 413)
        j = self._admit(user_id, project_id, tier, idem)
        if j["status"] != "pending":                   # the same request again: what the first one did
            return {"job": j["id"], "status": j["status"], "exit_code": j["exit_code"], "results": b"", "charged": j["charged"], "repeat": True}
        jid, cancel, say = j["id"], cancel or threading.Event(), on_line or (lambda line: None)
        stop = stop or threading.Event()        # the caller went away (its connection closed): end the job as cancelled
        box, status, code, results, error = None, "failed", None, b"", None
        started = time.time()
        self._mine.add(jid)
        try:
            box = self.provider.launch(jid, j["tier"], self.s.gpu_image, list(command), files,
                                       int(math.ceil(j["max_seconds"])), dict(env or {}))
            started = time.time()
            if not self.db.changed("UPDATE gpu_jobs SET instance=?, status='running', started=?, deadline=?, command=? "
                                   "WHERE id=? AND status='pending' AND settled=0",
                                   (box, started, started + j["max_seconds"], " ".join(command)[:2000], jid)):
                raise _Ended()                  # stopped (or reaped) while the box was starting: tear it down now
            say(f"[gpu] {billing.COMPUTE_RATES[j['tier']]['label']} started (job {jid}); at most {int(j['max_seconds'])} s, {j['hold']} credits")
            while True:
                for line in self.provider.logs(box):
                    say(line)
                code = self.provider.poll(box)
                if code is not None:
                    for line in self.provider.logs(box):
                        say(line)
                    status = "succeeded" if code == 0 else "failed"
                    break
                if cancel.is_set() or stop.is_set():
                    status = "cancelled"
                    break
                if time.time() - started >= j["max_seconds"]:
                    capped = j["max_seconds"] < self.s.gpu_max_seconds
                    status = "capped" if capped else "timeout"
                    say("[gpu] stopped: " + ("it used all the credits held for it" if capped else "it reached the longest a GPU job may run"))
                    break
                if self.job(jid)["status"] != "running":   # the reaper or a Stop ended it
                    status = "cancelled"
                    break
                time.sleep(POLL_S)
            if status in ("succeeded", "failed"):
                try:
                    results = self.provider.results(box)
                    if len(results) > MAX_RESULTS:
                        results, error = b"", "results too large to bring back"
                except Exception as e:
                    error = f"results could not be fetched ({type(e).__name__})"
        except GpuRefused:
            raise
        except _Ended:
            status = "cancelled"
        except Exception as e:
            log.exception("gpu job %s broke", jid)
            status, error = "failed", f"{type(e).__name__}: {str(e)[:200]}"
        finally:
            self._teardown(jid, box)
            self._settle(jid, status, code, error, started if box else None)
            self._mine.discard(jid)
        j = self.job(jid)
        say(f"[gpu] {j['status']}: {j['gpu_seconds'] or 0:.0f} GPU-seconds, {j['charged'] or 0} credits")
        return {"job": jid, "status": j["status"], "exit_code": code, "results": results, "charged": j["charged"], "error": error}

    def _teardown(self, jid: str, box: str | None) -> bool:
        if not box:
            return True
        for i in range(3):
            try:
                self.provider.terminate(box)
                return True
            except Exception:
                log.exception("gpu job %s: tearing down box %s failed (try %d); the reaper will retry", jid, box, i + 1)
                time.sleep(1 + i)
        return False

    def _settle(self, jid: str, status: str, code, error, started: float | None, ended: float | None = None) -> int:
        """End a job once: GPU-seconds from launch to teardown at the job's rate, never more than its hold."""
        ended = ended or time.time()
        with self._lock:
            j = self.job(jid)
            if not j or j["settled"]:
                return 0
            secs = max(0.0, ended - started) if started else 0.0
            secs = min(secs, j["max_seconds"] + GRACE_S) if started else 0.0
            used = min(int(j["hold"]), math.ceil(j["rate"] * secs / 3600)) if secs else 0
            charged = self.ledger.settle(j["user_id"], f"gpu:{jid}", used, paid_only=True)
            self.db.run("UPDATE gpu_jobs SET status=?, ended=?, gpu_seconds=?, charged=?, settled=1, exit_code=?, error=? WHERE id=?",
                        (status, ended, round(secs, 1), charged, code, error, jid))
        log.info("gpu job %s %s: %.0f s, %d credits", jid, status, secs, charged)
        return charged

    def stop_project(self, project_id: str) -> int:
        """Stop a study's GPU jobs (its Stop button): their loops see it within POLL_S and tear down."""
        return self.db.run("UPDATE gpu_jobs SET status='cancelled' WHERE project_id=? AND status IN ('pending','running') AND settled=0", (project_id,))

    # --- the reaper
    def reap(self) -> dict:
        """Tear down boxes no running job owns, and end jobs whose box outlived its deadline (or whose server died)."""
        done = {"boxes": 0, "jobs": 0}
        try:
            live = self.provider.live()
        except GpuRefused:
            return done
        except Exception:
            log.exception("gpu reaper: the provider's list of boxes could not be read")
            live = None
        now_ = time.time()
        if live is not None:
            for box, jid in live:
                j = self.job(jid) if jid else None
                if jid in self._mine and j and (j["deadline"] or now_ + 1) + GRACE_S > now_:
                    continue                    # running here, inside its time (a pending one learns its box's id in a moment)
                log.warning("gpu reaper: tearing down orphan box %s (job %s, %s)", box, jid or "-", j["status"] if j else "unknown")
                if self._teardown(jid or "-", box):
                    done["boxes"] += 1
                if j and not j["settled"]:
                    self._settle(jid, "reaped", None, "torn down by the reaper", j["started"], min(now_, (j["deadline"] or now_)))
                    done["jobs"] += 1
        # unsettled jobs nobody here is running (the server restarted mid-job), or past their time
        stale = [j for j in self.db.all("SELECT * FROM gpu_jobs WHERE settled=0")
                 if j["id"] not in self._mine or (j["deadline"] and j["deadline"] < now_ - GRACE_S)]
        for j in stale:
            if j["instance"]:
                self._teardown(j["id"], j["instance"])
            self._settle(j["id"], "reaped", None, "ended by the reaper (its run was lost)", j["started"], min(now_, j["deadline"] or now_))
            done["jobs"] += 1
        return done

    def start_reaper(self, every_s: float = 60.0) -> threading.Thread:
        def loop():
            while True:
                try:
                    self.reap()
                except Exception:
                    log.exception("gpu reaper")
                time.sleep(every_s)
        t = threading.Thread(target=loop, daemon=True, name="gpu-reaper")
        t.start()
        return t
