"""The research swarm inside a study: rh/swarm.py is the engine (agents, verifier, keep/revert, allocator), this
module runs it during a study and shows it to people.

- `Orchestrator` runs the swarm's rounds, a few at once: it asks the engine who works next (`swarm.plan`), lets
  that agent make one change in its own worktree (`propose`: a model session in production, `MockAgents` with
  no model), and hands the change to the engine's verifier (`swarm.finish`). The owner's directions are taken in
  between rounds (`steering`). Everything that changes is sent as a "swarm" line on the study's progress stream.
- `record` keeps those lines in `swarm_items` (agents, nodes, a summary), which the study page polls; the same
  lines reach the site from an executor through its heartbeat, so the live view works for remote runs too.
- `add_steer` / `take_steer`: a person's direction on a node waits in `swarm_steer` until the run takes it.
"""
from __future__ import annotations

import json
import logging
import math
import os
import random
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from rh import swarm as engine
from rh.paths import ProjectPaths

from . import blind
from .db import DB, now

log = logging.getLogger("rhweb.swarm")
ACTIONS = ("follow", "adjust", "avoid")
NODE_KEYS = ("id", "round", "agent", "parent", "bias", "state", "change", "score", "scores", "ok", "kept", "breakthrough",
             "descriptor", "note", "artifacts", "minutes", "started", "finished", "extra", "files")
STEER_MAX = 600
STEER_PER_STUDY = 30                    # directions one study takes in all (each may add rounds: Orchestrator.STEER_BONUS_MAX)
STEER_GAP_S = 5                         # seconds between two directions on one study


def enabled(settings, backend_name: str = "") -> bool:
    """`RH_SWARM=on` offers the exploring levels (LEVELS) to the owners of studies. Off by default: with a model backend
    every round is a model session, so switching it on is a decision about cost (docs/SWARM.md). Nothing runs as a
    swarm unless its owner chose a level that does and confirmed the estimate for it."""
    return str(getattr(settings, "swarm", "off") or "off").lower() in ("on", "1", "true", "yes")


# ------------------------------------------------------------------ how widely a study explores (the owner's choice)
# extra_minutes: agent minutes the level adds to the estimate (billing.estimate prices them like the study's own);
# spend cap: the swarm stops giving out rounds once its sessions used `cap_factor` x those minutes at list price
LEVELS = {
    "single":   {"label": "Single pass", "swarm": False, "climb": False, "rounds": 0, "agents": 0, "parallel": 0,
                 "extra_minutes": 0,
                 "what": "One agent designs, runs and writes the study. The cheapest."},
    "focused":  {"label": "Focused", "swarm": False, "climb": True, "rounds": 4, "agents": 1, "parallel": 1,
                 "extra_minutes": 15,
                 "what": "One agent, plus up to 4 tuning rounds on a validation split before the main runs: "
                         "each change is kept only if the score improves."},
    "balanced": {"label": "Balanced", "swarm": True, "climb": False, "rounds": 8, "agents": 3, "parallel": 2,
                 "extra_minutes": 45,
                 "what": "A swarm of 3 agents with different starting ideas, 8 scored rounds. You can watch it and steer it."},
    # 3 starting agents, not 5: on 300 synthetic landscapes 3 reached more of the best gain in 16 rounds than 5 (validation
    # 0.36 vs 0.30; locked test split, scored once: 0.35 vs 0.30); breadth then comes from followers on each new best
    "wide":     {"label": "Wide", "swarm": True, "climb": False, "rounds": 16, "agents": 3, "parallel": 3,
                 "extra_minutes": 100,
                 "what": "A swarm of 3 agents with different starting ideas and 16 scored rounds, 3 at once; each new best "
                         "gets agents of its own that push it further. The widest search."},
}
DEFAULT_LEVEL = "single"
SWARM_LEVELS = tuple(k for k, v in LEVELS.items() if v["swarm"])
CAP_FACTOR = 2.0                        # a swarm's sessions may use at most twice the minutes its level was priced at
HALT_KEY = "swarm_halt"
LEDGER = ".swarm_platform.json"         # results/: rounds given out, the directions' bonus and the spend, across attempts


def read_ledger(pp) -> dict:
    try:
        d = json.loads((pp.results / LEDGER).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def level_of(p) -> str:
    v = (p.get("explore") if isinstance(p, dict) else None) or DEFAULT_LEVEL
    return v if v in LEVELS else DEFAULT_LEVEL


def estimate_for(brief: dict | None, level: str, mult=None) -> dict:
    """The study's estimate at an exploration level: its own minutes plus what the level adds."""
    from . import billing
    b = brief or {}
    lv = LEVELS.get(level) or LEVELS[DEFAULT_LEVEL]
    est = billing.estimate("quick", b.get("hardware", "cpu"), float(b.get("est_minutes", 30) or 30) + lv["extra_minutes"], mult)
    est["level"] = level if level in LEVELS else DEFAULT_LEVEL
    return est


def spend_cap_usd(settings, level: str) -> float:
    """The most a study's swarm sessions may use, at list price: its level's priced minutes x CAP_FACTOR, and never more
    than RH_SWARM_MAX_USD."""
    from . import billing
    lv = LEVELS.get(level) or LEVELS[DEFAULT_LEVEL]
    cap = lv["extra_minutes"] * billing.AGENT_USD_PER_MINUTE * CAP_FACTOR
    most = float(getattr(settings, "swarm_max_usd", 25.0) or 0)
    return round(min(cap, most) if most > 0 else cap, 2)


def halted(db: DB) -> bool:
    """The kill switch: the owner of the platform switched every swarm off (admin page, `rhweb swarm off`). New studies
    are offered no exploring level, and running swarms give out no new round, stop the ones going and freeze."""
    try:
        row = db.one("SELECT value FROM site_flags WHERE key=?", (HALT_KEY,))
    except Exception:                       # an unreadable switch is an off switch: never run a swarm we cannot stop
        log.exception("the swarm switch could not be read")
        return True
    return bool(row and row["value"] == "1")


def set_halt(db: DB, on: bool, note: str = "") -> None:
    db.run("INSERT INTO site_flags(key, value, updated, note) VALUES (?,?,?,?) "
           "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated, note=excluded.note",
           (HALT_KEY, "1" if on else "0", now(), str(note or "")[:200]))


class Halt:
    """`halted(db)` read at most every few seconds: the orchestrator asks between rounds and while a round runs."""

    def __init__(self, db: DB, every_s: float = 5.0):
        self.db, self.every_s, self.at, self.value = db, every_s, 0.0, False

    def __call__(self) -> bool:
        if time.time() - self.at >= self.every_s:
            self.value, self.at = halted(self.db), time.time()
        return self.value


def daily_limit(settings, plan: str) -> int:
    """Swarm studies one account may start in 24 hours: RH_SWARM_DAILY, five times that on Pro (0: no limit)."""
    n = int(getattr(settings, "swarm_daily", 1) or 0)
    return n * 5 if (n and plan == "pro") else n


def levels_for(db: DB, settings, user: dict, plan: str = "basic", project_id: str | None = None) -> dict:
    """What this account may choose now: {level: None (available) or the reason it is not}."""
    out: dict = {}
    on, stopped = enabled(settings), halted(db)
    offered = set(getattr(settings, "swarm_levels", None) or LEVELS)
    used = active = 0
    if on and not stopped:
        used = (db.one("SELECT COUNT(DISTINCT project_id) AS n FROM swarm_starts WHERE user_id=? AND at>? AND project_id<>?",
                       (user["id"], time.time() - 86400, project_id or "")) or {"n": 0})["n"]
        active = (db.one("SELECT COUNT(*) AS n FROM projects WHERE explore IN (%s) AND status IN ('queued','running') AND id<>?"
                         % ",".join("?" * len(SWARM_LEVELS)), (*SWARM_LEVELS, project_id or "")) or {"n": 0})["n"]
    limit, most = daily_limit(settings, plan), int(getattr(settings, "swarm_max_active", 3) or 0)
    for k, lv in LEVELS.items():
        if k == "single":
            out[k] = None
        elif not on or k not in offered:
            out[k] = "not offered on this site"
        elif stopped:
            out[k] = "switched off for now; Single pass still works"
        elif lv["swarm"] and limit and used >= limit:
            out[k] = (f"{limit} swarm {'study' if limit == 1 else 'studies'} a day on your plan; the next one opens 24 hours "
                      "after your last start" + ("" if plan == "pro" else ". Pro has five times as many"))
        elif lv["swarm"] and most and active >= most:
            out[k] = "every swarm place is taken right now; try again in a while"
        else:
            out[k] = None
    return out


def note_start(db: DB, user_id: int, project_id: str, level: str) -> None:
    if level in SWARM_LEVELS:
        db.run("INSERT INTO swarm_starts(user_id, project_id, level, at) VALUES (?,?,?,?)", (user_id, project_id, level, time.time()))


def admin_status(db: DB, settings) -> dict:
    active = (db.one("SELECT COUNT(*) AS n FROM projects WHERE explore IN (%s) AND status IN ('queued','running')"
                     % ",".join("?" * len(SWARM_LEVELS)), SWARM_LEVELS) or {"n": 0})["n"]
    starts = (db.one("SELECT COUNT(*) AS n FROM swarm_starts WHERE at>?", (time.time() - 86400,)) or {"n": 0})["n"]
    offered = [LEVELS[k]["label"] for k in LEVELS if k in (getattr(settings, "swarm_levels", None) or LEVELS)]
    return {"enabled": enabled(settings), "halted": halted(db), "active": active, "starts_24h": starts, "levels": offered,
            "daily": daily_limit(settings, "basic"), "daily_pro": daily_limit(settings, "pro"),
            "max_active": int(getattr(settings, "swarm_max_active", 0) or 0), "max_usd": float(getattr(settings, "swarm_max_usd", 0) or 0)}


def run_plan(settings, level: str) -> dict:
    """What a run at `level` is told (RunContext fields)."""
    lv = LEVELS.get(level) or LEVELS[DEFAULT_LEVEL]
    rounds = int(getattr(settings, "swarm_rounds", 0) or 0)
    return {"swarm": bool(lv["swarm"]), "climb": bool(lv["climb"]),
            "swarm_rounds": min(rounds, lv["rounds"]) if rounds else lv["rounds"],
            "swarm_parallel": max(1, min(int(getattr(settings, "swarm_parallel", 3) or 3), lv["parallel"] or 1)),
            "swarm_agents": lv["agents"], "swarm_max_usd": spend_cap_usd(settings, level) if lv["swarm"] else 0.0}


# ------------------------------------------------------------------ what the page sees
def _text(x, n: int = 400) -> str:
    return blind.scrub_prose(" ".join(str(x or "").split()))[:n]


def compact_node(n: dict) -> dict:
    out = {k: n.get(k) for k in NODE_KEYS if k in n}
    out["change"] = _text(n.get("change"), 400)
    if n.get("note"):
        out["note"] = _text(n.get("note"), 300)
    out["files"] = [str(f)[:120] for f in (n.get("files") or [])][:12]
    out["artifacts"] = [str(f)[:160] for f in (n.get("artifacts") or [])][:12]
    return out


def compact_agent(a: dict) -> dict:
    b = a.get("bias") or {}
    st = a.get("steered") or None
    return {"id": a["id"], "bias": {"key": b.get("key"), "label": _text(b.get("label"), 90), "prompt": _text(b.get("prompt"), 400)},
            "status": a.get("status", "active"), "rounds": a.get("rounds", 0), "wins": a.get("wins", 0),
            "head_node": a.get("head_node"), "head_score": a.get("head_score"), "origin": a.get("origin"),
            "follower_of": a.get("follower_of"), "steered": {"text": _text(st.get("text"), 300), "action": st.get("action")} if st else None,
            "first_gain_round": a.get("first_gain_round")}


def meta_of(st: dict) -> dict:
    s = engine.summary(st)
    s.pop("per_agent", None)
    return {"metric": st["metric"], "higher_is_better": st["higher_is_better"], "task": st["task"], "seeds": st["seeds"],
            "max_rounds": st["max_rounds"], "max_parallel": st["max_parallel"], "floor": st["floor"], "follow": st["follow"],
            "sota": st.get("sota"), "summary": s, "frozen": bool(st.get("frozen")),
            "champion": (st.get("frozen") or {}).get("champion")}


def lines_for(st: dict) -> list[dict]:
    """The whole swarm as progress lines (sent once at the start and after a resume)."""
    out = [{"type": "meta", "meta": meta_of(st)}]
    out += [{"type": "agent", "agent": compact_agent(a)} for a in st["agents"]]
    out += [{"type": "node", "node": compact_node(n)} for n in st["nodes"]]
    return out


def record(db: DB, pid: str, message: str) -> str | None:
    """Keep one "swarm" progress line. Returns a sentence for the activity log when the line is worth one."""
    try:
        d = json.loads(message)
    except (ValueError, TypeError):
        return None
    if not isinstance(d, dict):
        return None
    kind = d.get("type")
    if kind == "node" and isinstance(d.get("node"), dict) and d["node"].get("id"):
        item, iid = compact_node(d["node"]), str(d["node"]["id"])[:16]
    elif kind == "agent" and isinstance(d.get("agent"), dict) and d["agent"].get("id"):
        item, iid = d["agent"], str(d["agent"]["id"])[:16]
        item["bias"] = {k: _text((item.get("bias") or {}).get(k), 400) for k in ("key", "label", "prompt")}
    elif kind == "meta" and isinstance(d.get("meta"), dict):
        item, iid = d["meta"], "meta"
    else:
        return None
    db.run("INSERT INTO swarm_items(project_id, kind, item_id, data, updated) VALUES (?,?,?,?,?) "
           "ON CONFLICT(project_id, kind, item_id) DO UPDATE SET data=excluded.data, updated=excluded.updated",
           (pid, kind, iid, json.dumps(item), now()))
    if kind == "node" and item.get("state") == "done" and item.get("round"):
        if item.get("breakthrough"):
            return f"Swarm: {item['id']} by agent {item.get('agent')} is the new best ({_fmt(item.get('score'))}): {item.get('change', '')[:160]}"
        if item.get("kept"):
            return f"Swarm: agent {item.get('agent')} improved its own line at {item['id']} ({_fmt(item.get('score'))})"
    return None


def _fmt(x) -> str:
    return "n/a" if not isinstance(x, (int, float)) or (isinstance(x, float) and math.isnan(x)) else f"{x:.4g}"


def state(db: DB, pid: str) -> dict:
    rows = db.all("SELECT kind, item_id, data FROM swarm_items WHERE project_id=?", (pid,))
    meta = next((r["data"] for r in rows if r["kind"] == "meta"), None)
    agents = sorted((r["data"] for r in rows if r["kind"] == "agent"), key=lambda a: int(re.sub(r"\D", "", a["id"]) or 0))
    nodes = sorted((r["data"] for r in rows if r["kind"] == "node"), key=lambda n: n.get("round") or 0)
    steer = db.all("SELECT id, node_id, action, text, created, taken FROM swarm_steer WHERE project_id=? ORDER BY id", (pid,))
    return {"meta": meta, "agents": agents, "nodes": nodes, "steer": steer}


def public_tree(st: dict) -> dict:
    """What a published paper shows of its swarm: the tree and the agents, no direction text of its owner (an agent a
    direction made carries a fixed label and no prompt)."""
    agents, steered = [], set()
    for a in st.get("agents") or []:
        a = {**a, "steered": bool(a.get("steered"))}
        if a["steered"] or (a.get("bias") or {}).get("key") == "steered":
            a["bias"] = {"key": "steered", "label": "Steered by the owner", "prompt": ""}
            steered.add(a["id"])
        agents.append(a)
    # a steered agent's description of its change may repeat the owner's words: the public tree keeps its score, not the text
    nodes = [{**n, "change": "a change the study's owner asked for"} if n.get("agent") in steered else n for n in st.get("nodes") or []]
    return {"meta": st.get("meta"), "agents": agents, "nodes": nodes}


# ------------------------------------------------------------------ steering
def add_steer(db: DB, pid: str, node_id: str, action: str, text: str, user_id: int | None) -> int:
    if action not in ACTIONS:
        raise ValueError("action must be follow, adjust or avoid")
    if not re.fullmatch(r"n\d{1,5}", node_id or ""):
        raise ValueError("no such node")
    text = " ".join(str(text or "").split())[:STEER_MAX]
    if action != "avoid" and len(text) < 3:
        raise ValueError("say what the agents should do there")
    return db.run("INSERT INTO swarm_steer(project_id, node_id, action, text, user_id, created) VALUES (?,?,?,?,?,?)",
                  (pid, node_id, action, text, user_id, now()))


def take_steer(db: DB, pid: str) -> list[dict]:
    """The directions the run has not taken yet; they are marked taken (a direction is acted on once)."""
    out = []
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        for r in c.execute("SELECT id, node_id, action, text FROM swarm_steer WHERE project_id=? AND taken IS NULL ORDER BY id LIMIT 20",
                           (pid,)).fetchall():
            out.append({"id": r["id"], "node": r["node_id"], "action": r["action"], "text": r["text"]})
            c.execute("UPDATE swarm_steer SET taken=? WHERE id=?", (now(), r["id"]))
        c.execute("COMMIT")
    return out


# ------------------------------------------------------------------ running it
class Orchestrator:
    """Runs an initialised swarm (results/swarm.json) to its budget, `parallel` rounds at once.

    The engine's steps that touch the study's code (allocating a round into a worktree, running the verifier on what an
    agent wrote, steering, closing) go through `call` (`rh swarm ...` behind the same guard as every model-written
    command); this process only reads the state file to show it."""

    STEER_BONUS_MAX = 8                 # rounds the owner's directions may add to the platform's budget, at most

    def __init__(self, ws: Path, propose, emit, cancel: threading.Event, *, call, steering=None, parallel: int = 3,
                 poll_s: float = 0.5, max_rounds: int = 0, halt=None, spent=None, max_usd: float = 0.0):
        self.ws, self.pp = Path(ws), ProjectPaths(Path(ws))
        self.propose, self.emit, self.cancel, self.call = propose, emit, cancel, call
        self.steering, self.parallel, self.poll_s = steering, max(1, int(parallel)), poll_s
        # the platform's own limits, whatever results/swarm.json says (a stage agent wrote that file): rounds given out,
        # the kill switch, and the model spend of the swarm's sessions
        self.max_rounds, self.halt, self.spent, self.max_usd = int(max_rounds or 0), halt, spent, float(max_usd or 0)
        # what earlier attempts of this study gave out and spent (a lost lease, a restart): the budget is for the study,
        # not for each attempt. Kept in a file of the platform's, beside swarm.json (no round session can write there)
        self.ledger = self.pp.results / LEDGER
        prior = read_ledger(self.pp)
        self.given, self.bonus, self.usd_before = int(prior.get("given", 0)), int(prior.get("bonus", 0)), float(prior.get("usd", 0.0))

    def used_usd(self) -> float:
        try:
            now_ = float(self.spent() or 0) if self.spent is not None else 0.0
        except Exception:
            log.exception("the swarm's spend could not be read")
            raise
        return self.usd_before + now_

    def save_ledger(self) -> None:
        try:
            usd = self.used_usd()
        except Exception:
            usd = self.usd_before
        try:
            tmp = self.ledger.with_name(self.ledger.name + ".tmp")
            tmp.write_text(json.dumps({"given": self.given, "bonus": self.bonus, "usd": round(usd, 4), "t": now()}) + "\n")
            tmp.replace(self.ledger)
        except OSError:
            log.exception("the swarm's ledger could not be written")

    def _halted(self) -> bool:
        try:
            return bool(self.halt and self.halt())
        except Exception:                       # a switch that cannot be read stops the swarm (never the study)
            log.exception("the swarm switch could not be read")
            return True

    def _limit(self) -> str | None:
        """Why the platform gives out no more rounds, or None."""
        if self._halted():
            return "swarms were switched off on this site"
        if self.max_rounds and self.given >= self.max_rounds + self.bonus:
            return f"round budget used ({self.given}/{self.max_rounds + self.bonus})"
        if self.max_usd and self.spent is not None:
            try:
                used = self.used_usd()
            except Exception:
                return "its spend could not be read"
            if used >= self.max_usd:
                return f"spend cap reached (${used:.2f} of ${self.max_usd:.2f} at list price)"
        return None

    def send(self, d: dict) -> None:
        try:
            self.emit("swarm", json.dumps(d, default=str))
        except Exception:                       # the live view is a view: a lost line never stops the research
            log.exception("a swarm line could not be sent")

    def send_all(self) -> None:
        st = engine.load(self.pp)
        if st:
            for line in lines_for(st):
                self.send(line)

    def _rh(self, *args: str) -> tuple[int, str]:
        r = self.call(*args)
        return r.returncode, (r.stdout or "") + (r.stderr or "")

    def _steer(self) -> bool:
        """Take the owner's new directions; True when one was followed."""
        if not self.steering:
            return False
        try:
            asked = self.steering() or []
        except Exception:
            log.exception("could not read the owner's directions")
            return False
        took = False
        for s in asked:
            code, out = self._rh("swarm", "steer", str(s["node"]), str(s.get("text") or ""), "--action", str(s.get("action") or "follow"))
            if code != 0:                       # a node that does not exist, a full swarm: said in the log, not fatal
                self.emit("log", f"Swarm: the direction on {s.get('node')} could not be followed: {blind.tail(out, 200)}", None)
                continue
            try:
                rec = json.loads(out[out.index("{"):])
            except ValueError:
                rec = {}
            st = engine.load(self.pp)
            if rec.get("agent"):
                self.send({"type": "agent", "agent": compact_agent(engine.agent(st, rec["agent"]))})
            self.send({"type": "meta", "meta": meta_of(st)})
            self.emit("log", f"Swarm: your direction on {s['node']} was taken ({s.get('action') or 'follow'})", None)
            took = True
        return took

    def _round(self, job: dict) -> str:
        change, family = "", None
        try:
            got = self.propose(job) or {}
            change, family = str(got.get("change") or ""), got.get("family")
        except Exception as e:                  # an agent that fails leaves its worktree as it was: the verifier sees no change
            if self.cancel.is_set():
                raise
            log.warning("swarm round %s: the agent failed: %s", job["node"], e)
            change = f"the agent stopped: {str(e)[:160]}"
        args = ["swarm", "finish", job["node"], change or "(no description)"]
        if family:
            args += ["--family", re.sub(r"[^a-z0-9_-]", "", str(family).lower())[:24] or "other"]
        code, out = self._rh(*args)
        if code != 0:                           # the round is closed as reverted, never left running (freeze would refuse)
            log.warning("swarm round %s could not be scored: %s", job["node"], blind.tail(out, 300))
            self._rh("swarm", "abandon", "--node", job["node"])
        return job["node"]

    def _plan(self, k: int) -> tuple[list[dict], str | None]:
        code, out = self._rh("swarm", "plan", "-k", str(k))
        if code == engine.STOP_EXIT:
            return [], out.strip().splitlines()[-1][:200] if out.strip() else "stopped"
        if code != 0:
            raise RuntimeError(f"rh swarm plan failed: {blind.tail(out, 300)}")
        return json.loads(out[out.index("["):]), None

    def run(self) -> dict:
        from .agent.backends import Cancelled
        self._rh("swarm", "abandon")            # a round left half done by an interrupted attempt is closed first
        self.send_all()
        running: dict = {}
        stopped = None                          # why the engine allocates no more rounds (budget, target)
        try:
            with ThreadPoolExecutor(max_workers=self.parallel, thread_name_prefix="swarm") as ex:
                while True:
                    self.save_ledger()      # checkpoint live spend, including attempts interrupted mid-round
                    if self.cancel.is_set():
                        for f in running:
                            f.cancel()
                        raise Cancelled("cancelled")
                    if self._steer():
                        stopped = None              # a direction adds rounds: the swarm may go on
                        self.bonus = min(self.STEER_BONUS_MAX, self.bonus + 2)
                        self.save_ledger()
                    cap = self._limit()
                    if cap and cap != stopped:
                        # with the kill switch the backend's `halt` also stops the rounds going now (their sessions and verifiers)
                        self.emit("log", f"Swarm: no new rounds: {cap}", None)
                    if cap:
                        stopped = cap
                    room = self.parallel - len(running)
                    if self.max_rounds:
                        room = min(room, max(0, self.max_rounds + self.bonus - self.given))
                    if room > 0 and stopped is None:
                        jobs, stopped = self._plan(room)
                        self.given += len(jobs)
                        if jobs:
                            self.save_ledger()
                        st = engine.load(self.pp)
                        for j in jobs:
                            running[ex.submit(self._round, j)] = j
                            self.send({"type": "node", "node": compact_node(engine.node(st, j["node"]))})
                            self.send({"type": "agent", "agent": compact_agent(engine.agent(st, j["agent"]))})
                        if not jobs and not running and stopped is None:
                            stopped = "no agent left to run (every agent is parked)"
                    if not running:
                        break
                    done, _ = wait(list(running), timeout=self.poll_s, return_when=FIRST_COMPLETED)
                    for f in done:
                        j = running.pop(f)
                        try:
                            nid = f.result()
                        except Cancelled:
                            raise
                        except Exception as e:      # one round that breaks is closed as reverted; the swarm goes on
                            if self.cancel.is_set():
                                raise Cancelled("cancelled") from None
                            log.exception("swarm round %s broke", j["node"])
                            self.emit("log", f"Swarm: round {j['node']} could not be completed ({type(e).__name__}); it counts as reverted", None)
                            self._rh("swarm", "abandon", "--node", j["node"])
                            nid = j["node"]
                        st = engine.load(self.pp)
                        self.send({"type": "node", "node": compact_node(engine.node(st, nid))})
                        for a in st["agents"]:      # the round's agent, and any followers its breakthrough made
                            if a["id"] == j["agent"] or a.get("follower_of") == nid:
                                self.send({"type": "agent", "agent": compact_agent(a)})
                        self.send({"type": "meta", "meta": meta_of(st)})
        finally:
            # ThreadPoolExecutor has joined every worker: their final metering is now available.
            self.save_ledger()
        self._rh("swarm", "abandon")            # nothing is left running when the swarm is frozen
        st = engine.load(self.pp)
        self.send({"type": "meta", "meta": meta_of(st)})
        self.emit("log", f"Swarm finished: {stopped or 'budget used'}", None)
        return st


# ------------------------------------------------------------------ the agents without a model
class MockAgents:
    """The demo backend's agents: no model, but real changes to a real config, scored by the real verifier. Each
    bias moves the knobs its own way, so the tree has the shape a real swarm has: lines that win, lines that lose,
    followers on a breakthrough, a person's direction taken."""

    CONFIG = "experiments/configs/momentum.json"

    def __init__(self, kappa: float = 1000.0):
        self.kappa = kappa

    def _read(self, wt: Path) -> dict:
        try:
            return json.loads((wt / self.CONFIG).read_text())
        except (OSError, ValueError):
            return {"beta": 0.9, "lr_scale": 1.0, "restart": 0, "nesterov": 0}

    def __call__(self, job: dict) -> dict:
        wt = Path(job["worktree"])
        cfg = self._read(wt)
        old = dict(cfg)
        rng = random.Random(job["node"])
        key = (job.get("bias") or {}).get("key", "")
        prompt = (job.get("bias") or {}).get("prompt", "")
        family = key
        if key == "theory":
            sk = math.sqrt(self.kappa)
            cfg["beta"] = round(((sk - 1) / (sk + 1)) ** 2, 4)
            cfg["lr_scale"] = round(4.0 / (1 + 1 / sk) ** 2 * rng.uniform(0.85, 1.0), 3)
            why = "heavy-ball optimum for a quadratic with condition number kappa (Polyak's rate)"
        elif key == "borrow":
            if not cfg.get("nesterov"):
                cfg["nesterov"] = 1
                why = "Nesterov's look-ahead gradient, borrowed from accelerated methods for convex optimisation"
            else:
                cfg["restart"] = 1
                why = "adaptive restart (O'Donoghue and Candes), borrowed from control: reset momentum when it overshoots"
        elif key == "mechanism":
            if not cfg.get("restart"):
                cfg["restart"] = 1
                why = "the slow phase is oscillation along the stiff direction: restart momentum when the loss rises"
            else:
                cfg["beta"] = round(min(0.99, cfg["beta"] + 0.03), 3)
                why = "more momentum now that restarts remove the oscillation"
        elif key == "contrarian":
            cfg["beta"] = round(max(0.0, cfg["beta"] - rng.uniform(0.2, 0.4)), 3)
            why = "less momentum than the field's default"
        elif key == "simplify":
            if cfg.get("nesterov") or cfg.get("restart"):
                cfg["nesterov"], cfg["restart"] = 0, 0
                why = "remove the extras: plain heavy ball"
            else:
                cfg["lr_scale"] = round(cfg["lr_scale"] * rng.uniform(1.05, 1.3), 3)
                why = "the simplest knob: a larger step"
        elif key == "scale":
            cfg["lr_scale"] = round(cfg["lr_scale"] * rng.choice([0.8, 1.25, 1.5]), 3)
            why = "one step along the step-size axis"
        elif key == "transplant":
            cfg["restart"] = 1 - int(cfg.get("restart") or 0)
            why = "bring the other lineage's restart choice into the best node"
        elif key == "stress":
            cfg["lr_scale"] = round(cfg["lr_scale"] * rng.uniform(0.9, 1.1), 3)
            cfg["beta"] = round(min(0.99, max(0.0, cfg["beta"] + rng.uniform(-0.02, 0.02))), 4)
            why = "nudge both knobs to find where the best node breaks"
        elif key == "steered":
            m = re.search(r"(beta|lr_scale|lr|step)\s*(?:=|to)\s*([0-9.]+)", prompt)
            if m:
                k = {"lr": "lr_scale", "step": "lr_scale"}.get(m.group(1), m.group(1))
                cfg[k] = float(m.group(2))
                why = "as the owner asked"
            else:
                cfg["beta"] = round(min(0.99, max(0.0, cfg["beta"] + rng.uniform(-0.03, 0.03))), 4)
                why = "the owner's direction, as a small change of the momentum"
            family = "steered"
        else:                                   # refine, or a bias this demo does not know
            k = rng.choice(["beta", "lr_scale"])
            cfg[k] = round(cfg[k] * rng.uniform(0.95, 1.05), 4) if k == "lr_scale" else round(min(0.99, cfg[k] + rng.uniform(-0.02, 0.02)), 4)
            why = f"small refinement of {k}"
        (wt / self.CONFIG).parent.mkdir(parents=True, exist_ok=True)
        (wt / self.CONFIG).write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n")
        moved = ", ".join(f"{k} {old.get(k)} -> {v}" for k, v in sorted(cfg.items()) if old.get(k) != v) or "no change"
        # a person watching the live view should see a round run and be able to point at a node before the swarm ends
        # (RH_MOCK_ROUND_SECONDS; the tests set nothing and run at full speed)
        time.sleep(float(os.environ.get("RH_MOCK_ROUND_SECONDS") or 0.2))
        return {"change": f"{moved} ({why})", "family": family}
