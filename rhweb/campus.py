"""Campus marketing analytics (internal). Numbered QR codes hang around campus; each one opens
/q/<n> (or any page with ?src=q<n>). A scan is logged per code with a timestamp and a random
per-browser id kept in the session cookie: no IP address, no user agent, no account. A new account or
a new study in a session that came in through a code is logged as a conversion for that code.

/campus (marking where each code hangs) and /campus/stats are reachable only with the campus key
(secrets.json, `campus_key`); without it they answer 404. docs/CAMPUS.md has the how-to."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
import sqlite3
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import security
from .db import DB, now

HERE = Path(__file__).resolve().parent
MAX_N = 999
SCAN_WINDOW_S = 30 * 60            # the same browser scanning the same code again within this counts once
MAX_SCANS_PER_HOUR = 3000          # past this nothing more is logged for the hour: a flood cannot fill the shared database
MAX_DAYS = 3650
SRC = re.compile(r"q0*(\d{1,3})")
# link previews and crawlers fetch the address without anyone standing at the poster (checked, never stored)
BOT = re.compile(r"bot|crawl|spider|preview|facebookexternalhit|slack|whatsapp|telegram|discord|curl|wget|python|httpx|"
                 r"go-http|headless|lighthouse|monitor", re.IGNORECASE)
SESSION_KEYS = ("cv", "src", "campus")      # visitor id, last code scanned, campus pages unlocked: these outlive a logout

BUILDINGS: list[dict] = json.loads((HERE / "campus_buildings.json").read_text())
_BY_NAME = {b["name"]: b for b in BUILDINGS}


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(a))


def nearest(lat: float, lon: float, k: int = 5) -> list[dict]:
    """The k closest buildings of the list, closest first, each with its distance in metres."""
    ranked = sorted(({"name": b["name"], "distance_m": round(distance_m(lat, lon, b["lat"], b["lon"]))} for b in BUILDINGS),
                    key=lambda b: b["distance_m"])
    return ranked[:k]


def parse_code(text: str | None) -> int | None:
    """'12', '012' or 'q012' -> 12; anything else -> None."""
    t = (text or "").strip().lower()
    m = SRC.fullmatch(t) or (re.fullmatch(r"0*(\d{1,3})", t))
    n = int(m.group(1)) if m else 0
    return n if 1 <= n <= MAX_N else None


def code_label(n: int) -> str:
    return f"{n:03d}"


# ---------------------------------------------------------------------- tracking
def _ago(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds))


def key_mark(key: str) -> str:
    """What an unlocked session carries: tied to the key, so changing the key locks every browser out."""
    return hashlib.sha256(("campus:" + key).encode()).hexdigest()[:24]


def record_scan(request: Request, db: DB, n: int) -> bool:
    """Log a scan of code n for this browser session. False when it was not counted (a crawler, the
    owner's own campus session, or a repeat within the window)."""
    if BOT.search(request.headers.get("user-agent") or "") or not request.headers.get("user-agent"):
        return False
    if request.session.get("campus"):          # the person hanging the posters tests them: not a visitor
        return False
    visitor = request.session.get("cv")
    if not visitor:
        visitor = request.session["cv"] = secrets.token_urlsafe(9)
    request.session["src"] = n                 # last code scanned gets the credit for what this session does next
    since = _ago(SCAN_WINDOW_S)
    if db.one("SELECT 1 AS x FROM campus_events WHERE n=? AND kind='scan' AND visitor=? AND ts>=?", (n, visitor, since)):
        return False                           # the same browser again: not counted, and not charged to its address either
    budget = getattr(request.app.state, "scan_budget", None)   # per address, in memory, hashed: no address is stored
    if budget is not None and not budget.allow(security.client_ip(request)):      # a script inventing visitors from one address
        return False
    if db.one("SELECT COUNT(*) AS c FROM campus_events WHERE kind='scan' AND ts>=?", (_ago(3600),))["c"] >= MAX_SCANS_PER_HOUR:
        return False
    with db.conn() as c:                       # one statement: two requests at once from one browser count once
        cur = c.execute("INSERT INTO campus_events(ts, n, kind, visitor) SELECT ?,?,'scan',? WHERE NOT EXISTS "
                        "(SELECT 1 FROM campus_events WHERE n=? AND kind='scan' AND visitor=? AND ts>=?)",
                        (now(), n, visitor, n, visitor, since))
        return cur.rowcount == 1


def record_conversion(request: Request, db: DB, kind: str) -> None:
    """A signup or a first study in a session that arrived through a code: once per browser and code."""
    n, visitor = request.session.get("src"), request.session.get("cv")
    if kind not in ("signup", "study") or not isinstance(n, int) or not visitor:
        return
    try:
        if not db.one("SELECT id FROM campus_events WHERE n=? AND kind=? AND visitor=?", (n, kind, visitor)):
            db.run("INSERT INTO campus_events(ts, n, kind, visitor) VALUES (?,?,?,?)", (now(), n, kind, visitor))
    except sqlite3.Error:                      # counting never gets in the way of signing in or starting a study
        pass


def track_src(request: Request) -> None:
    """App-wide dependency: a page opened with ?src=q012 counts as a scan of code 12."""
    src = request.query_params.get("src")
    if src and request.method == "GET" and not request.url.path.startswith(("/campus", "/q/", "/api/", "/static/")):
        m = SRC.fullmatch(src.strip().lower())
        if m and 1 <= int(m.group(1)) <= MAX_N:
            try:
                record_scan(request, request.app.state.db, int(m.group(1)))
            except sqlite3.Error:              # the page still opens when the counter cannot write
                pass


# ---------------------------------------------------------------------- numbers
def stats(db: DB, days: int = 0) -> dict:
    """Per code and per building: scans, unique visitors, signups, studies, conversion rate; best first."""
    where, args = "", ()
    days = max(0, min(int(days), MAX_DAYS))
    if days > 0:
        where, args = " WHERE ts>=?", (_ago(days * 86400),)
    events = db.all(f"SELECT n, kind, visitor, ts FROM campus_events{where}", args)
    placed = {p["n"]: p for p in db.all("SELECT * FROM campus_placements")}

    def blank() -> dict:
        return {"scans": 0, "last_scan": None, "_v": set(), "_s": set(), "_p": set()}

    per_n: dict[int, dict] = {n: blank() for n in placed}
    for e in events:
        r = per_n.setdefault(e["n"], blank())
        if e["kind"] == "scan":
            r["scans"] += 1
            r["_v"].add(e["visitor"])
            r["last_scan"] = max(r["last_scan"] or "", e["ts"])
        elif e["kind"] == "signup":
            r["_s"].add(e["visitor"])
        elif e["kind"] == "study":
            r["_p"].add(e["visitor"])

    def close(r: dict) -> dict:
        v, sg = len(r["_v"]), len(r["_s"])
        out = {k: x for k, x in r.items() if not k.startswith("_")}
        out.update(visitors=v, signups=sg, studies=len(r["_p"]), conversion=round(min(1.0, sg / v), 4) if v else 0.0)
        return out

    def rank(rows: list[dict]) -> list[dict]:
        return sorted(rows, key=lambda r: (-r["signups"], -r["visitors"], -r["scans"], r.get("n", 0), r.get("building") or ""))

    placements, by_building = [], {}
    for n, r in per_n.items():
        p = placed.get(n)
        building = p["building"] if p else None
        placements.append({"n": n, "code": code_label(n), "placed": bool(p), "building": building,
                           "label": p["label"] if p else "", "notes": p["notes"] if p else "",
                           "lat": p["lat"] if p else None, "lon": p["lon"] if p else None, **close(r)})
        if building:
            b = by_building.setdefault(building, {**blank(), "building": building, "codes": []})
            b["codes"].append(n)
            b["scans"] += r["scans"]
            b["last_scan"] = max(b["last_scan"] or "", r["last_scan"] or "") or None
            for k in ("_v", "_s", "_p"):
                b[k] |= r[k]
    buildings = rank([{**close(b), "codes": sorted(b["codes"])} for b in by_building.values()])
    placements = rank(placements)
    return {"days": days, "generated": now(), "placements": placements, "buildings": buildings,
            "totals": {"scans": sum(p["scans"] for p in placements), "visitors": len({e["visitor"] for e in events if e["kind"] == "scan"}),
                       "signups": len({e["visitor"] for e in events if e["kind"] == "signup"}),
                       "placed": len(placed), "buildings": len(buildings)}}


def map_points(placements: list[dict], width: int = 340, height: int = 300, pad: int = 26) -> dict:
    """Project the placed codes onto a small SVG canvas (north up, metres kept in proportion)."""
    pts = [p for p in placements if p["lat"] is not None and p["lon"] is not None]
    if not pts:
        return {"w": width, "h": height, "points": []}
    lat0 = sum(p["lat"] for p in pts) / len(pts)
    xs = [p["lon"] * math.cos(math.radians(lat0)) for p in pts]
    ys = [p["lat"] for p in pts]
    span = max(max(xs) - min(xs), max(ys) - min(ys), 0.0009)       # at least ~100 m across, so one point sits in the middle
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    scale = (min(width, height) - 2 * pad) / span
    top = max(p["scans"] for p in pts) or 1
    return {"w": width, "h": height, "points": [
        {"n": p["n"], "code": p["code"], "building": p["building"], "scans": p["scans"], "signups": p["signups"],
         "x": round(width / 2 + (x - cx) * scale, 1), "y": round(height / 2 - (y - cy) * scale, 1),
         "r": round(7 + 13 * math.sqrt(p["scans"] / top), 1)} for p, x, y in zip(pts, xs, ys)]}


# ---------------------------------------------------------------------- pages
def build_router(s, db: DB, json_body, base_url) -> APIRouter:
    r = APIRouter(include_in_schema=False)
    tpl = Jinja2Templates(directory=str(HERE / "templates"))

    def scan_base(request: Request) -> str:
        return s.campus_base or base_url(request)

    def guard(request: Request) -> None:
        mark = request.session.get("campus")
        if not s.campus_key or not isinstance(mark, str) or not hmac.compare_digest(mark, key_mark(s.campus_key)):
            raise HTTPException(404, "Not found.")

    def scanned(request: Request, code: str | None) -> RedirectResponse:
        n = parse_code(code)
        if n:
            try:
                record_scan(request, db, n)
            except sqlite3.Error:
                pass
        return RedirectResponse("/", status_code=303, headers={"Cache-Control": "no-store"})

    @r.get("/q/{code}")
    def q_path(request: Request, code: str):
        return scanned(request, code)

    @r.get("/q/")
    @r.get("/q")
    def q_query(request: Request, c: str = ""):
        return scanned(request, c or request.url.query)       # /q/?c=012 and the bare /q/?012

    @r.get("/campus", response_class=HTMLResponse)
    def campus_page(request: Request, key: str = ""):
        if key:
            if not s.campus_key or not hmac.compare_digest(key.encode(), s.campus_key.encode()):
                security.audit("campus_key_wrong", request)
                raise HTTPException(404, "Not found.")
            request.session["campus"] = key_mark(s.campus_key)
            return RedirectResponse("/campus", status_code=303)      # the key does not stay in the address bar
        guard(request)
        placed = db.all("SELECT * FROM campus_placements ORDER BY n")
        return tpl.TemplateResponse(request, "campus.html", {
            "brand": s.brand, "placed": placed, "next_n": next((i for i in range(1, MAX_N + 1) if i not in {p["n"] for p in placed}), 1),
            "buildings": [b["name"] for b in BUILDINGS], "scan_base": scan_base(request)},
            headers={"Cache-Control": "no-store"})

    @r.get("/campus/stats", response_class=HTMLResponse)
    def campus_stats(request: Request, days: int = 0):
        guard(request)
        st = stats(db, days)
        return tpl.TemplateResponse(request, "campus_stats.html", {"brand": s.brand, "st": st, "map": map_points(st["placements"])},
                                    headers={"Cache-Control": "no-store"})

    @r.get("/campus/data.json")
    def campus_data(request: Request, days: int = 0):
        guard(request)
        return JSONResponse({"placements": db.all("SELECT * FROM campus_placements ORDER BY n"), "stats": stats(db, days)},
                            headers={"Cache-Control": "no-store"})

    @r.post("/campus/api/place")
    async def campus_place(request: Request):
        guard(request)
        b = await json_body(request)
        n = parse_code(str(b.get("n", "")))
        if not n:
            raise HTTPException(400, f"Give a code number from 1 to {MAX_N}.")
        lat, lon, acc = b.get("lat"), b.get("lon"), b.get("accuracy")
        def number(x) -> bool:
            return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)

        has_fix = number(lat) and number(lon) and -90 <= lat <= 90 and -180 <= lon <= 180
        near = nearest(lat, lon) if has_fix else []
        building = str(b.get("building") or "").strip()
        if building and building not in _BY_NAME:
            raise HTTPException(400, "That building is not on the list.")
        if not building and not near:
            raise HTTPException(400, "No location and no building: allow location for this page, or pick the building.")
        chosen = building or near[0]["name"]
        if not has_fix:                                  # picked by hand: file it at the building itself
            lat, lon, acc = _BY_NAME[chosen]["lat"], _BY_NAME[chosen]["lon"], None
        dist = round(distance_m(lat, lon, _BY_NAME[chosen]["lat"], _BY_NAME[chosen]["lon"]))
        t = now()
        db.run("INSERT INTO campus_placements(n, lat, lon, accuracy_m, building, distance_m, label, notes, placed, updated) "
               "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(n) DO UPDATE SET lat=excluded.lat, lon=excluded.lon, "
               "accuracy_m=excluded.accuracy_m, building=excluded.building, distance_m=excluded.distance_m, label=excluded.label, "
               "notes=excluded.notes, updated=excluded.updated",
               (n, lat, lon, float(acc) if number(acc) and 0 <= acc < 1e6 else None, chosen, dist,
                str(b.get("label") or "").strip()[:120], str(b.get("notes") or "").strip()[:1000], t, t))
        return {"placement": db.one("SELECT * FROM campus_placements WHERE n=?", (n,)), "nearest": near,
                "url": f"{scan_base(request)}/q/?c={code_label(n)}"}

    @r.post("/campus/api/remove")
    async def campus_remove(request: Request):
        guard(request)
        n = parse_code(str((await json_body(request)).get("n", "")))
        if not n:
            raise HTTPException(400, "Which code?")
        db.run("DELETE FROM campus_placements WHERE n=?", (n,))       # its scans stay in the log
        return {"removed": n}

    return r
