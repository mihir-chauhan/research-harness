"""The owner's dashboard on its own host name, the tracked /q/<code> links, the codes and where they hang,
and the access code a new account needs at the log-in page."""
from __future__ import annotations

import re
import time

import pytest

from rhweb import admin, github, invites, track

ADMIN, SITE, GO = "admin.example.org", "https://stemma.example", "go.example.org"
PASSWORD = "k7mpq-x2hnd-wr4tz-9bcfy"
PHONE = {"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"}


@pytest.fixture
def owner(make_client):
    """A site with the dashboard switched on, and a way into the dashboard."""
    c = make_client(admin_host=ADMIN, admin_pass_hash=admin.hash_passphrase(PASSWORD, n=2 ** 14), qr_host=GO, public_url=SITE, signup_code=True)
    c.base_url = "https://testserver"              # the site is public over https here: its cookies are Secure

    def call(method, path, **kw):
        kw.setdefault("follow_redirects", False)
        headers = {"host": ADMIN, **kw.pop("headers", {})}
        if method == "post":
            headers.setdefault("origin", f"https://{ADMIN}")
        return getattr(c, method)(path, headers=headers, **kw)

    def sign_in(password=PASSWORD, **more):
        page = call("get", "/login")
        token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        return call("post", "/login", data={"csrf": token, "passphrase": password, **more})

    def csrf():
        return re.search(r'name="csrf" value="([^"]+)"', call("get", "/placements").text).group(1)

    c.call, c.admin_sign_in, c.csrf = call, sign_in, csrf
    return c


def db_of(c):
    return c.app_ref.state.db


def test_the_dashboard_answers_on_its_own_host_only_and_asks_for_the_password(owner):
    assert owner.get("/placements").status_code == 404                      # the public site has no such page
    assert owner.get("/login").status_code == 200 and "Password" not in owner.get("/login").text
    for path in ("/", "/placements", "/placements/001", "/scans", "/users", "/revenue", "/placements.csv", "/placements/qr.zip", "/placements/001/qr.png", "/api/live"):
        r = owner.call("get", path)
        assert r.status_code in (303, 401) and "QR" not in r.text, path
    page = owner.call("get", "/login")
    assert page.status_code == 200 and "Password" in page.text and "Authenticator" not in page.text
    assert "noindex" in page.headers["x-robots-tag"] and page.headers["cache-control"] == "no-store"
    assert page.headers["referrer-policy"] == "same-origin"                 # no-referrer would make a browser post the form with "Origin: null"
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    assert owner.call("post", "/login", data={"csrf": token, "passphrase": PASSWORD}, headers={"origin": "null"}).status_code == 403


def test_a_wrong_password_is_refused_and_slows_the_address_down(owner):
    for _ in range(admin.FREE_TRIES):
        r = owner.admin_sign_in("not-the-password")
        assert r.status_code == 401 and "did not work" in r.text
    locked = owner.admin_sign_in(PASSWORD)                                 # the right one too, while the address waits
    assert locked.status_code == 429 and "Too many tries" in locked.text
    assert owner.call("get", "/").status_code == 303
    db_of(owner).run("DELETE FROM admin_attempts")
    assert owner.admin_sign_in(PASSWORD).headers["location"] == "/"
    assert owner.call("get", "/").status_code == 200


def test_sessions_end_by_themselves_and_all_at_once(owner):
    owner.admin_sign_in()
    db = db_of(owner)
    assert owner.call("get", "/").status_code == 200
    db.run("UPDATE admin_sessions SET seen=seen-?", (admin.IDLE_S + 5,))                # nobody used it for half an hour
    assert owner.call("get", "/").status_code == 303 and db.one("SELECT COUNT(*) AS n FROM admin_sessions")["n"] == 0
    owner.admin_sign_in()
    db.run("UPDATE admin_sessions SET created=created-?", (admin.MAX_S + 5,))           # used all along, but a working day old
    assert owner.call("get", "/placements").status_code == 303
    owner.admin_sign_in()
    other = db.run("INSERT INTO admin_sessions(sid, csrf, created, seen) VALUES ('another-phone', 'x', ?, ?)", (time.time(), time.time()))
    assert other and owner.call("post", "/logout", data={"csrf": owner.csrf(), "everywhere": "1"}).status_code == 303
    assert db.one("SELECT COUNT(*) AS n FROM admin_sessions")["n"] == 0 and owner.call("get", "/").status_code == 303


def test_the_header_says_when_the_sign_in_ends_by_itself(owner):
    """Not a bare "441 min left": the clock time of the automatic sign-out, the time to it, and the idle rule."""
    owner.admin_sign_in()
    db_of(owner).run("UPDATE admin_sessions SET created=created-?", (39 * 60 + 30,))      # signed in 39 minutes ago
    page = owner.call("get", "/").text
    assert "min left" not in page
    m = re.search(r'title="([^"]+)">Auto sign-out by (\d{1,2}:\d\d [AP]M) \(in (7h 20m)\)</span>', page)
    assert m and "8 hours at most" in m.group(1) and "30 minutes without a click" in m.group(1)


def test_the_dashboards_forms_are_small(owner):
    """The dashboard sits beside the site, not inside it: it has the site's limit on what a request may send."""
    page = owner.call("get", "/login")
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    big = owner.call("post", "/login", data={"csrf": token, "passphrase": "x" * 300_000})
    assert big.status_code == 413
    assert db_of(owner).one("SELECT COUNT(*) AS n FROM admin_attempts")["n"] == 0


def test_codes_nobody_made_cannot_fill_the_list(owner):
    for i in range(15):
        owner.cookies.clear()
        owner.get(f"/q/made-up-{i}", headers=PHONE, follow_redirects=False)
    assert db_of(owner).one("SELECT COUNT(*) AS n FROM qr_scans")["n"] == 10            # the rest were sent on, uncounted
    track.add_codes(db_of(owner), ["017"])
    owner.get("/q/017", headers=PHONE, follow_redirects=False)                          # a listed code is still counted
    assert db_of(owner).one("SELECT COUNT(*) AS n FROM qr_scans WHERE code='017'")["n"] == 1


def test_a_form_without_the_sessions_token_changes_nothing(owner):
    owner.admin_sign_in()
    assert owner.call("post", "/placements/add", data={"code": "poster", "csrf": "guess"}).status_code == 403
    assert owner.call("post", "/placements/add", data={"code": "poster", "csrf": owner.csrf()}, headers={"origin": "https://evil.example"}).status_code == 403
    assert db_of(owner).one("SELECT COUNT(*) AS n FROM qr_codes")["n"] == 0


def test_with_an_authenticator_secret_the_six_digits_are_needed_too(make_client):
    secret = admin.new_totp_secret()
    c = make_client(admin_host=ADMIN, admin_pass_hash=admin.hash_passphrase(PASSWORD, n=2 ** 14), admin_totp_secret=secret)
    h = {"host": ADMIN, "origin": f"http://{ADMIN}"}
    page = c.get("/login", headers=h)
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    assert "Authenticator" in page.text
    assert c.post("/login", headers=h, data={"csrf": token, "passphrase": PASSWORD, "code": "000000"}, follow_redirects=False).status_code == 401
    token = re.search(r'name="csrf" value="([^"]+)"', c.get("/login", headers=h).text).group(1)
    good = c.post("/login", headers=h, data={"csrf": token, "passphrase": PASSWORD, "code": admin.totp(secret, int(time.time() // 30))}, follow_redirects=False)
    assert good.status_code == 303 and good.headers["location"] == "/"
    c.cookies.clear()
    token = re.search(r'name="csrf" value="([^"]+)"', c.get("/login", headers=h).text).group(1)
    again = c.post("/login", headers=h, data={"csrf": token, "passphrase": PASSWORD, "code": admin.totp(secret, int(time.time() // 30))}, follow_redirects=False)
    assert again.status_code == 401                                                     # the same six digits work once


def test_a_scan_is_recorded_on_the_redirect_and_phones_are_told_apart(owner):
    first = owner.get("/q/017", headers=PHONE, follow_redirects=False)
    assert first.status_code == 302 and first.headers["location"] == "/access" and first.headers["cache-control"] == "no-store"
    assert owner.get("/access").status_code == 200                           # where a scan lands: the page that asks for an invitation
    assert "qv=" in first.headers["set-cookie"]
    owner.get("/q/017", headers=PHONE, follow_redirects=False)              # the same phone again: its cookie comes back
    owner.cookies.clear()
    owner.get("/q/017", headers=PHONE, follow_redirects=False)              # another phone at the same address
    owner.get("/q/017", headers={"user-agent": "Slackbot-LinkExpanding 1.0"}, follow_redirects=False)
    owner.get("/q/..%2f..%2fetc", follow_redirects=False)                   # not the shape of a code: sent on, not counted
    rows = db_of(owner).all("SELECT code, visitor, bot, device FROM qr_scans ORDER BY id")
    owner.get("/q/17", headers=PHONE, follow_redirects=False)               # the number without its zeros is the same flyer
    assert db_of(owner).one("SELECT code FROM qr_scans ORDER BY id DESC LIMIT 1")["code"] == "017"
    assert [r["code"] for r in rows] == ["017"] * 4 and [r["bot"] for r in rows] == [0, 0, 0, 1]
    assert rows[0]["visitor"] == rows[1]["visitor"] != rows[2]["visitor"] and rows[0]["device"] == "iPhone"
    assert "testclient" not in str(rows) and "127.0.0.1" not in str(rows)   # no address is stored


def test_the_short_host_of_the_printed_codes_forwards_to_the_site(owner):
    r = owner.get("/q/017", headers={"host": GO, **PHONE}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == f"{SITE}/q/017"
    assert owner.get("/papers", headers={"host": GO}, follow_redirects=False).headers["location"] == f"{SITE}/"
    assert owner.get("/q/a%0d%0ab", headers={"host": GO}, follow_redirects=False).headers["location"] == f"{SITE}/"
    assert db_of(owner).one("SELECT COUNT(*) AS n FROM qr_scans")["n"] == 0  # counted once, on the site, not here


def test_codes_are_made_placed_and_shown_with_their_scans(owner):
    owner.admin_sign_in()
    added = owner.call("post", "/placements/add", data={"csrf": owner.csrf(), "start": "1", "count": "250", "campaign": "campus flyers"})
    assert added.status_code == 200 and "250 new codes added" in added.text
    again = owner.call("post", "/placements/add", data={"csrf": owner.csrf(), "start": "249", "count": "3"})
    assert "1 new code added (2 were there already)" in again.text
    assert db_of(owner).one("SELECT COUNT(*) AS n FROM qr_codes")["n"] == 251
    one = owner.call("post", "/placements/add", data={"csrf": owner.csrf(), "code": "library-poster"})
    assert one.status_code == 303 and one.headers["location"].startswith("/placements/library-poster")
    assert owner.call("post", "/placements/add", data={"csrf": owner.csrf(), "code": "no spaces"}).status_code == 400

    for _ in range(3):
        owner.get("/q/017", headers=PHONE, follow_redirects=False)
    owner.cookies.clear()
    owner.get("/q/017", headers=PHONE, follow_redirects=False)
    owner.get("/q/unlisted", headers=PHONE, follow_redirects=False)
    owner.cookies.clear()
    owner.admin_sign_in()

    saved = owner.call("post", "/placements/017", data={"csrf": owner.csrf(), "place": "WALC, 1st floor board", "notes": "by the stairs", "campaign": "campus flyers",
                                                        "lat": "40.427400", "lon": "-86.913100"})
    assert saved.status_code == 200 and "Saved." in saved.text and "WALC, 1st floor board" in saved.text
    assert owner.call("post", "/placements/017", data={"csrf": owner.csrf(), "place": "x", "lat": "91", "lon": "0"}).status_code == 400
    assert owner.call("post", "/placements/017", data={"csrf": owner.csrf(), "place": "x", "lat": "40.4"}).status_code == 400

    page = owner.call("get", "/placements?r=7d").text
    row = re.search(r'<tr><td><a class="codelink" href="/placements/017\?r=7d">017</a>.*?</tr>', page, re.S).group(0)
    assert "WALC, 1st floor board" in row and re.findall(r'<td class="r">(?:<b>)?(\d+)', row) == ["4", "2", "4", "0", "0"]     # scans, phones, ever, accounts, requests
    assert "not on the list" in page and "/placements/unlisted" in page and "/placements/018" not in page
    assert "/placements/018" in owner.call("get", "/placements?r=7d&show=all").text

    detail = owner.call("get", "/placements/017?r=7d")
    assert detail.status_code == 200 and f"https://{GO}/q/017" in detail.text and '"values":[0,0,0,0,0,0,4]' in detail.text
    csv = owner.call("get", "/placements.csv?r=7d").text
    assert f"017,https://{GO}/q/017,,campus flyers,\"WALC, 1st floor board\",by the stairs,40.4274,-86.9131," in csv

    png = owner.call("get", "/placements/017/qr.png?dl=1")
    assert png.content[:8] == b"\x89PNG\r\n\x1a\n" and 'filename="stemma-qr-017.png"' in png.headers["content-disposition"]
    svg = owner.call("get", "/placements/017/qr.svg")
    assert svg.headers["content-type"].startswith("image/svg") and b"<svg" in svg.content
    assert owner.call("get", "/placements/unlisted/qr.png").status_code == 404 and owner.call("get", "/placements/nope").status_code == 404
    zipped = owner.call("get", "/placements/qr.zip?campaign=campus%20flyers")
    import io
    import zipfile
    names = zipfile.ZipFile(io.BytesIO(zipped.content)).namelist()
    assert len(names) == 251 and names[0] == "qr-001.png" and names[-1] == "codes.csv"

    listed = owner.call("post", "/placements/unlisted", data={"csrf": owner.csrf(), "register": "1", "place": "Union"})
    assert listed.status_code == 200 and db_of(owner).one("SELECT place FROM qr_codes WHERE code='unlisted'")["place"] == "Union"
    gone = owner.call("post", "/placements/017", data={"csrf": owner.csrf(), "remove": "1"})
    assert gone.status_code == 303 and db_of(owner).one("SELECT 1 AS x FROM qr_codes WHERE code='017'") is None
    assert db_of(owner).one("SELECT COUNT(*) AS n FROM qr_scans WHERE code='017'")["n"] == 4       # its scans stay
    log = [r["event"] for r in db_of(owner).all("SELECT event FROM admin_audit")]
    assert {"sign_in", "codes_added", "code_placed", "code_removed"} <= set(log)


def test_the_qr_image_holds_the_codes_link():
    assert track.qr_link("https://go.example.org/", "017") == "https://go.example.org/q/017"
    assert track.numbered(8, 3) == ["008", "009", "010"] and track.numbered(1, 99999)[-1] == "2000"
    png = track.qr_image("https://go.example.org/q/017")
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 300


@pytest.fixture
def github_login(monkeypatch, settings):
    settings.github_client_id, settings.github_client_secret = "id", "secret"
    monkeypatch.setattr(github, "oauth_exchange", lambda cid, secret, code, redirect: f"tok-{code}")
    monkeypatch.setattr(github.GitHub, "user", lambda self: {"login": self.token.removeprefix("tok-"), "name": "", "avatar_url": ""})

    def login(client, login):
        state = client.get("/auth/github", follow_redirects=False).headers["location"].split("state=")[1].split("&")[0]
        return client.get(f"/auth/github/callback?code={login}&state={state}", follow_redirects=False)
    return login


def test_an_account_that_came_through_a_code_is_counted_for_it(owner, github_login):
    """Scan, access code, GitHub: the new account carries the code it arrived by, and the dashboard shows it."""
    c, db = owner, db_of(owner)
    code = invites.handout(db, "for ada")
    c.get("/q/017", headers=PHONE, follow_redirects=False)
    assert c.post("/auth/code", data={"code": code}, follow_redirects=False).headers["location"] == "/login"
    assert github_login(c, "ada").headers["location"] == "/"
    assert db.one("SELECT source FROM users WHERE login='ada'")["source"] == "017"
    c.cookies.clear()
    c.admin_sign_in()
    row = re.search(r'href="/placements/017\?r=7d">017</a>.*?</tr>', c.call("get", "/placements?r=7d").text, re.S).group(0)
    assert re.findall(r'<td class="r">(?:<b>)?(\d+)', row) == ["1", "1", "1", "1", "0"]
    assert "ada" in c.call("get", "/placements/017").text


def test_a_new_account_needs_an_access_code_and_a_known_one_does_not(make_client, github_login):
    c = make_client(allowed_users={"owner"}, signup_code=True)
    db = c.app_ref.state.db
    assert github_login(c, "stranger").headers["location"] == "/login?error=code_needed"
    assert db.one("SELECT 1 AS x FROM users WHERE login='stranger'") is None            # nothing stored: no account, no token
    assert c.post("/auth/code", data={"code": "abc-def"}, follow_redirects=False).headers["location"] == "/login?error=code_wrong"
    code = invites.handout(db, "for grace")
    assert re.fullmatch(r"[a-z]{3}-[a-z]{3}", code)
    assert c.post("/auth/code", data={"code": code.upper().replace("-", " ")}, follow_redirects=False).headers["location"] == "/login"
    assert "Invitation accepted" in c.get("/login").text
    assert github_login(c, "grace").headers["location"] == "/"
    c.get("/logout")
    assert github_login(c, "grace").headers["location"] == "/"                          # she has an account now: no code asked
    other = make_client(allowed_users={"owner"}, signup_code=True)
    assert other.post("/auth/code", data={"code": code}, follow_redirects=False).headers["location"] == "/login?error=code_used"
    assert github_login(other, "owner").headers["location"] == "/"                      # the allow-list signs in as before


def test_wrong_access_codes_are_counted_per_address(make_client):
    c = make_client(signup_code=True)
    for _ in range(8):
        assert c.post("/auth/code", data={"code": "abc-def"}, follow_redirects=False).headers["location"] == "/login?error=code_wrong"
    assert c.post("/auth/code", data={"code": "abc-def"}, follow_redirects=False).headers["location"] == "/login?error=code_locked"


def test_settings_for_the_dashboard_come_from_the_environment(tmp_path):
    from rhweb.config import load_settings
    s = load_settings({"RH_DATA_DIR": str(tmp_path / "d"), "RH_ADMIN_HOST": "Admin.Example.org.", "RH_ADMIN_PASS_HASH": " scrypt$x ", "RH_QR_HOST": "GO.example.org"})
    assert (s.admin_host, s.admin_pass_hash, s.qr_host, s.admin_totp_secret) == ("admin.example.org", "scrypt$x", "go.example.org", "")
    assert admin.configured(s) and not admin.configured(load_settings({"RH_DATA_DIR": str(tmp_path / "d")}))
    s.admin_totp_secret = "SHORT"
    assert not admin.configured(s)                                                      # a broken second step shuts the dashboard, it does not drop the step


def test_the_password_command_prints_a_password_and_its_hash(settings, monkeypatch, capsys):
    import rhweb.config
    from rhweb.cli import main as cli
    monkeypatch.setattr(rhweb.config, "load_settings", lambda env=None: settings)
    cli(["admin-setup"])
    out = capsys.readouterr().out
    password = re.search(r"password \(shown once, stored nowhere\): (\S+)", out).group(1)
    stored = re.search(r"RH_ADMIN_PASS_HASH=(\S+)", out).group(1)
    assert len(password) == 23 and admin.verify_passphrase(stored, password) and not admin.verify_passphrase(stored, password + "x")


FIVE = ["Research has changed.", "Agents work. You publish.", "You bring the idea. Agents write the paper.", "Idea in. Paper out.", "Don't guess. Test it."]


def test_each_code_carries_the_poster_it_is_printed_on(owner):
    """A print run cycles through its posters page by page; the dashboard says which one a code is on:
    in the list, on the code's page, per style, and in every export."""
    import io
    import zipfile
    owner.admin_sign_in()
    db = db_of(owner)
    owner.call("post", "/placements/add", data={"csrf": owner.csrf(), "start": "1", "count": "250", "campaign": "campus flyers"})
    assert db.one("SELECT COUNT(*) AS n FROM qr_codes WHERE style<>''")["n"] == 0
    # the run is written down afterwards: the codes exist, the styles are dealt out in turn
    done = owner.call("post", "/placements/add", data={"csrf": owner.csrf(), "start": "1", "count": "250", "styles": "\r\n".join(FIVE) + "\r\n\r\n"})
    assert done.status_code == 200 and "0 new codes added (250 were there already). Poster style written on 250 codes, 5 styles in turn." in done.text
    for n in range(1, 251):
        assert db.one("SELECT style FROM qr_codes WHERE code=?", (f"{n:03d}",))["style"] == FIVE[(n - 1) % 5]
    assert {r["style"]: r["n"] for r in db.all("SELECT style, COUNT(*) AS n FROM qr_codes GROUP BY style")} == {s: 50 for s in FIVE}
    assert db.one("SELECT campaign FROM qr_codes WHERE code='005'")["campaign"] == "campus flyers"       # nothing else was touched
    assert "codes_styled" in [r["event"] for r in db.all("SELECT event FROM admin_audit")]
    too_many = owner.call("post", "/placements/add", data={"csrf": owner.csrf(), "start": "1", "count": "5", "styles": "\n".join(f"s{i}" for i in range(21))})
    assert too_many.status_code == 400

    for code in ("005", "005", "010", "001"):
        owner.cookies.clear()
        owner.get(f"/q/{code}", headers=PHONE, follow_redirects=False)
    owner.cookies.clear()
    owner.admin_sign_in()
    page = owner.call("get", "/placements?r=7d").text
    assert "<th>Poster style</th>" in page and "By poster style" in page
    row = re.search(r'href="/placements/005\?r=7d">005</a>.*?</tr>', page, re.S).group(0)
    assert "Don&#39;t guess. Test it." in row
    per = re.search(r"By poster style.*?</table>", page, re.S).group(0)
    first = re.search(r"<tbody><tr>(.*?)</tr>", per, re.S).group(1)                     # the style with the most scans leads
    assert "Don&#39;t guess. Test it." in first and re.findall(r'<td class="r">(?:<b>)?(\d+)', first) == ["50", "0", "3", "3", "0", "0"]

    detail = owner.call("get", "/placements/005").text
    assert "Poster: <b>Don&#39;t guess. Test it.</b>" in detail and 'name="style" maxlength="80" value="Don&#39;t guess. Test it."' in detail
    csv = owner.call("get", "/placements.csv?r=7d").text
    assert csv.splitlines()[0].lstrip("\ufeff").startswith("code,link,poster_style,campaign,")
    assert f"005,https://{GO}/q/005,Don't guess. Test it.,campus flyers," in csv and f"004,https://{GO}/q/004,Idea in. Paper out.,campus flyers," in csv
    scans = owner.call("get", "/scans.csv?r=7d").text
    assert scans.splitlines()[0].lstrip("\ufeff").startswith("time_utc,code,poster_style,city,") and ",010,Don't guess. Test it.," in scans and ",001,Research has changed.," in scans
    z = zipfile.ZipFile(io.BytesIO(owner.call("get", "/placements/qr.zip").content))
    listing = z.read("codes.csv").decode("utf-8-sig").splitlines()
    assert listing[0] == "file,code,poster_style,link,campaign,place" and len(listing) == 251
    assert listing[5] == f"qr-005.png,005,Don't guess. Test it.,https://{GO}/q/005,campus flyers,"

    # one code's poster is a field on its page; a form without the field leaves it as it is
    owner.call("post", "/placements/005", data={"csrf": owner.csrf(), "place": "WALC", "style": "  Hand-drawn one-off  "})
    assert db.one("SELECT style, place FROM qr_codes WHERE code='005'") == {"style": "Hand-drawn one-off", "place": "WALC"}
    owner.call("post", "/placements/005", data={"csrf": owner.csrf(), "place": "Union"})
    assert db.one("SELECT style, place FROM qr_codes WHERE code='005'") == {"style": "Hand-drawn one-off", "place": "Union"}
    owner.call("post", "/placements/006", data={"csrf": owner.csrf(), "place": "", "style": "=cmd()"})
    assert "006,https://go.example.org/q/006,'=cmd()," in owner.call("get", "/placements.csv").text      # a formula is not handed to a spreadsheet


def test_a_list_made_before_posters_differed_gets_the_column(tmp_path):
    """The live database has `qr_codes` without `style`: opening it adds the column and keeps the rows."""
    from rhweb.db import DB
    db = DB(tmp_path / "old.sqlite3")
    with db.conn() as c:
        c.execute("CREATE TABLE qr_codes (code TEXT PRIMARY KEY, campaign TEXT NOT NULL DEFAULT '', created REAL NOT NULL, place TEXT NOT NULL DEFAULT '', "
                  "notes TEXT NOT NULL DEFAULT '', lat REAL, lon REAL, placed_ts REAL)")
        c.execute("INSERT INTO qr_codes(code, campaign, created, place) VALUES ('017', 'campus flyers', 1.0, 'WALC')")
    track.Tracker(db, "k")
    track.Tracker(db, "k")                              # and a second start changes nothing
    assert db.one("SELECT code, place, style FROM qr_codes") == {"code": "017", "place": "WALC", "style": ""}
    assert track.set_styles(db, ["017", "018"], FIVE) == 1 and track.set_styles(db, ["017"], []) == 0      # a code that is not on the list is left out
    assert db.one("SELECT style FROM qr_codes WHERE code='017'")["style"] == FIVE[0]


def test_the_shell_writes_a_run_down(tmp_path, monkeypatch, capsys):
    from rhweb import cli
    from rhweb.db import DB
    monkeypatch.setenv("RH_DATA_DIR", str(tmp_path))
    args = ["qr-styles", "1", "250", "--campaign", "campus flyers"] + [x for s in FIVE for x in ("--style", s)]
    cli.main(args)
    cli.main(args)                                     # again: the same list
    out = capsys.readouterr().out
    assert "001..250: poster style written on 250 codes (250 new on the list)" in out and "001..250: poster style written on 250 codes (0 new on the list)" in out
    from rhweb.config import load_settings
    db = DB(load_settings().db_path)
    assert [r["style"] for r in db.all("SELECT style FROM qr_codes WHERE code IN ('001','005','250','246') ORDER BY code")] == [FIVE[0], FIVE[4], FIVE[0], FIVE[4]]
    assert db.one("SELECT COUNT(*) AS n FROM qr_codes")["n"] == 250
    with pytest.raises(SystemExit):
        cli.main(["qr-styles", "1", "0", "--style", "x"])


def test_the_owner_sees_and_steers_the_evenings_invitations(owner, monkeypatch):
    from rhweb import invitejob, mail
    sent = []

    class Answer:
        status_code = 200
    monkeypatch.setattr(mail.requests, "post", lambda url, json=None, headers=None, timeout=None: (sent.append(json), Answer())[1])
    s, db = owner.app_ref.state.settings, db_of(owner)
    mailer = owner.app_ref.state.mailer
    owner.admin_sign_in()
    page = owner.call("get", "/invitations").text
    assert "Automatic invitations" in page and "Switched off on this server" in page
    s.invite_auto = True
    mailer.sender, mailer.owner, mailer.resend_key = "Stemma <invites@stemma.example>", "owner@example.org", "re_test"
    for who in ("ada@example.org", "bob@example.org"):
        db.run("INSERT INTO access_requests(email, idea, ts) VALUES (?,?,?)", (who, "", time.time()))
    page = owner.call("get", "/invitations").text
    assert "Every evening at 7:00 PM" in page and "for 2 waiting now" in page and "Send to everyone waiting now" in page
    paused = owner.call("post", "/invitations/auto", data={"csrf": owner.csrf(), "do": "pause"})
    assert paused.status_code == 200 and "are paused" in paused.text and invitejob.paused(db) and "Switch back on" in paused.text
    assert owner.call("post", "/invitations/auto", data={"csrf": "guess", "do": "run"}).status_code == 403 and not sent
    ada = db.one("SELECT id FROM access_requests WHERE email='ada@example.org'")["id"]
    ask = owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": ada})       # no answer to the question yet: it is asked
    assert ask.status_code == 200 and "Send 1 invitation?" in ask.text and "Yes, send 1" in ask.text and not sent
    one = owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": ada, "sure": "1"})
    assert one.status_code == 200 and "Sent 1 invitation." in one.text and len(sent) == 1 and "Start Researching" in sent[0]["html"]
    run = owner.call("post", "/invitations/auto", data={"csrf": owner.csrf(), "do": "run"})
    assert "1 invitation sent." in run.text and [m["to"][0] for m in sent] == ["ada@example.org", "bob@example.org", "owner@example.org"]
    assert "by hand" in run.text and "bob@example.org" in run.text and "Send to everyone waiting now" not in run.text       # nobody is waiting any more
    on = owner.call("post", "/invitations/auto", data={"csrf": owner.csrf(), "do": "resume"})
    assert "on again" in on.text and not invitejob.paused(db)
    assert owner.call("post", "/invitations/auto", data={"csrf": owner.csrf(), "do": "nonsense"}).status_code == 400
    first = sent[0]["text"].split("Start Researching:\n")[1].split("\n")[0].rsplit("/", 1)[1]
    again = owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": ada, "sure": "1"})
    assert again.status_code == 409 and "Already invited, so not sent again" in again.text            # one invitation per address
    assert invites.link_state(db, first) == "ok" and len(sent) == 3                                 # no second mail, and the first link still works
    assert {"invitations_paused", "invitations_resumed", "invitations_sent_now", "invitation_sent"} <= {r["event"] for r in db.all("SELECT event FROM admin_audit")}


def test_the_owner_invites_one_or_the_ones_ticked_and_nobody_twice(owner, monkeypatch):
    """Invitations by hand from the dashboard: a row's button or the ticked rows, after a question; the same mail as
    the evening's; one invitation per address whatever is pressed, and the evening's run sends nobody a second."""
    from datetime import datetime

    from rhweb import invitejob, mail
    sent, fail = [], set()

    class Answer:
        def __init__(self, code):
            self.status_code = code
    monkeypatch.setattr(mail.requests, "post", lambda url, json=None, headers=None, timeout=None:
                        (sent.append(json), Answer(500 if json["to"][0] in fail else 200))[1])
    s, db, mailer = owner.app_ref.state.settings, db_of(owner), owner.app_ref.state.mailer
    mailer.sender, mailer.owner, mailer.resend_key = "Stemma <invites@stemma.example>", "owner@example.org", "re_test"
    t = time.time()
    for i, who in enumerate(("ada@example.org", "bob@example.org", "cy@example.org", "dee@example.org", "eve@example.org")):
        db.run("INSERT INTO access_requests(email, idea, ts) VALUES (?,?,?)", (who, "", t - 100 + i))
    code = invites.handout(db, "for a friend")
    hid = lambda who: db.one("SELECT id FROM access_requests WHERE email=?", (who,))["id"]      # noqa: E731
    owner.admin_sign_in()

    page = owner.call("get", "/invitations").text
    assert page.count('data-pick value=') == 0 and page.count('form="pick" name="id"') == 5 and "Send to selected" in page
    assert page.count(">Send invite</button>") == 5 and 'data-sure="ada@example.org"' in page

    # ticked rows: asked first (nothing sent), then sent once each; a repeated or made-up id is harmless
    many = {"csrf": owner.csrf(), "id": [hid("ada@example.org"), hid("bob@example.org"), hid("bob@example.org"), "999999"]}
    ask = owner.call("post", "/invitations/approve", data=many)
    assert ask.status_code == 200 and "Send 2 invitations?" in ask.text and "Yes, send 2" in ask.text and not sent
    done = owner.call("post", "/invitations/approve", data={**many, "sure": "1"})
    assert done.status_code == 200 and "Sent 2 invitations." in done.text
    assert sorted(m["to"][0] for m in sent) == ["ada@example.org", "bob@example.org"] and all("Start Researching" in m["html"] for m in sent)
    assert {r["status"] for r in db.all("SELECT status FROM access_requests WHERE email IN ('ada@example.org','bob@example.org')")} == {"invited"}
    log = db.all("SELECT email, how, ok FROM invite_log ORDER BY id")
    assert [(r["email"], r["how"], r["ok"]) for r in log] == [("ada@example.org", "chosen", 1), ("bob@example.org", "chosen", 1)]

    # the same again (a second tab, a back button): nobody is mailed twice, and the page says when they were
    twice = owner.call("post", "/invitations/approve", data={**many, "csrf": owner.csrf(), "sure": "1"})
    assert twice.status_code == 409 and "Already invited, so not sent again" in twice.text and len(sent) == 2
    asked_again = owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": hid("ada@example.org")})
    assert "Yes, send" not in asked_again.text and "Already invited" in asked_again.text
    shown_again = owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": hid("ada@example.org"), "show": "1"})
    assert shown_again.status_code == 409 and "shown this once" not in shown_again.text            # no code for an address that has its link

    # a send another caller is in the middle of (the evening, a double tap) is left to it
    assert invites.claim(db, "cy@example.org")
    busy = owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": hid("cy@example.org"), "sure": "1"})
    assert busy.status_code == 409 and "Being sent right now" in busy.text and len(sent) == 2
    assert 'Select cy@example.org' not in owner.call("get", "/invitations").text                   # no tick box while it is being sent
    invites.release(db, "cy@example.org")

    # a mail the provider refuses: nothing changes for that address, and it can be tried again
    fail.add("dee@example.org")
    bad = owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": [hid("dee@example.org"), hid("cy@example.org")], "sure": "1"})
    assert bad.status_code == 200 and "Sent 1 invitation." in bad.text and "did not go out to dee@example.org" in bad.text
    assert db.one("SELECT status FROM access_requests WHERE email='dee@example.org'")["status"] == "pending"
    fail.clear()
    retry = owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": hid("dee@example.org"), "sure": "1"})
    assert retry.status_code == 200 and "Sent 1 invitation." in retry.text

    # one row by its button: "owner"; a handed-out code is not a request anybody can be mailed at
    one = owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": hid("eve@example.org"), "sure": "1"})
    assert one.status_code == 200 and db.one("SELECT how FROM invite_log WHERE email='eve@example.org' AND ok=1")["how"] == "owner"
    handout_id = db.one("SELECT id FROM access_requests WHERE email LIKE 'handout-%'")["id"]
    n = len(sent)
    assert owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": handout_id, "sure": "1"}).status_code == 409 and len(sent) == n
    assert invites.state(db, code) == "ok"

    # the evening's run that follows finds nobody waiting: nothing is sent twice
    s.invite_auto = True
    ran = invitejob.run(db, mailer, s, datetime.now().date().isoformat(), "auto")
    assert ran["sent"] == [] and [m["to"][0] for m in sent[n:]] == []
    page = owner.call("get", "/invitations").text
    assert "Nobody is waiting." in page and "selected, by hand" in page and "one, by hand" in page
    events = [r["event"] for r in db.all("SELECT event FROM admin_audit")]
    assert events.count("invitation_sent") == 5 and "invitations_sent_chosen" in events


def test_without_mail_a_code_is_shown_once_and_counts_as_the_invitation(owner):
    db = db_of(owner)
    db.run("INSERT INTO access_requests(email, idea, ts) VALUES (?,?,?)", ("ada@example.org", "", time.time()))
    rid = db.one("SELECT id FROM access_requests")["id"]
    owner.admin_sign_in()
    page = owner.call("get", "/invitations").text
    assert ">Send invite</button>" not in page and "Send to selected" not in page and "Show code" in page
    assert owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": rid, "sure": "1"}).status_code == 409
    shown = owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": rid, "show": "1"})
    code = re.search(r'<p class="code">([A-Z]{3}-[A-Z]{3})</p>', shown.text).group(1)
    assert invites.state(db, code) == "ok" and db.one("SELECT how FROM invite_log")["how"] == "code"
    again = owner.call("post", "/invitations/approve", data={"csrf": owner.csrf(), "id": rid, "show": "1"})
    assert again.status_code == 409 and invites.state(db, code) == "ok"                           # the first code still works; no second
