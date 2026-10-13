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
CREATE INDEX IF NOT EXISTS qr_scans_code ON qr_scans(code);
CREATE TABLE IF NOT EXISTS qr_codes (              -- the codes that were made (printed), and where each one hangs
  code TEXT PRIMARY KEY,
  campaign TEXT NOT NULL DEFAULT '',               -- the print run or the purpose
  created REAL NOT NULL,
  place TEXT NOT NULL DEFAULT '',                  -- where it hangs, in the owner's words: a building, a board
  notes TEXT NOT NULL DEFAULT '',
  lat REAL, lon REAL,                              -- where it was put up, when the owner's phone said so
  placed_ts REAL,                                  -- when the place was last written down
  style TEXT NOT NULL DEFAULT ''                   -- which poster it is printed on: the headline, when a run has several
);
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
QV_COOKIE, QV_TOKEN = "qv", re.compile(r"[A-Za-z0-9_-]{16,40}")     # a random number per scanning phone; nothing else is in it
BOTS = re.compile(r"bot|crawl|spider|preview|slurp|facebookexternalhit|whatsapp|telegram|slack|discord|embed|curl|wget|python-requests|"
                  r"headless|monitor|scan|fetch|http-client|okhttp|go-http", re.I)
STYLE_MAX, STYLES_MOST = 80, 20                    # a poster style's name, and how many a print run cycles through
MAX_ROWS = 500_000                                 # a flood stops being recorded here; the redirect still happens


class Tracker:
    def __init__(self, db: DB, secret: str, tz=None):
        self.db, self.tz = db, tz                  # the days of `activity` are cut in the dashboard's time zone
        self.key = hashlib.sha256(("visitor " + secret).encode()).digest()
        self.budget = security.Budget(300, 3600)   # rows one address can add in an hour (a campus shares few addresses)
        self.unlisted = security.Budget(10, 3600)  # of which scans of codes that are not on the list
        self.lock, self.seen = threading.Lock(), {}
        with db.conn() as c:
            c.executescript(SCHEMA)
            if "style" not in {r["name"] for r in c.execute("PRAGMA table_info(qr_codes)")}:      # a list made before posters differed
                c.execute("ALTER TABLE qr_codes ADD COLUMN style TEXT NOT NULL DEFAULT ''")

    def visitor(self, ip: str) -> str:
        """The same address gives the same sixteen characters; the address cannot be read back from them
        without this server's key."""
        return hmac.new(self.key, security.code_key(ip).encode(), hashlib.sha256).hexdigest()[:16]

    def phone(self, token: str) -> str:
        """The same for the random number a scanning phone keeps in a cookie (QV_COOKIE): many phones share
        one campus address, and a cookie tells them apart."""
        return "c" + hmac.new(self.key, ("phone " + token).encode(), hashlib.sha256).hexdigest()[:15]

    def scan(self, request: Request, code: str, token: str = "") -> None:
        """Record one scan. Never raises: the visitor is sent on whether or not this worked."""
        try:
            ip = security.client_ip(request)
            if not self.budget.allow(ip) or self.db.one("SELECT COUNT(*) AS n FROM qr_scans")["n"] >= MAX_ROWS:
                return
            # a code nobody made is counted too (a flyer printed before it was listed), but an address gets few of those:
            # invented codes cannot fill the list or the table
            if self.db.one("SELECT 1 AS x FROM qr_codes WHERE code=?", (code,)) is None and not self.unlisted.allow(ip):
                return
            h, ua = request.headers, security.plain_text(request.headers.get("user-agent", ""))[:300]
            self.db.run("INSERT INTO qr_scans(ts, code, visitor, country, region, city, lat, lon, ua, device, bot) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (time.time(), code, self.phone(token) if token else self.visitor(ip), _place(h.get("cf-ipcountry"), 2).upper() or None, _place(h.get("cf-region"), 80) or None,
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


# ---------------------------------------------------------------------- the codes themselves, and where they hang
def add_codes(db: DB, codes: list[str], campaign: str = "", t: float | None = None) -> int:
    """Register codes (a print run). A code that exists is left as it is. Returns how many were new."""
    t, new = time.time() if t is None else t, 0
    with db.conn() as c:
        for code in codes:
            if CODE.fullmatch(code):
                new += c.execute("INSERT OR IGNORE INTO qr_codes(code, campaign, created) VALUES (?,?,?)", (code, campaign[:80], t)).rowcount
    return new


def numbered(start: int, count: int, width: int = 3) -> list[str]:
    """The codes of a numbered print run: 001, 002, ... as the flyers carry them."""
    return [f"{n:0{width}d}" for n in range(max(0, start), max(0, start) + max(0, min(count, 2000)))]


def set_styles(db: DB, codes: list[str], styles: list[str]) -> int:
    """Write down which poster each code is printed on: the styles are dealt out in order and start again when
    they run out, as a print run that cycles through its posters page by page does. Returns how many codes
    on the list were written; a code that is not on the list is left out."""
    styles = [s[:STYLE_MAX] for s in styles]
    if not styles:
        return 0
    with db.conn() as c:
        return sum(c.execute("UPDATE qr_codes SET style=? WHERE code=?", (styles[i % len(styles)], code)).rowcount for i, code in enumerate(codes))


def place_code(db: DB, code: str, place: str, notes: str, lat: float | None, lon: float | None, campaign: str | None = None, t: float | None = None,
               style: str | None = None) -> bool:
    """Write down where a code hangs (or, with everything empty, that it hangs nowhere)."""
    placed = bool(place or notes or lat is not None)
    with db.conn() as c:
        done = c.execute("UPDATE qr_codes SET place=?, notes=?, lat=?, lon=?, placed_ts=? WHERE code=?",
                         (place[:120], notes[:500], lat, lon, (time.time() if t is None else t) if placed else None, code)).rowcount == 1
        if done and campaign is not None:
            c.execute("UPDATE qr_codes SET campaign=? WHERE code=?", (campaign[:80], code))
        if done and style is not None:
            c.execute("UPDATE qr_codes SET style=? WHERE code=?", (style[:STYLE_MAX], code))
    return done


def remove_code(db: DB, code: str) -> bool:
    """Take a code off the list. Its scans stay: they happened."""
    with db.conn() as c:
        return c.execute("DELETE FROM qr_codes WHERE code=?", (code,)).rowcount == 1


def qr_link(base: str, code: str) -> str:
    return f"{base.rstrip('/')}/q/{code}"


def qr_image(link: str, kind: str = "png", caption: str = "") -> bytes:
    """The QR code of `link` as a PNG or an SVG: error correction Q (a flyer gets scuffed), a quiet border."""
    import io

    import segno
    out = io.BytesIO()
    qr = segno.make(link, error="q", micro=False)
    if kind == "svg":
        qr.save(out, kind="svg", scale=10, border=4, xmldecl=False, title=caption or None)
    else:
        qr.save(out, kind="png", scale=20, border=4)
    return out.getvalue()
