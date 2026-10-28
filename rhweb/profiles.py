"""Every account's own page, /u/<handle>, with its papers, forks and S-index (rhweb/sindex.py).

The handle is public, so it never carries an email address: a GitHub account's handle is its GitHub login (already
public on its papers); a Google or email account (whose login here is made from the address) gets "r" and ten hex
characters of an HMAC of its id. Anyone may see the page of an author with a paper the library shows; an account with
none sees its own page, and everyone else gets "not found", so the page does not tell the world who has an account.
"""
from __future__ import annotations

import hashlib
import hmac
import re

from .github import HOSTED_PROVIDERS

ANON = re.compile(r"r[0-9a-f]{10}")


def handle(settings, user: dict) -> str:
    if user.get("provider") not in HOSTED_PROVIDERS and user.get("auth") in ("github", "dev", "demo") and "--" not in user["login"]:
        return user["login"]
    key = (settings.session_secret or "stemma").encode()
    return "r" + hmac.new(key, f"user:{user['id']}".encode(), hashlib.sha256).hexdigest()[:10]


def find(db, settings, h: str) -> dict | None:
    h = str(h or "")
    if ANON.fullmatch(h):
        for u in db.all("SELECT * FROM users"):
            if handle(settings, u) == h:
                return u
        return None
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", h):
        return None
    u = db.one("SELECT * FROM users WHERE login=?", (h,))
    return u if u and handle(settings, u) == h else None


def public_name(user: dict) -> str:
    """The name the page shows. A Google or email account whose name is only its address before the "@" (what sign-in
    stores when no name was given) shows none: the address must not be read off a public page."""
    name = " ".join(str(user.get("name") or "").split())
    if user.get("provider") in HOSTED_PROVIDERS or "--" in str(user.get("login") or ""):
        squash = lambda x: re.sub(r"[^a-z0-9]", "", str(x).lower())      # noqa: E731
        if not name or squash(name) == squash(str(user.get("login") or "").split("--")[0]) or "@" in name:
            return ""
    return name


def page_data(db, settings, user: dict, viewer: dict | None) -> dict | None:
    """What the profile shows, or None when the viewer may not see it."""
    from . import library, links, sindex
    vis = library._visible(settings)
    papers = db.all(f"SELECT * FROM papers WHERE user_id=? AND {vis} "
                    "ORDER BY published_at DESC", (user["id"],))
    own = bool(viewer and viewer["id"] == user["id"])
    if not papers and not own:
        return None
    lib = sindex.for_library(db, settings)
    shown = links._visible_ids(db, settings)          # hidden and demo papers stay out of every public view
    # forks and citations of every paper of the page in one query (not one set of queries per paper)
    counts: dict = {}
    mine = [p["id"] for p in papers]
    for i in range(0, len(mine), 500):
        part = mine[i:i + 500]
        for r in db.all("SELECT src, dst, kind FROM paper_links WHERE kind IN ('fork','cites') AND dst IN (%s)" % ",".join("?" * len(part)),
                        tuple(part)):
            if r["src"] in shown:
                c = counts.setdefault(r["dst"], {"fork": 0, "cites": 0})
                c[r["kind"]] += 1
    rows = []
    for p in papers:
        x = lib["papers"].get(p["id"]) or {}
        around = {"forks": [None] * counts.get(p["id"], {}).get("fork", 0), "cited_by": [None] * counts.get(p["id"], {}).get("cites", 0)}
        rows.append({"id": p["id"], "title": p["title"], "status": library.status_label(p) if p.get("status") else "",
                     "date": (p["published_at"] or "")[:10], "q": x.get("q", 0.0), "C": x.get("C", 0.0), "m": x.get("m", 0.0),
                     "reproducibility": x.get("reproducibility"), "standing": x.get("standing"),
                     "forks": len(around["forks"]), "cited_by": len(around["cited_by"])})
    me = lib["authors"].get(user["id"]) or {"S": 0.0, "sum_m": 0.0, "papers": 0, "counted": 0}
    ranked = sorted((a["S"] for o, a in lib["authors"].items() if isinstance(o, int)), reverse=True)   # people, not former accounts
    rank = (ranked.index(me["S"]) + 1) if me["S"] and me["S"] in ranked else None
    forks_made = [r for r in db.all("SELECT l.src, l.dst, p.title FROM paper_links l JOIN papers p ON p.id=l.dst JOIN papers q ON q.id=l.src "
                                    "WHERE l.kind='fork' AND q.user_id=?", (user["id"],)) if r["src"] in shown and r["dst"] in shown]
    return {"handle": handle(settings, user), "name": public_name(user) or ("You" if own else "An author"),
            "github": user["login"] if user.get("auth") == "github" and user.get("provider") not in HOSTED_PROVIDERS else None, "since": (user.get("created") or "")[:10],
            "own": own, "S": me["S"], "sum_m": me["sum_m"], "counted": me["counted"], "rank": rank, "authors": len(ranked),
            "papers": rows, "forks_made": [{"id": r["src"], "parent": r["dst"], "parent_title": r["title"]} for r in forks_made],
            "consent": bool(user.get("research_consent"))}
