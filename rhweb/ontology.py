"""The field graph: the knowledge registry arranged as a tree people browse on /fields.

    root -> domain -> field -> subfield -> topic

Domains come from rh/knowledge/ontology.yaml, the only hand-written level. Fields and subfields are
the registry's own. Topics are the leaves under a subfield: every benchmark, dataset and baseline it
names and every one of its keywords, in that order, de-duplicated by slug. Nothing is invented here.

A node id is its slug path ("physical-sciences/physics/neural-quantum-states"); the root is "".

Where a paper sits:
- on its field node, and on its subfield node when `papers.subfield` names a subfield of that field.
  An empty or unknown subfield leaves it on the field only; an unknown field leaves it on the root.
- on a topic node of its own field when the topic's name occurs in the paper's title, abstract or
  keywords as a whole word or phrase, whatever the case. Topics are matched inside the paper's field
  only: a field's count is then exactly the library's count for that field, and a general keyword
  ("diffusion", "docking") does not pull a paper into another domain.
A node's count is the number of distinct papers on it or anywhere below it.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import yaml

from rh import knowledge

from . import library, security
from .db import DB

ONTOLOGY_FILE = Path(knowledge.__file__).resolve().parent / "ontology.yaml"
TOPIC_SOURCES = (("benchmarks", "Benchmark"), ("datasets", "Dataset"), ("baselines", "Baseline"))
PAGE_KINDS = ("domain", "field", "subfield")        # the nodes listed in the sitemap


def slug(s) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")


def _words(s) -> str:
    """Lower-case words separated by single spaces, with a space at each end, so that
    `" graph neural network " in _words(text)` is a whole-phrase test."""
    return " " + " ".join(re.findall(r"[^\W_]+", str(s or "").lower())) + " "


def _needles(name) -> tuple[str, ...]:
    """What to look for in a paper for one topic: its name, and the name without a trailing remark
    in parentheses ("Chemprop (D-MPNN)" is also found as "Chemprop")."""
    full, short = _words(name), _words(re.sub(r"\([^)]*\)?", " ", str(name)))
    return tuple(dict.fromkeys(n for n in (full, short) if len(n.strip()) > 1))


def matches(name: str, *texts) -> bool:
    """Does the topic name occur in any of the texts as a whole word or phrase (case-insensitive)?"""
    hay = "\n".join(_words(t) for t in texts)
    return any(n in hay for n in _needles(name))


def _clean(s) -> str:
    return " ".join(str(s or "").split())


def _node(nid: str, name, kind: str, summary="") -> dict:
    return {"id": nid, "name": _clean(name), "kind": kind, "summary": _clean(summary), "children": []}


def _subfield_summary(sf: dict) -> str:
    parts = []
    for lst, label in TOPIC_SOURCES:
        names = [_clean(it["name"]) for it in sf.get(lst) or [] if isinstance(it, dict) and it.get("name")]
        if names:
            parts.append(f"{label}s: {', '.join(names[:4])}{' and others' if len(names) > 4 else ''}.")
    return " ".join(parts)


def _topics(parent: str, sf: dict) -> list[dict]:
    out, seen = [], set()

    def add(name, summary):
        s = slug(name)
        if s and s not in seen:
            seen.add(s)
            out.append(_node(f"{parent}/{s}", name, "topic", summary))

    for lst, label in TOPIC_SOURCES:
        for it in sf.get(lst) or []:
            if isinstance(it, dict) and it.get("name"):
                add(it["name"], f"{label}. {_clean(it.get('notes'))}".strip())
    for kw in sf.get("keywords") or []:
        add(kw, "Keyword.")
    return out


def _field(parent: str, fid: str, f: dict) -> dict:
    node = _node(f"{parent}/{fid}", f.get("title") or fid, "field", f.get("summary"))
    seen = set()
    for sf in f.get("subfields") or []:
        sid = sf.get("id")
        if not sid or sid in seen:
            continue
        seen.add(sid)
        sub = _node(f"{node['id']}/{sid}", sf.get("name") or sid, "subfield", _subfield_summary(sf))
        sub["children"] = _topics(sub["id"], sf)
        node["children"].append(sub)
    return node


@lru_cache(maxsize=1)
def _static() -> dict:
    """The tree without counts and the lookup tables made from it. Built once: the registry and the
    domain file do not change while the server runs. Never modify what this returns."""
    reg = knowledge.load_all()
    spec = yaml.safe_load(ONTOLOGY_FILE.read_text()) or {}
    top = spec.get("root") or {}
    root = _node("", top.get("name") or "All fields", "root", top.get("summary"))
    placed: set[str] = set()
    for d in spec.get("domains") or []:
        dom = _node(slug(d["id"]), d.get("name") or d["id"], "domain", d.get("summary"))
        for fid in d.get("fields") or []:
            if fid in reg and fid not in placed:
                placed.add(fid)
                dom["children"].append(_field(dom["id"], fid, reg[fid]))
        if dom["children"]:
            root["children"].append(dom)
    rest = [fid for fid in reg if fid not in placed]
    if rest:                                    # a field file added without a line in ontology.yaml still shows
        dom = _node("other", "Other fields", "domain", "Fields not yet assigned to a domain.")
        dom["children"] = [_field(dom["id"], fid, reg[fid]) for fid in rest]
        root["children"].append(dom)

    by_id: dict[str, dict] = {}
    fields: dict[str, str] = {}                 # registry field id -> node id
    subfields: dict[tuple[str, str], str] = {}  # (field id, subfield id) -> node id
    topics: dict[str, list[tuple[str, tuple[str, ...]]]] = {}   # field id -> [(topic node id, what to look for)]

    def walk(n: dict, fid: str | None = None):
        by_id[n["id"]] = n
        last = n["id"].rsplit("/", 1)[-1]
        if n["kind"] == "field":
            fid = last
            fields[fid] = n["id"]
        elif n["kind"] == "subfield":
            subfields[(fid, last)] = n["id"]
        elif n["kind"] == "topic":
            topics.setdefault(fid, []).append((n["id"], _needles(n["name"])))
        for c in n["children"]:
            walk(c, fid)

    walk(root)
    return {"root": root, "by_id": by_id, "fields": fields, "subfields": subfields, "topics": topics}


def _key(node_id) -> str:
    return str(node_id or "").strip("/")


def find(node_id: str) -> dict | None:
    """The node (without counts) or None."""
    return _static()["by_id"].get(_key(node_id))


def _lineage(nid: str) -> list[str]:
    """Ids from the root down to the node itself."""
    parts = nid.split("/") if nid else []
    return [""] + ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]


def page_ids() -> list[str]:
    """Ids of the nodes that have their own entry in the sitemap."""
    return [nid for nid, n in _static()["by_id"].items() if n["kind"] in PAGE_KINDS]


_KEPT = security.Kept()                 # the index of one library, for settings.cache_ttl seconds


def _index(db: DB, settings) -> dict[str, list[dict]]:
    """node id -> the visible papers on that node or below it, newest first. Reading every paper and matching
    it against every topic is the costly part of each view of the graph, and none of them needs it fresher
    than a few seconds: it is built once per `cache_ttl` and shared (read, never changed, by its callers)."""
    return _KEPT.get((str(db.path), bool(settings.show_demo_papers), tuple(sorted(getattr(settings, "hidden_papers", None) or ()))), lambda: _build_index(db, settings),
                     ttl=getattr(settings, "cache_ttl", 0))


def _build_index(db: DB, settings) -> dict[str, list[dict]]:
    st = _static()
    rows, _ = library.list_papers(db, settings, limit=10 ** 9)
    idx: dict[str, list[dict]] = {}
    for p in rows:
        fid, sid = p.get("field") or "", p.get("subfield") or ""
        on = {""}
        if fid in st["fields"]:
            on.add(st["fields"][fid])
            if (fid, sid) in st["subfields"]:
                on.add(st["subfields"][(fid, sid)])
            kws = p.get("keywords") if isinstance(p.get("keywords"), list) else []
            hay = "\n".join(_words(t) for t in (p.get("title"), p.get("abstract"), *kws))
            on.update(tid for tid, needles in st["topics"].get(fid, ()) if any(n in hay for n in needles))
        for nid in {a for n in on for a in _lineage(n)}:
            idx.setdefault(nid, []).append(p)
    return idx


def _brief(n: dict, idx: dict) -> dict:
    return {"id": n["id"], "name": n["name"], "kind": n["kind"], "summary": n["summary"], "papers": len(idx.get(n["id"], ()))}


def _counted(n: dict, idx: dict, stop=None) -> dict:
    return {**_brief(n, idx), "children": [] if stop and stop(n) else [_counted(c, idx, stop) for c in n["children"]]}


def tree(db: DB, settings) -> dict:
    """The whole tree, every node with the number of papers on it or below it."""
    return _counted(_static()["root"], _index(db, settings))


def papers_for(node_id: str, db: DB, settings) -> list[dict]:
    """The visible papers on a node or below it, newest first (empty for a node that does not exist)."""
    return list(_index(db, settings).get(_key(node_id), ())) if find(node_id) else []


def compact(p: dict, base: str = "") -> dict:
    authors = [a.get("name") if isinstance(a, dict) else str(a) for a in (p.get("authors") or [])]
    return {"id": p["id"], "title": p["title"], "authors": [a for a in authors if a], "field": p.get("field") or "",
            "subfield": p.get("subfield") or "", "url": f"{base}/papers/{p['id']}"}


def _detail(n: dict, idx: dict, base: str, limit: int, offset: int) -> dict:
    by_id = _static()["by_id"]
    parts = n["id"].split("/")
    field = quote(parts[1]) if len(parts) > 1 else None
    rows = idx.get(n["id"], [])
    return {
        "node": {**_brief(n, idx), "children": [_brief(c, idx) for c in n["children"]]},
        "ancestors": [{k: by_id[a][k] for k in ("id", "name", "kind")} for a in _lineage(n["id"])[:-1]],
        "registry_url": f"{base}/api/v1/registry/{field}" if field else None,       # machine-readable; the site shows no page for it
        "library_url": f"{base}/library?field={field}" if n["kind"] == "field" else None,
        "total": len(rows), "limit": limit, "offset": offset,
        "papers": [compact(p, base) for p in rows[offset:offset + limit]],
    }


def detail(node_id: str, db: DB, settings, base: str = "", limit: int = 100, offset: int = 0) -> dict | None:
    """One node for the API: the node with its children (one level, with counts), the trail of
    ancestors, the registry page that describes it, and its papers as compact records."""
    n = find(node_id)
    return _detail(n, _index(db, settings), base, limit, offset) if n else None


def page(node_id: str, db: DB, settings, limit: int = 30, offset: int = 0) -> dict | None:
    """What /fields renders for a node: its detail, and the nested list of links shown without
    JavaScript. That list goes down to subfields; a subfield lists its own topics."""
    n = find(node_id)
    if not n:
        return None
    idx = _index(db, settings)
    outline = _counted(n, idx, stop=lambda c: c["kind"] == "subfield" and c is not n)["children"]
    return {"detail": _detail(n, idx, "", limit, offset), "outline": outline}
