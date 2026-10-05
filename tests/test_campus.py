"""Campus QR analytics: scans per code, session dedupe, conversions, the key-protected pages."""
import re

import pytest
from fastapi.testclient import TestClient

from rhweb import campus
from rhweb.app import create_app
from rhweb.config import load_settings

UA = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Safari/604.1"}
WALC = (40.427389, -86.913229)


@pytest.fixture
def site(tmp_path, resolver, fake_github):
    s = load_settings({"RH_DATA_DIR": str(tmp_path / "data"), "RH_AGENT": "mock", "RH_DEV_CODE": "letmein",
                       "RH_CAMPUS_KEY": "campus-secret", "RH_CAMPUS_BASE": "https://example.org/stemma/"})
    app = create_app(s, github_for=lambda u: fake_github, resolver=resolver, dev_identity={"login": "tester", "name": "Test User", "avatar_url": None})

    def browser(**headers):
        return TestClient(app, headers={**UA, **headers}, follow_redirects=False)
    return app, browser


def events(app, kind="scan"):
    return app.state.db.all("SELECT n, visitor FROM campus_events WHERE kind=? ORDER BY id", (kind,))


def owner(browser):
    c = browser()
    assert c.get("/campus?key=campus-secret").headers["location"] == "/campus"
    return c


def test_nearest_building():
    assert campus.nearest(*WALC)[0]["name"] == "Wilmeth Active Learning Center (WALC)"
    assert campus.nearest(*WALC)[0]["distance_m"] == 0
    assert [campus.parse_code(x) for x in ("12", "012", "q012", "Q7", "0", "1000", "abc", "", None)] == [12, 12, 12, 7, None, None, None, None, None]


def test_scan_forms_redirect_and_count(site):
    app, browser = site
    for path in ("/q/012", "/q/?c=012", "/q/?012", "/q/12"):
        r = browser().get(path)
        assert r.status_code == 303 and r.headers["location"] == "/"
    assert browser().get("/?src=q012").status_code == 200
    assert browser().get("/library?src=q003").status_code == 200
    assert [e["n"] for e in events(app)] == [12, 12, 12, 12, 12, 3]
    assert len({e["visitor"] for e in events(app)}) == 6          # six browsers
    for bad in ("/q/abc", "/q/0", "/q/1000", "/q/", "/?src=evil", "/?src=q0"):
        assert browser().get(bad).status_code in (200, 303)
    assert len(events(app)) == 6


def test_same_browser_counts_once_and_bots_never(site, monkeypatch):
    app, browser = site
    c = browser()
    c.get("/q/5"); c.get("/q/5"); c.get("/?src=q005")
    assert len(events(app)) == 1
    c.get("/q/6")                                                # another code: its own scan, same visitor
    assert [e["n"] for e in events(app)] == [5, 6] and len({e["visitor"] for e in events(app)}) == 1
    monkeypatch.setattr(campus, "SCAN_WINDOW_S", -5)             # a later visit by the same browser is a new scan
    c.get("/q/5")
    assert [e["n"] for e in events(app)] == [5, 6, 5] and len({e["visitor"] for e in events(app)}) == 1
    for ua in ("Slackbot-LinkExpanding 1.0", "facebookexternalhit/1.1", "curl/8.4", "Mozilla/5.0 (compatible; Googlebot/2.1)"):
        assert browser(**{"User-Agent": ua}).get("/q/5").status_code == 303
    assert len(events(app)) == 3


def test_nothing_personal_is_stored(site):
    app, browser = site
    browser(**{"X-Forwarded-For": "203.0.113.9", "CF-Connecting-IP": "203.0.113.9"}).get("/q/9")
    row = app.state.db.one("SELECT * FROM campus_events")
    assert set(row) == {"id", "ts", "n", "kind", "visitor"}
    assert "203.0.113.9" not in str(row) and "iPhone" not in str(row)


def test_signup_and_study_are_credited_to_the_code(site):
    app, browser = site
    c = browser()
    c.get("/q/7")
    assert c.post("/auth/dev", data={"code": "letmein"}).status_code == 303          # a new account in a session that came by code 7
    assert [e["n"] for e in events(app, "signup")] == [7]
    r = c.post("/api/projects", json={"seed": "Does heavy-ball momentum help on badly conditioned least squares?"})
    assert r.status_code == 200
    assert [e["n"] for e in events(app, "study")] == [7]
    c.get("/logout"); c.get("/q/7"); c.post("/auth/dev", data={"code": "letmein"})    # signing in again is not a signup,
    assert len(events(app, "signup")) == 1 and len(events(app)) == 1                  # and logging out does not make a new visitor
    d = browser()                                                                     # no code scanned: nothing credited
    d.post("/auth/dev", data={"code": "letmein"})
    assert len(events(app, "signup")) == 1
    st = campus.stats(app.state.db)
    p = st["placements"][0]
    assert (p["n"], p["scans"], p["visitors"], p["signups"], p["studies"], p["conversion"], p["placed"]) == (7, 1, 1, 1, 1, 1.0, False)


def test_campus_pages_need_the_key(site):
    _app, browser = site
    c = browser()
    for path in ("/campus", "/campus/stats", "/campus/data.json"):
        assert c.get(path).status_code == 404
    assert c.post("/campus/api/place", json={"n": 1, "building": "Lawson Hall (LWSN)"}).status_code == 404
    assert c.get("/campus?key=wrong").status_code == 404 and c.get("/campus").status_code == 404
    o = owner(browser)
    page = o.get("/campus")
    assert page.status_code == 200 and "Mark placement" in page.text and "https://example.org/stemma/q/?c=NNN" in page.text
    assert "campus-secret" not in page.text and "noindex" in page.text
    assert o.get("/campus/stats").status_code == 200
    assert "Disallow: /campus" in c.get("/robots.txt").text


def test_mark_rank_and_remove(site):
    app, browser = site
    o = owner(browser)
    r = o.post("/campus/api/place", json={"n": "001", "lat": WALC[0] + 0.0001, "lon": WALC[1], "accuracy": 12.5, "label": "Front doors", "notes": "by the stairs"})
    j = r.json()
    assert r.status_code == 200 and j["placement"]["building"] == "Wilmeth Active Learning Center (WALC)"
    assert 5 <= j["placement"]["distance_m"] <= 20 and len(j["nearest"]) == 5 and j["url"] == "https://example.org/stemma/q/?c=001"
    # GPS was off: the person picks the building, the fix is kept
    r = o.post("/campus/api/place", json={"n": 1, "lat": WALC[0] + 0.0001, "lon": WALC[1], "building": "Lawson Hall (LWSN)", "label": "Front doors"})
    assert r.json()["placement"]["building"] == "Lawson Hall (LWSN)" and r.json()["placement"]["lat"] == pytest.approx(WALC[0] + 0.0001)
    # no location at all: by hand
    assert o.post("/campus/api/place", json={"n": 2, "building": "Lawson Hall (LWSN)"}).json()["placement"]["distance_m"] == 0
    assert o.post("/campus/api/place", json={"n": 3, "lat": WALC[0], "lon": WALC[1]}).status_code == 200
    for bad in ({"n": 4}, {"n": 0, "building": "Lawson Hall (LWSN)"}, {"n": 4, "building": "Nowhere Hall"}, {"n": 4, "lat": "x", "lon": 1},
                {"n": 4, "lat": True, "lon": True}):
        assert o.post("/campus/api/place", json=bad).status_code == 400
    r = o.post("/campus/api/place", content='{"n": 4, "lat": 40.4274, "lon": -86.9132, "accuracy": 1e999}', headers={"Content-Type": "application/json"})
    assert r.status_code == 200 and r.json()["placement"]["accuracy_m"] is None       # a nonsense accuracy is dropped, not stored
    assert o.post("/campus/api/remove", json={"n": 4}).status_code == 200
    assert o.get("/campus/stats?days=99999999999").status_code == 200
    assert o.post("/campus/api/place", json={"n": 5, "building": "Lawson Hall (LWSN)"}, headers={"Origin": "https://evil.example"}).status_code == 403

    o.get("/q/1")                                                 # the owner's own test scan is not a visit
    assert events(app) == []
    for n, visitors in ((1, 2), (2, 1), (3, 4)):
        for _ in range(visitors):
            browser().get(f"/q/{n}")
    conv = browser(); conv.get("/q/2"); conv.post("/auth/dev", data={"code": "letmein"})
    st = o.get("/campus/data.json").json()["stats"]
    assert [(p["n"], p["scans"], p["signups"]) for p in st["placements"]] == [(2, 2, 1), (3, 4, 0), (1, 2, 0)]
    assert [(b["building"], b["scans"], b["visitors"], b["signups"], b["codes"]) for b in st["buildings"]] == [
        ("Lawson Hall (LWSN)", 4, 4, 1, [1, 2]), ("Wilmeth Active Learning Center (WALC)", 4, 4, 0, [3])]
    assert st["buildings"][0]["conversion"] == 0.25 and st["totals"] == {"scans": 8, "visitors": 8, "signups": 1, "placed": 3, "buildings": 2}
    html = o.get("/campus/stats?days=7").text
    assert "Lawson Hall (LWSN)" in html and "<circle" in html and html.count("<circle") == 3 and re.search(r">25%<", html)

    assert o.post("/campus/api/remove", json={"n": 3}).json() == {"removed": 3}
    st = campus.stats(app.state.db)
    assert st["totals"]["placed"] == 2 and st["totals"]["scans"] == 8        # the scans of a removed placement stay


def test_changing_the_key_locks_browsers_out_and_a_flood_is_capped(site, monkeypatch):
    app, browser = site
    o = owner(browser)
    assert o.get("/campus").status_code == 200
    monkeypatch.setattr(app.state.settings, "campus_key", "another-key")
    assert o.get("/campus").status_code == 404
    monkeypatch.setattr(campus, "MAX_SCANS_PER_HOUR", 3)
    for _ in range(6):
        browser().get("/q/1")
    assert len(events(app)) == 3


def test_a_page_opens_even_when_the_counter_cannot_write(site, monkeypatch):
    import sqlite3
    _app, browser = site

    def broken(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(campus, "record_scan", broken)
    assert browser().get("/?src=q004").status_code == 200
    assert browser().get("/q/4").status_code == 303
