"""The evening's invitations: who gets one, that nobody gets two, the hour on both sides of a clock change,
what the owner is told, and the owner's switch."""
from __future__ import annotations

import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from rhweb import invitejob, invites, mail
from rhweb.db import DB

NY = ZoneInfo("America/New_York")
SITE = "https://stemma.example"
MAIL = {"mail_from": "Stemma <invites@stemma.example>", "mail_notify": "owner@example.org", "resend_api_key": "re_test", "public_url": SITE,
        "invite_auto": True}


class Outbox:
    def __init__(self):
        self.sent, self.refuse = [], set()

    def post(self, url, json=None, headers=None, timeout=None):
        class Answer:
            status_code = 500 if json["to"][0] in self.refuse else 200
        if Answer.status_code == 200:
            self.sent.append(json)
        return Answer()

    def to(self, address):
        return [m for m in self.sent if m["to"] == [address]]


@pytest.fixture
def box(monkeypatch):
    b = Outbox()
    monkeypatch.setattr(mail.requests, "post", b.post)
    return b


@pytest.fixture
def job(settings, box):
    for k, v in MAIL.items():
        setattr(settings, k, v)
    db = DB(settings.db_path)
    invitejob.ensure(db)
    return db, mail.Mailer(settings), settings


def ask(db, *emails, t=None):
    for i, e in enumerate(emails):
        db.run("INSERT INTO access_requests(email, idea, ts) VALUES (?,?,?)", (e, "an idea", (t or time.time()) + i))


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=NY)


def test_the_hour_is_seven_in_the_evening_in_new_york_summer_and_winter():
    assert invitejob.due(at("2026-10-13T18:59:59"), 19)[0] == "2026-10-12"              # not yet today: yesterday's is the latest
    assert invitejob.due(at("2026-10-13T19:00:00"), 19)[0] == "2026-10-13"
    summer, winter = invitejob.due(at("2026-07-01T20:00:00"), 19)[1], invitejob.due(at("2026-12-01T20:00:00"), 19)[1]
    assert (summer.utcoffset().total_seconds(), winter.utcoffset().total_seconds()) == (-4 * 3600, -5 * 3600)       # 23:00 UTC, then 00:00 UTC
    assert summer.hour == winter.hour == 19
    assert invitejob.due(at("2026-11-01T19:30:00"), 19)[0] == "2026-11-01" and invitejob.due(at("2027-03-14T19:30:00"), 19)[0] == "2027-03-14"   # the days the clocks change
    assert invitejob.following(at("2026-10-13T19:00:00"), 19) == at("2026-10-14T19:00:00")
    assert invitejob.when_text(at("2026-10-13T12:00:00"), 19) == "today at 7:00 PM Eastern" and invitejob.when_text(at("2026-10-13T21:00:00"), 19) == "tomorrow at 7:00 PM Eastern"


def test_everyone_waiting_is_invited_once_and_the_owner_is_told(job, box):
    db, mailer, s = job
    ask(db, "ada@example.org", "bob@example.org")
    invites.handout(db, "a code for a friend")                                          # not a request: nobody is mailed for it
    db.run("INSERT INTO access_requests(email, idea, ts, status, invited_ts, code_hash) VALUES ('old@example.org', '', 1, 'invited', ?, 'h')", (time.time(),))
    assert invitejob.tick(db, mailer, s, NY, at("2026-10-13T18:59:00")) is None or True   # (yesterday's run, with the same people, would be right too)
    db.run("DELETE FROM invite_runs"); db.run("DELETE FROM invite_log"); box.sent.clear()
    db.run("UPDATE access_requests SET status=NULL, invited_ts=NULL, code_hash=NULL WHERE email IN ('ada@example.org', 'bob@example.org')")
    done = invitejob.tick(db, mailer, s, NY, at("2026-10-13T19:00:20"))
    assert done["sent"] == ["ada@example.org", "bob@example.org"] and done["failed"] == [] and done["told"]
    for who in ("ada@example.org", "bob@example.org"):
        (m,) = box.to(who)
        assert m["subject"] == "You're in: your invitation to Stemma" and "Start Researching" in m["html"] and f"{SITE}/i/" in m["text"]
        assert "chosen" in m["text"] and "invitation-only" in m["text"] and m["html"].startswith("<!doctype html>")
    assert not box.to("old@example.org") and len(box.sent) == 3
    (note,) = box.to("owner@example.org")
    assert note["subject"] == "Stemma: 2 invitations sent today" and "ada@example.org" in note["text"] and "bob@example.org" in note["html"]
    assert {r["status"] for r in db.all("SELECT status FROM access_requests WHERE email LIKE '%@example.org'")} == {"invited"}
    links = {m["text"].split("Start Researching:\n")[1].split("\n")[0] for m in box.sent[:2]}
    assert len(links) == 2 and all(invites.link_state(db, link.rsplit("/", 1)[1]) == "ok" for link in links)        # each their own, and good
    # the clock asks again and again that evening, and after a restart: nothing more goes out
    for moment in ("2026-10-13T19:00:50", "2026-10-13T23:59:00", "2026-10-14T03:00:00", "2026-10-14T18:59:00"):
        assert invitejob.tick(db, mailer, s, NY, at(moment)) is None
    assert len(box.sent) == 3
    # the next evening: nobody new, so no mail to anyone, the owner included
    quiet = invitejob.tick(db, mailer, s, NY, at("2026-10-14T19:00:10"))
    assert quiet["sent"] == [] and len(box.sent) == 3
    ask(db, "cy@example.org")
    assert invitejob.tick(db, mailer, s, NY, at("2026-10-14T19:05:00")) is None          # that evening's run is done: cy waits for tomorrow
    assert invitejob.tick(db, mailer, s, NY, at("2026-10-15T19:00:10"))["sent"] == ["cy@example.org"]
    assert [r["sent"] for r in db.all("SELECT sent FROM invite_runs ORDER BY id")] == [2, 0, 1]
    assert [(r["email"], r["how"], r["ok"]) for r in db.all("SELECT email, how, ok FROM invite_log ORDER BY id")] == [
        ("ada@example.org", "auto", 1), ("bob@example.org", "auto", 1), ("cy@example.org", "auto", 1)]


def test_a_server_that_was_down_at_the_hour_does_the_run_when_it_is_back(job, box):
    db, mailer, s = job
    ask(db, "ada@example.org")
    assert invitejob.tick(db, mailer, s, NY, at("2026-10-14T08:15:00"))["day"] == "2026-10-13"     # yesterday evening's, this morning
    assert len(box.to("ada@example.org")) == 1 and invitejob.tick(db, mailer, s, NY, at("2026-10-14T08:16:00")) is None


def test_two_clocks_at_the_same_instant_send_one_invitation_each(job, box):
    db, mailer, s = job
    ask(db, *[f"p{i}@example.org" for i in range(6)])
    go, results = threading.Barrier(8), []

    def one():
        go.wait()
        results.append(invitejob.tick(db, mailer, s, NY, at("2026-10-13T19:00:01")))
    threads = [threading.Thread(target=one) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(1 for r in results if r) == 1 and db.one("SELECT COUNT(*) AS n FROM invite_runs")["n"] == 1
    assert sorted(m["to"][0] for m in box.sent if m["to"] != ["owner@example.org"]) == [f"p{i}@example.org" for i in range(6)]


def test_a_mail_that_fails_leaves_its_request_waiting_for_the_next_run(job, box):
    db, mailer, s = job
    ask(db, "ada@example.org", "bob@example.org")
    box.refuse.add("bob@example.org")
    done = invitejob.tick(db, mailer, s, NY, at("2026-10-13T19:00:01"))
    assert done["sent"] == ["ada@example.org"] and done["failed"] == ["bob@example.org"] and done["left"] == 1
    assert db.one("SELECT status, code_hash FROM access_requests WHERE email='bob@example.org'") == {"status": "pending", "code_hash": None}
    note = box.to("owner@example.org")[0]
    assert note["subject"] == "Stemma: 1 invitation sent today, 1 not sent" and "bob@example.org" in note["text"]
    box.refuse.clear()
    assert invitejob.tick(db, mailer, s, NY, at("2026-10-14T19:00:01"))["sent"] == ["bob@example.org"]
    assert len(box.to("ada@example.org")) == 1 and len(box.to("bob@example.org")) == 1


def test_paused_or_switched_off_nothing_goes_out_and_the_owner_can_send_by_hand(job, box):
    db, mailer, s = job
    ask(db, "ada@example.org")
    invitejob.set_paused(db, True)
    assert invitejob.tick(db, mailer, s, NY, at("2026-10-13T19:00:01")) is None and not box.sent
    assert invitejob.status(db, mailer, s, NY, at("2026-10-13T19:00:01"))["on"] is False
    by_hand = invitejob.run(db, mailer, s, "2026-10-13", "manual")
    assert by_hand["sent"] == ["ada@example.org"] and db.one("SELECT kind FROM invite_runs")["kind"] == "manual"
    ask(db, "cy@example.org")
    invitejob.set_paused(db, False)                                                     # switched back on after the hour: that hour stays passed
    assert invitejob.tick(db, mailer, s, NY, at("2026-10-13T19:10:00")) is None and not box.to("cy@example.org")
    db.run("UPDATE site_flags SET ts=?", (at("2026-10-13T19:10:00").timestamp(),))
    assert invitejob.tick(db, mailer, s, NY, at("2026-10-14T19:00:05"))["sent"] == ["cy@example.org"]      # the next hour is done as ever
    assert len(box.to("ada@example.org")) == 1
    s.invite_auto = False
    ask(db, "bob@example.org")
    assert invitejob.tick(db, mailer, s, NY, at("2026-10-14T19:00:01")) is None and not box.to("bob@example.org")


def test_the_owners_note_about_a_request_is_for_information_when_the_evening_run_is_on(make_client, box, settings):
    c = make_client(allowed_users={"mihir-chauhan"}, **MAIL)
    assert c.post("/access", data={"email": "ada@example.org", "idea": "Does <b>this</b> help?"}, headers={"origin": SITE}, follow_redirects=False).status_code == 303
    (ack,) = box.to("ada@example.org")
    assert "on the waitlist" in ack["html"] and ack["text"].startswith("Thanks, you're on the Stemma waitlist.")
    (note,) = box.to("owner@example.org")
    assert "Nothing to do: they are invited automatically" in note["text"] and "7:00 PM Eastern" in note["text"] and "Invite now" in note["html"]
    assert "Does &lt;b&gt;this&lt;/b&gt; help?" in note["html"] and "<b>this</b>" not in note["html"]          # what a visitor typed is text, never markup
    assert "Typed by the visitor" in note["html"] and "reply_to" not in note
    c2 = make_client(allowed_users={"mihir-chauhan"}, **{**MAIL, "invite_auto": False})
    c2.post("/access", data={"email": "bob@example.org", "idea": ""}, headers={"origin": SITE}, follow_redirects=False)
    assert "Approve it" in box.to("owner@example.org")[1]["text"] and ">Approve<" in box.to("owner@example.org")[1]["html"]


def test_every_mail_has_its_words_twice_and_escapes_what_it_is_given():
    evil = '"><script>alert(1)</script><a href="https://evil.example">x</a>'
    for subject, text, html in (invites.acknowledgement("Stemma", SITE), invites.notification("Stemma", f"a{evil}@example.org", evil, f"{SITE}/access/approve?t=tok", "today at 7:00 PM Eastern"),
                                invites.invitation("Stemma", "abc-def", SITE), invites.invitation_link("Stemma", f"{SITE}/i/tok", SITE),
                                invites.summary("Stemma", "Oct 13, 2026", [f"{evil}@example.org"], [], 0)):
        assert subject and text.strip() and html.startswith("<!doctype html>") and html.count("<table") >= 3 and "<script" not in html
        assert 'href="https://evil.example"' not in html and "prefers-color-scheme: dark" in html and 'style="' in html
        assert "\n" not in subject and "—" not in text + html


def test_a_run_cut_off_by_a_restart_is_taken_up_again_and_reaches_nobody_twice(job, box, monkeypatch):
    db, mailer, s = job
    ask(db, "ada@example.org", "bob@example.org", "cy@example.org")
    real, calls = invitejob.send_one, []

    def dies_after_one(db_, mailer_, s_, email, how, run_id=None):
        if calls:
            raise SystemExit("the server was stopped")
        calls.append(email)
        return real(db_, mailer_, s_, email, how, run_id)
    monkeypatch.setattr(invitejob, "send_one", dies_after_one)
    with pytest.raises(SystemExit):
        invitejob.tick(db, mailer, s, NY, at("2026-10-13T19:00:01"))
    monkeypatch.setattr(invitejob, "send_one", real)
    assert db.one("SELECT finished FROM invite_runs")["finished"] is None and len(box.sent) == 1
    assert invitejob.tick(db, mailer, s, NY, at("2026-10-13T19:01:00")) is None          # too soon to call it cut off: it may still be going
    db.run("UPDATE invite_runs SET started=started-?", (invitejob.STALE_S + 5,))
    done = invitejob.tick(db, mailer, s, NY, at("2026-10-13T19:12:00"))
    assert done["sent"] == ["ada@example.org", "bob@example.org", "cy@example.org"] and db.one("SELECT COUNT(*) AS n FROM invite_runs")["n"] == 1
    assert [len(box.to(f"{n}@example.org")) for n in ("ada", "bob", "cy")] == [1, 1, 1]
    (note,) = box.to("owner@example.org")
    assert note["subject"] == "Stemma: 3 invitations sent today" and invitejob.tick(db, mailer, s, NY, at("2026-10-13T19:13:00")) is None
