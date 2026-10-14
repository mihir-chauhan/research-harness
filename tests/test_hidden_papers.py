"""RH_HIDDEN_PAPERS: a paper the owner hid is in no public view, and nothing of it is deleted."""
from __future__ import annotations

from rhweb import library, ontology
from rhweb.config import load_settings

from test_ontology import add_paper


def test_only_well_formed_ids_are_read(tmp_path):
    s = load_settings({"RH_DATA_DIR": str(tmp_path / "data"), "RH_HIDDEN_PAPERS": "lib-2610-00002, x' OR 1=1 --,lib-1,,lib-2610-00009"})
    assert s.hidden_papers == {"lib-2610-00002", "lib-2610-00009"}
    assert load_settings({"RH_DATA_DIR": str(tmp_path / "data")}).hidden_papers == frozenset()
    s.hidden_papers = {"lib-2610-00002", "0); DROP TABLE papers; --"}        # whatever reaches the setting, only ids reach the statement
    assert library._visible(s).endswith("id NOT IN ('lib-2610-00002')")


def test_a_hidden_paper_is_in_no_public_view_and_stays_stored(client, settings):
    db = client.app.state.db
    shown = add_paper(db, 1, "Shown paper about pendulums", field="physics")
    hidden = add_paper(db, 2, "Hidden paper about pendulums", field="physics")
    for pid in (shown, hidden):
        d = settings.library_dir / pid
        d.mkdir(parents=True)
        (d / "paper.pdf").write_bytes(b"%PDF-1.4 test")
        (d / "paper.txt").write_text("text")
    pages = ["/library?status=all", "/library?status=all&q=pendulums", "/api/v1/papers?status=all", "/feed.atom", "/feed.json",
             "/sitemap.xml", "/llms.txt", "/llms-full.txt", "/fields", "/api/v1/fields", "/api/v1/ontology", "/api/v1/ontology/physical-sciences/physics", "/api/v1/search?q=pendulums&status=all"]
    for url in ("/library?status=all", "/api/v1/papers?status=all", "/feed.json"):
        assert "Hidden paper" in client.get(url).text, url
    assert client.get(f"/papers/{hidden}.json").status_code == 200
    before = ontology.tree(db, settings)

    settings.hidden_papers = frozenset({hidden})
    for url in pages:
        r = client.get(url)
        assert r.status_code == 200, url
        assert hidden not in r.text and "Hidden paper" not in r.text, url
    assert shown in client.get("/library?status=all").text
    assert client.get(f"/papers/{shown}.json").status_code == 200
    for path in ("", ".json", ".bib", ".txt", "/pdf", "/reviews.json", "/v1/pdf", "/source.tar.gz", "/trace.json", "/integrity.json"):
        assert client.get(f"/papers/{hidden}{path}").status_code == 404, path
    assert client.get(f"/api/v1/papers/{hidden}").status_code == 404
    assert library.count_papers(db, settings, "all") == 1
    assert library.get_paper(db, settings, hidden) is None
    assert not library.is_listed(db.one("SELECT * FROM papers WHERE id=?", (hidden,)), settings)
    assert [r["n"] for r in library.fields_with_counts(db, settings, "all")] == [1]
    assert ontology.tree(db, settings) != before                 # the field graph counts one paper fewer

    assert db.one("SELECT title FROM papers WHERE id=?", (hidden,))["title"] == "Hidden paper about pendulums"      # the row and the files stay
    assert (settings.library_dir / hidden / "paper.pdf").is_file()
    settings.hidden_papers = frozenset()                         # off the list: public again
    assert client.get(f"/papers/{hidden}.json").status_code == 200
    assert library.count_papers(db, settings, "all") == 2
