"""The evening's invitations. Once a day, at RH_INVITE_HOUR in the owner's time zone (19:00 Eastern unless
set otherwise), everyone who asked for an invitation and has none yet is sent one, and the owner gets a note
saying how many went out and to whom.

Nothing is sent twice. A day's run is one row in `invite_runs`, and only the caller whose INSERT made the
row does the run; each address is taken with `invites.claim` (one UPDATE) before its mail goes out and is
marked invited after. A mail that fails leaves its request waiting for the next run. The clock is asked
again every half minute by a thread of the server, and what is due is read from the database: a restart
at any moment loses nothing, and a server that was down at the hour does the run when it is back.

The owner can pause it, and can send to everyone waiting at once, from the dashboard."""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta

from . import invites, security
from .db import DB

log = logging.getLogger("rhweb.invitejob")
SCHEMA = """
CREATE TABLE IF NOT EXISTS invite_runs (           -- one row per run of the invitations
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  day TEXT NOT NULL,                               -- the day it belongs to, in the owner's time zone
  kind TEXT NOT NULL,                              -- auto (the evening's) | manual (the owner pressed the button)
  started REAL NOT NULL, finished REAL,
  sent INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0, told INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS invite_runs_auto ON invite_runs(day) WHERE kind='auto';     -- one evening run a day, whoever asks
CREATE TABLE IF NOT EXISTS invite_log (            -- every invitation mail that was tried
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL, email TEXT NOT NULL, how TEXT NOT NULL,     -- how: auto | manual | owner (one request, by hand)
  ok INTEGER NOT NULL, run_id INTEGER
);
CREATE INDEX IF NOT EXISTS invite_log_ts ON invite_log(ts);
CREATE TABLE IF NOT EXISTS site_flags (key TEXT PRIMARY KEY, value TEXT NOT NULL, ts REAL NOT NULL);
"""
MOST = 500                                         # invitations one run sends at most; the rest wait for the next


def ensure(db: DB) -> None:
    with db.conn() as c:
        c.executescript(SCHEMA)


def paused(db: DB) -> bool:
    row = db.one("SELECT value FROM site_flags WHERE key='invites_paused'")
    return bool(row and row["value"] == "1")


def set_paused(db: DB, on: bool) -> None:
    db.run("INSERT INTO site_flags(key, value, ts) VALUES ('invites_paused', ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, ts=excluded.ts",
           ("1" if on else "0", time.time()))


def due(now: datetime, hour: int) -> tuple[str, datetime]:
    """The latest hour of invitations that has come: its day, and the moment itself. `now` carries the time
    zone, so a day is the owner's day and the hour is the same on both sides of a clock change."""
    at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if at > now:
        at = (now - timedelta(days=1)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return at.date().isoformat(), at


def following(now: datetime, hour: int) -> datetime:
    """The next hour of invitations after `now`."""
    at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return at if at > now else (now + timedelta(days=1)).replace(hour=hour, minute=0, second=0, microsecond=0)


def when_text(now: datetime, hour: int) -> str:
    """"tonight at 7:00 PM Eastern", for the owner's note about a request."""
    at = following(now, hour)
    clock = at.strftime("%I:%M %p").lstrip("0")
    zone = "Eastern" if str(getattr(now.tzinfo, "key", "")) == "America/New_York" else (at.tzname() or "")
    return f"{'today' if at.date() == now.date() else 'tomorrow'} at {clock} {zone}".strip()


def waiting(db: DB, t: float | None = None) -> list[dict]:
    """The requests with no invitation yet, oldest first. Codes the owner made to hand out are not requests."""
    t = time.time() if t is None else t
    return db.all(f"SELECT id, email, idea, ts, source FROM access_requests WHERE {invites.WAITING} AND email NOT LIKE '%@codes.invalid' ORDER BY ts",
                  (t - invites.SENDING_S,))


def send_one(db: DB, mailer, s, email: str, how: str, run_id: int | None = None) -> bool:
    """Send one address its invitation link. False (and the request waits again) when it was taken by someone
    else at this moment or the mail did not go out. The link is recorded only for a mail the provider took."""
    if not s.public_url or not mailer.enabled or not invites.claim(db, email):
        return False
    token = invites.new_link()
    ok = False
    try:
        ok = bool(mailer.send(email, *invites.invitation_link(s.brand, f"{s.public_url}/i/{token}", s.public_url), invitation=True))
    finally:
        if ok:
            invites.issue_link(db, email, token)
        else:
            invites.release(db, email)
        db.run("INSERT INTO invite_log(ts, email, how, ok, run_id) VALUES (?,?,?,?,?)", (time.time(), email, how, 1 if ok else 0, run_id))
    return ok


def send_chosen(db: DB, mailer, s, emails: list[str], how: str = "owner") -> dict:
    """The owner's own sends from the dashboard: one address, or the ones ticked. The same invitation, and the
    same rules, as the evening's run: only a request that is still waiting is sent to, at most MOST at a time,
    and never one that was invited already, by hand or by the evening (no second mail, even from a second tab or
    a double tap at the same moment: `invites.claim` lets one caller through). Every address lands in one list:
    sent, already (invited before: no mail), busy (another send has it right now), failed (the mail did not go
    out; it waits as before) or gone (not a request that is waiting)."""
    out = {"sent": [], "already": [], "busy": [], "failed": [], "gone": []}
    seen = set()
    for email in emails[:MOST]:
        if email in seen:
            continue
        seen.add(email)
        row = db.one("SELECT status, invited_ts FROM access_requests WHERE email=? AND email NOT LIKE '%@codes.invalid'", (email,))
        st = (row or {}).get("status") or "pending"
        if not row:
            out["gone"].append({"email": email})
        elif st in ("invited", "redeemed"):
            out["already"].append({"email": email, "ts": row["invited_ts"]})
        elif send_one(db, mailer, s, email, how):
            out["sent"].append({"email": email, "ts": (db.one("SELECT invited_ts FROM access_requests WHERE email=?", (email,)) or {}).get("invited_ts")})
        else:
            now = db.one("SELECT status, invited_ts FROM access_requests WHERE email=?", (email,)) or {}
            if now.get("status") in ("invited", "redeemed"):
                out["already"].append({"email": email, "ts": now.get("invited_ts")})
            elif now.get("status") == "sending":
                out["busy"].append({"email": email})
            else:
                out["failed"].append({"email": email})
    return out


STALE_S = 600                                      # a run that began this long ago and never finished was cut off (a restart)


def run(db: DB, mailer, s, day: str, kind: str = "auto") -> dict | None:
    """One run: everyone waiting gets their invitation, then the owner is told. None when this evening's run
    already exists (another caller has it, or it is done): then nothing is sent here."""
    with db.conn() as c:
        cur = c.execute("INSERT OR IGNORE INTO invite_runs(day, kind, started) VALUES (?,?,?)", (day, kind, time.time()))
        if cur.rowcount != 1:
            return None
        run_id = cur.lastrowid
    return _carry_out(db, mailer, s, run_id, day, kind)


def _carry_out(db: DB, mailer, s, run_id: int, day: str, kind: str) -> dict:
    sent, failed = [], []
    for row in waiting(db)[:MOST]:
        (sent if send_one(db, mailer, s, row["email"], kind, run_id) else failed).append(row["email"])
    left = len(waiting(db))
    # the note names everyone this run reached, also those it reached before it was cut off and taken up again
    sent = [r["email"] for r in db.all("SELECT email FROM invite_log WHERE run_id=? AND ok=1 ORDER BY id", (run_id,))]
    told = 0
    if (sent or failed) and mailer.enabled and mailer.owner:
        nice = datetime.strptime(day, "%Y-%m-%d").strftime("%b %d, %Y").replace(" 0", " ")
        told = 1 if mailer.send(mailer.owner, *invites.summary(s.brand, nice, sent, failed, left)) else 0
    db.run("UPDATE invite_runs SET finished=?, sent=?, failed=?, told=? WHERE id=?", (time.time(), len(sent), len(failed), told, run_id))
    security.audit("invitations_run", None, kind=kind, day=day, sent=len(sent), failed=len(failed))
    return {"id": run_id, "day": day, "kind": kind, "sent": sent, "failed": failed, "left": left, "told": bool(told)}


def tick(db: DB, mailer, s, tz, now: datetime | None = None) -> dict | None:
    """Do the evening's run if its hour has come and it has not been done. Called every half minute; cheap when
    there is nothing to do. With mail off the hour passes, and an hour that passed while the owner had it paused
    stays passed: those waiting are sent to at the next hour, or when the owner presses the button. A run that a
    restart cut off is taken up again: whoever it had not reached is still waiting, and nobody is sent to twice."""
    if not s.invite_auto or not mailer.enabled or not s.public_url or paused(db):
        return None
    now = now or datetime.now(tz)
    day, at = due(now, s.invite_hour)
    row = db.one("SELECT id, started, finished FROM invite_runs WHERE day=? AND kind='auto'", (day,))
    if row:
        if row["finished"] is None and row["started"] < time.time() - STALE_S and \
                db.changed("UPDATE invite_runs SET started=? WHERE id=? AND finished IS NULL AND started=?", (time.time(), row["id"], row["started"])) == 1:
            return _carry_out(db, mailer, s, row["id"], day, "auto")
        return None
    switched = db.one("SELECT ts FROM site_flags WHERE key='invites_paused'")
    if switched and switched["ts"] > at.timestamp():        # paused over the hour, and switched back on after it
        return None
    return run(db, mailer, s, day, "auto")


def status(db: DB, mailer, s, tz, now: datetime | None = None) -> dict:
    """What the dashboard shows: whether it is on, when it runs next, the last runs, the latest mails."""
    now = now or datetime.now(tz)
    on = bool(s.invite_auto and mailer.enabled and s.public_url)
    return {"configured": bool(s.invite_auto), "mail": bool(mailer.enabled and s.public_url), "paused": paused(db), "on": on and not paused(db),
            "hour": s.invite_hour, "next": following(now, s.invite_hour).timestamp(), "waiting": len(waiting(db)),
            "runs": db.all("SELECT day, kind, started, finished, sent, failed, told FROM invite_runs ORDER BY id DESC LIMIT 14"),
            "log": db.all("SELECT ts, email, how, ok FROM invite_log ORDER BY id DESC LIMIT 100")}


class Clock(threading.Thread):
    """Asks `tick` every half minute for as long as the server runs."""

    def __init__(self, db: DB, mailer, s, tz, every: float = 30.0):
        super().__init__(name="invitations", daemon=True)
        self.args, self.every, self.stop = (db, mailer, s, tz), every, threading.Event()

    def run(self) -> None:
        while not self.stop.wait(self.every):
            try:
                tick(*self.args)
            except Exception:                      # the next half minute tries again; the run row says what was done
                log.exception("the evening's invitations failed")
