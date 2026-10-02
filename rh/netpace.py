"""Be a polite client of the public metadata APIs, across processes.

Several studies run on one machine at once and each one searches and verifies references. Without a
shared pace they exceed arXiv's limit of one request every three seconds together, the API answers
429 or drops batches, and citation checks fail for reasons that have nothing to do with the paper.
`pace(url)` waits its turn through a lock file per host; arXiv records are cached on disk.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

# seconds between requests to one host, summed over every harness process on the machine
MIN_INTERVAL = {
    "export.arxiv.org": 3.0,
    "api.semanticscholar.org": 1.2,
    "api.crossref.org": 0.25,
    "api.datacite.org": 0.25,
    "api.openalex.org": 0.2,
    "api2.openreview.net": 0.5,
}
ARXIV_TTL = 30 * 86400


def cache_dir() -> Path:
    d = Path(os.environ.get("RH_CACHE_DIR") or Path.home() / ".cache" / "research-harness")
    d.mkdir(parents=True, exist_ok=True)
    return d


def pace(url: str) -> float:
    """Wait until this host may be called again. Returns the seconds waited. Best effort: a cache
    directory that cannot be written never blocks a request."""
    host = urlparse(url).hostname or ""
    gap = MIN_INTERVAL.get(host)
    if not gap:
        return 0.0
    try:
        with open(cache_dir() / f"pace-{host}.lock", "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)           # held while waiting, so callers queue in turn
            f.seek(0)
            try:
                last = float(f.read().strip() or 0)
            except ValueError:
                last = 0.0
            wait = min(max(0.0, last + gap - time.time()), gap)
            if wait:
                time.sleep(wait)
            f.seek(0)
            f.truncate()
            f.write(repr(time.time()))
            f.flush()
            return wait
    except OSError:
        return 0.0


def _arxiv_path(aid: str) -> Path:
    d = cache_dir() / "arxiv"
    d.mkdir(exist_ok=True)
    return d / (re.sub(r"[^A-Za-z0-9.\-]", "_", aid) + ".json")


def arxiv_cached(aid: str) -> dict | None:
    """A record fetched from the arXiv API earlier (never anything else), or None."""
    if os.environ.get("RH_NO_CACHE") == "1":
        return None
    try:
        p = _arxiv_path(aid)                # inside the try: an unusable cache directory means "not cached", never an error
        if time.time() - p.stat().st_mtime > ARXIV_TTL:
            return None
        rec = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and rec.get("arxiv") == aid and rec.get("title") else None


def arxiv_store(aid: str, rec: dict) -> None:
    if os.environ.get("RH_NO_CACHE") == "1":
        return
    try:
        tmp = _arxiv_path(aid).with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(rec))
        tmp.replace(_arxiv_path(aid))
    except OSError:
        pass
