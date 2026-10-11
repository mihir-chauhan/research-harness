"""Defences against abuse, kept apart from the pages they protect: where a request really came from,
whether it came from this site, sessions the server can end, per-account daily limits, the scan
counter's per-address budget, file checks for agent-writable folders, and the security log.

docs/SECURITY.md lists what each one stops and what none of them can."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Request

from .db import DB

log = logging.getLogger("rhweb.security")

SESSION_IDLE_S = 30 * 24 * 3600        # a session nobody used for this long is over
SESSION_MAX_S = 90 * 24 * 3600         # and no session outlives this, used or not
ACTIVE = ("clarifying", "briefing", "queued", "running")       # states in which a study holds a model or the machine; a draft
                                                                # waiting for its owner holds nothing and is not counted
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")       # what GitHub allows; the login becomes a folder name
HOST = re.compile(r"[A-Za-z0-9.-]{1,253}(:\d{1,5})?|\[[0-9A-Fa-f:]{2,45}\](:\d{1,5})?")
LOOPBACK = ("127.0.0.1", "::1", "localhost")


# ---------------------------------------------------------------------- who is asking
def client_ip(request: Request) -> str:
    """The address the request came from. The server (uvicorn, `forwarded_allow_ips`) has already
    replaced the peer with the forwarded address when, and only when, the connection came from the
    tunnel on this machine. Headers a client can type (CF-Connecting-IP, X-Forwarded-For) are not
    read here: a stranger must not choose which address the limits count against."""
    return request.client.host if request.client else "unknown"


def clean_host(value: str | None) -> str | None:
    """A Host header that is safe to print into links, or None."""
    value = (value or "").strip()
    return value if HOST.fullmatch(value) else None


def audit(event: str, request: Request | None = None, **fields) -> None:
    """One line per security-relevant event (failed sign-in, refused cross-site request, limit hit).
    Values a stranger typed are cut and stripped of control characters; secrets never go in."""
    parts = [time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "security", f"event={event}"]
    if request is not None:
        parts += [f"ip={client_ip(request)}", f"method={request.method}", f"path={_plain(request.url.path, 120)}"]
    parts += [f"{k}={_plain(v, 160)}" for k, v in fields.items()]
    log.warning(" ".join(parts))


def _plain(value, limit: int) -> str:
    text = "".join(ch if ch.isprintable() and ch not in '"\\' else "?" for ch in str(value))[:limit]
    return f'"{text}"' if " " in text or not text else text


# ---------------------------------------------------------------------- did it come from this site
def cross_site(request: Request, public_url: str = "") -> str | None:
    """Why a state-changing request looks like it was sent by another site, or None when it does not.
    Browsers say where a request comes from (Origin, Sec-Fetch-Site, Referer); a request that says
    nothing at all is a script, not a browser carrying someone's cookie, and is let through to the
    sign-in check."""
    own = {h for h in (clean_host(request.headers.get("host")), urlsplit(public_url).netloc or None) if h}
    if client_ip(request) in LOOPBACK or not public_url:        # behind the tunnel the public name arrives here
        own |= {h for h in (clean_host(request.headers.get("x-forwarded-host")),) if h}
    origin = request.headers.get("origin")
    if origin is not None:
        return None if urlsplit(origin).netloc in own and origin.startswith(("http://", "https://")) else "origin"
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return None if site in ("same-origin", "none") else "sec-fetch-site"
    referer = request.headers.get("referer")
    if referer is not None:
        return None if urlsplit(referer).netloc in own else "referer"
    return None


def http_url(value) -> str:
    """`value` when it is a plain http(s) address, else "". Links built from stored data (a repository,
    a reference found by a lookup service) go through this: never `javascript:` or `data:`."""
    value = str(value or "").strip()
    return value if re.fullmatch(r"https?://[^\s<>\"'`\\]{1,2000}", value) else ""


def safe_next(path: str | None) -> str:
    """Where to go after signing in: a path on this site and nothing else. `//host` and `/\\host`
    are addresses of other sites to a browser."""
    path = path or "/"
    if not path.startswith("/") or path.startswith(("//", "/\\")) or any(ch in path for ch in "\r\n\t\\") or len(path) > 300:
        return "/"
    return path


# ---------------------------------------------------------------------- sessions the server can end
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (              -- one row per signed-in browser; the cookie holds the id, the table its hash
  sid TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL,
  auth TEXT NOT NULL,
  created REAL NOT NULL, seen REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS quota_events (          -- what counts against an account's daily limits (rhweb/security.py)
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL, kind TEXT NOT NULL, ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS quota_events_user ON quota_events(user_id, kind, ts);
"""


def _hash(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


class Sessions:
    """Signed-in browsers, kept on the server so that signing out (or the owner) really ends them.
    The cookie is still signed; on its own it no longer proves anything."""

    def __init__(self, db: DB):
        self.db = db
        with db.conn() as c:
            c.executescript(SCHEMA)

    def open(self, user_id: int, auth: str) -> str:
        sid, t = secrets.token_urlsafe(32), time.time()
        self.db.run("DELETE FROM sessions WHERE seen < ? OR created < ?", (t - SESSION_IDLE_S, t - SESSION_MAX_S))
        self.db.run("INSERT INTO sessions(sid, user_id, auth, created, seen) VALUES (?,?,?,?,?)", (_hash(sid), user_id, auth, t, t))
        return sid

    def lookup(self, sid) -> dict | None:
        """{'user_id', 'auth'} of a live session, else None."""
        if not isinstance(sid, str) or not sid:
            return None
        t = time.time()
        row = self.db.one("SELECT user_id, auth, created, seen FROM sessions WHERE sid=?", (_hash(sid),))
        if not row or t - row["seen"] > SESSION_IDLE_S or t - row["created"] > SESSION_MAX_S:
            return None
        if t - row["seen"] > 600:                  # not a write on every page view
            self.db.run("UPDATE sessions SET seen=? WHERE sid=?", (t, _hash(sid)))
        return {"user_id": row["user_id"], "auth": row["auth"]}

    def close(self, sid) -> None:
        if isinstance(sid, str) and sid:
            self.db.run("DELETE FROM sessions WHERE sid=?", (_hash(sid),))

    def close_all(self, user_id: int) -> int:
        """Sign an account out everywhere. Returns how many sessions ended."""
        n = self.db.one("SELECT COUNT(*) AS n FROM sessions WHERE user_id=?", (user_id,))["n"]
        self.db.run("DELETE FROM sessions WHERE user_id=?", (user_id,))
        return n


# ---------------------------------------------------------------------- daily limits per account
class QuotaExceeded(Exception):
    def __init__(self, kind: str, limit: int, message: str):
        super().__init__(message)
        self.kind, self.limit = kind, limit


class Quotas:
    """What one account may do in 24 hours, whatever its credit balance says: new studies, questions
    to the assistant, revisions and review rounds (each of these starts model work), and test-mode
    credit top-ups. A limit of 0 means no limit. Counting and checking happen under one lock, so
    two requests at once cannot both take the last place."""

    WHAT = {"study": "new studies", "chat": "questions to the assistant", "revision": "revisions and review rounds",
            "checkout": "test top-ups"}

    def __init__(self, db: DB, limits: dict[str, int], max_active: int = 0, exempt=()):
        self.db, self.limits, self.max_active = db, limits, max_active
        self.exempt = {x.lower() for x in exempt}
        self.lock = threading.Lock()

    def used(self, user_id: int, kind: str) -> int:
        return self.db.one("SELECT COUNT(*) AS n FROM quota_events WHERE user_id=? AND kind=? AND ts > ?",
                           (user_id, kind, time.time() - 86400))["n"]

    def unlimited(self, user: dict) -> bool:
        """The owner's own session (signed in with the access code) and the logins named in RH_QUOTA_EXEMPT."""
        return user["login"].lower() in self.exempt or user.get("session_auth") == "dev"

    def room(self, user: dict) -> None:
        """Raise QuotaExceeded when the account already has as many studies at work as one account may."""
        if self.unlimited(user) or self.max_active <= 0:
            return
        marks = ",".join("?" * len(ACTIVE))
        active = self.db.one(f"SELECT COUNT(*) AS n FROM projects WHERE user_id=? AND status IN ({marks})", (user["id"], *ACTIVE))["n"]
        if active >= self.max_active:
            raise QuotaExceeded("active", self.max_active, f"You have {active} studies at work, which is the most one account can have "
                                "running at once. Wait for one to finish, or stop one.")

    def take(self, user: dict, kind: str) -> None:
        """Count one `kind` against the account, or raise QuotaExceeded."""
        if self.unlimited(user):
            return
        limit = int(self.limits.get(kind, 0))
        with self.lock:
            if kind == "study":
                self.room(user)
            if limit > 0 and self.used(user["id"], kind) >= limit:
                raise QuotaExceeded(kind, limit, f"You have reached today's limit of {limit} {self.WHAT.get(kind, kind)}. "
                                    "It frees up again within 24 hours.")
            self.db.run("INSERT INTO quota_events(user_id, kind, ts) VALUES (?,?,?)", (user["id"], kind, time.time()))
            self.db.run("DELETE FROM quota_events WHERE ts < ?", (time.time() - 7 * 86400,))

    def give_back(self, user: dict, kind: str) -> None:
        """Undo the latest `take` (the action it paid for was refused for another reason)."""
        if self.unlimited(user):                   # its take counted nothing
            return
        self.db.run("DELETE FROM quota_events WHERE id=(SELECT MAX(id) FROM quota_events WHERE user_id=? AND kind=?)", (user["id"], kind))


# ---------------------------------------------------------------------- budgets per address, in memory
class Budget:
    """At most `limit` events per `window` seconds for one key. Nothing is stored on disk: the scan
    counter promises to keep no addresses, and this keeps that promise (a salted hash, in memory)."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self.salt, self.hits, self.lock = secrets.token_bytes(16), {}, threading.Lock()

    def allow(self, key: str) -> bool:
        """True, and counted, when `key` still has room in this window."""
        if self.limit <= 0:
            return True
        if ":" in key:                             # IPv6: one budget for the /64 a single customer holds
            key = ":".join(key.split(":")[:4])
        k, t = hashlib.blake2b(key.encode(), key=self.salt, digest_size=8).digest(), time.monotonic()
        with self.lock:
            if len(self.hits) > 20000:
                for old in [x for x, q in self.hits.items() if not q or t - q[-1] > self.window]:
                    del self.hits[old]
            q = self.hits.setdefault(k, deque())
            while q and t - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(t)
        return True


# ---------------------------------------------------------------------- files in folders an agent can write
def inside(root: Path | str | None, f: Path) -> Path | None:
    """`f` when it is a regular file that really lives under `root`, else None. A study's workspace
    is written by model-made code: a link in it that points at one of this server's own files
    (its keys, its database) must never be read out or served."""
    if not root:
        return None
    try:
        real, base = f.resolve(strict=True), Path(root).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not real.is_file() or f.is_symlink() or base not in real.parents:
        return None
    return real


def inside_dir(root: Path | str | None, d: Path) -> bool:
    """True when `d` is a real folder under `root` (not a link to somewhere else)."""
    try:
        real, base = d.resolve(strict=True), Path(root).resolve(strict=True)
    except (OSError, RuntimeError, TypeError):
        return False
    return real.is_dir() and base in real.parents


def lock_down(data_dir: Path) -> None:
    """The server's own files are for its user only: the database (accounts, encrypted tokens, email
    addresses of people who asked for access), its settings, and the run folder."""
    for name, mode in (("platform.db", 0o600), ("platform.db-wal", 0o600), ("platform.db-shm", 0o600), ("platform.env", 0o600),
                       ("secrets.json", 0o600), ("run", 0o700), ("backup", 0o700), ("logs", 0o700),
                       ("agent-auth", 0o700), ("jail", 0o700)):       # the model logins and the jail's id counter (docs/AGENTS_CLOUD.md)
        p = data_dir / name
        try:
            if p.exists() and (p.stat().st_mode & 0o777) != mode:
                os.chmod(p, mode)
        except OSError:
            pass


def protected_paths(data_dir: Path) -> list[str]:
    """Files no study agent, reviewer or re-run has any business reading: the platform's keys and
    database, and this machine's own credentials for other services."""
    home = Path.home()
    own = [data_dir / n for n in ("secrets.json", "platform.db", "platform.db-wal", "platform.db-shm", "platform.env", "run", "backup",
                                      "agent-auth", "jail", "logs")]
    host = [home / n for n in (".ssh", ".config/gh", ".aws", ".netrc", ".git-credentials", ".gnupg")]
    return sorted({os.path.realpath(p) for p in own + host})


__all__ = ["ACTIVE", "Budget", "LOGIN", "QuotaExceeded", "Quotas", "Sessions", "audit", "clean_host", "client_ip", "cross_site", "http_url",
           "inside", "inside_dir", "lock_down", "protected_paths", "safe_next"]
