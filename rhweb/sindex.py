"""The S-index: how much meaningful research an author has put into the library. The derivation, its tests and the
attacks it was hardened against are in docs/S-INDEX.md; in short:

    q_p   = R_p x A_p                     quality gate of paper p, in [0, 1] (0 when not above 0.05)
            R_p  reproducibility from the platform's checks (1 re-run and matched, 0.6 traced only, 0.3 older, 0 failed)
            A_p  standing at the venue: accepted 1, in review 0.5, rejected 0.15, finally rejected 0.1, withdrawn 0,
                 times (0.5 + 0.5 s_p) with the panel's mean score s_p (1..10 rescaled to [0, 1])
    g_j   = q_j when j has been reviewed and judged worth building on (accepted, or a panel mean of at least 5), else 0:
            only such papers pass credit on, so a crowd of fresh accounts with unreviewed papers passes on none
    w_jp  = what j -> p (cites, forks, improves on, replicates) is worth, after
            - links between papers of one owner are dropped,
            - each ordered pair of owners u -> v is paid sqrt(number of u's papers that link to v's), not the number,
              and one paper of u that links to d papers of v passes sqrt(d) links' worth to them together, not d,
            - a pair whose credit comes back to u, directly or through one other owner, is damped by (1 - 0.9 r_uv)
              (r_uv: the returned share, capped at 1),
            - an improvement or a replication counts 1.5 (a fork or a citation 1)
    C_p   = sum_j g_j x w_jp x (1 + min(C0_j, 4) / 2)    citation-equivalents; C0_j is the same sum without the last
            factor: a link from a paper that others built on is worth up to three times one from a paper nobody did
    m_p   = q_p x (B_p + C_p)                  B_p = 1/4 for one of the author's ten best papers that are accepted or
                                               reproduced (q >= 0.6), else 0: volume alone cannot buy a score
    S(a)  = sqrt( sum_{p of a} m_p )

The unit is absolute (one link from one reviewed paper), so other people's spam cannot move anyone's score, and an author
with n papers that each have n independent citations from reviewed papers gets S ~ n, like the h-index.
"""
from __future__ import annotations

import math
import time
from collections import defaultdict

KIND_WEIGHT = {"cites": 1.0, "fork": 1.0, "improves": 1.5, "replicates": 1.5}
RECIPROCITY = 0.9
STANDING = {"accepted": 1.0, "submitted": 0.5, "published": 0.5, "revise": 0.5, "revising": 0.5, "rejected": 0.15,
            "rejected_final": 0.1, "withdrawn": 0.0}
GATE = 0.05                         # a paper must be above this to count at all
BASE = 0.25                         # what a verified paper is worth before anyone builds on it, in citation-equivalents
BASE_MIN_Q = 0.6                    # ... and only an accepted or reproduced one
BASE_MOST = 10                      # ... and only the author's ten best: volume alone cannot buy a score
GIVE_SCORE = 5.0                    # a reviewed paper passes credit on when accepted or its panel mean is at least this
SECOND_CAP = 4.0                    # how much a citing paper's own citations can raise what its link is worth


def reproducibility(provenance: dict | None) -> float:
    integ = (provenance or {}).get("integrity") if isinstance(provenance, dict) else None
    if not isinstance(integ, dict):
        return 0.3                  # published before the platform traced numbers: checked, but less strictly
    if integ.get("ok") is not True:
        return 0.0
    if integ.get("runs_reexecuted") and integ.get("reexecution_matched"):
        return 1.0
    if integ.get("runs_reexecuted"):
        return 0.0                  # re-run and did not match
    return 0.6


def standing(status: str | None, score: float | None) -> float:
    a = STANDING.get(status or "", 0.5)
    if isinstance(score, (int, float)) and math.isfinite(score):
        s = min(1.0, max(0.0, (float(score) - 1.0) / 9.0))         # the panel's overall scores are 1..10
        a *= 0.5 + 0.5 * s
    return a


def quality(paper: dict) -> tuple[float, dict]:
    r, a = reproducibility(paper.get("provenance")), standing(paper.get("status"), paper.get("score"))
    q = r * a
    return (q if q > GATE else 0.0), {"reproducibility": r, "standing": round(a, 4)}


def gives(paper: dict, q: float) -> float:
    """What a paper's links pass on: its quality once reviewers judged it worth building on, else nothing."""
    score = paper.get("score")
    reviewed_ok = paper.get("status") == "accepted" or (isinstance(score, (int, float)) and math.isfinite(score) and score >= GIVE_SCORE)
    return q if reviewed_ok and q > 0 else 0.0


def compute(papers: list[dict], edges: list[dict]) -> dict:
    """papers: [{"id", "owner", "q", "g"?}] (g: what its links pass on; default q); edges: [{"src", "dst", "kind"}]
    (src builds on dst). Returns {"papers": {id: {q, C, m}}, "authors": {owner: {"S", "papers", "sum_m", "counted"}}}."""
    ids = [p["id"] for p in papers]
    owner = {p["id"]: p.get("owner") if p.get("owner") is not None else f"anon:{p['id']}" for p in papers}
    q = {p["id"]: max(0.0, float(p.get("q") or 0.0)) for p in papers}
    g = {p["id"]: max(0.0, float(p["g"] if p.get("g") is not None else q[p["id"]])) for p in papers}
    # 1. one link per (src, dst) with its strongest kind; self-links out
    link: dict[tuple, float] = {}
    for e in edges:
        s, t, k = e.get("src"), e.get("dst"), e.get("kind")
        if s in q and t in q and s != t and owner[s] != owner[t] and k in KIND_WEIGHT:
            link[(s, t)] = max(link.get((s, t), 0.0), KIND_WEIGHT[k])
    # 2. owner pairs: how many of u's papers link to v's papers
    papers_uv: dict[tuple, set] = defaultdict(set)
    for (s, t) in link:
        papers_uv[(owner[s], owner[t])].add(s)
    n_uv = {k: len(v) for k, v in papers_uv.items()}
    out_owner: dict = defaultdict(dict)
    for (u, v), n in n_uv.items():
        out_owner[u][v] = n

    def returned(u, v) -> float:
        """The share of u -> v that comes back to u: directly, or through one other owner."""
        fwd = n_uv[(u, v)]
        back = n_uv.get((v, u), 0) + sum(math.sqrt(n_vx * n_uv.get((x, u), 0)) for x, n_vx in out_owner.get(v, {}).items()
                                         if x not in (u, v))
        return min(1.0, back / fwd) if fwd else 0.0
    scale = {}
    for (u, v), n in n_uv.items():
        scale[(u, v)] = (math.sqrt(n) / n) * (1.0 - RECIPROCITY * returned(u, v))
    # one citing paper's share of a pair is split over the owner's papers it links to (sqrt(d) in total, not d): one
    # reviewed paper that cites 400 papers of one owner is worth 20 links to that owner, not 400
    fan: dict[tuple, int] = defaultdict(int)
    for (s, t) in link:
        fan[(s, owner[t])] += 1
    w = {(s, t): k * scale[(owner[s], owner[t])] / math.sqrt(fan[(s, owner[t])]) for (s, t), k in link.items()}
    # 3. one level of "who cites matters": a citing paper's own citations raise its link's worth, capped
    c0 = defaultdict(float)
    for (s, t), x in w.items():
        c0[t] += g[s] * x
    C = defaultdict(float)
    for (s, t), x in w.items():
        C[t] += g[s] * x * (1.0 + min(c0[s], SECOND_CAP) / 2.0)
    res, by_owner = {}, defaultdict(list)
    for i in ids:
        res[i] = {"q": round(q[i], 4), "C": round(C[i] if q[i] > 0 else 0.0, 4), "base": False}
        by_owner[owner[i]].append(i)
    authors = {}
    for o, ps in by_owner.items():
        best = sorted((i for i in ps if q[i] >= BASE_MIN_Q), key=lambda i: (-q[i], i))[:BASE_MOST]
        for i in best:
            res[i]["base"] = True
        total = 0.0
        for i in ps:
            m = q[i] * ((BASE if res[i]["base"] else 0.0) + (C[i] if q[i] > 0 else 0.0))
            res[i]["m"] = round(m, 4)
            total += m
        authors[o] = {"S": round(math.sqrt(total), 2), "sum_m": round(total, 4), "papers": len(ps),
                      "counted": sum(1 for i in ps if q[i] > 0)}
    return {"papers": res, "authors": authors}


# ------------------------------------------------------------------ on the site
_CACHE: dict = {"key": None, "at": 0.0, "value": None}


def for_library(db, settings) -> dict:
    """The S-index of every author with a paper the library shows, cached until a paper or an edge changes."""
    from . import library
    key = (db.one(f"SELECT COUNT(*) AS n, MAX(updated_at) AS u FROM papers WHERE {library._visible(settings)}"),
           db.one("SELECT COUNT(*) AS n FROM paper_links"))
    key = (key[0]["n"], key[0]["u"], key[1]["n"], db.one("SELECT COUNT(*) AS n FROM users")["n"])
    if _CACHE["key"] == key and time.time() - _CACHE["at"] < 300:
        return _CACHE["value"]
    rows = db.all(f"SELECT id, user_id, former_owner, status, score, provenance FROM papers WHERE {library._visible(settings)}")
    papers, parts = [], {}
    for r in rows:
        qv, why = quality(r)
        # a paper kept after its account was deleted still belongs to that (former) account: deleting an account
        # cannot turn its papers into many independent citers
        own = r["user_id"] if r["user_id"] is not None else (f"former:{r['former_owner']}" if r.get("former_owner") else None)
        papers.append({"id": r["id"], "owner": own, "q": qv, "g": gives(r, qv)})
        parts[r["id"]] = why
    edges = db.all("SELECT src, dst, kind FROM paper_links")
    out = compute(papers, edges)
    for pid, why in parts.items():
        out["papers"][pid].update(why)
    _CACHE.update(key=key, at=time.time(), value=out)
    return out


def of_user(db, settings, user_id: int) -> dict:
    lib = for_library(db, settings)
    a = lib["authors"].get(user_id) or {"S": 0.0, "sum_m": 0.0, "papers": 0, "counted": 0}
    return a
