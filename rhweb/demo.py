"""A demo library for a test copy of the site (staging, a laptop), so the swarm view, forks, the fields graph, profiles and
the S-index have something to show. Never on the real site: `allowed` needs the demo agent (no model), an environment
label ("Staging") and an address that is not stemma.pub itself, and RH_DEMO_SEED=1.

What it makes, once, on an empty library (the staging disk is wiped at every deploy):
1. one real study, run end to end by the demo agent as a swarm (questions, brief, five biased agents, the verifier,
   a direction from its owner, the freeze, the paper), published by a demo account;
2. fourteen more papers that reuse that study's files under other titles, fields and demo authors, with forks,
   citations and improvements between them (a small library with a history), and swarm records for the learner.
Everything it makes belongs to demo accounts whose names say so; the env band on every page says the data is a test copy.
"""
from __future__ import annotations

import json
import logging
import os
import random
import shutil
import threading
import time
from urllib.parse import urlsplit

from .db import DB, now

log = logging.getLogger("rhweb.demo")

AUTHORS = [("demo-ines", "Ines Varga (demo)"), ("demo-kofi", "Kofi Mensah (demo)"), ("demo-lena", "Lena Park (demo)"),
           ("demo-ravi", "Ravi Iyer (demo)"), ("demo-sol", "Sol Herrera (demo)"), ("demo-tam", "Tam Nguyen (demo)"),
           ("demo-ring1", "Ring Member One (demo)"), ("demo-ring2", "Ring Member Two (demo)")]
# (title, field, subfield, author index, status, score)
PAPERS = [
    ("Adaptive Restart Schedules for Heavy-Ball Momentum on Ill-Conditioned Quadratics", "ml-theory-optimization", "", 0, "accepted", 7.6),
    ("Nesterov Look-Ahead Keeps Its Edge at Low Condition Numbers", "ml-theory-optimization", "", 1, "accepted", 7.1),
    ("Polyak Step Sizes Recovered by a Swarm of Biased Agents", "ml-theory-optimization", "", 2, "submitted", None),
    ("Learning-Rate Warmup as Implicit Preconditioning in Small Transformers", "nlp-llm", "", 3, "accepted", 8.2),
    ("Curriculum on Operand Size for Modular Arithmetic Grokking", "nlp-llm", "", 4, "revise", 5.4),
    ("Weight Decay Controls the Delay of Grokking in Two-Layer Networks", "nlp-llm", "", 0, "accepted", 7.9),
    ("Sim-to-Real Gap of a Quadruped Gait under Randomised Friction", "robotics", "", 5, "accepted", 7.3),
    ("Contact-Rich Grasping with Learned Compliance on a Planar Arm", "robotics", "", 1, "submitted", None),
    ("Reservoir Computing Predicts Lorenz-63 Trajectories Beyond Five Lyapunov Times", "physics", "", 2, "accepted", 6.8),
    ("Coarse-Grained Folding of a Beta-Hairpin with a Go-Like Potential", "biology", "", 3, "accepted", 7.0),
    ("Benzene Ring Strain under a Minimal Force Field: A Reproducibility Study", "chemistry-materials", "", 4, "rejected", 3.9),
    ("Mutual Citation as a Signal: A Note on Peer Effects", "multi-agent", "", 6, "rejected", 2.5),
    ("Peer Effects Revisited: Another Note", "multi-agent", "", 7, "rejected", 2.2),
    ("Peer Effects in Small Groups: Yet Another Note", "multi-agent", "", 6, "rejected", 2.0),
]
# (newer index, older index, kind); index 0..13 into PAPERS, -1 is the real study
LINKS = [(0, -1, "fork"), (0, -1, "improves"), (1, -1, "fork"), (2, -1, "fork"), (2, 0, "cites"), (2, 1, "cites"),
         (5, 4, "fork"), (5, 4, "improves"), (5, 3, "cites"), (4, 3, "cites"), (7, 6, "fork"), (7, 6, "cites"),
         (8, 3, "cites"), (9, 8, "cites"), (10, 9, "cites"), (1, 0, "cites"),
         (11, 12, "cites"), (12, 11, "cites"), (11, 13, "cites"), (13, 11, "cites"), (12, 13, "cites"), (13, 12, "cites")]


def allowed(settings) -> bool:
    host = (urlsplit(settings.public_url or "").hostname or "").lower()
    return (os.environ.get("RH_DEMO_SEED") == "1" and settings.agent_backend == "mock" and bool(settings.env_label)
            and host not in ("stemma.pub", "www.stemma.pub"))


def _user(db: DB, login: str, name: str, consent: bool = True) -> dict:
    u = db.one("SELECT * FROM users WHERE login=?", (login,))
    if not u:
        db.run("INSERT INTO users(login, name, auth, created, research_consent) VALUES (?,?,?,?,?)", (login, name, "demo", now(), 1 if consent else 0))
        u = db.one("SELECT * FROM users WHERE login=?", (login,))
    return u


def _wait(db: DB, pid: str, statuses: tuple, timeout: float = 1800) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        p = db.project(pid)
        if p["status"] in statuses:
            return p
        time.sleep(2)
    raise TimeoutError(f"demo study {pid} stuck in {db.project(pid)['status']}")


def run_study(db: DB, settings, runner, ledger, resolver, backend) -> tuple[dict, dict]:
    """The real study: the demo agent, as a swarm, with one direction from its owner while it runs."""
    from . import library
    from . import swarm as swarm_view
    owner = _user(db, "demo-mira", "Mira Stone (demo)")
    ledger.grant(owner["id"], 5000, note="demo library")
    pid = runner.create_project(owner, "Does heavy-ball momentum help on badly conditioned least squares, and how should it be tuned?")
    p = _wait(db, pid, ("awaiting_answers", "failed"))
    db.update_project(pid, field="ml-theory-optimization", subfield="")     # the demo agent's topic, whatever the seed routed to
    answers = {q["id"]: q["options"][0] for q in (p["questions"] or {}).get("questions", [])}
    runner.submit_answers(pid, answers)
    p = _wait(db, pid, ("awaiting_approval", "failed"))
    runner.start(pid, confirmed=int(p["est_credits"] or 0))
    end = time.time() + 900                       # the owner points at the swarm's best node once it has one
    while time.time() < end:
        st = swarm_view.state(db, pid)
        best = ((st.get("meta") or {}).get("summary") or {}).get("best_node")
        if best and best != "n0":
            swarm_view.add_steer(db, pid, best, "follow", "Push this further: try beta = 0.86 with the same step", owner["id"])
            break
        if db.project(pid)["status"] in ("done", "failed"):
            break
        time.sleep(2)
    p = _wait(db, pid, ("done", "failed"))
    if p["status"] != "done":
        raise RuntimeError(f"demo study failed: {p['error']}")
    from pathlib import Path
    paper = library.publish_workspace(db, settings, Path(p["workspace"]), user=owner, project=p, repo_url=None,
                                      field="ml-theory-optimization", subfield="",      # the demo agent's own topic
                                      backend_name=p["backend"], model=backend.model, resolver=resolver,
                                      seed=p["seed"])
    db.update_project(pid, paper_id=paper["id"])
    try:
        runner.start_review(paper["id"])
    except Exception:
        log.exception("demo: the review round could not start")
    return p, paper


def clone_library(db: DB, settings, source: dict, project: dict) -> list[str]:
    """Fourteen papers made from the real one's files, with authors, statuses and links of their own."""
    from . import links
    users = [_user(db, login, name, consent=not login.startswith("demo-ring")) for login, name in AUTHORS]
    src_dir = settings.library_dir / source["id"]
    ids = []
    rng = random.Random(7)
    for i, (title, field, sub, a, status, score) in enumerate(PAPERS):
        pid = db.next_paper_id()
        dest = settings.library_dir / pid
        shutil.copytree(src_dir, dest)
        row = {k: v for k, v in source.items()}
        prov = dict(row.get("provenance") or {})
        if status == "rejected" and i >= 11:      # the ring's papers also fail the number check: junk that should give no credit
            prov["integrity"] = {**(prov.get("integrity") or {}), "ok": False}
        abstract = (f"(Demo paper on a test copy of the site; its files are those of {source['id']}.) {title}. "
                    + str(source["abstract"])[:600])
        u = users[a]
        row.update({"id": pid, "project_id": None, "user_id": u["id"], "title": title, "abstract": abstract, "field": field,
                    "subfield": sub, "status": status, "score": score, "round": 1, "decision": None, "provenance": prov,
                    "authors": [{"name": u["name"], "github": None, "role": "demo author"}],
                    "published_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - (len(PAPERS) - i) * 86400 * 3)),
                    "updated_at": now()})
        cols = list(row)
        db.run(f"INSERT INTO papers({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
               tuple(json.dumps(row[c]) if isinstance(row[c], (list, dict)) else row[c] for c in cols))
        ids.append(pid)
    for new, old, kind in LINKS:
        links.add(db, ids[new], source["id"] if old < 0 else ids[old], kind,
                  "demo: steps_to_tol on cond1000" if kind == "improves" else "")
    # swarm records for the learner: the real study's tree, with the winning bias moved around per field
    st_rows = db.all("SELECT kind, item_id, data FROM swarm_items WHERE project_id=?", (project["id"],))
    # one record per (demo) account: the learner splits by account and counts at most three studies of one
    fields = ["ml-theory-optimization"] * 60 + ["robotics"] * 60
    for k, f in enumerate(fields):
        owner = _user(db, f"demo-swarm-{k:03d}", f"Demo swarm account {k + 1}")
        fake = f"demo{k:08x}"[:12]
        db.run("INSERT OR IGNORE INTO projects(id, user_id, seed, title, field, status, backend, created, updated) VALUES (?,?,?,?,?,?,?,?,?)",
               (fake, owner["id"], "(demo swarm record)", f"Demo swarm record {k + 1}", f, "done", "mock", now(), now()))
        # optimisation: the theory-guided lineage wins (a real pattern to learn); robotics: a coin flip (noise to reject)
        winner = "theory" if f == "ml-theory-optimization" else rng.choice(["mechanism", "scale", "contrarian", "borrow"])
        for r in st_rows:
            d = r["data"]
            if r["kind"] == "node" and d.get("round"):
                d = dict(d)
                won = d.get("bias") == winner
                d["kept"] = bool(won or rng.random() < 0.15)
                if isinstance(d.get("score"), (int, float)) and isinstance(st_rows, list):
                    d["score"] = d["score"] * (0.55 if won else rng.uniform(0.9, 1.2))
            db.run("INSERT OR REPLACE INTO swarm_items(project_id, kind, item_id, data, updated) VALUES (?,?,?,?,?)",
                   (fake, r["kind"], r["item_id"], json.dumps(d), now()))
    return ids


def seed(app) -> None:
    s, db = app.state.settings, app.state.db
    if db.one("SELECT COUNT(*) AS n FROM papers")["n"]:
        return
    try:
        p, paper = run_study(db, s, app.state.runner, app.state.ledger, app.state.resolver, app.state.backend)
        ids = clone_library(db, s, paper, p)
        log.info("demo library: %s and %d more papers", paper["id"], len(ids))
    except Exception:
        log.exception("demo library could not be made")


def start(app) -> None:
    if allowed(app.state.settings):
        threading.Thread(target=seed, args=(app,), daemon=True, name="demo-seed").start()
