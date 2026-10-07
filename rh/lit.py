"""Literature and repository discovery helpers (no API keys required).

  rh lit search "query" --since 2024 --limit 25     internal library first, then arXiv + Semantic
                                                    Scholar + OpenAlex + OpenReview -> literature/candidates.jsonl
  rh lit repos "query" --since 2024 --limit 20      GitHub code search sorted by stars, active repos only
  rh lit cite <arxiv_id|DOI|S2 paperId> ...         append BibTeX to paper/refs.bib (dedup by key)
  rh lit citations <arxiv_id>                       papers citing a paper (find what came *after* the SOTA)
  rh lit verify                                     check every refs.bib entry is a real paper (rh/citations.py)

The internal library is the platform's own collection of published AI-written papers
($RH_LIBRARY_URL, e.g. http://127.0.0.1:8787). It is searched first so new studies build on what
the platform has already produced; when it is empty or unreachable the search simply falls through
to the external indexes.

Semantic Scholar is rate-limited without a key (~1 req/s); set S2_API_KEY to raise it.
GitHub search is unauthenticated (10 req/min) unless GITHUB_TOKEN is set.
"""
from __future__ import annotations

import json
import os
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

from .netpace import pace

LIBRARY_ID = re.compile(r"^lib[-:]", re.IGNORECASE)   # ids of the platform's own library; never arXiv ids
UA = {"User-Agent": "research-harness/0.1 (+https://github.com/)"}
S2 = "https://api.semanticscholar.org/graph/v1"
S2_FIELDS = "title,authors,year,venue,externalIds,citationCount,abstract,url,openAccessPdf,publicationDate"


def _s2_headers():
    h = dict(UA)
    if os.environ.get("S2_API_KEY"):
        h["x-api-key"] = os.environ["S2_API_KEY"]
    return h


def _gh_headers():
    h = {**UA, "Accept": "application/vnd.github+json"}
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _get(url, *, params=None, headers=None, retries=4, timeout=60):
    """GET with backoff on 429/5xx/timeouts. S2 without a key allows ~1 req/s and shares a pool,
    so 429s are normal; we wait 3, 6, 12 s before giving up."""
    last = None
    for i in range(retries):
        try:
            pace(url)
            r = requests.get(url, params=params, headers=headers, timeout=timeout)
        except requests.RequestException as e:
            last = e
            time.sleep(3 * 2 ** i)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            last = requests.HTTPError(f"{r.status_code} from {url}")
            time.sleep(3 * 2 ** i)
            continue
        r.raise_for_status()
        return r
    raise last if last else RuntimeError(f"request failed: {url}")


def arxiv_search(query: str, limit: int = 25, since: int | None = None, retries: int = 4, timeout: int = 60) -> list[dict]:
    r = _get("https://export.arxiv.org/api/query", headers=UA, retries=retries, timeout=timeout, params={
        "search_query": f"all:{query}", "start": 0, "max_results": min(limit * 2, 100),
        "sortBy": "relevance", "sortOrder": "descending"})
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for e in ET.fromstring(r.text).findall("a:entry", ns):
        aid = e.find("a:id", ns).text.rsplit("/abs/", 1)[-1]
        year = int(e.find("a:published", ns).text[:4])
        if since and year < since:
            continue
        out.append({
            "source": "arxiv", "id": re.sub(r"v\d+$", "", aid), "title": " ".join(e.find("a:title", ns).text.split()),
            "authors": [a.find("a:name", ns).text for a in e.findall("a:author", ns)],
            "year": year, "venue": "arXiv", "abstract": " ".join((e.find("a:summary", ns).text or "").split()),
            "url": f"https://arxiv.org/abs/{aid}", "citations": None,
        })
        if len(out) >= limit:
            break
    return out


def s2_search(query: str, limit: int = 25, since: int | None = None, retries: int = 4, timeout: int = 60) -> list[dict]:
    params = {"query": query, "limit": min(limit, 100), "fields": S2_FIELDS}
    if since:
        params["year"] = f"{since}-"
    r = _get(f"{S2}/paper/search", params=params, headers=_s2_headers(), retries=retries, timeout=timeout)
    out = []
    for p in r.json().get("data", []):
        ext = p.get("externalIds") or {}
        out.append({
            "source": "s2", "id": p["paperId"], "arxiv": ext.get("ArXiv"), "doi": ext.get("DOI"),
            "title": p.get("title"), "authors": [a["name"] for a in p.get("authors", [])],
            "year": p.get("year"), "venue": p.get("venue") or "", "abstract": p.get("abstract") or "",
            "url": p.get("url"), "citations": p.get("citationCount"),
            "pdf": (p.get("openAccessPdf") or {}).get("url"),
        })
    return out


def openalex_search(query: str, limit: int = 25, since: int | None = None, retries: int = 4, timeout: int = 60) -> list[dict]:
    """OpenAlex: no key, generous limits; good fallback when arXiv/S2 are down."""
    params = {"search": query, "per-page": min(limit, 50), "sort": "relevance_score:desc",
              "select": "id,title,publication_year,cited_by_count,primary_location,ids,authorships,abstract_inverted_index"}
    if since:
        params["filter"] = f"publication_year:>{since - 1}"
    mail = os.environ.get("OPENALEX_MAILTO")
    if mail:
        params["mailto"] = mail
    r = _get("https://api.openalex.org/works", params=params, headers=UA, retries=retries, timeout=timeout)
    out = []
    for w in r.json().get("results", []):
        ids = w.get("ids") or {}
        arx = None
        loc = w.get("primary_location") or {}
        src = (loc.get("source") or {}).get("display_name") or ""
        pdf = loc.get("pdf_url") or ""
        for cand in (loc.get("landing_page_url") or "", pdf):
            m = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", cand)
            if m:
                arx = m.group(1)
        inv = w.get("abstract_inverted_index") or {}
        words = sorted((pos, t) for t, poss in inv.items() for pos in poss)
        abstract = " ".join(t for _, t in words)
        out.append({"source": "openalex", "id": ids.get("openalex", w.get("id")), "arxiv": arx,
                    "doi": (ids.get("doi") or "").replace("https://doi.org/", "") or None,
                    "title": w.get("title"), "authors": [a["author"]["display_name"] for a in w.get("authorships", []) if a.get("author")],
                    "year": w.get("publication_year"), "venue": src, "abstract": abstract,
                    "url": loc.get("landing_page_url") or w.get("id"), "citations": w.get("cited_by_count"), "pdf": pdf})
    return out


def library_search(query: str, limit: int = 10, base_url: str | None = None) -> list[dict]:
    """The platform's own library of published papers (searched before external indexes)."""
    base = (base_url or os.environ.get("RH_LIBRARY_URL") or "").rstrip("/")
    if not base:
        return []
    r = requests.get(f"{base}/api/v1/search", params={"q": query, "limit": limit}, headers=UA, timeout=15)
    r.raise_for_status()
    out = []
    for p in r.json().get("results", []):
        out.append({"source": "library", "id": p["id"], "title": p.get("title"),
                    "authors": [a.get("name") for a in p.get("authors", [])], "year": int((p.get("published_at") or "0000")[:4] or 0),
                    "venue": "internal library", "abstract": p.get("abstract") or "",
                    "url": p.get("url"), "citations": None, "repo": p.get("repo_url"), "ai_generated": True})
    return out


def openreview_search(query: str, limit: int = 25, since: int | None = None) -> list[dict]:
    """OpenReview full-text search over forum notes (ICLR, NeurIPS, CoRL, TMLR, workshops)."""
    r = _get("https://api2.openreview.net/notes/search", headers=UA, retries=2, timeout=30,
             params={"term": query, "type": "terms", "content": "all", "source": "forum", "limit": min(limit, 50)})
    out = []

    def val(c, k):
        v = c.get(k)
        return v.get("value") if isinstance(v, dict) else v

    for n in r.json().get("notes", []):
        c = n.get("content") or {}
        ms = n.get("pdate") or n.get("cdate") or 0
        year = time.gmtime(ms / 1000).tm_year if ms else None
        if since and year and year < since:
            continue
        out.append({"source": "openreview", "id": n.get("forum") or n.get("id"), "title": val(c, "title"),
                    "authors": val(c, "authors") or [], "year": year, "venue": val(c, "venue") or "",
                    "abstract": val(c, "abstract") or "", "url": f"https://openreview.net/forum?id={n.get('forum') or n.get('id')}",
                    "citations": None})
    return out


def s2_citations(arxiv_id: str, limit: int = 50, since: int | None = None) -> list[dict]:
    params = {"limit": min(max(limit * 10, 100), 1000), "fields": S2_FIELDS}
    r = _get(f"{S2}/paper/arXiv:{arxiv_id}/citations", params=params, headers=_s2_headers())
    out = []
    for c in r.json().get("data", []):
        p = c.get("citingPaper") or {}
        if since and (p.get("year") or 0) < since:
            continue
        ext = p.get("externalIds") or {}
        out.append({"source": "s2", "id": p.get("paperId"), "arxiv": ext.get("ArXiv"), "title": p.get("title"),
                    "authors": [a["name"] for a in p.get("authors", [])], "year": p.get("year"),
                    "venue": p.get("venue") or "", "citations": p.get("citationCount"), "url": p.get("url"),
                    "abstract": p.get("abstract") or ""})
    out.sort(key=lambda d: -(d["citations"] or 0))
    return out[:limit]


def github_repos(query: str, limit: int = 20, since: int | None = None, min_stars: int = 5) -> list[dict]:
    q = f"{query} stars:>={min_stars}"
    if since:
        q += f" pushed:>={since}-01-01"
    r = _get("https://api.github.com/search/repositories", headers=_gh_headers(),
             params={"q": q, "sort": "stars", "order": "desc", "per_page": min(limit, 50)})
    out = []
    for it in r.json().get("items", []):
        out.append({"source": "github", "full_name": it["full_name"], "url": it["html_url"],
                    "stars": it["stargazers_count"], "pushed": it["pushed_at"][:10], "created": it["created_at"][:10],
                    "language": it.get("language"), "license": (it.get("license") or {}).get("spdx_id"),
                    "description": it.get("description") or "", "topics": it.get("topics", []),
                    "archived": it.get("archived", False)})
    return out


def dedup(items: list[dict]) -> list[dict]:
    seen, out = set(), []
    for it in items:
        key = re.sub(r"[^a-z0-9]", "", (it.get("title") or it.get("full_name") or "").lower())[:80]
        if key and key not in seen:
            seen.add(key)
            out.append(it)
    return out


def _bib_key(authors: list[str], year, title: str) -> str:
    first = re.sub(r"[^a-z]", "", (authors[0].split()[-1] if authors else "anon").lower()) or "anon"
    stop = {"a", "an", "the", "on", "of", "for", "in", "to", "and", "with", "towards", "toward"}
    word = next((w for w in re.sub(r"[^a-z ]", " ", (title or "").lower()).split() if w not in stop), "paper")
    return f"{first}{year or ''}{word}"


def _bib_escape(s: str) -> str:
    return re.sub(r"([&%#_])", r"\\\1", s or "")


def bibtex_for(ident: str) -> str | None:
    """Identifier -> BibTeX with a resolvable id field, so `rh lit verify` can check it later.

    arXiv ids come from the arXiv API and DOIs from Crossref (both authoritative and keyless);
    anything else is treated as a Semantic Scholar paper id."""
    ident = ident.strip()
    if LIBRARY_ID.match(ident):
        raise ValueError("library papers (lib-YYMM-NNNNN) have no arXiv or Crossref record "
                         "and cannot be cited with `rh lit cite` yet. Cite the published work they build on.")
    ident = re.sub(r"^(arxiv:|https?://arxiv\.org/(abs|pdf)/)", "", ident, flags=re.IGNORECASE)
    ident = re.sub(r"^(doi:|https?://(dx\.)?doi\.org/)", "", ident, flags=re.IGNORECASE)
    if re.match(r"^\d{4}\.\d{4,5}(v\d+)?$", ident):
        from .citations import arxiv_lookup
        aid = re.sub(r"v\d+$", "", ident)
        rec = arxiv_lookup([aid]).get(aid)
        if not rec:
            return None
        key = _bib_key(rec["authors"], rec["year"], rec["title"])
        return (f"@article{{{key},\n  title={{{{{_bib_escape(rec['title'])}}}}},\n  author={{{' and '.join(rec['authors'])}}},\n"
                f"  journal={{arXiv preprint arXiv:{aid}}},\n  year={{{rec['year']}}},\n  eprint={{{aid}}},\n"
                f"  archivePrefix={{arXiv}},\n  url={{https://arxiv.org/abs/{aid}}}\n}}")
    if ident.lower().startswith("10."):
        from .citations import crossref_doi
        rec = crossref_doi(ident)
        if not rec:
            return None
        key = _bib_key(rec["authors"], rec["year"], rec["title"])
        venue = rec.get("venue") or ""
        return (f"@article{{{key},\n  title={{{{{_bib_escape(rec['title'])}}}}},\n  author={{{' and '.join(rec['authors'])}}},\n"
                f"  journal={{{_bib_escape(venue)}}},\n  year={{{rec['year']}}},\n  doi={{{ident}}},\n  url={{https://doi.org/{ident}}}\n}}")
    r = _get(f"{S2}/paper/{ident}", params={"fields": S2_FIELDS + ",citationStyles"}, headers=_s2_headers())
    p = r.json()
    ext = p.get("externalIds") or {}
    if ext.get("ArXiv"):
        return bibtex_for(ext["ArXiv"])
    if ext.get("DOI"):
        return bibtex_for(ext["DOI"])
    bib = (p.get("citationStyles") or {}).get("bibtex")
    return bib.strip() if bib else None


def _suffix(n: int) -> str:
    """2 -> b, 3 -> c, ..., 26 -> z, 27 -> x27 (always letters and digits, valid in a BibTeX key)."""
    return chr(96 + n) if n <= 26 else f"x{n}"


def add_bib(bib_path: Path, entries: list[str], present: dict | None = None) -> list[str]:
    """Append entries to refs.bib and return the keys added. A paper that is already there (same arXiv id
    or DOI) is not added again; `present`, if given, receives {id: existing key} for those, so the caller
    can tell the author which key to cite."""
    bib_path.parent.mkdir(parents=True, exist_ok=True)
    existing = bib_path.read_text() if bib_path.exists() else ""
    have = {k.lower() for k in re.findall(r"@\w+\{([^,]+),", existing)}
    ids: dict[str, str] = {}                        # arXiv id or DOI -> the key that already cites it
    for blk in re.finditer(r"@\w+\{([^,]+),(.*?)(?=\n@|\Z)", existing, flags=re.DOTALL):
        for i in re.findall(r"(?:eprint|doi)\s*=\s*\{([^}]+)\}", blk.group(2), flags=re.IGNORECASE):
            ids[i] = blk.group(1)
    added = []
    with bib_path.open("a") as f:
        for e in entries:
            m = re.search(r"@\w+\{([^,]+),", e)
            if not m:
                continue
            key = m.group(1)
            ident = re.search(r"(?:eprint|doi)\s*=\s*\{([^}]+)\}", e, flags=re.IGNORECASE)
            if ident and ident.group(1) in ids:     # this very paper is already in the bibliography
                if present is not None:
                    present[ident.group(1)] = ids[ident.group(1)]
                continue
            if " ".join(e.split()) in " ".join(existing.split()):
                continue                            # the identical entry (one without an id) is already there
            if key.lower() in have:                 # same generated key, different paper: never let one key stand for two
                n = 2
                while f"{key}{_suffix(n)}".lower() in have:
                    n += 1
                new = f"{key}{_suffix(n)}"          # zhang2023learning -> zhang2023learningb
                e = e.replace("{" + key + ",", "{" + new + ",", 1)
                key = new
            f.write(("\n" if existing or added else "") + e + "\n")
            have.add(key.lower())
            if ident:
                ids[ident.group(1)] = key
            added.append(key)
    return added


def save_candidates(path: Path, items: list[dict], query: str) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        for it in items:
            f.write(json.dumps({**it, "query": query, "fetched": time.strftime("%Y-%m-%d")}) + "\n")
    return len(items)
