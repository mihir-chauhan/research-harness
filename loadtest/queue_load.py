#!/usr/bin/env python3
"""Load test of the run queue: N people submit a study at the same moment, close the page, and the
studies must all run, `--jobs` at a time, in the order their answers arrived.

It starts its own server (demo backend, its own data folder), so it never touches a live site:

    python loadtest/queue_load.py                         # 25 people, 4 places, the in-memory line
    python loadtest/queue_load.py --pg postgresql://...   # the Postgres line (RH_QUEUE_URL)
    python loadtest/queue_load.py --kill                  # kill -9 the server mid-way and start it again
    python loadtest/queue_load.py --executor              # the studies run on a separate executor process that pulls
                                                          # its jobs from the site (docs/EXECUTOR.md); with --kill the
                                                          # executor is killed mid-way too

The accounts and their sessions are written straight into that server's own database (the script owns the
folder); the site has no sign-in bypass for this. Exit code 0 only when every check holds."""
from __future__ import annotations

import argparse
import base64
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEEDS = ["Does weight decay change the double descent curve of random feature regression on synthetic data?",
         "How does label noise shift the optimal early stopping time for linear models trained by gradient descent?",
         "Is momentum more robust than plain gradient descent to ill-conditioned least squares problems?"]


def http(method: str, url: str, cookie: str = "", body: dict | None = None, timeout: float = 30):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if cookie:
        req.add_header("Cookie", f"rh_session={cookie}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw[:200].decode("utf-8", "replace")}


class Server:
    def __init__(self, data: Path, port: int, env: dict):
        self.data, self.port, self.env, self.proc, self.log = data, port, env, None, open(data / "server.log", "ab")
        self.base = f"http://127.0.0.1:{port}"

    def start(self) -> None:
        self.proc = subprocess.Popen([sys.executable, "-m", "rhweb.cli", "serve", "--host", "127.0.0.1", "--port", str(self.port)],
                                     cwd=ROOT, env=self.env, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        end = time.time() + 60
        while time.time() < end:
            try:
                if http("GET", self.base + "/healthz", timeout=2)[0] == 200:
                    return
            except OSError:
                pass
            if self.proc.poll() is not None:
                break
            time.sleep(0.2)
        raise SystemExit(f"the server did not start; see {self.data / 'server.log'}")

    def kill(self) -> None:
        """No goodbye: what a crash or an out-of-memory kill looks like."""
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.proc.wait(10)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(40)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                self.kill()


class Executor:
    """The other machine: `rhweb executor` with a data folder of its own."""

    def __init__(self, data: Path, env: dict):
        self.data, self.env, self.proc, self.log = data, env, None, open(data / "executor.log", "ab")

    def start(self) -> None:
        self.proc = subprocess.Popen([sys.executable, "-m", "rhweb.cli", "executor"], cwd=ROOT, env=self.env, stdout=self.log,
                                     stderr=subprocess.STDOUT, start_new_session=True)

    def kill(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.proc.wait(10)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(40)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                self.kill()


def make_accounts(data: Path, n: int) -> list[str]:
    """N accounts with a signed-in browser each; returns their session cookies."""
    sys.path.insert(0, str(ROOT))
    from itsdangerous import TimestampSigner
    from rhweb import billing, security
    from rhweb.db import DB, now
    db = DB(data / "platform.db")
    sessions, ledger = security.Sessions(db), billing.Ledger(db)
    signer = TimestampSigner(json.loads((data / "secrets.json").read_text())["session_secret"])
    cookies = []
    for i in range(n):
        uid = db.run("INSERT INTO users(login, name, auth, created) VALUES (?,?,?,?)", (f"load{i:02d}", f"Load {i:02d}", "github", now()))
        ledger.grant_signup(uid, 5000)
        sid = sessions.open(uid, "github")
        cookies.append(signer.sign(base64.b64encode(json.dumps({"sid": sid}).encode())).decode())
    return cookies


def rows(data: Path, sql: str) -> list[sqlite3.Row]:
    c = sqlite3.connect(f"file:{data / 'platform.db'}?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        return c.execute(sql).fetchall()
    finally:
        c.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--users", type=int, default=25)
    ap.add_argument("--jobs", type=int, default=4, help="RH_MAX_JOBS: studies at once")
    ap.add_argument("--pg", default=os.environ.get("RH_TEST_PG_URL", ""), help="Postgres URL for the line (default: in memory)")
    ap.add_argument("--kill", action="store_true", help="kill -9 the server once a quarter of the studies are done, then start it again")
    ap.add_argument("--executor", action="store_true", help="run the studies on a separate executor process (RH_EXECUTOR=remote)")
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--out", default="", help="write the result as JSON here")
    a = ap.parse_args()

    data = Path(tempfile.mkdtemp(prefix="stemma-load-"))
    os.chmod(data, 0o755)                       # in the container each study is a Unix user of its own and must be able to reach its folder
    env = {**os.environ, "RH_DATA_DIR": str(data), "RH_AGENT": "mock", "RH_MAX_JOBS": str(a.jobs), "RH_AUTO_START": "1", "RH_QUEUE_ORDER": "fifo",
           "RH_RATE_READ": "0", "RH_RATE_WRITE": "0", "RH_DEV_LOGIN": "0", "RH_PORT": str(a.port), "RH_MAX_QUEUE": "200",
           "RH_DAILY_STUDIES": "0", "RH_DAILY_STARTS": "0", "RH_PUBLIC_URL": "", "RH_ALLOWED_USERS": "", "RH_MOCK_REVIEW": "accept",
           "RH_MIN_PAGES": "1"}          # the demo study's paper is two pages; the length rule has its own tests
    for k in ("RH_QUEUE_URL", "RH_GITHUB_CLIENT_ID", "RH_GITHUB_CLIENT_SECRET", "RH_MAIL_FROM", "RH_RESEND_API_KEY", "TUNNEL_TOKEN"):
        env.pop(k, None)
    if a.pg:
        env.update(RH_QUEUE_URL=a.pg, RH_QUEUE_SITE="load-" + uuid.uuid4().hex[:8])
    box = None
    if a.executor:
        import hashlib
        import secrets
        token = secrets.token_urlsafe(48)
        env.update(RH_EXECUTOR="remote", RH_EXECUTOR_TOKEN_SHA256=hashlib.sha256(token.encode()).hexdigest())
        box_data = Path(tempfile.mkdtemp(prefix="stemma-load-box-"))
        os.chmod(box_data, 0o755)
        box_env = {k: v for k, v in env.items() if not k.startswith("RH_EXECUTOR") and k not in ("RH_QUEUE_URL", "RH_QUEUE_SITE")}
        box_env.update(RH_DATA_DIR=str(box_data), RH_SITE_URL=f"http://127.0.0.1:{a.port}", RH_EXECUTOR_TOKEN=token, RH_EXECUTOR_NAME="load-box")
        box = Executor(box_data, box_env)
    srv = Server(data, a.port, env)
    srv.start()
    out: dict = {"users": a.users, "places": a.jobs, "store": "postgres" if a.pg else "memory", "executor": "separate process" if a.executor else "in the server", "killed": False}
    problems: list[str] = []
    try:
        srv.stop()                              # the accounts are written with the server down, then it starts on them
        cookies = make_accounts(data, a.users)
        srv.start()
        if box:
            box.start()

        # ---- everyone submits at the same moment, answers the questions, and closes the page
        pids: list[str | None] = [None] * a.users
        errors: list[str] = []
        gate = threading.Barrier(a.users)

        def person(i: int) -> None:
            try:
                gate.wait(30)
                st, r = http("POST", srv.base + "/api/projects", cookies[i], {"seed": SEEDS[i % len(SEEDS)] + f" (variant {i})"})
                if st != 200:
                    raise RuntimeError(f"create answered {st}: {r}")
                pid = r["id"]
                end = time.time() + 120
                while True:
                    st, r = http("GET", f"{srv.base}/api/projects/{pid}", cookies[i])
                    if st == 200 and r.get("status") == "awaiting_answers":
                        break
                    if time.time() > end or (st == 200 and r.get("status") == "failed"):
                        raise RuntimeError(f"no questions for {pid}: {st} {r.get('status')} {r.get('error')}")
                    time.sleep(0.2)
                qs = (r.get("questions") or {}).get("questions") or []
                answers = {q["id"]: (q.get("options") or ["yes"])[0] if isinstance((q.get("options") or [None])[0], str) else "yes" for q in qs}
                st, r = http("POST", f"{srv.base}/api/projects/{pid}/answers", cookies[i], {"answers": answers})
                if st != 200:
                    raise RuntimeError(f"answers answered {st}: {r}")
                pids[i] = pid                   # from here this person is gone: nothing polls for them
            except Exception as e:
                errors.append(f"person {i}: {e}")

        t0 = time.time()
        people = [threading.Thread(target=person, args=(i,)) for i in range(a.users)]
        [t.start() for t in people]
        [t.join(180) for t in people]
        out["submit_seconds"] = round(time.time() - t0, 1)
        if errors or None in pids:
            problems += errors or ["a submission did not finish"]
            raise RuntimeError("intake failed")

        # ---- nobody is on the site. One observer watches the public numbers.
        st, q = http("GET", srv.base + "/api/queue")
        out["queue_right_after_submit"] = q
        if st != 200:
            problems.append(f"/api/queue answered {st}")
        st, mine = http("GET", f"{srv.base}/api/queue/{pids[-1]}", cookies[-1])
        out["one_persons_view"] = mine
        peak, seen_waiting, killed_at, restarts = 0, 0, None, 0
        # (with a separate executor the questions take a while, and the first studies can be over before the last answers are in)
        over_already = sum(1 for r in rows(data, "SELECT status FROM projects") if r["status"] in ("done", "failed", "cancelled"))
        end = time.time() + a.timeout
        while time.time() < end:
            try:
                st, q = http("GET", srv.base + "/api/queue", timeout=5)
            except OSError:
                st, q = 0, {}
            if st == 200:
                peak, seen_waiting = max(peak, int(q.get("running", 0))), max(seen_waiting, int(q.get("waiting", 0)))
            status = {r["id"]: r["status"] for r in rows(data, "SELECT id, status FROM projects")}
            done = sum(1 for p in pids if status.get(p) in ("done", "failed", "cancelled"))
            if a.kill and killed_at is None and done >= max(1, a.users // 4):
                before = {r["id"]: r["status"] for r in rows(data, "SELECT id, status FROM projects")}
                srv.kill()
                if box:                         # the other machine dies too, a moment later, in the middle of its studies
                    box.kill()
                killed_at = done
                out.update(killed=True, done_before_kill=done, running_at_kill=sum(1 for p in pids if before.get(p) == "running"),
                           queued_at_kill=sum(1 for p in pids if before.get(p) == "queued"))
                time.sleep(1.0)
                srv.start()
                if box:
                    box.start()
                restarts += 1
            if done == a.users:
                break
            time.sleep(0.5)
        out["drain_seconds"] = round(time.time() - t0, 1)
        out["peak_running"], out["peak_waiting"] = peak, seen_waiting

        # ---- the checks
        final = rows(data, "SELECT id, status, error, queued_at, started_at, attempts FROM projects ORDER BY queued_at, id")
        by = {r["id"]: r for r in final}
        missing = [p for p in pids if p not in by]
        not_done = [(p, by[p]["status"], (by[p]["error"] or "")[:120]) for p in pids if p in by and by[p]["status"] != "done"]
        out["finished"] = sum(1 for p in pids if p in by and by[p]["status"] == "done")
        if missing:
            problems.append(f"{len(missing)} studies are gone from the database")
        if not_done:
            problems.append(f"{len(not_done)} studies did not finish: {not_done[:3]}")
        if peak > a.jobs:
            problems.append(f"{peak} studies ran at once; the limit is {a.jobs}")
        if seen_waiting < a.users - a.jobs - over_already - 1:
            problems.append(f"the line was never longer than {seen_waiting}; expected about {a.users - a.jobs - over_already}")
        line = [r for r in final if r["id"] in set(pids)]
        overtakes = [(x["id"], y["id"]) for x, y in zip(line, line[1:])
                     if x["started_at"] is None or y["started_at"] is None or y["started_at"] < x["started_at"] - 0.25]
        out["order_checked_pairs"], out["overtakes"] = max(0, len(line) - 1), len(overtakes)
        if overtakes:
            problems.append(f"{len(overtakes)} studies started before one that queued earlier: {overtakes[:3]}")
        if a.kill and not out["killed"]:
            problems.append("the server was never killed (the run was too short)")
        out["restarted_runs"] = sum(1 for r in line if (r["attempts"] or 0) > 1)
        waits = sorted((r["started_at"] - r["queued_at"]) for r in line if r["started_at"] and r["queued_at"])
        if waits:
            out["wait_seconds"] = {"first": round(waits[0], 1), "median": round(waits[len(waits) // 2], 1), "last": round(waits[-1], 1)}
    except RuntimeError as e:
        problems.append(str(e))
    finally:
        if box:
            box.stop()
        srv.stop()
    out["problems"], out["ok"] = problems, not problems
    print(json.dumps(out, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(out, indent=1) + "\n")
    print(("PASS" if not problems else "FAIL") + f": {out.get('finished', 0)}/{a.users} finished, peak {out.get('peak_running')} at once "
          f"(limit {a.jobs}), {out.get('overtakes', '?')} out of order, server log {data / 'server.log'}")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
