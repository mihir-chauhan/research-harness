"""Be a polite client of the public metadata APIs, across processes.

Several studies run on one machine at once and each one searches and verifies references. Without a
shared pace they exceed arXiv's limit of one request every three seconds together, the API answers
429 or drops batches, and citation checks fail for reasons that have nothing to do with the paper.
`pace(url)` waits its turn through a lock file per host; arXiv records are cached on disk.
"""
from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import re
import socket
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

MAX_REDIRECTS = 5                   # hops one lookup may follow
MAX_BYTES = 20 * 1024 * 1024        # the largest answer a lookup reads (metadata records are kilobytes)


class Refused(requests.RequestException):
    """A lookup was sent somewhere it must not go (a redirect to a non-public or non-https address, too many
    redirects) or answered with more than a lookup reads. Not retried."""


def public_host(host: str) -> bool:
    """True when `host` resolves, and only to public addresses: not this machine, not a private or link-local
    network (169.254.169.254 is where cloud machines keep their credentials), not a reserved range."""
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        return False
    for a in found:
        try:
            ip = ipaddress.ip_address(a.split("%")[0])
        except ValueError:
            return False
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.version == 6 and (int(ip) >> 32 == 0 or ip in _NAT64[0] or ip in _NAT64[1]):      # an IPv4 address carried inside an IPv6 one
            ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
        if not ip.is_global or ip.is_multicast:
            return False
    return bool(found)


_NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


def get(url: str, *, params=None, headers=None, timeout: float = 30, max_redirects: int = MAX_REDIRECTS, max_bytes: int = MAX_BYTES):
    """GET for the metadata lookups (arXiv, Crossref, DataCite, OpenAlex, doi.org). The first address is one the
    harness chose; where it redirects is chosen by someone else (doi.org sends each DOI to the address its
    registrant set), so redirects are followed by hand: https only, to hosts that resolve to public addresses,
    a few hops at most, credentials not carried to another host, and the body read up to a limit.
    (The host is checked when it is resolved here, not again when the connection is made: a name that changes
    its answer between the two is not covered.)"""
    headers, deadline = dict(headers or {}), time.monotonic() + 4 * float(timeout)
    for hop in range(max_redirects + 1):
        r = requests.get(url, params=params if hop == 0 else None, headers=headers, timeout=timeout, allow_redirects=False, stream=True)
        if not getattr(r, "is_redirect", False):
            return _capped(r, max_bytes, deadline)
        r.close()
        try:
            target = urljoin(str(r.url), r.headers.get("location") or "")
            to, was = urlparse(target), urlparse(url)
            to.hostname
        except ValueError:
            raise Refused("redirect to an address that cannot be read was not followed") from None
        # one reading of the address only: a target that parsers split differently (a backslash, a userinfo part,
        # white space or control characters in it) is not followed at all
        odd = any(c in target for c in "\\@") or any(ord(c) <= 32 or ord(c) == 127 for c in target)
        if odd or to.scheme != "https" or not to.hostname or not public_host(to.hostname):
            raise Refused(f"redirect from {was.hostname} to an address that is not public https was not followed")
        if to.hostname != was.hostname:
            headers = {k: v for k, v in headers.items() if k.lower() not in ("authorization", "cookie", "x-api-key")}
        url = target
    raise Refused(f"more than {max_redirects} redirects")


def _capped(r, max_bytes: int, deadline: float):
    """The response with its body read, or Refused when the body is larger than `max_bytes` or still arriving at `deadline`."""
    if not hasattr(r, "iter_content"):              # a stand-in response (tests)
        return r
    declared = r.headers.get("content-length") or ""
    if declared.isdigit() and int(declared) > max_bytes:
        r.close()
        raise Refused(f"answer of {declared} bytes is larger than a lookup reads")
    body = bytearray()
    for chunk in r.iter_content(65536):
        body += chunk
        if len(body) > max_bytes or time.monotonic() > deadline:
            r.close()
            raise Refused("answer too large or too slow for a lookup")
    r._content, r._content_consumed = bytes(body), True
    return r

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
