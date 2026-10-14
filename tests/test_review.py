"""The review engine: the decision rule on every branch, normalisation of messy model output, a
round with a failing reviewer, the revision round, the read-only review copy, and which reviewers a
host can seat. No model is called: CLI reviewers run against stand-in binaries, the API reviewer
against a stand-in transport."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from rhweb import review as rv
from rhweb.agent import reviewers as R
from rhweb.agent.backends import signal_guard
from rhweb.review import CRITERIA, MalformedReview, ReviewError

ENV_NAMES = ("RH_ACCEPT_THRESHOLD", "RH_REVISE_FLOOR", "RH_CRITERION_FLOOR", "RH_SOUNDNESS_FLOOR", "RH_MIN_REVIEWS",
             "RH_ACCEPT_RULE", "RH_REDECIDE", "RH_REVIEW_PANEL", "RH_REVIEW_CHAIR", "RH_MOCK_REVIEW", "RH_REVIEW_TIMEOUT", "RH_MAX_ROUNDS", "RH_MAX_REVIEWS",
             "RH_CODEX_EFFORT", "RH_CODEX_BIN")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ENV_NAMES:
        monkeypatch.delenv(k, raising=False)


REPRODUCED = {"status": "pass", "runs_rerun": 4, "compared": 9, "mismatches": [], "notes": "Reran the four main runs."}


def raw_review(overall=7.5, scores=None, rec="accept", number_check=None, reproduction=None, **extra) -> dict:
    s = {c: 7 for c in CRITERIA}
    s.update(scores or {})
    return {"scores": s, "overall": overall, "confidence": 4, "recommendation": rec, "summary": "A summary.",
            "strengths": ["s"], "weaknesses": ["w"], "questions": [], "required_changes": [],
            "number_check": number_check or {"status": "pass", "checked": 12, "mismatches": []},
            "reproduction": dict(reproduction or REPRODUCED), **extra}


def review(overall=7.5, scores=None, family="anthropic", slot=None, number_check=None, round=1, reproduction=None, runs_code=True) -> dict:
    who = {"family": family, "model": "m"}          # the backend; the record keeps only the seat (double blind)
    raw = raw_review(overall, scores, number_check=number_check, reproduction=reproduction)
    raw["_backend"] = {"runs_code": runs_code}      # what the backend that ran says about itself (set after parsing)
    out = rv.normalize_review(raw, who, round)
    if slot:
        out["reviewer"] = rv.reviewer_identity(None, slot=slot)      # a round stamps the seat on the review it stores
        out["slot"] = slot
    return out


FAIL = {"status": "fail", "checked": 9, "mismatches": [{"claim": "accuracy of 91.2%", "paper_value": "91.2", "log_value": "88.7",
                                                        "where": "abstract; results/tables/main.md"}]}


# ============================================================================= the decision rule
def test_accept_needs_every_condition_and_says_why():
    d = rv.decide([review(7.5), review(7.0, family="openai"), review(7.5)], final_round=False, integrity_ok=True)
    assert d["decision"] == d["rule_decision"] == "accept" and d["final"] is True
    assert d["mean_overall"] == 7.33 and d["criterion_means"] == {c: 7.0 for c in CRITERIA}
    assert d["thresholds"] == {"accept": 7.0, "revise_floor": 5.0, "criterion_floor": 5.0, "soundness_floor": 6.0, "min_reviews": 2}
    assert d["round"] == 1 and d["chair_recommendation"] is None and d["n_reviews"] == 3
    assert any("meets the acceptance threshold" in r for r in d["reasons"])


def test_mean_overall_below_the_threshold_is_revise_then_reject_in_the_final_round():
    reviews = [review(7.0), review(7.0), review(6.9)]
    d = rv.decide(reviews, final_round=False, integrity_ok=True)
    assert d["mean_overall"] == 6.97 and d["decision"] == "revise" and d["final"] is False
    assert any("below the acceptance threshold 7" in r for r in d["reasons"])
    assert any("revise floor" in r for r in d["reasons"])
    final = rv.decide(reviews, final_round=True, integrity_ok=True)
    assert final["decision"] == "reject" and final["final"] is True and final["final_round"] is True
    assert any("final round" in r for r in final["reasons"])


def test_the_threshold_itself_accepts_and_float_noise_does_not_decide():
    assert rv.decide([review(7.0), review(7.0)], final_round=True, integrity_ok=True)["decision"] == "accept"
    d = rv.decide([review(6.9), review(7.0), review(7.1)], final_round=True, integrity_ok=True)     # 6.9 + 7.0 + 7.1 in floats
    assert d["mean_overall"] == 7.0 and d["decision"] == "accept"


def test_below_the_revise_floor_is_rejected_in_the_first_round_but_round_one_is_never_the_end():
    low = [review(4.5, {c: 4 for c in CRITERIA}), review(5.0)]
    d = rv.decide(low, final_round=False, integrity_ok=True)
    assert d["mean_overall"] == 4.75 and d["decision"] == "reject"
    assert d["final"] is False                      # the paper waits for a person's direction, or a withdrawal
    assert any("below the revise floor" in r and "revised once" in r for r in d["reasons"])
    assert rv.decide(low, final_round=True, integrity_ok=True)["final"] is True
    assert rv.decide([review(8.0), review(8.0)], final_round=False, integrity_ok=True)["final"] is True      # an accept ends it
    at_floor = rv.decide([review(5.0), review(5.0)], final_round=False, integrity_ok=True)
    assert at_floor["decision"] == "revise"


def test_a_criterion_below_its_floor_blocks_acceptance_whatever_the_overall_score():
    reviews = [review(8.0, {"novelty": 4}), review(8.0, {"novelty": 5}), review(8.0, {"novelty": 5})]
    d = rv.decide(reviews, final_round=False, integrity_ok=True)
    assert d["criterion_means"]["novelty"] == 4.67 and d["decision"] == "revise"
    assert any(r.startswith("novelty: panel mean 4.67 is below its floor 5") for r in d["reasons"])
    assert rv.decide(reviews, final_round=True, integrity_ok=True)["decision"] == "reject"


def test_soundness_has_its_own_higher_floor():
    reviews = [review(8.0, {"soundness": 5}), review(8.0, {"soundness": 6})]        # 5.5: above the criterion floor, below soundness's
    d = rv.decide(reviews, final_round=False, integrity_ok=True)
    assert d["decision"] == "revise" and any(r.startswith("soundness: panel mean 5.50 is below its floor 6") for r in d["reasons"])
    ok = rv.decide([review(8.0, {"soundness": 6}), review(8.0, {"soundness": 6})], final_round=False, integrity_ok=True)
    assert ok["decision"] == "accept"
    other = rv.decide([review(8.0, {"clarity": 5}), review(8.0, {"clarity": 6})], final_round=False, integrity_ok=True)
    assert other["decision"] == "accept"                                              # 5.5 is enough for any other criterion


def test_one_failed_number_check_blocks_acceptance_and_is_named():
    reviews = [review(9.0, slot=1), review(9.0, family="openai", slot=2, number_check=FAIL), review(9.0, slot=3)]
    d = rv.decide(reviews, final_round=False, integrity_ok=True)
    assert d["decision"] == "revise" and d["number_check_failed"] == ["Reviewer 2"]     # named by its seat, never by who sits in it
    assert any("number check failed" in r and "Reviewer 2" in r for r in d["reasons"])
    assert not any("OpenAI" in r or "anthropic" in r.lower() for r in d["reasons"])
    assert rv.decide(reviews, final_round=True, integrity_ok=True)["decision"] == "reject"


def test_a_review_that_checked_no_number_blocks_acceptance_when_the_paper_reports_numbers():
    none_checked = {"status": "pass", "checked": 0, "mismatches": []}
    reviews = [review(9.0, slot=1), review(9.0, slot=2, number_check=none_checked)]
    d = rv.decide(reviews, final_round=False, integrity_ok=True, traced=14)
    assert d["decision"] == "revise" and d["number_check_not_done"] == ["Reviewer 2"] and d["traced"] == 14
    assert any("number check not done" in r and "Reviewer 2" in r and "14" in r and "Reviewer 1" not in r for r in d["reasons"])
    assert rv.decide(reviews, final_round=True, integrity_ok=True, traced=14)["decision"] == "reject"
    # a paper that reports no numbers is exempt: there was nothing to compare
    exempt = rv.decide(reviews, final_round=True, integrity_ok=True, traced=0)
    assert exempt["decision"] == "accept" and exempt["number_check_not_done"] == []
    assert rv.decide(reviews, final_round=True, integrity_ok=True)["decision"] == "accept"
    # a failed check is named once, as a failure, not also as "not done"
    both = rv.decide([review(9.0, slot=1, number_check=FAIL), review(9.0, slot=2)], final_round=False, integrity_ok=True, traced=3)
    assert both["number_check_failed"] == ["Reviewer 1"] and both["number_check_not_done"] == []
    assert rv.integrity_traced({"ok": True, "traced": 14}) == 14 and rv.integrity_traced({"ok": True}) == 0
    assert rv.integrity_traced(True) == 0 and rv.integrity_traced({"traced": "many"}) == 0 and rv.integrity_traced(None) == 0


def test_a_failed_platform_integrity_check_blocks_acceptance_and_is_named():
    reviews = [review(9.0), review(9.0)]
    d = rv.decide(reviews, final_round=False, integrity_ok=False)
    assert d["decision"] == "revise" and d["integrity_ok"] is False
    assert any("integrity check failed" in r for r in d["reasons"])
    assert rv.decide(reviews, final_round=True, integrity_ok=False)["decision"] == "reject"


def test_too_few_reviews_cannot_accept_and_none_is_no_decision():
    d = rv.decide([review(9.0)], final_round=False, integrity_ok=True)
    assert d["decision"] == "revise" and any("too few reviews" in r for r in d["reasons"])
    assert rv.decide([review(9.0)], final_round=True, integrity_ok=True)["decision"] == "reject"
    assert rv.decide([review(9.0)], final_round=True, integrity_ok=True, settings={"min_reviews": 1})["decision"] == "accept"
    with pytest.raises(ReviewError):
        rv.decide([], final_round=False, integrity_ok=True)


def test_the_chair_can_make_the_outcome_stricter():
    ok = [review(8.0), review(8.0)]
    d = rv.decide(ok, final_round=False, integrity_ok=True, chair_recommendation="revise")
    assert (d["rule_decision"], d["chair_recommendation"], d["decision"], d["final"]) == ("accept", "revise", "revise", False)
    assert any("stricter than the rule" in r for r in d["reasons"])
    assert rv.decide(ok, final_round=False, integrity_ok=True, chair_recommendation="reject")["decision"] == "reject"
    mid = [review(6.0), review(6.0)]
    assert rv.decide(mid, final_round=False, integrity_ok=True, chair_recommendation="reject")["decision"] == "reject"
    # a final round has no revise: a chair that will not accept there rejects
    final = rv.decide(ok, final_round=True, integrity_ok=True, chair_recommendation="revise")
    assert final["decision"] == "reject" and final["rule_decision"] == "accept"


def test_the_chair_can_never_make_the_outcome_more_lenient():
    mid = [review(6.0), review(6.0)]
    d = rv.decide(mid, final_round=False, integrity_ok=True, chair_recommendation="accept")
    assert (d["rule_decision"], d["decision"]) == ("revise", "revise")
    assert any("cannot be more lenient" in r for r in d["reasons"])
    low = [review(3.0), review(3.0)]
    assert rv.decide(low, final_round=False, integrity_ok=True, chair_recommendation="accept")["decision"] == "reject"
    assert rv.decide(low, final_round=False, integrity_ok=True, chair_recommendation="revise")["decision"] == "reject"
    assert rv.decide(mid, final_round=True, integrity_ok=True, chair_recommendation="accept")["decision"] == "reject"
    bad = rv.decide([review(9.0), review(9.0, number_check=FAIL)], final_round=True, integrity_ok=True, chair_recommendation="accept")
    assert bad["decision"] == "reject"


def test_combine_is_the_stricter_of_rule_and_chair():
    table = {("accept", "accept"): "accept", ("accept", "revise"): "revise", ("accept", "reject"): "reject",
             ("revise", "accept"): "revise", ("revise", "revise"): "revise", ("revise", "reject"): "reject",
             ("reject", "accept"): "reject", ("reject", "revise"): "reject", ("reject", "reject"): "reject"}
    for (rule, chair), want in table.items():
        assert rv.combine(rule, chair) == want
        assert rv.combine(rule, chair, final_round=True) == ("reject" if want == "revise" else want)
    for nothing in (None, "", "maybe", 7):
        assert rv.combine("accept", nothing) == "accept"          # no usable recommendation: the rule stands
    with pytest.raises(ReviewError):
        rv.combine("maybe", "accept")


def test_a_lowered_bar_takes_the_revise_floor_down_with_it(monkeypatch):
    st = rv.review_settings(env={"RH_ACCEPT_THRESHOLD": "4.5"})
    assert st.thresholds() == {"accept": 4.5, "revise_floor": 4.5, "criterion_floor": 5.0, "soundness_floor": 6.0, "min_reviews": 2}
    assert rv.review_settings({"accept_threshold": 4.5, "revise_floor": 4.0}).revise_floor == 4.0      # a lower floor is kept
    assert rv.review_settings(env={"RH_ACCEPT_THRESHOLD": "8"}).revise_floor == 5.0                     # a higher bar leaves it
    assert "overall is at least 4.5 and 'reject' below that" in rv.rule_text(st)
    monkeypatch.setenv("RH_ACCEPT_THRESHOLD", "4.5")
    passing = [review(4.5), review(4.5)]                               # 4.5 overall; every criterion 7
    d = rv.decide(passing, final_round=True, integrity_ok=True)
    assert d["decision"] == "accept" and any("meets the acceptance threshold 4.5" in r for r in d["reasons"])
    assert rv.decide([review(4.5), review(4.4)], final_round=True, integrity_ok=True)["decision"] == "reject"
    # only the overall bar moved: a criterion under its floor, a failed number check and the chair still block
    low = [review(5.0, {"novelty": 4}), review(5.0, {"novelty": 4})]
    d = rv.decide(low, final_round=False, integrity_ok=True)
    assert d["decision"] == "revise" and any("novelty: panel mean 4.00 is below its floor 5" in r for r in d["reasons"])
    assert not any("acceptance threshold" in r for r in d["reasons"])
    assert rv.decide([review(4.6, {"novelty": 4}), review(4.4, {"novelty": 4})], final_round=False, integrity_ok=True)["decision"] == "revise"
    assert rv.decide([review(4.4, {"novelty": 4})] * 2, final_round=False, integrity_ok=True)["decision"] == "reject"
    assert rv.decide([review(6.0), review(6.0, number_check=FAIL)], final_round=True, integrity_ok=True)["decision"] == "reject"
    assert rv.decide(passing, final_round=True, integrity_ok=True, chair_recommendation="reject")["decision"] == "reject"
    assert rv.decide(passing, final_round=True, integrity_ok=False)["decision"] == "reject"


def test_the_web_settings_carry_the_same_revise_floor(tmp_path):
    from rhweb.config import load_settings
    base = {"RH_DATA_DIR": str(tmp_path / "data"), "RH_AGENT": "mock", "RH_DEV_CODE": "test-code-1234"}
    low = load_settings({**base, "RH_ACCEPT_THRESHOLD": "4.5"})
    assert (low.accept_threshold, low.revise_floor) == (4.5, 4.5) and rv.review_settings(low).revise_floor == 4.5
    assert load_settings({**base, "RH_ACCEPT_THRESHOLD": "4.5", "RH_REVISE_FLOOR": "4"}).revise_floor == 4.0
    usual = load_settings(base)
    assert (usual.accept_threshold, usual.revise_floor) == (7.0, 5.0)


def test_thresholds_come_from_the_environment_and_explicit_values_win(monkeypatch):
    monkeypatch.setenv("RH_ACCEPT_THRESHOLD", "8")
    monkeypatch.setenv("RH_REVISE_FLOOR", "6.5")
    monkeypatch.setenv("RH_CRITERION_FLOOR", "6")
    monkeypatch.setenv("RH_SOUNDNESS_FLOOR", "7.5")
    monkeypatch.setenv("RH_MIN_REVIEWS", "3")
    st = rv.review_settings()
    assert st.thresholds() == {"accept": 8.0, "revise_floor": 6.5, "criterion_floor": 6.0, "soundness_floor": 7.5, "min_reviews": 3}
    three = [review(7.5), review(7.5), review(7.5)]
    assert rv.decide(three, final_round=False, integrity_ok=True)["decision"] == "revise"         # 7.5 < 8
    assert rv.decide([review(6.0)] * 3, final_round=False, integrity_ok=True)["decision"] == "reject"   # 6.0 < 6.5
    assert rv.review_settings({"accept_threshold": 7.25}).accept_threshold == 7.25
    assert rv.review_settings(types.SimpleNamespace(min_reviews=2, agent_backend="mock")).min_reviews == 2
    assert rv.review_settings(env={}).thresholds()["accept"] == 7.0
    monkeypatch.setenv("RH_ACCEPT_THRESHOLD", "high")
    with pytest.raises(ReviewError, match="RH_ACCEPT_THRESHOLD"):
        rv.review_settings()
    with pytest.raises(ReviewError):
        rv.review_settings(env={"RH_MIN_REVIEWS": "0"})


# ============================================================================= parsing and normalising
def test_the_json_object_is_found_inside_a_fence_prose_and_stray_braces():
    body = json.dumps(raw_review())
    assert rv.parse_json_reply(body)["overall"] == 7.5
    assert rv.parse_json_reply(f"Here is my review.\n```json\n{body}\n```\nThank you.")["overall"] == 7.5
    assert rv.parse_json_reply("The loss is f(w) = {x} and the set {a, b}.\n" + body + "\nEnd {of} review.")["overall"] == 7.5
    assert rv.parse_json_reply(json.dumps({"review": raw_review(6.0)}))["overall"] == 6.0
    draft, final = json.dumps(raw_review(3.0)), json.dumps(raw_review(6.5))
    assert rv.parse_json_reply(f"Draft: {draft}\nOn reflection: {final}")["overall"] == 6.5
    assert rv.parse_json_reply('{"recommendation": "reject", "meta_review": "x"}', require=("recommendation",))["meta_review"] == "x"
    for junk in ("", "   ", "no json here", "{broken", None, 7):
        with pytest.raises(MalformedReview):
            rv.parse_json_reply(junk)


def test_scores_are_clamped_and_messy_values_are_read():
    who = {"family": "openai", "model": "gpt", "label": "OpenAI"}
    raw = raw_review(overall="11", rec="Weak Accept", scores={"novelty": 0, "contribution": 14, "soundness": "7/10", "significance": 6.6,
                                                              "baselines": "8", "clarity": 7.4})
    raw["confidence"] = 9
    raw["strengths"] = "one string, not a list"
    raw["weaknesses"] = ["", "  real  ", 3]
    out = rv.normalize_review(raw, who, 2)
    assert out["scores"] == {"novelty": 1, "contribution": 10, "soundness": 7, "significance": 7, "baselines": 8, "clarity": 7}
    assert out["overall"] == 10.0 and out["confidence"] == 5 and out["recommendation"] == "accept" and out["round"] == 2
    assert out["strengths"] == ["one string, not a list"] and out["weaknesses"] == ["real", "3"]
    assert list(out)[:14] == ["reviewer", "round", "scores", "overall", "confidence", "recommendation", "summary", "strengths",
                              "weaknesses", "questions", "required_changes", "number_check", "reproduction", "created"]
    assert out["created"].endswith("Z")
    assert out["reviewer"] == {"label": "Reviewer"}          # double blind: the record never says who (family, model) sat there

    low = rv.normalize_review(raw_review(overall=-3, rec="major revision"), who, 1)
    assert low["overall"] == 1.0 and low["recommendation"] == "revise"
    derived = raw_review(scores={"novelty": 4, "clarity": 8})
    del derived["overall"], derived["confidence"]
    d = rv.normalize_review(derived, who, 1)
    assert d["overall"] == 6.7 and d["confidence"] == 3                 # mean of its own scores; default confidence
    alias = raw_review()
    alias["scores"]["Actual Contribution"] = alias["scores"].pop("contribution")
    assert rv.normalize_review(alias, who, 1)["scores"]["contribution"] == 7


@pytest.mark.parametrize("breaker", [
    lambda r: r["scores"].pop("baselines"),
    lambda r: r.update(scores="high"),
    lambda r: r["scores"].update(soundness="good"),
    lambda r: r["scores"].update(soundness=True),
    lambda r: r["scores"].update(soundness=float("nan")),
    lambda r: r.update(overall="about seven"),
    lambda r: r.update(recommendation="maybe"),
    lambda r: r.pop("recommendation"),
    lambda r: r.update(summary="  "),
    lambda r: r.pop("number_check"),
    lambda r: r.update(number_check={"status": "unknown"}),
])
def test_malformed_reviews_are_refused(breaker):
    raw = raw_review()
    breaker(raw)
    with pytest.raises(MalformedReview):
        rv.normalize_review(raw, {"family": "anthropic", "model": "opus", "label": "x"}, 1)
    with pytest.raises(MalformedReview):
        rv.normalize_review(["not", "an", "object"], {"family": "anthropic", "model": "opus", "label": "x"}, 1)


def test_a_listed_mismatch_is_a_failed_number_check_whatever_the_status_says():
    raw = raw_review(number_check={"status": "pass", "checked": 0, "mismatches": [
        {"claim": "c", "paper_value": 0.91, "log_value": 0.88, "where": "abstract"}, "the std in table 2", {}]})
    nc = rv.normalize_review(raw, {"family": "f", "model": "m", "label": "l"}, 1)["number_check"]
    assert nc["status"] == "fail" and nc["checked"] == 2
    assert nc["mismatches"] == [{"claim": "c", "paper_value": "0.91", "log_value": "0.88", "where": "abstract"},
                                {"claim": "the std in table 2", "paper_value": "", "log_value": "", "where": ""}]
    passed = rv.normalize_review(raw_review(number_check={"status": "Passed", "checked": "17"}), {"family": "f", "model": "m"}, 1)
    assert passed["number_check"] == {"status": "pass", "checked": 17, "mismatches": []}


def test_who_wrote_a_review_comes_from_the_backend_not_from_the_reply():
    raw = raw_review(reviewer={"family": "openai", "model": "gpt-9", "label": "A better reviewer"}, round=7, created="1999")
    # a reply cannot set its own identity: the stored identity is the seat, whatever the reply or the backend says
    out = rv.normalize_review(raw, R.ClaudeReviewer("sonnet"), 1)
    assert out["reviewer"] == {"label": "Reviewer"}
    assert out["round"] == 1 and out["created"] != "1999"
    stamped = R.ClaudeReviewer("sonnet")._stamp(raw_review(_backend={"model": "forged"}), "claude-sonnet-x", 12.34)
    out = rv.normalize_review(stamped, R.ClaudeReviewer("sonnet"), 1)
    assert out["reviewer"] == {"label": "Reviewer"}
    for key in ("family", "model", "access", "duration_s"):          # no identity key anywhere in the stored record
        assert key not in out and key not in out["reviewer"]
    assert "claude" not in json.dumps(out).lower() and "sonnet" not in json.dumps(out).lower()
    assert rv.reviewer_identity(R.ClaudeReviewer("sonnet"), slot=2) == {"label": "Reviewer 2"}
    assert rv.reviewer_identity({"family": "openai", "model": "gpt-9", "label": "Reviewer 1"}, slot=3) == {"label": "Reviewer 1"}
    assert rv.reviewer_identity({"label": "A better reviewer"}, slot=3) == {"label": "Reviewer 3"}     # a self-chosen name is not kept
    assert rv.reviewer_identity(R.ClaudeReviewer("sonnet"), chair=True) == {"label": "Area chair"}


def test_the_meta_review_is_normalised():
    chair = R.MockReviewer(label="Chair")
    m = rv.normalize_meta_review({"recommendation": "Reject", "meta_review": " The panel agrees. ", "reasons": "one"}, chair, 2)
    assert m["recommendation"] == "reject" and m["text"] == "The panel agrees." and m["reasons"] == ["one"]
    assert m["chair"] == {"label": "Area chair"} and m["round"] == 2 and m["required_changes"] == []
    for bad in ({"recommendation": "accept"}, {"meta_review": "text"}, {"recommendation": "?", "text": "t"}, "text"):
        with pytest.raises(MalformedReview):
            rv.normalize_meta_review(bad, chair, 1)


def test_the_output_schemas_are_strict_and_cover_the_review_shape():
    def strict(node):
        if node.get("type") == "object":
            assert node["additionalProperties"] is False and node["required"] == list(node["properties"])
            for child in node["properties"].values():
                strict(child)
        elif node.get("type") == "array":
            strict(node["items"])
    s = rv.review_schema()
    strict(s)
    assert list(s["properties"]["scores"]["properties"]) == CRITERIA
    assert set(s["properties"]) == set(raw_review())
    assert rv.meta_schema(final_round=True)["properties"]["recommendation"]["enum"] == ["accept", "reject"]
    strict(rv.meta_schema())


# ============================================================================= prompts
def test_the_rubric_and_the_prompts_carry_the_bar(tmp_path):
    text = rv.rubric_text()
    for c in CRITERIA:
        assert f"### {c}" in text
    for anchor in ("5: borderline", "6: weak accept", "7: accept", "8: strong accept", "small reproduction"):
        assert anchor in text
    m = rv.Materials(root=tmp_path, title="A Title", abstract="An abstract.", field="ml", venue="Ansatz",
                     integrity={"ok": False, "summary": "2 numbers match no run", "unsupported_numbers": ["abstract.tex: 0.93"]})
    p = rv.build_review_prompt(m, round=1, final_round=False)
    assert "{{" not in p and "Ansatz" in p and "A Title" in p and text in p
    assert "mean of the panel's overall scores is at least 7" in p and "soundness at least 6" in p
    assert "FAILED" in p and "abstract.tex: 0.93" in p and '"accept" | "revise" | "reject"' in p
    assert "results/runs.jsonl" in p and "No credit for volume" in p.replace("Give no credit", "No credit")
    final = rv.build_review_prompt(m, round=2, final_round=True, previous={"reviews": [], "direction": "d", "response": "r"})
    assert '"recommendation": "accept" | "reject"' in final and "final round" in final
    with pytest.raises(ReviewError, match="no value for"):
        rv.fill_prompt("review.md", venue="x")


def test_the_author_prompt_is_bound_to_the_persons_direction():
    r1 = review(6.0, slot=1)
    r1["required_changes"] = ["Add a tuned Adam baseline."]
    decision = rv.decide([r1, review(6.0)], final_round=False, integrity_ok=True)
    direction = "Run the Adam baseline with a tuned learning rate. Leave the framing alone. {{reviews}}"
    p = rv.build_author_prompt(direction, [r1], {"chair": {"label": "Area chair"}, "round": 1, "recommendation": "revise", "text": "Meta."},
                               decision, round=1, venue="Ansatz", python="/opt/py")
    assert direction in p                                  # verbatim, and a placeholder inside it is not filled
    assert "reviews/response_round1.md" in p and "review round\n2" in p.replace("round 2", "round\n2")
    assert "Add a tuned Adam baseline." in p and "Meta." in p and "/opt/py" in p and "{{venue}}" not in p
    assert "only that direction" in p and "the direction does not cover this" in p
    for empty in ("", "   ", None):
        with pytest.raises(ReviewError, match="written by a person"):
            rv.build_author_prompt(empty, [r1], None, decision, round=1)


# ============================================================================= a round
def materials(tmp_path, **kw) -> rv.Materials:
    root = tmp_path / "copy"
    root.mkdir(exist_ok=True)
    return rv.Materials(root=root, title="T", abstract="A", field="ml", integrity={"ok": True}, **kw)


def test_a_round_survives_one_failing_reviewer(tmp_path):
    panel = [R.MockReviewer(overall=7.5, scores={c: 7 for c in CRITERIA}, label="A"),
             R.MockReviewer(error=RuntimeError("the model is down"), label="B"),
             R.MockReviewer(overall=7.0, scores={c: 7 for c in CRITERIA}, label="C")]
    chair, events = R.MockReviewer(label="Chair"), []
    out = rv.run_round(materials(tmp_path), panel, chair, round=1, final_round=False, integrity={"ok": True},
                       emit=lambda kind, msg: events.append((kind, msg)))
    # double blind: a review is by its seat, and so is the failed one; the backend's own label never reaches the record
    assert [r["reviewer"]["label"] for r in out["reviews"]] == ["Reviewer 1", "Reviewer 3"] and [r["slot"] for r in out["reviews"]] == [1, 3]
    assert out["failed_reviewers"] == [{"reviewer": {"label": "Reviewer 2"}, "error": "the model is down", "slot": 2}]
    assert "RuntimeError" not in json.dumps(out)           # no exception class names in what is stored
    assert out["decision"]["decision"] == "accept" and out["decision"]["n_reviews"] == 2
    assert out["meta_review"]["recommendation"] == "accept" and out["meta_review"]["chair"] == {"label": "Area chair"}
    assert chair.calls[0]["rule_preview"]["rule_decision"] == "accept" and len(chair.calls[0]["reviews"]) == 2
    kinds = [k for k, _ in events]
    assert kinds.count("review") == 2 and kinds.count("error") == 1 and kinds[-1] == "decision"
    json.dumps(out)                                         # the whole record is plain data


def test_a_round_with_too_few_valid_reviews_is_an_error(tmp_path):
    panel = [R.MockReviewer(label="A"), R.MockReviewer(error=RuntimeError("down"), label="B"), R.MockReviewer(raw="no json", label="C")]
    with pytest.raises(ReviewError, match="only 1 of 3 reviewers"):
        rv.run_round(materials(tmp_path), panel, R.MockReviewer(), round=1, final_round=False, integrity=True)
    assert len(panel[2].calls) == 2                         # an unusable reply is asked for once more
    assert len(panel[1].calls) == 1                         # a failed backend is not
    with pytest.raises(ReviewError, match="requires at least 2"):
        rv.run_round(materials(tmp_path), [R.MockReviewer()], R.MockReviewer(), round=1, final_round=False, integrity=True)


def test_reviewers_work_at_the_same_time_and_each_gets_only_its_own_prompt(tmp_path):
    gate = threading.Barrier(3, timeout=20)

    class Meets(R.MockReviewer):
        def review(self, materials, *, round, previous, rubric_prompt):
            gate.wait()                                     # passes only if all three are inside review() together
            return super().review(materials, round=round, previous=previous, rubric_prompt=rubric_prompt)

    panel = [Meets(label=f"R{i}") for i in range(3)]
    out = rv.run_round(materials(tmp_path), panel, R.MockReviewer(), round=1, final_round=False, integrity=True)
    assert len(out["reviews"]) == 3
    assert all("Mock review" not in r.calls[0]["prompt"] for r in panel)       # nobody was shown another review of this round
    seq = [R.MockReviewer(label=f"S{i}") for i in range(2)]
    one_by_one = rv.run_round(materials(tmp_path), seq, R.MockReviewer(), round=1, final_round=False, integrity=True, parallel=False)
    assert len(one_by_one["reviews"]) == 2


def test_the_integrity_result_is_passed_to_the_rule_and_fails_closed(tmp_path):
    def run(integrity):
        panel = [R.MockReviewer(overall=8.0, scores={c: 8 for c in CRITERIA}) for _ in range(2)]
        return rv.run_round(materials(tmp_path), panel, R.MockReviewer(), round=1, final_round=True, integrity=integrity)["decision"]
    assert run(True)["decision"] == "accept" and run({"ok": True})["decision"] == "accept" and run({"passed": True})["decision"] == "accept"
    for bad in (False, {"ok": False}, {}, None, {"ok": "yes"}):
        d = run(bad)
        assert d["decision"] == "reject" and any("integrity check failed" in r for r in d["reasons"])
    # the report's count of traced numbers reaches the rule: the mock reviewers compared none of them
    d = run({"ok": True, "traced": 9})
    assert d["decision"] == "reject" and d["traced"] == 9 and len(d["number_check_not_done"]) == 2


def test_the_chair_in_a_round_can_be_stricter_and_is_required(tmp_path):
    def panel():
        return [R.MockReviewer(overall=8.0, scores={c: 8 for c in CRITERIA}) for _ in range(2)]
    strict = rv.run_round(materials(tmp_path), panel(), R.MockReviewer(chair_recommendation="reject"), round=1, final_round=False,
                          integrity=True)
    assert strict["decision"]["rule_decision"] == "accept" and strict["decision"]["decision"] == "reject"
    lenient = rv.run_round(materials(tmp_path), [R.MockReviewer(overall=6.0), R.MockReviewer(overall=6.0)],
                           R.MockReviewer(chair_recommendation="accept"), round=1, final_round=False, integrity=True)
    assert lenient["decision"]["decision"] == "revise" and lenient["decision"]["chair_recommendation"] == "accept"

    # a chair that fails is asked three times in all; then the round has no decision
    broken = R.MockReviewer(error=RuntimeError("chair down"), label="Broken chair")
    with pytest.raises(ReviewError, match="the area chair did not return a meta-review in 3 attempts.*chair down"):
        rv.run_round(materials(tmp_path), panel(), broken, round=1, final_round=False, integrity=True)
    assert len(broken.calls) == 3

    class Recovers(R.MockReviewer):                  # two unusable answers, then a meta-review
        def meta_review(self, materials, reviews, rule_preview, *, previous=None):
            self.calls.append({"kind": "meta_review"})
            if len(self.calls) < 3:
                return {"recommendation": "perhaps", "meta_review": ""}
            return {"recommendation": "accept", "meta_review": "The panel agrees."}

    third = Recovers(label="Third time")
    out = rv.run_round(materials(tmp_path), panel(), third, round=1, final_round=False, integrity=True)
    assert out["decision"]["decision"] == "accept" and out["meta_review"]["text"] == "The panel agrees." and len(third.calls) == 3

    # no chair: no round, and no reviewer is asked first
    seats = panel()
    with pytest.raises(ReviewError, match="no area chair"):
        rv.run_round(materials(tmp_path), seats, None, round=1, final_round=False, integrity=True)
    assert all(not r.calls for r in seats)


def test_the_revision_round_gets_the_previous_reviews_the_direction_and_the_response(tmp_path):
    m = materials(tmp_path)
    panel, chair = R.mock_panel("revise")
    first = rv.run_round(m, panel, chair, round=1, final_round=False, integrity=True)
    assert first["decision"]["decision"] == "revise" and first["decision"]["final"] is False
    with pytest.raises(ReviewError, match="revision round needs"):
        rv.run_round(m, panel, chair, round=2, final_round=True, integrity=True)

    direction = "Run five more seeds on cond1000 and drop the claim about Adam. DIRECTION-MARK"
    response = "## What the direction asked for\nFive more seeds were run (group main_more). RESPONSE-MARK"
    first["reviews"][1]["weaknesses"] = ["Only three seeds. WEAKNESS-MARK"]
    previous = {**first, "direction": direction, "response": response}
    second = rv.run_round(m, panel, chair, round=2, final_round=True, integrity=True, previous=previous)
    assert second["decision"]["decision"] == "accept" and second["decision"]["round"] == 2 and second["decision"]["final"] is True
    assert all(r["round"] == 2 for r in second["reviews"])
    for i, reviewer in enumerate(panel):
        call = [c for c in reviewer.calls if c["kind"] == "review"][-1]
        assert call["round"] == 2 and call["previous"] is previous
        prompt = call["prompt"]
        for mark in ("DIRECTION-MARK", "RESPONSE-MARK", "WEAKNESS-MARK", "This is review round 2", "final round"):
            assert mark in prompt
        assert prompt.count("this is your own review from the previous round") == 1
        own = prompt.split("(this is your own review from the previous round)")[0].rsplit("### Reviewer", 1)[1]
        assert own.startswith(f" {i + 1} (round 1)")        # the prompt names a seat, not a system
        assert "permitted to do only what that direction says" in prompt and "The author's direction for the revision" in prompt
        assert "author agent" not in prompt
    chair_call = [c for c in chair.calls if c["kind"] == "meta_review"][-1]
    assert chair_call["previous"] is previous and chair_call["rule_preview"]["final_round"] is True
    meta_prompt = rv.build_meta_prompt(m, second["reviews"], chair_call["rule_preview"], previous=previous)
    assert "DIRECTION-MARK" in meta_prompt and "RESPONSE-MARK" in meta_prompt and "the rule gives: accept" in meta_prompt
    assert '"accept" | "reject"' in meta_prompt and "{{" not in meta_prompt


def test_the_mock_reviewers_number_check_recomputes_the_traced_means(workspace, tmp_path):
    runs = [{"run_id": f"r{i}", "name": "Momentum", "metrics": {"steps_to_tol": v, "final_loss": 0.5}} for i, v in enumerate((47.0, 51.0, 48.0))]
    (workspace / "results" / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in runs))
    ids = [r["run_id"] for r in runs]
    src = {"type": "aggregate", "system": "Momentum", "task": "cond1000", "metric": "steps_to_tol", "run_ids": ids}
    trace = {"numbers": [
        {"section": "results.tex", "literal": "48.7", "source": {**src, "stat": "mean", "value": 146.0 / 3}},
        {"section": "abstract.tex", "literal": "41.3", "source": {**src, "stat": "mean", "value": 41.3}},            # not what the runs say
        {"section": "results.tex", "literal": "51", "source": {"type": "run", "metric": "steps_to_tol", "run_ids": ["r1"], "value": 51.0}},
        {"section": "results.tex", "literal": "2.1", "source": {**src, "stat": "std", "value": 2.08}},               # not recomputed: not counted
        {"section": "setup.tex", "literal": "400", "source": {"type": "constant", "value": 400}},
        {"section": "results.tex", "literal": "9", "source": {**src, "stat": "mean", "run_ids": ["gone"], "value": 9.0}}]}
    (workspace / "paper" / "number_trace.json").write_text(json.dumps(trace))
    m = rv.prepare_materials(workspace, tmp_path / "r1", readonly=False)
    nc = R.trace_check(m)
    assert nc["status"] == "fail" and nc["checked"] == 3 and len(nc["mismatches"]) == 1
    assert nc["mismatches"][0]["paper_value"] == "41.3" and nc["mismatches"][0]["log_value"] == "48.6667" and "abstract.tex" in nc["mismatches"][0]["where"]
    out = rv.normalize_review(R.MockReviewer().review(m, round=1, previous=None, rubric_prompt=""), R.MockReviewer(), 1)
    assert out["number_check"]["status"] == "fail" and out["number_check"]["checked"] == 3
    fixed = R.MockReviewer(number_check={"status": "pass", "checked": 7, "mismatches": []}).review(m, round=1, previous=None, rubric_prompt="")
    assert fixed["number_check"]["checked"] == 7                              # a test's own number check is used as given
    (m.root / "paper" / "number_trace.json").write_text("not json")
    assert R.trace_check(m) == {"status": "pass", "checked": 0, "mismatches": []}


def test_the_mock_flows_cover_every_outcome(tmp_path):
    m = materials(tmp_path)

    def play(flow):
        panel, chair = R.mock_panel(flow)
        one = rv.run_round(m, panel, chair, round=1, final_round=False, integrity=True)
        if one["decision"]["final"]:
            return [one["decision"]["decision"]]
        two = rv.run_round(m, panel, chair, round=2, final_round=True, integrity=True, previous={**one, "direction": "d", "response": "r"})
        assert two["decision"]["final"] is True
        return [one["decision"]["decision"], two["decision"]["decision"]]

    assert play("accept") == ["accept"] and play("reject") == ["reject", "reject"] and play("reject-accept") == ["reject", "accept"]
    assert play("revise") == ["revise", "accept"] and play("revise-reject") == ["revise", "reject"]
    assert rv.run_round(m, *R.mock_panel(), round=1, final_round=False, integrity=True)["decision"]["decision"] == "accept"    # the default
    panel, _ = R.mock_panel()
    text = rv.normalize_review(panel[0].review(m, round=1, previous=None, rubric_prompt=""), panel[0], 1)
    assert text["reviewer"] == {"label": "Reviewer"} and "family" not in text["reviewer"]     # even the demo's mock names no system
    assert "no model read this paper" in text["summary"]


# ============================================================================= the review copy
def git(ws: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=ws, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def workspace(tmp_path) -> Path:
    ws = tmp_path / "ws"
    for rel, text in {
        "BRIEF.md": "# Brief\nDoes momentum help?\n",
        "paper/sections/title.tex": "Heavy-Ball \\emph{Momentum} on Least Squares % draft title\n",
        "paper/sections/abstract.tex": "We compare three optimisers~\\cite{polyak1964some}. Momentum needs 41.3 steps.\n",
        "paper/sections/results.tex": "Table 1 reports 41.3 steps for momentum.\n",
        "paper/sections/author.tex": "\\IEEEauthorblockN{A. Person}\n",
        "paper/main.pdf": "%PDF-1.5 stand-in\n",
        "paper/number_trace.json": '{"41.3": "results/tables/main.md"}\n',
        "results/runs.jsonl": '{"name": "Momentum", "seed": 0, "metrics": {"steps_to_tol": 41.3}}\n',
        "results/tables/main.md": "| system | steps |\n|---|---|\n| Momentum | 41.3 |\n",
        "results/logs/run_0.log": "step 41 reached tolerance\n",
        "results/logs/agent.jsonl": '{"private": "raw agent transcript"}\n',
        "results/integrity_report.json": '{"ok": true, "summary": "14 numbers traced"}\n',
        "method/run.py": "print('run')\n",
        ".gitignore": "results/raw/\nnotes/\n",
    }.items():
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    secret = tmp_path / "outside-secret.txt"
    secret.write_text("a file of this machine, outside the study\n")
    (ws / "method" / "link.txt").symlink_to(secret)
    git(ws, "init", "-q", "-b", "main")
    git(ws, "config", "user.name", "T")
    git(ws, "config", "user.email", "t@example.com")
    git(ws, "add", "-A")
    git(ws, "commit", "-q", "-m", "study")
    # after the commit: an untracked file, an ignored directory
    (ws / "scratch.txt").write_text("untracked\n")
    (ws / "results" / "raw").mkdir()
    (ws / "results" / "raw" / "m.json").write_text("{}")
    return ws


def test_the_review_copy_holds_the_tracked_files_and_nothing_else(workspace, tmp_path):
    m = rv.prepare_materials(workspace, tmp_path / "review" / "r1", field="ml-theory", venue="Ansatz")
    try:
        assert m.files == sorted([".gitignore", "BRIEF.md", "method/run.py", "paper/main.pdf", "paper/number_trace.json",
                                  "paper/sections/abstract.tex", "paper/sections/author.tex", "paper/sections/results.tex",
                                  "paper/sections/title.tex", "results/integrity_report.json", "results/logs/run_0.log",
                                  "results/runs.jsonl", "results/tables/main.md"])
        on_disk = sorted(p.relative_to(m.root).as_posix() for p in m.root.rglob("*") if p.is_file() or p.is_symlink())
        assert on_disk == m.files                                              # no untracked file, no ignored file, no .git,
        assert not (m.root / "results" / "logs" / "agent.jsonl").exists()      # no agent transcript,
        assert m.skipped == ["method/link.txt (symbolic link)"]                # and no link out of the study
        assert m.title == "Heavy-Ball Momentum on Least Squares" and m.abstract.startswith("We compare three optimisers.")
        assert m.field == "ml-theory" and m.venue == "Ansatz" and m.integrity == {"ok": True, "summary": "14 numbers traced"}
        assert m.commit == git(workspace, "rev-parse", "HEAD").strip() and len(m.digest) == 64
        assert m.sections() == ["paper/sections/title.tex", "paper/sections/abstract.tex", "paper/sections/results.tex"]
        assert rv.materials_unchanged(m)
    finally:
        rv.discard_materials(m)
    assert not m.root.exists()


def test_nothing_done_to_the_review_copy_reaches_the_study(workspace, tmp_path):
    before = {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file() and ".git" not in p.parts}
    m = rv.prepare_materials(workspace, tmp_path / "r1")
    try:
        table = m.root / "results" / "tables" / "main.md"
        assert not os.access(table, os.W_OK) or os.geteuid() == 0
        assert stat.S_IMODE(table.stat().st_mode) == 0o444 and stat.S_IMODE(table.parent.stat().st_mode) == 0o555
        if os.geteuid() != 0:
            with pytest.raises(PermissionError):
                table.write_text("| Momentum | 9.9 |\n")
            with pytest.raises(PermissionError):
                (m.root / "new.txt").write_text("x")
        # a reviewer that forces its way in changes only the copy, and the round notices
        os.chmod(table, 0o644)
        table.write_text("| Momentum | 9.9 |\n")
        assert "41.3" in (workspace / "results" / "tables" / "main.md").read_text()
        assert {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file() and ".git" not in p.parts} == before
        assert git(workspace, "status", "--porcelain").split() == ["??", "scratch.txt"]
        assert not rv.materials_unchanged(m)
        with pytest.raises(ReviewError, match="changed during the round"):
            rv.run_round(m, [R.MockReviewer(), R.MockReviewer()], R.MockReviewer(), round=1, final_round=False, integrity=True)
    finally:
        rv.discard_materials(m)


def test_the_review_copy_of_a_directory_that_is_not_a_repository(workspace, tmp_path):
    import shutil
    shutil.rmtree(workspace / ".git")
    (workspace / "data").mkdir()
    (workspace / "data" / "big.bin").write_text("dataset")
    m = rv.prepare_materials(workspace, tmp_path / "r1", title="Given", integrity={"ok": False}, readonly=False)
    assert "scratch.txt" in m.files and "BRIEF.md" in m.files and m.commit is None        # plain copy: untracked files come along
    assert not any(f.startswith(("results/raw/", "data/")) or f == "results/logs/agent.jsonl" or f == "method/link.txt" for f in m.files)
    assert m.title == "Given" and m.integrity == {"ok": False}
    with pytest.raises(ReviewError, match="new, empty directory"):
        rv.prepare_materials(workspace, tmp_path / "r1")
    with pytest.raises(ReviewError, match="inside the study"):
        rv.prepare_materials(workspace, workspace / "review-copy")
    with pytest.raises(ReviewError):
        rv.prepare_materials(tmp_path / "missing", tmp_path / "r2")


def test_a_reviewer_without_file_access_gets_the_paper_inlined(workspace, tmp_path):
    m = rv.prepare_materials(workspace, tmp_path / "r1", readonly=False)
    text = rv.inline_materials(m)
    for part in ('<file path="BRIEF.md">', '<file path="paper/sections/abstract.tex">', '<file path="results/tables/main.md">',
                 '<file path="paper/number_trace.json">', '<file path="results/integrity_report.json">', '<file path="results/runs.jsonl">',
                 "| Momentum | 41.3 |"):
        assert part in text
    assert "author.tex" not in text and "agent transcript" not in text
    (m.root / "results" / "runs.jsonl").write_text('{"name": "Momentum", "seed": 0}\n' * 4000)
    cut = rv.inline_materials(m)
    assert "truncated: 30000 of" in cut and "the registry has 4000 rows in total" in cut
    small = rv.inline_materials(m, budget=700)
    assert len(small) < 1500 and "Left out for length:" in small


# ============================================================================= which reviewers a host can seat
def fake_bin(directory: Path, name: str, script: str = "") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    body = directory / f"{name}.py"
    body.write_text(script or "print('{}')\n")
    exe = directory / name
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{body}" "$@"\n')
    exe.chmod(0o755)
    return exe


HOST = types.SimpleNamespace(agent_backend="claude", claude_bin="claude")


def seats(panel) -> list[tuple[str, str]]:
    return [(type(r).__name__, r.family) for r in panel]


def test_the_default_panel_seats_what_is_installed(tmp_path):
    both = tmp_path / "both"
    fake_bin(both, "claude")
    fake_bin(both, "codex")
    panel, chair = R.build_panel(HOST, {"PATH": str(both)})
    assert seats(panel) == [("ClaudeReviewer", "anthropic"), ("CodexReviewer", "openai")]       # one seat per model family
    assert [r.model for r in panel] == ["opus", "codex default model"]
    assert isinstance(chair, R.ClaudeReviewer) and chair.model == "opus" and all(chair is not r for r in panel)    # its own session

    only_claude = tmp_path / "claude-only"
    fake_bin(only_claude, "claude")
    panel, chair = R.build_panel(HOST, {"PATH": str(only_claude)})
    assert seats(panel) == [("ClaudeReviewer", "anthropic")] and isinstance(chair, R.ClaudeReviewer)
    plan = R.panel_plan(HOST, {"PATH": str(only_claude)})
    assert [(row["spec"], row["available"], row["reason"]) for row in plan] == [
        ("anthropic:opus", True, None), ("openai:codex", False, "the `codex` CLI is not on PATH"), ("anthropic:opus", True, None)]
    with pytest.raises(ReviewError, match="requires at least 2"):         # one family alone does not decide a paper
        rv.run_round(materials(tmp_path), panel, chair, round=1, final_round=False, integrity=True)

    # the loaded settings name the panel; an environment variable overrides them for one command
    configured = types.SimpleNamespace(agent_backend="claude", claude_bin="claude", review_panel="openai:codex,anthropic:sonnet",
                                       review_chair="openai:codex", review_timeout_s=99)
    panel, chair = R.build_panel(configured, {"PATH": str(both)})
    assert [r.model for r in panel] == ["codex default model", "sonnet"] and isinstance(chair, R.CodexReviewer)
    assert panel[0].timeout_s == 99 and chair.timeout_s == 99
    panel, _ = R.build_panel(configured, {"PATH": str(both), "RH_REVIEW_PANEL": "anthropic:haiku"})
    assert [r.model for r in panel] == ["haiku"]

    panel, chair = R.build_panel(HOST, {"PATH": str(tmp_path / "empty")})
    assert panel == [] and chair is None
    with pytest.raises(ReviewError, match="requires at least 2"):
        rv.run_round(materials(tmp_path), panel, chair, round=1, final_round=False, integrity=True)


def test_api_families_are_seated_only_when_their_key_is_set(tmp_path):
    bins = tmp_path / "bin"
    fake_bin(bins, "claude")
    fake_bin(bins, "codex")
    spec = "anthropic:opus,openai:codex,anthropic:sonnet,deepseek:deepseek-chat,acme:big-1,nonsense"
    panel, _ = R.build_panel(HOST, {"PATH": str(bins), "RH_REVIEW_PANEL": spec})
    assert [r.family for r in panel] == ["anthropic", "openai", "anthropic"]
    panel, _ = R.build_panel(HOST, {"PATH": str(bins), "DEEPSEEK_API_KEY": "sk-test"})
    assert [r.family for r in panel] == ["anthropic", "openai"]             # a key alone does not seat a family: the panel names it
    env = {"PATH": str(bins), "RH_REVIEW_PANEL": spec, "DEEPSEEK_API_KEY": "sk-test", "ACME_KEY": "k",
           "RH_REVIEW_ACME_BASE_URL": "https://llm.acme.example/v1/", "RH_REVIEW_ACME_KEY_ENV": "ACME_KEY"}
    panel, _ = R.build_panel(HOST, env)
    assert [r.family for r in panel] == ["anthropic", "openai", "anthropic", "deepseek", "acme"]
    deepseek, acme = panel[3], panel[4]
    assert isinstance(deepseek, R.OpenAICompatibleReviewer) and deepseek.base_url == "https://api.deepseek.com"
    assert deepseek.model == "deepseek-chat" and deepseek.api_key_env == "DEEPSEEK_API_KEY" and "no file access" in deepseek.label
    assert acme.base_url == "https://llm.acme.example/v1" and "sk-test" not in repr(vars(deepseek))
    reasons = {row["spec"]: row["reason"] for row in R.panel_plan(HOST, {"PATH": str(bins), "RH_REVIEW_PANEL": spec})}
    assert reasons["deepseek:deepseek-chat"] == "DEEPSEEK_API_KEY is not set" and "unknown model family" in reasons["acme:big-1"]
    assert "unknown model family" in reasons["nonsense"]

    # a named OpenAI model and no codex CLI: the API, if there is a key
    no_codex = tmp_path / "no-codex"
    fake_bin(no_codex, "claude")
    panel, _ = R.build_panel(HOST, {"PATH": str(no_codex), "RH_REVIEW_PANEL": "openai:gpt-x", "OPENAI_API_KEY": "sk"})
    assert seats(panel) == [("OpenAICompatibleReviewer", "openai")]
    panel, _ = R.build_panel(HOST, {"PATH": str(bins), "RH_REVIEW_PANEL": "openai:gpt-x"})
    assert seats(panel) == [("CodexReviewer", "openai")] and panel[0].model == "gpt-x" and "-m" in panel[0].command(tmp_path, tmp_path / "o")


def test_the_chair_seat_and_its_fallback(tmp_path):
    bins = tmp_path / "bin"
    fake_bin(bins, "claude")
    fake_bin(bins, "codex")
    _, chair = R.build_panel(HOST, {"PATH": str(bins), "RH_REVIEW_CHAIR": "openai:codex"})
    assert isinstance(chair, R.CodexReviewer)
    panel, chair = R.build_panel(HOST, {"PATH": str(bins), "RH_REVIEW_CHAIR": "deepseek:deepseek-reasoner",
                                        "RH_REVIEW_PANEL": "openai:codex,anthropic:opus"})
    assert isinstance(chair, R.CodexReviewer) and chair is not panel[0]            # the first available seat's family, a new instance
    _, chair = R.build_panel(HOST, {"PATH": str(bins), "RH_REVIEW_CHAIR": "deepseek:deepseek-reasoner", "DEEPSEEK_API_KEY": "k"})
    assert isinstance(chair, R.OpenAICompatibleReviewer) and chair.model == "deepseek-reasoner"


def test_the_demo_backend_gets_a_mock_panel(tmp_path, settings):
    assert settings.agent_backend == "mock"
    panel, chair = R.build_panel(settings, {"PATH": "", "RH_REVIEW_PANEL": "anthropic:opus"})
    assert len(panel) == 3 and all(isinstance(r, R.MockReviewer) for r in panel) and isinstance(chair, R.MockReviewer)
    # the operator side still knows what sits in each seat; the public identity is only "Reviewer"
    assert [(r.family, r.model, r.label) for r in panel] == [("mock", "none", f"Mock reviewer {i} (no model)") for i in (1, 2, 3)]
    assert [r.identity() for r in panel] == [{"label": "Reviewer"}] * 3
    out = rv.run_round(materials(tmp_path), panel, chair, round=1, final_round=False, integrity=True)
    assert out["decision"]["decision"] == "accept"                           # the demo study is accepted by default
    panel, chair = R.build_panel(settings, {"RH_MOCK_REVIEW": "reject"})
    assert rv.run_round(materials(tmp_path), panel, chair, round=1, final_round=False, integrity=True)["decision"]["decision"] == "reject"
    settings.mock_review = "revise"
    panel, chair = R.build_panel(settings, {})
    assert rv.run_round(materials(tmp_path), panel, chair, round=1, final_round=False, integrity=True)["decision"]["decision"] == "revise"


# ============================================================================= the CLI and API backends, against stand-ins
FAKE_CLAUDE = r'''
import json, os, sys
log = os.environ["FAKE_LOG"]
json.dump({"argv": sys.argv[1:], "cwd": os.getcwd(), "keys": sorted(k for k in os.environ if k.endswith("_API_KEY") or k == "GH_TOKEN")},
          open(log, "w"))
review = REVIEW
print(json.dumps({"type": "result", "is_error": False, "result": "Here is the review.\n```json\n" + json.dumps(review) + "\n```",
                  "modelUsage": {"claude-small-0": {"outputTokens": 3}, "claude-opus-9-test": {"outputTokens": 900}}}))
'''
FAKE_CODEX = r'''
import json, os, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
json.dump({"argv": argv, "cwd": os.getcwd(), "prompt": prompt, "schema": json.load(open(argv[argv.index("--output-schema") + 1])),
           "tmpdir": os.environ.get("TMPDIR"),
           "keys": sorted(k for k in os.environ if k.endswith("_API_KEY"))}, open(os.environ["FAKE_LOG"], "w"))
sys.stderr.write("OpenAI Codex v0.0\n--------\nworkdir: x\nmodel: gpt-test-7\nprovider: openai\n--------\n")
open(argv[argv.index("-o") + 1], "w").write(json.dumps(REVIEW))
print("the final message is also printed")
'''


def test_the_claude_reviewer_runs_read_only_behind_the_guard_in_the_review_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")           # hosts without sandbox-exec (the guard is tested in test_guard.py)
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "claude.json"))
    monkeypatch.setenv("RH_AGENT_ENV_PASS", "FAKE_LOG")      # the reviewer's environment is an allow-list; the stand-in binary needs its log path
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    monkeypatch.setenv("GH_TOKEN", "ghp")
    exe = fake_bin(tmp_path / "bin", "claude", FAKE_CLAUDE.replace("REVIEW", repr(raw_review(6.5, rec="revise"))))
    m = materials(tmp_path)
    reviewer = R.ClaudeReviewer("opus", str(exe), timeout_s=60)
    cmd = reviewer.command("PROMPT")
    assert cmd[:len(signal_guard())] == signal_guard() and cmd[len(signal_guard())] == str(exe)
    flags = cmd[len(signal_guard()) + 1:]
    assert flags[:2] == ["-p", "PROMPT"] and flags[flags.index("--model") + 1] == "opus"
    assert flags[flags.index("--allowedTools") + 1] == "Read,Glob,Grep,Bash"
    denied = flags[flags.index("--disallowedTools") + 1].split(",")
    assert {"Write", "Edit", "Agent"} <= set(denied)
    for flag in ("--safe-mode", "--no-session-persistence"):
        assert flag in flags
    assert flags[flags.index("--permission-prompts") + 1] == "none" and flags[flags.index("--output-format") + 1] == "json"

    raw = reviewer.review(m, round=1, previous=None, rubric_prompt="RUBRIC-PROMPT")
    seen = json.loads((tmp_path / "claude.json").read_text())
    assert Path(seen["cwd"]).resolve() == m.root.resolve() and seen["keys"] == []      # no provider key, no repository token
    assert seen["argv"][1].startswith("RUBRIC-PROMPT") and "read-only copy of the submission" in seen["argv"][1]
    out = rv.normalize_review(raw, reviewer, 1)
    assert raw["_backend"]["model"] == "claude-opus-9-test"            # the operator side (the backend's stamp) still knows the model
    assert out["overall"] == 6.5 and out["reviewer"] == {"label": "Reviewer"}
    assert not {"family", "model", "access", "duration_s"} & set(out) and "opus" not in json.dumps(out)    # the stored review says none of it

    preview = rv.decide([out, out], final_round=False, integrity_ok=True)
    fake_bin(tmp_path / "bin", "claude", FAKE_CLAUDE.replace("REVIEW", repr({"recommendation": "reject", "meta_review": "Not new."})))
    meta = rv.normalize_meta_review(reviewer.meta_review(m, [out, out], preview), reviewer, 1)
    assert meta["recommendation"] == "reject" and meta["text"] == "Not new."
    assert "The panel's reviews of this round" in json.loads((tmp_path / "claude.json").read_text())["argv"][1]


def test_a_cli_reviewer_that_fails_or_overruns_is_a_review_error(tmp_path, monkeypatch):
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")
    m = materials(tmp_path)
    pidfile = tmp_path / "pid"
    slow = fake_bin(tmp_path / "slow", "claude", f"import os, time\nopen({str(pidfile)!r}, 'w').write(str(os.getpid()))\ntime.sleep(120)\n")
    started = time.time()
    with pytest.raises(ReviewError, match="time limit"):
        R.ClaudeReviewer("opus", str(slow), timeout_s=2).review(m, round=1, previous=None, rubric_prompt="p")
    assert time.time() - started < 60
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("the reviewer process is still running after its time limit")
    assert R.stop_running() == 0

    broken = fake_bin(tmp_path / "broken", "claude", "import sys\nsys.stderr.write('not logged in')\nsys.exit(3)\n")
    with pytest.raises(ReviewError, match="exited 3.*not logged in"):
        R.ClaudeReviewer("opus", str(broken)).review(m, round=1, previous=None, rubric_prompt="p")
    refused = fake_bin(tmp_path / "refused", "claude", "print('{\"is_error\": true, \"result\": \"usage limit reached\"}')\n")
    with pytest.raises(ReviewError, match="usage limit"):
        R.ClaudeReviewer("opus", str(refused)).review(m, round=1, previous=None, rubric_prompt="p")
    prose = fake_bin(tmp_path / "prose", "claude", "print('{\"is_error\": false, \"result\": \"I liked this paper.\"}')\n")
    with pytest.raises(MalformedReview):
        R.ClaudeReviewer("opus", str(prose)).review(m, round=1, previous=None, rubric_prompt="p")
    with pytest.raises(ReviewError, match="could not be started|No such file"):
        R.ClaudeReviewer("opus", str(tmp_path / "absent" / "claude")).review(m, round=1, previous=None, rubric_prompt="p")
    # in a round, such reviewers are failed seats, not a failed round
    out = rv.run_round(m, [R.ClaudeReviewer("opus", str(broken)), R.MockReviewer(), R.MockReviewer()], R.MockReviewer(), round=1,
                       final_round=False, integrity=True)
    assert len(out["reviews"]) == 2
    failed = out["failed_reviewers"][0]          # what is stored says the seat and the exit code, never the tool or its stderr
    assert failed["reviewer"] == {"label": "Reviewer 1"} and failed["error"] == "it stopped with code 3"
    assert "claude" not in json.dumps(out).lower() and "not logged in" not in json.dumps(out)


def test_no_reviewer_process_without_a_guard_unless_the_operator_opted_in(tmp_path, monkeypatch):
    monkeypatch.setattr("rhweb.agent.backends.signal_guard", lambda: [])
    monkeypatch.setattr(R, "signal_guard", lambda: [])
    monkeypatch.delenv("RH_ALLOW_UNGUARDED", raising=False)
    m = materials(tmp_path)
    exe = fake_bin(tmp_path / "bin", "claude")
    codex = fake_bin(tmp_path / "bin", "codex")
    with pytest.raises(ReviewError, match="no process guard"):
        R.ClaudeReviewer("opus", str(exe)).review(m, round=1, previous=None, rubric_prompt="p")
    with pytest.raises(ReviewError, match="no process guard"):
        R.CodexReviewer(None, str(codex)).review(m, round=1, previous=None, rubric_prompt="p")


def test_the_codex_reviewer_reads_the_review_copy_and_reruns_in_a_copy_of_its_own(tmp_path, monkeypatch):
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "codex.json"))
    monkeypatch.setenv("RH_AGENT_ENV_PASS", "FAKE_LOG")      # the reviewer's environment is an allow-list; the stand-in binary needs its log path
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    exe = fake_bin(tmp_path / "bin", "codex", FAKE_CODEX.replace("REVIEW", repr(raw_review(5.5, rec="revise", number_check=FAIL))))
    m = materials(tmp_path)
    reviewer = R.CodexReviewer(None, str(exe), timeout_s=60)
    raw = reviewer.review(m, round=1, previous=None, rubric_prompt="RUBRIC-PROMPT")
    seen = json.loads((tmp_path / "codex.json").read_text())
    argv = seen["argv"]
    # a reviewer: codex's workspace-write sandbox (no network, no signals outside it), with one added directory, the rerun copy
    assert argv[0] == "exec" and argv[argv.index("--sandbox") + 1] == "workspace-write" and argv[-1] == "-"
    assert Path(argv[argv.index("-C") + 1]).resolve() == m.root.resolve() and Path(seen["cwd"]).resolve() == m.root.resolve()
    scratch = Path(argv[argv.index("--add-dir") + 1])
    assert argv.count("--add-dir") == 1 and m.root.resolve() not in scratch.resolve().parents and scratch.resolve() != m.root.resolve()
    assert not scratch.exists()                                             # removed when the reviewer has answered
    assert str(scratch / "submission") in seen["prompt"] and "Where to run the code again" in seen["prompt"]
    # the machine's temporary directories are closed to what the model runs: the platform keeps the reply there
    for setting in ("sandbox_workspace_write.exclude_tmpdir_env_var=true", "sandbox_workspace_write.exclude_slash_tmp=true",
                    "sandbox_workspace_write.network_access=false"):
        assert argv[argv.index(setting) - 1] == "-c"
    assert seen["tmpdir"] == str(scratch / "tmp")                           # temporary files of a rerun go to its own place
    reply = Path(argv[argv.index("-o") + 1]).resolve()
    for writable in (m.root.resolve(), scratch.resolve(), Path(seen["tmpdir"]).resolve()):
        assert writable not in reply.parents, "the reply file is in a place the sandbox can write"
    for flag in ("--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules"):
        assert flag in argv
    assert not any("danger" in a for a in argv) and "-m" not in argv
    assert m.root.resolve() not in Path(argv[argv.index("-o") + 1]).resolve().parents      # nothing is written into the copy
    assert seen["prompt"].startswith("RUBRIC-PROMPT") and seen["schema"] == rv.review_schema() and seen["keys"] == []
    out = rv.normalize_review(raw, reviewer, 1)
    assert raw["_backend"]["model"] == "gpt-test-7"                       # the operator side still knows the model
    assert out["reviewer"] == {"label": "Reviewer"} and not {"family", "model", "access", "duration_s"} & set(out)
    assert "gpt-test" not in json.dumps(out) and "codex" not in json.dumps(out).lower()
    assert out["number_check"]["status"] == "fail" and out["overall"] == 5.5
    if signal_guard():       # codex brings its own kernel sandbox, and macOS refuses one inside another
        assert reviewer.command(m.root, tmp_path / "o")[0] == str(exe)

    preview = rv.decide([out, out], final_round=True, integrity_ok=True)
    fake_bin(tmp_path / "bin", "codex", FAKE_CODEX.replace("REVIEW", repr({"recommendation": "reject", "meta_review": "Mismatch stands.",
                                                                           "reasons": [], "required_changes": []})))
    raw_meta = reviewer.meta_review(m, [out, out], preview)
    assert raw_meta["_backend"]["model"] == "gpt-test-7"                  # the operator side
    meta = rv.normalize_meta_review(raw_meta, reviewer, 1)
    assert meta["recommendation"] == "reject" and meta["chair"] == {"label": "Area chair"} and "gpt-test" not in json.dumps(meta)
    chair_run = json.loads((tmp_path / "codex.json").read_text())
    assert chair_run["schema"] == rv.meta_schema(final_round=True)
    chair_argv = chair_run["argv"]              # the chair runs nothing: read-only, and no writable directory
    assert chair_argv[chair_argv.index("--sandbox") + 1] == "read-only" and "--add-dir" not in chair_argv


def test_the_codex_command_line_always_asks_for_a_closed_sandbox(tmp_path, monkeypatch):
    """codex's own sandbox is the guard on macOS (a sandbox cannot be nested there): the flag may never be missing,
    whatever the model, the effort, the schema or the seat (reviewer, chair, default panel). It is read-only, and
    workspace-write only together with the one directory a reviewer reruns the study in."""
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")
    bins = tmp_path / "bin"
    exe = fake_bin(bins, "codex")
    fake_bin(bins, "claude")
    built = R.build_panel(HOST, {"PATH": str(bins), "RH_REVIEW_CHAIR": "openai:gpt-x", "RH_CODEX_EFFORT": "low"})
    seats_ = [r for r in (*built[0], built[1]) if isinstance(r, R.CodexReviewer)]
    assert len(seats_) == 2
    for reviewer in (*seats_, R.CodexReviewer(None, str(exe)), R.CodexReviewer("gpt-y", str(exe), effort="medium")):
        for schema in (None, tmp_path / "schema.json"):
            for rerun in (None, tmp_path / "rerun"):
                cmd = reviewer.command(tmp_path / "copy", tmp_path / "last.txt", schema, rerun)
                i = cmd.index("--sandbox")
                assert cmd[i + 1] == ("read-only" if rerun is None else "workspace-write") and cmd.count("--sandbox") == 1
                assert (cmd[cmd.index("--add-dir") + 1] == str(rerun)) if rerun else ("--add-dir" not in cmd)
                assert ("sandbox_workspace_write.exclude_tmpdir_env_var=true" in cmd) == (rerun is not None)
                assert not any(a == "danger-full-access" or a.startswith("--dangerously") or a == "--approve-for-me" for a in cmd)
                assert cmd[cmd.index("-C") + 1] == str(tmp_path / "copy")
    with pytest.raises(TypeError):
        R.CodexReviewer(sandbox="danger-full-access")       # there is no way to ask for another sandbox


def test_the_review_copy_from_a_source_snapshot_takes_only_regular_files_inside_it(workspace, tmp_path):
    import io
    import tarfile
    tar = tmp_path / "source.tar.gz"
    archive = subprocess.run(["git", "archive", "--format=tar", "HEAD"], cwd=workspace, capture_output=True, check=True).stdout
    with tarfile.open(tar, "w:gz") as out, tarfile.open(fileobj=io.BytesIO(archive)) as src:
        for member in src:
            out.addfile(member, src.extractfile(member) if member.isfile() else None)
        for name, data in (("../escaped.txt", b"outside"), ("/tmp/rh-absolute.txt", b"absolute"), (".git/config", b"[core]")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            out.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("paper/secret-link")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        out.addfile(link)
    m = rv.materials_from_snapshot(tar, tmp_path / "copy", commit="abc", title="Given title", integrity={"ok": True, "traced": 3},
                                   venue="Stemma")
    try:
        assert "paper/sections/abstract.tex" in m.files and "results/runs.jsonl" in m.files and "paper/main.pdf" in m.files
        assert "results/logs/agent.jsonl" not in m.files and not (m.root / "results" / "logs" / "agent.jsonl").exists()
        assert not any(".." in f or f.startswith(("/", ".git/")) for f in m.files) and not (tmp_path / "escaped.txt").exists()
        assert not (m.root / "paper" / "secret-link").exists() and not (m.root / "method" / "link.txt").exists()
        assert any("not a regular file" in x for x in m.skipped)
        assert m.title == "Given title" and m.abstract.startswith("We compare") and m.commit == "abc" and m.integrity["traced"] == 3
        assert stat.S_IMODE((m.root / "BRIEF.md").stat().st_mode) == 0o444 and rv.materials_unchanged(m)
    finally:
        rv.discard_materials(m)
    with pytest.raises(ReviewError, match="no source snapshot"):
        rv.materials_from_snapshot(tmp_path / "absent.tar.gz", tmp_path / "copy2")
    (tmp_path / "broken.tar.gz").write_bytes(b"not a tarball")
    with pytest.raises(ReviewError, match="could not be read"):
        rv.materials_from_snapshot(tmp_path / "broken.tar.gz", tmp_path / "copy3")


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload, text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def test_the_api_reviewer_gets_the_paper_in_the_prompt_and_never_leaks_its_key(workspace, tmp_path, monkeypatch):
    m = rv.prepare_materials(workspace, tmp_path / "r1", readonly=False)
    calls, dumps = [], json.dumps

    def post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        if len(calls) == 1:
            return FakeResponse(400, text="response_format is not supported")
        content = "```json\n" + dumps(raw_review(4.0, rec="reject")) + "\n```"
        reply = {"model": "deepseek-chat-0101", "choices": [{"message": {"content": content}}]}
        return FakeResponse(200, reply)

    reviewer = R.OpenAICompatibleReviewer("deepseek", "https://api.deepseek.com/", "DEEPSEEK_API_KEY", "deepseek-chat", post=post)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert not reviewer.available()
    with pytest.raises(ReviewError, match="DEEPSEEK_API_KEY is not set"):
        reviewer.review(m, round=1, previous=None, rubric_prompt="RUBRIC-PROMPT")
    assert calls == []
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-secret-123")
    assert reviewer.available()
    raw = reviewer.review(m, round=1, previous=None, rubric_prompt="RUBRIC-PROMPT")
    assert len(calls) == 2 and "response_format" in calls[0]["json"] and "response_format" not in calls[1]["json"]
    assert calls[1]["url"] == "https://api.deepseek.com/chat/completions"
    assert calls[1]["headers"] == {"Authorization": "Bearer sk-secret-123"} and calls[1]["json"]["model"] == "deepseek-chat"
    prompt = calls[1]["json"]["messages"][-1]["content"]
    assert prompt.startswith("RUBRIC-PROMPT") and "You have no file access" in prompt
    assert "| Momentum | 41.3 |" in prompt and "Table 1 reports 41.3 steps" in prompt and "14 numbers traced" in prompt
    out = rv.normalize_review(raw, reviewer, 1)
    assert raw["_backend"]["model"] == "deepseek-chat-0101" and raw["_backend"]["access"].startswith("text only")     # operator side
    assert out["reviewer"] == {"label": "Reviewer"} and out["overall"] == 4.0
    assert not {"family", "model", "access", "duration_s"} & set(out) and "deepseek" not in json.dumps(out).lower()

    def refuses(url, headers=None, json=None, timeout=None):
        return FakeResponse(401, text="invalid key sk-secret-123")

    def explodes(url, headers=None, json=None, timeout=None):
        raise ConnectionError("could not reach host with Bearer sk-secret-123")

    for transport, pattern in ((refuses, "HTTP 401"), (explodes, "API call failed: ConnectionError"),
                               (lambda *a, **k: FakeResponse(200, {"choices": []}), "unexpected response")):
        r = R.OpenAICompatibleReviewer("deepseek", "https://api.deepseek.com", "DEEPSEEK_API_KEY", "deepseek-chat", post=transport)
        with pytest.raises(ReviewError, match=pattern) as err:
            r.review(m, round=1, previous=None, rubric_prompt="p")
        assert "sk-secret-123" not in str(err.value)
        assert "sk-secret-123" not in repr(err.value.__cause__) + repr(err.value.__context__)


# ============================================================================= the reproduction check
NOT_REPRODUCED = {"status": "pass", "runs_rerun": 3, "compared": 5, "notes": "",
                  "mismatches": [{"claim": "Table 1, ours, accuracy", "paper_value": "0.91 +/- 0.01", "rerun_value": "0.84",
                                  "where": "results section; run r-0007, python method/train.py --seed 2"}]}
NOT_RUN = {"status": "not_run", "runs_rerun": 0, "compared": 0, "mismatches": [], "notes": "I have no shell."}


def test_the_reproduction_check_is_normalised_like_the_number_check():
    who = {"family": "f", "model": "m", "label": "l"}
    ok = rv.normalize_review(raw_review(), who, 1)["reproduction"]
    assert ok == {**REPRODUCED, "required": False}                           # nothing says this backend can run code
    listed = rv.normalize_review(raw_review(reproduction=NOT_REPRODUCED), who, 1)["reproduction"]
    assert listed["status"] == "fail" and listed["mismatches"][0]["rerun_value"] == "0.84"     # a listed mismatch is a failure
    claimed = rv.normalize_review(raw_review(reproduction={"status": "Passed", "runs_rerun": 0, "compared": 4}), who, 1)["reproduction"]
    assert claimed["status"] == "not_run"                                    # a pass that ran nothing reproduced nothing
    idle = rv.normalize_review(raw_review(reproduction={"status": "pass", "runs_rerun": 3, "compared": 0}), who, 1)["reproduction"]
    assert idle["status"] == "not_run"                                       # nor one that compared nothing
    huge = rv.normalize_review(raw_review(reproduction={"status": "pass", "runs_rerun": 10 ** 30, "compared": 2}), who, 1)["reproduction"]
    assert huge["runs_rerun"] == 10 ** 6
    raw = raw_review()
    raw.pop("reproduction")
    assert rv.normalize_review(raw, who, 1)["reproduction"]["status"] == "not_run"      # a reply without the check
    raw = raw_review(reproduction={"status": "nonsense", "runs_rerun": "many", "mismatches": "the main result did not reproduce"})
    odd = rv.normalize_review(raw, who, 1)["reproduction"]
    assert odd["status"] == "fail" and odd["compared"] == 1 and odd["runs_rerun"] == 0
    stamped = raw_review()
    stamped["_backend"] = {"runs_code": True}
    assert rv.normalize_review(stamped, who, 1)["reproduction"]["required"] is True


def test_results_that_do_not_reproduce_block_acceptance_and_the_reviewer_is_named():
    reviews = [review(9.0, slot=1), review(9.0, slot=2, reproduction=NOT_REPRODUCED)]
    d = rv.decide(reviews, final_round=False, integrity_ok=True, traced=10)
    assert d["decision"] == "revise" and d["reproduction_failed"] == ["Reviewer 2"] and d["reproduction_not_done"] == []
    assert any("did not reproduce within the reported error (1 listed)" in r and "Reviewer 2" in r for r in d["reasons"])
    assert rv.decide(reviews, final_round=True, integrity_ok=True, traced=10)["decision"] == "reject"
    fine = rv.decide([review(9.0, slot=1), review(9.0, slot=2)], final_round=False, integrity_ok=True, traced=10)
    assert fine["decision"] == "accept" and "the reproduction checks" in fine["reasons"][0]


def test_a_reviewer_that_could_run_the_code_and_did_not_blocks_acceptance():
    lazy = [review(9.0, slot=1), review(9.0, slot=2, reproduction=NOT_RUN)]
    d = rv.decide(lazy, final_round=False, integrity_ok=True, traced=10)
    assert d["decision"] == "revise" and d["reproduction_not_done"] == ["Reviewer 2"]
    # a reviewer with no shell (a chat API) cannot run code: it does not block, as long as somebody on the panel did
    mixed = [review(9.0, slot=1), review(9.0, slot=2, reproduction=NOT_RUN, runs_code=False)]
    assert rv.decide(mixed, final_round=False, integrity_ok=True, traced=10)["decision"] == "accept"
    nobody = [review(9.0, slot=1, reproduction=NOT_RUN, runs_code=False), review(9.0, slot=2, reproduction=NOT_RUN, runs_code=False)]
    d = rv.decide(nobody, final_round=False, integrity_ok=True, traced=10)
    assert d["decision"] == "revise" and any("no reviewer on this panel ran the study's code again" in r for r in d["reasons"])
    # a paper that reports no numbers has nothing to reproduce
    assert rv.decide(nobody, final_round=False, integrity_ok=True, traced=0)["decision"] == "accept"


def test_reviews_from_before_the_reproduction_check_still_render_and_cannot_accept():
    old = review(9.0, slot=1)
    old.pop("reproduction")
    assert "Reproduction check" not in rv.render_review_md(old)
    assert rv.decide([old, dict(old)], final_round=False, integrity_ok=True, traced=4)["decision"] == "revise"
    new = rv.render_review_md(review(9.0, reproduction=NOT_REPRODUCED))
    assert "Reproduction check: failed (3 runs executed again, 5 values compared with the paper, 1 outside the reported error)." in new
    assert "- not reproduced: Table 1, ours, accuracy | paper: 0.91 +/- 0.01 | rerun: 0.84" in new


def test_the_reviewer_is_told_to_run_the_code_and_the_rule_says_so(tmp_path):
    m = materials(tmp_path)
    prompt = rv.build_review_prompt(m, round=1, final_round=False)
    for part in ("## Reproduction check", "Run the recorded commands again", "within that reported error", '"reproduction": {"status"',
                 "edit the code to make it run", "no reviewer's reproduction check failed"):
        assert part in prompt, part
    assert set(rv.review_schema()["properties"]["reproduction"]["properties"]) == {"status", "runs_rerun", "compared", "mismatches", "notes"}


def test_an_agent_reviewer_gets_a_writable_copy_that_is_gone_afterwards(tmp_path):
    m = materials(tmp_path)
    with R.rerun_copy(m) as copy:
        assert copy.is_dir() and m.root.resolve() not in copy.resolve().parents and Path(m.root).resolve() != copy.resolve()
        assert sorted(p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file()) == sorted(m.files)
        (copy / "results").mkdir(exist_ok=True)
        (copy / "results" / "rerun.json").write_text("{}")                  # writable, unlike the review copy
        text = R.rerun_access(copy, 3600)
        assert str(copy) in text and "24 minutes" in text and "Do not use the network" in text and "RH_METRICS_FILE" in text
        assert str(copy.parent / "tmp") in text and (copy.parent / "tmp").is_dir()
        assert "is not in it" in text and "is not a mismatch" in text       # no input data was given: the reviewer is told
        kept = copy
    assert not kept.exists() and not kept.parent.exists() and rv.materials_unchanged(m)     # and the review copy is as it was
    assert R.ClaudeReviewer.runs_code and R.CodexReviewer.runs_code and not R.OpenAICompatibleReviewer.runs_code


def test_the_rerun_copy_gets_the_studys_untracked_input_data_and_startable_scripts(tmp_path):
    root = tmp_path / "copy"
    (root / "method").mkdir(parents=True)
    (root / "method" / "run.sh").write_text("#!/bin/sh\necho ok\n")
    (root / "method" / "train.py").write_text("print(1)\n")
    (root / "data").mkdir()
    (root / "data" / "tracked.csv").write_text("submitted\n")
    data = tmp_path / "workspace" / "data"
    (data / "sub").mkdir(parents=True)
    (data / "sub" / "big.npy").write_text("numbers")
    (data / "tracked.csv").write_text("changed in the workspace after submission\n")
    (tmp_path / "secret").write_text("not the study's")
    os.symlink(tmp_path / "secret", data / "link")
    m = rv.Materials(root=root, title="T", abstract="A", integrity={"ok": True}, inputs=str(data))
    with R.rerun_copy(m) as copy:
        assert (copy / "data" / "sub" / "big.npy").read_text() == "numbers"
        assert (copy / "data" / "tracked.csv").read_text() == "submitted\n"            # a submitted file is never replaced
        assert not (copy / "data" / "link").exists()                                    # nothing comes in through a link
        assert os.access(copy / "method" / "run.sh", os.X_OK) and not os.access(copy / "method" / "train.py", os.X_OK)
        assert "was copied into the writable copy" in R.rerun_access(copy, 1800)
    assert (data / "sub" / "big.npy").exists() and not (root / "data" / "sub").exists()     # the workspace and the review copy are untouched
    R.MAX_INPUT_BYTES, kept = 3, R.MAX_INPUT_BYTES
    try:
        with R.rerun_copy(m) as copy:                                                   # too large: not copied, and the reviewer is told
            assert not (copy / "data" / "sub").exists() and "is not in it" in R.rerun_access(copy, 1800)
    finally:
        R.MAX_INPUT_BYTES = kept


# ============================================================================= what acceptance asks for (RH_ACCEPT_RULE)
def test_the_overall_rule_accepts_on_the_mean_score_alone_and_keeps_every_finding_on_the_record():
    low = {c: 3 for c in CRITERIA}
    reviews = [review(4.5, scores=low, slot=1), review(5.0, scores=low, slot=2, number_check=FAIL, reproduction={**REPRODUCED, "status": "fail"})]
    full = rv.decide(reviews, final_round=True, integrity_ok=False, settings={"accept_threshold": 4.5}, chair_recommendation="reject")
    assert full["decision"] == "reject" and full["accept_rule"] == "full"
    checks = rv.decide(reviews, final_round=True, integrity_ok=False, settings={"accept_threshold": 4.5, "accept_rule": "checks"})
    assert checks["decision"] == "reject" and any(r.startswith("number check failed") for r in checks["reasons"])
    assert any(r.startswith("noted, and not part of this venue's acceptance rule: novelty") for r in checks["reasons"])
    st = {"accept_threshold": 4.5, "accept_rule": "overall"}
    d = rv.decide(reviews, final_round=True, integrity_ok=False, settings=st, chair_recommendation="reject")
    assert d["decision"] == d["rule_decision"] == "accept" and d["final"] and d["accept_rule"] == "overall" and d["mean_overall"] == 4.75
    assert d["chair_recommendation"] == "reject" and d["number_check_failed"] == ["Reviewer 2"] and d["reproduction_failed"] == ["Reviewer 2"]
    noted = [r for r in d["reasons"] if r.startswith("noted, and not part of this venue's acceptance rule: ")]
    for finding in ("soundness: panel mean", "number check failed", "reproduction failed", "integrity check failed"):
        assert any(finding in r for r in noted), finding
    assert d["reasons"][-1] == "the area chair recommended reject; under this venue's rule the panel's scores decide, so the decision is accept"
    # the score still decides, and so does the number of reviews
    below = rv.decide([review(4.5), review(4.4)], final_round=True, integrity_ok=True, settings=st)
    assert below["decision"] == "reject" and below["mean_overall"] == 4.45
    assert rv.decide([review(9.0)], final_round=True, integrity_ok=True, settings=st)["decision"] == "reject"
    assert rv.decide([review(4.0), review(4.0)], final_round=False, integrity_ok=True, settings={**st, "revise_floor": 4.0})["decision"] == "revise"
    # a clean paper under "checks" needs no criterion floor
    clean = rv.decide([review(4.5, scores=low), review(4.5, scores=low)], final_round=True, integrity_ok=True,
                      settings={"accept_threshold": 4.5, "accept_rule": "checks"}, chair_recommendation="reject")
    assert clean["decision"] == "accept"


def test_the_acceptance_rule_is_a_setting_and_the_prompts_say_what_it_is(monkeypatch):
    assert rv.review_settings(env={}).accept_rule == "full"
    assert rv.review_settings(env={"RH_ACCEPT_RULE": " Overall "}).accept_rule == "overall"
    with pytest.raises(ReviewError, match="RH_ACCEPT_RULE"):
        rv.review_settings(env={"RH_ACCEPT_RULE": "anything"})
    from rhweb.config import load_settings
    assert load_settings({"RH_ACCEPT_RULE": "checks", "RH_REDECIDE": "1"}).accept_rule == "checks"
    assert load_settings({"RH_REDECIDE": "1"}).redecide and not load_settings({}).redecide and load_settings({}).accept_rule == "full"
    full, overall = rv.review_settings(env={}), rv.review_settings(env={"RH_ACCEPT_RULE": "overall", "RH_ACCEPT_THRESHOLD": "4.5"})
    assert "the panel mean of every criterion is at least 5" in rv.rule_text(full) and "stricter" in rv.chair_text(full)
    text = rv.rule_text(overall)
    assert "accepted when the mean of the panel's overall scores is at least 4.5" in text and "every criterion" not in text
    assert "floor" not in rv.rule_text(rv.review_settings(env={"RH_ACCEPT_RULE": "checks"})).split("Otherwise")[0]
    assert "does not change it" in rv.chair_text(overall) and "does\nnot change it" in rv.chair_text(overall, to_chair=True)
    assert "You can make it stricter" in rv.chair_text(full, to_chair=True)
