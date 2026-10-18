"""The platform end to end with the mock agent: seed -> questions -> brief -> repository -> runs ->
paper PDF -> checks -> publish -> library and machine-readable views. Plus the access rules."""
import json
import tarfile
from pathlib import Path

from conftest import confirmed, FakeResolver, needs_tex, sign_in, wait_for

SEED = "Does heavy-ball momentum help on badly conditioned least squares problems?"
J = {"Content-Type": "application/json"}


def start_project(client, seed=SEED):
    r = client.post("/api/projects", json={"seed": seed})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def to_approval(client, pid):
    s = wait_for(client, pid, {"awaiting_answers"})
    answers = {q["id"]: q["options"][0] for q in s["questions"]["questions"]}
    answers["notes"] = "keep it small"
    assert client.post(f"/api/projects/{pid}/answers", json={"answers": answers}).status_code == 200
    return wait_for(client, pid, {"awaiting_approval"})


# --------------------------------------------------------------------------- public pages
def test_public_pages_and_empty_library(client):
    home = client.get("/new")
    assert home.status_code == 200 and "Research has" in home.text and 'name="seed"' in home.text and 'href="/library"' in home.text
    lib = client.get("/library")
    assert lib.status_code == 200 and "No papers have been published yet" in lib.text
    for path in ("/login", "/healthz", "/robots.txt", "/sitemap.xml", "/llms.txt", "/llms-full.txt", "/feed.json",
                 "/feed.atom", "/api/v1/papers", "/api/v1/fields", "/api/v1/registry", "/openapi.json"):
        assert client.get(path).status_code == 200, path
    assert client.get("/api/v1/papers").json() == {"total": 0, "limit": 25, "offset": 0, "results": []}
    assert client.get("/papers/lib-2610-00001").status_code == 404
    assert client.get("/papers/2610.00001").status_code == 404
    for gone in ("/about", "/registry", "/registry/robotics"):      # pages removed from the site; the registry stays as an API
        assert client.get(gone).status_code == 404, gone
    assert "/registry" not in client.get("/sitemap.xml").text and "/about" not in client.get("/sitemap.xml").text
    assert client.get("/api/v1/registry/robotics").status_code == 200 and client.get("/api/v1/registry/no-such-field").status_code == 404
    assert client.get("/papers/../../etc/passwd").status_code == 404


def test_requires_sign_in(client):
    assert client.post("/api/projects", json={"seed": SEED}).status_code == 401
    assert client.get("/api/projects/0123456789ab").status_code == 401
    r = client.get("/projects", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    # the prompt box remembers the seed through sign-in
    r = client.post("/start", data={"seed": SEED}, follow_redirects=False)
    assert r.headers["location"] == "/login"
    r = sign_in(client)
    assert r.status_code == 303 and r.headers["location"].startswith("/p/")


def test_dev_code_is_checked_and_rate_limited(client):
    for _ in range(8):
        r = sign_in(client, "wrong-code")
        assert r.headers["location"] == "/login?error=code"
    r = sign_in(client)                                   # the right code is refused once the limit is hit
    assert r.headers["location"] == "/login?error=attempts"
    assert "Too many attempts" in client.get(r.headers["location"]).text
    assert client.get("/projects", follow_redirects=False).status_code == 303


def test_an_old_allow_list_no_longer_blocks_compute(make_client):
    c = make_client(login="stranger", allowed_users={"mihir-chauhan"})
    sign_in(c)
    assert c.post("/api/projects", json={"seed": SEED}).status_code == 200      # sign-up is open: anyone signed in runs studies
    assert c.get("/library").status_code == 200
    r = c.post("/start", data={"seed": SEED}, follow_redirects=False)
    assert r.headers["location"].startswith("/p/")


def test_cross_site_and_non_json_posts_are_refused(client):
    sign_in(client)
    assert client.post("/api/projects", json={"seed": SEED}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/projects", data={"seed": SEED}).status_code == 415
    assert client.post("/api/projects", json={"seed": "too short"}).status_code == 400


def test_projects_are_private_to_their_owner(make_client):
    a = make_client(login="alice")
    sign_in(a)
    pid = start_project(a)
    b = make_client(login="bob")
    sign_in(b)
    assert b.get(f"/api/projects/{pid}").status_code == 404
    assert b.get(f"/p/{pid}/paper.pdf").status_code == 404
    assert b.post(f"/api/projects/{pid}/cancel", json={}).status_code == 404
    a.app_ref.state.runner.wait_idle()
    b.app_ref.state.runner.wait_idle()


# --------------------------------------------------------------------------- credits
def test_credits_hold_paywall_and_test_checkout(make_client):
    c = make_client(signup_credits=50)
    sign_in(c)
    assert "50 credits" in c.get("/").text.split('class="who-link"')[1].split("</a>")[0]
    pid = start_project(c)
    s = to_approval(c, pid)
    assert s["est_credits"] > 50 and s["estimate"]["total"] == s["est_credits"]
    r = c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid))
    assert r.status_code == 402 and "Add credits" in r.json()["error"]
    assert c.get(f"/api/projects/{pid}").json()["status"] == "awaiting_approval"      # nothing started, nothing held
    assert c.post("/api/credits/checkout", json={"pack": "nope"}).status_code == 400
    r = c.post("/api/credits/checkout", json={"pack": "starter"})
    assert r.json()["balance"] == 1050 and r.json()["test_mode"] is True
    page = c.get("/credits").text
    assert "Test mode" in page and "test purchase" in page
    c.app_ref.state.runner.wait_idle()


# --------------------------------------------------------------------------- the whole pipeline
@needs_tex
def test_end_to_end_pipeline_and_library(client, fake_github, settings):
    sign_in(client)
    pid = start_project(client)
    s = wait_for(client, pid, {"awaiting_answers"})
    assert 3 <= len(s["questions"]["questions"]) <= 5 and s["stations"][0]["state"] == "active"
    # answers are only accepted in the right state and only for known question ids
    s = to_approval(client, pid)
    assert s["brief"]["hypotheses"] and s["brief"]["baselines"] and s["answers"]["notes"] == "keep it small"
    assert client.post(f"/api/projects/{pid}/answers", json={"answers": {}}).status_code == 409
    assert client.post(f"/api/projects/{pid}/publish", json={}).status_code == 409      # nothing to publish yet
    before = s["balance"]

    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    s = wait_for(client, pid, {"done", "failed"}, timeout=420)
    assert s["status"] == "done", s["error"]
    c = s["checks"]
    assert c["passed"] and c["pdf"] and c["ready"] and c["citations"] == {"cited": 3, "cited_verified": 3, "ok": True}
    assert c["runs_ok"] == 30 and set(c["systems"]) == {"GD", "Adam", "Momentum"} and c["seeds"] == 3
    assert s["has_pdf"] and "Momentum" in s["table_md"] and s["figures"]
    assert [x["state"] for x in s["stations"]][:7] == ["done"] * 7
    kinds = {e["kind"] for e in s["events"]}
    assert {"phase", "artifact"} <= kinds
    # credits: the hold was released and only usage was charged
    assert 0 < s["charged_credits"] <= s["est_credits"] and s["balance"] == before - s["charged_credits"]

    # repository: created once under the user, pushed, with the harness layout and an honest author block
    assert len(fake_github.created) == 1 and fake_github.pushed and s["repo_url"].startswith("https://github.com/tester/")
    ws = next((settings.workspaces_dir / "tester").iterdir())
    for rel in ("BRIEF.md", "README.md", "LICENSE", "state.json", "research.yaml", "results/runs.jsonl", "paper/main.tex", "paper/main.pdf",
                "paper/citations.json", "results/platform_check.json", "method/run.py"):
        assert (ws / rel).exists(), rel
    author = (ws / "paper" / "sections" / "author.tex").read_text()
    assert "Test Researcher" in author and "autonomous AI research pipeline" in author and "peer" not in author.lower()
    import subprocess
    log = subprocess.run(["git", "log", "--format=%an|%s"], cwd=ws, capture_output=True, text=True).stdout
    assert "Test Researcher|scaffold" in log and "checks: final verification report" in log
    assert subprocess.run(["git", "status", "--porcelain"], cwd=ws, capture_output=True, text=True).stdout.strip() == ""

    pdf = client.get(f"/p/{pid}/paper.pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    fig = client.get(f"/p/{pid}/figure/{s['figures'][0]}")
    assert fig.status_code == 200 and fig.content[:4] == b"\x89PNG"
    assert client.get(f"/p/{pid}/figure/..%2F..%2Fstate.json").status_code == 404

    # ---- publish
    r = client.post(f"/api/projects/{pid}/publish", json={"make_repo_public": True})
    assert r.status_code == 200, r.text
    paper_id = r.json()["paper_id"]
    assert r.json()["repo_public"] is True and list(fake_github.visibility.values()) == [False]
    assert client.post(f"/api/projects/{pid}/publish", json={}).json()["paper_id"] == paper_id      # idempotent
    assert client.get(f"/api/projects/{pid}").json()["stations"][-1]["state"] == "done"
    # publishing is submitting to the venue: the paper is public at once and its first review round runs in the background
    assert r.json()["status"] == "submitted"
    assert client.app_ref.state.runner.wait_idle(120)
    review = client.get(f"/api/projects/{pid}").json()["review"]
    assert review["status"] == "accepted" and review["round"] == 1 and review["decision"]["decision"] == "accept"      # the demo panel accepts
    assert len(review["reviews"]) == 3 and review["waiting_for_direction"] is False

    anon = client.__class__(client.app_ref, base_url="http://testserver")      # a reader who never signed in
    page = anon.get(f"/papers/{paper_id}")
    assert page.status_code == 200
    assert "not peer reviewed" not in page.text.lower() and "ai-generated" not in page.text.lower()
    for needle in ("research pipeline", "citation_title", "application/ld+json", "Test Researcher", "3/3 verified",
                   "Accepted, score 7.33 of 10, 3 reviewers", "Decision: accepted", "Reviewer 1"):
        assert needle in page.text, needle
    assert "Mock reviewer 1" not in page.text and "(no model)" not in page.text         # double blind: seats, not systems
    rec = anon.get(f"/papers/{paper_id}.json").json()
    assert rec["id"] == paper_id and rec["ai_generated"] is True and "peer_reviewed" not in rec
    assert rec["status"] == "accepted" and rec["review"]["score"] == 7.33 and len(rec["review"]["rounds"][0]["reviews"]) == 3
    checks = [x["number_check"] for x in rec["review"]["rounds"][0]["reviews"]]
    assert all(x["status"] == "pass" and x["checked"] >= 3 for x in checks)      # the mock panel recomputed the traced means
    assert [a["name"] for a in rec["authors"]] == ["Test Researcher"] and "research pipeline" in rec["authors"][0]["role"]
    assert rec["repository"]["url"] == s["repo_url"] and len(rec["repository"]["commit"]) == 40
    assert len(rec["references"]) == 3 and all(x["status"] == "verified" and x["url"] for x in rec["references"])
    assert rec["provenance"]["runs_ok"] == 30
    assert "readiness_check" not in rec["provenance"] and "warnings" not in rec["provenance"]      # the pipeline's own notes are not the public's
    assert any(m["system"] == "Momentum" and m["n"] == 3 for m in rec["results"])
    assert rec["links"]["pdf"] == f"http://testserver/papers/{paper_id}/pdf"
    assert anon.get(f"/papers/{paper_id}/pdf").content[:4] == b"%PDF"
    assert "@misc{" in anon.get(f"/papers/{paper_id}.bib").text
    assert anon.get(f"/papers/{paper_id}.txt").status_code == 200
    src = anon.get(f"/papers/{paper_id}/source.tar.gz")
    tar = Path(settings.data_dir) / "src.tar.gz"
    tar.write_bytes(src.content)
    with tarfile.open(tar) as tf:
        names = tf.getnames()
    assert "results/runs.jsonl" in names and "paper/main.tex" in names and "method/run.py" in names
    meta = json.loads((settings.library_dir / paper_id / "metadata.json").read_text())
    assert meta["id"] == paper_id

    # ---- listings and machine-readable index
    assert paper_id in anon.get("/library").text and paper_id in anon.get("/new").text     # the landing page lists no papers
    api = anon.get("/api/v1/papers", params={"q": "momentum least squares"}).json()
    assert api["total"] == 1 and api["results"][0]["id"] == paper_id
    assert anon.get("/api/v1/papers", params={"q": "zebrafish"}).json()["total"] == 0
    assert anon.get("/api/v1/search", params={"q": "momentum"}).json()["results"][0]["id"] == paper_id
    assert anon.get(f"/api/v1/papers/{paper_id}").headers["access-control-allow-origin"] == "*"
    for path, needle in (("/llms.txt", f"/papers/{paper_id}.json"), ("/llms-full.txt", "### References (verified)"),
                         ("/sitemap.xml", f"/papers/{paper_id}</loc>"), ("/feed.atom", paper_id)):
        assert needle in anon.get(path).text, path
    assert anon.get("/feed.json").json()["items"][0]["url"].endswith(paper_id)
    assert anon.get(f"/p/{pid}/paper.pdf", follow_redirects=False).status_code == 303      # the workspace stays private

    # ---- the same workspace imported as a seed-corpus paper: the byline is the study's codename, never a person
    from rhweb import library
    db = client.app_ref.state.db
    user = db.one("SELECT * FROM users WHERE login='tester'")
    seeded = library.publish_workspace(db, settings, ws, user=user, repo_url="https://github.com/tester/papers/tree/main/x", field="physics",
                                       backend_name="claude", model="test", resolver=FakeResolver(), origin="seed-corpus", commit_sha="a" * 40)
    assert seeded["id"] != paper_id and len(seeded["authors"]) == 1 and seeded["authors"][0]["codename"] is True
    code = seeded["authors"][0]["name"]
    assert library.CODENAME.fullmatch(code) and "not a person" in seeded["authors"][0]["role"] and "Test Researcher" not in json.dumps(seeded["authors"])
    assert seeded["commit_sha"] == "a" * 40 and seeded["ai"]["origin"] == "seed-corpus"
    page = anon.get(f"/papers/{seeded['id']}").text
    assert "seed corpus" in page and "gave the research seed" not in page
    bib = anon.get(f"/papers/{seeded['id']}.bib").text
    assert "author = {{" + code + "}}" in bib and "Stemma library" in bib and "autonomous AI research pipeline" in bib
    assert anon.get("/api/v1/fields").json()["fields"]


@needs_tex
def test_unverifiable_citations_block_the_study_and_publishing(make_client, settings):
    """If the references cannot be verified the study fails its checks and cannot be published."""
    import rhweb.app as appmod
    from fastapi.testclient import TestClient
    app = appmod.create_app(settings, github_for=lambda u: None, resolver=FakeResolver(arxiv={}, doi={}),
                            dev_identity={"login": "tester", "name": "Test Researcher"})
    c = TestClient(app, base_url="http://testserver")
    sign_in(c)
    pid = start_project(c)
    to_approval(c, pid)
    c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid))
    s = wait_for(c, pid, {"done", "failed"}, timeout=420)
    assert s["status"] == "failed" and "cited reference" in s["error"]
    assert s["checks"]["citations"]["cited_verified"] == 0 and s["checks"]["pdf"] is True
    assert s["repo_url"] is None                                   # no GitHub credential: local repository only
    assert c.post(f"/api/projects/{pid}/publish", json={}).status_code == 409
    assert c.get("/api/v1/papers").json()["total"] == 0
    assert s["charged_credits"] > 0                                # usage is still charged, the rest of the hold returned


# --------------------------------------------------------------------------- restarts
def test_restart_resumes_or_fails_interrupted_work(client):
    from rhweb.agent.backends import AgentError
    sign_in(client)
    runner, db, ledger = client.app_ref.state.runner, client.app_ref.state.db, client.app_ref.state.ledger
    uid = db.one("SELECT id FROM users WHERE login='tester'")["id"]

    class Stub:                                    # a backend whose run fails at once: enough to see the run was resumed
        name, model = "mock", "stub"
        ran = []

        def run(self, ctx):
            Stub.ran.append((ctx.project_id, ctx.resume))
            raise AgentError("stub backend stops here")

        def brief(self, seed, answers, questions=None, classes=None):
            from rhweb.agent.backends import MockBackend
            return MockBackend().brief(seed, answers, questions, classes=classes)

    pids = [start_project(client) for _ in range(3)]
    for pid in pids:
        to_approval(client, pid)
    runner.wait_idle()
    resumable, exhausted, intake = pids
    for pid in (resumable, exhausted):
        ledger.hold(uid, pid, 100)
    db.update_project(resumable, status="running", attempts=1)
    db.update_project(exhausted, status="running", attempts=3)
    db.update_project(intake, status="briefing")
    before = ledger.balance(uid)
    runner.backend = Stub()
    assert runner.resume_interrupted() == 2        # the run that was going, and the brief that was being written
    assert runner.wait_idle(60)
    r, e, i = (client.get(f"/api/projects/{p}").json() for p in pids)
    assert Stub.ran and Stub.ran[0][0] == resumable
    assert r["status"] == "failed" and "stub backend" in r["error"]
    assert e["status"] == "failed" and "interrupted three times" in e["error"]
    assert i["status"] == "awaiting_approval" and i["brief"] and not i["error"]      # the brief is written again from what is stored
    # both holds were released; only the resumed run was charged for the seconds it used
    assert ledger.balance(uid) == before + 200 - r["charged_credits"] and e["charged_credits"] == 0


def test_phone_layout_rules_keep_wide_tables_inside_the_page(client):
    """Both pages that show a results table collapse to one column that may shrink below the table's width."""
    css = client.get("/static/style.css").text
    phone = css[css.index("@media (max-width: 860px)"):]
    assert ".study { grid-template-columns: minmax(0, 1fr);" in phone and ".paper { grid-template-columns: minmax(0, 1fr); }" in phone
    assert ".scroll-x { overflow-x: auto; }" in css
    js = client.get("/static/project.js").text
    assert "h('div', {class: 'scroll-x', tabindex: '0', role: 'region', 'aria-label': 'Table'}, h('table'" in js and "h('strong', {}, m[1])" in js and "h('u', {}, m[1])" in js


def test_byline_is_the_person_or_a_codename_and_the_provenance_note_stays():
    from rhweb import pipeline
    a, b = pipeline.codename("study-one"), pipeline.codename("study-two")
    assert a == pipeline.codename("study-one") and a != b                    # stable per study, different between studies
    from rhweb.library import CODENAME
    assert CODENAME.fullmatch(a) and CODENAME.fullmatch(b)
    seed = pipeline.author_tex("Stemma", "Mihir Chauhan", "mihir-chauhan", "https://github.com/x/y", "seed-corpus", key="study-one")
    assert a in seed and "Mihir" not in seed and "not a person" in seed and pipeline.PROVENANCE_PHRASE in seed
    user = pipeline.author_tex("Stemma", "Test Researcher", "tester", None)
    assert "Test Researcher" in user and pipeline.PROVENANCE_PHRASE in user
    for block in (seed, user):
        assert "research agent" not in block.lower() and "peer reviewed" not in block.lower() and "ai-generated" not in block.lower()


def test_minimum_length_is_four_pages_with_no_maximum():
    from rhweb import pipeline
    short = pipeline.require_pages({"passed": True, "pdf": True, "pages": 3, "reasons": []}, 4)
    assert short["passed"] is False and "minimum is 4" in short["reasons"][0]
    for pages in (4, 9, 40):
        assert pipeline.require_pages({"passed": True, "pdf": True, "pages": pages, "reasons": []}, 4)["passed"] is True
    from rhweb.config import load_settings
    assert load_settings({"RH_DATA_DIR": "/tmp/rh-min-pages-test"}).min_pages == 4 and load_settings({"RH_DATA_DIR": "/tmp/rh-min-pages-test"}).brand == "Stemma"


def test_study_chat_is_read_only_and_owner_only(client, make_client):
    sign_in(client)
    pid = start_project(client)
    wait_for(client, pid, {"awaiting_answers"})
    assert client.get(f"/api/projects/{pid}/chat").json() == {"messages": []}
    assert client.post(f"/api/projects/{pid}/chat", json={"message": ""}).status_code == 400
    r = client.post(f"/api/projects/{pid}/chat", json={"message": "How many runs are logged?"})
    assert r.status_code == 200
    msgs = r.json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"] and "How many runs" in msgs[0]["text"] and "logged" in msgs[1]["text"]
    assert client.get(f"/api/projects/{pid}/chat").json()["messages"] == msgs
    other = make_client(login="someone-else", name="Someone Else")           # same server state, another account
    sign_in(other)
    assert other.get(f"/api/projects/{pid}/chat").status_code == 404
    assert other.post(f"/api/projects/{pid}/chat", json={"message": "hello there"}).status_code == 404


def test_the_brief_can_be_revised_before_approval_only(client):
    sign_in(client)
    pid = start_project(client)
    assert client.post(f"/api/projects/{pid}/brief/revise", json={"note": "use five seeds"}).status_code == 409    # no brief yet
    to_approval(client, pid)
    assert client.post(f"/api/projects/{pid}/brief/revise", json={"note": ""}).status_code == 400
    assert client.post(f"/api/projects/{pid}/brief/revise", json={"note": "Use five seeds instead of three."}).status_code == 200
    s = wait_for(client, pid, {"awaiting_approval"})
    assert "five seeds" in s["answers"]["notes"] and s["brief"]


def test_signed_in_pages_carry_the_list_of_studies_for_the_sidebar(client):
    sign_in(client)
    pid = start_project(client)
    wait_for(client, pid, {"awaiting_answers"})
    assert f"/p/{pid}" in client.get("/projects").text
