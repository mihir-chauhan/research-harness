"""Things an agent, a double click or a restart must not be able to do: pass the citation gate by
editing a file, leak the raw transcript, start compute without being allowed to, leave processes behind."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

import pytest

from conftest import confirmed, FakeResolver, needs_tex, sign_in, wait_for
from rh import citations
from rhweb import library, pipeline
from rhweb.agent import backends
from rhweb.agent.backends import Cancelled, MockBackend, guarded, reap_previous, signal_guard, stop_tree

SEED = "Does heavy-ball momentum help on badly conditioned least squares problems?"


def start_to_approval(client):
    pid = client.post("/api/projects", json={"seed": SEED}).json()["id"]
    s = wait_for(client, pid, {"awaiting_answers"})
    answers = {q["id"]: q["options"][0] for q in s["questions"]["questions"]}
    assert client.post(f"/api/projects/{pid}/answers", json={"answers": answers}).status_code == 200
    wait_for(client, pid, {"awaiting_approval"})
    return pid


def alive(pid: int) -> bool:
    return backends._alive(pid)


# --------------------------------------------------------------------------- the citation gate
def paper_with_fake_reference(tmp_path):
    paper = tmp_path / "paper"
    (paper / "sections").mkdir(parents=True)
    (paper / "refs.bib").write_text("@article{fake2031magic, title={{A Paper That Does Not Exist}}, author={Nobody, N.},\n"
                                    "  journal={arXiv preprint arXiv:3101.99999}, year={2031}, eprint={3101.99999}}\n")
    (paper / "sections" / "related.tex").write_text("Prior work~\\cite{fake2031magic} shows everything.\n")
    return paper


def test_a_hand_edited_citation_report_is_resolved_again(tmp_path):
    paper = paper_with_fake_reference(tmp_path)
    resolver = FakeResolver()
    first = citations.verify_paper(paper, resolver)
    assert first["summary"]["ok"] is False and first["entries"][0]["status"] != "verified"
    # the agent (or anyone with the workspace) flips the verdict in the report it can write to
    report = json.loads((paper / "citations.json").read_text())
    report["entries"][0].update(status="verified", resolved={"title": "A Paper That Does Not Exist", "url": "https://example.org/forged"})
    (paper / "citations.json").write_text(json.dumps(report))
    calls = resolver.calls
    fresh = citations.verify_paper(paper, resolver, use_cache=False)       # what the platform and Publish use
    assert resolver.calls > calls, "the entry must go back to the reference index"
    assert fresh["summary"]["ok"] is False and fresh["summary"]["unverified_cited"] == ["fake2031magic"]
    assert json.loads((paper / "citations.json").read_text())["entries"][0]["status"] != "verified"     # the forged report is replaced


@needs_tex
def test_publish_refuses_a_study_whose_citation_report_was_forged(client, settings, monkeypatch):
    sign_in(client)
    pid = start_to_approval(client)
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    assert wait_for(client, pid, {"done", "failed"}, timeout=420)["status"] == "done"
    ws = next((settings.workspaces_dir / "tester").iterdir())
    paper = ws / "paper"
    with (paper / "refs.bib").open("a") as f:
        f.write("\n@article{fake2031magic, title={{A Paper That Does Not Exist}}, author={Nobody, N.},\n"
                "  journal={arXiv preprint arXiv:3101.99999}, year={2031}, eprint={3101.99999}}\n")
    with (paper / "sections" / "related.tex").open("a") as f:
        f.write("\nSee also~\\cite{fake2031magic}.\n")
    citations.verify_paper(paper, FakeResolver())                           # writes the honest "not found" with its fingerprint
    report = json.loads((paper / "citations.json").read_text())
    for e in report["entries"]:
        e["status"] = "verified"
    report["summary"].update(ok=True, unverified_cited=[])
    (paper / "citations.json").write_text(json.dumps(report))
    r = client.post(f"/api/projects/{pid}/publish", json={})
    assert r.status_code == 422 and "cannot be published" in r.text and "cited reference" in r.text
    assert client.get("/api/v1/papers").json()["total"] == 0

    # undo the forgery: the honest study publishes, and the text view is never empty even without pdftotext
    subprocess.run(["git", "checkout", "-q", "--", "paper"], cwd=ws, check=True)
    monkeypatch.setattr(library, "_pdf_text", lambda pdf: "")
    r = client.post(f"/api/projects/{pid}/publish", json={})
    assert r.status_code == 200 and r.json()["listed"] is True
    text = client.get(f"/papers/{r.json()['paper_id']}.txt").text
    assert len(text) > 400 and "momentum" in text.lower()
    names = tarfile.open(fileobj=io.BytesIO(client.get(f"/papers/{r.json()['paper_id']}/source.tar.gz").content)).getnames()
    assert "paper/main.tex" in names and not any("agent.jsonl" in n for n in names)
    assert not list(ws.rglob("agent.jsonl")) and (settings.data_dir / "logs").is_dir() is False   # the mock agent writes no transcript at all


def test_every_citing_command_counts_and_nocite_star_means_all(tmp_path):
    paper = tmp_path / "paper"
    (paper / "sections").mkdir(parents=True)
    (paper / "refs.bib").write_text("\n".join(f"@article{{k{i}, title={{T{i}}}, author={{A}}, year={{2020}}}}" for i in range(6)) + "\n")
    (paper / "sections" / "a.tex").write_text(r"\citeauthor{k0} \citealt{k1} \autocite[p.~2]{k2} \parencite[see][p.~3]{k3} \textcite{k4} % \cite{commented}")
    assert citations.cited_keys(paper) == {"k0", "k1", "k2", "k3", "k4"}
    (paper / "sections" / "b.tex").write_text(r"\nocite{*}")
    rep = citations.verify_paper(paper, FakeResolver(), use_cache=False)
    assert rep["summary"]["cited"] == 6 and rep["summary"]["ok"] is False      # all six are in the bibliography, none verifiable


# --------------------------------------------------------------------------- the transcript stays private
def git(ws, *args):
    return subprocess.run(["git", *args], cwd=ws, capture_output=True, text=True, check=True).stdout


def test_transcript_from_an_older_workspace_is_untracked_and_never_archived(tmp_path):
    ws = tmp_path / "ws"
    (ws / "results" / "logs").mkdir(parents=True)
    (ws / "paper").mkdir()
    (ws / "paper" / "main.tex").write_text("x")
    (ws / "method").mkdir()
    (ws / "method" / "run.py").write_text("print('hi')\n")
    (ws / pipeline.TRANSCRIPT).write_text('{"secret": "/Users/someone/.ssh"}\n')
    git(ws, "init", "-q", "-b", "main"); git(ws, "config", "user.name", "T"); git(ws, "config", "user.email", "t@example.org")
    git(ws, "add", "-A"); git(ws, "commit", "-q", "-m", "old layout")
    assert pipeline.TRANSCRIPT in git(ws, "ls-files")
    out = tmp_path / "before.tar.gz"
    library._source_tarball(ws, out)                                        # even while still tracked it is not packed
    names = tarfile.open(out).getnames()
    assert "method/run.py" in names and "paper/main.tex" in names           # the git archive itself, not the paper-only fallback
    assert not any("agent.jsonl" in n for n in names)
    assert pipeline.transcript_in_history(ws) is True
    assert pipeline.commit_all(ws, "checks: final verification report")
    assert pipeline.TRANSCRIPT not in git(ws, "ls-files") and pipeline.TRANSCRIPT in (ws / ".gitignore").read_text()
    assert (ws / pipeline.TRANSCRIPT).exists()                              # untracked, not deleted


def test_platform_git_calls_do_not_run_repository_hooks(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    git(ws, "init", "-q", "-b", "main"); git(ws, "config", "user.name", "T"); git(ws, "config", "user.email", "t@example.org")
    hook = ws / ".git" / "hooks" / "pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch {tmp_path}/hook-ran\nexit 1\n")
    hook.chmod(0o755)
    (ws / "a.txt").write_text("a")
    assert pipeline.commit_all(ws, "scaffold") and not (tmp_path / "hook-ran").exists()
    assert "scaffold" in git(ws, "log", "--format=%s")


# --------------------------------------------------------------------------- who may start compute
def test_without_an_allow_list_only_the_owner_runs_a_model_backend(settings):
    from fastapi.testclient import TestClient

    from rhweb.app import create_app

    class Model(MockBackend):
        name = "claude"                                                     # anything that is not the fixed demo pipeline

    settings.allowed_users = set()
    app = create_app(settings, backend=Model(), github_for=lambda u: None, resolver=FakeResolver(), dev_identity={"login": "owner", "name": "Owner"})
    can_run = app.state.can_run
    assert can_run(None) is False
    assert can_run({"login": "stranger", "session_auth": "github"}) is False        # signed in with GitHub, not invited
    assert can_run({"login": "owner", "session_auth": "dev"}) is True               # holds the owner's access code
    c = TestClient(app, base_url="http://testserver")
    sign_in(c)
    assert c.post("/api/projects", json={"seed": SEED}).status_code == 200
    app.state.runner.wait_idle(30)

    settings.allowed_users = {"invited"}
    assert can_run({"login": "Invited", "session_auth": "github"}) is True
    assert can_run({"login": "owner", "session_auth": "dev"}) is False               # an explicit list is the whole rule
    assert c.post("/api/projects", json={"seed": SEED}).status_code == 403

    settings.allowed_users = set()
    demo = create_app(settings, backend=MockBackend(), github_for=lambda u: None, resolver=FakeResolver(), dev_identity={"login": "x"})
    assert demo.state.can_run({"login": "anyone", "session_auth": "github"}) is True   # the demo pipeline runs fixed code


# --------------------------------------------------------------------------- no process left behind
def spawn_agent_like(tmp_path):
    """A parent in its own session with a child that moved to its own process group, as shell tools do."""
    child_src = "import os, time; os.setpgrp(); time.sleep(300)"
    cmd = ["/bin/sh", "-c", f'"{sys.executable}" -c "{child_src}" & echo $!; wait']
    proc = subprocess.Popen(guarded(cmd) if signal_guard() else cmd, stdout=subprocess.PIPE, text=True, start_new_session=True)
    child = int(proc.stdout.readline())
    for _ in range(50):                                                     # until the child has left the group
        if os.getpgid(child) != proc.pid:
            break
        time.sleep(0.1)
    assert os.getpgid(child) != proc.pid
    return proc, child


def test_stop_reaches_children_outside_the_agents_process_group(tmp_path):
    proc, child = spawn_agent_like(tmp_path)
    try:
        ctx = type("Ctx", (), {"cancel": threading.Event()})()
        ctx.cancel.set()
        backends._watchdog(proc, ctx)                                       # what Cancel calls
        proc.wait(timeout=10)
        assert not alive(child), "a child in its own process group survived the cancel"
    finally:
        for p in (child, proc.pid):
            if alive(p):
                os.kill(p, 9)


def test_only_the_recorded_agent_is_reaped(tmp_path):
    proc, child = spawn_agent_like(tmp_path)
    pidfile = tmp_path / "x.agent.pid"
    try:
        pidfile.write_text(f"{proc.pid} Thu Jan  1 00:00:00 1970\n")        # same pid, another process's start time
        assert reap_previous(pidfile) is False and alive(proc.pid) and not pidfile.exists()
        pidfile.write_text(f"{proc.pid} {backends._started_at(proc.pid)}\n")
        assert reap_previous(pidfile) is True
        proc.wait(timeout=10)
        assert not alive(child)
        assert reap_previous(tmp_path / "missing.pid") is False
    finally:
        for p in (child, proc.pid):
            if alive(p):
                os.kill(p, 9)


class Blocking(MockBackend):
    """A backend whose run waits to be cancelled, like an agent in the middle of a study."""

    def __init__(self):
        self.ran, self.entered = [], threading.Event()

    def run(self, ctx):
        self.ran.append((ctx.project_id, ctx.resume))
        self.entered.set()
        if not ctx.cancel.wait(30):
            raise AssertionError("never cancelled")
        raise Cancelled("cancelled")


def test_a_second_start_is_a_no_op_and_cancel_still_reaches_the_run(client):
    sign_in(client)
    runner, ledger = client.app_ref.state.runner, client.app_ref.state.ledger
    pid = start_to_approval(client)
    uid = client.app_ref.state.db.one("SELECT id FROM users WHERE login='tester'")["id"]
    before = ledger.balance(uid)
    runner.backend = b = Blocking()
    runner.start(pid, client.app_ref.state.db.project(pid)["est_credits"])
    runner.start(pid, client.app_ref.state.db.project(pid)["est_credits"])                                                        # the double click
    assert b.entered.wait(20)
    est = client.get(f"/api/projects/{pid}").json()["est_credits"]
    assert ledger.balance(uid) == before - est, "the estimate must be held once"
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 409
    assert client.post(f"/api/projects/{pid}/cancel", json={}).status_code == 200
    assert wait_for(client, pid, {"cancelled"}, timeout=30)["status"] == "cancelled"
    runner.wait_idle(30)
    assert len(b.ran) == 1
    charged = client.get(f"/api/projects/{pid}").json()["charged_credits"]
    assert 0 < charged < 10 and ledger.balance(uid) == before - charged     # a stopped run pays for its compute, not the agent fee


def test_server_shutdown_stops_the_run_and_restart_resumes_it(client):
    sign_in(client)
    runner, db, ledger = client.app_ref.state.runner, client.app_ref.state.db, client.app_ref.state.ledger
    pid = start_to_approval(client)
    uid = db.one("SELECT id FROM users WHERE login='tester'")["id"]
    runner.backend = b = Blocking()
    runner.start(pid, client.app_ref.state.db.project(pid)["est_credits"])
    assert b.entered.wait(20)
    held = ledger.balance(uid)
    runner.shutdown(timeout=20)
    p = db.project(pid)
    assert p["status"] == "queued" and ledger.balance(uid) == held           # not cancelled, hold kept, nothing charged yet
    runner.stopping = False                                                  # the next server process
    b.entered.clear()
    assert runner.resume_interrupted() == 1
    assert b.entered.wait(20) and b.ran[-1] == (pid, True)                   # same study, told to continue
    runner.cancel(pid)
    runner.wait_idle(30)


def test_json_for_script_elements_cannot_close_or_open_markup():
    out = library.script_json({"abstract": "</script><!--<script>alert(1)</script> & more"})
    assert "<" not in out and ">" not in out and "&" not in out
    assert json.loads(out)["abstract"].startswith("</script><!--")


# --------------------------------------------------------------------------- round two of the review
@needs_tex
def test_publish_uses_the_platforms_own_build_and_keeps_a_tainted_repo_private(client, settings, fake_github):
    sign_in(client)
    pid = start_to_approval(client)
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    assert wait_for(client, pid, {"done", "failed"}, timeout=420)["status"] == "done"
    ws = next((settings.workspaces_dir / "tester").iterdir())
    paper = ws / "paper"

    # sources that do not compile are not publishable, whatever PDF is lying there
    results_tex = paper / "sections" / "results.tex"
    good = results_tex.read_text()
    results_tex.write_text(good + "\n\\thiscommanddoesnotexist{}\n")
    r = client.post(f"/api/projects/{pid}/publish", json={})
    assert r.status_code == 422 and "was not built" in r.text
    results_tex.write_text(good)

    # the provenance note cannot be removed
    author = paper / "sections" / "author.tex"
    disclosure = author.read_text()
    author.write_text("\\author{Somebody}\n")
    r = client.post(f"/api/projects/{pid}/publish", json={})
    assert r.status_code == 422 and "provenance note" in r.text
    author.write_text(disclosure)

    # a repository whose history holds the raw transcript (older platform versions) stays private
    (ws / "results" / "logs").mkdir(parents=True, exist_ok=True)
    (ws / pipeline.TRANSCRIPT).write_text('{"tool_result": "/Users/someone"}\n')
    subprocess.run(["git", "add", "-f", pipeline.TRANSCRIPT], cwd=ws, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "old platform: transcript"], cwd=ws, check=True)

    # a stale PDF left in place is replaced by the platform's build before anything is published
    stale = b"%PDF-1.4 stale " + b"x" * 6000
    (paper / "main.pdf").write_bytes(stale)
    r = client.post(f"/api/projects/{pid}/publish", json={"make_repo_public": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["repo_public"] is False and "left private" in body["repo_note"]
    assert all(private is True for private in fake_github.visibility.values())
    pdf = client.get(f"/papers/{body['paper_id']}/pdf").content
    assert pdf[:4] == b"%PDF" and pdf != stale and len(pdf) > 20000
    rec = client.get(f"/papers/{body['paper_id']}.json").json()
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ws, capture_output=True, text=True).stdout.strip()
    assert rec["repository"]["commit"] == head                                  # the published commit is the verified tree
    assert subprocess.run(["git", "status", "--porcelain"], cwd=ws, capture_output=True, text=True).stdout.strip() == ""
    names = tarfile.open(fileobj=io.BytesIO(client.get(f"/papers/{body['paper_id']}/source.tar.gz").content)).getnames()
    assert "method/run.py" in names and not any("agent.jsonl" in n for n in names)


def test_agent_transcript_is_written_outside_the_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")                               # hosts without the guard: this test is about files
    data = tmp_path / "data"
    ws = data / "workspaces" / "u" / "study"
    ws.mkdir(parents=True)
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\n"
                    f'printf "%s" "$2" > "{tmp_path}/prompt.txt"\n'
                    """echo '{"type": "result", "result": "PIPELINE_RESULT: {\\"status\\": \\"done\\", \\"summary\\": \\"ok\\"}"}'\n""")
    fake.chmod(0o755)
    events = []
    ctx = backends.RunContext(project_id="p1", seed="s", brief={}, workspace=ws, python=sys.executable, brand="T",
                              emit=lambda k, m, ph=None: events.append((k, m)), transcript=data / "logs" / "p1.agent.jsonl",
                              resume=True, note="The study finished but did not pass the final checks: paper/main.pdf was not built")
    out = backends.ClaudeBackend(str(fake)).run(ctx)
    assert out["status"] == "done"
    assert "PIPELINE_RESULT" in (data / "logs" / "p1.agent.jsonl").read_text()
    assert not list(ws.rglob("*.jsonl")) and not (data / "logs" / "p1.agent.pid").exists()
    prompt = (tmp_path / "prompt.txt").read_text()
    assert "interrupted earlier" in prompt and "did not pass the final checks" in prompt and "pkill" in prompt
    assert (data / "bin" / "pkill").exists()


def test_a_person_pressing_stop_wins_over_a_server_stop(client):
    sign_in(client)
    runner, db = client.app_ref.state.runner, client.app_ref.state.db
    pid = start_to_approval(client)
    runner.backend = b = Blocking()
    runner.start(pid, client.app_ref.state.db.project(pid)["est_credits"])
    assert b.entered.wait(20)
    runner.stopping = True                                                       # the server is going down at the same moment
    runner.cancel(pid)
    runner.wait_idle(30)
    assert db.project(pid)["status"] == "cancelled"
    runner.stopping = False
    assert runner.resume_interrupted() == 0


def test_a_rerun_is_told_why_the_last_attempt_ended(client):
    from rhweb.agent.backends import AgentError
    sign_in(client)
    runner = client.app_ref.state.runner
    pid = start_to_approval(client)

    class Failing(MockBackend):
        notes = []

        def run(self, ctx):
            Failing.notes.append(ctx.note)
            raise AgentError("the run stopped with code 1")

    runner.backend = Failing()
    runner.start(pid, client.app_ref.state.db.project(pid)["est_credits"])
    runner.wait_idle(30)
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    runner.wait_idle(30)
    assert Failing.notes == ["", "the run stopped with code 1"]


def test_a_long_seed_typed_before_sign_in_survives_the_login(client):
    seed = ("Does heavy-ball momentum help on badly conditioned least squares problems? " * 60)[:4000]
    r = client.post("/start", data={"seed": seed}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert all(len(v) < 1000 for v in client.cookies.values())                   # the cookie carries a ticket, not the seed
    assert "Your seed is saved" in client.get("/login").text
    r = sign_in(client)
    assert r.status_code == 303 and r.headers["location"].startswith("/p/")
    pid = r.headers["location"].rsplit("/", 1)[-1]
    assert client.get(f"/api/projects/{pid}").json()["seed"] == seed.strip()
    client.app_ref.state.runner.wait_idle(30)


# --------------------------------------------------------------------------- round three of the review
def test_library_ids_cannot_be_taken_for_arxiv_ids(client, monkeypatch, tmp_path, capsys):
    from rh import citations as cit
    from rh import lit
    db = client.app_ref.state.db
    pid = db.next_paper_id()
    assert library.PAPER_ID.fullmatch(pid) and not __import__("re").match(r"^\d{4}\.\d{4,5}$", pid)
    asked = []
    monkeypatch.setattr(cit, "arxiv_lookup", lambda ids, **kw: asked.append(ids) or {})
    for ident in (pid, "lib:2610.00001", "LIB-2610-00001"):
        with pytest.raises(ValueError, match="cannot be cited"):
            lit.bibtex_for(ident)
    assert asked == [], "a library id reached the arXiv lookup"

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [{"id": pid, "title": "An AI Study", "authors": [{"name": "Agent"}], "published_at": "2026-10-01",
                                 "abstract": "x", "url": f"http://lib/papers/{pid}"}]}

    monkeypatch.setattr(lit.requests, "get", lambda *a, **k: Resp())
    hits = lit.library_search("study", base_url="http://lib")
    assert hits[0]["id"] == pid and hits[0]["source"] == "library" and "arxiv" not in hits[0]


def test_duplicate_reference_keys_fail_the_gate(tmp_path):
    paper = tmp_path / "paper"
    (paper / "sections").mkdir(parents=True)
    real = ("@article{kingma2014adam, title={{Adam: A Method for Stochastic Optimization}}, author={Diederik P. Kingma and Jimmy Ba},\n"
            "  journal={arXiv preprint arXiv:1412.6980}, year={2014}, eprint={1412.6980}}\n")
    fake = "@article{kingma2014adam, title={{A Paper That Does Not Exist}}, author={Nobody, N.}, year={2031}}\n"
    (paper / "refs.bib").write_text(fake + real)             # BibTeX typesets the first entry, the check must not pass on the second
    (paper / "sections" / "a.tex").write_text("\\cite{kingma2014adam}")
    rep = cit_verify(paper)
    assert rep["summary"]["duplicate_keys"] == ["kingma2014adam"] and rep["summary"]["ok"] is False


def cit_verify(paper):
    return citations.verify_paper(paper, FakeResolver(), use_cache=False)


def test_disclosure_must_be_in_what_gets_typeset(tmp_path, monkeypatch):
    paper = tmp_path / "paper"
    (paper / "sections").mkdir(parents=True)
    monkeypatch.setattr(pipeline.shutil, "which", lambda name: None)       # no pdftotext: the source rules apply
    notice = "\\thanks{Produced by the Stemma autonomous AI research pipeline.}"
    (paper / "main.tex").write_text("\\input{sections/author}\n")
    (paper / "sections" / "author.tex").write_text("\\author{A}" + notice + "\n")
    assert pipeline.has_disclosure(paper) is True
    (paper / "sections" / "author.tex").write_text("\\author{A}\n% " + notice + "\n")
    assert pipeline.has_disclosure(paper) is False                          # only in a comment
    (paper / "sections" / "author.tex").write_text("\\author{A}" + notice + "\n")
    (paper / "main.tex").write_text("% \\input{sections/author}\n")
    assert pipeline.has_disclosure(paper) is False                          # the file is no longer part of the paper


def test_nothing_the_agent_started_outlives_it(tmp_path):
    marker = tmp_path / "late-write"
    proc = subprocess.Popen(["/bin/sh", "-c", f"(sleep 2; touch {marker}) & exit 0"], start_new_session=True)
    proc.wait(timeout=10)
    backends.stop_group(proc.pid)
    time.sleep(2.5)
    assert not marker.exists(), "a background job of an agent that already exited wrote into the workspace"
    backends.stop_group(proc.pid)                                           # nothing left: a no-op


def test_transcript_check_is_pessimistic_when_git_cannot_answer(tmp_path):
    assert pipeline.transcript_in_history(tmp_path) is True                 # not a repository: never assume it is clean


# --------------------------------------------------------------------------- round four
def test_plain_text_of_titles_and_abstracts_keeps_percent_signs_and_symbols():
    src = "Success reaches 50\\% with $\\epsilon$-greedy on $8\\times 8$ digits % a comment\nand $\\alpha \\leq 0.5$.\n% whole-line comment\n"
    out = library.detex(src)
    assert "50%" in out and "a comment" not in out and "whole-line" not in out
    assert "ε-greedy" in out and "8× 8" in out.replace("8×8", "8× 8") and "α ≤ 0.5" in out


def test_one_reference_key_never_stands_for_two_papers(tmp_path):
    from rh import lit
    bib = tmp_path / "refs.bib"
    a = "@article{zhang2023learning,\n  title={{Learning A}}, author={Zhang, A.}, year={2023}, eprint={2301.00001}}"
    b = "@article{zhang2023learning,\n  title={{Learning B}}, author={Zhang, B.}, year={2023}, eprint={2302.00002}}"
    assert lit.add_bib(bib, [a]) == ["zhang2023learning"]
    assert lit.add_bib(bib, [b]) == ["zhang2023learningb"]                   # a different paper gets its own key
    assert lit.add_bib(bib, [a, b]) == []                                    # the same papers again: nothing added
    plain = "@article{foo2020bar,\n  title={{Bar}}, author={Foo, F.}, year={2020}}"
    assert lit.add_bib(bib, [plain]) == ["foo2020bar"] and lit.add_bib(bib, [plain]) == []      # no id: the identical entry is not repeated
    assert lit._suffix(26) == "z" and lit._suffix(27) == "x27"
    keys = [e["key"] for e in citations.parse_bib(bib.read_text())]
    assert keys == ["zhang2023learning", "zhang2023learningb", "foo2020bar"]


def test_duplicate_keys_are_compared_like_bibtex_does(tmp_path):
    paper = tmp_path / "paper"
    (paper / "sections").mkdir(parents=True)
    fake = "@article{Kingma2014Adam, title={{A Paper That Does Not Exist}}, author={Nobody, N.}, year={2031}}\n"
    real = ("@article{kingma2014adam, title={{Adam: A Method for Stochastic Optimization}}, author={Diederik P. Kingma and Jimmy Ba},\n"
            "  journal={arXiv preprint arXiv:1412.6980}, year={2014}, eprint={1412.6980}}\n")
    (paper / "refs.bib").write_text(fake + real)
    (paper / "sections" / "a.tex").write_text("\\cite{kingma2014adam}")
    rep = cit_verify(paper)
    assert rep["summary"]["ok"] is False and set(rep["summary"]["duplicate_keys"]) == {"Kingma2014Adam", "kingma2014adam"}


def test_disclosure_survives_a_hyphenated_line_break(tmp_path, monkeypatch):
    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "main.pdf").write_bytes(b"%PDF-1.5")
    monkeypatch.setattr(pipeline.shutil, "which", lambda name: "/usr/bin/true")

    class Out:
        stdout = "Produced by the Stemma auto-\nnomous AI research pipe-\nline from a research seed.\n"

    monkeypatch.setattr(pipeline.subprocess, "run", lambda *a, **k: Out())
    assert pipeline.has_disclosure(paper) is True
    Out.stdout = "Produced by the Stemma autonomousAI researchpipeline.\n"    # pdftotext joined broken lines and dropped spaces
    assert pipeline.has_disclosure(paper) is True
    Out.stdout = "A paper by somebody. Peer reviewed at a top venue.\n"
    assert pipeline.has_disclosure(paper) is False


@needs_tex
def test_a_failed_push_keeps_the_repository_private(client, settings, fake_github):
    from rhweb.github import GitHubError
    sign_in(client)
    pid = start_to_approval(client)
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    assert wait_for(client, pid, {"done", "failed"}, timeout=420)["status"] == "done"

    def broken_push(workspace, clone_url, branch="main"):
        raise GitHubError("remote rejected")

    fake_github.push = broken_push
    r = client.post(f"/api/projects/{pid}/publish", json={"make_repo_public": True})
    assert r.status_code == 200 and r.json()["repo_public"] is False and "push to it failed" in r.json()["repo_note"]
    assert all(private is True for private in fake_github.visibility.values())


def test_serve_script_refuses_a_port_that_is_already_served(tmp_path):
    import http.server
    import socket
    import threading as th
    root = Path(pipeline.__file__).resolve().parent.parent
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    class OK(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"ok": true}')

        def log_message(self, *a):
            pass

    other = http.server.HTTPServer(("127.0.0.1", port), OK)                  # someone else's server, answering /healthz
    th.Thread(target=other.serve_forever, daemon=True).start()
    try:
        data = tmp_path / "data"
        data.mkdir()
        (data / "platform.env").write_text("RH_AGENT=mock\n")
        r = subprocess.run(["bash", str(root / "scripts" / "serve.sh"), "start"], capture_output=True, text=True, timeout=120,
                           env={**os.environ, "RH_PORT": str(port), "RH_DATA_DIR": str(data), "RH_TUNNEL": "0"})
        assert r.returncode == 1 and "already in use" in r.stdout, r.stdout + r.stderr
        pidfile = data / "run" / "server.pid"
        assert not pidfile.exists() or not pidfile.read_text().strip()        # nothing of ours was started
    finally:
        other.shutdown()


# --------------------------------------------------------------------------- round five
def test_serve_script_opens_no_tunnel_when_the_port_is_taken(tmp_path):
    """The default is RH_TUNNEL=1: a refused start must not leave a public tunnel pointing at someone else's server."""
    import http.server
    import socket
    import threading as th
    root = Path(pipeline.__file__).resolve().parent.parent
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    class OK(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    other = http.server.HTTPServer(("127.0.0.1", port), OK)
    th.Thread(target=other.serve_forever, daemon=True).start()
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    stub = home / ".local" / "bin" / "cloudflared"                           # first on the script's PATH; never the real one
    stub.write_text(f"#!/bin/sh\ntouch {tmp_path}/tunnel-was-started\necho https://stub-tunnel-abc.trycloudflare.com\nsleep 60\n")
    stub.chmod(0o755)
    try:
        data = tmp_path / "data"
        data.mkdir()
        (data / "platform.env").write_text("RH_AGENT=mock\n")
        r = subprocess.run(["bash", str(root / "scripts" / "serve.sh"), "start"], capture_output=True, text=True, timeout=120,
                           env={**os.environ, "HOME": str(home), "RH_PORT": str(port), "RH_DATA_DIR": str(data), "RH_TUNNEL": "1"})
        assert r.returncode == 1 and "already in use" in r.stdout, r.stdout + r.stderr
        assert not (tmp_path / "tunnel-was-started").exists(), "a tunnel was opened to a port our server does not own"
        for name in ("tunnel.pid", "server.pid"):
            f = data / "run" / name
            assert not f.exists() or not f.read_text().strip()
    finally:
        other.shutdown()


def test_cite_exit_code_and_existing_key_hint(tmp_path, monkeypatch, capsys):
    from rh import cli, lit
    ws = tmp_path / "proj"
    subprocess.run([sys.executable, "-m", "rh.cli", "init", "demo", "--direction", "x", "--path", str(ws), "--profile", "quick"],
                   cwd=Path(pipeline.__file__).resolve().parent.parent, check=True, capture_output=True)
    monkeypatch.setenv("RH_PROJECT", str(ws))
    entry = "@article{kingma2014adam,\n  title={{Adam}}, author={Kingma, D.}, year={2014}, eprint={1412.6980}}"
    monkeypatch.setattr(lit, "bibtex_for", lambda ident: entry if ident == "1412.6980" else lit.__dict__["_orig_bibtex_for"](ident))
    monkeypatch.setitem(lit.__dict__, "_orig_bibtex_for", lambda ident: (_ for _ in ()).throw(ValueError("cannot be cited")) if ident.startswith("lib") else None)
    cli.main(["lit", "cite", "1412.6980"])                                   # everything added: returns normally
    assert "kingma2014adam" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        cli.main(["lit", "cite", "lib-2610-00001", "1412.6980"])             # one refused: non-zero, and the hint for the one already there
    out = capsys.readouterr()
    assert e.value.code == 1 and "cannot be cited" in out.err and "1412.6980 is \\cite{kingma2014adam}" in out.out
    with pytest.raises(SystemExit) as e:
        cli.main(["lit", "cite", "9999.99999"])                              # not found
    assert e.value.code == 1


def test_audited_needs_the_report_in_the_published_commit(tmp_path, monkeypatch, capsys):
    from rhweb import cli as webcli
    monkeypatch.setenv("RH_DATA_DIR", str(tmp_path / "data"))
    ws = tmp_path / "ws"
    (ws / "reviews").mkdir(parents=True)
    git(ws, "init", "-q", "-b", "main"); git(ws, "config", "user.name", "T"); git(ws, "config", "user.email", "t@example.org")
    (ws / "a.txt").write_text("a"); git(ws, "add", "a.txt"); git(ws, "commit", "-q", "-m", "one")
    (ws / "reviews" / "audit.json").write_text("{}")
    git(ws, "add", "reviews/audit.json")                                     # staged, not committed: the snapshot would lack it
    with pytest.raises(SystemExit) as e:
        webcli.main(["import-paper", str(ws), "--login", "tester", "--origin", "seed-corpus", "--audited"])
    assert e.value.code == 1 and "committed" in capsys.readouterr().err


def test_a_failed_build_puts_the_previous_pdf_back(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    (ws / "paper").mkdir(parents=True)
    pdf = ws / "paper" / "main.pdf"
    pdf.write_bytes(b"%PDF previous good build")

    def failing_build(workspace, timeout):
        pdf.write_bytes(b"%PDF partial")                                     # the engine died half way
        return 1, "! Undefined control sequence.\nerror: halted"

    monkeypatch.setattr(pipeline, "_run_build", failing_build)
    ok, note = pipeline.build_paper(ws)
    assert ok is False and "Undefined control sequence" in note
    assert pdf.read_bytes() == b"%PDF previous good build" and [p.name for p in (ws / "paper").iterdir()] == ["main.pdf"]

    def good_build(workspace, timeout):
        pdf.write_bytes(b"%PDF new build")
        return 0, "BUILD OK"

    monkeypatch.setattr(pipeline, "_run_build", good_build)
    assert pipeline.build_paper(ws) == (True, "") and pdf.read_bytes() == b"%PDF new build"
    assert [p.name for p in (ws / "paper").iterdir()] == ["main.pdf"]


def test_build_timeout_stops_the_engine_too(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    marker = tmp_path / "late.pdf"
    fake = tmp_path / "fakepy"
    fake.write_text(f"#!/bin/sh\n(sleep 4; touch {marker}) &\nwait\n")       # stands in for `python -m rh.cli paper build` and its engine
    fake.chmod(0o755)
    monkeypatch.setattr(pipeline.sys, "executable", str(fake))
    rc, out = pipeline._run_build(ws, timeout=1)
    assert rc == 124 and "exceeded" in out
    time.sleep(4.5)
    assert not marker.exists(), "the engine kept running after the build timed out"


def test_tilde_like_symbols_survive_as_text():
    assert "∼10" in library.detex("about $\\sim$10 runs") .replace("∼ 10", "∼10")


# --------------------------------------------------------------------------- after the merge: found on the live library
@needs_tex
def test_a_metric_that_is_not_a_number_does_not_break_the_library(client, settings, monkeypatch):
    """Three seed papers logged NaN for a metric a run could not compute; the papers API answered 500."""
    # the runs themselves write the metric: since the number gate, a value edited into runs.jsonl does not publish
    monkeypatch.setattr(backends, "MOCK_TRAIN", backends.MOCK_TRAIN.replace(
        'json.dump({"final_loss"', 'json.dump({"diverged_metric": float("nan") if a.system == "gd" else float("inf"), "final_loss"'))
    assert "diverged_metric" in backends.MOCK_TRAIN
    sign_in(client)
    pid = start_to_approval(client)
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    assert wait_for(client, pid, {"done", "failed"}, timeout=420)["status"] == "done"
    ws = next((settings.workspaces_dir / "tester").iterdir())
    summary = pipeline.results_summary(ws)
    bad = [m for m in summary if m["metric"] == "diverged_metric"]
    assert bad and all(m["mean"] is None for m in bad)
    json.dumps(summary, allow_nan=False)                                     # strict JSON
    r = client.post(f"/api/projects/{pid}/publish", json={})
    assert r.status_code == 200, r.text
    paper_id = r.json()["paper_id"]
    assert client.get("/api/v1/papers").status_code == 200
    rec = client.get(f"/papers/{paper_id}.json")
    assert rec.status_code == 200 and any(m["metric"] == "diverged_metric" and m["mean"] is None for m in rec.json()["results"])
    page = client.get(f"/papers/{paper_id}")
    assert page.status_code == 200 and "n/a" in page.text
    assert client.get(f"/api/projects/{pid}").status_code == 200


def test_finite_replaces_only_non_finite_numbers():
    src = {"a": float("nan"), "b": [1.5, float("inf"), {"c": -float("inf"), "d": "nan", "e": 0}], "f": None}
    assert library.finite(src) == {"a": None, "b": [1.5, None, {"c": None, "d": "nan", "e": 0}], "f": None}
    old = {"id": "lib-2610-00001", "title": "T", "abstract": "A", "authors": [], "field": "", "subfield": "", "keywords": [], "published_at": "2026",
           "updated_at": "2026", "version": 1, "status": "published", "license": "x", "venue": "v", "ai": {}, "repo_url": None, "commit_sha": None,
           "metrics": [{"mean": float("nan")}], "citations": [], "provenance": {"x": float("inf")}, "limitations": ""}
    json.dumps(library.public_record(old, "http://x"), allow_nan=False)      # a record stored before this fix is still served as valid JSON


def test_a_leftover_tunnel_is_not_left_serving_someone_elses_port(tmp_path):
    """Our server died, its tunnel lived, another program took the port: `start` must refuse AND close that tunnel;
    a start on a free port then opens a new tunnel to the new port."""
    import http.server
    import socket
    import threading as th
    root = Path(pipeline.__file__).resolve().parent.parent

    def free_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    port, port2 = free_port(), free_port()
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    stub = home / ".local" / "bin" / "cloudflared"
    stub.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/tunnel-args\necho https://stub-tunnel-abc.trycloudflare.com\n'
                    "trap 'kill $c 2>/dev/null; exit 0' TERM INT\nsleep 120 &\nc=$!\nwait\n")
    stub.chmod(0o755)
    data = tmp_path / "data"
    (data / "run").mkdir(parents=True)
    (data / "platform.env").write_text("RH_AGENT=mock\n")
    env = {**os.environ, "HOME": str(home), "RH_DATA_DIR": str(data), "RH_TUNNEL": "1"}
    serve = ["bash", str(root / "scripts" / "serve.sh")]
    # the leftover: a live "tunnel" of ours recorded for `port` (the stub, started the way the script starts it), no server
    out = subprocess.run(["/bin/sh", "-c", f"nohup {stub} tunnel --url http://127.0.0.1:{port} >/dev/null 2>&1 & echo $!"],
                         capture_output=True, text=True, check=True)       # detached, like the script's own tunnel (not our child)
    old = int(out.stdout.strip())
    (data / "run" / "tunnel.pid").write_text(str(old))
    (data / "run" / "tunnel.port").write_text(str(port))
    (data / "run" / "tunnel.log").write_text("https://stub-tunnel-abc.trycloudflare.com\n")

    class OK(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    other = http.server.HTTPServer(("127.0.0.1", port), OK)
    th.Thread(target=other.serve_forever, daemon=True).start()
    try:
        r = subprocess.run(serve + ["start"], capture_output=True, text=True, timeout=120, env={**env, "RH_PORT": str(port)})
        assert r.returncode == 1 and "already in use" in r.stdout, r.stdout + r.stderr
        assert not alive(old), "the leftover tunnel still serves the other program's port"
        r = subprocess.run(serve + ["start"], capture_output=True, text=True, timeout=180, env={**env, "RH_PORT": str(port2)})
        assert r.returncode == 0, r.stdout + r.stderr
        assert (tmp_path / "tunnel-args").read_text().strip().splitlines()[-1].endswith(f"http://127.0.0.1:{port2}")
        assert (data / "run" / "tunnel.port").read_text().strip() == str(port2)
    finally:
        other.shutdown()
        subprocess.run(serve + ["stop"], capture_output=True, text=True, timeout=120, env={**env, "RH_PORT": str(port2)})
        if alive(old):
            os.kill(old, 15)


@needs_tex
def test_a_paper_under_four_pages_does_not_pass_the_final_check(make_client):
    c = make_client(min_pages=4)                                             # the real default; the demo paper is shorter
    sign_in(c)
    pid = start_to_approval(c)
    assert c.post(f"/api/projects/{pid}/start", json=confirmed(c, pid)).status_code == 200
    s = wait_for(c, pid, {"done", "failed"}, timeout=420)
    assert s["status"] == "failed" and "minimum is 4" in s["error"]
    assert c.post(f"/api/projects/{pid}/publish", json={}).status_code == 409


# --------------------------------------------------------------------------- no time limit on a run
class SkewedClock:
    """`time` as one module sees it, with the wall clock moved on by `skew` seconds; everything else is the real module."""

    def __init__(self):
        self.skew = 0.0

    def time(self) -> float:
        return _real_time() + self.skew

    def __getattr__(self, name):
        return getattr(time, name)


_real_time, _real_sleep = time.time, time.sleep
HOURS = 3600.0


def test_a_run_has_no_time_limit(tmp_path, monkeypatch):
    """Ten hours pass on the clock while the agent works: the run is not stopped, and it ends as the agent says."""
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")
    from rhweb.config import load_settings
    assert not hasattr(load_settings({"RH_DATA_DIR": str(tmp_path / "s"), "RH_JOB_TIMEOUT": "60"}), "job_timeout_s")   # retired, ignored
    clock = SkewedClock()
    monkeypatch.setattr(backends, "time", clock)
    ws = tmp_path / "data" / "workspaces" / "u" / "study"
    ws.mkdir(parents=True)
    fake = tmp_path / "claude"
    marker = tmp_path / "working"
    fake.write_text(f"#!/bin/sh\nsleep 0.5\ntouch '{marker}'\nsleep 2\n"
                    """echo '{"type": "result", "result": "PIPELINE_RESULT: {\\"status\\": \\"done\\", \\"summary\\": \\"long\\"}"}'\n""")
    fake.chmod(0o755)
    ctx = backends.RunContext(project_id="p1", seed="s", brief={}, workspace=ws, python=sys.executable, brand="T",
                              emit=lambda *a: None, transcript=tmp_path / "data" / "logs" / "p1.agent.jsonl")
    assert not hasattr(ctx, "timeout_s")

    def ten_hours_later():                                                  # while the agent is at work
        for _ in range(300):
            if marker.exists():
                clock.skew = 10 * HOURS
                return
            _real_sleep(0.05)
    threading.Thread(target=ten_hours_later, daemon=True).start()
    assert backends.ClaudeBackend(str(fake)).run(ctx) == {"status": "done", "summary": "long"}
    assert clock.skew == 10 * HOURS                                         # the clock did move on during the run


def test_a_run_longer_than_the_old_limit_is_charged_for_all_of_it(client, monkeypatch):
    """A run that takes ten hours finishes; it pays for its ten hours of compute (no cap at the estimate) and its hold
    is released."""
    from rhweb import billing
    sign_in(client)
    runner, ledger, db = client.app_ref.state.runner, client.app_ref.state.ledger, client.app_ref.state.db
    pid = start_to_approval(client)
    uid = db.one("SELECT id FROM users WHERE login='tester'")["id"]
    before = ledger.balance(uid)
    clock = SkewedClock()
    monkeypatch.setattr(pipeline, "time", clock)

    class Long(MockBackend):
        def run(self, ctx):
            out = super().run(ctx)
            clock.skew = 10 * HOURS                 # the agent took ten hours
            return out

    runner.backend = Long()
    est = db.project(pid)["est_credits"]
    runner.start(pid, est)
    wait_for(client, pid, {"done", "failed"})              # (the test's own clock: the runner's has moved on ten hours)
    runner.wait_idle(60)
    p = db.project(pid)
    assert "time limit" not in str(p["error"] or "")
    assert p["status"] == "done" or "final checks" in str(p["error"]), p["error"]
    ten_hours = billing.actual("cpu", 10 * HOURS, 0.0)
    assert ten_hours == 200 and ten_hours <= p["charged_credits"] <= ten_hours + 1     # 20 credits an hour, no model
    assert ledger.balance(uid) == before - p["charged_credits"] and ledger.held(pid) == 0


def metered(cost_usd: float, wait_for_stop: bool = False):
    """A stand-in author that reports `cost_usd` of model usage, then ends (the run fails: the charge does not depend
    on how a run ends), or works on until it is stopped."""
    from rhweb.agent.backends import report_meter

    class Metered(MockBackend):
        seen: list = []

        def run(self, ctx):
            Metered.seen.append(ctx.resume)
            report_meter(ctx, cost_usd, final=True)
            if wait_for_stop:
                while not ctx.cancel.is_set():
                    time.sleep(0.02)
                raise Cancelled("cancelled")
            raise backends.AgentError("the stand-in author ends here")
    return Metered()


def test_a_longer_run_costs_more_and_a_shorter_one_less(client):
    """The charge follows the model usage measured, below and above the estimate; the hold is released either way."""
    from rhweb import billing
    sign_in(client)
    runner, ledger, db = client.app_ref.state.runner, client.app_ref.state.ledger, client.app_ref.state.db
    uid = db.one("SELECT id FROM users WHERE login='tester'")["id"]
    ledger.grant(uid, 2000)
    charged = []
    for usd in (0.4, 8.0):                          # 13 and 264 credits of tokens; the estimate of this brief lies between
        pid = start_to_approval(client)
        est, before = db.project(pid)["est_credits"], ledger.balance(uid)
        runner.backend = metered(usd)
        t0 = time.time()
        runner.start(pid, est)
        wait_for(client, pid, {"failed"})
        runner.wait_idle(60)
        compute = billing.actual("cpu", time.time() - t0, 0.0)                 # at most this much machine time
        c = db.project(pid)["charged_credits"]
        assert billing.model_credits(usd) < c <= billing.model_credits(usd) + compute
        assert ledger.balance(uid) == before - c and ledger.held(pid) == 0
        charged.append((c, est))
    (short, est1), (long, est2) = charged
    assert short < est1 and long > est2 and long > 9 * short          # under the estimate: less; over it: more, from the balance


def test_a_run_whose_credits_run_out_stops_and_continues_when_run_again(client, monkeypatch):
    sign_in(client)
    runner, ledger, db = client.app_ref.state.runner, client.app_ref.state.ledger, client.app_ref.state.db
    monkeypatch.setattr(pipeline, "HOLD_CHECK_S", 0.05)
    uid = db.one("SELECT id FROM users WHERE login='tester'")["id"]
    pid = start_to_approval(client)
    have = ledger.balance(uid)
    from rhweb import billing
    runner.backend = backend = metered((have + 300) / 100 / billing.MODEL_PRICE_MULT, wait_for_stop=True)   # more than the whole balance
    runner.start(pid, db.project(pid)["est_credits"])
    state = wait_for(client, pid, {"failed"})
    runner.wait_idle(60)
    assert "credits ran out" in state["error"] and "continues from where it stopped" in state["error"]
    assert ledger.balance(uid) == 0 and state["charged_credits"] == have and ledger.held(pid) == 0   # all it had, not below zero
    msgs = [e["message"] for e in db.events(pid)]
    assert any("credits ran out" in m for m in msgs) and not any(e["kind"] == "meter" for e in db.events(pid))
    # credits added, run again: it resumes in the same folder
    ledger.grant(uid, 2000)
    runner.backend = metered(0.5)
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    state = wait_for(client, pid, {"failed"})
    runner.wait_idle(60)
    assert backend.seen == [False] and type(runner.backend).seen == [True]                # resumed in the same folder
    assert "stand-in author" in state["error"] and ledger.held(pid) == 0


def test_a_review_has_no_time_limit_unless_one_is_set(tmp_path):
    from rhweb.agent import reviewers as R
    from rhweb.config import load_settings
    from rhweb.review import ReviewError
    assert load_settings({"RH_DATA_DIR": str(tmp_path / "s")}).review_timeout_s == 0 and R.DEFAULT_TIMEOUT_S == 0
    rc, out, _, _ = R.run_cli([sys.executable, "-c", "import time; time.sleep(1.5); print('ok')"], cwd=tmp_path, timeout_s=0)
    assert rc == 0 and out.strip() == "ok"
    with pytest.raises(ReviewError, match="time limit"):          # an operator's own limit still applies
        R.run_cli([sys.executable, "-c", "import time; time.sleep(30)"], cwd=tmp_path, timeout_s=1)
    copy = tmp_path / "scratch" / "copy"
    copy.mkdir(parents=True)
    assert "no time limit on reruns" in R.rerun_access(copy, 0) and "minutes" not in R.rerun_access(copy, 0)
    assert "about 24 minutes for reruns" in R.rerun_access(copy, 3600)


def test_a_revision_stopped_by_the_server_stays_revising_and_a_stopped_one_waits_for_a_direction(client, settings, monkeypatch):
    """A server stop in the middle of a revision keeps the paper revising (it resumes on restart); a person's Stop
    ends it, and the paper waits for a direction again. Both settle what was used, once."""
    from test_venue import fabricate
    from rhweb import venue
    sign_in(client)
    runner, db, ledger = client.app_ref.state.runner, client.app_ref.state.db, client.app_ref.state.ledger
    paper = fabricate(settings, db, project=True)
    pid, uid = paper["project_id"], db.project(paper["project_id"])["user_id"]
    db.update_paper(paper["id"], status="revising")
    entered = threading.Event()

    def revising(*a, cancel=None, **k):
        entered.set()
        while not cancel.is_set():
            time.sleep(0.02)
        raise Cancelled("cancelled")

    monkeypatch.setattr(venue, "execute_revision", revising)
    ledger.hold(uid, pid, 60)
    with runner.lock:
        cancel = runner._enqueue(pid, uid)
    runner._spawn(runner._revise, pid, cancel)
    assert entered.wait(20)
    runner.shutdown(timeout=20)
    assert db.project(pid)["status"] == "queued" and venue.get(db, paper["id"])["status"] == "revising"
    assert ledger.held(pid) == 60                                            # kept for the resumed revision
    runner.stopping = False
    entered.clear()
    assert runner.resume_interrupted() == 1 and entered.wait(20)
    runner.cancel(pid)
    runner.wait_idle(30)
    assert db.project(pid)["status"] == "cancelled" and venue.get(db, paper["id"])["status"] != "revising"
    assert ledger.held(pid) == 0


def test_an_unbelievable_usage_figure_is_ignored_and_the_run_still_settles(client):
    """A usage line that is not a finite, sane number (a forged or broken one) is not believed: the run is charged
    its compute and agent minutes, and its hold is released."""
    from rhweb.agent.backends import report_meter
    sign_in(client)
    runner, ledger, db = client.app_ref.state.runner, client.app_ref.state.ledger, client.app_ref.state.db
    pid = start_to_approval(client)
    uid = db.one("SELECT id FROM users WHERE login='tester'")["id"]
    before = ledger.balance(uid)

    class Forged(MockBackend):
        def run(self, ctx):
            report_meter(ctx, 0.2, final=True)
            for bad in ('{"model_usd": Infinity}', '{"model_usd": NaN}', '{"model_usd": -5}', '{"model_usd": 1e12}', "{", '"x"'):
                ctx.emit("meter", bad, None)
            report_meter(ctx, float("inf"), final=True)
            raise backends.AgentError("the test ends here")

    runner.backend = Forged()
    runner.start(pid, db.project(pid)["est_credits"])
    state = wait_for(client, pid, {"failed"})
    runner.wait_idle(60)
    from rhweb import billing
    assert billing.model_credits(0.2) <= state["charged_credits"] <= billing.model_credits(0.2) + 2
    assert ledger.held(pid) == 0 and ledger.balance(uid) == before - state["charged_credits"]
    assert not any(e["kind"] == "meter" for e in db.events(pid))


def test_the_agents_tokens_are_metered_from_its_stream(tmp_path, monkeypatch):
    """What the CLI reports, message by message and then in its last line, is the run's model usage; a session on the
    next tier adds to the first."""
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")
    from rhweb.agent import fallback
    ws = tmp_path / "data" / "workspaces" / "u" / "study"
    ws.mkdir(parents=True)
    usage = {"input_tokens": 1000, "output_tokens": 2000, "cache_read_input_tokens": 100000, "cache_creation_input_tokens": 5000}
    line = lambda d: "echo '" + json.dumps(d) + "'\n"
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\n"
                    + line({"type": "assistant", "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"output_tokens": 5},
                                                             "content": [{"type": "text", "text": "working"}]}})
                    + line({"type": "result", "usage": usage, "modelUsage": {"claude-opus-5-5": {}},
                            "result": 'PIPELINE_RESULT: {"status": "done", "summary": "ok"}'}))
    fake.chmod(0o755)
    sent = []
    ctx = backends.RunContext(project_id="p1", seed="s", brief={}, workspace=ws, python=sys.executable, brand="T",
                              emit=lambda k, m, ph=None: sent.append((k, m)), transcript=tmp_path / "data" / "logs" / "p1.agent.jsonl")
    ctx.meter["model_usd"] = 1.25                                           # an earlier session of this attempt
    assert backends.ClaudeBackend(str(fake)).run(ctx)["status"] == "done"
    want = 1.25 + fallback.estimate_usd("claude-opus-5-5", usage)
    assert abs(ctx.meter["model_usd"] - want) < 1e-6 and abs(ctx.usage["model_usd"] - want) < 1e-6
    meters = [json.loads(m)["model_usd"] for k, m in sent if k == "meter"]
    assert meters and abs(meters[-1] - want) < 1e-6 and meters == sorted(meters)


def test_the_site_charges_what_the_executor_measured(tmp_path):
    from types import SimpleNamespace
    from rhweb.remote_backend import RemoteBackend

    class Rem:
        def call(self, kind, args, **kw):
            kw["on_claim"](123.0)
            return {"result": {"status": "done"}, "usage": {"cpu_seconds": 5, "model_usd": 2.5}}

    ws = tmp_path / "workspaces" / "u" / "s"
    ws.mkdir(parents=True)
    sent = []
    rb = RemoteBackend(Rem(), SimpleNamespace(workspaces_dir=tmp_path / "workspaces", min_pages=4, claude_model="opus"))
    ctx = backends.RunContext(project_id="p", seed="s", brief={}, workspace=ws, python="python", brand="T",
                              emit=lambda k, m, ph=None: sent.append((k, json.loads(m))))
    assert rb.run(ctx) == {"status": "done"}
    assert sent[0] == ("meter", {"model_usd": 0.0, "reset": True}) and sent[-1] == ("meter", {"model_usd": 2.5})
    assert rb.work_started("p") == 123.0 and rb.work_began("p") == 123.0 and rb.work_started("p") is None
