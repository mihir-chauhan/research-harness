"""Citation verification: every reference a paper cites must resolve to a real publication.

  rh lit verify            check each entry of paper/refs.bib against arXiv / Crossref / OpenAlex,
                           write paper/citations.json, exit 1 if a cited key is not verified

An entry is `verified` when an authoritative index returns a record whose title matches the
entry's title (and, when only a title search was possible, whose year and first author agree).
Statuses: verified | mismatch (the id resolves to a different paper) | not_found | error (network).
Only `verified` counts. `rh check` and the platform's Publish button both read citations.json.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

import requests

from . import netpace
from .netpace import arxiv_cached, arxiv_store, pace

UA = {"User-Agent": "research-harness/0.2 (citation verifier; mailto:research-harness@users.noreply.github.com)"}
ARXIV_RE = re.compile(r"(?:arxiv[:.\s/]*|abs/)(\d{4}\.\d{4,5})(?:v\d+)?", re.IGNORECASE)
ARXIV_OLD_RE = re.compile(r"(?:arxiv[:.\s/]*|abs/)([a-z\-]+(?:\.[A-Z]{2})?/\d{7})", re.IGNORECASE)
DOI_RE = re.compile(r"(10\.\d{4,9}/[^\s{}\",]+)")
TITLE_OK = 0.90      # similarity needed when the id is authoritative (arXiv id / DOI)
SEARCH_OK = 0.93     # stricter when we only searched by title


# ------------------------------------------------------------------ bib parsing
def parse_bib(text: str) -> list[dict]:
    """Small BibTeX reader: returns [{key, type, fields{lower-case name: value}}]. Handles nested
    braces and quoted values; ignores @comment/@string/@preamble."""
    out, i, n = [], 0, len(text)
    while True:
        m = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,").search(text, i)
        if not m:
            break
        typ, key = m.group(1).lower(), m.group(2)
        j, depth = m.end(), 1
        while j < n and depth:
            c = text[j]
            depth += (c == "{") - (c == "}")
            j += 1
        body, i = text[m.end():j - 1], j
        if typ in ("comment", "string", "preamble"):
            continue
        out.append({"key": key, "type": typ, "fields": _fields(body)})
    return out


def _fields(body: str) -> dict:
    fields, i, n = {}, 0, len(body)
    while i < n:
        m = re.compile(r"\s*([A-Za-z][\w\-]*)\s*=\s*").match(body, i)
        if not m:
            i += 1
            continue
        name, i = m.group(1).lower(), m.end()
        if i >= n:
            break
        if body[i] == "{":
            depth, j = 1, i + 1
            while j < n and depth:
                depth += (body[j] == "{") - (body[j] == "}")
                j += 1
            val, i = body[i + 1:j - 1], j
        elif body[i] == '"':
            j = body.find('"', i + 1)
            j = n if j < 0 else j
            val, i = body[i + 1:j], j + 1
        else:
            j = body.find(",", i)
            j = n if j < 0 else j
            val, i = body[i:j].strip(), j
        fields[name] = " ".join(val.split())
        while i < n and body[i] in ", \n\t\r":
            i += 1
    return fields


def norm_title(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = re.sub(r"\\[a-zA-Z]+\s*", " ", s)          # \emph, \textit ...
    s = re.sub(r"[{}$\\]", "", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def similarity(a: str, b: str) -> float:
    a, b = norm_title(a), norm_title(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _surname(author_field: str) -> str:
    first = re.split(r"\s+and\s+", author_field or "", maxsplit=1)[0].strip()
    if not first:
        return ""
    last = first.split(",")[0] if "," in first else first.split()[-1]
    return norm_title(last)


def ids_of(entry: dict) -> tuple[str | None, str | None]:
    """(arxiv_id, doi) found anywhere in the entry."""
    f = entry["fields"]
    blob = " ".join(f"{k}={v}" for k, v in f.items())
    arx = None
    if f.get("eprint") and re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", f["eprint"].strip()):
        arx = re.sub(r"v\d+$", "", f["eprint"].strip())
    if not arx:
        m = ARXIV_RE.search(blob) or ARXIV_OLD_RE.search(blob)
        arx = m.group(1) if m else None
    doi = None
    m = DOI_RE.search(f.get("doi", "") or "") or DOI_RE.search(f.get("url", "") or "")
    if m:
        doi = m.group(1).rstrip(".,;)")
    if doi and doi.lower().startswith("10.48550/arxiv."):
        arx, doi = arx or doi.split("arXiv.", 1)[-1].split("arxiv.", 1)[-1], None
    return arx, doi


# ------------------------------------------------------------------ resolvers
def _get(url, params=None, headers=None, timeout=30, retries=3):
    last = None
    for i in range(retries):
        try:
            pace(url)
            # redirects (doi.org sends a DOI wherever its registrant chose) only to public https addresses, body capped
            r = netpace.get(url, params=params, headers={**UA, **(headers or {})}, timeout=timeout)
        except netpace.Refused:
            raise
        except requests.RequestException as e:
            last = e
            time.sleep(2 * 2 ** i)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            last = requests.HTTPError(f"{r.status_code} from {url}")
            time.sleep(3 * 2 ** i)
            continue
        return r
    raise last if last else RuntimeError(f"request failed: {url}")


def arxiv_lookup(ids: list[str], use_cache: bool = True) -> dict[str, dict]:
    """arXiv id -> {title, authors, year, url}. Batched; missing ids are absent from the result.
    `use_cache=False` asks the API for every id (the platform's own check never trusts a file)."""
    out: dict[str, dict] = {}
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for aid in ids if use_cache else []:              # records the API returned earlier (see netpace)
        rec = arxiv_cached(aid)
        if rec:
            out[aid] = rec
    ids = [a for a in ids if a not in out]
    for k in range(0, len(ids), 40):
        chunk = ids[k:k + 40]
        try:
            r = _get("https://export.arxiv.org/api/query", params={"id_list": ",".join(chunk), "max_results": len(chunk)})
            r.raise_for_status()
            entries = ET.fromstring(r.text).findall("a:entry", ns)
        except (requests.RequestException, ET.ParseError):
            # The arXiv API is rate limited or down. Every arXiv paper also has a DOI record at DataCite
            # (10.48550/arXiv.<id>), registered by arXiv itself: the same facts from a second index.
            for aid in chunk:
                rec = arxiv_via_datacite(aid)
                if rec:
                    out[aid] = rec
                    arxiv_store(aid, rec)
            continue
        for e in entries:
            idn = e.find("a:id", ns)
            title = e.find("a:title", ns)
            if idn is None or title is None or "/abs/" not in (idn.text or ""):
                continue
            aid = re.sub(r"v\d+$", "", idn.text.rsplit("/abs/", 1)[-1])
            out[aid] = {"title": " ".join((title.text or "").split()),
                        "authors": [a.find("a:name", ns).text for a in e.findall("a:author", ns)],
                        "year": int(e.find("a:published", ns).text[:4]),
                        "url": f"https://arxiv.org/abs/{aid}", "arxiv": aid}
            arxiv_store(aid, out[aid])
    return out


def arxiv_via_datacite(aid: str) -> dict | None:
    """The DataCite record of an arXiv paper, in the shape `arxiv_lookup` returns. None when DataCite
    has no such DOI (the id does not exist); raises when DataCite cannot be reached either."""
    r = _get(f"https://api.datacite.org/dois/10.48550/arXiv.{aid}", headers={"Accept": "application/vnd.api+json"})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    a = (r.json().get("data") or {}).get("attributes") or {}
    title = " ".join((((a.get("titles") or [{}])[0]).get("title") or "").split())
    if not title:
        return None
    authors = []
    for c in a.get("creators") or []:
        name = c.get("name") or ""
        if "," in name:                               # "Family, Given" -> "Given Family"
            fam, _, giv = name.partition(",")
            name = f"{giv.strip()} {fam.strip()}"
        authors.append(name.strip())
    year = a.get("publicationYear")
    return {"title": title, "authors": authors, "year": int(year) if year else None,
            "url": f"https://arxiv.org/abs/{aid}", "arxiv": aid, "source": "datacite"}


def crossref_doi(doi: str) -> dict | None:
    r = _get(f"https://api.crossref.org/works/{requests.utils.quote(doi, safe='/')}")
    if r.status_code == 404:
        return _datacite_doi(doi)
    r.raise_for_status()
    return _crossref_item(r.json().get("message") or {})


def _datacite_doi(doi: str) -> dict | None:
    r = _get(f"https://doi.org/{quote(doi, safe='/:;()')}", headers={"Accept": "application/vnd.citationstyles.csl+json"})
    if r.status_code != 200:
        return None
    try:
        j = r.json()
    except ValueError:
        return None
    year = None
    parts = ((j.get("issued") or {}).get("date-parts") or [[None]])[0]
    if parts and parts[0]:
        year = int(parts[0])
    return {"title": j.get("title") or "", "authors": [f"{a.get('given', '')} {a.get('family', '')}".strip() for a in j.get("author", [])],
            "year": year, "url": f"https://doi.org/{doi}", "doi": doi}


def _crossref_item(it: dict) -> dict:
    year = None
    for k in ("published-print", "published-online", "published", "issued", "created"):
        parts = ((it.get(k) or {}).get("date-parts") or [[None]])[0]
        if parts and parts[0]:
            year = int(parts[0])
            break
    return {"title": " ".join((it.get("title") or [""])[0].split()),
            "authors": [f"{a.get('given', '')} {a.get('family', '')}".strip() for a in it.get("author", [])],
            "year": year, "doi": it.get("DOI"), "url": f"https://doi.org/{it.get('DOI')}" if it.get("DOI") else it.get("URL"),
            "venue": (it.get("container-title") or [""])[0]}


def crossref_search(title: str, author: str = "") -> list[dict]:
    r = _get("https://api.crossref.org/works", params={"query.bibliographic": f"{title} {author}".strip(), "rows": 5,
                                                         "select": "DOI,title,author,issued,published,container-title,URL"})
    r.raise_for_status()
    return [_crossref_item(it) for it in (r.json().get("message") or {}).get("items", [])]


def openalex_search(title: str) -> list[dict]:
    r = _get("https://api.openalex.org/works", params={"filter": f"title.search:{re.sub(r'[,:|]', ' ', title)}", "per-page": 5,
                                                         "select": "id,title,publication_year,ids,authorships"})
    r.raise_for_status()
    out = []
    for w in r.json().get("results", []):
        out.append({"title": w.get("title") or "", "year": w.get("publication_year"),
                    "authors": [a["author"]["display_name"] for a in w.get("authorships", []) if a.get("author")],
                    "url": (w.get("ids") or {}).get("doi") or w.get("id"),
                    "doi": ((w.get("ids") or {}).get("doi") or "").replace("https://doi.org/", "") or None})
    return out


def arxiv_title_search(title: str) -> list[dict]:
    q = re.sub(r"[^A-Za-z0-9 ]+", " ", title)
    r = _get("https://export.arxiv.org/api/query", params={"search_query": f'ti:"{q}"', "max_results": 5})
    r.raise_for_status()
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for e in ET.fromstring(r.text).findall("a:entry", ns):
        aid = re.sub(r"v\d+$", "", e.find("a:id", ns).text.rsplit("/abs/", 1)[-1])
        out.append({"title": " ".join((e.find("a:title", ns).text or "").split()),
                    "authors": [a.find("a:name", ns).text for a in e.findall("a:author", ns)],
                    "year": int(e.find("a:published", ns).text[:4]), "url": f"https://arxiv.org/abs/{aid}", "arxiv": aid})
    return out


class Resolver:
    """Network access behind one object so tests can substitute a fake."""
    arxiv_lookup = staticmethod(arxiv_lookup)
    crossref_doi = staticmethod(crossref_doi)
    crossref_search = staticmethod(crossref_search)
    openalex_search = staticmethod(openalex_search)
    arxiv_title_search = staticmethod(arxiv_title_search)


class FreshResolver(Resolver):
    """Every lookup goes to the network: no disk cache. Used by the platform's final check and by
    publishing, so nothing a study wrote on disk can stand in for the reference index."""

    @staticmethod
    def arxiv_lookup(ids: list[str]) -> dict[str, dict]:
        return arxiv_lookup(ids, use_cache=False)


def _fingerprint(entry: dict) -> str:
    f = entry["fields"]
    blob = json.dumps({k: f.get(k, "") for k in ("title", "author", "year", "eprint", "doi", "url", "journal", "volume")}, sort_keys=True)
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def _author_ok(entry: dict, rec: dict) -> bool:
    sur = _surname(entry["fields"].get("author", ""))
    if not sur:
        return True
    return any(sur in norm_title(a) for a in rec.get("authors") or []) or not rec.get("authors")


def _year_ok(entry: dict, rec: dict, slack: int = 1) -> bool:
    try:
        y = int(re.search(r"\d{4}", entry["fields"].get("year", "")).group(0))
    except (AttributeError, ValueError):
        return True
    return rec.get("year") is None or abs(int(rec["year"]) - y) <= slack


def verify_entries(entries: list[dict], resolver: Resolver | None = None, cache: dict | None = None) -> list[dict]:
    resolver = resolver or Resolver()
    cache = cache or {}
    results: dict[str, dict] = {}
    todo = []
    for e in entries:
        fp = _fingerprint(e)
        hit = cache.get(e["key"])
        if hit and hit.get("fingerprint") == fp and hit.get("status") == "verified":
            results[e["key"]] = hit
        else:
            todo.append((e, fp))
    # arXiv ids in one batch
    arx_ids = sorted({ids_of(e)[0] for e, _ in todo if ids_of(e)[0]})
    arx: dict[str, dict] = {}
    arx_err = None
    if arx_ids:
        try:
            arx = resolver.arxiv_lookup(arx_ids)
        except Exception as ex:  # network trouble: reported per entry below
            arx_err = str(ex)
    for e, fp in todo:
        title = e["fields"].get("title", "")
        res = {"key": e["key"], "fingerprint": fp, "title": title, "status": "not_found", "method": None,
               "similarity": 0.0, "resolved": None, "note": ""}
        aid, doi = ids_of(e)
        try:
            if not title:
                res["note"] = "entry has no title"
            elif aid:
                res["method"] = "arxiv-id"
                rec = arx.get(aid)
                if arx_err:
                    res.update(status="error", note=f"arXiv lookup failed: {arx_err}")
                elif rec is None:
                    res["note"] = f"arXiv id {aid} does not exist"
                else:
                    _judge(res, e, rec, TITLE_OK, need_author=False)
            elif doi:
                res["method"] = "doi"
                rec = resolver.crossref_doi(doi)
                if rec is None:
                    res["note"] = f"DOI {doi} does not resolve"
                else:
                    _judge(res, e, rec, TITLE_OK, need_author=False)
            else:
                res["method"] = "title-search"
                best = None
                for fn in (resolver.crossref_search, resolver.openalex_search, resolver.arxiv_title_search):
                    try:
                        cands = fn(title, _surname(e["fields"].get("author", ""))) if fn is resolver.crossref_search else fn(title)
                    except Exception as ex:
                        res["note"] = f"{getattr(fn, '__name__', 'search')} failed: {ex}"
                        continue
                    for c in cands:
                        s = similarity(title, c.get("title", ""))
                        if s >= SEARCH_OK and _author_ok(e, c) and _year_ok(e, c) and (best is None or s > best[0]):
                            best = (s, c)
                    if best:
                        break
                if best:
                    res.update(status="verified", similarity=round(best[0], 3), resolved=best[1], note="")
                elif not res["note"]:
                    res["note"] = "no index returned a record with a matching title, first author and year"
                elif "failed" in res["note"]:
                    res["status"] = "error"
        except Exception as ex:
            res.update(status="error", note=str(ex)[:300])
        results[e["key"]] = res
    return [results[e["key"]] for e in entries]


def _judge(res: dict, entry: dict, rec: dict, threshold: float, need_author: bool) -> None:
    s = similarity(entry["fields"].get("title", ""), rec.get("title", ""))
    res["similarity"] = round(s, 3)
    res["resolved"] = rec
    if s >= threshold and (not need_author or _author_ok(entry, rec)):
        res["status"] = "verified"
    else:
        res["status"] = "mismatch"
        res["note"] = f"the id resolves to a different paper: {rec.get('title', '')[:120]!r}"


def strip_comments(tex: str) -> str:
    """Drop LaTeX comments (an unescaped % to the end of the line)."""
    return "\n".join(re.split(r"(?<!\\)%", l, maxsplit=1)[0] for l in tex.splitlines())


# every command that puts a reference in the bibliography: \cite, \citet, \citep, \citeauthor, \citealt,
# \citeyear, \autocite, \parencite, \textcite, \footcite, \nocite ... with up to two optional arguments
CITE_RE = re.compile(r"\\[A-Za-z]*cite[A-Za-z]*\*?(?:\[[^\]]*\]){0,2}\{([^}]+)\}")


def cited_keys(paper_dir: Path) -> set[str]:
    """Keys cited anywhere in the paper sources. `\nocite{*}` yields the key "*" (the whole bibliography)."""
    keys: set[str] = set()
    for t in paper_dir.rglob("*.tex"):
        body = strip_comments(t.read_text(errors="ignore"))
        for m in CITE_RE.finditer(body):
            keys.update(k.strip() for k in m.group(1).split(",") if k.strip())
    return keys


def verify_paper(paper_dir: Path, resolver: Resolver | None = None, use_cache: bool = True) -> dict:
    """Verify paper/refs.bib, write paper/citations.json, return the report.

    `use_cache=True` (the agent's own `rh lit verify`) skips entries the previous report already
    verified. The report lives in the workspace, where the agent can edit it, so anything that
    decides whether a paper may be published passes `use_cache=False` and resolves every entry again."""
    bib = paper_dir / "refs.bib"
    entries = parse_bib(bib.read_text(errors="ignore")) if bib.exists() else []
    out_path = paper_dir / "citations.json"
    cache = {}
    if use_cache and out_path.exists():
        try:
            cache = {r["key"]: r for r in json.loads(out_path.read_text()).get("entries", [])}
        except (ValueError, KeyError, TypeError):
            cache = {}
    cited = cited_keys(paper_dir)
    if "*" in cited:                                  # \nocite{*}: every entry is in the bibliography
        cited = (cited - {"*"}) | {e["key"] for e in entries}
    results = verify_entries(entries, resolver, cache)
    have = {r["key"] for r in results}
    for r in results:
        r["cited"] = r["key"] in cited
    missing = sorted(cited - have)
    low = [e["key"].lower() for e in entries]                  # BibTeX matches keys case-insensitively and typesets the first
    dupes = sorted({e["key"] for e in entries if low.count(e["key"].lower()) > 1})
    bad = [r["key"] for r in results if r["cited"] and (r["status"] != "verified" or r["key"] in dupes)]
    report = {
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "summary": {"entries": len(results), "cited": len(cited), "cited_verified": len(cited) - len(bad) - len(missing),
                    "unverified_cited": bad, "cited_but_missing_from_bib": missing, "duplicate_keys": dupes,
                    "ok": bool(cited) and not bad and not missing and not dupes},
        "entries": results,
    }
    out_path.write_text(json.dumps(report, indent=2) + "\n")
    return report


def load_report(paper_dir: Path) -> dict | None:
    p = paper_dir / "citations.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except ValueError:
        return None


def report_is_current(paper_dir: Path, report: dict | None) -> tuple[bool, str]:
    """True when citations.json covers exactly the keys the paper cites now, all verified, and each
    verified record still matches the refs.bib entry it was computed from."""
    if not report:
        return False, "paper/citations.json missing: run `rh lit verify`"
    bib = paper_dir / "refs.bib"
    entries = {e["key"]: e for e in parse_bib(bib.read_text(errors="ignore"))} if bib.exists() else {}
    by_key = {r["key"]: r for r in report.get("entries", [])}
    problems = []
    for k in sorted(cited_keys(paper_dir)):
        r = by_key.get(k)
        if k not in entries:
            problems.append(f"\\cite{{{k}}} not in refs.bib")
        elif r is None or r.get("fingerprint") != _fingerprint(entries[k]):
            problems.append(f"{k}: not verified since refs.bib changed (run `rh lit verify`)")
        elif r.get("status") != "verified":
            problems.append(f"{k}: {r.get('status')} ({r.get('note') or 'no matching record'})")
    return (not problems), "; ".join(problems)


def render(report: dict) -> str:
    lines = []
    icon = {"verified": "ok ", "mismatch": "BAD", "not_found": "???", "error": "ERR"}
    for r in report["entries"]:
        res = r.get("resolved") or {}
        lines.append(f"[{icon.get(r['status'], '?')}] {r['key']:<28} {'cited ' if r.get('cited') else 'unused'} "
                     f"{(r.get('method') or '-'):<12} sim={r.get('similarity', 0):.2f}  {res.get('url') or r.get('note', '')}")
    s = report["summary"]
    lines.append("")
    lines.append(f"cited keys: {s['cited']}  verified: {s['cited_verified']}  "
                 f"unverified: {len(s['unverified_cited'])}  missing from bib: {len(s['cited_but_missing_from_bib'])}")
    lines.append("CITATIONS VERIFIED" if s["ok"] else "CITATIONS NOT VERIFIED")
    return "\n".join(lines)
