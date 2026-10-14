"""The line of waiting runs, kept in Postgres (`RH_QUEUE_URL`).

The same interface as `rhweb.queue.RunQueue`, so the runner does not know which one it has. What changes
is where the line lives: every run that joins is a row of `rh_jobs`, written before the request that
queued it is answered. The order is first come, first served: by the time the run joined, then by row id.
A place is handed out inside one transaction that holds an advisory lock, so the places in use are counted
in one place and the head of the line is never passed over. One server per `site` is what this is written
for: a second server on the same `site` would not find its runs among the first one's and would close them
as orphans (see below). Two deployments share a database by using two `site` names.

What survives what:
- The browser closing: nothing here depends on it. The row is the job.
- A restart or crash of the server: rows stay `queued` / `running`. On start the runner enters each run it
  finds in its own database with the time it first joined; the row is found again by that time and goes
  back to `queued` at its old place, so a run that was going is first in line again.
- Postgres being away: runs that join are kept in memory (and in the site's own database, as always) and
  written when it is back. No place is handed out meanwhile.

A row whose run this server does not know (its study was deleted, or it was written by a server that no
longer exists) is closed as `orphaned`, so it can neither hold up the line nor hold a place for ever: a
waiting row after `ORPHAN_GRACE_S`, a row marked as going once its server's last sign of life is older
than `STALE_S` (a live server renews it every `HEARTBEAT_S`)."""
from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from .queue import QueueFull

log = logging.getLogger("rhweb.queue")

SCHEMA = """
CREATE TABLE IF NOT EXISTS rh_jobs (
  id BIGSERIAL PRIMARY KEY,
  site TEXT NOT NULL,                     -- which deployment the row belongs to (RH_QUEUE_SITE): staging and production can share a database
  project_id TEXT NOT NULL,
  user_id BIGINT NOT NULL,
  state TEXT NOT NULL,                    -- queued | running | done | cancelled
  queued_at DOUBLE PRECISION NOT NULL,    -- when the run joined the line (epoch seconds): the order, with id
  started_at DOUBLE PRECISION,
  finished_at DOUBLE PRECISION,
  attempts INTEGER NOT NULL DEFAULT 0,    -- times it was given a place
  recovered INTEGER NOT NULL DEFAULT 0,   -- times it went back in line because its server stopped
  worker TEXT,                            -- the server that holds its place
  heartbeat DOUBLE PRECISION,             -- that server's last sign of life for this run
  outcome TEXT                            -- how it left: finished | stopped | timeout | orphaned | replaced
);
CREATE INDEX IF NOT EXISTS rh_jobs_line ON rh_jobs(site, state, queued_at, id);
CREATE INDEX IF NOT EXISTS rh_jobs_project ON rh_jobs(site, project_id);
"""
ACTIVE = ("queued", "running")
ORPHAN_GRACE_S = 60.0
HEARTBEAT_S = 15.0
STALE_S = 180.0                 # a going row whose server has said nothing for this long holds no place
SAME_ATTEMPT_S = 0.002          # two times that close are the same `queued_at` after a trip through both databases


@dataclass
class _Entry:
    pid: str
    user_id: int
    queued_at: float
    token: object                               # the attempt this entry belongs to (its cancel switch)
    entered: float = field(default_factory=time.time)
    turn: threading.Event = field(default_factory=threading.Event)
    job_id: int | None = None                   # its row; None until Postgres has it


class PgQueue:
    """`capacity` runs at once, first come first served; at most `per_user` of them one account's (0: no
    limit of its own, which is strict first come first served); at most `max_waiting` in line (0: no limit)."""

    def __init__(self, url: str, capacity: int, per_user: int = 0, max_waiting: int = 0, *, site: str = "default",
                 worker: str = "", poll_s: float = 1.0):
        import psycopg                          # only a server with RH_QUEUE_URL needs the driver
        self._pg = psycopg
        self.url, self.site, self.worker = url, site or "default", worker or f"w{int(time.time())}"
        self.capacity, self.per_user, self.max_waiting = max(1, int(capacity)), max(0, int(per_user)), max(0, int(max_waiting))
        self.poll_s = max(0.05, float(poll_s))
        self.lock = threading.RLock()           # the maps below and the connection: one operation at a time
        self.waiting: dict[str, _Entry] = {}
        self.running: dict[str, _Entry] = {}
        self.held = 0
        self.paused = 0
        self._conn = None
        self._unclosed: list[tuple] = []        # rows to close once the database answers again
        self._line: list[int] = []              # row ids of the line, in order, as last read
        self._counts = {"running": 0, "waiting": 0}
        self._read_at = 0.0
        self._beat_at = 0.0
        self._said_at = 0.0
        self._born = time.time()
        self._wake = threading.Event()
        self._stop = False
        with self.lock:
            try:
                self._db().execute(SCHEMA)
            except Exception as e:              # the site still starts; runs wait until the database answers
                self._lost(e)
        self._thread = threading.Thread(target=self._loop, daemon=True, name="pgqueue")
        self._thread.start()

    # ------------------------------------------------------------ the connection
    def _db(self):
        if self._conn is None or self._conn.closed:
            self._conn = self._pg.connect(self.url, autocommit=True, connect_timeout=5,
                                          options="-c statement_timeout=15000 -c lock_timeout=5000")
        return self._conn

    def _lost(self, e: Exception) -> None:
        if time.time() - self._said_at > 60:
            self._said_at = time.time()
            log.error("the queue's database did not answer (%s: %s); runs wait until it does", type(e).__name__, str(e)[:200])
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        self._conn = None

    def forget(self, user_id: int) -> None:
        """An account was deleted: its finished rows go (the rows of runs still going are left; there are none by then)."""
        with self.lock:
            try:
                self._db().execute("DELETE FROM rh_jobs WHERE site=%s AND user_id=%s AND state NOT IN ('queued','running')", (self.site, int(user_id)))
            except Exception as e:
                self._lost(e)

    def _close_row(self, job_id: int | None, state: str, outcome: str) -> None:
        """The row leaves the line or gives its place back (called with the lock held). A failure is retried by `_tidy`."""
        if job_id is None:
            return
        try:
            self._db().execute("UPDATE rh_jobs SET state=%s, outcome=%s, finished_at=%s WHERE id=%s AND state IN ('queued','running')",
                               (state, outcome, time.time(), job_id))
        except Exception as e:
            self._lost(e)
            self._unclosed.append((job_id, state, outcome))

    # ------------------------------------------------------------ a run's life in the queue
    def check_room(self) -> None:
        with self.lock:
            self._read()
            n = max(self._counts["waiting"], len(self.waiting))
            if self.max_waiting and n >= self.max_waiting:
                raise QueueFull(n, self.max_waiting)

    def enter(self, pid: str, user_id: int, queued_at: float | None = None, token: object = None, *, new_attempt: bool = False) -> None:
        with self.lock:
            cur = self.waiting.get(pid)
            if cur is not None and (cur.token is token or not new_attempt):
                return
            held = self.running.get(pid)
            if held is not None and (held.token is token or not new_attempt):
                return
            if cur is not None:                 # a newer attempt takes the older one's spot in the line
                self._close_row(cur.job_id, "cancelled", "replaced")
            e = self.waiting[pid] = _Entry(pid, int(user_id), time.time() if queued_at is None else float(queued_at), token)
            self._write(e)
            self._read_at = 0.0
        self._wake.set()

    def _write(self, e: _Entry) -> None:
        """Give the entry its row (called with the lock held): the row a stopped server left for this very attempt,
        found by the time it joined, or a new one. Other open rows of the study that nobody here holds are closed."""
        try:
            db = self._db()
            with db.transaction():
                rows = db.execute("SELECT id, state, queued_at FROM rh_jobs WHERE site=%s AND project_id=%s AND state IN ('queued','running') "
                                  "ORDER BY id FOR UPDATE", (self.site, e.pid)).fetchall()
                mine = {x.job_id for x in (self.running.get(e.pid), ) if x is not None}
                for jid, state, at in rows:
                    if jid in mine:
                        continue
                    if e.job_id is None and abs(float(at) - e.queued_at) <= SAME_ATTEMPT_S:
                        e.job_id = jid
                        db.execute("UPDATE rh_jobs SET state='queued', worker=NULL, heartbeat=NULL, started_at=NULL, "
                                   "recovered=recovered+%s WHERE id=%s", (1 if state == "running" else 0, jid))
                    else:
                        db.execute("UPDATE rh_jobs SET state='cancelled', outcome='replaced', finished_at=%s WHERE id=%s", (time.time(), jid))
                if e.job_id is None:
                    e.job_id = db.execute("INSERT INTO rh_jobs(site, project_id, user_id, state, queued_at) VALUES (%s,%s,%s,'queued',%s) "
                                          "RETURNING id", (self.site, e.pid, e.user_id, e.queued_at)).fetchone()[0]
        except Exception as x:
            e.job_id = None
            self._lost(x)

    def wait_turn(self, pid: str, token: object, cancel: threading.Event, timeout_s: float = 0) -> str:
        with self.lock:
            e = self.waiting.get(pid)
            if e is None or e.token is not token:
                held = self.running.get(pid)
                return "run" if held is not None and held.token is token else "cancelled"
        while not e.turn.wait(0.2):
            why = "cancelled" if cancel.is_set() else "timeout" if timeout_s and time.time() - e.entered > timeout_s else ""
            with self.lock:
                if self.running.get(pid) is e:
                    return "run"
                if self.waiting.get(pid) is not e:
                    return "cancelled"
                if why:
                    del self.waiting[pid]
                    self._close_row(e.job_id, "cancelled", "stopped" if why == "cancelled" else "timeout")
                    self._read_at = 0.0
                    return why
        return "run"

    def withdraw(self, pid: str) -> bool:
        with self.lock:
            e = self.waiting.pop(pid, None)
            if e is None:
                return False
            self._close_row(e.job_id, "cancelled", "stopped")
            self._read_at = 0.0
        self._wake.set()
        return True

    def leave(self, pid: str, token: object) -> None:
        with self.lock:
            e = self.waiting.get(pid)
            if e is not None and e.token is token:
                del self.waiting[pid]
                self._close_row(e.job_id, "cancelled", "stopped")
            e = self.running.get(pid)
            if e is not None and e.token is token:
                del self.running[pid]
                self._close_row(e.job_id, "done", "finished")
            self._read_at = 0.0
        self._wake.set()

    # ------------------------------------------------------------ what a person is shown
    def _read(self, force: bool = False) -> None:
        """The line as Postgres has it (called with the lock held); kept for a moment so a page that asks often costs nothing."""
        if not force and time.time() - self._read_at < min(1.0, self.poll_s):
            return
        try:
            rows = self._db().execute("SELECT id, state FROM rh_jobs WHERE site=%s AND state IN ('queued','running') ORDER BY queued_at, id",
                                      (self.site,)).fetchall()
            self._line = [r[0] for r in rows if r[1] == "queued"]
            self._counts = {"running": sum(1 for r in rows if r[1] == "running"), "waiting": len(self._line)}
        except Exception as e:
            self._lost(e)
            order = sorted(self.waiting.values(), key=lambda x: (x.queued_at, x.entered))
            self._line = [x.job_id if x.job_id is not None else -i for i, x in enumerate(order, 1)]
            self._counts = {"running": len(self.running), "waiting": len(self.waiting)}
        self._read_at = time.time()

    def position(self, pid: str) -> int | None:
        with self.lock:
            e = self.waiting.get(pid)
            if e is None:
                return None
            self._read()
            if e.job_id is not None and e.job_id in self._line:
                return self._line.index(e.job_id) + 1
            # not written yet (the database is away): behind every row that is, in the order they joined
            late = sorted((x for x in self.waiting.values() if x.job_id is None or x.job_id not in self._line), key=lambda x: (x.queued_at, x.entered))
            return sum(1 for j in self._line if j > 0) + next(i for i, x in enumerate(late, 1) if x is e)

    def snapshot(self) -> dict:
        with self.lock:
            self._read()
            return {"running": self._counts["running"], "waiting": self._counts["waiting"], "capacity": self.capacity}

    def stats(self) -> dict:
        """The public numbers of the line: how many run, how many wait, and how long a run has taken lately."""
        out = self.snapshot()
        with self.lock:
            try:
                r = self._db().execute(
                    "SELECT count(*), avg(finished_at - started_at) FROM (SELECT started_at, finished_at FROM rh_jobs WHERE site=%s "
                    "AND state='done' AND started_at IS NOT NULL AND finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT 20) t",
                    (self.site,)).fetchone()
                out["recent_runs"], out["avg_run_minutes"] = int(r[0] or 0), (round(float(r[1]) / 60, 1) if r[1] else None)
            except Exception as e:
                self._lost(e)
        return out

    # ------------------------------------------------------------ taking a place out of use
    def acquire(self) -> None:
        with self.lock:
            self.held += 1

    def release(self) -> None:
        with self.lock:
            self.held = max(0, self.held - 1)
        self._wake.set()

    @contextmanager
    def refilling(self):
        with self.lock:
            self.paused += 1
        try:
            yield
        finally:
            with self.lock:
                self.paused -= 1
            self._wake.set()

    # ------------------------------------------------------------ handing out places
    def _grant(self) -> None:
        """Give free places to the head of the line (called with the lock held)."""
        if self.paused:
            return
        db, now = self._db(), time.time()
        granted: list[tuple[int, str]] = []
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("rh_jobs:" + self.site,))
            going = db.execute("SELECT project_id, user_id FROM rh_jobs WHERE site=%s AND state='running'", (self.site,)).fetchall()
            free = self.capacity - self.held - len(going)
            busy = {r[0] for r in going}
            per: dict[int, int] = {}
            for _, uid in going:
                per[uid] = per.get(uid, 0) + 1
            known = {e.job_id: e for e in self.waiting.values() if e.job_id is not None}
            line = db.execute("SELECT id, project_id, user_id, queued_at FROM rh_jobs WHERE site=%s AND state='queued' "
                              "ORDER BY queued_at, id LIMIT %s", (self.site, max(0, free) + 200)).fetchall()
            for jid, pid, uid, at in line:
                if jid not in known:
                    # nobody on this server waits for it. Left alone for a while (a server that is still starting
                    # enters its runs one by one), then closed so that it does not hold up the line.
                    if now - max(float(at), self._born) > ORPHAN_GRACE_S:
                        db.execute("UPDATE rh_jobs SET state='cancelled', outcome='orphaned', finished_at=%s WHERE id=%s AND state='queued'", (now, jid))
                        continue
                    if not self.per_user:
                        break                   # first come, first served: nothing behind it is taken before it
                    continue
                if free <= 0:
                    break
                if pid in busy or pid in self.running:      # an earlier attempt of the study still holds its place
                    continue
                if self.per_user and per.get(uid, 0) >= self.per_user:
                    continue
                n = db.execute("UPDATE rh_jobs SET state='running', started_at=%s, worker=%s, heartbeat=%s, attempts=attempts+1 "
                               "WHERE id=%s AND state='queued'", (now, self.worker, now, jid)).rowcount
                if n:
                    granted.append((jid, pid))
                    busy.add(pid)
                    per[uid] = per.get(uid, 0) + 1
                    free -= 1
            # a run this server no longer knows still marked as going here (it ended while the database was away)
            mine = {e.job_id for e in self.running.values()} | {j for j, _ in granted}
            for (jid,) in db.execute("SELECT id FROM rh_jobs WHERE site=%s AND state='running' AND worker=%s", (self.site, self.worker)).fetchall():
                if jid not in mine:
                    db.execute("UPDATE rh_jobs SET state='done', outcome='finished', finished_at=%s WHERE id=%s", (now, jid))
            # a row left as going by a server that is gone and whose study nobody entered again (it was failed, or
            # deleted): it would count against the places for ever
            if now - self._born > ORPHAN_GRACE_S:
                db.execute("UPDATE rh_jobs SET state='cancelled', outcome='orphaned', finished_at=%s WHERE site=%s AND state='running' "
                           "AND COALESCE(heartbeat, started_at, queued_at) < %s AND NOT (id = ANY(%s))",
                           (now, self.site, now - STALE_S, [j for j in mine if j is not None]))
        for jid, pid in granted:
            e = self.waiting.get(pid)
            if e is None or e.job_id != jid:    # it left between the two steps: the place goes back
                self._close_row(jid, "cancelled", "stopped")
                continue
            del self.waiting[pid]
            self.running[pid] = e
            e.turn.set()
        if granted:
            self._read_at = 0.0

    def _tidy(self) -> None:
        """Writes that could not be made while the database was away (called with the lock held)."""
        for e in list(self.waiting.values()):
            if e.job_id is None:
                self._write(e)
        pending, self._unclosed = self._unclosed, []
        for jid, state, outcome in pending:
            self._close_row(jid, state, outcome)
        if time.time() - self._beat_at > HEARTBEAT_S:
            ids = [e.job_id for e in self.running.values() if e.job_id is not None]
            if ids:
                self._db().execute("UPDATE rh_jobs SET heartbeat=%s WHERE id = ANY(%s)", (time.time(), ids))
            self._beat_at = time.time()

    def _loop(self) -> None:
        while not self._stop:
            self._wake.wait(self.poll_s)
            self._wake.clear()
            if self._stop:
                break
            with self.lock:
                try:
                    self._tidy()
                    self._grant()
                except Exception as e:
                    self._lost(e)

    def close(self) -> None:
        self._stop = True
        self._wake.set()
        self._thread.join(timeout=5)
        with self.lock:
            try:
                if self._conn is not None:
                    self._conn.close()
            except Exception:
                pass
            self._conn = None
