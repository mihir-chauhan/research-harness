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
    read here: a stranger must not choose which address the limits count against.

    One more case: a request that carries X-Forwarded-For but none of Cloudflare's own headers did not
    come through the tunnel. If the address the server settled on is one of the values typed into that
    header, the caller is a program on this machine choosing its own address; it is counted as this
    machine, one budget for all such callers, whatever the header says."""
    host = request.client.host if request.client else "unknown"
    typed = request.headers.get("x-forwarded-for")
    if typed and not request.headers.get("cf-connecting-ip") and host in {x.strip() for x in typed.split(",")}:
        return "127.0.0.1"
    return host


# ---------------------------------------------------------------------- the access code: how many wrong guesses
CODE_PER_ADDRESS = (8, 900)                        # wrong codes one address may send in 15 minutes
CODE_PER_ADDRESS_DAY = (16, 86400)                 # and in a day: the site-wide day count cannot be filled from one place


def code_key(ip: str) -> str:
    """What counts as one address for the access code: an IPv6 customer's whole /64."""
    if ":" in ip:
        try:
            import ipaddress
            return str(ipaddress.ip_network(ip.split("%")[0] + "/64", strict=False).network_address) + "/64"
        except ValueError:
            return ip
    return ip
CODE_GLOBAL = ((40, 900), (200, 86400))            # and all addresses together: in 15 minutes, and in a day


def code_locked(db: DB, ip: str, t: float | None = None) -> str | None:
    """Why the access code is not being checked right now: "address" (this address used up its guesses),
    "global" (too many wrong codes from everywhere: the door is shut for everyone for a while), or None.
    The second count does not depend on knowing who is asking, so changing address buys no more guesses."""
    t, ip = time.time() if t is None else t, code_key(ip)
    db.run("DELETE FROM login_attempts WHERE ts < ?", (t - max(w for _, w in CODE_GLOBAL),))
    for limit, window in (CODE_PER_ADDRESS, CODE_PER_ADDRESS_DAY):
        if db.one("SELECT COUNT(*) AS n FROM login_attempts WHERE ip=? AND ts > ?", (ip, t - window))["n"] >= limit:
            return "address" if window == CODE_PER_ADDRESS[1] else "address_day"
    for limit, window in CODE_GLOBAL:
        if db.one("SELECT COUNT(*) AS n FROM login_attempts WHERE ts > ?", (t - window,))["n"] >= limit:
            return "global" if window == CODE_GLOBAL[0][1] else "global_day"
    return None


def code_wrong(db: DB, ip: str, t: float | None = None) -> None:
    """Count one wrong access code against the address and against the site."""
    db.run("INSERT INTO login_attempts(ip, ts) VALUES (?,?)", (code_key(ip), time.time() if t is None else t))


# ---------------------------------------------------------------------- text written by a model or a stranger
_NOT_TEXT = re.compile("[%s]" % "".join(f"{chr(a)}-{chr(b)}" for a, b in (     # code point ranges, written as numbers
    (0x00, 0x08), (0x0B, 0x1F), (0x7F, 0x9F), (0xD800, 0xDFFF), (0xFDD0, 0xFDEF), (0xFFFE, 0xFFFF))))


def plain_text(value) -> str:
    """`value` without the characters that are not text: control characters (all of C0 but tab and
    newline, DEL, C1), lone surrogates and Unicode non-characters. What is left is legal in XML 1.0 and
    cannot drive a terminal. Titles, abstracts and names written by a model go through this."""
    return _NOT_TEXT.sub("", str(value or ""))


def plain_deep(obj):
    """`plain_text` on every string of a JSON-like structure (keys included)."""
    if isinstance(obj, str):
        return plain_text(obj)
    if isinstance(obj, dict):
        return {(plain_text(k) if isinstance(k, str) else k): plain_deep(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [plain_deep(v) for v in obj]
    return obj


def user_by_login(db: DB, login: str) -> dict | None:
    """The account with this GitHub login, whatever the case it is written in: "Alice" and "alice" are one
    account, as they are at GitHub. Rows stored before this rule keep working: an exact match wins, then the
    oldest account."""
    return db.one("SELECT * FROM users WHERE login=? COLLATE NOCASE ORDER BY (login=?) DESC, id LIMIT 1", (login or "", login or ""))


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
    site = request.headers.get("sec-fetch-site")
    # "null": what a browser sends for a form posted from a page with Referrer-Policy: no-referrer (the approval page),
    # and from a sandboxed frame. It names no site, so the browser's own Sec-Fetch-Site decides, when there is one.
    if origin is not None and not (origin == "null" and site is not None):
        return None if urlsplit(origin).netloc in own and origin.startswith(("http://", "https://")) else "origin"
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
            "checkout": "test top-ups", "card": "payment pages", "start": "run starts (first runs and restarts)"}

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


class Kept:
    """Answers that are costly to build and the same for every signed-out visitor (the field graph, the
    registry, the feeds), kept in memory for `ttl` seconds. A flood of requests for one of them builds it
    once: the first caller builds, the others wait for that answer instead of each holding a worker for
    the whole computation. Entries end by time only; `ttl` 0 keeps nothing. What is returned is shared:
    callers read it, they do not change it."""

    def __init__(self, ttl: float = 0, size: int = 128):
        self.ttl, self.size = ttl, size
        self.lock, self.items, self.building = threading.Lock(), {}, {}

    def get(self, key, make, ttl: float | None = None):
        ttl = self.ttl if ttl is None else ttl
        if ttl <= 0:
            return make()
        with self.lock:
            hit = self.items.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
            gate = self.building.setdefault(key, threading.Lock())
        with gate:                                 # one builder per key
            with self.lock:
                hit = self.items.get(key)
                if hit and hit[0] > time.monotonic():
                    return hit[1]
            try:
                value = make()
                with self.lock:
                    if len(self.items) >= self.size:   # keys can depend on the request (the Host header): never more than `size`
                        t = time.monotonic()
                        for old in [k for k, (until, _) in self.items.items() if until <= t]:
                            del self.items[old]
                        while len(self.items) >= self.size:
                            del self.items[next(iter(self.items))]
                    self.items[key] = (time.monotonic() + ttl, value)
            finally:
                with self.lock:
                    self.building.pop(key, None)
            return value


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
    try:
        if real.stat().st_nlink > 1:               # a hard link: the same file under a second name, which may be outside `root`
            return None
    except OSError:
        return None
    return real


def write_inside(root: Path | str | None, f: Path, text: str) -> bool:
    """Write one of the platform's own files into an agent-writable folder without following anything
    the agent left at that name: the parent must be a real folder under `root`, the text goes to a new
    file, and the new file takes the name (a link that was there is replaced, never written through).
    False when the place is not inside `root`."""
    f = Path(f)
    if not root or not inside_dir(root, f.parent):
        return False
    tmp = f.with_name(f".{f.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    try:
        with os.fdopen(fd, "w") as out:
            out.write(text)
        os.replace(tmp, f)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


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
                              "integrity_waivers.json", "agent-auth", "jail", "logs")]
    host = [home / n for n in (
        ".ssh", ".config/gh", ".aws", ".netrc", ".git-credentials", ".gnupg",
        # other services' logins on this machine: no agent, reviewer or model CLI reads them
        ".cloudflared", ".docker", ".kube", ".npmrc", ".pypirc", ".azure", ".config/gcloud", ".config/op", ".config/rclone",
        ".vault-token", ".cargo/credentials", ".cargo/credentials.toml", ".gem/credentials", ".wrangler", ".config/.wrangler",
        ".cache/huggingface/token", ".huggingface/token", ".kaggle",
        # what was typed into a shell or a prompt
        ".zsh_history", ".bash_history", ".zsh_sessions", ".bash_sessions", ".python_history", ".node_repl_history", ".psql_history",
        ".mysql_history", ".sqlite_history", ".lesshst", ".local/share/fish/fish_history",
        # browsers (saved passwords, cookies) and the owner's mail, messages, contacts and calendars
        "Library/Application Support/Google", "Library/Application Support/Firefox", "Library/Application Support/Arc",
        "Library/Application Support/BraveSoftware", "Library/Application Support/Microsoft Edge", "Library/Application Support/Chromium",
        "Library/Application Support/Vivaldi", "Library/Application Support/com.operasoftware.Opera", "Library/Safari",
        "Library/Containers/com.apple.Safari", "Library/Cookies", "Library/HTTPStorages", "Library/Messages", "Library/Mail",
        "Library/Containers/com.apple.mail", "Library/Application Support/AddressBook", "Library/Calendars", "Library/Accounts",
        "Library/Group Containers/group.com.apple.notes", "Library/Application Support/1Password",
        "Library/Application Support/com.apple.sharedfilelist", "Library/Mobile Documents")]
    out = PathList(sorted({os.path.realpath(p) for p in own + host}))
    out.data_dir = os.path.realpath(data_dir)       # the sandbox profile is built around the data folder (rhweb/agent/backends.py)
    return out


class PathList(list):
    """`protected_paths`: the list, and the data folder it was made for."""
    data_dir: str | None = None


__all__ = ["ACTIVE", "Budget", "Kept", "LOGIN", "QuotaExceeded","Quotas", "Sessions", "audit", "clean_host", "client_ip", "code_locked", "code_wrong",
           "cross_site", "http_url", "inside", "inside_dir", "lock_down", "plain_deep", "plain_text", "protected_paths", "safe_next",
           "write_inside"]
