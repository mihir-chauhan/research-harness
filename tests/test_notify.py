"""The mail at the end of a queued study (rhweb/notify.py)."""
from types import SimpleNamespace

from rhweb import notify
from rhweb.db import DB, now


class Box:
    enabled = True

    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def send(self, to, subject, text, **kw):
        self.sent.append((to, subject, text))
        return self.ok


def setup(tmp_path, status="done", login="ada", redeemed=True):
    db = DB(tmp_path / "platform.db")
    uid = db.run("INSERT INTO users(login, name, auth, created) VALUES (?,?,?,?)", (login, "Ada", "github", now()))
    db.run("INSERT INTO projects(id, user_id, seed, status, backend, title, created, updated) VALUES (?,?,?,?,?,?,?,?)",
           ("abc123abc123", uid, "seed", status, "demo", "A  study\nof things", now(), now()))
    if redeemed:
        db.run("INSERT INTO access_requests(email, idea, login, ip, ts, status) VALUES (?,?,?,?,?,?)", ("ada@example.org", "", "Ada", "", 1.0, "redeemed"))
    s = SimpleNamespace(brand="Stemma", public_url="https://stemma.example", quota_exempt={"owner"}, mail_notify="owner@example.org")
    return db, s


def test_the_owner_of_a_finished_study_gets_one_mail(tmp_path):
    db, s = setup(tmp_path)
    box = Box()
    assert notify.study_ended(db, s, box, "abc123abc123") is True
    (to, subject, text), = box.sent
    assert to == "ada@example.org" and subject == "Stemma: your study is finished"
    assert "https://stemma.example/p/abc123abc123" in text and "\"A study of things\"" in text
    assert any("mail" in e["message"] for e in db.events("abc123abc123"))


def test_a_failed_study_says_so_and_a_stopped_one_sends_nothing(tmp_path):
    db, s = setup(tmp_path, status="failed")
    box = Box()
    assert notify.study_ended(db, s, box, "abc123abc123") is True
    assert "did not finish" in box.sent[0][1]
    db.update_project("abc123abc123", status="cancelled")
    assert notify.study_ended(db, s, box, "abc123abc123") is False and len(box.sent) == 1
    db.update_project("abc123abc123", status="running")
    assert notify.study_ended(db, s, box, "abc123abc123") is False


def test_no_address_no_mail_and_the_owner_falls_back_to_the_notify_address(tmp_path):
    db, s = setup(tmp_path, redeemed=False)
    box = Box()
    assert notify.study_ended(db, s, box, "abc123abc123") is False and not box.sent
    s.quota_exempt = {"ada"}
    assert notify.study_ended(db, s, box, "abc123abc123") is True and box.sent[0][0] == "owner@example.org"


def test_a_mailer_that_is_off_or_fails_never_breaks_the_end_of_a_study(tmp_path):
    db, s = setup(tmp_path)
    off = Box()
    off.enabled = False
    assert notify.study_ended(db, s, off, "abc123abc123") is False
    assert notify.study_ended(db, s, None, "abc123abc123") is False
    assert notify.study_ended(db, s, Box(ok=False), "abc123abc123") is False
    assert not any("mail" in e["message"] for e in db.events("abc123abc123"))

    class Broken(Box):
        def send(self, *a, **k):
            raise RuntimeError("boom")
    assert notify.study_ended(db, s, Broken(), "abc123abc123") is False
    assert notify.study_ended(db, s, Box(), "nosuchstudy0") is False
