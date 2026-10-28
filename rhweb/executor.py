"""The executor: the machine that runs the model CLIs and model-written code for a site that is elsewhere
(docs/EXECUTOR.md). `rhweb executor` runs it.

It holds the model logins and the studies in flight, and nothing of the site's: no accounts, no GitHub
tokens, no session keys. It only ever calls out: it asks the site for the next job, sends progress lines
with a heartbeat, and sends the folder and the result back. Nothing listens here.

    RH_SITE_URL          https://stemma.pub
    RH_EXECUTOR_TOKEN    the shared secret (the site holds its hash)
    RH_EXECUTOR_NAME     this machine's name in the site's log (default: the host name)
    RH_MAX_JOBS          studies and revisions at once
    RH_MAX_REVIEWS       review rounds at once (each is one reviewer process per seat)
    RH_MAX_INTAKE        question / brief / chat calls at once

A job that was interrupted here (a restart of this machine) is taken again by the site's lease and
continues in the same folder, so a study resumes from its last finished stage."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import socket
import threading
import time
from pathlib import Path

import requests

from . import compute, remote
from .agent import fallback
from .agent.backends import AgentError, Cancelled, ModelUnavailable, RunContext, default_python, make_backend

log = logging.getLogger("rhweb.executor")

HEAVY = ("run", "revise")                       # one of RH_MAX_JOBS each
REVIEW = ("review", "meta_review", "verify")    # one of the review places each
LIGHT = ("clarify", "brief", "chat")            # one of RH_MAX_INTAKE each
BEAT_S = 10.0
STATUS_S = 15.0                                 # how often the model-access status is looked at (and the subscription probed when due)
STATUS_EVERY_S = 300.0                          # sent to the site at least this often, and at once when it changed
HOLD_S = (60.0, 600.0)                          # a lane with no model waits this long (at least, at most) before it asks for work again
SAFE_REL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}/[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


def _classes(args: dict) -> tuple:
    """The study classes the site says are open for this study's owner. A site that does not say (an older one) means
    the default: a CPU study on a Mac, never more."""
    got = tuple(c for c in (args.get("classes") or ()) if c in compute.CLASSES)
    return got or compute.DEFAULT_CLASSES


class Lost(Exception):
    """The site no longer counts this job as ours (the lease ran out, or it was stopped there)."""


class Site:
    """The site's executor addresses. Every call carries the token; none follows a redirect."""

    def __init__(self, base: str, token: str, name: str, session=None):
        self.base, self.name = base.rstrip("/") + "/internal/executor", name
        self.http = session or requests.Session()
        self.headers = {"Authorization": f"Bearer {token}", "User-Agent": "stemma-executor"}

    def _post(self, path: str, body: dict, timeout: float = 30):
        return self.http.post(self.base + path, json={**body, "executor": self.name}, headers=self.headers, timeout=timeout,
                              allow_redirects=False)

    def claim(self, kinds: list[str], wait: float = 20.0) -> dict | None:
        r = self._post("/claim", {"kinds": kinds, "wait": wait}, timeout=wait + 15)
        if r.status_code == 204:
            return None
        r.raise_for_status()
        return r.json()

    def folder(self, job_id: str, lease: str, dest: Path) -> Path:
        with self.http.get(f"{self.base}/jobs/{job_id}/folder", params={"lease": lease}, headers=self.headers, stream=True,
                           timeout=120, allow_redirects=False) as r:
            r.raise_for_status()
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        return dest

    def beat(self, job_id: str, lease: str, events: list, steer: list | None = None, halt: threading.Event | None = None) -> bool:
        """True: go on. False: stop (the caller asked). Raises Lost when the job is no longer ours. The owner's
        directions for the study's swarm that came with the answer are added to `steer`."""
        r = self._post(f"/jobs/{job_id}/beat", {"lease": lease, "events": events})
        if r.status_code in (404, 409, 410):
            raise Lost(job_id)
        r.raise_for_status()
        got = r.json()
        if steer is not None and isinstance(got.get("steer"), list):
            steer.extend(x for x in got["steer"] if isinstance(x, dict))
        if halt is not None and got.get("swarm_halt"):     # the site's kill switch: this run's swarm stops
            halt.set()
        return not got.get("cancel")

    def send_folder(self, job_id: str, lease: str, src: Path) -> None:
        with src.open("rb") as f:
            r = self.http.put(f"{self.base}/jobs/{job_id}/folder", params={"lease": lease}, data=f,
                              headers={**self.headers, "Content-Type": "application/gzip"}, timeout=900, allow_redirects=False)
        if r.status_code in (404, 409, 410):
            raise Lost(job_id)
        r.raise_for_status()

    def release(self, job_id: str, lease: str) -> None:
        """Give a job back untouched (this machine is stopping). Best effort: its lease runs out otherwise."""
        try:
            self._post(f"/jobs/{job_id}/release", {"lease": lease}, timeout=15)
        except requests.RequestException:
            pass

    def model_status(self, status: dict) -> None:
        """Which model login this machine uses and what the fallback keys cost (rhweb/agent/fallback.py), for the
        site's admin dashboard. Never a key: `fallback.Switch.snapshot` holds none."""
        r = self._post("/model-status", {"status": status}, timeout=15)
        r.raise_for_status()

    def done(self, job_id: str, lease: str, ok: bool, result: dict | None = None, error: str = "") -> None:
        r = self._post(f"/jobs/{job_id}/done", {"lease": lease, "ok": ok, "result": result or {}, "error": error[:2000]}, timeout=60)
        if r.status_code in (404, 409, 410):
            raise Lost(job_id)
        r.raise_for_status()


class Job:
    """One job in flight: its progress lines, its heartbeat, its stop switch."""

    def __init__(self, site: Site, job: dict):
        self.site, self.id, self.kind, self.args = site, job["id"], job["kind"], job.get("args") or {}
        self.lease = str(job.get("lease") or "")        # this taking of the job: the site refuses a worker whose lease is not the current one
        self.has_folder, self.attempt = bool(job.get("has_folder")), int(job.get("attempt") or 1)
        self.cancel, self.lost, self.over = threading.Event(), False, threading.Event()
        self.asked = False                      # the site asked for the stop (a person's Stop), not this machine
        self._events: list[dict] = []
        self.steer: list[dict] = []             # the owner's swarm directions the site sent, until the run takes them
        self.halt = threading.Event()           # set when the site's answer says swarms are switched off (rhweb/swarm.py: halted)
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._beat, daemon=True, name=f"beat-{self.id[:8]}")
        self._thread.start()

    def emit(self, kind: str, message: str, phase: str | None = None) -> None:
        with self._lock:
            self._events.append({"kind": kind, "message": str(message)[:4000], "phase": phase})

    def flush(self) -> None:
        with self._lock:
            events, self._events = self._events[:40], self._events[40:]
        try:
            got: list[dict] = []
            go_on = self.site.beat(self.id, self.lease, events, got, self.halt)
            if got:
                with self._lock:
                    self.steer.extend(got)
            if not go_on:
                self.asked = True
                self.cancel.set()
        except Lost:
            self.lost = True
            self.cancel.set()
        except requests.RequestException as e:      # the site is away for a moment: keep the lines, keep working
            with self._lock:
                self._events = events + self._events
            log.warning("job %s: the site did not take a heartbeat (%s)", self.id[:8], type(e).__name__)

    def _beat(self) -> None:
        last = 0.0
        while not self.over.wait(0.25):
            with self._lock:
                pending = bool(self._events)
            if time.time() - last >= (2.0 if pending else BEAT_S):
                last = time.time()
                self.flush()

    def take_steer(self) -> list[dict]:
        with self._lock:
            out, self.steer = self.steer, []
        return out

    def close(self) -> None:
        self.over.set()
        self._thread.join(timeout=5)


class Executor:
    def __init__(self, settings, site: Site, *, backend=None, resolver=None, make_reviewer=None):
        self.s, self.site, self.resolver = settings, site, resolver
        self.backend = backend or make_backend(settings)
        self.make_reviewer = make_reviewer
        self.places = {"heavy": max(1, int(settings.max_concurrent_jobs)),
                       "review": max(1, int(getattr(settings, "max_reviews", 2))) * 3,
                       "light": max(1, int(getattr(settings, "max_intake", 3)))}
        self.busy = {k: 0 for k in self.places}
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.claim_wait = 20.0                  # how long one question to the site stays open when nothing waits
        self.threads: list[threading.Thread] = []
        self.jobs: dict[str, Job] = {}
        self.max_mb = int(getattr(settings, "remote_max_mb", 2048))
        self.work_dir = Path(settings.data_dir) / "exec"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.held: dict[str, float] = {}        # lane -> until when it asks for no work (no model login was available)
        self.status_sent = (-1, 0.0)            # (version, when) of the last model-access status the site took
        self.status_failed = 0.0                # when the site last did not take it: tried again a minute later

    # ------------------------------------------------------------ the loop
    @staticmethod
    def _lane(kind: str) -> str:
        return "heavy" if kind in HEAVY else "review" if kind in REVIEW else "light"

    def _free_kinds(self) -> list[str]:
        now = time.time()
        with self.lock:
            free = [k for k in self.places if self.busy[k] < self.places[k] and self.held.get(k, 0) <= now]
        return [kind for lane, kinds in (("heavy", HEAVY), ("review", REVIEW), ("light", LIGHT)) if lane in free for kind in kinds]

    def run_forever(self) -> None:
        log.info("executor %s: %s; %d studies, %d review calls, %d intake calls at once", self.site.name, self.site.base,
                 self.places["heavy"], self.places["review"], self.places["light"])
        threading.Thread(target=self._status_loop, daemon=True, name="model-status").start()
        wait = 1.0
        while not self.stopping.is_set():
            kinds = self._free_kinds()
            if not kinds:
                self.stopping.wait(0.5)
                continue
            try:
                job = self.site.claim(kinds, self.claim_wait)
                wait = 1.0
            except requests.RequestException as e:
                status = getattr(getattr(e, "response", None), "status_code", None)
                log.warning("the site did not give work (%s%s); trying again in %.0f s", type(e).__name__,
                            f", status {status}: a 404 means the token is not the site's" if status else "", wait)
                self.stopping.wait(wait)
                wait = min(60.0, wait * 2)
                continue
            if job is None:
                continue
            if self.stopping.is_set():          # asked for before the stop, answered after it: back in line, untouched
                self.site.release(job["id"], str(job.get("lease") or ""))
                break
            lane = self._lane(job["kind"])
            with self.lock:
                self.busy[lane] += 1
                self.threads = [t for t in self.threads if t.is_alive()]
            t = threading.Thread(target=self._work, args=(job, lane), daemon=True, name=f"job-{job['id'][:8]}")
            self.threads.append(t)
            t.start()

    # ------------------------------------------------------------ model access (rhweb/agent/fallback.py)
    def _status_loop(self) -> None:
        while not self.stopping.wait(STATUS_S):
            self.report_status()

    def report_status(self, force: bool = False) -> bool:
        """Probe the subscription when due and send the site the model-access status when it changed (or every
        STATUS_EVERY_S). Never raises: the dashboard's numbers are not a reason to stop taking work."""
        try:
            sw = fallback.SWITCH
            sw.mode()                           # moves off a tier that is gone; starts the probe when one is due
            sw.maybe_probe(meter=True)          # and keeps the usage meter fresh while all is well
            ver, at = self.status_sent
            if not force and (sw.version == ver and time.time() - at < STATUS_EVERY_S or time.time() - self.status_failed < 60):
                return False
            ver = sw.version
            self.site.model_status(sw.snapshot())
            self.status_sent = (ver, time.time())
            return True
        except Exception as e:
            self.status_failed = time.time()
            log.warning("the model-access status was not sent (%s)", type(e).__name__)
            return False

    def _hold(self, lane: str) -> None:
        """No model login can do this lane's work now: it asks for none until the subscription is next probed."""
        nxt = fallback.SWITCH.state.get("next_probe") or 0
        until = min(max(float(nxt), time.time() + HOLD_S[0]), time.time() + HOLD_S[1])
        with self.lock:
            self.held[lane] = until
        log.warning("no model login is available: %s work waits until %s", lane, time.strftime("%H:%M:%S", time.localtime(until)))

    def stop(self, timeout: float = 30) -> None:
        """Stop taking jobs and stop the ones in flight; the site hands them out again when their lease runs out."""
        self.stopping.set()
        with self.lock:
            for job in self.jobs.values():
                job.cancel.set()        # the agents stop with this machine; the site's lease hands their jobs out again
        end = time.time() + timeout
        for t in list(self.threads):
            t.join(max(0.0, end - time.time()))

    def step(self) -> bool:
        """Take and finish one job in this thread (tests). False when nothing waits."""
        job = self.site.claim(self._free_kinds(), wait=0)
        if job is None:
            return False
        self._work(job, self._lane(job["kind"]), counted=False)
        return True

    # ------------------------------------------------------------ one job
    def _work(self, raw: dict, lane: str, counted: bool = True) -> None:
        from .agent import backends
        backends._executor.working = True       # (a site and an executor in one process, as in the tests: this thread is the executor)
        job = Job(self.site, raw)
        stage = self.work_dir / f"{job.id}-{job.attempt}"
        with self.lock:
            earlier = self.jobs.get(job.id)
        if earlier is not None:
            # The site gave this job out again (its lease ran out) and it came back to this same machine while the first
            # worker is still on it. That one has lost the job: it is stopped, and this one starts when it is gone.
            earlier.lost = True
            earlier.cancel.set()
            end, gone = time.time() + 180, False
            while time.time() < end and not gone:
                with self.lock:
                    gone = self.jobs.get(job.id) is not earlier
                time.sleep(0.2)
            if not gone:                        # it will not let go: never two workers in one study's folder. The site gives the job out again.
                log.error("job %s: an earlier worker is still on it after 3 minutes; not starting a second one", job.id[:8])
                job.close()
                if counted:
                    with self.lock:
                        self.busy[lane] -= 1
                return
        with self.lock:
            self.jobs[job.id] = job
        try:
            try:
                result, back = getattr(self, f"_do_{job.kind}")(job, stage)
            except Cancelled:
                if job.asked and not job.lost:   # the site asked: it is told the work has stopped, whatever this machine is doing
                    self._finish(job, False, error="stopped")
                    return
                raise Lost(job.id)              # this machine is stopping, or the job was taken again: the site's lease deals with it
            except ModelUnavailable as e:
                # no model login can do it now (the subscription's limit, no fallback key left): not the study's failure.
                # The job goes back in line untouched (no attempt counted) and this lane waits for the next probe.
                log.warning("job %s (%s) waits for a model: %s", job.id[:8], job.kind, e)
                self._hold(lane)
                job.over.set()
                job.flush()
                self.site.release(job.id, job.lease)
                return
            except (AgentError, remote.RemoteError) as e:
                self._send_what_is_there(job, stage)
                self._finish(job, False, error=str(e))
                return
            if job.lost:
                raise Lost(job.id)
            if back is not None:
                packed = remote.pack(stage / "out.tar.gz", back, max_mb=int(getattr(self.s, "remote_max_mb", 2048)))
                self._retry(lambda: self.site.send_folder(job.id, job.lease, packed))
            self._finish(job, True, result)
            if back is not None and job.kind in HEAVY:
                shutil.rmtree(back, ignore_errors=True)         # handed over: the site's copy is the study now
        except Lost:
            log.warning("job %s (%s) is no longer ours; its folder stays for the next attempt", job.id[:8], job.kind)
        except Exception as e:                  # a fault of ours: say so to the site, keep the executor alive
            log.exception("job %s (%s) failed here", job.id[:8], job.kind)
            try:
                self._finish(job, False, error=f"the executor could not do it ({type(e).__name__})")
            except Exception:
                pass
        finally:
            job.close()
            shutil.rmtree(stage, ignore_errors=True)
            with self.lock:
                if self.jobs.get(job.id) is job:
                    del self.jobs[job.id]
            if counted:
                with self.lock:
                    self.busy[lane] -= 1

    def _send_what_is_there(self, job: Job, stage: Path) -> None:
        """A study or revision that failed: its folder goes back all the same, so the site has the log and the
        partial work and a second run starts from them. Best effort; the failure is reported either way."""
        if job.kind not in HEAVY or job.lost:
            return
        try:
            rel = str(job.args.get("workspace") or "")
            ws = self.s.workspaces_dir / rel
            if SAFE_REL.fullmatch(rel) and ws.is_dir():
                packed = remote.pack(stage / "out.tar.gz", ws, max_mb=int(getattr(self.s, "remote_max_mb", 2048)))
                self._retry(lambda: self.site.send_folder(job.id, job.lease, packed), tries=2)
        except Exception as e:
            log.warning("job %s: the failed run's folder could not be sent (%s)", job.id[:8], type(e).__name__)

    def _retry(self, fn, tries: int = 6):
        wait = 2.0
        for i in range(tries):
            try:
                return fn()
            except requests.RequestException:
                if i == tries - 1:
                    raise
                time.sleep(wait)
                wait = min(60.0, wait * 2)

    def _finish(self, job: Job, ok: bool, result: dict | None = None, error: str = "") -> None:
        job.over.set()
        for _ in range(50):                     # the last progress lines before the result
            job.flush()
            with job._lock:
                if not job._events or job.lost:
                    break
        self._retry(lambda: self.site.done(job.id, job.lease, ok, result, error))

    def _workspace(self, job: Job, stage: Path) -> tuple[Path, bool]:
        """The study's folder on this machine: where the last attempt left it, or what the site sent. (folder, resumed)."""
        rel = str(job.args.get("workspace") or "")
        if not SAFE_REL.fullmatch(rel):
            raise AgentError("the job names no usable folder")
        ws = self.s.workspaces_dir / rel
        if ws.is_dir() and (job.attempt > 1 or not job.has_folder):
            return ws, True                     # what an earlier attempt left here: the harness state in it is resumable
        if job.has_folder:
            got = self.site.folder(job.id, job.lease, stage / "in.tar.gz")
            if ws.exists():
                shutil.rmtree(ws)
            remote.install(remote.unpack(got, stage / "in", self.max_mb), ws)
        return ws, False

    # ------------------------------------------------------------ the kinds of work
    def _do_clarify(self, job: Job, stage: Path):
        return {"questions": self.backend.clarify(str(job.args.get("seed") or ""), classes=_classes(job.args))}, None

    def _do_brief(self, job: Job, stage: Path):
        a = job.args
        return {"brief": self.backend.brief(str(a.get("seed") or ""), a.get("answers") or {}, a.get("questions"), classes=_classes(a))}, None

    def _do_chat(self, job: Job, stage: Path):
        a, ws = job.args, None
        if job.has_folder:
            ws = stage / "ws"
            remote.install(remote.unpack(self.site.folder(job.id, job.lease, stage / "in.tar.gz"), stage / "in", self.max_mb), ws)
        return {"reply": self.backend.chat(ws, a.get("info") or {}, a.get("history") or [], str(a.get("message") or ""))}, None

    def _context(self, job: Job, ws: Path, resumed: bool) -> RunContext:
        a = job.args
        pid = str(a.get("project_id") or job.id)[:40]
        return RunContext(project_id=pid, seed=str(a.get("seed") or ""), brief=a.get("brief") or {}, workspace=ws,
                          python=default_python(self.s), brand=str(a.get("brand") or self.s.brand), emit=job.emit, cancel=job.cancel,
                          env=dict(a.get("env") or {}),       # no time limit, whatever an older site sends
                          resume=bool(a.get("resume")) or resumed, transcript=self.s.data_dir / "logs" / f"{pid}.agent.jsonl",
                          note=str(a.get("note") or ""), revision=a.get("revision") or {},
                          steering=job.take_steer, swarm=bool(a.get("swarm")), swarm_parallel=int(a.get("swarm_parallel") or 3),
                          swarm_rounds=int(a.get("swarm_rounds") or 0), climb=bool(a.get("climb")),
                          swarm_agents=max(0, min(10, int(a.get("swarm_agents") or 0))),
                          swarm_max_usd=max(0.0, float(a.get("swarm_max_usd") or 0)), swarm_halt=job.halt.is_set,
                          swarm_biases=[str(b)[:24] for b in (a.get("swarm_biases") or [])][:8] or None)

    def _checks(self, job: Job, ws: Path) -> dict:
        from .pipeline import require_pages, verify_workspace
        try:
            pages = int(job.args.get("min_pages") or self.s.min_pages)     # the site's rule, not this machine's setting
        except (TypeError, ValueError):
            pages = int(self.s.min_pages)
        return require_pages(verify_workspace(ws, self.resolver, job.args.get("waiver") or None), pages)

    def _do_run(self, job: Job, stage: Path):
        from .pipeline import commit_all, discard_half_made, fresh_scaffold, scaffold_workspace
        a = job.args
        fallback.SWITCH.claude_mode()           # no Claude login now: the study waits, before its folder is fetched
        ws, resumed = self._workspace(job, stage)
        if discard_half_made(ws):               # this machine died while it was making the folder: made again whole
            resumed = False
        if not ws.is_dir():                     # a new study: its folder is made here, where the experiment interpreter is
            sc = a.get("scaffold") or {}
            with fresh_scaffold(ws):
                scaffold_workspace(ws, python=default_python(self.s), brand=str(a.get("brand") or self.s.brand), seed=str(a.get("seed") or ""),
                                   brief=a.get("brief") or {}, answers=sc.get("answers"), questions=sc.get("questions"),
                                   user=sc.get("user") or {}, venue=sc.get("venue") or "ieee-icra", repo_url=sc.get("repo_url"))
                commit_all(ws, "scaffold: project, brief and paper template")
        ctx = self._context(job, ws, resumed)
        result = self.backend.run(ctx)
        job.emit("phase", "Checking the paper: build, run registry, citations", "paper")
        return {"result": result or {}, "checks": self._checks(job, ws), "usage": ctx.usage or {}}, ws

    def _do_revise(self, job: Job, stage: Path):
        fallback.SWITCH.claude_mode()
        ws, resumed = self._workspace(job, stage)
        if not ws.is_dir():
            raise AgentError("the study's folder did not arrive: the revision cannot run")
        ctx = self._context(job, ws, resumed)
        result = self.backend.revise(ctx)
        job.emit("phase", "Checking the revised paper: build, run registry, citations", "paper")
        return {"result": result or {}, "checks": self._checks(job, ws), "usage": ctx.usage or {}}, ws

    def _do_verify(self, job: Job, stage: Path):
        ws = stage / "ws"
        remote.install(remote.unpack(self.site.folder(job.id, job.lease, stage / "in.tar.gz"), stage / "in", self.max_mb), ws)
        return {"checks": self._checks(job, ws)}, ws

    def _materials(self, job: Job, stage: Path):
        from .review import Materials
        got = remote.unpack(self.site.folder(job.id, job.lease, stage / "in.tar.gz"), stage / "in", self.max_mb)
        root, m = got / "tree", job.args.get("materials") or {}
        if not root.is_dir():
            raise AgentError("the submission did not arrive")
        inputs = got / "inputs"
        return Materials(root=root, title=str(m.get("title") or ""), abstract=str(m.get("abstract") or ""), field=str(m.get("field") or ""),
                         integrity=m.get("integrity") or {}, venue=str(m.get("venue") or "this venue"), commit=m.get("commit"),
                         inputs=str(inputs) if inputs.is_dir() else None, files=list(m.get("files") or []),
                         skipped=list(m.get("skipped") or []), digest=str(m.get("digest") or ""))

    def _reviewer(self, spec: str):
        if self.make_reviewer is not None:
            return self.make_reviewer(spec)
        from .agent import reviewers
        r, why = reviewers._make(spec, self.s, dict(os.environ))
        if r is None or why:
            raise AgentError(f"this executor cannot fill that seat ({why or 'unknown seat'})")
        return r

    def _do_review(self, job: Job, stage: Path):
        from .review import ReviewError
        a = job.args
        if str(a.get("seat") or "").startswith("anthropic"):
            fallback.SWITCH.claude_mode()       # no Claude login now: the seat waits, before its submission is fetched
        try:
            raw = self._reviewer(str(a.get("seat") or "")).review(self._materials(job, stage), round=int(a.get("round") or 1),
                                                                  previous=a.get("previous"), rubric_prompt=str(a.get("rubric_prompt") or ""))
        except ReviewError as e:
            raise AgentError(str(e)) from e
        return {"review": raw}, None

    def _do_meta_review(self, job: Job, stage: Path):
        from .review import ReviewError
        a = job.args
        if str(a.get("seat") or "").startswith("anthropic"):
            fallback.SWITCH.claude_mode()
        try:
            raw = self._reviewer(str(a.get("seat") or "")).meta_review(self._materials(job, stage), a.get("reviews") or [],
                                                                       a.get("rule_preview") or {}, previous=a.get("previous"))
        except ReviewError as e:
            raise AgentError(str(e)) from e
        return {"meta_review": raw}, None


def main(settings) -> int:
    url, token = os.environ.get("RH_SITE_URL", "").strip(), os.environ.get("RH_EXECUTOR_TOKEN", "").strip()
    if not url.startswith("https://") and not (url.startswith("http://127.0.0.1") or url.startswith("http://localhost")
                                               or os.environ.get("RH_EXECUTOR_INSECURE") == "1"):
        print("RH_SITE_URL must be the site's https address (the token travels in every request)")
        return 2
    if len(token) < 32:
        print("RH_EXECUTOR_TOKEN is not set (or is shorter than 32 characters)")
        return 2
    name = (os.environ.get("RH_EXECUTOR_NAME") or socket.gethostname() or "executor")[:60]
    ex = Executor(settings, Site(url, token, name))
    import signal
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: ex.stopping.set())
    ex.run_forever()
    ex.stop()
    return 0
