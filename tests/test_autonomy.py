"""The account's autonomy setting (rhweb/gates.py AUTONOMY, docs/GATES.md): how much a study's owner is asked.

Hands-on: every gate waits for a confirmation. Balanced (the default): the gates stop only on low novelty and on a
failed theory check (tests/test_gates.py). Autopilot: nothing waits; what was decided without asking is recorded in
the study and summarised at its end; only a hard failure stops it."""
from pathlib import Path

from conftest import PRIOR_WORK, needs_tex, sign_in, wait_for
from test_gates import SEED, TWIN, answer, run_to, start, state

END = {"done", "failed", "cancelled", "awaiting_theory", "awaiting_novelty", "awaiting_approval", "awaiting_answers"}


def choose(client, level):
    return client.post("/settings", data={"autonomy": level}, follow_redirects=False)


def settled(client, pid, timeout=420):
    """Wait until nothing is running for the study, then give its state."""
    s = wait_for(client, pid, END, timeout=timeout)
    client.app_ref.state.runner.wait_idle(timeout)
    return wait_for(client, pid, END, timeout=timeout)


def test_the_setting_is_kept_per_account_and_defaults_to_balanced(make_client):
    c = make_client()
    assert c.get("/settings", follow_redirects=False).status_code == 303                 # sign in first
    sign_in(c)
    page = c.get("/settings")
    assert page.status_code == 200 and all(x in page.text for x in ("Hands-on", "Balanced", "Autopilot", 'value="balanced" checked'))
    assert 'href="/settings"' in c.get("/").text
    assert choose(c, "everything").status_code == 400
    assert c.post("/settings", data={"autonomy": "autopilot"}, headers={"Origin": "https://evil.example"}).status_code == 403
    db = c.app_ref.state.db
    assert db.one("SELECT autonomy FROM users WHERE login='tester'")["autonomy"] is None
    r = choose(c, "hands_on")
    assert r.status_code == 303 and r.headers["location"] == "/settings?saved=1"
    assert db.one("SELECT autonomy FROM users WHERE login='tester'")["autonomy"] == "hands_on"
    assert 'value="hands_on" checked' in c.get("/settings?saved=1").text
    other = make_client(login="someone-else")                                            # another account keeps its own
    sign_in(other)
    assert 'value="balanced" checked' in other.get("/settings").text
    pid = start(other)
    assert state(other, pid)["autonomy"] == "balanced"


@needs_tex
def test_hands_on_waits_at_every_gate_even_when_nothing_stops_the_study(client, searcher):
    sign_in(client)
    choose(client, "hands_on")
    pid = start(client)
    s = answer(client, pid, {"awaiting_novelty", "awaiting_approval"})
    n = s["novelty"]
    assert s["status"] == "awaiting_novelty" and n["verdict"] == "moderate" and not n["stop"] and n["hold"] == "hands_on" and n["blocks"]
    assert client.post(f"/api/projects/{pid}/start", json={}).status_code == 409        # the report is confirmed first
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "proceed"}).json()["status"] == "awaiting_approval"
    s = run_to(client, pid, {"awaiting_theory", "done", "failed"})
    t = s["theory"]
    assert s["status"] == "awaiting_theory" and t["verdict"] == "holding" and not t["pause"] and t["hold"] == "hands_on" and not t["cleared"]
    assert t["explanation_by"] == "platform" and "support" in t["explanation"] and t["alternatives"] == []
    ws = Path(client.app_ref.state.db.project(pid)["workspace"])
    assert not (ws / "paper" / "main.pdf").exists()                                      # nothing was built past the check
    assert client.post(f"/api/projects/{pid}/theory", json={"action": "continue"}).json()["status"] == "queued"
    s = settled(client, pid)
    assert s["status"] == "done", s.get("error")
    assert s["theory"]["action"] == "continue" and s["theory"]["cleared"] and s["autopilot"] == []
    assert "autonomy setting is Hands-on" in (ws / "results" / "THEORY_CHECK.md").read_text()
    assert client.app_ref.state.db.project(pid)["theory"].get("pending") is None       # nothing told the author the predictions failed


@needs_tex
def test_autopilot_runs_end_to_end_and_says_what_it_decided(make_client, searcher):
    searcher.papers = PRIOR_WORK + [TWIN]                                                # low novelty, and predictions the runs contradict
    c = make_client(mock_theory="fail")
    sign_in(c)
    choose(c, "autopilot")
    pid = start(c)
    s = settled(c, pid)
    assert s["status"] == "done", (s["status"], s.get("error"))
    assert s["autonomy"] == "autopilot" and s["answers"] == {"autopilot": True} and s["checks"]["passed"] and s["charged_credits"] > 0
    n, t = s["novelty"], s["theory"]
    assert n["verdict"] == "low" and n["stop"] and n["action"] == "proceed" and n["by"] == "autopilot" and not n["blocks"]
    assert t["verdict"] == "contradicted" and t["action"] == "continue" and t["by"] == "autopilot" and t["cleared"] and t["rounds"] == 1
    summary = " | ".join(s["autopilot"])
    assert len(s["autopilot"]) == 4 and "questions were skipped" in s["autopilot"][0] and "approved" in s["autopilot"][1]
    assert "judged low" in summary and "Example et al. 2024" in summary and "contradicted" in summary
    ws = Path(c.app_ref.state.db.project(pid)["workspace"])
    assert "continued automatically although the check stopped it" in (ws / "literature" / "novelty_gate.md").read_text()
    check = (ws / "results" / "THEORY_CHECK.md").read_text()
    assert "Continued automatically" in check and "Nobody was asked" in check and "Decision of the owner" not in check
    said = " ".join(e["message"] for e in c.get(f"/api/projects/{pid}?after=0").json()["events"])
    assert "Autopilot: the questions are skipped" in said and "Autopilot: the novelty check judged this idea low" in said
    assert "Autopilot: the results do not support the predictions" in said


def test_autopilot_stops_for_a_hard_reason_missing_credits(client, searcher):
    sign_in(client)
    choose(client, "autopilot")
    db, ledger = client.app_ref.state.db, client.app_ref.state.ledger
    uid = db.one("SELECT id FROM users WHERE login='tester'")["id"]
    ledger.add(uid, -ledger.balance(uid), "charge", None, "test: empty the account")
    pid = start(client)
    s = settled(client, pid)
    assert s["status"] == "awaiting_approval" and s["charged_credits"] == 0 and s["novelty"]["verdict"] == "moderate"
    said = " ".join(e["message"] for e in client.get(f"/api/projects/{pid}?after=0").json()["events"])
    assert "Autopilot did not start the study: it needs" in said and "credits" in said
    assert s["autopilot"] == ["The clarifying questions were skipped: the brief was written from the seed alone."]


def test_autopilot_respects_the_limit_on_studies_at_work(make_client, searcher):
    c = make_client()
    sign_in(c)
    choose(c, "autopilot")
    c.app_ref.state.runner.may_start = lambda user: "You have 2 studies at work, which is the most one account can have running at once."
    pid = start(c)
    s = settled(c, pid)
    assert s["status"] == "awaiting_approval"
    assert any("Autopilot did not start the study: You have 2 studies at work" in e["message"] for e in c.get(f"/api/projects/{pid}?after=0").json()["events"])


def test_the_setting_applies_from_the_next_gate_of_a_study_under_way(client, searcher):
    searcher.papers = PRIOR_WORK + [TWIN]
    sign_in(client)
    pid = start(client)
    s = answer(client, pid, {"awaiting_novelty"})                                        # Balanced: low novelty waits
    assert s["novelty"]["verdict"] == "low" and s["autonomy"] == "balanced"
    choose(client, "autopilot")
    assert state(client, pid)["status"] == "awaiting_novelty"                            # changing the setting does not answer for the owner
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "retry"}).status_code == 200
    s = wait_for(client, pid, {"queued", "running", "awaiting_theory", "done", "failed"})
    n = state(client, pid)["novelty"]
    assert n["rounds"] == 2 and n["action"] == "proceed" and n["by"] == "autopilot"
    client.post(f"/api/projects/{pid}/cancel", json={})
    client.app_ref.state.runner.wait_idle(120)
