"""The S-index: how much meaningful research an author has put into the library. The derivation and its tests are in
docs/S-INDEX.md; in short:

    q_p   = R_p x A_p                                    quality gate of paper p, in [0, 1]
            R_p  reproducibility: the platform traced every number and re-ran recorded runs that matched (1), traced but
                 not re-run (0.6), checked before the number trace existed (0.3), failed the check (0)
            A_p  standing at the venue: accepted 1, in review 0.5, rejected 0.15, finally rejected 0.1, withdrawn 0;
                 times (0.5 + 0.5 s_p) when the double-blind panel's mean score s_p (1..10, rescaled to [0, 1]) is known
    t     = q / sum(q)                                   trust is created only by papers that pass the gate (TrustRank)
    w_jp  = kind weight (cites 1, fork 1, improves +2, replicates 2) on an edge j -> p, after
            - self-links are removed (same owner),
            - each ordered pair of owners (u -> v) is paid sqrt(total weight) instead of the total (one admirer citing
              you forty times counts like six), and
            - reciprocated pairs are damped by (1 - 0.75 r_uv), r_uv = min(W_uv, W_vu) / max(W_uv, W_vu)
    pi    = (1 - d) t + d W^T pi  (W: damped weights over each paper's raw out-weight; what damping removed and the trust
                                   of papers that link to nothing go back to t; d = 0.85)
    C_p   = (d sum_j pi_j w_jp / out_j) / (d median_gated(pi))  citation-equivalents: 1 = one link from a typical paper
    m_p   = q_p (1/4 + C_p)                              meaningfulness of p (a verified paper nobody has built on yet
                                                         is worth a quarter of one citation-equivalent)
    S(a)  = sqrt( sum_{p of a} m_p )                     the author's S-index

Why a square root of a sum: Hirsch observed total citations N ~ a h^2 with a of 3-5, so sqrt(N) tracks h; here an author
with n papers that each carry about n citation-equivalents gets S ~ n, like the h-index, but S is smooth (no plateaus on
a young library), rewards a landmark paper without being dominated by it, and grows only as the square root of
volume. Papers that fail the gate add nothing and give no trust, so spam, citation rings of junk papers and
sock-puppet accounts move nobody.
"""
from __future__ import annotations

import math
import time
from collections import defaultdict

D = 0.85
KIND_WEIGHT = {"cites": 1.0, "fork": 1.0, "improves": 2.0, "replicates": 2.0}
RECIPROCITY = 0.75
STANDING = {"accepted": 1.0, "submitted": 0.5, "published": 0.5, "revise": 0.5, "revising": 0.5, "rejected": 0.15,
            "rejected_final": 0.1, "withdrawn": 0.0}
GATE = 0.05                         # below this a paper neither counts nor gives trust
BASE = 0.25                         # what a verified paper is worth before anyone builds on it, in citation-equivalents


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
    return (q if q >= GATE else 0.0), {"reproducibility": r, "standing": round(a, 4)}


def compute(papers: list[dict], edges: list[dict], d: float = D, iters: int = 200) -> dict:
    """papers: [{"id", "owner", "q"}]; edges: [{"src", "dst", "kind"}] (src builds on dst).
    Returns {"papers": {id: {q, C, m, received}}, "authors": {owner: {"S", "papers", "sum_m"}}}."""
    ids = [p["id"] for p in papers]
    owner = {p["id"]: p.get("owner") if p.get("owner") is not None else f"anon:{p['id']}" for p in papers}
    q = {p["id"]: max(0.0, float(p.get("q") or 0.0)) for p in papers}
    # 1. raw edge weights; self-links out
    raw: dict[tuple, float] = defaultdict(float)
    for e in edges:
        s, t, k = e.get("src"), e.get("dst"), e.get("kind")
        if s in q and t in q and s != t and owner[s] != owner[t] and k in KIND_WEIGHT:
            raw[(s, t)] += KIND_WEIGHT[k]
    # 2. per pair of owners: concave in the total, damped when reciprocated
    pair: dict[tuple, float] = defaultdict(float)
    for (s, t), w in raw.items():
        pair[(owner[s], owner[t])] += w
    w_eff: dict[tuple, float] = {}
    for (s, t), w in raw.items():
        u, v = owner[s], owner[t]
        tot, back = pair[(u, v)], pair.get((v, u), 0.0)
        r = min(tot, back) / max(tot, back) if back > 0 else 0.0
        scale = (math.sqrt(tot) / tot) * (1.0 - RECIPROCITY * r) if tot > 0 else 0.0
        w_eff[(s, t)] = w * scale
    # 3. TrustRank: trust comes only from papers that pass the gate
    total_q = sum(q.values())
    if total_q <= 0:
        tele = {i: 0.0 for i in ids}
    else:
        tele = {i: q[i] / total_q for i in ids}
    # a paper's trust is split over its links by their raw weight; the part the damping removed is not passed on (it
    # returns to the teleport, like the trust of a paper that links to nothing), so damping cannot be undone by
    # normalisation
    out = defaultdict(float)
    for (s, t), w in raw.items():
        out[s] += w
    sent = defaultdict(float)
    for (s, t), w in w_eff.items():
        sent[s] += w / out[s]
    pi = dict(tele)
    for _ in range(iters):
        kept_back = sum(pi[i] * (1.0 - sent[i]) for i in ids)
        new = {i: (1 - d) * tele[i] + d * kept_back * tele[i] for i in ids}
        for (s, t), w in w_eff.items():
            new[t] += d * pi[s] * w / out[s]
        delta = sum(abs(new[i] - pi[i]) for i in ids)
        pi = new
        if delta < 1e-12:
            break
    received = defaultdict(float)
    for (s, t), w in w_eff.items():
        received[t] += d * pi[s] * w / out[s]
    # one citation-equivalent: what one link from a typical gated paper (median trust, a single outgoing link) carries.
    # The median, not the mean: a few much-cited papers would otherwise make every citation worth less than one
    gated = sorted(pi[i] for i in ids if q[i] > 0)
    mid = (gated[len(gated) // 2] + gated[(len(gated) - 1) // 2]) / 2 if gated else 0.0
    unit = d * mid if mid > 0 else 1.0
    res, by_owner = {}, defaultdict(list)
    for i in ids:
        c = received[i] / unit if unit else 0.0
        m = q[i] * (BASE + c)
        res[i] = {"q": round(q[i], 4), "C": round(c, 4), "m": round(m, 4), "received": received[i]}
        by_owner[owner[i]].append(i)
    authors = {}
    for o, ps in by_owner.items():
        s = sum(res[i]["m"] for i in ps)
        authors[o] = {"S": round(math.sqrt(s), 2), "sum_m": round(s, 4), "papers": len(ps),
                      "counted": sum(1 for i in ps if res[i]["q"] > 0)}
    return {"papers": res, "authors": authors}


# ------------------------------------------------------------------ on the site
_CACHE: dict = {"key": None, "at": 0.0, "value": None}


def for_library(db, settings) -> dict:
    """The S-index of every author with a paper the library shows, cached until a paper or an edge changes."""
    from . import library
    key = (db.one(f"SELECT COUNT(*) AS n, MAX(updated_at) AS u FROM papers WHERE {library._visible(settings)}"),
           db.one("SELECT COUNT(*) AS n FROM paper_links"))
    key = (key[0]["n"], key[0]["u"], key[1]["n"])
    if _CACHE["key"] == key and time.time() - _CACHE["at"] < 300:
        return _CACHE["value"]
    rows = db.all(f"SELECT id, user_id, status, score, provenance FROM papers WHERE {library._visible(settings)}")
    papers, parts = [], {}
    for r in rows:
        qv, why = quality(r)
        papers.append({"id": r["id"], "owner": r["user_id"], "q": qv})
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
