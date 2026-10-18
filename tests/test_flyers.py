# ruff: noqa: F811  (owner is a fixture imported from test_admin)
"""The "Log a flyer" page of the owner's dashboard: where each printed flyer hangs, from the owner's phone,
with a photo whose code is read on the server; and go.stemma.pub/campus, its old address, leading to it."""
from __future__ import annotations

import io
import re

from PIL import Image
from test_admin import ADMIN, GO, PHONE, SITE, db_of, owner  # noqa: F401  (owner is a fixture)

from rhweb import flyers, track

LAWSON = flyers.BY_NAME["Lawson Hall (LWSN)"]


def ready(owner):
    owner.admin_sign_in()
    owner.call("post", "/placements/add", data={"csrf": owner.csrf(), "start": "1", "count": "250", "campaign": "campus flyers"})
    token = re.search(r'<meta name="csrf" content="([^"]+)"', owner.call("get", "/log").text).group(1)

    def api(path, body=None, raw=None, kind="application/json", params="", headers=None):
        h = {"x-csrf": token, "content-type": kind, **(headers or {})}
        if raw is not None:
            return owner.call("post", path + params, content=raw, headers=h)
        import json
        return owner.call("post", path, content=json.dumps(body), headers=h)
    return api


def photo_of(link: str | None, size=(1600, 1200)) -> bytes:
    """A photo-like JPEG: a flyer's QR code somewhere on a grey wall (or no code at all)."""
    wall = Image.new("RGB", size, (150, 150, 140))
    if link:
        code = Image.open(io.BytesIO(track.qr_image(link))).convert("RGB")
        code = code.resize((420, 420 * code.height // code.width))
        wall.paste(code, (500, 300))
    out = io.BytesIO()
    wall.save(out, "JPEG", quality=88)
    return out.getvalue()


def test_the_old_campus_address_leads_to_the_logging_page_and_codes_still_forward(owner):
    for path in ("/campus", "/campus/", "/campus/stats", "/campus?key=abc"):
        r = owner.get(path, headers={"host": GO}, follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"] == f"https://{ADMIN}/log", path
    assert owner.get("/campusx", headers={"host": GO}, follow_redirects=False).headers["location"] == f"{SITE}/redeem"
    r = owner.get("/q/017", headers={"host": GO, **PHONE}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == f"{SITE}/q/017"


def test_the_page_needs_the_sign_in_and_comes_back_to_it(owner):
    r = owner.call("get", "/log")
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/log"
    assert 'name="next"' not in owner.call("get", "/login?next=https://evil.example/").text      # only the dashboard's own pages
    page = owner.call("get", "/login?next=/log")
    assert 'name="next" value="/log"' in page.text
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    done = owner.call("post", "/login", data={"csrf": token, "passphrase": "k7mpq-x2hnd-wr4tz-9bcfy", "next": "/log"})
    assert done.status_code == 303 and done.headers["location"] == "/log"
    assert owner.call("get", "/log").status_code == 200
    assert owner.call("get", "/api/log/state").json()["progress"] == {"logged": 0, "total": 250}
    for path in ("/api/log/place", "/api/log/photo", "/api/log/assign", "/api/log/undo", "/api/log/discard"):
        assert owner.call("post", path, content=b"{}", headers={"content-type": "application/json"}).status_code == 403, path   # no token


def test_a_flyer_is_logged_by_number_and_its_scans_are_counted_where_it_hangs(owner):
    api = ready(owner)
    r = api("/api/log/place", {"code": "17", "building": LAWSON["name"], "notes": "board by the elevators", "ref": "first-try-0001"})
    assert r.status_code == 200 and r.json()["code"] == "017" and r.json()["progress"] == {"logged": 1, "total": 250}
    assert api("/api/log/place", {"code": "017", "building": LAWSON["name"], "ref": "first-try-0001"}).status_code == 200     # the same one sent again
    dup = api("/api/log/place", {"code": "No. 017", "lat": 40.4237, "lon": -86.9212, "ref": "second-try-001"})
    assert dup.status_code == 409 and "already logged" in dup.json()["message"]
    assert api("/api/log/place", {"code": "999", "building": LAWSON["name"]}).status_code == 404
    assert api("/api/log/place", {"code": "018"}).status_code == 400                                  # no building, no position
    assert api("/api/log/place", {"code": "018", "building": "Nowhere Hall"}).status_code == 400
    assert api("/api/log/place", {"code": "018", "lat": 40.4237, "lon": -86.9212, "accuracy": 8}).json()["status"] == "logged"
    row = db_of(owner).one("SELECT * FROM qr_codes WHERE code='018'")
    assert row["place"] and row["place"] not in (flyers.NOWHERE, flyers.OFF_CAMPUS) and row["accuracy"] == 8
    assert api("/api/log/place", {"code": "019", "lat": 41.9, "lon": -87.6}).json()["building"] == flyers.OFF_CAMPUS

    owner.get("/q/017", headers=PHONE, follow_redirects=False)                # someone scans it on the site
    st = owner.call("get", "/api/log/state").json()
    top = next(b for b in st["ranking"]["buildings"] if b["building"] == LAWSON["name"])
    assert top["scans"] == 1 and top["phones"] == 1 and top["codes"] == ["017"]
    assert LAWSON["name"] in owner.call("get", "/placements?r=all").text                              # the QR codes tab has the place

    assert api("/api/log/place", {"code": "017", "lat": 40.4237, "lon": -86.9212, "replace": True}).status_code == 200
    assert api("/api/log/undo", {"code": "017"}).json()["ok"] and db_of(owner).one("SELECT placed_ts FROM qr_codes WHERE code='017'")["placed_ts"] is None
    assert api("/api/log/undo", {"code": "017"}).status_code == 404


def test_a_second_print_run_is_logged_and_counted_with_the_first(owner):
    api = ready(owner)
    owner.call("post", "/placements/add", data={"csrf": owner.csrf(), "start": "251", "count": "250", "campaign": "campus flyers"})
    r = api("/api/log/place", {"code": "No. 500", "building": LAWSON["name"]})
    assert r.status_code == 200 and r.json()["code"] == "500" and r.json()["progress"] == {"logged": 1, "total": 500}
    assert api("/api/log/place", {"code": "501", "building": LAWSON["name"]}).status_code == 404
    blank = api("/api/log/place", {"code": "", "building": LAWSON["name"]})
    assert blank.status_code == 400 and "No. 001 to 500" in blank.text
    assert "No. 001 to 500" in owner.call("get", "/log").text and "1</b> of <span data-total>500" in owner.call("get", "/log").text


def test_a_photo_says_which_flyer_it_is(owner):
    api = ready(owner)
    q = f"?lat={LAWSON['lat']}&lon={LAWSON['lon']}&accuracy=12&ref=photo-ref-0001"
    r = api("/api/log/photo", raw=photo_of(f"https://{GO}/q/042"), kind="image/jpeg", params=q)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["status"] == "logged" and b["code"] == "042" and b["building"] == LAWSON["name"] and b["progress"]["logged"] == 1
    again = api("/api/log/photo", raw=photo_of(f"https://{GO}/q/042"), kind="image/jpeg", params=q)       # a retry of the same upload
    assert again.json()["status"] == "logged" and db_of(owner).one("SELECT COUNT(*) AS n FROM qr_photos")["n"] == 1
    pid = db_of(owner).one("SELECT photo FROM qr_codes WHERE code='042'")["photo"]
    img = owner.call("get", f"/log/photo/{pid}?t=1")
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"

    dup = api("/api/log/photo", raw=photo_of(f"https://{GO}/q/042"), kind="image/jpeg", params=f"?building={LAWSON['name']}")
    assert dup.json()["status"] == "duplicate"
    assert api("/api/log/assign", {"id": dup.json()["id"], "code": "042", "replace": True}).json()["status"] == "logged"
    assert db_of(owner).one("SELECT status FROM qr_photos WHERE id=?", (pid,))["status"] == "replaced"

    blank = api("/api/log/photo", raw=photo_of(None), kind="image/jpeg", params=f"?building={LAWSON['name']}").json()
    assert blank["status"] == "unreadable" and any(p["id"] == blank["id"] for p in owner.call("get", "/api/log/state").json()["pending"])
    done = api("/api/log/assign", {"id": blank["id"], "code": "43"}).json()
    assert done["status"] == "logged" and done["code"] == "043"

    other = api("/api/log/photo", raw=photo_of(f"https://{GO}/q/044"), kind="image/jpeg", params="?code=45").json()
    assert other["status"] == "mismatch" and other["read"] == "044" and other["code"] == "045"
    assert api("/api/log/assign", {"id": other["id"], "code": "044"}).json()["status"] == "logged"

    foreign = api("/api/log/photo", raw=photo_of("https://elsewhere.example/q/046"), kind="image/jpeg").json()
    assert foreign["status"] == "unreadable"                                      # another site's code is not a flyer
    assert api("/api/log/discard", {"id": foreign["id"]}).json()["ok"]
    assert api("/api/log/photo", raw=b"not a photo", kind="image/jpeg").status_code == 400
    assert api("/api/log/photo", raw=b"x" * 10, kind="text/plain").status_code == 415
    assert owner.call("get", "/api/log/state").json()["progress"]["logged"] == 3


def test_the_photo_upload_may_be_larger_than_a_form_but_not_unbounded(owner):
    api = ready(owner)
    big = photo_of(f"https://{GO}/q/050", size=(4000, 3000))
    assert len(big) > 100_000 and api("/api/log/photo", raw=big, kind="image/jpeg", params="?building=" + LAWSON["name"]).json()["code"] == "050"
    huge = api("/api/log/photo", raw=b"0" * (13 * 1024 * 1024), kind="image/jpeg")
    assert huge.status_code == 413
