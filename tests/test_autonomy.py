"""The account's autonomy setting (rhweb/gates.py AUTONOMY, docs/GATES.md): how much a study's owner is asked.

Hands-on: every gate waits for a confirmation. Balanced (the default): the gates stop only on low novelty and on a
failed theory check (tests/test_gates.py). Autopilot: nothing waits; what was decided without asking is recorded in
the study and summarised at its end; only a hard failure stops it."""
from pathlib import Path

from conftest import PRIOR_WORK, needs_tex, sign_in, wait_for
from test_gates import SEED, TWIN, answer, run_to, start, state

END = {"done", "failed", "cancelled", "awaiting_theory", "awaiting_novelty", "awaiting_approval", "awaiting_answers"}


def record_gates(client):
    """What the author agent is told about the theory check, session by session."""
    backend, seen = client.app_ref.state.runner.backend, []
    real = backend.run

    def run(ctx):
        seen.append(dict(ctx.gate))
        return real(ctx)
    backend.run = run
    return seen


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
    # the study was never visible as ready for approval before the hold: there was no moment in which it could be started
    client.app_ref.state.runner.wait_idle()
    said = [e["message"] for e in client.get(f"/api/projects/{pid}?after=0").json()["events"]]
    assert not any("Brief ready for approval" in m for m in said) and any("Hands-on: read the report and confirm" in m for m in said)
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "proceed"}).json()["status"] == "awaiting_approval"
    gates_seen = record_gates(client)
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
    assert gates_seen == [{"until": "experiments"}, {"cleared": True}]                  # the author was never told the predictions failed
    brief = (ws / "BRIEF.md").read_text()
    assert "held automatically" not in brief and "were not asked" not in brief          # nothing was decided for this owner


def test_hands_on_a_direction_after_a_check_that_held_does_not_say_the_predictions_failed(client, searcher):
    from rhweb.agent.backends import theory_gate_prompt
    sign_in(client)
    choose(client, "hands_on")
    pid = start(client)
    answer(client, pid, {"awaiting_novelty"})
    client.post(f"/api/projects/{pid}/novelty", json={"action": "proceed"})
    gates_seen = record_gates(client)
    s = run_to(client, pid, {"awaiting_theory", "done", "failed"})
    assert s["status"] == "awaiting_theory" and s["theory"]["hold"] == "hands_on" and s["theory"]["verdict"] == "holding"
    direction = "Add a third optimiser with Nesterov momentum to the main comparison."
    assert client.post(f"/api/projects/{pid}/theory", json={"action": "revise", "direction": direction}).status_code == 200
    s = wait_for(client, pid, {"awaiting_theory", "done", "failed"}, timeout=420)
    assert s["status"] == "awaiting_theory" and s["theory"]["rounds"] == 2 and s["theory"]["post_hoc"]
    told = gates_seen[1]
    assert told == {"decision": "revise", "direction": direction, "round": 1, "held": True, "until": "experiments"}
    prompt = theory_gate_prompt(told)
    assert "That check did not stop the study" in prompt and "the first prediction did not hold" not in prompt and direction in prompt
    assert "the first prediction did not hold" in theory_gate_prompt(dict(told, held=False))       # after a failed check it does say so
    client.post(f"/api/projects/{pid}/theory", json={"action": "abort"})


def test_a_setting_changed_to_hands_on_cannot_be_started_past(client, searcher):
    sign_in(client)
    pid = start(client)
    s = answer(client, pid, {"awaiting_approval"})                                       # Balanced: ready for approval
    assert not s["novelty"].get("hold")
    choose(client, "hands_on")
    r = client.post(f"/api/projects/{pid}/start", json={})
    assert r.status_code == 409 and "Hands-on" in r.json()["error"]
    s = state(client, pid)
    assert s["status"] == "awaiting_novelty" and s["novelty"]["hold"] == "hands_on" and s["charged_credits"] == 0
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "proceed"}).status_code == 200
    assert client.post(f"/api/projects/{pid}/start", json={}).status_code == 200        # confirmed: now it starts
    client.post(f"/api/projects/{pid}/cancel", json={})
    client.app_ref.state.runner.wait_idle(120)


def test_what_the_author_is_told_survives_a_restart_or_a_rerun():
    """The gate is built from the stored round, so a second session that is resumed or run again is told the same."""
    from rhweb.pipeline import author_gate
    failed = {"verdict": "contradicted", "pause": True}
    auto = {"cleared": True, "rounds": [dict(failed, action="continue", by="autopilot")]}
    assert author_gate(auto, False) == {"decision": "continue", "auto": True}
    assert author_gate({"cleared": True, "rounds": [dict(failed, action="continue", by="tester")]}, False) == {"decision": "continue", "auto": False}
    assert author_gate({"cleared": True, "rounds": [{"verdict": "holding", "pause": False}]}, False) == {"cleared": True}
    assert author_gate({"cleared": True, "rounds": [{"verdict": "holding", "pause": False, "hold": "hands_on", "action": "continue"}]}, False) == {"cleared": True}
    pending = {"rounds": [dict(failed, action="revise")], "pending": {"decision": "revise", "direction": "narrow the claim to one task", "round": 1, "held": False}}
    assert author_gate(pending, True) == {"decision": "revise", "direction": "narrow the claim to one task", "round": 1, "until": "experiments"}
    assert author_gate({}, True) == {"until": "experiments"}


def test_autopilot_starts_nothing_for_an_account_that_may_no_longer_run(make_client, searcher):
    c = make_client(allowed_users={"tester"})
    sign_in(c)
    pid = start(c)                                                                       # Balanced: waits for the answers
    s = wait_for(c, pid, {"awaiting_answers"})
    choose(c, "autopilot")
    c.app_ref.state.settings.allowed_users = {"somebody-else"}                           # the invitation is withdrawn
    answers = {q["id"]: q["options"][0] for q in s["questions"]["questions"]}
    assert c.post(f"/api/projects/{pid}/answers", json={"answers": answers}).status_code == 403
    assert state(c, pid)["status"] == "awaiting_answers"
    user = c.app_ref.state.db.one("SELECT * FROM users WHERE login='tester'")
    assert c.app_ref.state.runner.may_start(user) == "This account may not start compute."
    c.app_ref.state.settings.allowed_users = {"tester"}
    assert c.app_ref.state.runner.may_start(user) is None


@needs_tex
def test_autopilot_runs_end_to_end_and_says_what_it_decided(make_client, searcher):
    searcher.papers = PRIOR_WORK + [TWIN]                                                # low novelty, and predictions the runs contradict
    c = make_client(mock_theory="fail")
    sign_in(c)
    choose(c, "autopilot")
    gates_seen = record_gates(c)
    pid = start(c)
    s = settled(c, pid)
    assert s["status"] == "done", (s["status"], s.get("error"))
    assert gates_seen == [{"until": "experiments"}, {"decision": "continue", "auto": True}]     # the author is told the predictions did not hold
    assert s["autonomy"] == "autopilot" and s["answers"] == {"autopilot": True} and s["checks"]["passed"] and s["charged_credits"] > 0
    n, t = s["novelty"], s["theory"]
    assert n["verdict"] == "low" and n["stop"] and n["action"] == "proceed" and n["by"] == "autopilot" and not n["blocks"]
    assert t["verdict"] == "contradicted" and t["action"] == "continue" and t["by"] == "autopilot" and t["cleared"] and t["rounds"] == 1
    summary = " | ".join(s["autopilot"])
    assert len(s["autopilot"]) == 4 and "questions were skipped" in s["autopilot"][0] and "approved" in s["autopilot"][2]
    assert "judged low" in summary and "Example et al. 2024" in summary and "contradicted" in summary
    ws = Path(c.app_ref.state.db.project(pid)["workspace"])
    assert "continued automatically although the check stopped it" in (ws / "literature" / "novelty_gate.md").read_text()
    check = (ws / "results" / "THEORY_CHECK.md").read_text()
    assert "Continued automatically" in check and "Nobody was asked" in check and "Decision of the owner" not in check
    brief = (ws / "BRIEF.md").read_text()                # the two decisions before the run are in the repository too
    assert "The clarifying questions were not asked" in brief and "(no answer)" not in brief
    assert "approved and the credits for the run were held automatically" in brief and "nobody clicked Approve" in brief
    said = " ".join(e["message"] for e in c.get(f"/api/projects/{pid}?after=0").json()["events"])
    assert "Autopilot: the questions are skipped" in said and "Autopilot: the novelty check judged this idea low" in said
    assert "Autopilot: the results do not support the predictions" in said
    assert s["autopilot"].index(next(x for x in s["autopilot"] if "approved" in x)) == 2          # in the order it happened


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
    assert s["autopilot"] == ["The clarifying questions were skipped: the first brief was written from the seed alone."]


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
