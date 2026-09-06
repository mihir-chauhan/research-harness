"""Literature and repository discovery helpers (no API keys required).

  rh lit search "query" --since 2024 --limit 25     arXiv + Semantic Scholar -> literature/candidates.jsonl
  rh lit repos "query" --since 2024 --limit 20      GitHub code search sorted by stars, active repos only
  rh lit cite <arxiv_id|DOI|S2 paperId> ...         append BibTeX to paper/refs.bib (dedup by key)
  rh lit citations <arxiv_id>                       papers citing a paper (find what came *after* the SOTA)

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


def arxiv_search(query: str, limit: int = 25, since: int | None = None) -> list[dict]:
    r = _get("https://export.arxiv.org/api/query", headers=UA, params={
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


def s2_search(query: str, limit: int = 25, since: int | None = None) -> list[dict]:
    params = {"query": query, "limit": min(limit, 100), "fields": S2_FIELDS}
    if since:
        params["year"] = f"{since}-"
    r = _get(f"{S2}/paper/search", params=params, headers=_s2_headers())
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


def openalex_search(query: str, limit: int = 25, since: int | None = None) -> list[dict]:
    """OpenAlex: no key, generous limits; good fallback when arXiv/S2 are down."""
    params = {"search": query, "per-page": min(limit, 50), "sort": "relevance_score:desc",
              "select": "id,title,publication_year,cited_by_count,primary_location,ids,authorships,abstract_inverted_index"}
    if since:
        params["filter"] = f"publication_year:>{since - 1}"
    mail = os.environ.get("OPENALEX_MAILTO")
    if mail:
        params["mailto"] = mail
    r = _get("https://api.openalex.org/works", params=params, headers=UA)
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


def bibtex_for(ident: str) -> str | None:
    """arXiv id -> BibTeX via arXiv API + S2 metadata (S2 gives venue if published)."""
    ident = ident.strip()
    if re.match(r"^\d{4}\.\d{4,5}$", ident):
        key = f"arXiv:{ident}"
    elif ident.lower().startswith("10."):
        key = f"DOI:{ident}"
    else:
        key = ident
    r = _get(f"{S2}/paper/{key}", params={"fields": S2_FIELDS + ",citationStyles"}, headers=_s2_headers())
    p = r.json()
    bib = (p.get("citationStyles") or {}).get("bibtex")
    if bib:
        return bib.strip()
    # fallback: hand-build
    ext = p.get("externalIds") or {}
    first = (p.get("authors") or [{"name": "anon"}])[0]["name"].split()[-1].lower()
    cite = f"{first}{p.get('year')}{re.sub(r'[^a-z]', '', (p.get('title') or '').split()[0].lower())}"
    authors = " and ".join(a["name"] for a in p.get("authors", []))
    venue = p.get("venue") or ("arXiv preprint arXiv:" + ext["ArXiv"] if ext.get("ArXiv") else "")
    return (f"@article{{{cite},\n  title={{{p.get('title')}}},\n  author={{{authors}}},\n"
            f"  journal={{{venue}}},\n  year={{{p.get('year')}}}\n}}")


def add_bib(bib_path: Path, entries: list[str]) -> list[str]:
    bib_path.parent.mkdir(parents=True, exist_ok=True)
    existing = bib_path.read_text() if bib_path.exists() else ""
    have = set(re.findall(r"@\w+\{([^,]+),", existing))
    added = []
    with bib_path.open("a") as f:
        for e in entries:
            m = re.search(r"@\w+\{([^,]+),", e)
            if not m or m.group(1) in have:
                continue
            f.write(("\n" if existing or added else "") + e + "\n")
            have.add(m.group(1))
            added.append(m.group(1))
    return added


def save_candidates(path: Path, items: list[dict], query: str) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        for it in items:
            f.write(json.dumps({**it, "query": query, "fetched": time.strftime("%Y-%m-%d")}) + "\n")
    return len(items)
