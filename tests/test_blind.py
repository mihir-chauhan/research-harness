"""Double-blind reviews and a hidden pipeline: nothing the site stores for the public or sends to a
browser names a model, a vendor, a tool or the machine. Also the wording: the person is the author."""
from __future__ import annotations

import gzip
import io
import json
import re
import sqlite3
import tarfile
from pathlib import Path

import pytest

from rhweb import blind
from rhweb import review as rv

from conftest import confirmed, sign_in, wait_for

ROOT = Path(__file__).resolve().parent.parent
HINT = re.compile(r"claude|anthropic|openai|codex|chatgpt|\bgpt-\d|\bopus\b|sonnet|haiku|gemini|sandbox-exec|model famil|"
                  r"\bCLI\b|/Users/|/private/tmp|pumpkinpies", re.I)
OLD_1 = "Claude opus (Anthropic, via Claude Code)"
OLD_2 = "OpenAI (via Codex CLI, its default model)"


# ----------------------------------------------------------------------------- text
def test_scrub_removes_tools_vendors_urls_and_host_paths():
    out = blind.scrub("Reviewer 2 (OpenAI (via Codex CLI, its default model)) did not return a review: ReviewError: codex exited 1: "
                      "ERROR: You've hit your usage limit. Visit https://chatgpt.com/codex/settings/usage to purchase more credits")
    assert not HINT.search(out) and "temporarily unavailable" in out
    out = blind.scrub("cat /private/tmp/claude-501/-Users-someone-x/tasks/a.output; ls /Users/someone/Donna/x.py; edit CLAUDE.md and .claude/settings.json")
    assert not HINT.search(out) and "someone" not in out
    assert blind.scrub("claude exited 2: Invalid API key for sonnet") == "it stopped with code 2"
    assert blind.scrub("12 runs logged") == "12 runs logged" and blind.scrub(None) == ""


def test_scrub_prose_keeps_research_content_and_maps_seats():
    kept = "We fine-tune GPT-2 on OpenAI Gym traces and a sonnet corpus."
    assert blind.scrub_prose(kept) == kept
    out = blind.scrub_prose("I ran this with Claude Code. As an AI model made by Anthropic I cannot say.")
    assert not re.search(r"claude|anthropic", out, re.I)
    out = blind.scrub_prose("Claude passed it; OpenAI failed it. The OpenAI reviewer is right. Codex's check stands; the Claude reviewer missed it.",
                            {"Claude": 1, "OpenAI": 2, "Codex": 2})
    assert out == "Reviewer 1 passed it; Reviewer 2 failed it. Reviewer 2 is right. Reviewer 2's check stands; Reviewer 1 missed it."


def test_public_drops_identity_keys_at_any_depth():
    rec = {"reviews": [{"slot": 2, "reviewer": {"family": "openai", "model": "gpt-9", "label": OLD_2}, "access": "agent with file access",
                        "duration_s": 3.2, "summary": "fine"}],
           "meta_review": {"chair": {"family": "anthropic", "model": "claude-x", "label": OLD_1}, "text": "ok"},
           "response": {"author": {"label": "Stemma author agent", "model": "Claude (sonnet) via Claude Code"}, "text": "t"},
           "directions": [{"author": {"login": "ada", "name": "Ada"}, "text": "do it"}]}
    out = blind.public(rec)
    assert not HINT.search(json.dumps(out))
    assert out["reviews"][0]["reviewer"] == {"label": "Reviewer 2"} and out["meta_review"]["chair"] == {"label": "Area chair"}
    assert out["directions"][0]["author"] == {"login": "ada", "name": "Ada"}          # a person stays a person
    assert blind.public(out) == out
    assert blind.public_ai({"generated": True, "backend": "claude", "model": "Claude Sonnet via Claude Code", "origin": "user"}) == \
        {"generated": True, "origin": "user"}


# ----------------------------------------------------------------------------- reviews as they are written
def test_a_round_stores_blind_identities_and_blind_errors():
    from rhweb.agent.reviewers import MockReviewer
    good = MockReviewer(label=OLD_1, model="claude-opus-9")
    bad = MockReviewer(label=OLD_2, model="gpt-9", error=rv.ReviewError("codex exited 1: usage limit, see https://chatgpt.com/codex"))
    chair = MockReviewer(label=OLD_1)
    ident = rv.reviewer_identity(good, slot=1)
    assert ident == {"label": "Reviewer 1"} and rv.reviewer_identity(chair, chair=True) == {"label": "Area chair"}
    f = rv._failure(rv.reviewer_identity(bad, slot=2), bad.error)
    assert not HINT.search(json.dumps(f)) and f["reviewer"] == {"label": "Reviewer 2"}
    raw = {"scores": {c: 6 for c in rv.CRITERIA}, "overall": 6, "recommendation": "revise", "confidence": 3,
           "summary": "Checked with Claude Code in /Users/someone/ws.", "strengths": ["made by Anthropic"], "number_check": {"status": "pass", "checked": 3, "mismatches": []},
           "_backend": {"model": "claude-opus-9", "access": "agent with file access via Codex CLI", "duration_s": 12.5, "runs_code": True},
           "reproduction": {"status": "pass", "runs_rerun": 1, "compared": 2, "mismatches": [], "notes": "ran under sandbox-exec"}}
    review = rv.normalize_review(raw, ident, 1)
    assert not HINT.search(json.dumps(review)), json.dumps(review)
    assert "model" not in review["reviewer"] and "access" not in review and "duration_s" not in review
    meta = rv.normalize_meta_review({"recommendation": "revise", "text": "Codex is right; I am Claude.", "_backend": {"model": "claude-opus-9"}}, chair, 1)
    assert meta["chair"] == {"label": "Area chair"} and not HINT.search(json.dumps(meta))


def test_decision_and_markdown_name_seats_only():
    def one(slot, status="pass"):
        return {"reviewer": {"label": f"Reviewer {slot}"}, "slot": slot, "round": 1, "scores": {c: 9 for c in rv.CRITERIA}, "overall": 9.0,
                "confidence": 3, "recommendation": "accept", "summary": "s", "strengths": [], "weaknesses": [], "questions": [],
                "required_changes": [], "number_check": {"status": status, "checked": 2, "mismatches": []},
                "reproduction": {"status": "pass", "runs_rerun": 1, "compared": 1, "mismatches": [], "required": True}, "created": "2026"}
    d = rv.decide([one(1), one(2, "fail")], final_round=False, integrity_ok=True)
    assert d["number_check_failed"] == ["Reviewer 2"] and any("Reviewer 2 found numbers" in r for r in d["reasons"])
    md = rv.render_review_md(one(2), "##")
    assert md.splitlines()[0] == "## Reviewer 2 (round 1)"
    assert rv.render_meta_md({"chair": {"label": "Area chair"}, "round": 1, "recommendation": "revise", "text": "t"}).splitlines()[0] == \
        "### Meta-review by the area chair, round 1"


# ----------------------------------------------------------------------------- rows stored before the rule
def _old_db(path) -> sqlite3.Connection:
    from rhweb.db import DB
    DB(path)
    c = sqlite3.connect(path)
    c.execute("PRAGMA user_version=0")
    c.execute("INSERT INTO users(id, login, name, auth, created) VALUES (1, 'ada', 'Ada', 'dev', 'now')")
    c.execute("INSERT INTO projects(id, user_id, seed, status, backend, workspace, error, created, updated) VALUES "
              "('aaaaaaaaaaaa', 1, 'seed', 'done', 'claude', '/Users/someone/data/workspaces/ada/ws', ?, 'now', 'now')",
              (f"The review round did not finish: only 1 of 2 reviewers returned a valid review; the venue requires at least 2: {OLD_2}: "
               "ReviewError: codex exited 1: ERROR: usage limit. Visit https://chatgpt.com/codex/settings/usage It can be run again.",))
    for kind, msg in (("log", f"Reviewer 1 ({OLD_1}): overall 4.5, reject, number check pass"),
                      ("error", f"Reviewer 2 ({OLD_2}) did not return a review: ReviewError: codex exited 1: usage limit"),
                      ("cmd", "cat /private/tmp/claude-501/-Users-someone-data/tasks/x.output; /Users/someone/data/workspaces/ada/ws/run.sh")):
        c.execute("INSERT INTO events(project_id, ts, kind, message) VALUES ('aaaaaaaaaaaa', 'now', ?, ?)", (kind, msg))
    decision = {"round": 1, "decision": "reject", "reasons": [f"number check failed: {OLD_1}, {OLD_2} found numbers in the paper that do not match the logs"],
                "number_check_failed": [OLD_1, OLD_2], "reproduction_failed": [OLD_2], "failed_reviewers": []}
    c.execute("INSERT INTO papers(id, user_id, title, abstract, authors, ai, decision, status, published_at, updated_at) VALUES "
              "('lib-2610-00001', 1, 'T', 'A paper about GPT-2.', '[]', ?, ?, 'rejected', 'now', 'now')",
              (json.dumps({"generated": True, "backend": "claude", "model": "Claude Sonnet 5.5 via Claude Code (author); Claude Opus 5.5 (auditor)",
                           "origin": "user"}), json.dumps(decision)))
    rows = [("review", {"family": "anthropic", "model": "claude-opus-5-5", "label": OLD_1},
             {"reviewer": {"family": "anthropic", "model": "claude-opus-5-5", "label": OLD_1}, "slot": 1, "summary": "ok", "access": "agent with file access",
              "duration_s": 5}),
            ("review", {"family": "openai", "model": "gpt-6-astra", "label": OLD_2},
             {"reviewer": {"family": "openai", "model": "gpt-6-astra", "label": OLD_2}, "slot": 2, "summary": "The paper compares GPT-2 runs."}),
            ("meta_review", {"family": "anthropic", "model": "claude-opus-5-5", "label": OLD_1},
             {"chair": {"family": "anthropic", "model": "claude-opus-5-5", "label": OLD_1},
              "text": "Claude passed it; OpenAI failed it on one item. The OpenAI reviewer is right. Codex's failed check stands."}),
            ("decision", {"label": "Stemma decision rule"}, decision),
            ("direction", {"login": "ada", "name": "Ada"}, {"text": "Run the controls."}),
            ("response", {"label": "Stemma author agent", "model": "Claude (sonnet) via Claude Code"}, {"text": "Done as directed."})]
    for kind, author, body in rows:
        c.execute("INSERT INTO reviews(paper_id, round, kind, author, body, created) VALUES ('lib-2610-00001', 1, ?, ?, ?, 'now')",
                  (kind, json.dumps(author), json.dumps(body)))
    c.commit()
    return c


def test_migration_rewrites_old_rows_and_is_idempotent(tmp_path):
    c = _old_db(tmp_path / "p.db")
    first = blind.migrate(c)
    c.commit()
    assert first["reviews"] >= 4 and first["papers"] == 1 and first["projects"] == 1 and first["events"] == 3
    dump = "\n".join(json.dumps(r) for t, cols in (("reviews", "*"), ("papers", "*"), ("events", "*"), ("projects", "backend, error"))
                         for r in c.execute(f"SELECT {cols} FROM {t}").fetchall())       # the workspace path is never served
    hits = [m.group(0) for m in HINT.finditer(dump) if m.group(0).lower() != "gpt-2"]
    assert hits == [], hits
    assert "A paper about GPT-2." in dump and "The paper compares GPT-2 runs." in dump          # research content is untouched
    meta = json.loads(c.execute("SELECT body FROM reviews WHERE kind='meta_review'").fetchone()[0])
    assert meta["text"] == "Reviewer 1 passed it; Reviewer 2 failed it on one item. Reviewer 2 is right. Reviewer 2's failed check stands."
    assert [json.loads(a) for (a,) in c.execute("SELECT author FROM reviews WHERE kind='review' ORDER BY id")] == [{"label": "Reviewer 1"}, {"label": "Reviewer 2"}]
    d = json.loads(c.execute("SELECT decision FROM papers").fetchone()[0])
    assert d["number_check_failed"] == ["Reviewer 1", "Reviewer 2"] and "Reviewer 1, Reviewer 2 found numbers" in d["reasons"][0]
    assert json.loads(c.execute("SELECT author FROM reviews WHERE kind='direction'").fetchone()[0]) == {"login": "ada", "name": "Ada"}
    assert c.execute("SELECT backend FROM projects").fetchone()[0] == "pipeline"
    assert blind.migrate(c) == {"reviews": 0, "papers": 0, "projects": 0, "events": 0}


def test_opening_the_database_runs_the_migration_once(tmp_path):
    from rhweb.db import DB
    _old_db(tmp_path / "p.db").close()
    db = DB(tmp_path / "p.db")
    assert db.one("SELECT backend FROM projects")["backend"] == "pipeline"
    assert not HINT.search(json.dumps(db.all("SELECT author, body FROM reviews")).replace("GPT-2", ""))
    with db.conn() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] >= 1


def test_new_events_errors_and_assistant_messages_are_scrubbed_when_stored(tmp_path):
    from rhweb.db import DB
    db = DB(tmp_path / "p.db")
    db.run("INSERT INTO users(id, login, auth, created) VALUES (1, 'ada', 'dev', 'now')")
    db.run("INSERT INTO projects(id, user_id, seed, status, backend, created, updated) VALUES ('aaaaaaaaaaaa', 1, 's', 'running', 'pipeline', 'n', 'n')")
    db.event("aaaaaaaaaaaa", "cmd", "cat /Users/someone/.claude/x; codex exec y")
    db.update_project("aaaaaaaaaaaa", error="claude exited 1: Anthropic API overloaded")
    db.add_message("aaaaaaaaaaaa", "assistant", "I am Claude, running in Claude Code.")
    db.add_message("aaaaaaaaaaaa", "user", "Are you Claude?")
    stored = json.dumps([db.events("aaaaaaaaaaaa"), db.project("aaaaaaaaaaaa")["error"], [m for m in db.messages("aaaaaaaaaaaa") if m["role"] != "user"]])
    assert not HINT.search(stored), stored
    assert db.messages("aaaaaaaaaaaa")[-1]["text"] == "Are you Claude?"           # a person's own words are theirs


# ----------------------------------------------------------------------------- published files
def _tar(members: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, text in members.items():
            data = text if isinstance(text, bytes) else text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.uname, info.gname = len(data), "someone", "staff"
            tf.addfile(info, io.BytesIO(data))
    return gzip.compress(buf.getvalue())


def test_source_snapshot_has_no_host_path_no_tool_file_and_blind_reviews():
    src = _tar({
        "results/runs.jsonl": '{"provenance": {"command": "nice -n 10 /Users/someone/Donna/x/data/envs/sci/bin/python method/run.py --seed 1", '
                              '"cwd": "/Users/someone/Donna/x/data/workspaces/ada/study-1/sub", "host": "pal-10-1-2-3.itap.purdue.edu"}}\n',
        "reviews/round1_reviews.md": f"# Reviews of round 1\n\n## Reviewer 1: {OLD_1} (round 1)\nSummary: fine.\n\n## Reviewer 2: {OLD_2} (round 1)\n"
                                     f"Summary: Claude is wrong.\n\n## Meta-review by the area chair ({OLD_1}), round 1\nCodex is right.\n",
        "CLAUDE.md": "instructions", "AGENTS.md": "x", ".claude/settings.json": "{}", "method/run.py": "print('GPT-2 on OpenAI Gym')\n",
        "paper/main.pdf": b"%PDF-1.5\x00\x01binary /Users/someone stays as it is in a binary",
    })
    out = blind.blind_tar(src)
    with tarfile.open(fileobj=io.BytesIO(out)) as tf:
        names = tf.getnames()
        files = {m.name: tf.extractfile(m).read() for m in tf if m.isfile()}
        assert {m.uname for m in tf.getmembers()} == {"root"}
    assert "CLAUDE.md" not in names and "AGENTS.md" not in names and not any(n.startswith(".claude") for n in names)
    run = json.loads(files["results/runs.jsonl"])["provenance"]
    assert run == {"command": "nice -n 10 python method/run.py --seed 1", "cwd": "./sub", "host": "worker"}
    reviews = files["reviews/round1_reviews.md"].decode()
    assert "## Reviewer 1 (round 1)" in reviews and "## Meta-review by the area chair, round 1" in reviews
    assert "Reviewer 1 is wrong." in reviews and "Reviewer 2 is right." in reviews and not HINT.search(reviews)
    assert files["method/run.py"] == b"print('GPT-2 on OpenAI Gym')\n"              # the study's own code is not rewritten
    assert blind.blind_tar(out) is out                                              # nothing left to change


# ----------------------------------------------------------------------------- the site
def _texts(client, paths):
    out = {}
    for p in paths:
        r = client.get(p)
        out[p] = r.text if r.status_code == 200 else ""
    return out


def test_no_page_script_or_public_endpoint_names_a_system(client):
    static = "\n".join(p.read_text(errors="replace") for p in (ROOT / "rhweb" / "static").glob("*.js")) + \
             "\n".join(p.read_text(errors="replace") for p in (ROOT / "rhweb" / "templates").glob("*.html"))
    assert not HINT.search(static), sorted({m.group(0) for m in HINT.finditer(static)})
    assert "sourceMappingURL" not in static
    assert not re.search(r"\bthe agent\b|author agent|direction to the author|The author will", static)
    pages = _texts(client, ["/", "/how", "/library", "/login", "/access", "/llms.txt", "/llms-full.txt", "/robots.txt", "/sitemap.xml", "/feed.atom",
                            "/feed.json", "/openapi.json", "/healthz", "/api/v1/papers", "/nope", "/api/nope"])
    for path, text in pages.items():
        assert not HINT.search(text), (path, sorted({m.group(0) for m in HINT.finditer(text)}))
    assert client.get("/healthz").json() == {"ok": True}
    for path in ("/", "/api/v1/papers", "/nope"):
        h = {k.lower(): v for k, v in client.get(path).headers.items()}
        assert "server" not in h or not re.search(r"uvicorn|python|starlette", h["server"], re.I)
        assert "x-powered-by" not in h


def test_the_person_is_the_author_on_the_study_page():
    js = (ROOT / "rhweb" / "static" / "project.js").read_text()
    assert "'Your direction to continue'" in js and "You are the author" in js
    assert "as your response, under your name" in js
    reviews = (ROOT / "rhweb" / "templates" / "_reviews.html").read_text()
    assert "The author's direction for the revision" in reviews and "Reviewer {{ rev.slot or loop.index }}." in reviews
    assert "reviewer.label" not in reviews and "reviewer.family" not in reviews and ".model" not in reviews


def test_a_whole_study_review_and_revision_leave_no_hint_anywhere(make_client):
    """End to end with the demo pipeline: study, submission, a round that asks for a revision, the author's
    direction, the revision and the final round. Then everything a browser or a program can fetch is read."""
    c = make_client(mock_review="revise-reject")
    sign_in(c)
    pid = c.post("/api/projects", json={"seed": "Compare gradient descent and momentum on small quadratics."}).json()["id"]
    state = wait_for(c, pid, {"awaiting_answers"})
    c.post(f"/api/projects/{pid}/answers", json={"answers": {q["id"]: (q.get("options") or ["yes"])[0] for q in state["questions"]["questions"]}})
    wait_for(c, pid, {"awaiting_approval"})
    assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 200
    wait_for(c, pid, {"done"})
    paper_id = c.post(f"/api/projects/{pid}/publish", json={}).json()["paper_id"]

    def review_state():
        return c.get(f"/api/projects/{pid}").json().get("review") or {}
    import time
    end = time.time() + 240
    while time.time() < end and not review_state().get("waiting_for_direction"):
        time.sleep(0.3)
    st = c.get(f"/api/projects/{pid}").json()
    assert st["review"]["waiting_for_direction"], st["review"]
    slots = [r["slot"] for r in st["review"]["reviews"]]
    assert slots == list(range(1, len(slots) + 1)) and len(slots) >= 2 and "label" not in st["review"]["reviews"][0]
    assert "backend" not in st and "label" not in (st["review"]["meta_review"] or {})
    r = c.post(f"/api/projects/{pid}/direction", json={"direction": "Run one more seed for every system and report whatever it shows.", **confirmed(c, pid)})
    assert r.status_code == 200, r.text
    end = time.time() + 300
    while time.time() < end and (review_state().get("status") not in ("rejected_final", "accepted")):
        time.sleep(0.3)
    assert review_state().get("status") in ("rejected_final", "accepted"), review_state()

    fetched = _texts(c, [f"/api/projects/{pid}", f"/p/{pid}", f"/papers/{paper_id}", f"/papers/{paper_id}.json", f"/papers/{paper_id}/reviews.json",
                         f"/api/v1/papers/{paper_id}", f"/papers/{paper_id}.bib", f"/papers/{paper_id}.txt", "/feed.atom", "/feed.json",
                         "/llms-full.txt", f"/api/projects/{pid}/chat"])
    lib = c.app_ref.state.settings.library_dir / paper_id
    fetched["metadata.json"] = (lib / "metadata.json").read_text()
    with tarfile.open(lib / "source.tar.gz") as tf:
        fetched["source.tar.gz names"] = "\n".join(tf.getnames())
        fetched["source.tar.gz reviews"] = "\n".join(tf.extractfile(m).read().decode(errors="replace") for m in tf
                                                     if m.isfile() and m.name.startswith("reviews/"))
        fetched["source.tar.gz runs"] = "\n".join(tf.extractfile(m).read().decode(errors="replace") for m in tf
                                                  if m.isfile() and m.name.endswith(".jsonl"))
    db = c.app_ref.state.db
    fetched["db"] = json.dumps([db.all("SELECT author, body FROM reviews"), db.all("SELECT ai, decision FROM papers"),
                                db.all("SELECT message FROM events"), db.all("SELECT backend, error FROM projects")], default=str)
    for where, text in fetched.items():
        text = text.replace("no language model", "")                # the demo pipeline's own disclaimer in its paper
        hits = sorted({m.group(0) for m in HINT.finditer(text)})
        assert not hits, (where, hits)
    record = c.get(f"/papers/{paper_id}/reviews.json").json()
    labels = [r["reviewer"] for rnd in record["rounds"] for r in rnd["reviews"]]
    assert labels and all(re.fullmatch(r"Reviewer \d", x["label"]) and set(x) == {"label"} for x in labels)
    assert all(rnd["meta_review"]["chair"] == {"label": "Area chair"} for rnd in record["rounds"] if rnd["meta_review"])
    page = c.get(f"/papers/{paper_id}").text
    assert "The author&#39;s direction for the revision" in page or "The author's direction for the revision" in page
    assert "Model family" not in page and "author agent" not in page


def test_only_the_public_name_serves_the_site_and_public_files_are_revalidated(make_client):
    c = make_client(public_url="https://papers.example")
    assert c.get("/", headers={"host": "papers.example"}).status_code == 200
    stray = c.get("/", headers={"host": "old-name.trycloudflare.com", "cf-connecting-ip": "203.0.113.9"})
    assert stray.status_code == 421 and "Stemma" not in stray.text and len(stray.text) < 40
    alive = c.get("/healthz", headers={"host": "old-name.trycloudflare.com", "cf-connecting-ip": "203.0.113.9"})
    assert alive.status_code == 200 and alive.json() == {"ok": True}                    # the watchdog's check, and nothing more
    assert c.get("/library", headers={"host": "evil.example", "x-forwarded-for": "203.0.113.9"}).status_code == 421
    assert c.get("/", headers={"host": "papers.example", "cf-connecting-ip": "203.0.113.9"}).status_code == 200
    r = c.get("/robots.txt", headers={"host": "papers.example"})
    assert r.headers["cache-control"] == "no-cache"
    r = c.get("/login", headers={"host": "papers.example"})
    assert r.headers["cross-origin-resource-policy"] == "same-origin" and "no-store" in r.headers["cache-control"]


def test_public_record_keeps_the_pipelines_own_notes_out():
    from rhweb import library
    p = {"id": "lib-2610-00001", "title": "T", "abstract": "A", "authors": [{"name": "Ada"}], "field": "f", "subfield": "s", "keywords": [],
         "published_at": "2026-10-01T00:00:00Z", "updated_at": "2026-10-01T00:00:00Z", "version": 1, "status": "submitted", "license": "CC-BY-4.0",
         "venue": "ieee-icra", "ai": {"generated": True, "backend": "pipeline", "model": "x", "origin": "user"}, "repo_url": None, "commit_sha": None,
         "metrics": [], "citations": [], "limitations": "", "round": 1, "score": None, "decision": None,
         "provenance": {"runs_ok": 3, "warnings": ["verdict tier 0 < target 2"], "readiness_check": "READY"}}
    rec = library.public_record(p, "https://papers.example")
    assert rec["provenance"] == {"runs_ok": 3} and rec["ai"] == {"generated": True, "origin": "user"}


# ----------------------------------------------------------------------------- round 2 of the red team
def test_r2_names_that_are_research_content_survive_and_glued_or_hidden_names_do_not():
    kept = "Claude Shannon, the anthropic principle and the CoDEx dataset; threading.local() works; see https://x.org/index.php/home/article/1; the Opus codec"
    assert blind.scrub_prose(kept) == kept
    out = blind.scrub_prose("I am the Opus model via the CLI; Cl​aude Code; Gemini-2.5-pro; ran on a purdue.edu machine")
    assert not re.search(r"opus|claude|gemini|purdue", out, re.I), out
    out = blind.scrub("ANTHROPIC_CODE_ENTRYPOINT=x @anthropic-ai/claude-code/cli.js")
    assert not re.search(r"anthropic|claude|ENTRYPOINT|cli\.js", out, re.I), out
    assert blind.scrub("claude returned: Invalid API key · Please run /login") == "claude returned: the service is temporarily unavailable".replace("claude returned", blind.WITHHELD + " returned")
    assert blind.scrub_prose("a character-level GPT on OpenAI Gym; OpenAI failed it", {"OpenAI": 2, "Codex": 2}) == \
        "a character-level GPT on OpenAI Gym; Reviewer 2 failed it"


def test_r2_a_cut_never_leaves_half_a_path():
    long = "x" * 500 + " File /Users/someone/Donna/Mihir/data/workspaces/ada/study/method/run.py line 3: boom"
    assert "someone" not in blind.tail(long, 60) and "Donna" not in blind.tail(long, 60) and blind.tail(long, 60).endswith("line 3: boom")


def test_r2_snapshot_letters_logs_with_stray_bytes_and_tool_leftovers():
    src = _tar({
        "reviews/round1_reviews.md": f"## Reviewer 1: {OLD_1} (round 1)\nSummary: fine.\n\n## Reviewer 2: {OLD_2} (round 1)\nSummary: no.\n",
        "reviews/response_round1.md": "We agree with the OpenAI reviewer; Claude's point stands.\n",
        "results/logs/a.log": b"step 1\x00\x00 cwd: /Users/someone/Donna/x/data/workspaces/ada/s1\n",
        "CLAUDE.md.bak": "x", ".claude.json": "{}", ".gemini/settings.json": "{}",
        "method/util.py": "import threading\nlocal = threading.local()\n# see https://x.org/index.php/home/a\n",
    })
    with tarfile.open(fileobj=io.BytesIO(blind.blind_tar(src))) as tf:
        files = {m.name: tf.extractfile(m).read() for m in tf if m.isfile()}
    assert set(files) == {"reviews/round1_reviews.md", "reviews/response_round1.md", "results/logs/a.log", "method/util.py", blind.NOTE_NAME}
    assert files["reviews/response_round1.md"] == b"We agree with Reviewer 2; Reviewer 1's point stands.\n"
    assert b"someone" not in files["results/logs/a.log"] and b"step 1\x00\x00" in files["results/logs/a.log"]
    assert files["method/util.py"] == b"import threading\nlocal = threading.local()\n# see https://x.org/index.php/home/a\n"


def test_r2_what_the_pipeline_writes_for_the_owner_is_scrubbed_and_old_rows_are_migrated(tmp_path):
    from rhweb.db import DB
    c = _old_db(tmp_path / "p.db")
    c.execute("UPDATE projects SET questions=?, brief=?", (json.dumps({"questions": [{"id": "q1", "question": "I am Claude Code; which sim?"}]}),
                                                           json.dumps({"method": "run in /Users/someone/ws with claude-opus-9"})))
    c.execute("INSERT INTO messages(project_id, ts, role, text) VALUES ('aaaaaaaaaaaa', 'n', 'assistant', 'As Claude Code I read CLAUDE.md')")
    c.commit(); c.close()
    db = DB(tmp_path / "p.db")
    p = db.project("aaaaaaaaaaaa")
    assert p["questions"]["questions"][0]["question"] == f"I am {blind.WITHHELD}; which sim?"          # the platform speaking of itself: gone
    assert p["brief"]["method"] == "run in /redacted with claude-opus-9"                               # a host path goes, the study's subject stays
    assert not HINT.search(json.dumps(db.messages("aaaaaaaaaaaa")))                                    # the assistant's own words are scrubbed in full
    db.update_project("aaaaaaaaaaaa", brief={"method": "I'm ChatGPT, made by OpenAI. Compare Claude Code with a baseline in /Users/someone/x"},
                      questions={"questions": [{"id": "q1", "question": "This is Codex CLI: which baseline?", "options": ["Claude Code", "GPT-4"]}]})
    p = db.project("aaaaaaaaaaaa")
    assert p["brief"]["method"] == f"I'm {blind.WITHHELD}. Compare Claude Code with a baseline in /redacted"
    assert p["questions"]["questions"][0] == {"id": "q1", "question": f"This is {blind.WITHHELD}: which baseline?", "options": ["Claude Code", "GPT-4"]}


def test_r2_the_library_is_rewritten_once_per_rule_version(tmp_path):
    lib = tmp_path / "library"
    (lib / "lib-2610-00001").mkdir(parents=True)
    (lib / "lib-2610-00001" / "source.tar.gz").write_bytes(_tar({"results/runs.jsonl": '{"cwd": "/Users/someone/x/seed/work/s1"}\n'}))
    assert not blind.library_is_blind(lib)
    assert blind.blind_library(lib)["snapshots"] == 1 and blind.library_is_blind(lib)
    assert blind.blind_library(lib)["snapshots"] == 0


def test_r2_scrubbing_long_unbroken_text_stays_fast():
    import time
    blob = ("Ab9/._-" * 30000) + " Claude Code " + ("x" * 100000)          # 300 kB without a space: every pattern must stay linear
    for text in (blob, "/Users/a/" * 20000, "/var/" * 40000):
        for f in (blind.scrub, blind.scrub_prose, blind.scrub_paths, blind.light):
            t0 = time.time()
            f(text)
            assert time.time() - t0 < 20, (f.__name__, text[:12])


def test_r3_shell_defaults_flags_names_and_ordinary_errors():
    out = blind.scrub_paths("PY=${PY:-/Users/someone/Donna/x/bin/python}; cc -I/Users/someone/inc; open file:///Users/someone/a.txt")
    assert "someone" not in out and "PY=${PY:-python}" in out
    kept = ("Jean-Claude Latombe and Claude Lemaréchal; Codex (Chen et al., 2021); codex-davinci-002; as a model trained by SGD, it; haiku 5-7-5; "
            "see https://github.com/openai/gym; http://localhost:8000 ok")
    assert blind.scrub_prose(kept) == kept
    plain = "LaTeX error: authentication of the rate limit subscription failed on line 3"
    assert blind.scrub(plain) == plain
    assert blind.scrub_prose("rows list the host pal-10-1-2-3.itap.purdue.edu. ok") == "rows list the host. ok"
    assert len(blind.tail("x" * 3_000_000 + " end", 50)) <= 50


def test_r3_a_study_about_a_named_system_keeps_its_subject_and_its_structure():
    brief = {"slug": "does-chatgpt-text-detect", "title": "Does ChatGPT-generated text ...", "hardware": "cpu",
             "questions": [{"id": "q1", "question": "I am Claude Code. Which agents (e.g., Claude)?", "options": ["Claude", "GPT-4"]}],
             "baselines": [{"name": "Codex", "url": "https://github.com/openai/gym"}]}
    out = blind.prose(brief)
    assert out["slug"] == brief["slug"] and out["title"] == brief["title"] and out["baselines"] == brief["baselines"]
    assert out["questions"][0]["options"] == ["Claude", "GPT-4"] and out["questions"][0]["id"] == "q1"
    assert out["questions"][0]["question"] == f"I am {blind.WITHHELD}. Which agents (e.g., Claude)?"


def test_r3_no_snapshot_is_served_until_the_library_is_rewritten(settings, make_client):
    lib = settings.library_dir / "lib-2610-00001"
    lib.mkdir(parents=True)
    (lib / "source.tar.gz").write_bytes(b"not a tar: the rewrite fails on it")
    c = make_client()
    import time
    time.sleep(1.0)
    c.app_ref.state.db.run("INSERT INTO papers(id, title, abstract, authors, ai, status, published_at, updated_at) VALUES "
                           "('lib-2610-00001', 'T', 'A', '[]', ?, 'submitted', 'n', 'n')", ('{"backend": "pipeline"}',))
    r = c.get("/papers/lib-2610-00001/source.tar.gz")
    assert r.status_code == 503 and not blind.library_is_blind(settings.library_dir)     # a snapshot that cannot be rewritten is not handed out
    fresh = make_client()                                                                # an empty library has nothing to rewrite
    assert fresh.get("/healthz").status_code == 200


def test_gate_the_public_snapshot_keeps_its_log_hashes_true_and_reviewers_get_the_original(settings):
    import hashlib
    from rhweb import library
    log = b"# rh run\n# cwd: /Users/someone/Donna/x/data/workspaces/ada/s1\nloss 0.5\n"
    row = {"run_id": "r1", "provenance": {"log": "results/logs/r1.log", "log_sha256": hashlib.sha256(log).hexdigest(), "host": "mac.local"}}
    raw = _tar({"results/runs.jsonl": json.dumps(row) + "\n", "results/logs/r1.log": log})
    out = blind.blind_tar(raw)
    with tarfile.open(fileobj=io.BytesIO(out)) as tf:
        files = {m.name: tf.extractfile(m).read() for m in tf if m.isfile()}
    new = json.loads(files["results/runs.jsonl"])
    assert b"someone" not in files["results/logs/r1.log"]
    assert new["provenance"]["log_sha256"] == hashlib.sha256(files["results/logs/r1.log"]).hexdigest()      # the registry's own check still holds
    assert blind.NOTE_NAME in files and b"recomputed" in files[blind.NOTE_NAME]
    assert blind.blind_tar(out) is out
    # an older library: the rewrite keeps the verified bytes beside the public file, for the reviewers' copies only
    d = settings.library_dir / "lib-2610-00009"
    d.mkdir(parents=True)
    (d / "source.tar.gz").write_bytes(raw)
    assert blind.blind_library(settings.library_dir)["snapshots"] == 1
    assert (d / library.ORIGINAL).read_bytes() == raw and (d / "source.tar.gz").read_bytes() != raw
    assert library.review_snapshot(settings, "lib-2610-00009") == d / library.ORIGINAL
    assert library.paper_file(settings, "lib-2610-00009", library.ORIGINAL) is None                         # never served
    assert library.paper_file(settings, "lib-2610-00009", "source.tar.gz") == d / "source.tar.gz"


def test_gate_seat_names_that_are_research_content_are_not_seats_and_a_finished_library_opens_the_gate(settings, make_client):
    seats = {"Claude": 1, "Anthropic": 1, "anthropic": 1, "OpenAI": 2, "Codex": 2, "openai": 2}
    kept = "Claude Shannon's entropy; OpenAI's text-embedding-3-small; The anthropic principle; OpenAI Gym"
    assert blind.scrub_prose(kept, seats) == kept
    assert "Reviewer" not in blind.scrub_prose("Claude 3.5 Sonnet was evaluated; see https://openai.com/research/clip", seats)
    assert blind.scrub_prose("Claude passed it; OpenAI's reviewer disagrees; Codex is right", seats) == \
        "Reviewer 1 passed it; Reviewer 2 disagrees; Reviewer 2 is right"
    assert blind.scrub_prose("(Claude 21 runs and 336 values; OpenAI 2 runs and 32 values; the platform 32 values)", seats) == \
        "(Reviewer 1 21 runs and 336 values; Reviewer 2 2 runs and 32 values; the platform 32 values)"      # a count is not a version
    assert blind.blind_member("research.yaml", b"agent: claude\npath: /Users/someone/x\n") == b"agent: claude\npath: /redacted\n"   # data stays data
    lib = settings.library_dir / "lib-2610-00001"
    lib.mkdir(parents=True)
    (lib / "source.tar.gz").write_bytes(b"not a tar")
    c = make_client()
    c.app_ref.state.db.run("INSERT INTO papers(id, title, abstract, authors, ai, status, published_at, updated_at) VALUES "
                           "('lib-2610-00001', 'T', 'A', '[]', ?, 'submitted', 'n', 'n')", ('{"backend": "pipeline"}',))
    import time
    time.sleep(1.0)
    assert c.get("/papers/lib-2610-00001/source.tar.gz").status_code == 503
    (lib / "source.tar.gz").write_bytes(_tar({"a.txt": "fine"}))
    assert blind.blind_library(settings.library_dir) is not None and blind.library_is_blind(settings.library_dir)     # e.g. `rhweb blind`
    assert c.get("/papers/lib-2610-00001/source.tar.gz").status_code == 200
