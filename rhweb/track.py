"""What the owner's dashboard counts: scans of the printed QR codes (through /q/<code>), which accounts
were active on which day, and the research ideas typed into the prompt box by visitors who were not
signed in (a signed-in person's idea is a study and is kept there).

No address is stored. A scan keeps a keyed hash of the visitor's address (to tell one phone from
another on the same day, not to find anyone) and the place Cloudflare's edge worked out for it, to the
city: country, region, city, and a position rounded to a tenth of a degree (about 10 km)."""
from __future__ import annotations

import hashlib
import hmac
import re
import threading
import time
from datetime import datetime, timezone

from fastapi import Request

from . import security
from .db import DB

SCHEMA = """
CREATE TABLE IF NOT EXISTS qr_scans (              -- one row per opened /q/<code> link
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  code TEXT NOT NULL,                              -- which flyer or link: the tracking part of the address
  visitor TEXT,                                    -- keyed hash of the address, cut short
  country TEXT, region TEXT, city TEXT,
  lat REAL, lon REAL,                              -- rounded to 0.1 degree
  ua TEXT, device TEXT,
  bot INTEGER NOT NULL DEFAULT 0                   -- a link preview or crawler, by its user agent
);
CREATE INDEX IF NOT EXISTS qr_scans_ts ON qr_scans(ts);
CREATE TABLE IF NOT EXISTS activity (              -- one row per account per day it used the site
  day TEXT NOT NULL, user_id INTEGER NOT NULL,
  hits INTEGER NOT NULL DEFAULT 0, first REAL NOT NULL, last REAL NOT NULL,
  PRIMARY KEY (day, user_id)
);
CREATE INDEX IF NOT EXISTS activity_last ON activity(last);
CREATE TABLE IF NOT EXISTS prompt_log (            -- ideas typed into the prompt box by visitors who were not signed in
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL, seed TEXT NOT NULL, visitor TEXT, source TEXT
);
CREATE INDEX IF NOT EXISTS prompt_log_ts ON prompt_log(ts);
"""
CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
BOTS = re.compile(r"bot|crawl|spider|preview|slurp|facebookexternalhit|whatsapp|telegram|slack|discord|embed|curl|wget|python-requests|"
                  r"headless|monitor|scan|fetch|http-client|okhttp|go-http", re.I)
MAX_ROWS = 500_000                                 # a flood stops being recorded here; the redirect still happens


class Tracker:
    def __init__(self, db: DB, secret: str, tz=None):
        self.db, self.tz = db, tz                  # the days of `activity` are cut in the dashboard's time zone
        self.key = hashlib.sha256(("visitor " + secret).encode()).digest()
        self.budget = security.Budget(30, 3600)    # rows one address can add in an hour
        self.lock, self.seen = threading.Lock(), {}
        with db.conn() as c:
            c.executescript(SCHEMA)

    def visitor(self, ip: str) -> str:
        """The same address gives the same sixteen characters; the address cannot be read back from them
        without this server's key."""
        return hmac.new(self.key, security.code_key(ip).encode(), hashlib.sha256).hexdigest()[:16]

    def scan(self, request: Request, code: str) -> None:
        """Record one scan. Never raises: the visitor is sent on whether or not this worked."""
        try:
            ip = security.client_ip(request)
            if not self.budget.allow(ip) or self.db.one("SELECT COUNT(*) AS n FROM qr_scans")["n"] >= MAX_ROWS:
                return
            h, ua = request.headers, security.plain_text(request.headers.get("user-agent", ""))[:300]
            self.db.run("INSERT INTO qr_scans(ts, code, visitor, country, region, city, lat, lon, ua, device, bot) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (time.time(), code, self.visitor(ip), _place(h.get("cf-ipcountry"), 2).upper() or None, _place(h.get("cf-region"), 80) or None,
                         _place(h.get("cf-ipcity"), 80) or None, _coord(h.get("cf-iplatitude"), 90), _coord(h.get("cf-iplongitude"), 180),
                         ua, device(ua), 1 if (not ua or BOTS.search(ua)) else 0))
        except Exception:
            security.log.exception("scan not recorded")

    def touch(self, user_id: int) -> None:
        """An account did something: counted for the day, written at most once a minute per account."""
        t = time.time()
        with self.lock:
            if t - self.seen.get(user_id, 0) < 60:
                return
            self.seen[user_id] = t
            if len(self.seen) > 50000:
                self.seen.clear()
        try:
            self.db.run("INSERT INTO activity(day, user_id, hits, first, last) VALUES (?,?,1,?,?) "
                        "ON CONFLICT(day, user_id) DO UPDATE SET hits=hits+1, last=excluded.last",
                        (datetime.fromtimestamp(t, self.tz or timezone.utc).date().isoformat(), user_id, t, t))
        except Exception:
            security.log.exception("activity not recorded")

    def prompt(self, request: Request, seed: str, source: str | None) -> None:
        try:
            ip = security.client_ip(request)
            if self.budget.allow("prompt " + ip) and self.db.one("SELECT COUNT(*) AS n FROM prompt_log")["n"] < MAX_ROWS:
                self.db.run("INSERT INTO prompt_log(ts, seed, visitor, source) VALUES (?,?,?,?)", (time.time(), seed, self.visitor(ip), source))
        except Exception:
            security.log.exception("prompt not recorded")


def _place(value, limit: int) -> str:
    """A place name from the edge's headers: printable text, cut. Cloudflare sends UTF-8 bytes that arrive as Latin-1."""
    value = str(value or "")
    try:
        value = value.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    value = "".join(ch for ch in security.plain_text(value) if ch.isprintable() and ch not in "<>\"'&").strip()[:limit]
    return "" if value in ("XX", "T1") else value


def _coord(value, most: float) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return round(v, 1) if -most <= v <= most else None


def device(ua: str) -> str:
    u = ua.lower()
    if not u:
        return "unknown"
    if BOTS.search(u):
        return "bot"
    if "iphone" in u or "ipod" in u:
        return "iPhone"
    if "ipad" in u:
        return "iPad"
    if "android" in u:
        return "Android"
    if "macintosh" in u or "mac os" in u:
        return "Mac"
    if "windows" in u:
        return "Windows"
    if "linux" in u or "cros" in u:
        return "Linux"
    return "other"
