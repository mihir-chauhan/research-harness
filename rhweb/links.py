"""The library as a graph: which papers build on which.

Edges (table `paper_links`, newer paper -> the paper it builds on):
- fork: the study was started with "Fork paper" on the older paper's page (projects.forked_from);
- cites: the paper's text or references name the older paper's library id (lib-YYMM-NNNNN);
- improves: a fork whose method beats the parent's method on the parent's own primary metric, on every task both report;
- replicates: reserved for a fork that re-ran the parent's recorded runs and matched them (not made automatically yet).

Edges are written once, when the newer paper is published (`on_publish`); a deleted paper takes its edges along
(rhweb/account.py). Only papers the library shows are ever read back (`library._visible`).

`handle` makes the short label a graph node carries instead of a long title.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import yaml

from . import library, media
from .db import DB, now

KINDS = ("fork", "cites", "improves", "replicates")
STOP = set("""a an the of for and or to in on with by from via at as is are be using use towards toward into over under
between without within study studies analysis approach approaches method methods new novel simple small large demonstration
pipeline effect effects case evidence learning based model models data result results toward does do can how what when why
across under through versus vs its their our more less than""".split())


def _words(title: str) -> list[str]:
    return re.findall(r"[A-Za-z][A-Za-z0-9\-]+", title or "")


def handle(title: str, pid: str = "", taken: set | None = None, df: dict | None = None, n_docs: int = 1) -> str:
    """A short, stable label for a paper (e.g. "HeavyBall·Momentum"): the two most telling words of its title, kept in
    title order. Acronyms and capitalised technical words win over long plain ones; a clash gets a letter."""
    words = _words(title)
    scored = []
    for i, w in enumerate(words):
        lw = w.lower()
        if lw in STOP or len(w) < 3:
            continue
        s = min(len(w), 12) / 12 + (1.0 if w.isupper() and len(w) >= 2 else 0) + (0.6 if w[0].isupper() and i > 0 else 0)
        s += 0.3 if "-" in w else 0
        if df:                          # a word few other titles share tells the papers apart (inverse document frequency)
            s += 1.0 * math.log((1 + n_docs) / (1 + df.get(lw, 0)))
        scored.append((s, i, w))
    best = sorted(sorted(scored, key=lambda x: -x[0])[:2], key=lambda x: x[1])
    label = "·".join(w.split("-")[0] if len(w) > 18 else w for _, _, w in best) or (pid[-5:] if pid else "paper")
    if taken is not None:
        base, n = label, 0
        while label in taken:
            n += 1
            label = f"{base}·{chr(96 + n) if n < 27 else n}"
        taken.add(label)
    return label


# ------------------------------------------------------------------ writing edges
def add(db: DB, src: str, dst: str, kind: str, note: str = "") -> None:
    if kind not in KINDS or src == dst:
        return
    db.run("INSERT OR IGNORE INTO paper_links(src, dst, kind, note, created) VALUES (?,?,?,?,?)", (src, dst, kind, note[:300], now()))


def _primary(ws: Path) -> tuple[str | None, bool]:
    try:
        ry = yaml.safe_load((Path(ws) / "research.yaml").read_text()) or {}
    except (OSError, yaml.YAMLError):
        return None, False
    metrics = ry.get("metrics") or {}
    if not isinstance(metrics, dict) or not metrics:
        return None, False
    name = next(iter(metrics))
    return name, bool((metrics.get(name) or {}).get("higher_is_better", True))


def _method_means(paper: dict) -> dict[tuple, float]:
    return {(m["task"], m["metric"]): m["mean"] for m in paper.get("metrics") or []
            if m.get("kind") == "method" and isinstance(m.get("mean"), (int, float))}


def _parent_yaml(settings, parent: dict) -> Path | None:
    """The parent's own research.yaml, from its published source snapshot (so the direction of "better" is the
    parent's, not something the fork declares)."""
    import tarfile
    import tempfile
    src = settings.library_dir / parent["id"] / "source.tar.gz" if settings else None
    if not src or not src.is_file():
        return None
    try:
        with tarfile.open(src, "r:gz") as tf:
            names = sorted((m for m in tf.getmembers() if m.isfile() and m.name.endswith("research.yaml")), key=lambda m: len(m.name))
            if not names:
                return None
            data = tf.extractfile(names[0]).read()
    except (OSError, tarfile.TarError):
        return None
    d = Path(tempfile.mkdtemp(prefix="parent-yaml-"))
    (d / "research.yaml").write_bytes(data[:200000])
    return d


def improves(new: dict, parent: dict, ws: Path, settings=None) -> str | None:
    """A sentence when the new paper's method beats the parent's method on the parent's primary metric (its own
    direction) on every task both report (None otherwise)."""
    pdir = _parent_yaml(settings, parent)
    metric, hi = _primary(pdir) if pdir else (None, False)
    if pdir:
        import shutil
        shutil.rmtree(pdir, ignore_errors=True)
    if not metric:
        return None
    a, b = _method_means(new), _method_means(parent)
    shared = sorted(k for k in a if k in b and k[1] == metric)
    if not shared:
        return None
    if all((a[k] > b[k]) if hi else (a[k] < b[k]) for k in shared):
        t, m = shared[0]
        return f"{m} on {t}: {a[(t, m)]:.4g} vs {b[(t, m)]:.4g}"
    return None


def on_publish(db: DB, settings, paper: dict, project: dict | None, ws: Path) -> dict:
    """Edges and the paper page's extras for a paper that was just published: its media, its swarm tree, its links."""
    dest = settings.library_dir / paper["id"]
    got = {"media": [], "links": []}
    try:
        got["media"] = media.publish(ws, dest)
    except OSError:
        got["media"] = []
    if project:
        from . import swarm as swarm_view
        st = swarm_view.state(db, project["id"])
        if st.get("nodes"):
            (dest / "swarm.json").write_text(json.dumps(swarm_view.public_tree(st)) + "\n")
        parent_id = project.get("forked_from")
        parent = db.one("SELECT * FROM papers WHERE id=?", (parent_id,)) if parent_id else None
        if parent:
            add(db, paper["id"], parent["id"], "fork")
            got["links"].append(("fork", parent["id"]))
            why = improves(paper, parent, ws, settings)
            if why:
                add(db, paper["id"], parent["id"], "improves", why)
                got["links"].append(("improves", parent["id"]))
    text = ""
    for f in (dest / "paper.txt", Path(ws) / "paper" / "refs.bib"):
        try:
            text += f.read_text(errors="replace")[:400000] + "\n"
        except OSError:
            pass
    for ref in sorted(set(library.PAPER_ID.findall(text)) - {paper["id"]}):
        if db.one("SELECT 1 FROM papers WHERE id=?", (ref,)):
            add(db, paper["id"], ref, "cites")
            got["links"].append(("cites", ref))
    return got


# ------------------------------------------------------------------ reading them
def _visible_ids(db: DB, settings) -> set[str]:
    return {r["id"] for r in db.all(f"SELECT id FROM papers WHERE {library._visible(settings)}")}


def around(db: DB, settings, pid: str) -> dict:
    """For a paper page: its forks, the papers that cite it, what it builds on; only papers the library shows."""
    vis = _visible_ids(db, settings)
    incoming = db.all("SELECT l.src, l.kind, l.note, p.title, p.published_at, p.authors FROM paper_links l JOIN papers p ON p.id=l.src "
                      "WHERE l.dst=? ORDER BY p.published_at DESC", (pid,))
    outgoing = db.all("SELECT l.dst, l.kind, l.note, p.title FROM paper_links l JOIN papers p ON p.id=l.dst WHERE l.src=?", (pid,))
    forks, cited, improved = [], [], {r["src"]: r["note"] for r in incoming if r["kind"] == "improves"}
    for r in incoming:
        if r["src"] not in vis:
            continue
        item = {"id": r["src"], "title": r["title"], "date": (r["published_at"] or "")[:10],
                "authors": [a.get("name") for a in (r["authors"] or []) if isinstance(a, dict)][:3]}
        if r["kind"] == "fork":
            forks.append({**item, "improves": improved.get(r["src"])})
        elif r["kind"] == "cites":
            cited.append(item)
    builds_on = [{"id": r["dst"], "title": r["title"], "kind": r["kind"]} for r in outgoing if r["dst"] in vis and r["kind"] != "improves"]
    studies = db.one("SELECT COUNT(*) AS n FROM projects WHERE forked_from=? AND paper_id IS NULL", (pid,))["n"]
    return {"forks": forks, "cited_by": cited, "builds_on": builds_on, "forks_in_progress": studies}


def short_name(name: str, most: int = 32) -> str:
    """A field's name as a graph label: no "Machine learning for", no parenthesis, at most `most` characters."""
    name = re.sub(r"^machine learning (for |theory, )?", "", name.split(" (")[0].strip(), flags=re.I)
    name = name[:1].upper() + name[1:]
    return name if len(name) <= most else name[:most - 1].rsplit(" ", 1)[0].rstrip(",;") + "…"


def graph(db: DB, settings) -> dict:
    """The whole library as nodes and edges, for the fields graph (and /api/v1/graph)."""
    from . import ontology
    rows = db.all(f"SELECT id, title, field, subfield, status, score, published_at, authors, user_id FROM papers "
                  f"WHERE {library._visible(settings)} ORDER BY published_at")
    vis, taken, nodes = {r["id"] for r in rows}, set(), []
    df: dict = {}
    for r in rows:
        for w in {x.lower() for x in _words(r["title"])}:
            df[w] = df.get(w, 0) + 1
    for r in rows:
        authors = [a.get("name") for a in (r["authors"] or []) if isinstance(a, dict)]
        nodes.append({"id": r["id"], "handle": handle(r["title"], r["id"], taken, df, len(rows)), "title": r["title"], "field": r["field"] or "",
                      "subfield": r["subfield"] or "", "status": r["status"], "score": r["score"], "date": (r["published_at"] or "")[:10],
                      "authors": authors[:3], "user": r["user_id"]})
    edges = [{"src": e["src"], "dst": e["dst"], "kind": e["kind"], "note": e["note"] or ""}
             for e in db.all("SELECT src, dst, kind, note FROM paper_links") if e["src"] in vis and e["dst"] in vis]
    names: dict = {}
    try:                                # the knowledge registry's own names for fields and subfields
        from rh import knowledge
        reg = knowledge.load_all()
        for fid, f in reg.items():
            names[fid] = f.get("title") or fid
            for sf in f.get("subfields") or []:
                if isinstance(sf, dict) and sf.get("id"):
                    names.setdefault(sf["id"], sf.get("name") or sf["id"])     # a field's own name wins over a subfield of the same id
    except Exception:
        names = {}
    for n in nodes:
        key = n["subfield"] or n["field"]
        n["cluster"] = key or "other"
        n["cluster_name"] = short_name(names.get(key) or (key.replace("-", " ").capitalize() if key else "Other"))
        n.pop("user", None)
    return {"nodes": nodes, "edges": edges}
