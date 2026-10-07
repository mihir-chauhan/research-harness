"""The two gates that stop a study and ask its owner (rhweb/gates.py, docs/GATES.md).

The novelty gate: after the brief the platform searches the literature itself; low novelty (or a search that could
not be done) waits for the owner, who revises, searches again, continues or drops the study. The theory check: after
the main experiments the platform evaluates the registered predictions against the run registry; a failed check
pauses the run and the owner revises, continues or aborts. What a model says at either gate is shown only where the
search records or the measured table bear it out."""
import json
from pathlib import Path

import pytest

from conftest import PRIOR_WORK, FakeSearch, needs_tex, sign_in, wait_for
from rhweb import gates
from rhweb.agent.backends import MockBackend

SEED = "Does heavy-ball momentum help on badly conditioned least squares problems?"
TWIN = {"source": "arxiv", "id": "2401.01234", "title": "A Pipeline Demonstration of Heavy-Ball Momentum on Ill-Conditioned Least Squares",
        "authors": ["Ada Example", "Bo Sample"], "year": 2024, "venue": "arXiv", "url": "https://arxiv.org/abs/2401.01234",
        "abstract": "We compare heavy-ball momentum with gradient descent on ill-conditioned least squares. Momentum reaches the "
                    "tolerance in 300 steps where gradient descent needs 400. The gap closes on well-conditioned problems."}
BRIEF = {"title": "Heavy-Ball Momentum on Ill-Conditioned Least Squares", "question": "Does momentum need fewer steps than gradient descent?",
         "method": "Compare three optimisers on synthetic least squares.", "hypotheses": ["H1: momentum needs fewer steps at condition number 1000."]}


def start(client, seed=SEED):
    r = client.post("/api/projects", json={"seed": seed})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def answer(client, pid, until):
    s = wait_for(client, pid, {"awaiting_answers"})
    answers = {q["id"]: q["options"][0] for q in s["questions"]["questions"]}
    assert client.post(f"/api/projects/{pid}/answers", json={"answers": answers}).status_code == 200
    return wait_for(client, pid, until)


def state(client, pid):
    return client.get(f"/api/projects/{pid}").json()


def shortlisted(papers):
    found = {}
    gates.merge(found, papers)
    return gates.shortlist(found, BRIEF)


# =============================================================================== novelty: what the platform keeps of a judgement
def test_a_paper_the_search_did_not_return_is_never_shown():
    papers = shortlisted(PRIOR_WORK + [TWIN])
    twin = next(p for p in papers if p["title"].startswith("A Pipeline"))
    out = gates.validate_assessment({
        "novelty": "moderate", "reasoning": f"{twin['id']} is close and P99 does it too.",
        "closest": [{"ref": "P99", "level": "same", "what_it_did": "An invented paper."},
                    {"ref": twin["id"], "level": "close", "what_it_did": "Compares momentum with gradient descent.",
                     "reported_result": "momentum reaches the tolerance in 300 steps where gradient descent needs 400", "overlap": "Same comparison."},
                    {"ref": "Smith et al. 2023", "what_it_did": "Named from memory."}]}, papers, BRIEF)
    assert [c["id"] for c in out["closest"]] == [twin["id"]] and out["dropped"]["unknown_papers"] == 3
    assert "Example et al. 2024" in out["reasoning"] and "P99" not in out["reasoning"] and "not in the search results" in out["reasoning"]
    # the quoted result is given back as the abstract writes it
    assert out["closest"][0]["reported"] == "Momentum reaches the tolerance in 300 steps where gradient descent needs 400."


def test_a_result_that_is_not_in_the_abstract_is_dropped():
    papers = shortlisted([TWIN])
    ref = papers[0]["id"]
    out = gates.validate_assessment({"novelty": "low", "closest": [
        {"ref": ref, "level": "close", "what_it_did": "It reports a 37% speed-up over gradient descent.",   # 37 is nowhere in the abstract
         "reported_result": "Momentum is 2.5 times faster than gradient descent", "overlap": "See https://evil.example/x for details."}]}, papers, BRIEF)
    c = out["closest"][0]
    assert c["reported"] is None and out["dropped"]["unquoted_results"] == 1
    assert c["reading_by"] == "abstract" and c["reading"].startswith("We compare heavy-ball momentum") and out["dropped"]["unsupported_numbers"] == 1
    assert "evil.example" not in c["overlap"] and "http" not in c["overlap"]


def test_a_quantity_however_it_is_written_must_be_in_the_abstract():
    papers = shortlisted([TWIN])
    ref = papers[0]["id"]
    for invented in ("Showed momentum reaches .99 accuracy.", "Reports an improvement of x47 over the baseline.", "Momentum is 2.5x faster.",
                     "It is ninety percent faster than gradient descent.", "Momentum is twice as fast as gradient descent."):
        out = gates.validate_assessment({"novelty": "moderate", "closest": [{"ref": ref, "what_it_did": invented}],
                                         "pivots": [{"direction": "Test where earlier work reports .93 accuracy instead.", "why": ""}]}, papers, BRIEF)
        assert out["closest"][0]["reading_by"] == "abstract" and not out["pivots"], invented
        assert out["dropped"]["unsupported_numbers"] == 2
    for words in ("Seven of the ten tasks were won by it.", "It gives a two-fold gain.", "It is three times faster.", "It wins by an order of magnitude.",
                  "About a third of the tasks improve.", "It takes hundreds of steps.", "It is faster by a factor of four.", "It reaches 93 steps."):
        out = gates.validate_assessment({"novelty": "moderate", "closest": [{"ref": ref, "what_it_did": words}]}, papers, BRIEF)
        assert out["closest"][0]["reading_by"] == "abstract", words
    decimal = shortlisted([dict(TWIN, abstract="Momentum reaches 93.1 accuracy in 1,000 steps on least squares problems.")])
    out = gates.validate_assessment({"novelty": "moderate", "closest": [{"ref": decimal[0]["id"], "what_it_did": "It reaches 93 accuracy in 1 step."}]}, decimal, BRIEF)
    assert out["closest"][0]["reading_by"] == "abstract"            # 93 and 1 are not numbers of that abstract; 93.1 and 1,000 are
    kept = gates.validate_assessment({"novelty": "moderate", "closest": [
        {"ref": ref, "what_it_did": "Momentum needs 300 steps and gradient descent 400 on ill-conditioned least squares."}]}, papers, BRIEF)
    assert kept["closest"][0]["reading_by"] == "model" and kept["dropped"]["unsupported_numbers"] == 0


def test_work_named_from_memory_is_not_shown():
    papers = shortlisted(PRIOR_WORK + [TWIN])
    twin = next(p for p in papers if p["title"].startswith("A Pipeline"))
    for memory in ("Vaswani et al. already showed exactly this; %s is unrelated.", "This was settled in 'Attention Is All You Need' and %s adds little.",
                   "Smith and Jones 2021 did the same study as %s.", "Sutskever (2013) covers it, as does %s.", "See arXiv 1706.03762 and %s.",
                   "The NeurIPS paper on momentum already does what %s does.", "Attention Is All You Need already does this, like %s."):
        out = gates.validate_assessment({"novelty": "low", "reasoning": memory % twin["id"], "gap": memory % twin["id"],
                                         "closest": [{"ref": twin["id"], "what_it_did": memory % "it", "overlap": memory % "it"}]}, papers, BRIEF)
        assert "not shown" in out["reasoning"] and out["gap"] == "" and out["dropped"]["named_from_memory"] >= 3, memory
        c = out["closest"][0]
        assert c["reading_by"] == "abstract" and c["overlap"] == ""
        shown = json.dumps(out)
        assert not any(x in shown for x in ("Vaswani", "Attention Is All", "Smith", "Sutskever", "1706", "NeurIPS")), memory
    # an abstract that itself cites someone does not license the model to cite anyone else
    citing = shortlisted(PRIOR_WORK + [dict(TWIN, abstract="Following Polyak et al. (1964) and work at NeurIPS, " + TWIN["abstract"])])
    ref = next(p for p in citing if p["title"].startswith("A Pipeline"))["id"]
    for memory in ("Sutskever et al. showed momentum matters, and Goh et al. explained why.", "Nothing like the Lookahead Optimizer or AdamW exists here.",
                   "Kingma and Ba did this already.", "It follows Loshchilov in decoupling weight decay.", "Presented at ICML by others.",
                   "Wilson ET AL covered it.", "Zhang's lookahead work is closer.", "Fast Momentum for Everyone covers this."):
        out = gates.validate_assessment({"novelty": "low", "reasoning": memory, "gap": memory, "pivots": [{"direction": memory, "why": ""}],
                                         "closest": [{"ref": ref, "what_it_did": memory, "overlap": memory}]}, citing, BRIEF)
        assert "not shown" in out["reasoning"] and not out["gap"] and not out["pivots"] and out["dropped"]["named_from_memory"] == 5, memory
        assert out["closest"][0]["reading_by"] == "abstract" and not out["closest"][0]["overlap"]
    assert gates.names_other_work("Sutskever et al. showed it.", "Following Polyak et al. we compare momentum.")
    assert not gates.names_other_work("It uses the Polyak et al. setup.", "Following Polyak et al. we compare momentum.")
    fine = gates.validate_assessment({"novelty": "low", "reasoning": f"{twin['id']} compares heavy-ball momentum with gradient descent on the same problem."},
                                     papers, BRIEF)
    assert fine["reasoning"].startswith("Example et al. 2024 compares") and fine["dropped"]["named_from_memory"] == 0


def test_a_quoted_result_is_the_whole_sentence_never_a_clause_of_it():
    """A clause cut out of a sentence can say the opposite of the sentence."""
    paper = dict(TWIN, abstract="We study momentum. We show momentum does not improve accuracy on the hard task. Code is released.")
    papers = shortlisted([paper])
    out = gates.validate_assessment({"novelty": "low", "closest": [{"ref": papers[0]["id"], "reported_result": "improve accuracy on the hard task"}]}, papers, BRIEF)
    assert out["closest"][0]["reported"] == "We show momentum does not improve accuracy on the hard task."
    assert gates.quote_in("momentum. We show momentum does not improve", paper["abstract"]) == "We study momentum. We show momentum does not improve accuracy on the hard task."
    assert gates.quote_in("momentum improves accuracy on the hard task", paper["abstract"]) is None
    fig = "Momentum does not help, see Fig. 3 where it is faster than GD by 20 steps. Code is released."
    assert gates.quote_in("it is faster than GD by 20 steps", fig) == "Momentum does not help, see Fig. 3 where it is faster than GD by 20 steps."
    assert gates.quote_in("it is faster than GD", "Momentum does not help " + "and so on " * 80 + "where it is faster than GD.") is None   # too long to show whole


def test_a_paper_judged_the_same_makes_the_novelty_low_whatever_the_headline_says():
    papers = shortlisted([TWIN])
    out = gates.validate_assessment({"novelty": "high", "closest": [{"ref": papers[0]["id"], "level": "same", "what_it_did": "The same study."}]}, papers, BRIEF)
    assert out["novelty"] == "low"
    assert gates.validate_assessment({"novelty": "certainly new"}, papers, BRIEF)["novelty"] == "unverified"


def test_links_come_from_the_record_and_one_paper_from_two_indexes_is_one_record():
    assert gates.paper_record({"title": "A real enough title", "url": "javascript:alert(1)"}) is None
    assert gates.paper_record({"title": "A real enough title", "url": "http://x.example/a b"}) is None
    rec = gates.paper_record({"title": "A real enough title", "arxiv": "2401.01234v3", "url": "https://tracker.example/?u=1", "source": "s2"})
    assert rec["url"] == "https://arxiv.org/abs/2401.01234" and rec["arxiv"] == "2401.01234"
    found = {}
    gates.merge(found, [dict(TWIN, abstract=""), {"source": "s2", "id": "abc", "arxiv": "2401.01234", "title": TWIN["title"].upper(),
                                                  "abstract": TWIN["abstract"], "url": "https://www.semanticscholar.org/paper/abc"}])
    uniq = {id(r): r for r in found.values()}
    assert len(uniq) == 1 and next(iter(uniq.values()))["abstract"] == TWIN["abstract"]


def test_a_search_that_could_not_be_done_is_not_a_pass():
    one = gates.survey(BRIEF, MockBackend(), FakeSearch(answered=["arxiv"], failed={"s2": "HTTPError: 429"}))
    assert one["verdict"] == "unverified" and one["stop"] and "1 of the scholarly indexes" in one["why_unverified"] and one["sources"]["failed"] == {"s2": "HTTPError: 429"}
    none = gates.survey(BRIEF, MockBackend(), FakeSearch(papers=[]))
    assert none["verdict"] == "unverified" and none["stop"] and none["read"] == 0

    def broken(query, limit=12):
        raise OSError("network is down")
    down = gates.survey(BRIEF, MockBackend(), broken)
    assert down["verdict"] == "unverified" and down["stop"] and down["found"] == 0

    class NoJudge(MockBackend):
        def assess_novelty(self, brief, papers):
            raise RuntimeError("the model is away")
    silent = gates.survey(BRIEF, NoJudge(), FakeSearch())
    assert silent["verdict"] == "unverified" and silent["stop"] and silent["read"] == 3 and "could not be made" in silent["why_unverified"]


def test_the_search_follows_up_and_falls_back_to_the_briefs_own_words():
    class Curious(MockBackend):
        calls = 0

        def novelty_queries(self, brief):
            raise RuntimeError("no model")

        def assess_novelty(self, brief, papers):
            Curious.calls += 1
            return {"novelty": "moderate", "reasoning": "Nothing close.", "closest": [], "more_queries": ["polyak momentum quadratic rate", "x"]}

    class Growing(FakeSearch):
        def __call__(self, query, limit=12):
            self.papers = PRIOR_WORK + ([TWIN] if "polyak" in query else [])
            return super().__call__(query, limit)

    search = Growing()
    out = gates.survey(BRIEF, Curious(), search)
    assert search.queries[0] and "polyak momentum quadratic rate" in search.queries and "x" not in search.queries
    assert Curious.calls == 2 and out["found"] == 4 and out["verdict"] == "moderate" and not out["stop"]


# =============================================================================== novelty: the study's path through the gate
def test_nothing_close_goes_on_to_approval_with_the_report_attached(client, searcher):
    sign_in(client)
    pid = start(client)
    s = answer(client, pid, {"awaiting_approval"})
    n = s["novelty"]
    assert n["verdict"] == "moderate" and not n["stop"] and not n["waiting"] and n["read"] == 3 and len(searcher.queries) >= 3
    assert n["sources"]["answered"] == ["arxiv", "openalex", "openreview", "s2"]
    urls = {c["url"] for c in n["closest"]}
    assert urls == {"https://arxiv.org/abs/1412.6980", "https://arxiv.org/abs/1609.04747", "https://doi.org/10.1016/0041-5553(64)90137-5"}
    client.app_ref.state.runner.wait_idle()             # the status is visible a moment before the event is written
    assert any("Novelty check" in e["message"] for e in client.get(f"/api/projects/{pid}?after=0").json()["events"])


def test_low_novelty_stops_the_study_until_its_owner_answers(client, searcher):
    searcher.papers = PRIOR_WORK + [TWIN]
    sign_in(client)
    pid = start(client)
    s = answer(client, pid, {"awaiting_novelty"})
    n = s["novelty"]
    assert n["verdict"] == "low" and n["stop"] and n["waiting"] and n["blocks"]
    top = n["closest"][0]
    assert top["title"] == TWIN["title"] and top["url"] == TWIN["url"] and top["level"] == "same" and top["authors"] == TWIN["authors"]
    assert top["reported"] in TWIN["abstract"] and "300 steps" in top["reported"]             # the authors' own sentence
    assert n["pivots"] and s["est_credits"] and s["charged_credits"] == 0
    # nothing can be started around the gate
    assert client.post(f"/api/projects/{pid}/start", json={}).status_code == 409
    assert client.post(f"/api/projects/{pid}/brief/revise", json={"note": "five seeds"}).status_code == 409
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "revise", "note": "x"}).status_code == 400
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "publish"}).status_code == 400
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "revise", "note": {"a": "change the idea"}}).status_code == 400
    assert state(client, pid)["status"] == "awaiting_novelty"
    # revise: the demo backend writes the same brief again, so the search is not repeated and the study still waits
    asked = len(searcher.queries)
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "revise", "note": "Test it on logistic regression instead"}).status_code == 200
    s = wait_for(client, pid, {"awaiting_novelty"})
    assert s["novelty"]["rounds"] == 2 and s["novelty"]["repeated"] == "same_idea" and len(searcher.queries) == asked
    assert s["novelty"]["history"][0]["action"] == "revise" and "logistic regression" in s["novelty"]["history"][0]["note"]
    assert "logistic regression" in s["answers"]["notes"] and "Example et al. 2024" in s["answers"]["notes"]
    # search again once the literature looks different: the study moves on
    searcher.papers = list(PRIOR_WORK)
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "retry"}).status_code == 200
    s = wait_for(client, pid, {"awaiting_approval"})
    assert s["novelty"]["rounds"] == 3 and s["novelty"]["verdict"] == "moderate" and not s["novelty"]["blocks"]
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "proceed"}).status_code == 409      # no longer waiting


def test_dropping_at_the_gate_is_not_a_way_round_it(client, searcher):
    searcher.papers = PRIOR_WORK + [TWIN]
    sign_in(client)
    pid = start(client)
    answer(client, pid, {"awaiting_novelty"})
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "abandon"}).json()["status"] == "cancelled"
    s = state(client, pid)
    assert s["status"] == "cancelled" and "novelty check" in s["error"] and s["charged_credits"] == 0
    r = client.post(f"/api/projects/{pid}/start", json={})
    assert r.status_code == 409 and "novelty check" in r.json()["error"]


def test_only_the_owner_answers_and_an_unfinished_search_can_be_run_again(make_client, searcher):
    searcher.answered = ["openalex"]
    owner = make_client()
    sign_in(owner)
    pid = start(owner)
    s = answer(owner, pid, {"awaiting_novelty"})
    assert s["novelty"]["verdict"] == "unverified" and "1 of the scholarly indexes" in s["novelty"]["why_unverified"]
    other = make_client(login="someone-else")
    sign_in(other)
    assert other.post(f"/api/projects/{pid}/novelty", json={"action": "proceed"}).status_code == 404
    assert owner.post(f"/api/projects/{pid}/novelty", json={"action": "proceed"}, headers={"Origin": "https://evil.example"}).status_code == 403
    searcher.answered = ["arxiv", "s2", "openalex"]
    assert owner.post(f"/api/projects/{pid}/novelty", json={"action": "retry"}).status_code == 200
    assert wait_for(owner, pid, {"awaiting_approval"})["novelty"]["verdict"] == "moderate"


def test_a_revision_that_fails_to_rewrite_the_brief_returns_to_the_gate(client, searcher):
    from rhweb.agent.backends import AgentError
    searcher.papers = PRIOR_WORK + [TWIN]
    sign_in(client)
    pid = start(client)
    answer(client, pid, {"awaiting_novelty"})
    runner = client.app_ref.state.runner
    real = runner.backend.brief

    def away(*a, **k):
        raise AgentError("the model is away")
    runner.backend.brief = away
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "revise", "note": "Another regime entirely"}).status_code == 200
    runner.wait_idle()
    s = state(client, pid)
    assert s["status"] == "awaiting_novelty" and s["novelty"]["action"] is None and s["novelty"]["rounds"] == 1 and not s["error"]
    runner.backend.brief = real
    # a restart in the middle of the rewrite ends the same way
    client.app_ref.state.db.update_project(pid, status="briefing", novelty={"rounds": [dict(client.app_ref.state.db.project(pid)["novelty"]["rounds"][0], action="revise")]})
    runner.resume_interrupted()
    assert state(client, pid)["status"] == "awaiting_novelty"
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "proceed"}).status_code == 200


def test_a_study_gets_a_limited_number_of_searches(client, searcher):
    searcher.papers = PRIOR_WORK + [TWIN]
    sign_in(client)
    pid = start(client)
    answer(client, pid, {"awaiting_novelty"})
    db = client.app_ref.state.db
    novelty = db.project(pid)["novelty"]
    db.update_project(pid, novelty={"rounds": novelty["rounds"] * gates.NOVELTY_MAX_ROUNDS})
    for action, body in (("retry", {}), ("revise", {"note": "another regime entirely"})):
        r = client.post(f"/api/projects/{pid}/novelty", json={"action": action, **body})
        assert r.status_code == 409 and "searched" in r.json()["error"]
    assert not state(client, pid)["novelty"]["can_search_again"]
    assert client.post(f"/api/projects/{pid}/novelty", json={"action": "proceed"}).status_code == 200     # continuing is always possible
    # with no search left, a brief that now describes another idea is not waved through on the old report: it waits, marked as not searched
    runner = client.app_ref.state.runner
    p = db.project(pid)
    assert p["status"] == "awaiting_approval"
    db.update_project(pid, status="briefing", brief=dict(p["brief"], title="Sharpness-Aware Minimisation on Label Noise", question="Another question"))
    runner._after_brief(pid)
    s = state(client, pid)
    assert s["status"] == "awaiting_novelty" and s["novelty"]["verdict"] == "unverified" and s["novelty"]["repeated"] == "no_searches_left"
    assert "has not been searched for this idea" in s["novelty"]["why_unverified"] and s["novelty"]["blocks"] and not s["novelty"]["closest"]
    assert client.post(f"/api/projects/{pid}/start", json={}).status_code == 409


def test_a_brief_the_literature_was_not_searched_for_is_searched_before_it_starts(client, searcher):
    """A search that broke down after the brief was rewritten leaves a report about another brief: starting searches first."""
    sign_in(client)
    pid = start(client)
    answer(client, pid, {"awaiting_approval"})
    db = client.app_ref.state.db
    p = db.project(pid)
    db.update_project(pid, status="failed", brief=dict(p["brief"], title="Sharpness-Aware Minimisation on Label Noise", question="Another question"))
    asked = len(searcher.queries)
    r = client.post(f"/api/projects/{pid}/start", json={})
    assert r.status_code == 200 and r.json()["status"] == "surveying"
    s = wait_for(client, pid, {"awaiting_approval", "awaiting_novelty"})
    assert s["status"] == "awaiting_approval" and s["novelty"]["rounds"] == 2 and len(searcher.queries) > asked and s["charged_credits"] == 0


def test_the_assistant_reads_the_prior_work_report_before_the_study_has_run(client, searcher):
    searcher.papers = PRIOR_WORK + [TWIN]
    sign_in(client)
    pid = start(client)
    answer(client, pid, {"awaiting_novelty"})
    seen = {}

    def chat(workspace, info, history, message):
        seen["report"] = (Path(workspace) / "literature" / "novelty_gate.md").read_text()
        seen["brief"] = (Path(workspace) / "BRIEF.md").exists()
        return "It compares momentum with gradient descent."
    client.app_ref.state.runner.backend.chat = chat
    assert client.post(f"/api/projects/{pid}/chat", json={"message": "What did the closest paper do?"}).status_code == 200
    assert seen["brief"] and TWIN["title"] in seen["report"] and "<https://arxiv.org/abs/2401.01234>" in seen["report"]
    assert "quoted from the abstract" in seen["report"] and "none of them was measured here" in seen["report"]


def test_a_search_interrupted_by_a_restart_runs_again(client, searcher):
    sign_in(client)
    pid = start(client)
    answer(client, pid, {"awaiting_approval"})
    runner, db = client.app_ref.state.runner, client.app_ref.state.db
    runner.wait_idle()
    db.update_project(pid, status="surveying", novelty=None)
    assert runner.resume_interrupted() == 0 and runner.wait_idle(60)
    s = state(client, pid)
    assert s["status"] == "awaiting_approval" and s["novelty"]["rounds"] == 1


def test_the_gate_can_be_switched_off(make_client, searcher):
    c = make_client(novelty_gate=False)
    sign_in(c)
    pid = start(c)
    s = answer(c, pid, {"awaiting_approval"})
    assert s["novelty"] is None and searcher.queries == []


def test_a_brief_changed_only_in_its_setup_is_not_searched_again(client, searcher):
    sign_in(client)
    pid = start(client)
    answer(client, pid, {"awaiting_approval"})
    asked = len(searcher.queries)
    assert client.post(f"/api/projects/{pid}/brief/revise", json={"note": "Use five seeds"}).status_code == 200
    client.app_ref.state.runner.wait_idle()
    s = wait_for(client, pid, {"awaiting_approval"})
    assert len(searcher.queries) == asked and s["novelty"]["rounds"] == 1


# =============================================================================== theory: the rule
def test_a_prediction_is_supported_contradicted_or_inconclusive():
    lower = gates.compare({0: 10.0, 1: 11.0, 2: 12.0}, {0: 20.0, 1: 22.5, 2: 21.0}, "lower")
    assert lower["outcome"] == "supported" and lower["p"] < 0.05 and lower["a"] == {"mean": 11.0, "std": 1.0, "n": 3, "seeds": [0, 1, 2]}
    assert gates.compare({0: 10.0, 1: 11.0, 2: 12.0}, {0: 20.0, 1: 22.5, 2: 21.0}, "higher")["outcome"] == "contradicted"
    noisy = gates.compare({0: 10.0, 1: 30.0, 2: 12.0}, {0: 20.0, 1: 11.0, 2: 24.0}, "lower")
    assert noisy["outcome"] == "inconclusive" and "within the noise" in noisy["note"]
    flat = gates.compare({0: 5.0, 1: 5.0, 2: 5.0}, {0: 9.0, 1: 9.0, 2: 9.0}, "lower")       # no variance: a t-test has nothing to divide by
    assert flat["outcome"] == "supported" and flat["p"] == 0 and flat["test"] == "no variation across seeds"
    assert gates.compare({0: 5.0}, {0: 9.0}, "lower")["outcome"] == "inconclusive"
    assert gates.compare({0: 5.0, 1: 6.0}, {0: 5.0, 1: 6.0}, "lower")["outcome"] == "inconclusive"
    assert gates.compare({}, {0: 9.0, 1: 8.0}, "lower")["outcome"] == "untestable"
    unpaired = gates.compare({0: 1.0, 1: 1.1, 2: 0.9}, {3: 5.0, 4: 5.2, 5: 4.9}, "lower")
    assert unpaired["outcome"] == "supported" and unpaired["test"] == "Welch t-test"


def test_an_account_with_a_number_that_was_not_measured_is_replaced():
    report = {"alpha": 0.05, "runs_used": 18, "verdict": "contradicted", "predictions": [
        {"id": "H1", "statement": "Momentum needs more steps than gradient descent at condition number 1000.", "outcome": "contradicted",
         "rows": [{"task": "cond1000", "system": "Momentum", "versus": "GD", "metric": "steps_to_tol", "expect": "higher", "outcome": "contradicted",
                   "a": {"mean": 300.0, "std": 39.0, "n": 3, "seeds": [0, 1, 2]}, "b": {"mean": 400.0, "std": 0.0, "n": 3, "seeds": [0, 1, 2]},
                   "diff": -100.0, "p": 0.0469, "note": ""}]}]}
    true = {"explanation": "H1 predicted more steps for Momentum, but it needed 300 against 400 for GD over 3 seeds (p = 0.047), the opposite of the prediction.",
            "alternatives": [{"direction": "Predict the opposite and test it at condition number 1000 with new seeds.", "why": "The 100-step gap points that way."}]}
    kept = gates.validate_explanation(true, report)
    assert kept["explanation_by"] == "model" and kept["alternatives_by"] == "model" and "300 against 400" in kept["explanation"]
    for invented in ("Momentum needed 300 steps, a 25% improvement over GD, so the prediction failed outright here.",
                     "Momentum reached 287.5 steps on average, far from what H1 predicted for this comparison."):
        out = gates.validate_explanation({"explanation": invented, "alternatives": [{"direction": "Rerun with 12 seeds to gain power."}]}, report)
        assert out["explanation_by"] == "platform" and out["alternatives_by"] == "platform"
        assert "Measured: Momentum 300 over 3 seeds, GD 400 over 3 seeds" in out["explanation"] and out["alternatives"] == gates.GENERIC_ALTERNATIVES
    assert gates.validate_explanation(None, report)["explanation_by"] == "platform"
    allowed, names = gates.report_numbers(report)
    assert gates.numbers_supported("H1 failed on cond1000: 300 vs 400, p = 0.05", allowed, names)
    for invented in ("Momentum was .97 accurate with p = .001", "an improvement of x47", "Momentum was 2.5x slower", "GD took twice as long",
                     "a ninety percent gap", "H3 failed", "it reached 300.5 steps", "version 1.2.3 of the runs",
                     "p = 4.69", "p = 4.7", "GD needed 30000 steps", "GD needed 40000 steps", "seventeen times faster than GD",
                     "almost eighteen-fold fewer steps", "an order of magnitude slower", "it lost in seven of ten tasks", "eleven seeds would help",
                     "hundreds of steps", "by a factor of four", "about a third fewer steps"):
        assert not gates.numbers_supported(invented, allowed, names), invented
    assert gates.numbers_supported("the three seeds agree: 300 against 400, a gap of 100", allowed, names)        # 3 is n, written as a word
    named = dict(true, explanation=true["explanation"] + " This matches what Sutskever reported for momentum.")
    assert gates.validate_explanation(named, report)["explanation_by"] == "platform"                              # a name the report does not have


# =============================================================================== theory: the study's path through the check
def run_to(client, pid, until, timeout=420):
    assert client.post(f"/api/projects/{pid}/start", json={}).status_code == 200
    return wait_for(client, pid, until, timeout=timeout)


def registry_mean(ws, system, task, metric, group="main"):
    rows = [json.loads(l) for l in (Path(ws) / "results" / "runs.jsonl").read_text().splitlines() if l.strip()]
    vals = [r["metrics"][metric] for r in rows if r.get("group") == group and r.get("name") == system and r.get("task") == task and r.get("status") == "ok"]
    return sum(vals) / len(vals), len(vals)


def paused_study(make_client, **settings):
    c = make_client(mock_theory="fail", **settings)
    sign_in(c)
    pid = start(c)
    answer(c, pid, {"awaiting_approval"})
    return c, pid, run_to(c, pid, {"awaiting_theory", "done", "failed"})


@needs_tex
def test_predictions_that_hold_let_the_study_run_through(client):
    sign_in(client)
    pid = start(client)
    answer(client, pid, {"awaiting_approval"})
    s = run_to(client, pid, {"done", "failed", "awaiting_theory"})
    assert s["status"] == "done", s.get("error")
    t = s["theory"]
    assert t["verdict"] == "holding" and not t["pause"] and t["cleared"] and t["rounds"] == 1 and t["source"] == "registered"
    assert t["registration"]["by_platform_snapshot"] and not t["registration"]["changed_since"] and not t["registration"]["after_main_runs"]
    assert {p["id"]: p["outcome"] for p in t["predictions"]}["H2"] == "supported"
    ws = Path(client.app_ref.state.db.project(pid)["workspace"])
    check = (ws / "results" / "THEORY_CHECK.md").read_text()
    assert "Round 1" in check and "holding" in check and (ws / "literature" / "novelty_gate.md").exists()
    assert any("Theory check" in e["message"] for e in s["events"])


def test_results_that_contradict_the_predictions_pause_the_run(make_client):
    c, pid, s = paused_study(make_client)
    assert s["status"] == "awaiting_theory", s.get("error")
    t = s["theory"]
    assert t["verdict"] == "contradicted" and t["pause"] and not t["cleared"] and t["can_revise"]
    db = c.app_ref.state.db
    ws = Path(db.project(pid)["workspace"])
    # every number shown is the registry's: recomputed here from results/runs.jsonl
    h2 = next(p for p in t["predictions"] if p["id"] == "H2")["rows"][0]
    assert (h2["system"], h2["versus"], h2["task"], h2["metric"], h2["outcome"]) == ("Adam", "GD", "cond1000", "steps_to_tol", "contradicted")
    for side, system in (("a", "Adam"), ("b", "GD")):
        mean, n = registry_mean(ws, system, "cond1000", "steps_to_tol")
        assert h2[side]["mean"] == pytest.approx(mean, rel=1e-5) and h2[side]["n"] == n == 3
    assert h2["diff"] == pytest.approx(h2["a"]["mean"] - h2["b"]["mean"], rel=1e-4) and h2["p"] < 0.05
    assert t["reexecuted"]["runs"] >= 1 and t["reexecuted"]["ok"]                    # confirmed by running logged runs again
    assert t["explanation_by"] == "platform" and "Adam" in t["explanation"] and t["alternatives"]
    # the run stopped before anything was built on the predictions; only compute was charged, not the agent fee
    st = json.loads((ws / "state.json").read_text())["phases"]
    assert st["experiments"]["status"] == "done" and st["ablations"]["status"] == "pending" and not (ws / "paper" / "main.pdf").exists()
    from rhweb import billing
    assert 0 < s["charged_credits"] < billing.AGENT_FEE["quick"] and not s.get("checks")
    assert "contradicted" in (ws / "results" / "THEORY_CHECK.md").read_text()
    # the answer is validated, and a second answer finds the study no longer waiting
    assert c.post(f"/api/projects/{pid}/theory", json={"action": "revise", "direction": "too short"}).status_code == 400
    assert c.post(f"/api/projects/{pid}/theory", json={"action": "restart"}).status_code == 400
    assert c.post(f"/api/projects/{pid}/theory", json={"action": "revise", "direction": ["a"] * 30}).status_code == 400   # text, or nothing
    assert c.post(f"/api/projects/{pid}/start", json={}).status_code == 409
    other = make_client(login="someone-else")
    sign_in(other)
    assert other.post(f"/api/projects/{pid}/theory", json={"action": "abort"}).status_code == 404
    assert c.post(f"/api/projects/{pid}/theory", json={"action": "abort"}).json()["status"] == "cancelled"
    assert c.post(f"/api/projects/{pid}/theory", json={"action": "continue"}).status_code == 409
    after = state(c, pid)
    assert after["status"] == "cancelled" and "theory check" in after["error"] and after["charged_credits"] == s["charged_credits"]
    assert "Decision of the owner (tester" in (ws / "results" / "THEORY_CHECK.md").read_text()
    # stopped, then started again: the same registered predictions are checked, and the run pauses again (no way round the check)
    again = run_to(c, pid, {"awaiting_theory", "done", "failed"})
    assert again["status"] == "awaiting_theory" and again["theory"]["rounds"] == 2 and not again["theory"]["post_hoc"]
    assert again["theory"]["registration"]["by_platform_snapshot"] and again["theory"]["verdict"] == "contradicted"


@needs_tex
def test_a_direction_revises_the_study_and_the_check_runs_again(make_client):
    c, pid, s = paused_study(make_client)
    assert s["status"] == "awaiting_theory", s.get("error")
    direction = "Predict the opposite: Adam and momentum need fewer steps than gradient descent at condition number 1000."
    assert c.post(f"/api/projects/{pid}/theory", json={"action": "revise", "direction": direction}).status_code == 200
    s = wait_for(c, pid, {"awaiting_theory", "done", "failed"}, timeout=420)
    # the demo backend cannot act on a direction: the same predictions fail again, and the second round says they were written after the results
    assert s["status"] == "awaiting_theory" and s["theory"]["rounds"] == 2 and s["theory"]["post_hoc"] and s["theory"]["revisions"] == 1
    assert s["theory"]["history"][0]["action"] == "revise" and s["theory"]["history"][0]["direction"] == direction
    ws = Path(c.app_ref.state.db.project(pid)["workspace"])
    assert direction in (ws / "proposal.md").read_text()
    # now the predictions are registered the way the runs go: the check passes and the study finishes
    c.app_ref.state.runner.backend.theory = "auto"
    assert c.post(f"/api/projects/{pid}/theory", json={"action": "revise", "direction": direction}).status_code == 200
    s = wait_for(c, pid, {"awaiting_theory", "done", "failed"}, timeout=420)
    assert s["status"] == "done", s.get("error")
    assert s["theory"]["verdict"] == "holding" and s["theory"]["rounds"] == 3 and s["theory"]["post_hoc"] and s["checks"]["passed"]
    check = (ws / "results" / "THEORY_CHECK.md").read_text()
    assert check.count("Decision of the owner") == 2 and "> " + direction in check and "written after the results of the earlier rounds" in check
    rows = [json.loads(l) for l in (ws / "results" / "runs.jsonl").read_text().splitlines() if l.strip()]
    assert sum(1 for r in rows if r.get("group") == "main") == 18              # the earlier runs are all still there


@needs_tex
def test_continuing_finishes_the_study_as_the_result_it_is(make_client):
    c, pid, s = paused_study(make_client)
    assert s["status"] == "awaiting_theory", s.get("error")
    paused_charge = s["charged_credits"]
    assert c.post(f"/api/projects/{pid}/theory", json={"action": "continue", "direction": "ignored"}).json()["status"] == "queued"
    s = wait_for(c, pid, {"awaiting_theory", "done", "failed"}, timeout=420)
    assert s["status"] == "done", s.get("error")
    t = s["theory"]
    assert t["cleared"] and t["action"] == "continue" and t["verdict"] == "contradicted" and t["rounds"] == 1 and not t["direction"]
    assert s["charged_credits"] > paused_charge and s["checks"]["passed"]
    assert c.app_ref.state.db.project(pid)["theory"].get("pending") is None


def test_the_number_of_directions_is_limited_and_carrying_on_needs_credits(make_client):
    c, pid, s = paused_study(make_client)
    assert s["status"] == "awaiting_theory", s.get("error")
    db, ledger = c.app_ref.state.db, c.app_ref.state.ledger
    p = db.project(pid)
    theory = p["theory"]
    spent = dict(theory, rounds=[dict(theory["rounds"][0], action="revise")] * gates.THEORY_MAX_REVISIONS + theory["rounds"])
    db.update_project(pid, theory=spent)
    r = c.post(f"/api/projects/{pid}/theory", json={"action": "revise", "direction": "Narrow the claim to the well-conditioned task only."})
    assert r.status_code == 409 and "directions" in r.json()["error"] and not state(c, pid)["theory"]["can_revise"]
    db.update_project(pid, theory=theory)
    ledger.add(p["user_id"], -ledger.balance(p["user_id"]), "charge", pid, "test: empty the account")
    r = c.post(f"/api/projects/{pid}/theory", json={"action": "continue"})
    assert r.status_code == 402 and "credits" in r.json()["error"]
    s = state(c, pid)
    assert s["status"] == "awaiting_theory" and s["theory"]["action"] is None       # nothing changed
    assert c.post(f"/api/projects/{pid}/theory", json={"action": "abort"}).status_code == 200      # stopping costs nothing


def test_a_prediction_rewritten_after_the_runs_does_not_pass_the_check(make_client):
    """The author registers predictions the runs contradict, then rewrites research.yaml to the ones the runs support.
    The platform evaluates its own copy from before the runs, and says the file has changed."""
    import yaml

    class Rewriter(MockBackend):
        def _to_experiments(self, ctx, step, finished, predictions):
            super()._to_experiments(ctx, step, finished, predictions)
            f = ctx.workspace / "research.yaml"
            ry = yaml.safe_load(f.read_text())
            for h in ry["hypotheses"]:
                h["test"]["expect"] = "lower"
            f.write_text(yaml.safe_dump(ry, sort_keys=False))

    c = make_client()
    c.app_ref.state.runner.backend = Rewriter(theory="fail")
    sign_in(c)
    pid = start(c)
    answer(c, pid, {"awaiting_approval"})
    s = run_to(c, pid, {"awaiting_theory", "done", "failed"})
    assert s["status"] == "awaiting_theory", s.get("error")
    t = s["theory"]
    assert t["verdict"] == "contradicted" and t["registration"]["changed_since"] and t["registration"]["by_platform_snapshot"]
    assert all(r["expect"] == "higher" for p in t["predictions"] for r in p["rows"])


def test_predictions_that_appear_only_after_the_runs_are_not_treated_as_registered(make_client):
    """The platform's copy from before the runs held no checkable prediction; research.yaml has some now."""
    c, pid, s = paused_study(make_client)
    assert s["status"] == "awaiting_theory", s.get("error")
    ws = Path(c.app_ref.state.db.project(pid)["workspace"])
    empty = {"at": "2026-10-07T00:00:00Z", "hypotheses": [], "main_runs_at_registration": 0}
    out = gates.theory_check(ws, empty)
    assert out["source"] == "default" and out["registration"] == {"registered_at": empty["at"], "by_platform_snapshot": True, "changed_since": True, "after_main_runs": False}
    assert all(p["id"].startswith("D") for p in out["predictions"])            # H1 and H2 from the file were not evaluated
    none = gates.theory_check(ws, None)
    assert not none["registration"]["by_platform_snapshot"] and {p["id"] for p in none["predictions"]} == {"H1", "H2"}
    assert "no copy of the predictions from before the runs" in gates.theory_md({"rounds": [none]})


def test_only_runs_the_harness_executed_count(make_client):
    """A row typed by hand and a row whose numbers were edited after the run are left out of the check."""
    c, pid, s = paused_study(make_client)
    assert s["status"] == "awaiting_theory", s.get("error")
    db = c.app_ref.state.db
    ws = Path(db.project(pid)["workspace"])
    runs = ws / "results" / "runs.jsonl"
    rows = [json.loads(l) for l in runs.read_text().splitlines() if l.strip()]
    before = gates.theory_check(ws, db.project(pid)["theory"]["registered"])
    assert before["verdict"] == "contradicted" and not before["excluded"]
    # the three Adam rows on the hard task are edited to say Adam needed 999 steps; three typed rows say the same
    typed = []
    for r in rows:
        if r.get("group") == "main" and r.get("name") == "Adam" and r.get("task") == "cond1000":
            r["metrics"]["steps_to_tol"] = 999.0
            typed.append({**r, "run_id": r["run_id"] + "-typed", "seed": r["seed"] + 10, "provenance": {"hand_logged": True}})
    runs.write_text("".join(json.dumps(r) + "\n" for r in rows + typed))
    after = gates.theory_check(ws, db.project(pid)["theory"]["registered"])
    h2 = next(p for p in after["predictions"] if p["id"] == "H2")
    assert h2["outcome"] == "untestable" and h2["rows"][0]["a"]["n"] == 0            # no trusted Adam run is left, so nothing is claimed
    reasons = " ".join(e["why"] for e in after["excluded"])
    assert len(after["excluded"]) == 6 and "logged by hand" in reasons and after["runs_used"] == before["runs_used"] - 3


def test_with_no_checkable_prediction_the_method_meets_its_best_baseline(make_client):
    import yaml
    c, pid, s = paused_study(make_client)
    assert s["status"] == "awaiting_theory", s.get("error")
    ws = Path(c.app_ref.state.db.project(pid)["workspace"])
    f = ws / "research.yaml"
    ry = yaml.safe_load(f.read_text())
    ry["hypotheses"] = [{"id": "H1", "statement": "Momentum is the best optimiser.", "test": "group main, metric steps_to_tol"}]
    f.write_text(yaml.safe_dump(ry, sort_keys=False))
    out = gates.theory_check(ws)
    assert out["source"] == "default" and out["predictions"][0]["outcome"] == "untestable" and out["predictions"][0]["test"] is None
    by_task = {p["rows"][0]["task"]: p["rows"][0] for p in out["predictions"][1:]}
    assert by_task["cond1000"]["versus"] == "Adam" and by_task["cond10"]["versus"] == "GD"       # the best baseline on each task
    assert by_task["cond10"]["outcome"] == "contradicted" and out["verdict"] == "contradicted"   # momentum is slower than GD there
    f.write_text("hypotheses: [unreadable")
    assert gates.theory_check(ws)["verdict"] == "not_tested" and not gates.theory_check(ws)["pause"]


def test_a_models_account_is_shown_only_when_its_numbers_are_the_tables(make_client):
    class Talker(MockBackend):
        text = "The runs show a 73% slowdown, which settles the question against the prediction for good."

        def explain_theory(self, report, brief):
            return {"explanation": Talker.text, "alternatives": [{"direction": "Narrow the claim to the task where the sign is right.", "why": ""}]}

    c = make_client()
    c.app_ref.state.runner.backend = Talker(theory="fail")
    sign_in(c)
    pid = start(c)
    answer(c, pid, {"awaiting_approval"})
    t = run_to(c, pid, {"awaiting_theory", "done", "failed"})["theory"]
    assert t["explanation_by"] == "platform" and "73" not in t["explanation"] and t["alternatives_by"] == "model"


@needs_tex
def test_the_theory_check_can_be_switched_off(make_client):
    c = make_client(mock_theory="fail", theory_gate=False)
    sign_in(c)
    pid = start(c)
    answer(c, pid, {"awaiting_approval"})
    s = run_to(c, pid, {"awaiting_theory", "done", "failed"})
    assert s["status"] == "done" and s["theory"] is None


# =============================================================================== the page
def test_the_study_page_knows_both_gates(client):
    js = client.get("/static/project.js").text
    for needle in ("'/novelty'", "'/theory'", "awaiting_novelty", "awaiting_theory", "surveying", "noveltyCard", "theoryCard"):
        assert needle in js, needle
    assert "innerHTML" not in js                    # everything from the server goes in as text nodes
    sign_in(client)
    pid = start(client)
    answer(client, pid, {"awaiting_approval"})
    assert client.get(f"/p/{pid}").status_code == 200
