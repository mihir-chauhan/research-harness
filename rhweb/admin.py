"""The owner's dashboard: invitations, accounts, every research idea, scans of the printed codes on a
map, payments, failed runs. A separate application that answers only on its own host name
(RH_ADMIN_HOST); the public site has no route, link or word for it.

Getting in takes a long password, of which the server holds only a scrypt hash (RH_ADMIN_PASS_HASH),
and, when RH_ADMIN_TOTP_SECRET is set, the six digits of an authenticator app as well. Wrong tries
are counted in the database and slow each address down, sessions are short and live on the server,
every form carries a token of its session, and every sign-in (and every refusal) is written to a
log the dashboard shows. docs/ADMIN.md has the whole account."""
from __future__ import annotations

import base64
import calendar
import csv
import hashlib
import hmac
import io
import json
import logging
import secrets
import struct
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import flyers, invitejob, invites, modelstatus, security, track
from .config import Settings
from .db import DB

HERE = Path(__file__).resolve().parent
log = logging.getLogger("rhweb.admin")

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1       # 32 MB and about a tenth of a second per try
WORDS = "abcdefghjkmnpqrstuvwxyz23456789"          # what a generated passphrase is drawn from: 31 symbols
IDLE_S = 30 * 60                                   # a session nobody used for half an hour is over
MAX_S = 8 * 3600                                   # and none lasts longer than a working day
FREE_TRIES = 3                                     # wrong sign-ins an address gets before it has to wait
WAIT_S, WAIT_MOST_S = 30, 3600                     # then 30 s, 1 min, 2 min ... up to an hour between tries
PHOTO_BODY = 12 * 1024 * 1024                      # one flyer photo (the page sends a smaller copy, about half a megabyte)
NEXT = ("/log",)                                   # pages a sign-in may go on to, besides the overview
SECOND_STEP = (5, 3600)                            # right passphrase, wrong code: this many an hour from anywhere, then the door is shut
SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_sessions (        -- the cookie holds the id, the table its hash
  sid TEXT PRIMARY KEY, csrf TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL, visitor TEXT, ua TEXT
);
CREATE TABLE IF NOT EXISTS admin_attempts (ts REAL NOT NULL, visitor TEXT NOT NULL, kind TEXT NOT NULL);   -- kind: fail | second
CREATE TABLE IF NOT EXISTS admin_codes (counter INTEGER PRIMARY KEY);        -- authenticator codes already used: each works once
CREATE TABLE IF NOT EXISTS admin_audit (           -- sign-ins, refusals and what was done from the dashboard
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL, event TEXT NOT NULL, visitor TEXT, place TEXT, ua TEXT, detail TEXT
);
"""


# ---------------------------------------------------------------------- the two secrets
def new_passphrase(groups: int = 5, size: int = 6) -> str:
    """Symbols from the system's random source in groups: five bits each, so five groups of six are about
    148 bits and the four groups of five that `rhweb admin-setup` makes about 99."""
    return "-".join("".join(secrets.choice(WORDS) for _ in range(size)) for _ in range(groups))


def hash_passphrase(passphrase: str, n: int = SCRYPT_N) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(passphrase.encode(), salt=salt, n=n, r=SCRYPT_R, p=SCRYPT_P, dklen=32, maxmem=256 * 1024 * 1024)
    return f"scrypt${n}${SCRYPT_R}${SCRYPT_P}${base64.b64encode(salt).decode()}${base64.b64encode(key).decode()}"


def verify_passphrase(stored: str, typed: str) -> bool:
    """Constant-time comparison of the scrypt of what was typed with the stored one. A stored value that
    cannot be read is never matched, and costs the same work."""
    try:
        kind, n, r, p, salt, key = stored.split("$")
        n, r, p, salt, key = int(n), int(r), int(p), base64.b64decode(salt), base64.b64decode(key)
        if kind != "scrypt" or not (2 ** 14 <= n <= 2 ** 20) or r > 16 or p > 4 or len(key) < 16:
            raise ValueError
        good = True
    except (ValueError, TypeError):
        n, r, p, salt, key, good = SCRYPT_N, SCRYPT_R, SCRYPT_P, b"0" * 16, b"0" * 32, False
    got = hashlib.scrypt(str(typed)[:400].encode(), salt=salt, n=n, r=r, p=p, dklen=len(key), maxmem=256 * 1024 * 1024)
    return hmac.compare_digest(got, key) and good


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def totp(secret: str, counter: int) -> str:
    """RFC 6238 with the defaults every authenticator app uses: SHA-1, six digits, 30 seconds."""
    mac = hmac.new(base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True), struct.pack(">Q", counter), hashlib.sha1).digest()
    at = mac[-1] & 0x0F
    return f"{(struct.unpack('>I', mac[at:at + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def match_totp(secret: str, code: str, t: float | None = None) -> int | None:
    """The 30-second step `code` belongs to (this one, the one before or the one after), else None. Every
    candidate is compared, whatever the answer, so the time taken says nothing."""
    code = "".join(ch for ch in str(code) if ch.isdigit())[:6]
    now_step, hit = int((time.time() if t is None else t) // 30), None
    try:
        for step in (now_step - 1, now_step, now_step + 1):
            if hmac.compare_digest(totp(secret, step).encode(), code.ljust(6, "x").encode()) and hit is None:
                hit = step
    except (ValueError, TypeError):                # a secret that is not base32: nothing matches
        return None
    return hit


def otpauth_uri(secret: str, account: str, issuer: str) -> str:
    from urllib.parse import quote
    return f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"


def configured(s: Settings) -> bool:
    """The dashboard exists with a host name and a passphrase hash. An authenticator secret is a second step
    on top; one that is set but too short to be one switches the dashboard off, not the second step."""
    return bool(s.admin_host and s.admin_pass_hash.startswith("scrypt$") and (not s.admin_totp_secret or len(s.admin_totp_secret) >= 16))


class HostSplit:
    """Sends a request for the dashboard's host name to the dashboard and every other request to the site."""

    def __init__(self, app, host: str, other):
        self.app, self.host, self.other = app, host.lower(), other

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            name = dict(scope["headers"]).get(b"host", b"").decode("latin-1").strip().lower().rstrip(".")
            for port in (":443", ":80"):
                name = name[:-len(port)] if name.endswith(port) else name
            if name == self.host:
                return await self.other(scope, receive, send)
        await self.app(scope, receive, send)


class Forward:
    """What the short host name of the printed codes answers: /q/<code> goes to the same path on the site,
    /campus (and anything under it: the old address of the page that logs where flyers hang) to that page on
    the dashboard, anything else to the site's start page. Nothing is counted or stored here."""

    def __init__(self, site: str, campus: str = ""):
        self.site, self.campus = site.rstrip("/"), campus

    async def __call__(self, scope, receive, send):
        from .track import CODE
        path = scope.get("path", "")
        code = path[3:] if path.startswith("/q/") else ""
        target = f"{self.site}/q/{code}" if CODE.fullmatch(code) else self.site + "/"
        if self.campus and (path == "/campus" or path.startswith("/campus/")):
            target = self.campus
        await send({"type": "http.response.start", "status": 302,
                    "headers": [(b"location", target.encode()), (b"cache-control", b"no-store"), (b"referrer-policy", b"no-referrer"),
                                (b"x-robots-tag", b"noindex"), (b"content-length", b"0")]})
        await send({"type": "http.response.body", "body": b""})


# ---------------------------------------------------------------------- days and ranges
def zone(name: str):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:                              # no time zone data on this host: UTC days
        return timezone.utc


def iso_epoch(text) -> float | None:
    """Seconds for the site's own time stamps ("2026-10-12T20:33:09Z"), or for a number stored as one."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    try:
        return float(calendar.timegm(time.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return None


def epoch_iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Range:
    """The days the dashboard is showing, in the owner's time zone: one day, or first to last. `quick` is
    today | 7d | 30d | all, and is dropped as soon as a date is given by hand."""

    QUICK = (("today", "Today"), ("7d", "7 days"), ("30d", "30 days"), ("all", "All time"))
    MOST_DAYS = 800

    def __init__(self, tz, start: str = "", end: str = "", quick: str = "", earliest: float | None = None, today: date | None = None):
        self.tz = tz
        self.today = today or datetime.now(tz).date()
        a, b = self._day(start), self._day(end)
        if a or b:
            a, b = a or b, b or a
            self.quick = ""
        else:
            self.quick = quick if quick in dict(self.QUICK) else "7d"
            b = self.today
            if self.quick == "today":
                a = b
            elif self.quick == "all":
                a = datetime.fromtimestamp(earliest, tz).date() if earliest else b
            else:
                a = b - timedelta(days=int(self.quick[:-1]) - 1)
        if a > b:
            a, b = b, a
        b = min(b, self.today + timedelta(days=1))
        a = max(min(a, b), b - timedelta(days=self.MOST_DAYS - 1))
        self.first, self.last = a, b
        self.days = [a + timedelta(days=i) for i in range((b - a).days + 1)]
        self.t0 = datetime(a.year, a.month, a.day, tzinfo=tz).timestamp()
        nxt = b + timedelta(days=1)
        self.t1 = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz).timestamp()
        self.iso0, self.iso1 = epoch_iso(self.t0), epoch_iso(self.t1)

    @staticmethod
    def _day(text: str) -> date | None:
        try:
            return date.fromisoformat(str(text)[:10]) if text else None
        except ValueError:
            return None

    @property
    def single(self) -> bool:
        return self.first == self.last

    @property
    def label(self) -> str:
        fmt = lambda d: f"{d.strftime('%b')} {d.day}, {d.year}"      # noqa: E731
        return fmt(self.first) if self.single else f"{fmt(self.first)} to {fmt(self.last)}"

    @property
    def query(self) -> str:
        return f"r={self.quick}" if self.quick else f"from={self.first.isoformat()}&to={self.last.isoformat()}"

    def shifted(self, days: int) -> str:
        """The query of the same span moved by `days` (previous day, next day)."""
        a, b = self.first + timedelta(days=days), self.last + timedelta(days=days)
        return f"from={a.isoformat()}&to={b.isoformat()}"

    def before(self) -> "Range":
        """The span of the same length that ended the day before this one starts."""
        n = len(self.days)
        return Range(self.tz, (self.first - timedelta(days=n)).isoformat(), (self.first - timedelta(days=1)).isoformat(), today=self.today)

    def day_of(self, t: float) -> date:
        return datetime.fromtimestamp(t, self.tz).date()

    def per_day(self, stamps) -> list[int]:
        """How many of `stamps` (seconds) fall on each day of the range."""
        idx = {d: i for i, d in enumerate(self.days)}
        out = [0] * len(self.days)
        for t in stamps:
            i = idx.get(self.day_of(t)) if t is not None else None
            if i is not None:
                out[i] += 1
        return out


def csv_cell(value) -> str:
    """A cell that a spreadsheet shows and does not run: text starting with = + - @ gets an apostrophe."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):      # a number is a number, also a negative one
        return str(value)
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def csv_response(name: str, header: list[str], rows) -> Response:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(header)
    for r in rows:
        w.writerow([csv_cell(v) for v in r])
    return Response("﻿" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---------------------------------------------------------------------- what the pages show
class Data:
    """Read-only questions to the site's database. Tables that belong to work not merged yet (card payments)
    are asked for only when they exist."""

    MOST_SCANS = 50_000                            # scans one page of the dashboard reads at most

    def __init__(self, db: DB, tz):
        self.db, self.tz = db, tz

    def has(self, table: str) -> bool:
        return self.db.one("SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name=?", (table,)) is not None

    def earliest(self) -> float | None:
        marks = [iso_epoch((self.db.one(q) or {}).get("t")) for q in (
            "SELECT MIN(created) AS t FROM users", "SELECT MIN(created) AS t FROM projects", "SELECT MIN(ts) AS t FROM access_requests",
            "SELECT MIN(ts) AS t FROM qr_scans")]
        marks = [m for m in marks if m]
        return min(marks) if marks else None

    def _stamps(self, sql: str, args: tuple) -> list[float]:
        return [t for t in (iso_epoch(r["t"]) for r in self.db.all(sql, args)) if t is not None]

    def counts(self, rng: Range) -> dict:
        """The headline numbers of a range."""
        one = lambda sql, args: (self.db.one(sql, args) or {"n": 0})["n"] or 0      # noqa: E731
        days = (rng.first.isoformat(), rng.last.isoformat())
        return {
            "requests": one("SELECT COUNT(*) AS n FROM access_requests WHERE ts>=? AND ts<? AND email NOT LIKE 'handout-%@codes.invalid'", (rng.t0, rng.t1)),
            "invites": one("SELECT COUNT(*) AS n FROM access_requests WHERE invited_ts>=? AND invited_ts<?", (rng.t0, rng.t1)),
            "redeemed": one("SELECT COUNT(*) AS n FROM invited_users WHERE ts>=? AND ts<?", (rng.t0, rng.t1)),
            "signups": one("SELECT COUNT(*) AS n FROM users WHERE created>=? AND created<?", (rng.iso0, rng.iso1)),
            "active": one("SELECT COUNT(DISTINCT user_id) AS n FROM activity WHERE day>=? AND day<=?", days),
            "studies": one("SELECT COUNT(*) AS n FROM projects WHERE created>=? AND created<?", (rng.iso0, rng.iso1)),
            "papers": one("SELECT COUNT(*) AS n FROM papers WHERE published_at>=? AND published_at<?", (rng.iso0, rng.iso1)),
            "scans": one("SELECT COUNT(*) AS n FROM qr_scans WHERE ts>=? AND ts<? AND bot=0", (rng.t0, rng.t1)),
            "failed": one("SELECT COUNT(*) AS n FROM projects WHERE status='failed' AND updated>=? AND updated<?", (rng.iso0, rng.iso1)),
        }

    def series(self, rng: Range) -> dict:
        labels = [d.isoformat() for d in rng.days]
        active = {r["day"]: r["n"] for r in self.db.all("SELECT day, COUNT(DISTINCT user_id) AS n FROM activity WHERE day>=? AND day<=? GROUP BY day",
                                                        (labels[0], labels[-1]))}
        return {"days": labels,
                "requests": rng.per_day(self._stamps("SELECT ts AS t FROM access_requests WHERE ts>=? AND ts<? AND email NOT LIKE 'handout-%@codes.invalid'", (rng.t0, rng.t1))),
                "invites": rng.per_day(self._stamps("SELECT invited_ts AS t FROM access_requests WHERE invited_ts>=? AND invited_ts<?", (rng.t0, rng.t1))),
                "redeemed": rng.per_day(self._stamps("SELECT ts AS t FROM invited_users WHERE ts>=? AND ts<?", (rng.t0, rng.t1))),
                "signups": rng.per_day(self._stamps("SELECT created AS t FROM users WHERE created>=? AND created<?", (rng.iso0, rng.iso1))),
                "active": [active.get(d, 0) for d in labels],
                "studies": rng.per_day(self._stamps("SELECT created AS t FROM projects WHERE created>=? AND created<?", (rng.iso0, rng.iso1))),
                "scans": rng.per_day(self._stamps("SELECT ts AS t FROM qr_scans WHERE ts>=? AND ts<? AND bot=0", (rng.t0, rng.t1)))}

    def live(self) -> dict:
        t = time.time()
        by = {r["status"]: r["n"] for r in self.db.all("SELECT status, COUNT(*) AS n FROM projects GROUP BY status")}
        events = self.db.all("SELECT e.ts, e.kind, e.phase, e.message, p.id AS pid, COALESCE(p.title, substr(p.seed, 1, 80)) AS study, u.login "
                             "FROM events e JOIN projects p ON p.id=e.project_id JOIN users u ON u.id=p.user_id ORDER BY e.id DESC LIMIT 25")
        people = self.db.all("SELECT u.login, a.last FROM activity a JOIN users u ON u.id=a.user_id WHERE a.last>? GROUP BY u.id ORDER BY a.last DESC LIMIT 20", (t - 300,))
        return {"at": epoch_iso(t),
                "active_now": len(people), "active_users": [{"login": p["login"], "ago": int(t - p["last"])} for p in people],
                "signed_in": (self.db.one("SELECT COUNT(DISTINCT user_id) AS n FROM sessions WHERE seen>?", (t - 1800,)) or {"n": 0})["n"],
                "running": by.get("running", 0), "queued": by.get("queued", 0),
                "preparing": by.get("clarifying", 0) + by.get("briefing", 0),
                "waiting": by.get("awaiting_answers", 0) + by.get("awaiting_approval", 0),
                "reviewing": (self.db.one("SELECT COUNT(*) AS n FROM papers WHERE status IN ('submitted','revising')") or {"n": 0})["n"],
                "pending_requests": (self.db.one("SELECT COUNT(*) AS n FROM access_requests WHERE COALESCE(status,'pending')='pending'") or {"n": 0})["n"],
                "events": [{"ts": e["ts"], "kind": e["kind"], "phase": e["phase"] or "", "message": (e["message"] or "")[:240], "study": e["study"] or "",
                            "login": e["login"]} for e in events],
                "scans": self.db.all("SELECT ts, code, city, region, country, device FROM qr_scans WHERE bot=0 ORDER BY id DESC LIMIT 6"),
                "requests": [{"ts": r["ts"], "email": r["email"]} for r in
                             self.db.all("SELECT ts, email FROM access_requests WHERE email NOT LIKE 'handout-%@codes.invalid' ORDER BY ts DESC LIMIT 6")]}

    def invitations(self, rng: Range) -> dict:
        t = time.time()
        rows = self.db.all("SELECT id, email, idea, login, ts, status, invited_ts, redeemed_ts, source FROM access_requests ORDER BY ts DESC LIMIT 5000")
        # how each address was invited: its last invitation mail (or code shown) that went out
        how = {r["email"]: r["how"] for r in self.db.all("SELECT email, how FROM invite_log WHERE ok=1 ORDER BY id")}
        for r in rows:
            r["handout"] = r["email"].endswith("@codes.invalid")
            r["how"] = how.get(r["email"], "")
            r["busy"] = r["status"] == "sending" and (r["invited_ts"] or 0) > t - invites.SENDING_S      # another send has it right now
            st = r["status"] or "pending"
            r["state"] = "expired" if st == "invited" and (r["invited_ts"] or 0) < t - invites.INVITE_DAYS * 86400 else st
        asked = [r for r in rows if rng.t0 <= r["ts"] < rng.t1 and not r["handout"]]
        sent = [r for r in rows if r["invited_ts"] and rng.t0 <= r["invited_ts"] < rng.t1]
        approved = [r for r in asked if (r["status"] or "pending") in ("invited", "redeemed")]
        used = [r for r in sent if r["status"] == "redeemed"]
        ser = self.series(rng)
        return {"pending": sorted((r for r in rows if r["state"] in ("pending", "sending") and not r["handout"]), key=lambda r: r["ts"]),
                "recent": [r for r in rows if r["state"] not in ("pending", "sending")][:200],
                "asked": len(asked), "sent": len(sent), "approved": len(approved), "used": len(used),
                "approval_rate": round(100 * len(approved) / len(asked)) if asked else None,
                "use_rate": round(100 * len(used) / len(sent)) if sent else None,
                "table": [{"day": d, "requests": a, "invites": b, "redeemed": c}
                          for d, a, b, c in zip(ser["days"], ser["requests"], ser["invites"], ser["redeemed"])][::-1],
                "chart": {"days": ser["days"], "series": [{"name": "Requests", "values": ser["requests"]}, {"name": "Invitations sent", "values": ser["invites"]},
                                                          {"name": "Codes used", "values": ser["redeemed"]}]}}

    def users(self, rng: Range) -> dict:
        ser = self.series(rng)
        rows = self.db.all(
            "SELECT u.id, u.login, u.name, u.auth, u.created, u.source, (SELECT COUNT(*) FROM projects p WHERE p.user_id=u.id) AS studies, "
            "(SELECT COUNT(*) FROM papers p WHERE p.user_id=u.id) AS papers, (SELECT COALESCE(SUM(delta),0) FROM ledger l WHERE l.user_id=u.id) AS balance, "
            "(SELECT COALESCE(SUM(charged_credits),0) FROM projects p WHERE p.user_id=u.id) AS spent, (SELECT MAX(last) FROM activity a WHERE a.user_id=u.id) AS last, "
            "(SELECT COUNT(*) FROM activity a WHERE a.user_id=u.id AND a.day>=? AND a.day<=?) AS days_active, "
            "EXISTS(SELECT 1 FROM invited_users i WHERE i.login=lower(u.login)) AS invited FROM users u ORDER BY u.created DESC LIMIT 5000",
            (rng.first.isoformat(), rng.last.isoformat()))
        for r in rows:
            r["new"] = rng.iso0 <= (r["created"] or "") < rng.iso1
        return {"chart_signups": {"days": ser["days"], "series": [{"name": "Signups", "values": ser["signups"]}]},
                "chart_active": {"days": ser["days"], "series": [{"name": "Active accounts", "values": ser["active"]}]},
                "in_range": [r for r in rows if r["new"] or r["days_active"]], "everyone": rows, "total": len(rows),
                "top": sorted((r for r in rows if r["studies"]), key=lambda r: (-r["studies"], -r["spent"]))[:15],
                "table": [{"day": d, "signups": a, "active": b} for d, a, b in zip(ser["days"], ser["signups"], ser["active"])][::-1]}

    def research(self, rng: Range, q: str = "", status: str = "", kind: str = "", limit: int | None = 400) -> dict:
        """Every idea anyone typed, newest first: studies (signed-in people), ideas from visitors who were not
        signed in, and the ideas written into a request for an invitation."""
        like = f"%{q.lower()}%"
        out = []
        if kind in ("", "study"):
            sql = ("SELECT p.id, p.created, p.seed, p.title, p.status, p.phase, p.error, p.paper_id, p.field, p.charged_credits, u.login, "
                   "pa.status AS paper_status, pa.score AS paper_score, pa.round AS paper_round FROM projects p JOIN users u ON u.id=p.user_id "
                   "LEFT JOIN papers pa ON pa.id=p.paper_id WHERE p.created>=? AND p.created<?")
            args: list = [rng.iso0, rng.iso1]
            if q:
                sql, args = sql + " AND (lower(p.seed) LIKE ? OR lower(COALESCE(p.title,'')) LIKE ? OR lower(u.login) LIKE ?)", args + [like] * 3
            if status:
                sql, args = sql + " AND p.status=?", args + [status]
            for r in self.db.all(sql + " ORDER BY p.created DESC", tuple(args)):
                out.append({"kind": "study", "t": iso_epoch(r["created"]) or 0, "who": r["login"], "text": r["seed"], "title": r["title"] or "",
                            "status": r["status"], "phase": r["phase"] or "", "paper_id": r["paper_id"] or "", "paper_status": r["paper_status"] or "",
                            "score": r["paper_score"], "error": (r["error"] or "")[:400], "id": r["id"], "field": r["field"] or "",
                            "credits": r["charged_credits"] or 0})
        if kind in ("", "visitor") and not status:
            sql, args = "SELECT ts, seed, visitor, source FROM prompt_log WHERE ts>=? AND ts<?", [rng.t0, rng.t1]
            if q:
                sql, args = sql + " AND lower(seed) LIKE ?", args + [like]
            for r in self.db.all(sql + " ORDER BY ts DESC", tuple(args)):
                out.append({"kind": "visitor", "t": r["ts"], "who": f"visitor {r['visitor'][:6]}" + (f" (QR {r['source']})" if r["source"] else ""),
                            "text": r["seed"], "title": "", "status": "not signed in", "phase": "", "paper_id": "", "paper_status": "", "score": None,
                            "error": "", "id": "", "field": "", "credits": 0})
        if kind in ("", "request") and not status:
            sql, args = "SELECT ts, email, idea FROM access_requests WHERE ts>=? AND ts<? AND COALESCE(idea,'')<>'' AND email NOT LIKE 'handout-%@codes.invalid'", [rng.t0, rng.t1]
            if q:
                sql, args = sql + " AND (lower(idea) LIKE ? OR lower(email) LIKE ?)", args + [like, like]
            for r in self.db.all(sql + " ORDER BY ts DESC", tuple(args)):
                out.append({"kind": "request", "t": r["ts"], "who": r["email"], "text": r["idea"], "title": "", "status": "invitation request", "phase": "",
                            "paper_id": "", "paper_status": "", "score": None, "error": "", "id": "", "field": "", "credits": 0})
        out.sort(key=lambda r: -r["t"])
        statuses = [r["status"] for r in self.db.all("SELECT DISTINCT status FROM projects ORDER BY status")]
        return {"rows": out if limit is None else out[:limit], "total": len(out), "statuses": statuses,
                "by_kind": {k: sum(1 for r in out if r["kind"] == k) for k in ("study", "visitor", "request")}}

    def scans(self, rng: Range, code: str = "", bots: bool = False, limit: int | None = 300) -> dict:
        sql, args = "SELECT id, ts, code, visitor, country, region, city, lat, lon, ua, device, bot FROM qr_scans WHERE ts>=? AND ts<?", [rng.t0, rng.t1]
        if code:
            sql, args = sql + " AND code=?", args + [code]
        if not bots:
            sql += " AND bot=0"
        rows = self.db.all(sql + f" ORDER BY ts DESC LIMIT {self.MOST_SCANS}", tuple(args))      # the newest; a longer range is read from the CSV of a shorter one
        points, places, codes, devices = {}, {}, {}, {}
        for r in rows:
            where = ", ".join(x for x in (r["city"], r["region"], r["country"]) if x) or "Unknown place"
            r["place"] = where
            places[where] = places.get(where, 0) + 1
            c = codes.setdefault(r["code"], {"code": r["code"], "scans": 0, "people": set(), "last": 0})
            c["scans"], c["last"] = c["scans"] + 1, max(c["last"], r["ts"])
            c["people"].add(r["visitor"])
            devices[r["device"] or "unknown"] = devices.get(r["device"] or "unknown", 0) + 1
            if r["lat"] is not None and r["lon"] is not None:
                p = points.setdefault((r["lat"], r["lon"]), {"lat": r["lat"], "lon": r["lon"], "n": 0, "place": where, "codes": set()})
                p["n"] += 1
                p["codes"].add(r["code"])
        for c in codes.values():
            c["people"] = len(c["people"])
        return {"rows": rows if limit is None else rows[:limit], "total": len(rows), "people": len({r["visitor"] for r in rows}),
                "located": sum(p["n"] for p in points.values()),
                "points": [{**p, "codes": sorted(p["codes"])[:12]} for p in sorted(points.values(), key=lambda p: -p["n"])][:2000],
                "places": sorted(places.items(), key=lambda kv: -kv[1])[:25], "codes": sorted(codes.values(), key=lambda c: -c["scans"])[:300],
                "devices": sorted(devices.items(), key=lambda kv: -kv[1]),
                "chart": {"days": [d.isoformat() for d in rng.days], "series": [{"name": "Scans", "values": rng.per_day([r["ts"] for r in rows])}]},
                "table": [{"day": d.isoformat(), "scans": n} for d, n in zip(rng.days, rng.per_day([r["ts"] for r in rows]))][::-1],
                "all_codes": [r["code"] for r in self.db.all("SELECT code FROM qr_scans GROUP BY code ORDER BY COUNT(*) DESC LIMIT 400")]}

    def placements(self, rng: Range, code: str = "") -> dict:
        """Every code that was made or scanned: where it hangs, its scans in the range and ever, the different
        phones, and what came of them (accounts, invitation requests and ideas that arrived through it)."""
        codes = {r["code"]: {**r, "registered": True} for r in self.db.all("SELECT * FROM qr_codes" + (" WHERE code=?" if code else ""), (code,) if code else ())}
        blank = {"campaign": "", "created": None, "place": "", "notes": "", "lat": None, "lon": None, "placed_ts": None, "style": "", "registered": False}
        only = (" AND code=?", (code,)) if code else ("", ())

        def fill(sql: str, args: tuple, *names: str) -> None:
            for r in self.db.all(sql, args):
                if r["code"]:
                    row = codes.setdefault(r["code"], {"code": r["code"], **blank})
                    for n in names:
                        row[n] = r[n] or 0

        fill("SELECT code, COUNT(*) AS scans, COUNT(DISTINCT visitor) AS phones FROM qr_scans WHERE bot=0 AND ts>=? AND ts<?" + only[0] + " GROUP BY code",
             (rng.t0, rng.t1) + only[1], "scans", "phones")
        fill("SELECT code, COUNT(*) AS scans_all, COUNT(DISTINCT visitor) AS phones_all, MAX(ts) AS last FROM qr_scans WHERE bot=0" + only[0] + " GROUP BY code",
             only[1], "scans_all", "phones_all", "last")
        fill("SELECT source AS code, COUNT(*) AS signups FROM users WHERE source IS NOT NULL" + only[0].replace("code", "source") + " GROUP BY source", only[1], "signups")
        fill("SELECT source AS code, COUNT(*) AS requests FROM access_requests WHERE source IS NOT NULL" + only[0].replace("code", "source") + " GROUP BY source",
             only[1], "requests")
        fill("SELECT source AS code, COUNT(*) AS ideas FROM prompt_log WHERE source IS NOT NULL" + only[0].replace("code", "source") + " GROUP BY source", only[1], "ideas")
        rows = list(codes.values())
        for r in rows:
            for n in ("scans", "phones", "scans_all", "phones_all", "last", "signups", "requests", "ideas"):
                r.setdefault(n, 0)
            r["placed"] = bool(r["placed_ts"])
            r["rate"] = round(100 * r["signups"] / r["phones_all"]) if r["phones_all"] else None
        rows.sort(key=lambda r: (-r["scans"], -r["scans_all"], not r["placed"], r["code"]))
        places, styles = {}, {}
        for r in rows:
            if r["place"]:
                p = places.setdefault(r["place"], {"place": r["place"], "codes": 0, "scans": 0, "scans_all": 0, "signups": 0})
                p["codes"], p["scans"], p["scans_all"], p["signups"] = p["codes"] + 1, p["scans"] + r["scans"], p["scans_all"] + r["scans_all"], p["signups"] + r["signups"]
            if r["style"]:                             # which poster draws the scans: the same sums per poster style
                p = styles.setdefault(r["style"], {"style": r["style"], "codes": 0, "placed": 0, "scans": 0, "scans_all": 0, "signups": 0, "requests": 0})
                for n, more in (("codes", 1), ("placed", int(r["placed"])), ("scans", r["scans"]), ("scans_all", r["scans_all"]), ("signups", r["signups"]),
                                ("requests", r["requests"])):
                    p[n] += more
        return {"rows": rows, "registered": sum(1 for r in rows if r["registered"]), "placed": sum(1 for r in rows if r["placed"]),
                "scans": sum(r["scans"] for r in rows), "scans_all": sum(r["scans_all"] for r in rows), "signups": sum(r["signups"] for r in rows),
                "requests": sum(r["requests"] for r in rows), "scanned": sum(1 for r in rows if r["scans_all"]),
                "busy": [r for r in rows if r["scans_all"] or r["placed"] or r["signups"] or r["requests"]],
                "places": sorted(places.values(), key=lambda p: (-p["scans"], -p["scans_all"], p["place"])),
                "styles": sorted(styles.values(), key=lambda p: (-p["scans"], -p["scans_all"], p["style"])),
                "campaigns": sorted({r["campaign"] for r in rows if r["campaign"]})}

    def placement(self, rng: Range, code: str) -> dict | None:
        """One code: its row, its scans per day in the range, its latest scans and who came through it."""
        d = self.placements(rng, code)
        if not d["rows"]:
            return None
        stamps = [r["ts"] for r in self.db.all("SELECT ts FROM qr_scans WHERE code=? AND bot=0 AND ts>=? AND ts<?", (code, rng.t0, rng.t1))]
        scans = self.db.all("SELECT ts, visitor, city, region, country, device, bot FROM qr_scans WHERE code=? ORDER BY id DESC LIMIT 100", (code,))
        for r in scans:
            r["place"] = ", ".join(x for x in (r["city"], r["region"], r["country"]) if x)
        per_day = rng.per_day(stamps)
        return {"row": d["rows"][0], "scans": scans,
                "chart": {"days": [x.isoformat() for x in rng.days], "series": [{"name": "Scans", "values": per_day}]},
                "table": [{"day": x.isoformat(), "scans": n} for x, n in zip(rng.days, per_day) if n][::-1],
                "accounts": self.db.all("SELECT login, created FROM users WHERE source=? ORDER BY created DESC LIMIT 100", (code,)),
                "asked": self.db.all("SELECT email, ts, status FROM access_requests WHERE source=? ORDER BY ts DESC LIMIT 100", (code,))}

    def revenue(self, rng: Range) -> dict:
        kinds = self.db.all("SELECT kind, COUNT(*) AS n, SUM(delta) AS credits FROM ledger WHERE ts>=? AND ts<? GROUP BY kind ORDER BY kind", (rng.iso0, rng.iso1))
        out = {"kinds": kinds, "payments": None,
               "balances": self.db.all("SELECT u.login, SUM(l.delta) AS balance FROM ledger l JOIN users u ON u.id=l.user_id GROUP BY u.id HAVING balance<>0 "
                                       "ORDER BY balance DESC LIMIT 15"),
               "spenders": self.db.all("SELECT u.login, -SUM(l.delta) AS spent FROM ledger l JOIN users u ON u.id=l.user_id WHERE l.kind='charge' AND l.ts>=? AND l.ts<? "
                                       "GROUP BY u.id ORDER BY spent DESC LIMIT 15", (rng.iso0, rng.iso1))}
        if self.has("payments"):
            pay = self.db.all("SELECT p.id, p.created, p.pack, p.credits, p.amount, p.status, p.livemode, p.receipt_url, u.login FROM payments p "
                              "JOIN users u ON u.id=p.user_id WHERE p.created>=? AND p.created<? ORDER BY p.created DESC", (rng.iso0, rng.iso1))
            paid = [p for p in pay if p["status"] == "paid"]
            out["payments"] = {"rows": pay[:300], "count": len(paid), "cents": sum(p["amount"] or 0 for p in paid),
                               "live_cents": sum(p["amount"] or 0 for p in paid if p["livemode"]),
                               "test_cents": sum(p["amount"] or 0 for p in paid if not p["livemode"]),
                               "refunded": sum(1 for p in pay if p["status"] in ("refunded", "disputed", "dispute_lost")),
                               "failed": sum(1 for p in pay if p["status"] in ("failed", "expired")),
                               "chart": {"days": [d.isoformat() for d in rng.days], "unit": "$", "series": [{"name": "Paid (USD)", "values": [
                                   round(v / 100, 2) for v in self._sum_per_day(rng, [(iso_epoch(p["created"]), p["amount"] or 0) for p in paid])]}]}}
        return out

    @staticmethod
    def _sum_per_day(rng: Range, pairs) -> list[float]:
        idx = {d: i for i, d in enumerate(rng.days)}
        out = [0.0] * len(rng.days)
        for t, v in pairs:
            i = idx.get(rng.day_of(t)) if t else None
            if i is not None:
                out[i] += v
        return out

    def errors(self, rng: Range) -> dict:
        failed = self.db.all("SELECT p.id, p.updated, p.status, p.phase, p.error, COALESCE(p.title, substr(p.seed,1,120)) AS study, p.attempts, u.login FROM projects p "
                             "JOIN users u ON u.id=p.user_id WHERE p.status IN ('failed','cancelled') AND p.updated>=? AND p.updated<? ORDER BY p.updated DESC LIMIT 300",
                             (rng.iso0, rng.iso1))
        events = self.db.all("SELECT e.ts, e.phase, e.message, p.id AS pid, COALESCE(p.title, substr(p.seed,1,80)) AS study, u.login FROM events e "
                             "JOIN projects p ON p.id=e.project_id JOIN users u ON u.id=p.user_id WHERE e.kind='error' AND e.ts>=? AND e.ts<? ORDER BY e.id DESC LIMIT 300",
                             (rng.iso0, rng.iso1))
        stamps = [iso_epoch(f["updated"]) for f in failed if f["status"] == "failed"]
        return {"failed": failed, "events": events, "n_failed": len(stamps),
                "chart": {"days": [d.isoformat() for d in rng.days], "series": [{"name": "Failed runs", "values": rng.per_day(stamps)}]}}


# ---------------------------------------------------------------------- the application
def create_admin(s: Settings, db: DB, mailer=None, secure: bool = True) -> FastAPI:
    with db.conn() as c:
        c.executescript(SCHEMA)
    flyers.setup(db)
    tz = zone(s.admin_tz)
    flyers.TZ = tz
    data = Data(db, tz)
    app = FastAPI(title="admin", docs_url=None, redoc_url=None, openapi_url=None)
    tpl = Jinja2Templates(directory=str(HERE / "admin_templates"))
    key = hashlib.sha256(("admin visitor " + s.token_key).encode()).digest()
    cookie = "__Host-stemma_admin" if secure else "stemma_admin"
    pre_cookie = "__Host-stemma_admin_form" if secure else "stemma_admin_form"
    own = f"{'https' if secure else 'http'}://{s.admin_host}"
    pages = security.Budget(240, 60)               # requests one address may make in a minute
    doors = security.Budget(40, 60)                # sign-in tries a minute from everywhere: scrypt is work, and this bounds it
    work = threading.Semaphore(2)                  # passphrase checks at once
    alerts = security.Budget(1, 3600)              # one mail an hour about a right passphrase with wrong codes
    locked_log = security.Budget(1, 300)           # a refused try while locked is written down once in five minutes per address,
                                                   # so that hammering the door cannot push the real sign-ins out of the log
    ver = int(max(f.stat().st_mtime for f in (HERE / "admin_static").glob("*.*")))

    def visitor(request: Request) -> str:
        return hmac.new(key, security.code_key(security.client_ip(request)).encode(), hashlib.sha256).hexdigest()[:16]

    def place(request: Request) -> str:
        from .track import _place
        h = request.headers
        return ", ".join(x for x in (_place(h.get("cf-ipcity"), 60), _place(h.get("cf-region"), 60), _place(h.get("cf-ipcountry"), 2).upper()) if x)

    def audit(event: str, request: Request, detail: str = "") -> None:
        db.run("INSERT INTO admin_audit(ts, event, visitor, place, ua, detail) VALUES (?,?,?,?,?,?)",
               (time.time(), event, visitor(request), place(request), security.plain_text(request.headers.get("user-agent", ""))[:200], detail[:300]))
        db.run("DELETE FROM admin_audit WHERE id < (SELECT MAX(id) FROM admin_audit) - 20000")
        security.audit("admin_" + event, request)      # the server's log has the event and the address; never what was typed

    def digest(value: str) -> str:
        return hashlib.sha256(value.encode()).hexdigest()

    def session(request: Request) -> dict | None:
        sid = request.cookies.get(cookie)
        if not sid or len(sid) > 200:
            return None
        t = time.time()
        row = db.one("SELECT * FROM admin_sessions WHERE sid=?", (digest(sid),))
        if not row or t - row["seen"] > IDLE_S or t - row["created"] > MAX_S:
            if row:
                db.run("DELETE FROM admin_sessions WHERE sid=?", (digest(sid),))
            return None
        if t - row["seen"] > 20:
            db.run("UPDATE admin_sessions SET seen=? WHERE sid=?", (t, digest(sid)))
        return row

    def need(request: Request) -> dict:
        row = session(request)
        if not row:
            raise HTTPException(401, "Sign in.")
        return row

    def from_here(request: Request) -> None:
        """A request that changes something must say it comes from this host: the cookie is SameSite=Strict, and
        this refuses what an old browser would still send."""
        if security.cross_site(request, own) or request.headers.get("sec-fetch-site") not in (None, "same-origin"):
            raise HTTPException(403, "Refused.")

    async def form_of(request: Request, row: dict) -> dict:
        from_here(request)
        form = await request.form()
        if not hmac.compare_digest(str(form.get("csrf", "")).encode(), row["csrf"].encode()):
            audit("csrf_refused", request)
            raise HTTPException(403, "Refused.")
        return form

    def wait_for(v: str, t: float) -> int:
        """Seconds this address has to wait before its next sign-in try."""
        fails = db.all("SELECT ts FROM admin_attempts WHERE visitor=? AND ts>? ORDER BY ts", (v, t - 86400))
        if len(fails) < FREE_TRIES:
            return 0
        pause = min(WAIT_S * 2 ** (len(fails) - FREE_TRIES), WAIT_MOST_S)
        return max(0, int(fails[-1]["ts"] + pause - t) + 1) if fails[-1]["ts"] + pause > t else 0

    two_step = bool(s.admin_totp_secret)

    def shut(t: float) -> bool:
        """True while a right passphrase has met too many wrong codes: whoever has it gets no more guesses at the second step."""
        return (db.one("SELECT COUNT(*) AS n FROM admin_attempts WHERE kind='second' AND ts>?", (t - SECOND_STEP[1],)) or {"n": 0})["n"] >= SECOND_STEP[0]

    @app.middleware("http")
    async def guard(request: Request, call_next):
        request.state.nonce = secrets.token_urlsafe(16)
        if not pages.allow(security.client_ip(request)):
            response = PlainTextResponse("Too many requests.\n", status_code=429, headers={"Retry-After": "60"})
        else:
            response = await call_next(request)
        h = response.headers
        h["X-Robots-Tag"] = "noindex, nofollow, noarchive, nosnippet"
        h["Cache-Control"] = "no-store" if not request.url.path.startswith("/assets/") else "private, max-age=3600"
        h["X-Content-Type-Options"] = "nosniff"
        h["X-Frame-Options"] = "DENY"
        # same-origin, not no-referrer: under no-referrer a browser posts a form with "Origin: null", and every form
        # here must say it comes from this host. Nothing is sent to any other site either way.
        h["Referrer-Policy"] = "same-origin"
        h["Cross-Origin-Opener-Policy"] = "same-origin"
        h["Cross-Origin-Resource-Policy"] = "same-origin"
        h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(self), payment=()"      # the place of a flyer, from the owner's phone
        if secure:
            h["Strict-Transport-Security"] = "max-age=31536000"
        h["Content-Security-Policy"] = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; "
                                        "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return response

    app.mount("/assets", StaticFiles(directory=HERE / "admin_static"), name="assets")
    # the site's own typefaces, so the dashboard looks like the site without asking another host for anything
    app.mount("/fonts", StaticFiles(directory=HERE / "static" / "fonts"), name="fonts")

    @app.exception_handler(StarletteHTTPException)
    async def refused(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 401:
            if request.url.path.startswith("/api/"):
                return JSONResponse({"error": "signed out"}, status_code=401)
            return RedirectResponse("/login?next=" + request.url.path if request.url.path in NEXT else "/login", status_code=303)
        if request.url.path.startswith("/api/log/"):
            return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)
        return PlainTextResponse("Not found.\n" if exc.status_code == 404 else f"{exc.detail}\n", status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def broke(request: Request, exc: Exception):
        log.error("admin: unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
        return PlainTextResponse("Something went wrong. It has been logged.\n", status_code=500)

    def set_cookie(response, name: str, value: str, age: int) -> None:
        response.set_cookie(name, value, max_age=age, path="/", secure=secure, httponly=True, samesite="strict")

    def login_page(request: Request, error: str = "", status: int = 200, after: str = "") -> HTMLResponse:
        token = secrets.token_urlsafe(24)
        r = tpl.TemplateResponse(request, "login.html", {"brand": s.brand, "v": ver, "error": error, "token": token, "two_step": two_step,
                                                         "next": after if after in NEXT else ""}, status_code=status)
        set_cookie(r, pre_cookie, token, 900)
        return r

    @app.get("/robots.txt")
    def robots():
        return PlainTextResponse("User-agent: *\nDisallow: /\n")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/login", response_class=HTMLResponse)
    def login(request: Request):
        after = request.query_params.get("next", "")
        if session(request):
            return RedirectResponse(after if after in NEXT else "/", status_code=303)
        return login_page(request, after=after)

    FAILED = "That did not work. Check the password" + (" and the six digits" if two_step else "") + ", and try again."

    @app.post("/login")
    async def sign_in(request: Request):
        from_here(request)
        form = await request.form()
        t, v = time.time(), visitor(request)
        sent, kept_token = str(form.get("csrf", "")), request.cookies.get(pre_cookie, "")
        after = str(form.get("next", ""))
        after = after if after in NEXT else ""
        if not kept_token or not hmac.compare_digest(sent.encode(), kept_token.encode()):
            return login_page(request, "The form had expired. Try again.", 400, after)
        wait = wait_for(v, t)
        if wait or shut(t) or not doors.allow("everyone"):
            if locked_log.allow(v):
                audit("sign_in_locked", request, f"wait {wait}s" if wait else "second step shut" if shut(t) else "busy")
            minutes = max(1, -(-wait // 60)) if wait else 15
            return login_page(request, f"Too many tries. Wait {minutes} minute{'s' if minutes != 1 else ''} and try again.", 429, after)

        def check() -> tuple[bool, int | None]:
            with work:
                return (verify_passphrase(s.admin_pass_hash, str(form.get("passphrase", "")).strip()),
                        match_totp(s.admin_totp_secret, str(form.get("code", "")), t) if two_step else None)

        good, step = await run_in_threadpool(check)
        # an authenticator code works once: taking it is one INSERT, so two sign-ins at the same instant cannot both have it
        fresh = not two_step or (step is not None and good and db.changed("INSERT OR IGNORE INTO admin_codes(counter) VALUES (?)", (step,)) == 1)
        if two_step and step is None:
            fresh = False
        if not (good and fresh):
            db.run("INSERT INTO admin_attempts(ts, visitor, kind) VALUES (?,?,?)", (t, v, "second" if good else "fail"))
            db.run("DELETE FROM admin_attempts WHERE ts < ?", (t - 7 * 86400,))
            audit("sign_in_failed", request, "passphrase right, code wrong" if good else "passphrase wrong")
            if good and mailer is not None and mailer.enabled and mailer.owner and alerts.allow("alert"):
                await run_in_threadpool(mailer.send, mailer.owner, f"{s.brand} admin: right passphrase, wrong code",
                                        f"Someone typed the right admin passphrase with a wrong authenticator code ({place(request) or 'place unknown'}).\n\n"
                                        "If that was not you, change the passphrase now (docs/ADMIN.md).\n")
            return login_page(request, FAILED, 401, after)
        if two_step:
            db.run("DELETE FROM admin_codes WHERE counter < ?", (step - 20,))
        db.run("DELETE FROM admin_attempts WHERE visitor=?", (v,))
        db.run("DELETE FROM admin_sessions WHERE seen < ? OR created < ?", (t - IDLE_S, t - MAX_S))
        sid = secrets.token_urlsafe(32)
        db.run("INSERT INTO admin_sessions(sid, csrf, created, seen, visitor, ua) VALUES (?,?,?,?,?,?)",
               (digest(sid), secrets.token_urlsafe(24), t, t, v, security.plain_text(request.headers.get("user-agent", ""))[:200]))
        audit("sign_in", request)
        r = RedirectResponse(after or "/", status_code=303)
        set_cookie(r, cookie, sid, MAX_S)
        r.delete_cookie(pre_cookie, path="/", secure=secure, httponly=True, samesite="strict")
        return r

    @app.post("/logout")
    async def sign_out(request: Request):
        row = need(request)
        form = await form_of(request, row)
        if form.get("everywhere"):
            db.run("DELETE FROM admin_sessions")
            audit("sign_out_everywhere", request)
        else:
            db.run("DELETE FROM admin_sessions WHERE sid=?", (row["sid"],))
            audit("sign_out", request)
        r = RedirectResponse("/login", status_code=303)
        r.delete_cookie(cookie, path="/", secure=secure, httponly=True, samesite="strict")
        return r

    # ------------------------------------------------------------------ pages
    TABS = (("", "Overview"), ("invitations", "Invitations"), ("users", "Users"), ("research", "Research"), ("log", "Log a flyer"), ("placements", "QR codes"), ("scans", "QR scans"),
            ("revenue", "Credits"), ("errors", "Errors"), ("security", "Security"))

    def rng_of(request: Request) -> Range:
        q = request.query_params
        quick = q.get("r", "")
        return Range(tz, q.get("from", ""), q.get("to", ""), quick, data.earliest() if quick == "all" else None)

    def when(t, fmt: str = "%b %-d, %-I:%M %p") -> str:
        t = iso_epoch(t)
        try:
            return datetime.fromtimestamp(t, tz).strftime(fmt) if t else ""
        except (ValueError, OverflowError, OSError):      # a time no clock shows (an executor's bad value): blank, never a 500
            return ""

    tpl.env.filters["when"] = when
    tpl.env.filters["day"] = lambda t: when(t, "%b %-d, %Y")
    tpl.env.filters["shown"] = invites.shown
    tpl.env.filters["money"] = lambda cents: f"${(cents or 0) / 100:,.2f}"
    tpl.env.filters["tojson_block"] = lambda value: json.dumps(value, separators=(",", ":")).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")

    def view(request: Request, row: dict, tab: str, name: str, **ctx) -> HTMLResponse:
        rng = ctx.pop("rng", None) or rng_of(request)
        extra = urlencode([(k, v) for k, v in request.query_params.items() if k not in ("from", "to", "r", "show")])
        ends = row["created"] + MAX_S                  # the sign-in's hard end; 30 idle minutes end it sooner
        left = max(0, int((ends - time.time()) // 60))
        ctx.update(brand=s.brand, v=ver, tabs=TABS, extra="&" + extra if extra else "", tab=tab, rng=rng, csrf=row["csrf"], quick=Range.QUICK, tz=str(getattr(tz, "key", "UTC")),
                   today=rng.today.isoformat(), can_next=rng.last < rng.today, session_ends=when(ends, "%-I:%M %p"),
                   session_left=f"{left // 60}h {left % 60:02d}m" if left >= 60 else f"{left} min", session_idle=IDLE_S // 60, session_most=MAX_S // 3600)
        return tpl.TemplateResponse(request, name, ctx)

    def models_panel() -> Markup:
        """The "Model access" panel (rhweb/modelstatus.py), made on its own: what an executor sent can at worst make
        this panel say it could not be read, never the Overview fail."""
        try:
            return Markup(tpl.env.get_template("_models.html").render(models=modelstatus.view(s)))
        except Exception:
            log.exception("the model-access panel could not be made")
            return Markup('<section class="card models"><h2>Model access</h2><p class="note">The model status could not be read; '
                          'it is shown again when the executor next reports.</p></section>')

    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request):
        row, rng = need(request), rng_of(request)
        now_, before = data.counts(rng), data.counts(rng.before()) if not rng.quick == "all" else None
        ser = data.series(rng)
        charts = [("Invitation requests", "requests"), ("Signups", "signups"), ("Active accounts", "active"), ("Studies started", "studies"), ("QR scans", "scans")]
        return view(request, row, "", "overview.html", rng=rng, n=now_, before=before, live=data.live(), models_html=models_panel(),
                    charts=[{"title": title, "data": {"days": ser["days"], "series": [{"name": title, "values": ser[k]}]}} for title, k in charts])

    @app.get("/api/live")
    def api_live(request: Request):
        need(request)
        return data.live()

    def invitations_view(request: Request, row: dict, made: dict | None = None, status: int = 200) -> HTMLResponse:
        rng = rng_of(request)
        r = view(request, row, "invitations", "invitations.html", rng=rng, d=data.invitations(rng), made=made, mail_on=bool(mailer and mailer.enabled),
                 days=invites.INVITE_DAYS, auto=invitejob.status(db, mailer, s, tz) if mailer else None)
        r.status_code = status
        return r

    @app.get("/invitations", response_class=HTMLResponse)
    def invitations_page(request: Request):
        return invitations_view(request, need(request))

    @app.post("/invitations/approve")
    async def invitations_approve(request: Request):
        """Send invitations by hand: one request (its row's button) or the ones ticked (`id` given more than once).
        The mail is the invitation with its button (rhweb/invitejob.py), the same one the evening's run sends, and
        the same rules hold: only a request still waiting gets one, and an address that was invited (by hand or by
        the evening) is never sent a second. Nothing goes out without `sure=1`, which the page's confirm dialog
        adds; without it (no script) this answers with the list and a button that confirms. `show` (one request)
        makes a code and shows it here once instead, to pass on by hand; it counts as the invitation."""
        row = need(request)
        form = await form_of(request, row)
        ids = list(dict.fromkeys(str(i)[:12] for i in form.getlist("id")))[:invitejob.MOST]
        reqs = [r for r in (db.one("SELECT * FROM access_requests WHERE id=?", (i,)) for i in ids) if r and not r["email"].endswith("@codes.invalid")]
        if not reqs:
            return invitations_view(request, row, {"error": "Nothing was picked, or those requests are no longer on the list."}, 409)
        before = [{"email": r["email"], "ts": r["invited_ts"]} for r in reqs if (r["status"] or "pending") in ("invited", "redeemed")]
        if form.get("show"):
            req = reqs[0]
            if len(reqs) != 1:
                raise HTTPException(400, "Refused.")
            if before or not invites.claim(db, req["email"]):
                return invitations_view(request, row, {"result": {"sent": [], "already": before, "busy": [] if before else [{"email": req["email"]}], "failed": [], "gone": []}}, 409)
            code = invites.new_code()
            invites.issue(db, req["email"], code)
            db.run("INSERT INTO invite_log(ts, email, how, ok, run_id) VALUES (?,?,?,?,NULL)", (time.time(), req["email"], "code", 1))
            audit("invitation_code_shown", request, f"request {req['id']}")
            return invitations_view(request, row, {"email": req["email"], "code": invites.shown(code), "mailed": False})
        if not (mailer and mailer.enabled and s.public_url):
            return invitations_view(request, row, {"error": "Mail is not set up on this server, so nothing can be sent: use Show code and pass it on."}, 409)
        if form.get("sure") != "1":
            todo = [{"id": r["id"], "email": r["email"]} for r in reqs if (r["status"] or "pending") not in ("invited", "redeemed")]
            return invitations_view(request, row, {"confirm": todo, "already": before})
        how = "owner" if len(reqs) == 1 else "chosen"
        done = await run_in_threadpool(invitejob.send_chosen, db, mailer, s, [r["email"] for r in reqs], how)
        by_email = {r["email"]: r["id"] for r in reqs}
        for r in done["sent"]:
            audit("invitation_sent", request, f"request {by_email.get(r['email'])}")
        if len(reqs) > 1:
            audit("invitations_sent_chosen", request, f"{len(done['sent'])} sent, {len(done['already'])} already invited, {len(done['failed']) + len(done['busy'])} not")
        code = 200 if done["sent"] else 502 if done["failed"] else 409
        return invitations_view(request, row, {"result": done}, code)

    @app.post("/invitations/auto")
    async def invitations_auto(request: Request):
        """The evening's invitations: pause them, switch them back on, or send to everyone waiting now."""
        row = need(request)
        form = await form_of(request, row)
        what = str(form.get("do", ""))
        if what in ("pause", "resume"):
            invitejob.set_paused(db, what == "pause")
            audit("invitations_" + what + "d", request)
            return invitations_view(request, row, {"note": "The evening's invitations are paused. Nobody is invited until you switch them back on or send by hand."
                                                   if what == "pause" else "The evening's invitations are on again, from the next hour. To send to those waiting now, use the button."})
        if what == "run":
            if not (mailer and mailer.enabled and s.public_url):
                return invitations_view(request, row, {"error": "Mail is not set up on this server."}, 409)
            day = datetime.now(tz).date().isoformat()
            done = await run_in_threadpool(invitejob.run, db, mailer, s, day, "manual")
            audit("invitations_sent_now", request, f"{len(done['sent'])} sent, {len(done['failed'])} not")
            return invitations_view(request, row, {"note": f"{len(done['sent'])} invitation{'s' if len(done['sent']) != 1 else ''} sent"
                                                   + (f", {len(done['failed'])} not sent (they stay on the list)." if done["failed"] else ".")})
        raise HTTPException(400, "Refused.")

    @app.post("/invitations/code")
    async def invitations_code(request: Request):
        """A code nobody asked for on the site, to hand to someone in person. Shown once, here."""
        row = need(request)
        form = await form_of(request, row)
        label = str(form.get("label", "")).strip()[:200] or "handed out"
        code = invites.handout(db, label)
        audit("code_made", request, label)
        return invitations_view(request, row, {"email": label, "code": invites.shown(code), "mailed": False})

    @app.get("/users", response_class=HTMLResponse)
    def users_page(request: Request):
        row, rng = need(request), rng_of(request)
        return view(request, row, "users", "users.html", rng=rng, d=data.users(rng), everyone=request.query_params.get("show") == "all")

    def research_args(request: Request) -> tuple[str, str, str]:
        q = request.query_params
        kind = q.get("kind", "")
        return q.get("q", "").strip()[:200], q.get("status", "")[:40], kind if kind in ("study", "visitor", "request") else ""

    @app.get("/research", response_class=HTMLResponse)
    def research_page(request: Request):
        row, rng = need(request), rng_of(request)
        q, status, kind = research_args(request)
        return view(request, row, "research", "research.html", rng=rng, d=data.research(rng, q, status, kind), q=q, status=status, kind=kind)

    @app.get("/research.csv")
    def research_csv(request: Request):
        need(request)
        rng = rng_of(request)
        d = data.research(rng, *research_args(request), limit=None)
        return csv_response(f"stemma-research-{rng.first}-{rng.last}.csv",
                            ["time_utc", "kind", "who", "prompt", "title", "status", "phase", "paper_id", "paper_status", "paper_score", "field", "credits", "study_id", "error"],
                            ([epoch_iso(r["t"]), r["kind"], r["who"], r["text"], r["title"], r["status"], r["phase"], r["paper_id"], r["paper_status"],
                              "" if r["score"] is None else r["score"], r["field"], r["credits"], r["id"], r["error"]] for r in d["rows"]))

    def scans_args(request: Request) -> tuple[str, bool]:
        q = request.query_params
        return q.get("code", "")[:32], q.get("bots") == "1"

    @app.get("/scans", response_class=HTMLResponse)
    def scans_page(request: Request):
        row, rng = need(request), rng_of(request)
        code, bots = scans_args(request)
        return view(request, row, "scans", "scans.html", rng=rng, d=data.scans(rng, code, bots), code=code, bots=bots)

    @app.get("/scans.csv")
    def scans_csv(request: Request):
        need(request)
        rng = rng_of(request)
        d = data.scans(rng, *scans_args(request), limit=None)
        style = {r["code"]: r["style"] for r in db.all("SELECT code, style FROM qr_codes WHERE style<>''")}
        return csv_response(f"stemma-scans-{rng.first}-{rng.last}.csv",
                            ["time_utc", "code", "poster_style", "city", "region", "country", "lat", "lon", "device", "visitor", "bot", "user_agent"],
                            ([epoch_iso(r["ts"]), r["code"], style.get(r["code"], ""), r["city"], r["region"], r["country"], r["lat"], r["lon"], r["device"],
                              r["visitor"], r["bot"], r["ua"]] for r in d["rows"]))

    @app.get("/invitations.csv")
    def invitations_csv(request: Request):
        need(request)
        rows = db.all("SELECT ts, email, idea, status, invited_ts, redeemed_ts, login, source FROM access_requests ORDER BY ts DESC")
        return csv_response("stemma-invitations.csv", ["asked_utc", "email", "idea", "status", "invited_utc", "used_utc", "login", "source"],
                            ([epoch_iso(r["ts"]), r["email"], r["idea"], r["status"] or "pending", epoch_iso(r["invited_ts"]) if r["invited_ts"] else "",
                              epoch_iso(r["redeemed_ts"]) if r["redeemed_ts"] else "", r["login"], r["source"]] for r in rows))

    @app.get("/users.csv")
    def users_csv(request: Request):
        need(request)
        d = data.users(rng_of(request))
        return csv_response("stemma-users.csv", ["login", "name", "signed_up_utc", "source", "invited", "studies", "papers", "credits_balance", "credits_spent", "last_active_utc"],
                            ([r["login"], r["name"], r["created"], r["source"], r["invited"], r["studies"], r["papers"], r["balance"], r["spent"],
                              epoch_iso(r["last"]) if r["last"] else ""] for r in d["everyone"]))

    # ------------------------------------------------------------------ the printed codes and where they hang
    qr_base = f"https://{s.qr_host}" if s.qr_host else (s.public_url or own)

    def placements_view(request: Request, row: dict, note: dict | None = None, status: int = 200) -> HTMLResponse:
        rng = rng_of(request)
        r = view(request, row, "placements", "placements.html", rng=rng, d=data.placements(rng), note=note, everything=request.query_params.get("show") == "all",
                 qr_base=qr_base)
        r.status_code = status
        return r

    def code_of(code: str) -> str:
        if not track.CODE.fullmatch(code):
            raise HTTPException(404, "Not found.")
        return code

    def placement_view(request: Request, row: dict, code: str, note: dict | None = None, status: int = 200) -> HTMLResponse:
        rng = rng_of(request)
        d = data.placement(rng, code_of(code))
        if d is None:
            raise HTTPException(404, "Not found.")
        r = view(request, row, "placements", "placement.html", rng=rng, d=d, c=d["row"], note=note, link=track.qr_link(qr_base, code), sub=f"placements/{code}")
        r.status_code = status
        return r

    @app.get("/placements", response_class=HTMLResponse)
    def placements_page(request: Request):
        return placements_view(request, need(request))

    @app.post("/placements/add")
    async def placements_add(request: Request):
        """Register codes: one by name, or a numbered run (start and count) as the flyers carry them."""
        row = need(request)
        form = await form_of(request, row)
        name, campaign = str(form.get("code", "")).strip()[:32], security.plain_text(str(form.get("campaign", ""))).strip()[:80]
        try:
            start, count = int(str(form.get("start", "") or 0)), int(str(form.get("count", "") or 0))
        except ValueError:
            return placements_view(request, row, {"error": "Start and count are whole numbers."}, 400)
        if name:
            if not track.CODE.fullmatch(name) or name.lower() == "add":
                return placements_view(request, row, {"error": "A code is letters, digits, dashes and underscores, up to 32, starting with a letter or digit."}, 400)
            codes = [name]
        elif 1 <= count <= 2000 and 0 <= start <= 999_999:
            codes = track.numbered(start, count)
        else:
            return placements_view(request, row, {"error": "Give a code, or a start number and a count (1 to 2000)."}, 400)
        # the posters of the run, one per line in page order: the first code gets the first, and they start again when they run out
        styles = [t for t in (security.plain_text(line).strip()[:track.STYLE_MAX] for line in str(form.get("styles", "")).splitlines()) if t]
        if len(styles) > track.STYLES_MOST:
            return placements_view(request, row, {"error": f"At most {track.STYLES_MOST} poster styles, one per line."}, 400)
        new = track.add_codes(db, codes, campaign)
        audit("codes_added", request, f"{codes[0]}..{codes[-1]} ({new} new)" if len(codes) > 1 else codes[0])
        told = ""
        if styles:                                     # written to every code of the run, also to those that were there already
            n = track.set_styles(db, codes, styles)
            audit("codes_styled", request, f"{codes[0]}..{codes[-1]}: {len(styles)} poster style{'s' if len(styles) != 1 else ''} on {n} codes")
            told = f" Poster style written on {n} code{'s' if n != 1 else ''}" + (f", {len(styles)} styles in turn." if len(styles) > 1 else ".")
        if len(codes) == 1 and new:
            return RedirectResponse(f"/placements/{codes[0]}?{rng_of(request).query}", status_code=303)
        return placements_view(request, row, {"ok": f"{new} new code{'s' if new != 1 else ''} added" + (f" ({len(codes) - new} were there already)." if new < len(codes) else ".") + told})

    @app.get("/placements.csv")
    def placements_csv(request: Request):
        need(request)
        rng = rng_of(request)
        d = data.placements(rng)
        return csv_response(f"stemma-qr-codes-{rng.first}-{rng.last}.csv",
                            ["code", "link", "poster_style", "campaign", "place", "notes", "lat", "lon", "placed_utc", "scans_in_range", "phones_in_range",
                             "scans_all_time", "phones_all_time", "last_scan_utc", "accounts", "invitation_requests", "ideas"],
                            ([r["code"], track.qr_link(qr_base, r["code"]), r["style"], r["campaign"], r["place"], r["notes"], r["lat"], r["lon"],
                              epoch_iso(r["placed_ts"]) if r["placed_ts"] else "", r["scans"], r["phones"], r["scans_all"], r["phones_all"],
                              epoch_iso(r["last"]) if r["last"] else "", r["signups"], r["requests"], r["ideas"]] for r in d["rows"]))

    @app.get("/placements/qr.zip")
    def placements_zip(request: Request):
        """The PNG of every registered code (of one print run, with ?campaign=), named by its code, and a list
        that says which poster each one is printed on."""
        need(request)
        import zipfile
        campaign = request.query_params.get("campaign", "")[:80]
        rows = db.all("SELECT code, style, campaign, place FROM qr_codes" + (" WHERE campaign=?" if campaign else "") + " ORDER BY code LIMIT 2000", (campaign,) if campaign else ())
        if not rows:
            raise HTTPException(404, "Not found.")
        out, listing = io.BytesIO(), io.StringIO()
        w = csv.writer(listing)
        w.writerow(["file", "code", "poster_style", "link", "campaign", "place"])
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
            for r in rows:
                link = track.qr_link(qr_base, r["code"])
                z.writestr(f"qr-{r['code']}.png", track.qr_image(link))
                w.writerow([csv_cell(v) for v in (f"qr-{r['code']}.png", r["code"], r["style"], link, r["campaign"], r["place"])])
            z.writestr("codes.csv", "\ufeff" + listing.getvalue())
        return Response(out.getvalue(), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="stemma-qr-codes.zip"'})

    @app.get("/placements/{code}", response_class=HTMLResponse)
    def placement_page(request: Request, code: str):
        return placement_view(request, need(request), code)

    @app.get("/placements/{code}/qr.{kind}")
    def placement_qr(request: Request, code: str, kind: str):
        need(request)
        if kind not in ("png", "svg") or db.one("SELECT 1 AS x FROM qr_codes WHERE code=?", (code_of(code),)) is None:
            raise HTTPException(404, "Not found.")
        body = track.qr_image(track.qr_link(qr_base, code), kind, f"QR code {code}")
        headers = {"Content-Disposition": f'attachment; filename="stemma-qr-{code}.{kind}"'} if request.query_params.get("dl") == "1" else {}
        return Response(body, media_type="image/png" if kind == "png" else "image/svg+xml", headers=headers)

    @app.post("/placements/{code}")
    async def placement_save(request: Request, code: str):
        row = need(request)
        form = await form_of(request, row)
        code = code_of(code)
        if form.get("remove"):
            if track.remove_code(db, code):
                audit("code_removed", request, code)
            return RedirectResponse(f"/placements?{rng_of(request).query}", status_code=303)
        if form.get("register"):                       # a code that was scanned but never registered
            track.add_codes(db, [code])

        def number(name: str, most: float) -> float | None:
            text = str(form.get(name, "")).strip()
            if not text:
                return None
            v = float(text)
            if not -most <= v <= most:
                raise ValueError
            return round(v, 6)

        try:
            lat, lon = number("lat", 90), number("lon", 180)
            if (lat is None) != (lon is None):
                raise ValueError
        except ValueError:
            return placement_view(request, row, code, {"error": "Latitude and longitude are numbers (both or neither)."}, 400)
        clean = lambda name, n: security.plain_text(str(form.get(name, ""))).strip()[:n]      # noqa: E731
        style = clean("style", track.STYLE_MAX) if "style" in form else None       # a form without the field leaves the poster style as it is
        if not track.place_code(db, code, clean("place", 120), clean("notes", 500), lat, lon, clean("campaign", 80), style=style):
            raise HTTPException(404, "Not found.")
        audit("code_placed", request, f"{code}: {clean('place', 80)}")
        return placement_view(request, row, code, {"ok": "Saved."})

    # ------------------------------------------------------------------ logging where a flyer hangs, from the phone (rhweb/flyers.py)
    photo_dir = s.data_dir / "flyer-photos"
    hosts = tuple(h for h in {s.qr_host.lower(), urlsplit(s.public_url).netloc.lower() if s.public_url else ""} if h)

    def need_json(request: Request) -> dict:
        """A change from the logging page: signed in, from this host, and the session's token in a header."""
        row = need(request)
        from_here(request)
        if not hmac.compare_digest(request.headers.get("x-csrf", "").encode(), row["csrf"].encode()):
            audit("csrf_refused", request)
            raise HTTPException(403, "Refused.")
        return row

    async def body_of(request: Request) -> dict:
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Send JSON.")
        try:
            b = json.loads(await request.body())
        except ValueError:
            raise HTTPException(400, "That was not JSON.") from None
        if not isinstance(b, dict):
            raise HTTPException(400, "That was not JSON.")
        return b

    def text(value, most: int) -> str:
        return security.plain_text(str(value or "")).strip()[:most]

    def building_of(value) -> str:
        name = str(value or "").strip()
        if name and name not in flyers.BY_NAME:
            raise HTTPException(400, "That building is not on the list.")
        return name

    def real(value) -> float | None:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return None
        return v if flyers.is_number(v) else None

    def ref_of(value) -> str | None:
        value = str(value or "")
        return value if flyers.REF.fullmatch(value) else None

    def state() -> dict:
        return {"progress": flyers.progress(db), "pending": flyers.pending(db), "recent": flyers.recent(db), "ranking": flyers.ranking(db)}

    @app.get("/log", response_class=HTMLResponse)
    def log_page(request: Request):
        row = need(request)
        return tpl.TemplateResponse(request, "log.html", {"brand": s.brand, "v": ver, "csrf": row["csrf"], "tabs": TABS, "tab": "log",
                                                          "buildings": [{"name": b["name"], "lat": b["lat"], "lon": b["lon"]} for b in flyers.BUILDINGS],
                                                          "state": state(), "rng": rng_of(request)})

    @app.get("/api/log/state")
    def log_state(request: Request):
        row = need(request)
        return {**state(), "csrf": row["csrf"]}         # the page's token, fresh: a page left open across a new sign-in keeps working

    @app.post("/api/log/place")
    async def log_place(request: Request):
        """Log a flyer by its number, with the building picked or the phone's position (no photo)."""
        need_json(request)
        b = await body_of(request)
        code = flyers.number_of(b.get("code"))
        if not code:
            raise HTTPException(400, f"Type the flyer's number (printed under the code: No. 001 to {flyers.progress(db)['total']:03d}).")
        building, lat, lon = building_of(b.get("building")), real(b.get("lat")), real(b.get("lon"))
        if not building and not flyers.a_fix(lat, lon):
            raise HTTPException(400, "No building and no location: pick the building, or allow location for this page.")
        ref = ref_of(b.get("ref"))
        done, row = flyers.place(db, code, building, lat, lon, real(b.get("accuracy")), text(b.get("notes"), 500), ref=ref, replace=b.get("replace") is True)
        if done == "unknown":
            return JSONResponse({"status": "unknown", "code": code, "message": f"{code} is not one of the printed flyers."}, status_code=404)
        if done == "duplicate":
            return JSONResponse({"status": "duplicate", "code": code, "message": f"Flyer {code} was already logged {flyers.said(row)} on "
                                 f"{flyers.when(row['placed_ts'])}. Replace it?"}, status_code=409)
        audit("flyer_logged", request, f"{code}: {row['place']}")
        return {"status": "logged", "code": code, "building": row["place"], "message": f"Flyer {code} logged {flyers.said(row)}.", "progress": flyers.progress(db)}

    @app.post("/api/log/photo")
    async def log_photo(request: Request):
        """A photo of a hung flyer as the request body; the number typed, the building and the position as query values."""
        need_json(request)
        kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if not kind.startswith("image/"):
            raise HTTPException(415, "Send the photo itself.")
        raw = await request.body()
        if not raw:
            raise HTTPException(400, "The photo was empty.")
        q = request.query_params
        lat, lon, acc = real(q.get("lat")), real(q.get("lon")), real(q.get("accuracy"))
        fix = (lat, lon, acc if acc is not None and 0 <= acc < 1e6 else None) if flyers.a_fix(lat, lon) else None
        try:
            out = await run_in_threadpool(flyers.save_photo, db, photo_dir, raw, hosts, flyers.number_of(q.get("code")) if q.get("code") else None,
                                          building_of(q.get("building")), fix, text(q.get("notes"), 500), ref_of(q.get("ref")))
        except flyers.NotAPhoto as e:
            raise HTTPException(400, str(e)) from None
        if out["status"] == "logged":
            audit("flyer_logged", request, f"{out['code']}: {out.get('building', '')} (photo)")
        out["progress"] = flyers.progress(db)
        return out

    @app.post("/api/log/assign")
    async def log_assign(request: Request):
        """Give a waiting photo its number, or let it replace the flyer's earlier placement."""
        need_json(request)
        b = await body_of(request)
        code = flyers.number_of(b.get("code"))
        if not code or not isinstance(b.get("id"), int):
            raise HTTPException(400, "Which photo, and which flyer number?")
        out = flyers.assign(db, b["id"], code, b.get("replace") is True)
        if out is None:
            raise HTTPException(404, "That photo is not waiting for anything.")
        if out["status"] == "logged":
            audit("flyer_logged", request, f"{code}: {out.get('building', '')} (photo, by hand)")
        out["progress"] = flyers.progress(db)
        return out

    @app.post("/api/log/discard")
    async def log_discard(request: Request):
        need_json(request)
        b = await body_of(request)
        if not isinstance(b.get("id"), int) or not flyers.discard(db, photo_dir, b["id"]):
            raise HTTPException(404, "That photo is not waiting for anything.")
        return {"ok": True}

    @app.post("/api/log/undo")
    async def log_undo(request: Request):
        """Take a logged flyer back off (logged by mistake). Its scans stay."""
        need_json(request)
        code = flyers.number_of((await body_of(request)).get("code"))
        if not code or not flyers.unplace(db, code):
            raise HTTPException(404, "That flyer is not logged.")
        audit("flyer_unlogged", request, code)
        return {"ok": True, "progress": flyers.progress(db)}

    @app.get("/log/photo/{pid}")
    def log_photo_file(request: Request, pid: int, t: str = ""):
        need(request)
        p = db.one("SELECT file FROM qr_photos WHERE id=?", (pid,)) if 0 < pid < 2 ** 62 else None
        f = photo_dir / (p["file"] + (".t.jpg" if t else ".jpg")) if p else None
        if not f or not f.is_file():
            raise HTTPException(404, "Not found.")
        return FileResponse(f, media_type="image/jpeg")

    @app.get("/revenue", response_class=HTMLResponse)
    def revenue_page(request: Request):
        row, rng = need(request), rng_of(request)
        return view(request, row, "revenue", "revenue.html", rng=rng, d=data.revenue(rng))

    @app.get("/errors", response_class=HTMLResponse)
    def errors_page(request: Request):
        row, rng = need(request), rng_of(request)
        return view(request, row, "errors", "errors.html", rng=rng, d=data.errors(rng))

    @app.get("/security", response_class=HTMLResponse)
    def security_page(request: Request):
        row, t = need(request), time.time()
        return view(request, row, "security", "security.html",
                    log=db.all("SELECT ts, event, visitor, place, ua, detail FROM admin_audit ORDER BY id DESC LIMIT 300"),
                    sessions=db.all("SELECT created, seen, visitor, ua, sid FROM admin_sessions WHERE seen>? AND created>? ORDER BY seen DESC", (t - IDLE_S, t - MAX_S)),
                    me=row["sid"], idle=IDLE_S // 60, most=MAX_S // 3600,
                    waiting=db.one("SELECT COUNT(*) AS n FROM admin_attempts WHERE ts>?", (t - 86400,))["n"])

    return app
