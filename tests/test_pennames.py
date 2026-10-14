"""RH_PEN_NAMES: a byline that names no person (a study codename, an agent, a placeholder) becomes a realistic pen
name, the same one for the same paper on every load; a person's byline, the status and the reviews are not touched."""
from __future__ import annotations

import json
from collections import Counter

from rhweb import library, pennames
from rhweb.config import load_settings
from rhweb.db import DB

from test_ontology import add_paper

LIVE = [f"lib-2610-{n:05d}" for n in range(1, 42)]          # the library's public papers on Oct 14 2026


def add_codename_paper(db, n, code, status="rejected_final", title=None):
    pid = f"lib-2610-{n:05d}"
    stamp = f"2026-10-01T00:00:{n:02d}Z"
    db.run("INSERT INTO papers(id, title, abstract, authors, field, subfield, keywords, ai, provenance, status, version, published_at, "
           "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (pid, title or f"Study {n} of pendulums", "An abstract.", json.dumps([{"name": code, "codename": True, "role": "Codename"}]),
            "physics", "", "[]", json.dumps({"backend": "claude", "origin": "seed-corpus"}), json.dumps({"compute_seconds": 60}), status, 1, stamp, stamp))
    return pid


def test_the_setting():
    assert load_settings({"RH_PEN_NAMES": "1"}).pen_names is True
    assert load_settings({"RH_PEN_NAMES": " TRUE "}).pen_names is True
    assert load_settings({}).pen_names is False and load_settings({"RH_PEN_NAMES": "0"}).pen_names is False


def test_a_paper_id_always_gives_the_same_name_and_the_library_is_mixed():
    names = {pid: pennames.pen_name(pid) for pid in LIVE}
    assert names == {pid: pennames.pen_name(pid) for pid in LIVE}                # a pure function of the id
    assert len({n for n, _ in names.values()}) == len(LIVE)                      # no two papers share a name
    by_origin = Counter(o for _, o in names.values())
    assert set(by_origin) == {"indian", "chinese", "american"} and max(by_origin.values()) - min(by_origin.values()) <= 1
    for name, origin in names.values():
        given, surname = name.split(" ")
        assert given in pennames.POOLS[origin]["given"] and surname in pennames.POOLS[origin]["surnames"]
        assert pennames.origin_of(name) == origin and name not in pennames.BLOCKED


def test_the_pools_leave_out_the_owner_and_the_people_around_him():
    words = {w for p in pennames.POOLS.values() for part in p.values() for w in part}
    for w in ("Mihir", "Chauhan", "Avikam", "David", "Chen", "Rohan", "Muppa", "Aryan", "Naik", "Aniket", "Bera", "Soleil", "Pham",
              "Rob", "Robert", "Mills", "Erik", "Arpit", "Anna", "Xingpeng"):
        assert w not in words, w
    for p in pennames.POOLS.values():
        assert len(set(p["given"])) == len(p["given"]) and len(set(p["surnames"])) == len(p["surnames"])


def test_which_bylines_get_one():
    assert pennames.needs_pen_name([{"name": "Mira-62A", "codename": True}])
    assert pennames.needs_pen_name([{"name": "Mira-62A"}])                      # the shape alone
    assert pennames.needs_pen_name([{"name": "Research agent", "ai": True}])
    assert pennames.needs_pen_name([{"name": "Unnamed"}]) and pennames.needs_pen_name([]) and pennames.needs_pen_name(None)
    assert not pennames.needs_pen_name([{"name": "Ada Person", "github": "ada"}, {"name": "Research agent", "ai": True}])
    assert not pennames.needs_pen_name([{"name": "Meera Patil", "pen_name": True}])
    assert not pennames.needs_pen_name([{"name": "Ada Person"}])
    assert not pennames.needs_pen_name([{"name": "Ada Person"}, {"name": "Research agent", "ai": True}])      # a person on it
    assert not pennames.needs_pen_name([{"name": "Mira-62A", "codename": True}, {"name": "Ada Person", "github": "ada"}])
    assert pennames.needs_pen_name([{"name": "Mira-62A", "codename": True}, {"name": "Research agent", "ai": True}])


def test_apply_renames_stored_codenames_once_and_touches_nothing_else(settings):
    db = DB(settings.db_path)
    coded = add_codename_paper(db, 41, "Mira-62A")
    person = add_paper(db, 42, "The owner's own paper")
    (settings.library_dir / coded).mkdir(parents=True)
    before = {r["id"]: r for r in db.all("SELECT * FROM papers")}

    moved = pennames.apply(db, settings)
    assert moved == [{"id": coded, "from": "Mira-62A", "to": pennames.pen_name(coded)[0]}]
    row = db.one("SELECT * FROM papers WHERE id=?", (coded,))
    assert row["authors"] == [{"name": pennames.pen_name(coded)[0], "pen_name": True,
                               "role": pennames.role(f"{settings.brand} {library.PROVENANCE_PHRASE}")}]
    for k in ("status", "decision", "score", "updated_at", "version", "round", "title", "ai"):
        assert row[k] == before[coded][k], k
    assert db.one("SELECT * FROM papers WHERE id=?", (person,)) == before[person]
    meta = json.loads((settings.library_dir / coded / "metadata.json").read_text())
    assert meta["authors"][0]["name"] == pennames.pen_name(coded)[0] and "Mira-62A" not in json.dumps(meta)

    assert pennames.apply(db, settings) == []                                    # once: a restart renames nothing
    assert db.one("SELECT authors FROM papers WHERE id=?", (coded,))["authors"] == row["authors"]


def test_a_name_another_paper_holds_is_not_given_twice(settings, monkeypatch):
    db = DB(settings.db_path)
    a, b = add_codename_paper(db, 1, "Mira-62A"), add_codename_paper(db, 2, "Tern-81A")
    real = pennames.pen_name
    monkeypatch.setattr(pennames, "pen_name", lambda pid, attempt=0: ("Meera Patil", "indian") if attempt == 0 else real(pid, attempt))
    moved = pennames.apply(db, settings)
    assert [m["to"] for m in moved][0] == "Meera Patil" and moved[1]["to"] != "Meera Patil"
    assert {a, b} == {m["id"] for m in moved}


def test_the_site_shows_the_pen_name_everywhere(make_client, settings):
    db = DB(settings.db_path)
    pid = add_codename_paper(db, 7, "Sirius-18K", status="submitted", title="Pendulum damping study")      # in every list and feed
    person = add_paper(db, 8, "The owner's own paper")
    settings.hidden_papers = frozenset({person})
    anon = make_client(pen_names=True)                                           # the start renames it
    name = pennames.pen_name(pid)[0]
    assert db.one("SELECT status FROM papers WHERE id=?", (pid,))["status"] == "submitted"
    for url in ("/library?status=all", f"/papers/{pid}", f"/papers/{pid}.json", f"/papers/{pid}.bib", f"/api/v1/papers/{pid}",
                "/api/v1/papers?status=all", "/feed.json", "/feed.atom", "/llms-full.txt", f"/api/v1/search?q=pendulum"):
        r = anon.get(url)
        assert r.status_code == 200, url
        assert name in r.text and "Sirius-18K" not in r.text, url
    page = anon.get(f"/papers/{pid}").text
    assert "pen name, not a person" in page and "codename" not in page
    surname = name.split(" ")[1]
    bib = anon.get(f"/papers/{pid}.bib").text
    assert f"author = {{{name}}}" in bib and bib.startswith("@misc{" + surname.lower())
    assert anon.get(f"/papers/{person}").status_code == 404                     # a hidden paper stays hidden
    assert make_client(pen_names=True).get(f"/api/v1/papers/{pid}").json()["authors"][0]["name"] == name     # same after a restart


def test_a_used_up_pool_keeps_the_byline_and_the_site_starts(settings, monkeypatch):
    db = DB(settings.db_path)
    pid = add_codename_paper(db, 3, "Mira-62A")
    monkeypatch.setattr(pennames, "pen_name", lambda p, attempt=0: ("Meera Patil", "indian"))
    add_codename_paper(db, 4, "Tern-81A")
    moved = pennames.apply(db, settings)                                         # 3 takes the only name; 4 keeps its codename
    assert [m["id"] for m in moved] == [pid]
    assert db.one("SELECT authors FROM papers WHERE id='lib-2610-00004'")["authors"][0]["name"] == "Tern-81A"
    assert pennames.unique_name("lib-2610-00004", {"Meera Patil"}) is None
