"""The field graph: the shape of the tree, where papers sit on it, the API and the /fields page."""
from __future__ import annotations

import json
import re

import yaml

from rh import knowledge
from rhweb import library, ontology

NQS = "physical-sciences/physics/neural-quantum-states"
PLM = "life-sciences-and-health/biology/protein-fitness-language-models"


def add_paper(db, n, title, abstract="An abstract.", field="", subfield="", keywords=(), backend="claude", status="published"):
    pid = f"lib-2610-{n:05d}"
    stamp = f"2026-10-01T00:00:{n:02d}Z"
    db.run("INSERT INTO papers(id, title, abstract, authors, field, subfield, keywords, ai, status, version, published_at, updated_at) "
           "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
           (pid, title, abstract, json.dumps([{"name": "Ada Person", "github": "ada"}, {"name": "Research agent", "ai": True}]),
            field, subfield, json.dumps(list(keywords)), json.dumps({"backend": backend}), status, 1, stamp, stamp))
    return pid


def walk(node, depth=0, parent=None):
    yield node, depth, parent
    for c in node["children"]:
        yield from walk(c, depth + 1, node)


def counts(tree) -> dict:
    return {n["id"]: n["papers"] for n, _, _ in walk(tree)}


# --------------------------------------------------------------------------- the tree
def test_tree_places_every_field_once_and_every_subfield():
    reg = knowledge.load_all()
    spec = yaml.safe_load(ontology.ONTOLOGY_FILE.read_text())
    listed = [fid for d in spec["domains"] for fid in d["fields"]]
    assert sorted(listed) == sorted(reg), "ontology.yaml must name every registry field exactly once"
    assert 5 <= len(spec["domains"]) <= 7

    root = ontology.find("")
    assert root["kind"] == "root" and [d["kind"] for d in root["children"]] == ["domain"] * len(spec["domains"])
    assert "other" not in [d["id"] for d in root["children"]]              # the catch-all for unplaced fields is not needed
    fields = [f for d in root["children"] for f in d["children"]]
    assert sorted(f["id"].split("/")[-1] for f in fields) == sorted(reg) and len(fields) == 17
    for f in fields:
        fid = f["id"].split("/")[-1]
        assert f["kind"] == "field" and f["name"] == reg[fid]["title"]
        assert [s["id"].split("/")[-1] for s in f["children"]] == [sf["id"] for sf in reg[fid]["subfields"]]
        for s, sf in zip(f["children"], reg[fid]["subfields"]):
            assert s["kind"] == "subfield" and s["name"] == sf["name"] and s["children"], s["id"]
            known = {" ".join(str(it["name"]).split()) for lst in ("benchmarks", "datasets", "baselines") for it in sf.get(lst) or []}
            known |= {" ".join(str(k).split()) for k in sf.get("keywords") or []}
            assert {t["name"] for t in s["children"]} <= known, "a topic is always something the registry names"
            assert all(t["kind"] == "topic" and not t["children"] for t in s["children"])
    by_depth = {depth: n["kind"] for n, depth, _ in walk(root)}
    assert by_depth == {0: "root", 1: "domain", 2: "field", 3: "subfield", 4: "topic"}        # five levels


def test_node_ids_are_unique_slug_paths_and_stable():
    root = ontology.find("")
    nodes = list(walk(root))
    ids = [n["id"] for n, _, _ in nodes]
    assert len(ids) == len(set(ids))
    for n, depth, parent in nodes:
        if parent is None:
            assert n["id"] == ""
            continue
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*(/[a-z0-9]+(-[a-z0-9]+)*)*", n["id"]), n["id"]
        assert n["id"].count("/") == depth - 1
        assert n["id"].rsplit("/", 1)[0] == parent["id"] or (depth == 1 and "/" not in n["id"])
        assert ontology.find(n["id"]) is n
    # the same subfield id under two fields stays two nodes
    assert ontology.find("physical-sciences/scientific-ml/differentiable-simulation")
    assert ontology.find("robotics-and-control/control-systems/differentiable-simulation")
    # ids people may have bookmarked
    for nid in ("physical-sciences", "physical-sciences/physics", NQS, f"{NQS}/hubbard", f"{NQS}/variational-monte-carlo",
                "machine-learning-foundations/ml-theory-optimization/optimization", "mathematics-and-reasoning/math-reasoning"):
        assert ontology.find(nid), nid
    assert ontology.find("/physical-sciences/physics/") is ontology.find("physical-sciences/physics")
    assert ontology.find("physics") is None and ontology.find("physical-sciences/nope") is None
    ontology._static.cache_clear()                                             # built again from the files: the same ids, the same order
    assert [n["id"] for n, _, _ in walk(ontology.find(""))] == ids


# --------------------------------------------------------------------------- papers on the tree
def test_counts_roll_up(client, settings):
    db = client.app_ref.state.db
    assert set(counts(ontology.tree(db, settings)).values()) == {0}
    a = add_paper(db, 1, "A transformer wave function for the Hubbard model", field="physics", subfield="neural-quantum-states")
    b = add_paper(db, 2, "Physics with no subfield", field="physics")
    c = add_paper(db, 3, "Physics with a subfield nobody defined", field="physics", subfield="no-such-subfield")
    d = add_paper(db, 4, "Grasping with a diffusion policy", field="robotics", subfield="manipulation")
    e = add_paper(db, 5, "A paper from a field the registry does not have", field="astrology", subfield="horoscopes")
    add_paper(db, 6, "Withdrawn", field="physics", subfield="neural-quantum-states", status="withdrawn")

    tree = ontology.tree(db, settings)
    n = counts(tree)
    assert n[""] == 5                                                           # an unknown field stays on the root
    assert n["physical-sciences"] == 3 and n["physical-sciences/physics"] == 3
    assert n[NQS] == 1 and n[f"{NQS}/hubbard"] == 1 and n[f"{NQS}/dmrg"] == 0
    assert n["physical-sciences/physics/jet-tagging"] == 0 and n["physical-sciences/chemistry-materials"] == 0
    assert n["robotics-and-control"] == 1 and n["robotics-and-control/robotics"] == 1 and n["robotics-and-control/robotics/manipulation"] == 1
    assert n["life-sciences-and-health"] == 0 and n["perception-and-language"] == 0
    assert sum(d_["papers"] for d_ in tree["children"]) == 4                    # the domains share no paper here
    for node, _, parent in walk(tree):
        assert set(node) == {"id", "name", "kind", "summary", "papers", "children"}
        assert parent is None or node["papers"] <= parent["papers"]
    # a field's count is the library's count for that field
    by_field = {r["field"]: r["n"] for r in library.fields_with_counts(db, settings)}
    assert n["physical-sciences/physics"] == by_field["physics"] and n["robotics-and-control/robotics"] == by_field["robotics"]

    ids = lambda nid: [p["id"] for p in ontology.papers_for(nid, db, settings)]
    assert ids("") == [e, d, c, b, a]                                           # newest first
    assert ids("physical-sciences/physics") == [c, b, a] and ids(NQS) == [a] and ids(f"{NQS}/hubbard") == [a]
    assert ids("robotics-and-control") == [d] and ids("mathematics-and-reasoning") == [] and ids("no/such/node") == []
    for nid, k in n.items():
        if k:
            assert len(ontology.papers_for(nid, db, settings)) == k, nid

    # what the library hides, the graph does not count
    add_paper(db, 7, "From the demo backend", field="physics", subfield="jet-tagging", backend="mock")
    assert counts(ontology.tree(db, settings))["physical-sciences/physics"] == 4
    settings.show_demo_papers = False
    assert counts(ontology.tree(db, settings))["physical-sciences/physics"] == 3


def test_topic_matching_is_whole_word(client, settings):
    assert ontology.matches("ESM", "ESM embeddings of a protein")
    assert ontology.matches("esm", "We compare against ESM.") and ontology.matches("ESM", "(esm)")
    assert not ontology.matches("ESM", "We fine-tune ESMFold") and not ontology.matches("ESM", "an ensemble, resampled")
    assert ontology.matches("protein language model", "A Protein Language-Model for fitness")
    assert not ontology.matches("protein language model", "protein language", "model")      # not across title / abstract / keywords
    assert not ontology.matches("protein language model", "protein language models")        # a different word
    assert ontology.matches("Chemprop (D-MPNN)", "a Chemprop baseline") and ontology.matches("Chemprop (D-MPNN)", "Chemprop D-MPNN")
    assert not ontology.matches("CIFAR-10", "CIFAR-100 results") and ontology.matches("CIFAR-10", "trained on cifar 10.")

    db = client.app_ref.state.db
    a = add_paper(db, 1, "Fitness prediction from ESM embeddings", field="biology", subfield="protein-fitness-language-models")
    b = add_paper(db, 2, "We fine-tune ESMFold on a new family", field="biology", subfield="protein-fitness-language-models")
    c = add_paper(db, 3, "Mutation effects", abstract="Scored with a PROTEIN LANGUAGE MODEL.", field="biology")
    d = add_paper(db, 4, "Stability of designed binders", field="biology", subfield="protein-structure-design", keywords=["esm", "low-N"])
    add_paper(db, 5, "ESM and the Hubbard model", abstract="A physics paper that mentions a protein language model.", field="physics")
    ids = lambda nid: sorted(p["id"] for p in ontology.papers_for(nid, db, settings))
    assert ids(f"{PLM}/esm") == [a, d]                                          # not ESMFold, not the physics paper; keywords count
    assert ids(f"{PLM}/protein-language-model") == [c] and ids(f"{PLM}/low-n") == [d]
    # the subfield holds its own papers and those of its field found under its topics
    assert ids(PLM) == [a, b, c, d]
    n = counts(ontology.tree(db, settings))
    assert n["life-sciences-and-health/biology"] == 4 and n["life-sciences-and-health"] == 4 and n[""] == 5
    assert n["physical-sciences/physics"] == 1


# --------------------------------------------------------------------------- API
def test_api_tree_node_and_404(client, settings):
    db = client.app_ref.state.db
    a = add_paper(db, 1, "A transformer wave function for the Hubbard model", field="physics", subfield="neural-quantum-states")
    b = add_paper(db, 2, "Variational Monte Carlo on a laptop", field="physics", subfield="neural-quantum-states")
    r = client.get("/api/v1/ontology")
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "*"
    tree = r.json()
    assert tree == ontology.tree(db, settings)
    assert {k: tree[k] for k in ("id", "kind", "papers")} == {"id": "", "kind": "root", "papers": 2}
    assert "lib-2610" not in r.text                                             # counts only, no paper lists

    r = client.get(f"/api/v1/ontology/{NQS}")
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "*"
    body = r.json()
    assert set(body) == {"node", "ancestors", "registry_url", "library_url", "total", "limit", "offset", "papers"}
    node = body["node"]
    assert {k: node[k] for k in ("id", "kind", "papers")} == {"id": NQS, "kind": "subfield", "papers": 2}
    assert node["name"] == knowledge.subfield("physics", "neural-quantum-states")["name"]
    kids = {c["id"]: c for c in node["children"]}
    assert set(next(iter(kids.values()))) == {"id", "name", "kind", "summary", "papers"}
    assert kids[f"{NQS}/hubbard"]["papers"] == 1 and kids[f"{NQS}/variational-monte-carlo"]["papers"] == 1 and kids[f"{NQS}/dmrg"]["papers"] == 0
    assert [x["id"] for x in body["ancestors"]] == ["", "physical-sciences", "physical-sciences/physics"]
    assert body["registry_url"] == "http://testserver/api/v1/registry/physics" and body["library_url"] is None
    assert body["total"] == 2 and [p["id"] for p in body["papers"]] == [b, a]
    assert body["papers"][1] == {"id": a, "title": "A transformer wave function for the Hubbard model", "authors": ["Ada Person", "Research agent"],
                                 "field": "physics", "subfield": "neural-quantum-states", "url": f"http://testserver/papers/{a}"}

    field = client.get("/api/v1/ontology/physical-sciences/physics").json()
    assert field["registry_url"] == "http://testserver/api/v1/registry/physics" and field["library_url"] == "http://testserver/library?field=physics"
    page2 = client.get(f"/api/v1/ontology/{NQS}?limit=1&offset=1").json()
    assert page2["total"] == 2 and page2["limit"] == 1 and page2["offset"] == 1 and [p["id"] for p in page2["papers"]] == [a]
    topic = client.get(f"/api/v1/ontology/{NQS}/hubbard").json()
    assert topic["node"]["kind"] == "topic" and topic["node"]["children"] == [] and [p["id"] for p in topic["papers"]] == [a]
    root = client.get("/api/v1/ontology/").json()
    assert root["node"]["id"] == "" and root["ancestors"] == [] and root["registry_url"] is None and root["total"] == 2

    for bad in ("nope", "physical-sciences/nope", f"{NQS}/hubbard/deeper", "physics", "physical-sciences//physics"):
        r = client.get(f"/api/v1/ontology/{bad}")
        assert r.status_code == 404 and "error" in r.json(), bad
    assert {"/api/v1/ontology", "/api/v1/ontology/{node_id}"} <= set(client.get("/openapi.json").json()["paths"])


# --------------------------------------------------------------------------- page
def noscript(html: str) -> str:
    return re.search(r"<noscript>(.*?)</noscript>", html, re.DOTALL).group(1)


def test_fields_page_deep_links_and_the_list_without_javascript(client):
    db = client.app_ref.state.db
    a = add_paper(db, 1, "Hubbard <script>alert(1)</script> & co", field="physics", subfield="neural-quantum-states")
    r = client.get("/fields")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    html = r.text
    assert '<script src="/static/fields.js' in html and 'id="fg-graph"' in html and 'id="fg-data"' in html
    plain = noscript(html)                                                      # the whole tree down to subfields, as nested links
    assert '<ul class="fg-list">' in plain and plain.count("<ul") > 1 + 6
    reg = knowledge.load_all()
    assert plain.count("<a href=") == 6 + len(reg) + sum(len(f["subfields"]) for f in reg.values())
    for nid in ("physical-sciences", "physical-sciences/physics", NQS, "mathematics-and-reasoning/math-reasoning/algorithmic-reasoning"):
        assert f'<a href="/fields/{nid}">' in plain, nid
    assert f"{NQS}/hubbard" not in plain                                        # topics are listed on their subfield's page
    assert f'href="/papers/{a}"' in html                                        # the root lists every paper

    r = client.get(f"/fields/{NQS}")
    assert r.status_code == 200
    html = r.text
    plain = noscript(html)
    assert f'<a href="/fields/{NQS}/hubbard">hubbard</a> <span class="n">1</span>' in plain
    assert f'<a href="/fields/{NQS}/dmrg">DMRG</a> <span class="n">0</span>' in plain
    assert '<a href="/fields/physical-sciences/physics">' in html and '<a href="/fields">' in html     # the trail back up
    assert 'href="/registry' not in html and 'href="/api/' not in html    # the registry is for machines: no visible link
    assert f'<a href="/papers/{a}">Hubbard &lt;script&gt;alert(1)&lt;/script&gt; &amp; co</a>' in html
    assert "<script>alert(1)" not in html                                       # neither in the markup nor in the embedded JSON
    seed = json.loads(re.search(r'<script type="application/json" id="fg-data">(.*?)</script>', html, re.DOTALL).group(1))
    assert seed["node"]["id"] == NQS and seed["papers"][0]["title"] == "Hubbard <script>alert(1)</script> & co"
    assert seed["papers"][0]["url"] == f"/papers/{a}" and seed["registry_url"] == "/api/v1/registry/physics"

    field = client.get("/fields/physical-sciences/physics").text
    assert 'href="/registry' not in field and 'href="/api/' not in field and '<a href="/library?field=physics">' in field
    assert f'<a href="/fields/{NQS}">' in noscript(field)
    topic = client.get(f"/fields/{NQS}/hubbard")
    assert topic.status_code == 200 and "<ul" not in noscript(topic.text) and f'href="/papers/{a}"' in topic.text
    assert f'href="/papers/{a}"' not in client.get(f"/fields/{NQS}/dmrg").text
    assert client.get("/fields/").status_code == 200
    for bad in ("/fields/nope", "/fields/physical-sciences/nope", f"/fields/{NQS}/hubbard/deeper"):
        assert client.get(bad).status_code == 404, bad


def test_papers_page_through_without_javascript(client):
    db = client.app_ref.state.db
    for i in range(1, 36):
        add_paper(db, i, f"Operator study {i}", field="scientific-ml", subfield="operator-learning")
    nid = "physical-sciences/scientific-ml/operator-learning"
    first = client.get(f"/fields/{nid}").text
    assert first.count('href="/papers/') == 30 and '<a href="?offset=30">Next 5</a>' in first
    rest = client.get(f"/fields/{nid}?offset=30").text
    assert rest.count('href="/papers/') == 5 and "?offset=" not in rest and 'href="/papers/lib-2610-00001"' in rest


def test_navigation_sitemap_and_llms_txt(client):
    home = client.get("/").text
    nav = home[home.index("<nav"):home.index("</nav>")]
    assert nav.index('href="/library"') < nav.index('<a href="/fields">Fields</a>')
    assert "<footer" not in home.replace('<footer class="site-foot"><a href="/privacy-policy">Privacy policy</a></footer>', "") and 'href="/fields"' in home.split("</header>")[0]
    sm = client.get("/sitemap.xml").text
    reg = knowledge.load_all()
    assert "/fields</loc>" in sm and "/fields/physical-sciences</loc>" in sm and "/fields/physical-sciences/physics</loc>" in sm
    assert f"/fields/{NQS}</loc>" in sm and f"{NQS}/hubbard" not in sm          # topics are not in the sitemap
    assert sm.count("/fields") == 1 + 6 + len(reg) + sum(len(f["subfields"]) for f in reg.values())
    llms = client.get("/llms.txt").text
    assert "/api/v1/ontology)" in llms and llms.index("/api/v1/ontology") < llms.index("## Papers")


def test_graph_script_inserts_text_only_and_styles_stay_in_the_stylesheet(client):
    js = client.get("/static/fields.js").text
    for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert risky not in js, risky
    assert "createTextNode" in js and "history.pushState" in js and "popstate" in js
    assert "fill:" not in js and "stroke:" not in js and "#" not in re.sub(r"`[^`]*`|'[^']*'", "", js)   # no colours set from script
    css = client.get("/static/style.css").text
    block = css[css.index("field graph (/fields): begin"):css.index("field graph: end")]
    assert ".fg-cols { grid-template-columns: minmax(0, 1fr); }" in block and ":focus-visible" in block
    assert not re.search(r"#[0-9a-fA-F]{3,6}\b", block)                         # only the shared colour variables
    page = client.get("/fields").text
    assert "style=" not in page[page.index('<div class="fg"'):page.index("</main>")]
