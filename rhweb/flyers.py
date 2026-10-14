"""Logging where each printed flyer hangs, from the owner's phone (the dashboard's "Log a flyer" page).

A flyer is a registered QR code (`qr_codes`, numbered 001, 002, ... as printed). Logging one writes its place
into the same row the "QR codes" tab reads (place = the building, the phone's position, notes, when), so every
scan of that code is counted against where it hangs. A photo of the hung flyer is enough: the server reads the
QR code in it (which says /q/NNN, the same number printed under it), keeps a smaller re-encoded copy and files it
with the phone's position or the position the camera wrote into it. Ported from the qr-placements app that ran on
the owner's Mac (go.stemma.pub/campus) before the codes moved here."""
from __future__ import annotations

import io
import json
import math
import re
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import track
from .db import DB

HERE = Path(__file__).resolve().parent
BUILDINGS: list[dict] = json.loads((HERE / "buildings.json").read_text())
BY_NAME = {b["name"]: b for b in BUILDINGS}
OFF_CAMPUS_M = 1500                # further than this from every listed building: not filed under one
NOWHERE, OFF_CAMPUS = "Location missing", "Off campus"
MAX_PIXELS = 80_000_000            # refused before a single pixel is decoded
PHOTO_SIDE, THUMB_SIDE = 1600, 360  # what is kept of a photo: longest side, in pixels
DEFAULT_TOTAL = 250                # the print run, when no numbered codes are registered yet
PENDING = ("unreadable", "unknown", "duplicate", "mismatch")     # photos that still need the owner: no placement came of them
REF = re.compile(r"[A-Za-z0-9_-]{8,64}")                            # the page's own name for one submission (a retry sends it again)
SCHEMA = """
CREATE TABLE IF NOT EXISTS qr_photos (            -- one row per photo sent from the "Log a flyer" page
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL, file TEXT NOT NULL,
  code TEXT, status TEXT NOT NULL,                -- logged | duplicate | mismatch | unreadable | unknown | replaced | removed
  read_code TEXT,                                 -- the code read in the photo, when it differs from the typed one
  lat REAL, lon REAL, accuracy REAL,
  loc TEXT NOT NULL,                              -- where the position came from: phone | photo | building | none
  building TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  ref TEXT UNIQUE                                 -- the page's name for the upload: a retry finds its first answer
);
CREATE INDEX IF NOT EXISTS qr_photos_code ON qr_photos(code);
"""
MORE_COLS = (("accuracy", "REAL"), ("photo", "INTEGER"), ("log_ref", "TEXT"))     # on qr_codes: the phone's accuracy, the photo, the submission


def setup(db: DB) -> None:
    with db.conn() as c:
        c.executescript(track.SCHEMA + SCHEMA)     # the list of codes first: the site makes it too, whichever starts first
        have = {r["name"] for r in c.execute("PRAGMA table_info(qr_codes)")}
        for name, kind in MORE_COLS:
            if name not in have:
                c.execute(f"ALTER TABLE qr_codes ADD COLUMN {name} {kind}")


# ---------------------------------------------------------------------- numbers and places
def number_of(text) -> str | None:
    """'12', '012', 'No. 012' or '#12' -> '012' (the code as printed); anything else -> None."""
    m = re.fullmatch(r"(?:no\.?\s*|#|q)?0*(\d{1,6})", str(text if text is not None else "").strip().lower())
    n = int(m.group(1)) if m else 0
    return f"{n:03d}" if n >= 1 else None


def is_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def a_fix(lat, lon) -> bool:
    """A usable latitude/longitude pair. 0,0 is what a device without a fix writes."""
    return is_number(lat) and is_number(lon) and -90 <= lat <= 90 and -180 <= lon <= 180 and not (lat == 0 and lon == 0)


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(a))


def nearest(lat: float, lon: float) -> tuple[str, float]:
    best = min(BUILDINGS, key=lambda b: distance_m(lat, lon, b["lat"], b["lon"]))
    return best["name"], distance_m(lat, lon, best["lat"], best["lon"])


def where(building: str, lat, lon) -> tuple[str, float | None, float | None, str]:
    """The building a flyer is filed under and the position kept for it: the building picked by hand wins, else
    the nearest listed building to the phone (or "Off campus"), else "Location missing". A building picked with
    no position puts the flyer at the building itself. The last value says where the position came from."""
    has = a_fix(lat, lon)
    if building:
        if has:
            return building, lat, lon, "phone"
        b = BY_NAME[building]
        return building, b["lat"], b["lon"], "building"
    if not has:
        return NOWHERE, None, None, "none"
    name, d = nearest(lat, lon)
    return (name if d <= OFF_CAMPUS_M else OFF_CAMPUS), lat, lon, "phone"


def registered(db: DB, code: str) -> bool:
    return db.one("SELECT 1 AS x FROM qr_codes WHERE code=?", (code,)) is not None


def progress(db: DB) -> dict:
    """How many of the printed flyers are logged: the numbered codes (001...) on the list."""
    r = db.one("SELECT COUNT(*) AS total, SUM(CASE WHEN placed_ts IS NOT NULL THEN 1 ELSE 0 END) AS logged FROM qr_codes "
               "WHERE code GLOB '[0-9][0-9][0-9]*' AND code NOT GLOB '*[^0-9]*'") or {}
    return {"logged": r.get("logged") or 0, "total": r.get("total") or DEFAULT_TOTAL}


def place(db: DB, code: str, building: str, lat, lon, accuracy, notes: str, photo: int | None = None, ref: str | None = None,
          replace: bool = False) -> tuple[str, dict | None]:
    """Write down where flyer `code` hangs. ('logged', row) | ('duplicate', row of the earlier placement) |
    ('unknown', None) for a code not on the list. A submission sent again (same ref) is 'logged' again, not a duplicate."""
    name, la, lo, _ = where(building, lat, lon)
    acc = round(float(accuracy), 1) if is_number(accuracy) and 0 <= accuracy < 1e6 else None
    t = time.time()
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            row = c.execute("SELECT * FROM qr_codes WHERE code=?", (code,)).fetchone()
            if row is None:
                c.execute("ROLLBACK")
                return "unknown", None
            row = dict(row)
            if row["placed_ts"] and not replace and not (ref and row.get("log_ref") == ref):
                c.execute("ROLLBACK")
                return "duplicate", row
            if replace and row.get("photo") and row.get("photo") != photo:
                c.execute("UPDATE qr_photos SET status='replaced' WHERE id=? AND status='logged'", (row["photo"],))
            c.execute("UPDATE qr_codes SET place=?, notes=?, lat=?, lon=?, accuracy=?, placed_ts=?, photo=?, log_ref=? WHERE code=?",
                      (name[:120], notes[:500], la, lo, acc, t, photo, ref, code))
            if photo is not None:
                c.execute("UPDATE qr_photos SET code=?, status='logged', read_code=NULL WHERE id=?", (code, photo))
            c.execute("COMMIT")
        except Exception:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
    return "logged", db.one("SELECT * FROM qr_codes WHERE code=?", (code,))


def unplace(db: DB, code: str) -> bool:
    """Take a flyer's placement back (it was logged by mistake). Its scans stay; its photo is kept as removed."""
    row = db.one("SELECT photo FROM qr_codes WHERE code=? AND placed_ts IS NOT NULL", (code,))
    if not row:
        return False
    db.run("UPDATE qr_codes SET place='', notes='', lat=NULL, lon=NULL, accuracy=NULL, placed_ts=NULL, photo=NULL, log_ref=NULL WHERE code=?", (code,))
    if row["photo"]:
        db.run("UPDATE qr_photos SET status='removed' WHERE id=?", (row["photo"],))
    return True


def said(row: dict) -> str:
    """'at <building>' for a confirmation line."""
    if row["place"] == NOWHERE or not row["place"]:
        return "with no location"
    return "off campus" if row["place"] == OFF_CAMPUS else f"at {row['place']}"


TZ = None                                          # the dashboard's time zone (set by rhweb/admin.py); None: the server's


def when(t: float | None) -> str:
    from datetime import datetime
    return datetime.fromtimestamp(t, TZ).strftime("%b %-d") if t else ""


# ---------------------------------------------------------------------- photos
def code_in(text: str, hosts: tuple[str, ...]) -> str | None:
    """The flyer number in what a QR code said: https://<one of our hosts>/q/NNN. Anything else is None."""
    u = urlsplit(str(text or "").strip())
    if u.scheme not in ("http", "https") or (hosts and u.netloc.lower() not in hosts):
        return None
    m = re.fullmatch(r"/q/([0-9]{1,6})/?", u.path)
    return number_of(m.group(1)) if m else None


def exif_fix(img) -> tuple[float, float] | None:
    """The GPS position a camera wrote into the photo, if it did."""
    try:
        gps = img.getexif().get_ifd(0x8825)

        def degrees(v, ref) -> float:
            d, m, s = (float(x) for x in v)
            return (d + m / 60 + s / 3600) * (-1 if str(ref).strip().upper() in ("S", "W") else 1)

        lat, lon = degrees(gps[2], gps.get(1, "N")), degrees(gps[4], gps.get(3, "E"))
    except Exception:                              # noqa: BLE001  no GPS block, or one that is not what the standard says
        return None
    return (lat, lon) if a_fix(lat, lon) else None


class NotAPhoto(ValueError):
    pass


def read_photo(raw: bytes, hosts: tuple[str, ...]) -> dict:
    """Open an uploaded photo: the flyer numbers found in it, its own GPS position, and the smaller copies that
    are kept (re-encoded, so nothing else the camera wrote into the file is stored)."""
    import zxingcpp
    from PIL import Image, ImageOps
    try:
        img = Image.open(io.BytesIO(raw))
        if img.format not in ("JPEG", "PNG", "WEBP", "MPO") or img.width * img.height > MAX_PIXELS:
            raise ValueError(img.format)
        fix = exif_fix(img)
        k = 2000 / max(img.size)
        if k < 1:
            img.draft("RGB", (int(img.width * k), int(img.height * k)))      # a JPEG is decoded at a fraction of its size
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception:                              # noqa: BLE001  whatever is wrong with the file, the answer is the same
        raise NotAPhoto("That file is not a photo this page can read (JPEG, PNG or WebP).") from None
    img.thumbnail((2000, 2000), Image.Resampling.BILINEAR)
    found: set[str] = set()
    small = img.copy()
    small.thumbnail((1200, 1200), Image.Resampling.BILINEAR)
    for attempt in (small, img, ImageOps.autocontrast(small.convert("L"))):       # a big, close code reads best small
        for hit in zxingcpp.read_barcodes(attempt, formats=zxingcpp.BarcodeFormat.QRCode):
            n = code_in(hit.text, hosts)
            if n:
                found.add(n)
        if found:
            break

    def jpeg(side: int, quality: int) -> bytes:
        im = img.copy()
        im.thumbnail((side, side))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=quality)
        return out.getvalue()

    return {"codes": sorted(found), "fix": fix, "jpeg": jpeg(PHOTO_SIDE, 80), "thumb": jpeg(THUMB_SIDE, 70)}


def save_photo(db: DB, folder: Path, raw: bytes, hosts: tuple[str, ...], typed: str | None, building: str, fix: tuple | None,
               note: str, ref: str | None) -> dict:
    """File one photo and, when it says (or was told) which flyer it is, log that flyer with it.
    Returns the answer the page shows."""
    if ref:
        old = db.one("SELECT * FROM qr_photos WHERE ref=?", (ref,))
        if old:                                    # the page sent this upload before and did not hear back
            return answer_for(db, old)
    got = read_photo(raw, hosts)
    if fix:
        lat, lon, acc, loc = fix[0], fix[1], fix[2], "phone"
    elif got["fix"]:
        lat, lon, acc, loc = got["fix"][0], got["fix"][1], None, "photo"
    else:
        lat, lon, acc, loc = None, None, None, "none"
    codes, read = got["codes"], None
    if len(codes) == 1:
        read = codes[0]
    if typed and read and typed != read:
        code, status = typed, "mismatch"
    else:
        code = read or typed
        status = "unreadable" if not code else "unknown" if not registered(db, code) else "pending"
    name = secrets.token_urlsafe(12)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        for suffix, data in ((".jpg", got["jpeg"]), (".t.jpg", got["thumb"])):
            f = folder / (name + suffix)
            f.touch(mode=0o600)
            f.write_bytes(data)
        try:
            pid = db.run("INSERT INTO qr_photos(ts, file, code, status, read_code, lat, lon, accuracy, loc, building, note, ref) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (time.time(), name, code, status, read if status == "mismatch" else None, lat, lon, acc, loc, building, note, ref))
        except sqlite3.IntegrityError:             # the same upload, sent twice at once: the other one is the answer
            old = db.one("SELECT * FROM qr_photos WHERE ref=?", (ref,)) if ref else None
            if not old:
                raise
            for suffix in (".jpg", ".t.jpg"):
                (folder / (name + suffix)).unlink(missing_ok=True)
            return answer_for(db, old)
    except Exception:                              # nothing half-saved: no files without a row
        for suffix in (".jpg", ".t.jpg"):
            (folder / (name + suffix)).unlink(missing_ok=True)
        raise
    if status == "pending":
        placed, _ = place(db, code, building, lat, lon, acc, note, photo=pid, ref=ref)
        if placed == "duplicate":
            db.run("UPDATE qr_photos SET status='duplicate' WHERE id=?", (pid,))
    out = answer_for(db, db.one("SELECT * FROM qr_photos WHERE id=?", (pid,)))
    out["read"] = read
    out["many"] = len(codes)
    return out


def assign(db: DB, pid: int, code: str, replace: bool) -> dict | None:
    """Give a waiting photo its flyer number (typed, or picked between typed and read), or let it replace the
    flyer's earlier placement. None when the photo is not waiting."""
    p = db.one("SELECT * FROM qr_photos WHERE id=?", (pid,))
    if not p or p["status"] not in PENDING:
        return None
    if not registered(db, code):
        db.run("UPDATE qr_photos SET code=?, status='unknown' WHERE id=?", (code, pid))
    else:
        building = p["building"] if p["building"] in BY_NAME else ""
        placed, _ = place(db, code, building, p["lat"], p["lon"], p["accuracy"], p["note"], photo=pid, replace=replace)
        if placed == "duplicate":
            db.run("UPDATE qr_photos SET code=?, status='duplicate' WHERE id=?", (code, pid))
    return answer_for(db, db.one("SELECT * FROM qr_photos WHERE id=?", (pid,)))


def discard(db: DB, folder: Path, pid: int) -> bool:
    p = db.one("SELECT * FROM qr_photos WHERE id=?", (pid,))
    if not p or p["status"] not in PENDING:
        return False
    db.run("DELETE FROM qr_photos WHERE id=?", (pid,))
    for suffix in (".jpg", ".t.jpg"):
        (folder / (p["file"] + suffix)).unlink(missing_ok=True)
    return True


def answer_for(db: DB, p: dict) -> dict:
    """What the page says about one photo."""
    code, status = p["code"], p["status"]
    out = {"status": status, "id": p["id"], "code": code, "loc": p["loc"]}
    if status == "logged":
        row = db.one("SELECT * FROM qr_codes WHERE code=?", (code,))
        out.update(building=row["place"] if row else "", message=f"Flyer {code} logged {said(row)}." if row else f"Flyer {code} logged.")
        if p["loc"] == "none":
            out["message"] += " No location came with it: pick the building and log it again to fix that."
    elif status == "duplicate":
        row = db.one("SELECT * FROM qr_codes WHERE code=?", (code,))
        out["message"] = (f"Flyer {code} was already logged {said(row)} on {when(row['placed_ts'])}. Replace it with this one, or discard."
                          if row and row["placed_ts"] else f"Flyer {code} is free again. Log it with this photo.")
    elif status == "mismatch":
        out.update(read=p["read_code"], message=f"The photo shows flyer {p['read_code']}, but {code} was typed. Which one is it?")
    elif status == "unknown":
        out["message"] = f"{code} is not one of the printed flyers. Type the number printed under the code."
    elif status == "unreadable":
        out["message"] = "The code could not be read in this photo. Type the number printed under it (No. ...)."
    else:
        out["message"] = f"Photo {status}."
    return out


def pending(db: DB) -> list[dict]:
    rows = db.all(f"SELECT * FROM qr_photos WHERE status IN ({','.join('?' * len(PENDING))}) ORDER BY id DESC LIMIT 50", PENDING)
    return [answer_for(db, r) for r in rows]


def recent(db: DB, k: int = 10) -> list[dict]:
    return db.all("SELECT code, place, lat, lon, notes, placed_ts, photo FROM qr_codes WHERE placed_ts IS NOT NULL ORDER BY placed_ts DESC LIMIT ?", (k,))


def ranking(db: DB) -> dict:
    """Per building: flyers hung there, scans and different phones (link previews and crawlers left out), best
    first; and every placed flyer with its scans, for the map."""
    flyers = db.all("SELECT c.code, c.place, c.lat, c.lon, c.placed_ts, COUNT(s.id) AS scans, COUNT(DISTINCT s.visitor) AS phones "
                    "FROM qr_codes c LEFT JOIN qr_scans s ON s.code=c.code AND s.bot=0 WHERE c.placed_ts IS NOT NULL GROUP BY c.code")
    phones = db.all("SELECT c.place, COUNT(DISTINCT s.visitor) AS phones FROM qr_codes c JOIN qr_scans s ON s.code=c.code AND s.bot=0 "
                    "WHERE c.placed_ts IS NOT NULL GROUP BY c.place")
    by = {}
    for f in flyers:
        b = by.setdefault(f["place"], {"building": f["place"], "flyers": 0, "scans": 0, "codes": []})
        b["flyers"] += 1
        b["scans"] += f["scans"]
        b["codes"].append(f["code"])
    for p in phones:
        if p["place"] in by:
            by[p["place"]]["phones"] = p["phones"]
    rows = sorted(by.values(), key=lambda b: (-b.get("phones", 0), -b["scans"], -b["flyers"], b["building"]))
    for b in rows:
        b.setdefault("phones", 0)
        b["codes"] = sorted(b["codes"])
    flyers.sort(key=lambda f: (-f["scans"], f["code"]))
    return {"buildings": rows, "flyers": flyers}
