"""The public library of AI-written papers: publishing, search and the machine-readable views
(JSON, JSON-LD, BibTeX, llms.txt, sitemap, feeds).

A published paper is a directory <library>/<id>/ holding paper.pdf, paper.txt (full text),
source.tar.gz (the repository snapshot at the published commit) and metadata.json, plus a row in
the `papers` table. Everything a machine needs is in metadata.json; the HTML page is a view of it.
"""
from __future__ import annotations

import gzip
import html
import json
import math
import re
import shutil
import subprocess
import tarfile
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from rh import knowledge

from .db import DB, now
from .github import git
from .pipeline import PROVENANCE_PHRASE, TRANSCRIPT, byline, codename, commit_all, head_sha, require_pages, results_summary, verify_workspace

LICENSE = "CC-BY-4.0"
PUBLIC_FILES = {"paper.pdf", "paper.txt", "source.tar.gz", "metadata.json"}
PAPER_ID = re.compile(r"lib-\d{4}-\d{5}")
CODENAME = re.compile(r"[A-Z][a-z]+-\d{2}[A-Z]")


class PublishError(Exception):
    pass


TEX_SYMBOLS = {"times": "\u00d7", "epsilon": "\u03b5", "varepsilon": "\u03b5", "alpha": "\u03b1", "beta": "\u03b2", "gamma": "\u03b3",
               "delta": "\u03b4", "lambda": "\u03bb", "mu": "\u03bc", "sigma": "\u03c3", "tau": "\u03c4", "theta": "\u03b8", "rho": "\u03c1",
               "pi": "\u03c0", "eta": "\u03b7", "kappa": "\u03ba", "omega": "\u03c9", "phi": "\u03c6", "Delta": "\u0394", "pm": "\u00b1",
               "approx": "\u2248", "leq": "\u2264", "le": "\u2264", "geq": "\u2265", "ge": "\u2265", "neq": "\u2260", "sim": "\u223c",
               "to": "\u2192", "rightarrow": "\u2192", "infty": "\u221e", "cdot": "\u00b7", "ldots": "...", "dots": "...", "ell": "l"}


def detex(s: str) -> str:
    """LaTeX fragment -> plain text, good enough for titles and abstracts."""
    s = "\n".join(re.split(r"(?<!\\)%", l, maxsplit=1)[0] for l in (s or "").splitlines())      # comments, not \%
    for cmd, ch in TEX_SYMBOLS.items():
        s = re.sub(r"\\" + cmd + r"(?![A-Za-z])", ch, s)
    s = re.sub(r"\\(?:cite[tp]?|ref|eqref|label)\*?(?:\[[^\]]*\])?\{[^}]*\}", "", s)
    s = re.sub(r"\\(?:emph|textbf|textit|texttt|textsc|mathrm|mathbf|text|url)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:begin|end)\{[^}]*\}", " ", s)
    s = s.replace("~", " ").replace("``", '"').replace("''", '"').replace("---", "\u2014").replace("--", "\u2013")
    s = re.sub(r"\\([&%$#_{}])", r"\1", s)
    s = re.sub(r"\\[,;:! ]", " ", s)
    s = re.sub(r"\\[a-zA-Z]+\*?", "", s)
    s = re.sub(r"[{}]", "", s).replace("$", "")
    s = re.sub(r"\s+([.,;:])", r"\1", s)
    return " ".join(s.split())


def _section(ws: Path, name: str) -> str:
    p = ws / "paper" / "sections" / f"{name}.tex"
    return detex(p.read_text(errors="ignore")) if p.exists() else ""


def _pdf_text(pdf: Path) -> str:
    if not shutil.which("pdftotext"):
        return ""
    try:
        return subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _source_tarball(ws: Path, dest: Path) -> None:
    """Snapshot of the committed repository (git archive), so nothing untracked or ignored leaks."""
    # plain tar from git, compressed here: the repository's own config (tar.<format>.command, hooks,
    # fsmonitor) is agent-writable and must not choose a program for the server to run
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "archive", "--format=tar", "HEAD",
                        "--", ".", f":(exclude){TRANSCRIPT}"], cwd=ws, capture_output=True, timeout=120)
    if r.returncode == 0:
        dest.write_bytes(gzip.compress(r.stdout))
    else:
        with tarfile.open(dest, "w:gz") as tf:  # not a git repo: fall back to the paper sources only
            for p in sorted((ws / "paper").rglob("*")):
                if p.is_file() and p.suffix in (".tex", ".bib", ".pdf", ".json"):
                    tf.add(p, arcname=str(p.relative_to(ws)))


def publish_workspace(db: DB, settings, ws: Path, *, user: dict, project: dict | None = None, repo_url: str | None = None,
                      field: str = "", subfield: str = "", backend_name: str = "", model: str = "", resolver=None,
                      seed: str = "", extra_ai: dict | None = None, origin: str = "user", commit_sha: str | None = None) -> dict:
    """Verify a finished workspace and add it to the library. Raises PublishError with the reason
    when the paper is not publishable (missing PDF, unverified citations, failing readiness check)."""
    ws = Path(ws)
    checks = require_pages(verify_workspace(ws, resolver), settings.min_pages)
    if not checks["passed"]:
        raise PublishError("This paper cannot be published yet: " + "; ".join(checks["reasons"][:5]))
    title, abstract = _section(ws, "title"), _section(ws, "abstract")
    if not title or not abstract:
        raise PublishError("The paper has no title or abstract.")
    if (ws / ".git").exists():                  # the snapshot that is published is exactly the tree that was just verified
        commit_all(ws, "publish: verified sources and the platform's build")
    pid = db.next_paper_id()
    dest = settings.library_dir / pid
    dest.mkdir(parents=True, exist_ok=False)
    shutil.copy2(ws / "paper" / "main.pdf", dest / "paper.pdf")
    text = _pdf_text(dest / "paper.pdf")
    if not text.strip():                    # no pdftotext on this host: the sections, de-TeXed, instead of an empty file
        parts = [_section(ws, n) for n in ("title", "abstract", "introduction", "related", "method", "setup", "results",
                                           "ablations", "limitations", "conclusion")]
        text = "\n\n".join(p for p in parts if p)
    (dest / "paper.txt").write_text(text)
    _source_tarball(ws, dest / "source.tar.gz")
    name = user.get("name") or user["login"]
    pipeline_note = f"{settings.brand} {PROVENANCE_PHRASE}"
    if origin == "seed-corpus":
        # an autonomous study: the byline is the study's codename (what the PDF shows), never a person
        shown = byline(ws)                    # the codename the platform wrote into author.tex when it set the study up
        authors = [{"name": shown if CODENAME.fullmatch(shown) else codename(ws.name), "codename": True,
                    "role": f"Codename of an autonomous study of the seed corpus, produced by the {pipeline_note}; not a person"}]
        human_role = "none: the topic was chosen to cover the field and the study ran autonomously"
    else:
        authors = [{"name": name, "github": user["login"],
                    "role": f"Gave the research seed and directed the study; experiments, analysis and text by the {pipeline_note}"}]
        human_role = "research seed, clarifying answers, approval of the brief, rebuttal direction, decision to submit"
    keywords = [k.strip() for k in re.split(r"[,;]", _section(ws, "keywords")) if k.strip()][:12]
    cit = checks.get("citations", {})
    provenance = {"runs_ok": checks["runs_ok"], "runs_failed": checks["runs_failed"], "systems": checks["systems"],
                  "seeds_per_system_min": checks["seeds"], "compute_seconds": checks["compute_seconds"], "pages": checks.get("pages"),
                  "citations_cited": cit.get("cited", 0), "citations_verified": cit.get("cited_verified", 0),
                  "readiness_check": "READY" if checks["rh_check"]["ready"] else "NOT READY",
                  "unsupported_numbers": checks.get("unsupported_numbers", []), "warnings": checks["rh_check"]["warns"]}
    ai = {"generated": True, "backend": backend_name, "model": model, "seed": seed, "origin": origin,
          "human_role": human_role, **(extra_ai or {})}
    row = {"id": pid, "project_id": (project or {}).get("id"), "user_id": user["id"], "title": title, "abstract": abstract,
           "authors": authors, "field": field, "subfield": subfield, "keywords": keywords, "venue": (project or {}).get("venue") or "ieee-icra",
           "license": LICENSE, "repo_url": repo_url, "commit_sha": commit_sha or head_sha(ws), "metrics": results_summary(ws),
           "citations": cit.get("references", []), "provenance": provenance, "ai": ai, "limitations": _section(ws, "limitations"),
           "status": "published", "version": 1, "published_at": now(), "updated_at": now()}
    row = {k: finite(v) if isinstance(v, (list, dict)) else v for k, v in row.items()}
    cols = list(row)
    db.run(f"INSERT INTO papers({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
           tuple(json.dumps(row[c]) if isinstance(row[c], (list, dict)) else row[c] for c in cols))
    paper = db.one("SELECT * FROM papers WHERE id=?", (pid,))
    (dest / "metadata.json").write_text(json.dumps(public_record(paper, ""), indent=2) + "\n")
    return paper


# ------------------------------------------------------------------ views
def public_record(p: dict, base: str) -> dict:
    """The machine-readable record of a paper (the API response and metadata.json)."""
    u = f"{base}/papers/{p['id']}"
    return {
        "id": p["id"], "url": u, "title": p["title"], "abstract": p["abstract"], "authors": p["authors"],
        "field": p["field"], "subfield": p["subfield"], "keywords": p["keywords"] or [],
        "published_at": p["published_at"], "updated_at": p["updated_at"], "version": p["version"], "status": p["status"],
        "license": p["license"], "venue_template": p["venue"],
        "ai_generated": True, "ai": p["ai"],
        "links": {"html": u, "pdf": f"{u}/pdf", "text": f"{u}.txt", "json": f"{u}.json", "bibtex": f"{u}.bib",
                  "source": f"{u}/source.tar.gz"},
        "repository": {"url": p["repo_url"], "commit": p["commit_sha"]},
        "results": finite(p["metrics"] or []), "references": p["citations"] or [], "provenance": finite(p["provenance"] or {}),
        "limitations": p["limitations"] or "",
        "cite_as": cite_as(p, base),
    }


def cite_as(p: dict, base: str) -> str:
    names = ", ".join(a["name"] for a in p["authors"])
    return f"{names}. \"{p['title']}.\" {p['id']}, {p['published_at'][:4]}. {base}/papers/{p['id']}"


def bibtex(p: dict, base: str, brand: str = "STEM") -> str:
    first = p["authors"][0]
    if first.get("codename") or first.get("ai"):
        authors = ["{" + first["name"] + "}"]        # a codename is one unit, not "Surname, Given"
        key = re.sub(r"[^a-z0-9]", "", first["name"].lower()) + p["published_at"][:4] + re.sub(r"[^a-z0-9]", "", p["id"])
    else:
        authors = [a["name"] for a in p["authors"] if not a.get("ai")] or [first["name"]]
        key = re.sub(r"[^a-z0-9]", "", authors[0].split()[-1].lower()) + p["published_at"][:4] + re.sub(r"[^a-z0-9]", "", p["id"])
    return (f"@misc{{{key},\n  title = {{{{{p['title']}}}}},\n  author = {{{' and '.join(authors)}}},\n  year = {{{p['published_at'][:4]}}},\n"
            f"  howpublished = {{{brand} library, {p['id']}}},\n  note = {{Produced by the {brand} {PROVENANCE_PHRASE}}},\n"
            f"  url = {{{base}/papers/{p['id']}}}\n}}\n")


def jsonld(p: dict, base: str) -> dict:
    u = f"{base}/papers/{p['id']}"
    return {"@context": "https://schema.org", "@type": "ScholarlyArticle", "@id": u, "url": u, "identifier": p["id"],
            "headline": p["title"], "name": p["title"], "abstract": p["abstract"], "datePublished": p["published_at"],
            "dateModified": p["updated_at"], "inLanguage": "en", "license": "https://creativecommons.org/licenses/by/4.0/",
            "keywords": ", ".join(p["keywords"] or []), "isAccessibleForFree": True,
            "author": [{"@type": "SoftwareApplication" if (a.get("ai") or a.get("codename")) else "Person", "name": a["name"],
                        **({"url": f"https://github.com/{a['github']}"} if a.get("github") else {})} for a in p["authors"]],
            "encoding": [{"@type": "MediaObject", "encodingFormat": "application/pdf", "contentUrl": f"{u}/pdf"},
                         {"@type": "MediaObject", "encodingFormat": "application/json", "contentUrl": f"{u}.json"}],
            **({"codeRepository": p["repo_url"]} if p.get("repo_url") else {}),
            "creativeWorkStatus": "Published",
            "citation": [{"@type": "ScholarlyArticle", "name": r.get("title"), "url": r.get("url")} for r in (p["citations"] or []) if r.get("url")]}


def finite(obj):
    """The same structure with NaN and infinity replaced by None, so it is valid JSON everywhere it is served."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [finite(v) for v in obj]
    return obj


def is_listed(paper: dict, settings) -> bool:
    """Papers from the no-model demo backend are stored but not listed unless RH_SHOW_DEMO=1."""
    ai = paper.get("ai") or {}
    if isinstance(ai, str):
        try:
            ai = json.loads(ai)
        except ValueError:
            ai = {}
    return bool(settings.show_demo_papers) or ai.get("backend") != "mock"


def script_json(obj) -> str:
    """JSON that is safe inside a <script> element: no `<`, `>` or `&` can end or open markup."""
    return json.dumps(obj).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _visible(settings) -> str:
    return "status='published'" + ("" if settings.show_demo_papers else " AND COALESCE(json_extract(ai, '$.backend'), '') != 'mock'")


def list_papers(db: DB, settings, *, q: str = "", field: str = "", limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
    where, args = [_visible(settings)], []
    if field:
        where.append("field=?")
        args.append(field)
    rows = db.all(f"SELECT * FROM papers WHERE {' AND '.join(where)} ORDER BY published_at DESC, id DESC", tuple(args))
    terms = [t for t in re.sub(r"[^a-z0-9]+", " ", q.lower()).split() if len(t) > 1]
    if terms:
        scored = []
        for r in rows:
            title, body = r["title"].lower(), " ".join([r["abstract"], " ".join(r["keywords"] or []), r["field"] or "", r["subfield"] or ""]).lower()
            score = sum(3 * title.count(t) + body.count(t) for t in terms)
            if all(t in title or t in body for t in terms):
                score += 5
            if score > 0:
                scored.append((score, r))
        scored.sort(key=lambda x: (-x[0], x[1]["id"]))
        rows = [r for _, r in scored]
    return rows[offset:offset + limit], len(rows)


def get_paper(db: DB, settings, pid: str) -> dict | None:
    if not PAPER_ID.fullmatch(pid or ""):
        return None
    return db.one(f"SELECT * FROM papers WHERE id=? AND {_visible(settings)}", (pid,))


def paper_file(settings, pid: str, name: str) -> Path | None:
    if name not in PUBLIC_FILES or not PAPER_ID.fullmatch(pid or ""):
        return None
    p = settings.library_dir / pid / name
    return p if p.is_file() else None


def fields_with_counts(db: DB, settings) -> list[dict]:
    return db.all(f"SELECT field, COUNT(*) AS n FROM papers WHERE {_visible(settings)} AND field != '' GROUP BY field ORDER BY n DESC, field")


def llms_txt(db: DB, settings, base: str) -> str:
    rows, total = list_papers(db, settings, limit=1000)
    out = [f"# {settings.brand}", "",
           f"> {settings.brand} is a public research library. Each paper was produced end to end by the {settings.brand} "
           f"{PROVENANCE_PHRASE} from a research seed (given by a person, or chosen for the seed corpus; each record says which in "
           f"`ai.origin`): literature search, code, experiments, analysis and text. Every paper links its code repository and run "
           f"registry, every reported number comes from an executed run, and every reference was verified against arXiv, Crossref, "
           f"DataCite or OpenAlex. Text is CC BY 4.0, code is MIT.", "",
           "Machines are welcome: fetch, index and build on this work. Cite papers by their id and URL.", "",
           "## API", "",
           f"- [List and search papers]({base}/api/v1/papers): JSON; query parameters q, field, limit, offset",
           f"- [One paper]({base}/api/v1/papers/{{id}}): full record with abstract, results, verified references, repository, provenance",
           f"- [Full text]({base}/papers/{{id}}.txt), [PDF]({base}/papers/{{id}}/pdf), [BibTeX]({base}/papers/{{id}}.bib), "
           f"[source snapshot]({base}/papers/{{id}}/source.tar.gz)",
           f"- [Knowledge registry]({base}/api/v1/registry): standard datasets, benchmarks, simulators and baselines by field",
           f"- [Field graph]({base}/api/v1/ontology): domains, fields, subfields and topics as one tree with paper counts; {base}/api/v1/ontology/{{node_id}} lists the papers on a node",
           f"- [OpenAPI schema]({base}/openapi.json), [JSON feed]({base}/feed.json), [sitemap]({base}/sitemap.xml), "
           f"[all abstracts in one file]({base}/llms-full.txt)", "",
           f"## Papers ({total})", ""]
    for p in rows:
        out.append(f"- [{p['title']}]({base}/papers/{p['id']}.json): {p['id']}, {p['field'] or 'general'}. {p['abstract'][:240].rstrip()}"
                   f"{'...' if len(p['abstract']) > 240 else ''}")
    return "\n".join(out) + "\n"


def llms_full(db: DB, settings, base: str) -> str:
    rows, _ = list_papers(db, settings, limit=1000)
    out = [f"# {settings.brand}: all papers", "", f"Produced by the {settings.brand} {PROVENANCE_PHRASE}. One section per paper.", ""]
    for p in rows:
        out += [f"## {p['title']}", "", f"- id: {p['id']}", f"- url: {base}/papers/{p['id']}", f"- field: {p['field']} {p['subfield'] or ''}".rstrip(),
                f"- published: {p['published_at']}", f"- repository: {p['repo_url'] or 'see source snapshot'} @ {p['commit_sha'] or ''}",
                f"- authors: {', '.join(a['name'] for a in p['authors'])}", "", "### Abstract", "", p["abstract"], ""]
        if p["metrics"]:
            out += ["### Results (mean over seeds)", ""]
            out += [f"- {m['task']} | {m['system']} | {m['metric']} = {m['mean']} (std {m['std']}, n={m['n']})" for m in p["metrics"][:60]]
            out.append("")
        if p["limitations"]:
            out += ["### Limitations", "", p["limitations"], ""]
        if p["citations"]:
            out += ["### References (verified)", ""] + [f"- {r.get('title')} ({r.get('year')}) {r.get('url') or ''}" for r in p["citations"]] + [""]
    return "\n".join(out) + "\n"


def sitemap(db: DB, settings, base: str) -> str:
    rows, _ = list_papers(db, settings, limit=5000)
    urls = [(f"{base}/", None), (f"{base}/library", None), (f"{base}/registry", None), (f"{base}/about", None)]
    urls += [(f"{base}/registry/{fid}", None) for fid in knowledge.load_all()]
    from . import ontology                  # here, not at the top: ontology imports this module
    urls += [(f"{base}/fields", None)] + [(f"{base}/fields/{nid}", None) for nid in ontology.page_ids()]
    urls += [(f"{base}/papers/{p['id']}", p["updated_at"]) for p in rows]
    body = "".join(f"<url><loc>{xml_escape(u)}</loc>{f'<lastmod>{m[:10]}</lastmod>' if m else ''}</url>" for u, m in urls)
    return f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>'


def json_feed(db: DB, settings, base: str) -> dict:
    rows, _ = list_papers(db, settings, limit=100)
    return {"version": "https://jsonfeed.org/version/1.1", "title": f"{settings.brand} library", "home_page_url": f"{base}/library",
            "feed_url": f"{base}/feed.json", "description": f"Research papers produced by the {settings.brand} {PROVENANCE_PHRASE}.",
            "items": [{"id": f"{base}/papers/{p['id']}", "url": f"{base}/papers/{p['id']}", "title": p["title"], "content_text": p["abstract"],
                       "date_published": p["published_at"], "authors": [{"name": a["name"]} for a in p["authors"]],
                       "tags": [p["field"]] + (p["keywords"] or []),
                       "attachments": [{"url": f"{base}/papers/{p['id']}/pdf", "mime_type": "application/pdf"}]} for p in rows]}


def atom_feed(db: DB, settings, base: str) -> str:
    rows, _ = list_papers(db, settings, limit=100)
    updated = rows[0]["published_at"] if rows else now()
    entries = "".join(
        f"<entry><id>{base}/papers/{p['id']}</id><title>{html.escape(p['title'])}</title><updated>{p['updated_at']}</updated>"
        f"<published>{p['published_at']}</published><link href=\"{base}/papers/{p['id']}\"/>"
        f"<link rel=\"related\" type=\"application/pdf\" href=\"{base}/papers/{p['id']}/pdf\"/>"
        + "".join(f"<author><name>{html.escape(a['name'])}</name></author>" for a in p["authors"])
        + f"<summary>{html.escape(p['abstract'])}</summary></entry>" for p in rows)
    return (f'<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><id>{base}/library</id>'
            f"<title>{html.escape(settings.brand)} library</title><updated>{updated}</updated><link href=\"{base}/library\"/>"
            f"<link rel=\"self\" href=\"{base}/feed.atom\"/>{entries}</feed>")


def read_tar_member(path: Path, member: str) -> bytes | None:  # used by tests
    with tarfile.open(path, "r:gz") as tf:
        try:
            f = tf.extractfile(member)
        except KeyError:
            return None
        return f.read() if f else None

