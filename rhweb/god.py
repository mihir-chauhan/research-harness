"""The cross-study learner (the "GOD" view): it reads the research swarms of many studies, learns which starting biases
find improvements in which field, and proposes changes to how new swarms start. It never changes anything by itself.

What it may read (privacy):
- only studies whose owner said yes (users.research_consent = 1; off by default, switched on the owner's profile page),
  and the platform's own autonomous seed-corpus studies;
- of those, only the swarm's structure: field, bias keys, which rounds were kept, scores relative to the study's own
  baseline, round numbers. Never the seed, the brief, the code, the change descriptions or a person's directions;
- an account that is deleted takes its swarm records with it (rhweb/account.py), so it leaves the next aggregate.

How it learns (self-improvement with a gate):
1. `aggregate`: per field and bias, how often a lineage started with that bias reached the study's best result.
2. `propose`: a new per-field order of starting biases (the "priors"), ranked by a Beta-smoothed success rate on a
   training split of the studies; and plain-text notes on biases that never win in a field (prompt proposals).
3. the verifier (borrowed from off-policy evaluation of bandit policies, Li et al. 2011, "replay"): on a held-out split
   (fixed by a hash of the study id, never used for fitting), the share of each study's best gain that the first k
   biases of a policy would have reached. A proposal is kept only if it beats the current policy there by a margin
   with enough held-out studies; otherwise it is recorded as reverted.
4. a kept proposal waits for a person (admin page "Learner"). Approved priors are written to <data>/god/priors.json
   and used by the next swarms; approved prompt notes are only notes: changing a prompt is a code change that goes
   through review and the ship gate. Nothing here deploys anything.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from collections import defaultdict
from pathlib import Path

from rh import swarm as engine

from .db import DB, now

HOLDOUT = 0.3
MARGIN = 0.02
MIN_HOLDOUT = 20                    # held-out studies a proposal must be judged on (fewer: not enough evidence, reverted)
ALPHA = 0.05                        # the sign test's level, divided by the number of proposals judged in one run
PER_OWNER = 3                       # studies one account contributes at most (one prolific account cannot steer the priors)
K = 4                               # biases a swarm starts with
REACH = 0.9                         # a lineage "reaches" the best when its best gain is at least 90% of the study's


def priors_path(settings) -> Path:
    return Path(settings.data_dir) / "god" / "priors.json"


def approved_priors(settings) -> dict:
    try:
        return json.loads(priors_path(settings).read_text())
    except (OSError, ValueError):
        return {}


def biases_for(settings, field: str, n: int = K) -> list[str] | None:
    """The bias keys a new swarm in `field` starts with, when a person approved priors for it (else None: the default)."""
    p = approved_priors(settings)
    got = (p.get("fields") or {}).get(field) or (p.get("fields") or {}).get("*")
    known = {b["key"] for b in engine.BIASES}
    keys = [k for k in (got or []) if k in known][:n]
    return keys or None


# ------------------------------------------------------------------ reading
def _holdout(owner) -> bool:
    """Split by account, not by study: one person's studies are alike, so they all fall on one side."""
    return int(hashlib.sha256(f"god-split:{owner}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF < HOLDOUT


def studies(db: DB) -> list[dict]:
    """One record per consented study with a swarm: {"pid", "field", "holdout", "lineages": {bias: share of best}}."""
    rows = db.all("SELECT p.id, p.user_id, p.field, p.subfield FROM projects p JOIN users u ON u.id=p.user_id "
                  "WHERE u.research_consent=1 OR p.id IN (SELECT project_id FROM papers WHERE json_extract(ai, '$.origin')='seed-corpus')")
    out = []
    for r in rows:
        items = db.all("SELECT kind, data FROM swarm_items WHERE project_id=?", (r["id"],))
        meta = next((i["data"] for i in items if i["kind"] == "meta"), None)
        nodes = [i["data"] for i in items if i["kind"] == "node"]
        agents = {i["data"]["id"]: i["data"] for i in items if i["kind"] == "agent"}
        if not meta or not nodes:
            continue
        base = next((n.get("score") for n in nodes if n.get("round") == 0), None)
        if not isinstance(base, (int, float)) or base == 0:
            continue
        hi = bool(meta.get("higher_is_better"))

        def gain(x):
            return ((x - base) if hi else (base - x)) / abs(base)
        by_bias: dict[str, float] = defaultdict(lambda: 0.0)
        tried: dict[str, int] = defaultdict(int)
        late = 0
        for n in nodes:
            a = agents.get(n.get("agent") or "")
            if not a or not n.get("round"):
                continue
            key = (a.get("bias") or {}).get("key") or "?"
            if a.get("follower_of") or a.get("steered"):
                key = "follower" if a.get("follower_of") else "steered"
            tried[key] += 1
            if n.get("kept") and isinstance(n.get("score"), (int, float)):
                by_bias[key] = max(by_bias[key], gain(n["score"]))
        for a in agents.values():
            if (a.get("first_gain_round") or 0) > 2:
                late += 1
        best = max(by_bias.values(), default=0.0)
        if best <= 0:
            continue
        out.append({"pid": r["id"], "owner": r["user_id"], "field": r["field"] or "*", "holdout": _holdout(r["user_id"]), "best": best, "late": late,
                    "tried": dict(tried), "share": {k: max(0.0, v) / best for k, v in by_bias.items()}})
    per: dict = defaultdict(list)
    for r in sorted(out, key=lambda r: hashlib.sha256(r["pid"].encode()).hexdigest()):
        per[r["owner"]].append(r)
    return [r for rs in per.values() for r in rs[:PER_OWNER]]


def aggregate(recs: list[dict]) -> dict:
    """Per field and bias: studies where it ran, how often its lineage reached the best, its mean share of the best."""
    agg: dict = defaultdict(lambda: defaultdict(lambda: {"studies": 0, "reached": 0, "share": 0.0, "rounds": 0}))
    for r in recs:
        for f in {r["field"], "*"}:            # a study without a field is counted once in "*"
            for b, n in r["tried"].items():
                x = agg[f][b]
                x["studies"] += 1
                x["rounds"] += n
                s = r["share"].get(b, 0.0)
                x["share"] += s
                x["reached"] += 1 if s >= REACH else 0
    out = {}
    for f, bs in agg.items():
        out[f] = {b: {**x, "share": round(x["share"] / x["studies"], 4) if x["studies"] else 0.0,
                      "rate": round((1 + x["reached"]) / (2 + x["studies"]), 4)} for b, x in bs.items()}
    return out


# ------------------------------------------------------------------ the verifier
def _reach(policy: list[str], r: dict) -> float:
    return max((r["share"].get(b, 0.0) for b in policy[:K]), default=0.0)


def replay_score(policy: list[str], recs: list[dict]) -> float | None:
    """Mean over held-out studies of the best share the policy's first K biases reached (only biases the study ran count;
    a study that ran none of them scores 0 for the policy, so a policy cannot win by naming biases nobody tried)."""
    held = [r for r in recs if r["holdout"]]
    if not held:
        return None
    return sum(_reach(policy, r) for r in held) / len(held)


def sign_test(cand: list[str], cur: list[str], recs: list[dict]) -> tuple[int, int, float]:
    """Paired, on the held-out studies: how many the candidate does better on, worse on, and the one-sided p-value of
    that split under "no difference" (ties dropped)."""
    held = [r for r in recs if r["holdout"]]
    up = sum(1 for r in held if _reach(cand, r) > _reach(cur, r) + 1e-12)
    down = sum(1 for r in held if _reach(cand, r) < _reach(cur, r) - 1e-12)
    n = up + down
    p = sum(math.comb(n, k) for k in range(up, n + 1)) / 2 ** n if n else 1.0
    return up, down, p


def default_policy() -> list[str]:
    return [b["key"] for b in engine.BIASES]


def current_policy(settings, field: str) -> list[str]:
    return biases_for(settings, field, n=len(engine.BIASES)) or default_policy()


def propose(db: DB, settings) -> list[dict]:
    """Fit on the training split, score on the held-out split, record every proposal with its verdict."""
    recs = studies(db)
    train = [r for r in recs if not r["holdout"]]
    stats = aggregate(train)
    made = []
    known = {b["key"] for b in engine.BIASES}
    todo = []
    for field, bs in stats.items():
        ranked = sorted((b for b in bs if b in known), key=lambda b: (-bs[b]["rate"], -bs[b]["share"], b))
        if len(ranked) < 2:
            continue
        cand = ranked + [b for b in default_policy() if b not in ranked]
        cur = current_policy(settings, field)
        if cand[:K] != cur[:K]:
            todo.append((field, bs, ranked, cand, cur))
    for field, bs, ranked, cand, cur in todo:
        scope = [r for r in recs if r["field"] == field or field == "*"]
        before, after = replay_score(cur, scope), replay_score(cand, scope)
        held = len([r for r in scope if r["holdout"]])
        up, down, p = sign_test(cand, cur, scope)
        level = ALPHA / max(1, len(todo))          # Bonferroni: every field judged in this run is a test
        kept = (before is not None and after is not None and held >= MIN_HOLDOUT and after > before + MARGIN and p < level)
        why = ("" if kept else "not enough held-out studies" if held < MIN_HOLDOUT else
               "no better than the current order on the held-out studies" if not (after is not None and before is not None
                                                                                 and after > before + MARGIN) else
               f"not significant (sign test p = {p:.3g} >= {level:.3g})")
        body = {"field": field, "policy": cand[:K], "current": cur[:K], "evidence": {b: bs[b] for b in ranked},
                "train_studies": len([r for r in train if r["field"] == field or field == "*"]), "holdout_studies": held,
                "sign_test": {"better": up, "worse": down, "p": p, "level": level}, "why_reverted": why,
                "verifier": "replay on held-out studies (share of each study's best gain the first biases reached), "
                            "split by account, at most 3 studies per account, paired sign test with a Bonferroni level"}
        made.append(_record(db, "priors", field, f"Start swarms in {field} with {', '.join(cand[:K])}", body, before, after, kept))
    for field, bs in stats.items():                       # biases that never win: a note for a person, never applied
        for b, x in bs.items():
            if b in known and x["studies"] >= 4 and x["reached"] == 0 and x["share"] < 0.2:
                body = {"field": field, "bias": b, "evidence": x,
                        "note": f"In {x['studies']} studies of {field} the '{b}' lineage never reached the best result "
                                f"(mean share {x['share']:.2f}). Its prompt may be badly posed for this field, or it should not "
                                "start swarms here. A change to the prompt is a code change: make it in a pull request."}
                made.append(_record(db, "prompt", field, f"Bias '{b}' never wins in {field}", body, None, None, True, verdict="note"))
    return made


def _record(db: DB, kind: str, scope: str, title: str, body: dict, before, after, kept: bool, verdict: str | None = None) -> dict:
    same = db.one("SELECT id FROM god_proposals WHERE kind=? AND scope=? AND title=? AND (status IN ('awaiting_review','approved') "
                  "OR (status IN ('reverted','rejected') AND created > ?))",
                  (kind, scope, title, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 7 * 86400))))
    if same:
        return {"id": same["id"], "duplicate": True}
    pid = db.run("INSERT INTO god_proposals(created, kind, scope, title, body, baseline, candidate, verdict, status) VALUES (?,?,?,?,?,?,?,?,?)",
                 (now(), kind, scope, title, json.dumps(body), before, after, verdict or ("kept" if kept else "reverted"),
                  "awaiting_review" if kept else "reverted"))
    return {"id": pid, "kind": kind, "scope": scope, "title": title, "verdict": verdict or ("kept" if kept else "reverted"),
            "baseline": before, "candidate": after}


def decide(db: DB, settings, proposal_id: int, approve: bool, who: str) -> dict:
    p = db.one("SELECT * FROM god_proposals WHERE id=?", (proposal_id,))
    if not p or p["status"] != "awaiting_review":
        raise ValueError("this proposal is not waiting for a decision")
    db.run("UPDATE god_proposals SET status=?, reviewed_by=?, reviewed_at=? WHERE id=?",
           ("approved" if approve else "rejected", who[:60], now(), proposal_id))
    if approve and p["kind"] == "priors":
        body = json.loads(p["body"]) if isinstance(p["body"], str) else p["body"]
        cur = approved_priors(settings)
        cur.setdefault("fields", {})[body["field"]] = body["policy"]
        cur.setdefault("history", []).append({"t": now(), "field": body["field"], "policy": body["policy"], "proposal": proposal_id})
        path = priors_path(settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cur, indent=2) + "\n")
    return db.one("SELECT * FROM god_proposals WHERE id=?", (proposal_id,))


def overview(db: DB, settings) -> dict:
    recs = studies(db)
    consenting = db.one("SELECT COUNT(*) AS n FROM users WHERE research_consent=1")["n"]
    all_swarms = db.one("SELECT COUNT(DISTINCT project_id) AS n FROM swarm_items")["n"]
    return {"studies": len(recs), "holdout": len([r for r in recs if r["holdout"]]), "consenting_accounts": consenting,
            "swarms_total": all_swarms, "late_bloomers": sum(r["late"] for r in recs),
            "stats": aggregate(recs), "priors": approved_priors(settings),
            "proposals": db.all("SELECT * FROM god_proposals ORDER BY id DESC LIMIT 100"), "at": time.strftime("%Y-%m-%d %H:%M")}
