"""The review engine of the venue: rubric, review shape, decision rule and round orchestration.

A submission is reviewed by a panel (double blind; each reviewer writes independently) and
an area chair. The decision is made by `decide`, in code: the panel's scores against fixed
thresholds, every reviewer's number check and the platform's own deterministic integrity check. The
area chair writes the meta-review and may make the outcome stricter than the rule, never more
lenient (`combine`).

  every review:   scores, a number check against the logs, and a reproduction check (the reviewer runs
                  the study's code again and compares the results with the paper, within the reported error)
  round 1:        reviews -> meta-review -> accept | revise | reject
  not accepted:   round 1 is never the end. A person reads the reviews and writes the direction (or
                  withdraws); the author agent carries out that direction and nothing else
                  (prompts/rebuttal_author.md), then resubmits
  final round:    reviews (with the previous reviews, the direction, the response letter) -> accept | reject

Pure Python: no web framework and no database. Reviewer backends live in rhweb/agent/reviewers.py
and are handed in (`run_round(materials, panel, chair, ...)`).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from dataclasses import field as dc_field      # `field` is also a name on Materials (the paper's research field)
from pathlib import Path
from typing import Callable

from . import blind

PROMPTS = Path(__file__).resolve().parent / "agent" / "prompts"

CRITERIA = ["novelty", "contribution", "soundness", "significance", "baselines", "clarity"]
RECOMMENDATIONS = ("accept", "revise", "reject")
STRICTNESS = {"accept": 0, "revise": 1, "reject": 2}

# What every score means, on every criterion.
SCALE = [
    ("1-2", "no merit on this criterion, or fundamentally broken"),
    ("3-4", "clearly below the bar of a selective venue"),
    ("5", "borderline: would not be accepted on this criterion alone"),
    ("6", "weak accept: meets the bar, with reservations"),
    ("7", "accept: solidly meets the bar"),
    ("8", "strong accept: well above the bar"),
    ("9-10", "exceptional; among the best few percent of papers in the area (rare)"),
]

RUBRIC: dict[str, dict] = {
    "novelty": {
        "question": "Is there a new idea, method, finding or question here, measured against what the paper itself cites "
                    "and what you know of the literature?",
        "anchors": [
            ("1-2", "A known result or textbook method restated. Nothing is new."),
            ("3-4", "A small reproduction or a routine variation: a known effect confirmed again, or moved to a slightly "
                    "different setting, however carefully it was done."),
            ("5", "A modest new angle on known work. The difference from prior work is real but small, or the paper does "
                  "not establish it against the closest prior work."),
            ("6", "A clear, new, incremental contribution, correctly placed against the closest prior work."),
            ("7", "A new method, finding or question that specialists did not already have."),
            ("8-10", "A new idea that others will pick up: it changes what is possible or what is believed in the area."),
        ],
    },
    "contribution": {
        "question": "What does the paper actually deliver once the framing is set aside: which result, method or evidence "
                    "exists now that did not before?",
        "anchors": [
            ("1-2", "No usable result: the claims are unsupported, or nothing is claimed."),
            ("3-4", "It confirms what was already known, or delivers an artefact with no insight. Volume (many runs, many "
                    "tables, many pages) is not a contribution."),
            ("5", "A small result of limited use; the stated contribution is larger than the delivered one."),
            ("6", "A usable result, method or negative finding, supported by the evidence shown."),
            ("7", "A result that others in the area would build on or cite for what it shows."),
            ("8-10", "A substantial result that changes practice or understanding in its area."),
        ],
    },
    "soundness": {
        "question": "Do the claims follow from the evidence? Are the method, the statistics and the reported numbers correct?",
        "anchors": [
            ("1-2", "Claims are contradicted by the paper's own logs, numbers do not match the run registry, or results "
                    "appear invented."),
            ("3-4", "Serious flaws: conclusions that do not follow, too few seeds for the size of the claimed effect, "
                    "selection on the test split, no statistical support, an uncontrolled confound."),
            ("5", "The main claim is probably right, but some claims are stronger than the evidence or a key control is missing."),
            ("6", "Claims match the evidence with minor gaps; seeds and variance are reported; every number traces to a run."),
            ("7", "Correct method, adequate statistics, claims kept at the scale of the evidence, limitations stated."),
            ("8-10", "Rigorous: ablations isolate the mechanism, statistics are strong, threats to validity are tested, "
                     "not just listed."),
        ],
    },
    "significance": {
        "question": "If every claim is true, how much does it matter, and to whom?",
        "anchors": [
            ("1-2", "No one would use or cite this."),
            ("3-4", "A toy setting only, or a small study that reproduces a known effect: the outcome changes nothing for "
                    "anyone working on the problem."),
            ("5", "Of interest to a narrow group; unclear whether it holds beyond the small setting studied."),
            ("6", "Useful to people working on this specific problem."),
            ("7", "Matters to the subfield: likely to be used or cited."),
            ("8-10", "Could change how the problem is approached."),
        ],
    },
    "baselines": {
        "question": "Are the comparisons fair: the right baselines, tuned and budgeted comparably, under the same protocol?",
        "anchors": [
            ("1-2", "No baseline, or a strawman."),
            ("3-4", "Weak or untuned baselines, the method tuned more than the baselines, or the standard baseline for "
                    "the task missing."),
            ("5", "Standard baselines are present, but the tuning budget is unequal or not stated."),
            ("6", "Standard baselines, comparable tuning, same protocol, same seeds."),
            ("7", "As 6, plus a strong recent baseline, with the tuning budget documented."),
            ("8-10", "Comprehensive: the strongest known methods, fair budgets, ablations and sensitivity analysis."),
        ],
    },
    "clarity": {
        "question": "Can a specialist tell exactly what was done, what was found, and how to reproduce it?",
        "anchors": [
            ("1-2", "It is not possible to tell what was done."),
            ("3-4", "Hard to follow; key details are missing; it could not be reproduced from the paper and repository."),
            ("5", "Understandable with effort; some details missing or claims stated loosely."),
            ("6", "Clear and reproducible with the repository."),
            ("7", "Well organised, precise claims, limitations stated plainly."),
            ("8-10", "Exemplary writing and presentation."),
        ],
    },
}

CONFIDENCE = [
    (1, "an educated guess; outside your area"),
    (2, "you may have misunderstood central parts"),
    (3, "fairly confident; you did not check every detail"),
    (4, "confident; you checked the important details"),
    (5, "certain; you checked the numbers and know the related work well"),
]


class ReviewError(RuntimeError):
    """A review, a meta-review or a round could not be produced."""


class MalformedReview(ReviewError):
    """A reviewer answered, but not with a usable review."""


# ============================================================================= settings
@dataclass(frozen=True)
class ReviewSettings:
    accept_threshold: float = 7.0      # mean overall needed to accept
    revise_floor: float = 5.0          # mean overall needed for a revision round (below: reject)
    criterion_floor: float = 5.0       # every criterion's panel mean
    soundness_floor: float = 6.0       # the panel mean of soundness
    min_reviews: int = 2               # valid reviews needed for any decision of a round
    accept_rule: str = "full"          # what acceptance asks for besides enough reviews: "full" (score, criterion floors, every check, and
                                       # the chair may be stricter), "checks" (score and every check), "overall" (the mean overall score alone)

    def floor(self, criterion: str) -> float:
        return max(self.criterion_floor, self.soundness_floor) if criterion == "soundness" else self.criterion_floor

    def thresholds(self) -> dict:
        return {"accept": self.accept_threshold, "revise_floor": self.revise_floor, "criterion_floor": self.criterion_floor,
                "soundness_floor": self.soundness_floor, "min_reviews": self.min_reviews}


ENV = {"accept_threshold": "RH_ACCEPT_THRESHOLD", "revise_floor": "RH_REVISE_FLOOR", "criterion_floor": "RH_CRITERION_FLOOR",
       "soundness_floor": "RH_SOUNDNESS_FLOOR", "min_reviews": "RH_MIN_REVIEWS", "accept_rule": "RH_ACCEPT_RULE"}
ACCEPT_RULES = ("full", "checks", "overall")


def review_settings(settings=None, env: dict | None = None) -> ReviewSettings:
    """Thresholds: the defaults, overridden by RH_* in the environment, overridden by values given in
    `settings` (a dict, or any object carrying attributes of the same names; a `ReviewSettings` is
    returned as it is). A revise floor above the acceptance threshold is lowered to the threshold."""
    if isinstance(settings, ReviewSettings):
        return settings
    e = os.environ if env is None else env
    vals: dict = {}
    for name, var in ENV.items():
        given = settings.get(name) if isinstance(settings, dict) else getattr(settings, name, None)
        raw, source = (given, name) if given is not None else (e.get(var), var)
        if raw is None or raw == "":
            continue
        if name == "accept_rule":
            vals[name] = str(raw).strip().lower()
            if vals[name] not in ACCEPT_RULES:
                raise ReviewError(f"{source} must be one of {', '.join(ACCEPT_RULES)}, not {raw!r}")
            continue
        try:
            vals[name] = int(raw) if name == "min_reviews" else float(raw)
        except (TypeError, ValueError) as err:
            raise ReviewError(f"{source} must be a number, not {raw!r}") from err
    st = ReviewSettings(**vals)
    if st.revise_floor > st.accept_threshold:      # a lowered bar takes the revise floor down with it: "revise" never asks for more than "accept"
        st = replace(st, revise_floor=st.accept_threshold)
    for name in ("accept_threshold", "revise_floor", "criterion_floor", "soundness_floor"):
        if not 1.0 <= getattr(st, name) <= 10.0:
            raise ReviewError(f"{ENV[name]} must be between 1 and 10")
    if st.min_reviews < 1:
        raise ReviewError(f"{ENV['min_reviews']} must be at least 1")
    return st


# ============================================================================= parsing and normalising
def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def parse_json_reply(text, require: tuple[str, ...] = ("scores",)) -> dict:
    """The JSON object in a model reply. Tolerates a code fence, prose before and after, and braces
    in that prose. When the reply holds several objects, the last one that has the `require`d keys
    wins (a model that drafts and then answers), unwrapping one level of {"review": {...}}."""
    if isinstance(text, dict):
        return text
    if not isinstance(text, str) or not text.strip():
        raise MalformedReview("the reviewer returned an empty reply")
    dec, found = json.JSONDecoder(), []
    i = text.find("{")
    while i != -1:
        try:
            obj, end = dec.raw_decode(text, i)
        except ValueError:
            i = text.find("{", i + 1)
            continue
        if isinstance(obj, dict):
            found.append(obj)
        i = text.find("{", end)
    if not found:
        raise MalformedReview("the reviewer's reply holds no JSON object")
    has = lambda d: all(k in d for k in require)
    for obj in reversed(found):
        if has(obj):
            return obj
        inner = [v for v in obj.values() if isinstance(v, dict) and has(v)]
        if inner:
            return inner[-1]
    return max(found, key=len)          # normalisation then names what is missing


def _num(v, what: str) -> float:
    if isinstance(v, bool):
        raise MalformedReview(f"{what} is not a number")
    if isinstance(v, (int, float)):
        x = float(v)
    elif isinstance(v, str):
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:/\s*10)?\s*", v)
        if not m:
            raise MalformedReview(f"{what} is not a number: {v[:40]!r}")
        x = float(m.group(1))
    else:
        raise MalformedReview(f"{what} is missing or not a number")
    if not math.isfinite(x):
        raise MalformedReview(f"{what} is not a finite number")
    return x


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _text(v, limit: int) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False)
    return str(v).strip()[:limit]


def _items(v, n: int = 30, limit: int = 3000) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, (list, tuple)):
        v = [v]
    out = [_text(x, limit) for x in v]
    return [x for x in out if x][:n]


REC_ALIASES = {"accept": "accept", "strong accept": "accept", "weak accept": "accept",
               "revise": "revise", "revision": "revise", "major revision": "revise", "minor revision": "revise",
               "revise and resubmit": "revise", "accept with revisions": "revise", "borderline": "revise",
               "reject": "reject", "strong reject": "reject", "weak reject": "reject"}


def clean_recommendation(v) -> str | None:
    """`accept` | `revise` | `reject`, or None when the value is not one of the venue's outcomes."""
    if not isinstance(v, str):
        return None
    return REC_ALIASES.get(re.sub(r"[\s_\-]+", " ", v.strip().lower()).strip(" .`'\""))


def reviewer_identity(reviewer, slot: int | None = None, chair: bool = False) -> dict:
    """The public identity of a seat: {"label": "Reviewer N"}, or {"label": "Area chair"}. Reviews are
    double blind: which system holds a seat is never stored, shown or put in a prompt. A dict that
    is already a seat's identity is returned as it is."""
    if chair:
        return dict(blind.CHAIR)
    if isinstance(reviewer, dict) and blind._SEAT_LABEL.match(str(reviewer.get("label") or "")):
        return {"label": str(reviewer["label"])}
    return blind.seat(slot)


def _number_check(v) -> dict:
    if not isinstance(v, dict):
        raise MalformedReview("number_check is missing: every review must report its check of the paper's numbers against the logs")
    status = {"pass": "pass", "passed": "pass", "ok": "pass", "fail": "fail", "failed": "fail", "mismatch": "fail"}.get(
        str(v.get("status") or "").strip().lower())
    if status is None:
        raise MalformedReview('number_check.status must be "pass" or "fail"')
    raw = v.get("mismatches") or []
    if not isinstance(raw, (list, tuple)):
        raw = [raw]
    mismatches = []
    for m in raw[:100]:
        if isinstance(m, dict):
            row = {k: _text(m.get(k), 600) for k in ("claim", "paper_value", "log_value", "where")}
        else:
            row = {"claim": _text(m, 600), "paper_value": "", "log_value": "", "where": ""}
        if any(row.values()):
            mismatches.append(row)
    try:
        checked = max(0, int(_num(v.get("checked", 0) or 0, "number_check.checked")))
    except MalformedReview:
        checked = 0
    if mismatches:                      # a listed mismatch is a failed check, whatever the status line says
        status = "fail"
    return {"status": status, "checked": max(checked, len(mismatches)), "mismatches": mismatches}


REPRODUCTION_STATUS = {"pass": "pass", "passed": "pass", "ok": "pass", "reproduced": "pass", "fail": "fail", "failed": "fail",
                       "mismatch": "fail", "not_run": "not_run", "not run": "not_run", "notrun": "not_run", "skipped": "not_run"}


def _reproduction(v, required: bool) -> dict:
    """The reviewer's reproduction check in the venue's shape: the reviewer ran the study's code again and compared
    what came out with what the paper reports. `required` says whether this reviewer could run code at all (an agent
    with a shell; a text-only reviewer cannot). A reply without the check, and a "pass" that ran nothing, are
    `not_run`; a listed mismatch is a failed check, whatever the status line says."""
    v = v if isinstance(v, dict) else {}
    status = REPRODUCTION_STATUS.get(re.sub(r"[\s_\-]+", " ", str(v.get("status") or "").strip().lower()).replace(" ", "_"), "not_run")
    raw = v.get("mismatches") or []
    if not isinstance(raw, (list, tuple)):
        raw = [raw]
    mismatches = []
    for m in raw[:100]:
        if isinstance(m, dict):
            row = {k: _text(m.get(k), 600) for k in ("claim", "paper_value", "rerun_value", "where")}
        else:
            row = {"claim": _text(m, 600), "paper_value": "", "rerun_value": "", "where": ""}
        if any(row.values()):
            mismatches.append(row)

    def count(key: str) -> int:
        try:
            return max(0, int(_num(v.get(key, 0) or 0, f"reproduction.{key}")))
        except MalformedReview:
            return 0
    runs, compared_ = min(count("runs_rerun"), 10 ** 6), min(count("compared"), 10 ** 6)
    if mismatches:
        status = "fail"
    elif status == "pass" and (runs == 0 or compared_ == 0):     # nothing was run, or nothing compared: nothing was reproduced
        status = "not_run"
    return {"status": status, "runs_rerun": runs, "compared": max(compared_, len(mismatches)), "mismatches": mismatches,
            "notes": _text(v.get("notes"), 2000), "required": bool(required)}


def normalize_review(raw, reviewer, round: int) -> dict:
    """Validate a reviewer's raw output and return the review in the venue's shape. Scores are
    rounded and clamped to 1-10, the overall score to 1-10 (one decimal), confidence to 1-5. Raises
    `MalformedReview` when a score, the recommendation, the summary or the number check is missing.

    Who wrote the review comes from `reviewer` (the backend that was called), never from the reply."""
    if not isinstance(raw, dict):
        raise MalformedReview("the review is not a JSON object")
    ident = reviewer_identity(reviewer)
    backend = raw.get("_backend") if isinstance(raw.get("_backend"), dict) else {}
    given = raw.get("scores")
    if not isinstance(given, dict):
        raise MalformedReview("scores are missing")
    by_name = {re.sub(r"[\s\-]+", "_", str(k).strip().lower()): v for k, v in given.items()}
    by_name.setdefault("contribution", by_name.get("actual_contribution"))
    scores = {}
    for c in CRITERIA:
        if by_name.get(c) is None:
            raise MalformedReview(f"the score for {c} is missing")
        scores[c] = int(_clamp(math.floor(_num(by_name[c], f"the score for {c}") + 0.5), 1, 10))
    if raw.get("overall") is None:      # derived, not invented: the mean of the reviewer's own criterion scores
        overall = sum(scores.values()) / len(scores)
    else:
        overall = _num(raw["overall"], "the overall score")
    overall = round_to(_clamp(overall, 1.0, 10.0), 1)      # `round` is this function's argument
    rec = clean_recommendation(raw.get("recommendation"))
    if rec is None:
        raise MalformedReview(f"recommendation must be one of {', '.join(RECOMMENDATIONS)}")
    try:
        confidence = int(_clamp(math.floor(_num(raw.get("confidence"), "confidence") + 0.5), 1, 5))
    except MalformedReview:
        confidence = 3
    summary = _text(raw.get("summary"), 8000)
    if not summary:
        raise MalformedReview("the summary is missing")
    raw = {**raw, **{k: [blind.scrub_prose(x) if isinstance(x, str) else x for x in raw[k]] for k in
                     ("strengths", "weaknesses", "questions", "required_changes") if isinstance(raw.get(k), list)}}
    summary = blind.scrub_prose(summary)
    out = {"reviewer": ident, "round": int(round), "scores": scores, "overall": overall, "confidence": confidence,
           "recommendation": rec, "summary": summary, "strengths": _items(raw.get("strengths")),
           "weaknesses": _items(raw.get("weaknesses")), "questions": _items(raw.get("questions")),
           "required_changes": _items(raw.get("required_changes")), "number_check": _number_check(raw.get("number_check")),
           "reproduction": _reproduction(raw.get("reproduction"), bool(backend.get("runs_code"))),
           "created": now_iso()}
    for part in ("number_check", "reproduction"):       # the reviewer's own words: no tool names, no host paths
        blind._blind_text_fields({part: out[part]}, {})
    return out


def round_to(x: float, digits: int) -> float:
    return float(f"{x:.{digits}f}")


def normalize_meta_review(raw, chair, round: int) -> dict:
    """The area chair's output in the venue's shape: {"chair", "round", "recommendation", "text",
    "reasons", "required_changes", "created"}."""
    if not isinstance(raw, dict):
        raise MalformedReview("the meta-review is not a JSON object")
    ident = reviewer_identity(chair, chair=True)
    rec = clean_recommendation(raw.get("recommendation"))
    if rec is None:
        raise MalformedReview(f"the area chair's recommendation must be one of {', '.join(RECOMMENDATIONS)}")
    text = blind.scrub_prose(_text(raw.get("text") or raw.get("meta_review"), 12000))
    if not text:
        raise MalformedReview("the meta-review text is missing")
    raw = {**raw, **{k: [blind.scrub_prose(x) if isinstance(x, str) else x for x in raw[k]] for k in
                     ("reasons", "required_changes") if isinstance(raw.get(k), list)}}
    return {"chair": ident, "round": int(round), "recommendation": rec, "text": text, "reasons": _items(raw.get("reasons")),
            "required_changes": _items(raw.get("required_changes")), "created": now_iso()}


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def review_schema(final_round: bool = False) -> dict:
    """JSON Schema of a reviewer's reply, for backends that can constrain the output (every property
    required, no extras: the strict form). Ranges are not in the schema; `normalize_review` clamps."""
    strings = {"type": "array", "items": {"type": "string"}}
    recs = ["accept", "reject"] if final_round else list(RECOMMENDATIONS)
    return _obj({
        "scores": _obj({c: {"type": "integer"} for c in CRITERIA}),
        "overall": {"type": "number"}, "confidence": {"type": "integer"},
        "recommendation": {"type": "string", "enum": recs},
        "summary": {"type": "string"}, "strengths": strings, "weaknesses": strings, "questions": strings,
        "required_changes": strings,
        "number_check": _obj({"status": {"type": "string", "enum": ["pass", "fail"]}, "checked": {"type": "integer"},
                              "mismatches": {"type": "array", "items": _obj({k: {"type": "string"} for k in
                                                                              ("claim", "paper_value", "log_value", "where")})}}),
        "reproduction": _obj({"status": {"type": "string", "enum": ["pass", "fail", "not_run"]}, "runs_rerun": {"type": "integer"},
                              "compared": {"type": "integer"},
                              "mismatches": {"type": "array", "items": _obj({k: {"type": "string"} for k in
                                                                              ("claim", "paper_value", "rerun_value", "where")})},
                              "notes": {"type": "string"}})})


def meta_schema(final_round: bool = False) -> dict:
    strings = {"type": "array", "items": {"type": "string"}}
    recs = ["accept", "reject"] if final_round else list(RECOMMENDATIONS)
    return _obj({"recommendation": {"type": "string", "enum": recs}, "meta_review": {"type": "string"},
                 "reasons": strings, "required_changes": strings})


# ============================================================================= the decision rule
def combine(rule_decision: str, chair_recommendation: str | None, *, final_round: bool = False) -> str:
    """The round's decision from the rule's outcome and the area chair's recommendation: the stricter
    of the two. The chair can turn accept into revise or reject, and revise into reject; it can never
    lift a decision. A final round has no revise: there, anything short of accept is reject."""
    if rule_decision not in STRICTNESS:
        raise ReviewError(f"unknown decision {rule_decision!r}")
    chair = clean_recommendation(chair_recommendation)
    out = chair if chair is not None and STRICTNESS[chair] > STRICTNESS[rule_decision] else rule_decision
    return "reject" if final_round and out == "revise" else out


def _mean(xs: list[float]) -> float:
    return round_to(sum(xs) / len(xs), 2)      # two decimals: what is published is exactly what was compared


def decide(reviews: list[dict], *, final_round: bool, integrity_ok: bool, settings=None, chair_recommendation: str | None = None,
           round: int | None = None, traced: int = 0) -> dict:
    """The decision of a review round.

    Accept needs all of: mean overall >= the acceptance threshold; every criterion's panel mean >= the
    criterion floor and soundness >= the soundness floor; no reviewer's number check failed; when the
    paper reports numbers (`traced` > 0, the count from the platform's integrity report), every
    reviewer actually compared some of them with the logs (`number_check.checked` > 0); no reviewer's
    reproduction check failed and, when the paper reports numbers, every reviewer that can run code ran
    the study's code again and at least one reviewer did (`reproduction`); the platform's own integrity
    check passed (`integrity_ok`); at least `min_reviews` reviews.
    Otherwise: in the final round, reject; before it, revise when the mean overall reaches the revise
    floor, else reject. The area chair's recommendation can only make this stricter (`combine`).

    That is the rule "full". Under `accept_rule` "checks" the criterion floors are not asked for, and under
    "overall" neither are the checks: the mean overall score and the number of reviews decide. What a looser
    rule does not ask for is still found and still written into the reasons, as a note; and under a looser
    rule the area chair's recommendation is on the record without changing the outcome.

    `final` says whether the paper's review ends here: an accept always does; revise and reject do
    only in the final round (before it, the paper waits for a person's direction or a withdrawal)."""
    st = review_settings(settings)
    if not reviews:
        raise ReviewError("there are no valid reviews: no decision can be made")
    n = len(reviews)
    mean_overall = _mean([float(r["overall"]) for r in reviews])
    criterion_means = {c: _mean([float(r["scores"][c]) for r in reviews]) for c in CRITERIA}
    blockers: list[str] = []
    floors: list[str] = []          # what "full" alone asks for
    checks: list[str] = []          # what "full" and "checks" ask for
    if n < st.min_reviews:
        blockers.append(f"too few reviews: {n} valid review{'s' if n != 1 else ''}, the venue requires at least {st.min_reviews}")
    if mean_overall < st.accept_threshold:
        blockers.append(f"mean overall score {mean_overall:.2f} is below the acceptance threshold {st.accept_threshold:g}")
    for c in CRITERIA:
        if criterion_means[c] < st.floor(c):
            floors.append(f"{c}: panel mean {criterion_means[c]:.2f} is below its floor {st.floor(c):g}")
    failed = [r for r in reviews if r["number_check"]["status"] != "pass"]
    if failed:
        who = ", ".join(_seat_name(r) for r in failed)
        count = sum(len(r["number_check"]["mismatches"]) for r in failed)
        checks.append(f"number check failed: {who} found numbers in the paper that do not match the logs"
                        + (f" ({count} listed)" if count else ""))
    unchecked = [r for r in reviews if r not in failed and int(r["number_check"].get("checked") or 0) == 0] if traced > 0 else []
    if unchecked:
        checks.append(f"number check not done: {', '.join(_seat_name(r) for r in unchecked)} compared none of the paper's "
                        f"{traced} reported numbers with the logs")
    repro = [r.get("reproduction") or {"status": "not_run", "mismatches": [], "required": False} for r in reviews]
    not_reproduced = [r for r, p in zip(reviews, repro) if p["status"] == "fail"]
    if not_reproduced:
        count = sum(len((r.get("reproduction") or {}).get("mismatches") or []) for r in not_reproduced)
        checks.append(f"reproduction failed: {', '.join(_seat_name(r) for r in not_reproduced)} ran the code again and the "
                        "results did not reproduce within the reported error" + (f" ({count} listed)" if count else ""))
    not_rerun = [r for r, p in zip(reviews, repro) if p["status"] == "not_run" and p.get("required")] if traced > 0 else []
    if not_rerun:
        checks.append(f"reproduction not done: {', '.join(_seat_name(r) for r in not_rerun)} did not run the study's code again")
    elif traced > 0 and not any(p["status"] in ("pass", "fail") for p in repro):
        checks.append("reproduction not done: no reviewer on this panel ran the study's code again")
    if not integrity_ok:
        checks.append("integrity check failed: the platform's deterministic check of the paper's numbers against the run "
                        "registry did not pass, or was never run on this version")

    asked = {"full": floors + checks, "checks": checks, "overall": []}[st.accept_rule]
    notes = [x for x in floors + checks if x not in asked]
    blockers += asked
    reasons = list(blockers)
    if not blockers:
        rule = "accept"
        met = f"mean overall score {mean_overall:.2f} meets the acceptance threshold {st.accept_threshold:g}"
        reasons.append(met + {"full": f"; every criterion is at or above its floor; all {n} number checks, the reproduction checks and "
                                      "the platform's integrity check passed",
                              "checks": f"; all {n} number checks, the reproduction checks and the platform's integrity check passed",
                              "overall": ", which is what this venue's rule asks for"}[st.accept_rule])
    elif final_round:
        rule = "reject"
        reasons.append("final round: a paper that does not meet every acceptance condition is rejected")
    elif mean_overall >= st.revise_floor:
        rule = "revise"
        reasons.append(f"mean overall score {mean_overall:.2f} reaches the revise floor {st.revise_floor:g}: a revision is "
                       "requested")
    else:
        rule = "reject"
        reasons.append(f"mean overall score {mean_overall:.2f} is below the revise floor {st.revise_floor:g}: rejected in this "
                       "round; the paper may be revised once, as a person directs, before the final decision")

    reasons += [f"noted, and not part of this venue's acceptance rule: {x}" for x in notes]

    chair = clean_recommendation(chair_recommendation)
    decision = combine(rule, chair, final_round=final_round) if st.accept_rule == "full" else rule
    if chair is not None and st.accept_rule != "full":
        if STRICTNESS[chair] != STRICTNESS[rule]:
            reasons.append(f"the area chair recommended {chair}; under this venue's rule the panel's scores decide, so the decision is {rule}")
    elif chair is not None and decision != rule:
        reasons.append(f"the area chair recommended {chair}, which is stricter than the rule's outcome ({rule}): the decision is {decision}")
    elif chair is not None and STRICTNESS[chair] < STRICTNESS[rule]:
        reasons.append(f"the area chair recommended {chair}; the chair cannot be more lenient than the rule, so the decision stays {rule}")
    return {"round": int(round if round is not None else reviews[0].get("round", 1)), "decision": decision, "rule_decision": rule,
            "chair_recommendation": chair, "mean_overall": mean_overall, "criterion_means": criterion_means,
            "thresholds": st.thresholds(), "accept_rule": st.accept_rule, "reasons": reasons, "final": decision == "accept" or bool(final_round),
            "final_round": bool(final_round), "n_reviews": n, "integrity_ok": bool(integrity_ok), "traced": int(traced),
            "number_check_failed": [_seat_name(r) for r in failed],
            "number_check_not_done": [_seat_name(r) for r in unchecked],
            "reproduction_failed": [_seat_name(r) for r in not_reproduced],
            "reproduction_not_done": [_seat_name(r) for r in not_rerun]}


# ============================================================================= materials
PRIVATE = ("results/logs/agent.jsonl",)     # the author agent's raw transcript: never shown, never published
# never copied for a reviewer: the repository itself, and files a coding agent reads as instructions (a submission must
# not be able to instruct its reviewers through them)
AGENT_CONFIG = {".git", ".claude", ".codex", ".cursor", ".gemini", ".windsurf", ".github", ".mcp.json", ".cursorrules", ".windsurfrules"}
_AGENT_FILE_RE = re.compile(r"(?:claude|agents|gemini|copilot-instructions)(?:\.[a-z0-9_-]+)*\.md", re.IGNORECASE)


def agent_config(parts) -> bool:
    """Whether a path names something a coding agent would read as instructions (CLAUDE.md, CLAUDE.local.md,
    AGENTS.override.md, .claude/, .cursor/ ...), at any depth and in any letter case."""
    return any(part.lower() in AGENT_CONFIG or _AGENT_FILE_RE.fullmatch(part) for part in parts)
SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", ".beads"}
MAX_FILE_BYTES = 50 * 1024 * 1024
SECTION_ORDER = ["title", "abstract", "keywords", "introduction", "related", "method", "setup", "results", "ablations",
                 "limitations", "conclusion"]


@dataclass
class Materials:
    """What the reviewers see: `root` holds a read-only copy of the submission (paper/main.pdf,
    paper/sections/*.tex, results/runs.jsonl, results/tables/, results/logs/, method/, BRIEF.md, and
    paper/number_trace.json and results/integrity_report.json when the study has them)."""
    root: Path
    title: str = ""
    abstract: str = ""
    field: str = ""
    integrity: dict = dc_field(default_factory=dict)   # the platform's deterministic check: {"ok": bool, "summary": str, ...}
    venue: str = "this venue"
    commit: str | None = None                       # the commit of the study repository that was copied
    inputs: str | None = None                       # the study's untracked input data (its workspace's data/), for reruns
    files: list[str] = dc_field(default_factory=list)
    skipped: list[str] = dc_field(default_factory=list)
    digest: str = ""                                # sha256 over the copy; `materials_unchanged` compares against it

    def path(self, rel: str) -> Path:
        return Path(self.root) / rel

    def read(self, rel: str, limit: int | None = None) -> str:
        p = self.path(rel)
        if not p.is_file():
            return ""
        text = p.read_text(errors="replace")
        return text if limit is None else clip(text, limit)

    def sections(self) -> list[str]:
        """paper/sections/*.tex in reading order (relative paths)."""
        d = self.path("paper/sections")
        names = sorted(p.stem for p in d.glob("*.tex")) if d.is_dir() else []
        ordered = [n for n in SECTION_ORDER if n in names] + [n for n in names if n not in SECTION_ORDER and n != "author"]
        return [f"paper/sections/{n}.tex" for n in ordered]


def clip(text: str, limit: int) -> str:
    """`text`, cut to `limit` characters with a note that says how much is missing."""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n[... truncated: {limit} of {len(text)} characters shown ...]"


def _detex(s: str) -> str:
    """LaTeX fragment -> plain text, enough for a title or an abstract in a prompt."""
    s = "\n".join(re.split(r"(?<!\\)%", line, maxsplit=1)[0] for line in (s or "").splitlines())
    s = re.sub(r"\\(?:cite[tp]?|ref|eqref|label)\*?(?:\[[^\]]*\])?\{[^}]*\}", "", s)
    s = re.sub(r"\\[a-zA-Z]+\*?\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\([&%$#_{}])", r"\1", s).replace("~", " ")
    s = re.sub(r"\\[a-zA-Z]+\*?", "", s)
    return re.sub(r"\s+([.,;:])", r"\1", " ".join(re.sub(r"[{}$]", "", s).split()))


def _git(ws: Path, *args: str) -> subprocess.CompletedProcess:
    # the study repository's own config is agent-writable: it must not choose a program for the platform to run
    from .github import study_git           # the one hardened way the platform calls git on a study (bytes out: archives);
    return study_git(list(args), ws)        # in the container: as the study's user (rhweb/github.py)


def _tracked(ws: Path) -> list[str] | None:
    if not (ws / ".git").exists():
        return None
    try:
        r = _git(ws, "ls-files", "-z")
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return [p for p in r.stdout.decode("utf-8", "surrogateescape").split("\0") if p]


def _walk(ws: Path) -> list[str]:
    out = []
    for dirpath, dirs, names in os.walk(ws):
        rel_dir = Path(dirpath).relative_to(ws)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and (rel_dir / d).as_posix() not in ("data", "results/raw"))
        out += [(rel_dir / n).as_posix() for n in sorted(names) if n != ".DS_Store" and not n.endswith(".pyc")]
    return out


def tree_digest(root: Path) -> str:
    """sha256 over every file under `root` (relative path and content), in a fixed order."""
    h = hashlib.sha256()
    root = Path(root)
    for dirpath, dirs, names in os.walk(root):
        dirs.sort()
        for n in sorted(names):
            p = Path(dirpath) / n
            h.update(p.relative_to(root).as_posix().encode() + b"\0")
            if p.is_symlink():
                h.update(b"symlink:" + os.readlink(p).encode())
            else:
                with p.open("rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        h.update(chunk)
            h.update(b"\0")
    return h.hexdigest()


def prepare_materials(workspace, dest, *, title: str | None = None, abstract: str | None = None, field: str = "",
                      integrity: dict | None = None, venue: str = "this venue", readonly: bool = True) -> Materials:
    """Copy the submission for review: the tracked files of the study repository (`git ls-files`; a
    plain copy when the workspace is not a repository) into `dest`, which must be new or empty.
    Untracked and ignored files, the author agent's transcript, symlinks and anything that resolves
    outside the workspace are left out. The copy is made read-only; nothing a reviewer does in it can
    reach the study."""
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise ReviewError("the study workspace does not exist")
    dest = _new_dir(dest)
    if dest == ws or ws in dest.parents:
        raise ReviewError("the review copy cannot live inside the study workspace")
    tracked = _tracked(ws)
    commit = None
    if tracked is not None:
        try:
            r = _git(ws, "rev-parse", "HEAD")
            commit = r.stdout.decode().strip() or None if r.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            commit = None
    files, skipped = [], []
    for rel in (tracked if tracked is not None else _walk(ws)):
        src = ws / rel
        parts = Path(rel).parts
        if Path(rel).is_absolute() or ".." in parts or agent_config(parts) or rel in PRIVATE:
            continue
        if src.is_symlink() or not src.is_file():       # a tracked symlink could point at any file of this machine
            if src.is_symlink():
                skipped.append(f"{rel} (symbolic link)")
            continue
        if ws not in src.resolve().parents:
            skipped.append(f"{rel} (outside the study)")
            continue
        if src.stat().st_size > MAX_FILE_BYTES:
            skipped.append(f"{rel} (larger than {MAX_FILE_BYTES // (1024 * 1024)} MB)")
            continue
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out)
        files.append(rel)
    return _materials(dest, files, skipped, commit=commit, title=title, abstract=abstract, field=field, integrity=integrity,
                      venue=venue, readonly=readonly)


def materials_from_snapshot(tarball, dest, *, commit: str | None = None, title: str | None = None, abstract: str | None = None,
                            field: str = "", integrity: dict | None = None, venue: str = "this venue", readonly: bool = True) -> Materials:
    """The review copy from a source snapshot (the `source.tar.gz` stored when a version was submitted:
    exactly what was submitted, whatever happened to the workspace since). Only regular files are
    taken; links, devices, absolute paths and paths that climb out of `dest` are left out."""
    import tarfile
    tarball = Path(tarball)
    if not tarball.is_file():
        raise ReviewError("the submitted version has no source snapshot to review")
    dest = _new_dir(dest)
    files, skipped = [], []
    try:
        with tarfile.open(tarball, "r:*") as tf:
            for member in tf:
                rel = member.name.lstrip("./") if member.name.startswith("./") else member.name
                parts = Path(rel).parts
                if not rel or Path(rel).is_absolute() or ".." in parts or agent_config(parts) or rel in PRIVATE:
                    continue
                if not member.isfile():
                    if not member.isdir():
                        skipped.append(f"{rel} (not a regular file)")
                    continue
                if member.size > MAX_FILE_BYTES:
                    skipped.append(f"{rel} (larger than {MAX_FILE_BYTES // (1024 * 1024)} MB)")
                    continue
                out = dest / rel
                if dest not in out.resolve().parents:
                    continue
                src = tf.extractfile(member)
                if src is None:
                    continue
                out.parent.mkdir(parents=True, exist_ok=True)
                with out.open("wb") as f:
                    shutil.copyfileobj(src, f)
                files.append(rel)
    except (tarfile.TarError, OSError) as e:
        raise ReviewError(f"the source snapshot could not be read: {str(e)[:200]}") from e
    return _materials(dest, files, skipped, commit=commit, title=title, abstract=abstract, field=field, integrity=integrity,
                      venue=venue, readonly=readonly)


def _new_dir(dest) -> Path:
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise ReviewError("the review copy must be made in a new, empty directory")
    dest.mkdir(parents=True, exist_ok=True)
    return dest.resolve()


def _materials(dest: Path, files: list[str], skipped: list[str], *, commit, title, abstract, field, integrity, venue, readonly) -> Materials:
    m = Materials(root=dest, field=field, venue=venue, commit=commit, files=sorted(files), skipped=skipped)
    m.title = title if title is not None else _detex(m.read("paper/sections/title.tex"))
    m.abstract = abstract if abstract is not None else _detex(m.read("paper/sections/abstract.tex"))
    if integrity is not None:
        m.integrity = dict(integrity)
    else:
        try:
            rep = json.loads(m.read("results/integrity_report.json") or "{}")
            m.integrity = rep if isinstance(rep, dict) else {}
        except ValueError:
            m.integrity = {}
    m.digest = tree_digest(dest)
    if readonly:
        _set_mode(dest, writable=False)
    return m


def _set_mode(root: Path, *, writable: bool) -> None:
    for dirpath, dirs, names in os.walk(root, topdown=writable):
        if writable:
            os.chmod(dirpath, 0o755)        # top-down: a directory must be opened before its children are reached
        for n in names:
            p = os.path.join(dirpath, n)
            if not os.path.islink(p):
                os.chmod(p, 0o644 if writable else 0o444)
        if not writable:
            os.chmod(dirpath, 0o555)        # bottom-up


def materials_unchanged(materials: Materials) -> bool:
    """True when the review copy still is what `prepare_materials` made (always True for materials
    that carry no digest)."""
    return not materials.digest or tree_digest(Path(materials.root)) == materials.digest


def discard_materials(materials) -> None:
    """Remove a review copy (it is read-only, so a plain rmtree would fail)."""
    root = Path(materials.root if isinstance(materials, Materials) else materials)
    if root.is_dir():
        _set_mode(root, writable=True)
        shutil.rmtree(root, ignore_errors=True)


def inline_materials(materials: Materials, budget: int = 120_000) -> str:
    """The submission as text, for a reviewer that has no file access: the brief, the paper's
    sections, the result tables, the number trace, the integrity report and the head of the run
    registry. Every cut is marked, and files left out are listed, so the reviewer knows what it did
    not see."""
    plan: list[tuple[str, int]] = [("BRIEF.md", 6000)]
    plan += [(s, 20000) for s in materials.sections()]
    tables = materials.path("results/tables")
    plan += [(f"results/tables/{p.name}", 12000) for p in sorted(tables.glob("*.md"))] if tables.is_dir() else []
    plan += [("paper/number_trace.json", 20000), ("results/integrity_report.json", 12000), ("results/runs.jsonl", 30000)]
    parts, left, omitted = [], budget, []
    for rel, cap in plan:
        text = materials.read(rel)
        if not text.strip():
            continue
        if left < 500:
            omitted.append(rel)
            continue
        body = clip(text, min(cap, left))
        if rel.endswith("runs.jsonl") and len(body) < len(text):
            body += f"\n[the registry has {text.count(chr(10)) + (not text.endswith(chr(10)))} rows in total]"
        parts.append(f'<file path="{rel}">\n{body}\n</file>')
        left -= len(body)
    if omitted:
        parts.append("Left out for length: " + ", ".join(omitted))
    return "\n\n".join(parts)


# ============================================================================= prompts
def fill_prompt(name: str, **values) -> str:
    """A prompt file with its `{{name}}` placeholders filled. One pass, so text that is filled in (a
    human's direction, a review) is never read as a placeholder; a placeholder with no value is an error."""
    template = (PROMPTS / name).read_text()
    missing = sorted(set(re.findall(r"\{\{([a-z_]+)\}\}", template)) - set(values))
    if missing:
        raise ReviewError(f"prompt {name}: no value for {', '.join(missing)}")
    return re.sub(r"\{\{([a-z_]+)\}\}", lambda m: str(values[m.group(1)]), template)


def rubric_text() -> str:
    lines = ["Each criterion is scored with an integer from 1 to 10. On every criterion:"]
    lines += [f"  {band}: {meaning}" for band, meaning in SCALE]
    for c in CRITERIA:
        lines += ["", f"### {c}", RUBRIC[c]["question"]]
        lines += [f"  {band}: {text}" for band, text in RUBRIC[c]["anchors"]]
    lines += ["", "Confidence (1-5): " + "; ".join(f"{n} = {text}" for n, text in CONFIDENCE) + "."]
    return "\n".join(lines)


def rule_text(st: ReviewSettings) -> str:
    tail = (f"Otherwise, before the final round, the outcome is 'revise' when the mean "
            f"overall is at least {st.revise_floor:g} and 'reject' below that; either way the paper gets one revision, carried out "
            f"as a person directs, and then the final round. In the final round a paper that does not meet every condition is "
            f"rejected.")
    score = f"the mean of the panel's overall scores is at least {st.accept_threshold:g}"
    checks = (f"no reviewer's number check failed, and every reviewer actually compared the paper's numbers with the logs (a review "
              f"that checked none, when the paper reports numbers, blocks acceptance); no reviewer's reproduction check failed, and "
              f"every reviewer that can run code ran the study's code again and compared the results with the paper within the "
              f"reported error (a reviewer that could and did not blocks acceptance, and so does a panel on which nobody ran the "
              f"code); the platform's own integrity check passed")
    if st.accept_rule == "overall":
        return (f"A paper is accepted when {score} and at least {st.min_reviews} reviews were returned. The criterion scores, the number "
                f"checks, the reproduction checks and the platform's integrity check do not decide by themselves: they are published with the decision, so let your "
                f"overall score carry what you found in them. {tail}")
    floors = (f"the panel mean of every criterion is at least {st.criterion_floor:g}, and of soundness at least {st.floor('soundness'):g}; "
              if st.accept_rule == "full" else "")
    return (f"A paper is accepted only if all of these hold: {score}; {floors}{checks}; at "
            f"least {st.min_reviews} reviews were returned. {tail}")


CHAIR_STRICTER = (
    "You cannot make the outcome more lenient than the rule: if the rule says revise or reject, a\n"
    "recommendation of accept from you changes nothing. You can make it stricter. Recommend a stricter\n"
    "outcome only for a reason you can state and that a reader can check, for example: the reviews\n"
    "missed a flaw that you verified in the paper or the logs; a reviewer's high score rests on a claim\n"
    "that another reviewer showed to be wrong; the paper is a small reproduction of a known effect and\n"
    "the scores for novelty or significance do not reflect that; the reviews agree only because none of\n"
    "them checked the point that matters. Do not go stricter merely because one reviewer was harsher\n"
    "than the others.")


def chair_text(st: ReviewSettings, to_chair: bool = False) -> str:
    """What the area chair's recommendation does to the outcome, as told to a reviewer or to the chair."""
    if st.accept_rule == "full":
        return CHAIR_STRICTER if to_chair else "The area chair can make the outcome stricter than this rule but not more lenient."
    if to_chair:
        return ("Under this venue's rule the panel's scores decide: your recommendation is published beside the decision and does\n"
                "not change it. Give the recommendation you can defend from the paper and the logs, and say plainly where you\n"
                "would be stricter than the rule and why, in terms a reader can check.")
    return "The area chair's recommendation is published beside the decision and does not change it."


def integrity_text(integrity: dict | None) -> str:
    if not integrity:
        return "The platform's integrity check has no result for this submission."
    ok = integrity_passed(integrity)
    lines = [f"The platform's deterministic check of the paper's numbers against the run registry: {'passed' if ok else 'FAILED'}."]
    if integrity.get("summary"):
        lines.append(_text(integrity["summary"], 2000))
    if integrity.get("traced") is not None:
        lines.append(f"Numbers in the paper traced to a logged run: {integrity.get('traced')}.")
    if integrity.get("note"):
        lines.append(_text(integrity["note"], 600))
    rerun = [r for r in integrity.get("reexecuted") or [] if isinstance(r, dict)]
    if rerun:
        checked = [r for r in rerun if not r.get("skipped")]
        bad = [r for r in checked if r.get("match") is not True]
        lines.append(f"Logged values compared by the platform by running the recorded command again: {len(checked)}, of which "
                     f"{len(bad)} did not reproduce" + (": " + clip(json.dumps(bad, ensure_ascii=False), 3000) if bad else ".")
                     + (f" {len(rerun) - len(checked)} more were NOT compared because the author declared their metric "
                        "non-deterministic." if len(rerun) > len(checked) else ""))
    loose = [str(m)[:80] for m in integrity.get("nondeterministic_metrics") or []][:40]
    if loose:
        lines.append("Metrics the author declared non-deterministic (the platform does not confirm them by re-execution; only "
                     "wall-clock time and throughput may be declared this way): " + ", ".join(loose) + ". If any of these is a "
                     "result the paper reports as a finding, your number check must FAIL and you must say so.")
    if integrity.get("error"):
        lines.append(_text(integrity["error"], 600))
    if integrity.get("waived_run_problems"):
        w = integrity.get("waiver") if isinstance(integrity.get("waiver"), dict) else {}
        lines.append(f"NOT checked: the platform's owner ({_text(w.get('approved_by') or 'unnamed', 80)}) waived the run-record check for "
                     f"{len(integrity['waived_run_problems'])} run record(s) that do not check out (reason given: "
                     f"{_text(w.get('reason') or 'none', 600)}). The check's result does not cover them. A record with status "
                     "\"superseded\" is not used for the paper's numbers; a record with status \"ok\" may be: if a reported "
                     "result rests on one, treat that result as unverified and say so. The records: "
                     + clip(json.dumps(integrity["waived_run_problems"], ensure_ascii=False), 3000))
    for key, label in (("untraced", "numbers in the paper that no logged run supports"), ("run_problems", "problems in the run registry"),
                       ("hand_logged", "runs logged by hand, not produced by a recorded command"),
                       ("constants", "setup constants the author declared (not results; check that none of them is one)"),
                       ("mismatches", "mismatches"),
                       ("unsupported_numbers", "unsupported numbers"), ("reasons", "reasons"), ("fails", "failures")):
        if integrity.get(key):
            lines.append(f"{label}: " + clip(json.dumps(integrity[key], ensure_ascii=False), 3000))
    return "\n".join(lines)


def integrity_traced(integrity) -> int:
    """How many numbers of the paper the platform traced to logged runs (0 when it has no report)."""
    try:
        return max(0, int((integrity or {}).get("traced") or 0)) if isinstance(integrity, dict) else 0
    except (TypeError, ValueError):
        return 0


def integrity_passed(integrity) -> bool:
    """Whether the platform's integrity result is a pass. Anything that is not a clear pass is a
    failure: a missing result, or a dict without `ok` / `passed`."""
    if isinstance(integrity, bool):
        return integrity
    if isinstance(integrity, dict):
        v = integrity.get("ok", integrity.get("passed"))
        return v is True
    return False


def reproduction_label(rp: dict | None) -> str:
    """One line for a review's reproduction check (also for the public page)."""
    if not rp:
        return "not part of this review (it was written before reviewers ran the code again)"
    if rp["status"] == "not_run":
        return "not run" + ("" if rp.get("required") else " (this reviewer cannot run code)")
    runs, n, bad = rp["runs_rerun"], rp["compared"], len(rp["mismatches"])
    return (f"{'passed' if rp['status'] == 'pass' else 'failed'} ({runs} run{'' if runs == 1 else 's'} executed again, {n} "
            f"value{'' if n == 1 else 's'} compared with the paper, {bad} outside the reported error)")


def render_review_md(review: dict, heading: str = "###") -> str:
    """One review as markdown (for prompts, the study repository and the public record)."""
    who = review["reviewer"]
    slot = f"Reviewer {review['slot']}" if review.get("slot") else (who.get("label") or "Reviewer")
    nc = review["number_check"]
    lines = [f"{heading} {slot} (round {review['round']})",
             "Scores: " + ", ".join(f"{c} {review['scores'][c]}" for c in CRITERIA)
             + f". Overall {review['overall']:g}, confidence {review['confidence']}, recommendation: {review['recommendation']}.",
             f"Number check: {nc['status']} ({nc['checked']} numbers checked, {len(nc['mismatches'])} mismatches)."]
    for m in nc["mismatches"]:
        lines.append(f"- mismatch: {m['claim']} | paper: {m['paper_value']} | logs: {m['log_value']} | where: {m['where']}")
    rp = review.get("reproduction")
    if rp:                                  # reviews written before the venue asked for it carry none
        lines.append(f"Reproduction check: {reproduction_label(rp)}.")
        for m in rp["mismatches"]:
            lines.append(f"- not reproduced: {m['claim']} | paper: {m['paper_value']} | rerun: {m['rerun_value']} | where: {m['where']}")
        if rp.get("notes"):
            lines.append(f"- reviewer's note on the reruns: {rp['notes']}")
    lines += ["", "Summary: " + review["summary"]]
    for key, head in (("strengths", "Strengths"), ("weaknesses", "Weaknesses"), ("questions", "Questions"),
                      ("required_changes", "Required changes")):
        if review.get(key):
            lines += ["", f"{head}:"] + [f"- {x}" for x in review[key]]
    return "\n".join(lines)


def render_meta_md(meta: dict | None, decision: dict | None = None, heading: str = "###") -> str:
    lines = []
    if meta and meta.get("text"):
        lines += [f"{heading} Meta-review by the area chair, round {meta['round']}",
                  f"Recommendation: {meta['recommendation']}.", "", meta["text"]]
        if meta.get("required_changes"):
            lines += ["", "Required changes:"] + [f"- {x}" for x in meta["required_changes"]]
    if decision:
        lines += ["", f"{heading} Decision of round {decision['round']}: {decision['decision']}",
                  f"Mean overall {decision['mean_overall']:.2f}. Criterion means: "
                  + ", ".join(f"{c} {decision['criterion_means'][c]:.2f}" for c in CRITERIA) + "."]
        lines += [f"- {r}" for r in decision["reasons"]]
    return "\n".join(lines).strip()


def _seat_name(review: dict) -> str:
    """How a review is named everywhere: its seat."""
    return f"Reviewer {review['slot']}" if review.get("slot") else str((review.get("reviewer") or {}).get("label") or "Reviewer")


def _same_reviewer(review: dict, ident: dict | None, slot: int | None) -> bool:
    if not ident:
        return False
    if slot is not None and review.get("slot") is not None:        # a seat is its number: the record holds nothing else about it
        return review["slot"] == slot
    return (review.get("reviewer") or {}).get("label") == ident.get("label")


def round_context(round: int, final_round: bool, previous: dict | None, reviewer: dict | None = None, slot: int | None = None) -> str:
    """What a reviewer or the chair is told about where the paper stands in the process."""
    last = ("This is the final round: the outcome is accept or reject, and your recommendation must be one of those two."
            if final_round else
            "One revision round may follow this one, and then the final decision: recommend accept, revise or reject.")
    if not previous:
        return f"This is review round {round}, the first review of this paper. {last}"
    lines = [f"This is review round {round}: the paper was reviewed before, was not accepted, and has been revised. {last}", "",
             "After the previous round the author read the reviews and wrote a direction for the revision. "
             "The revision was permitted to do only what that direction says: nothing else was changed. "
             "Below are the previous round's reviews and meta-review, the author's direction, and the response letter.", "",
             "Judge the paper as it now stands, against the same bar as before. For every required change of the previous round, "
             "check in the paper and in the logs whether it was actually done; the response letter is a claim, not evidence. Every "
             "new number must come from a new run in results/runs.jsonl. A point the direction did not cover was left as it was on "
             "purpose: it still counts against the paper if it still applies. If the revision changed what the paper claims beyond "
             "what the direction asked for, say so.", "",
             "## Previous round: reviews"]
    for r in previous.get("reviews") or []:
        mine = " (this is your own review from the previous round)" if _same_reviewer(r, reviewer, slot) else ""
        lines += ["", clip(render_review_md(r), 9000) + mine]
    meta = render_meta_md(previous.get("meta_review"), previous.get("decision"))
    if meta:
        lines += ["", "## Previous round: meta-review and decision", "", clip(meta, 9000)]
    def quoted(text: str) -> str:           # what a person or the author wrote stays inside its tags: it cannot close them and speak as the venue
        return re.sub(r"<\s*/?\s*(direction|response)\b[^>]*>", "[tag removed]", text, flags=re.IGNORECASE)

    lines += ["", "## The author's direction for the revision", "<direction>",
              quoted(clip(str(previous.get("direction") or "(none was recorded)").strip(), 8000)), "</direction>", "",
              "## The response letter", "<response>",
              quoted(clip(str(previous.get("response") or "(there is no response letter)").strip(), 24000)), "</response>"]
    return "\n".join(lines)


def build_review_prompt(materials: Materials, *, round: int, final_round: bool, previous: dict | None = None,
                        reviewer: dict | None = None, slot: int | None = None, settings=None) -> str:
    """The reviewer's instructions (prompts/review.md, filled). The backend adds how the submission
    is reached: files in its working directory, or the text inlined."""
    st = review_settings(settings)
    return fill_prompt("review.md", venue=materials.venue, rubric=rubric_text(), rule=rule_text(st),
                       title=materials.title or "(no title)", field=materials.field or "(not stated)",
                       abstract=materials.abstract or "(no abstract)", integrity=integrity_text(materials.integrity),
                       chair_power=chair_text(st), round_context=round_context(round, final_round, previous, reviewer, slot),
                       recommendations='"accept" | "reject"' if final_round else '"accept" | "revise" | "reject"')


def build_meta_prompt(materials: Materials, reviews: list[dict], rule_preview: dict, *, previous: dict | None = None) -> str:
    """The area chair's instructions (prompts/meta_review.md, filled)."""
    final_round = bool(rule_preview.get("final_round"))
    st = ReviewSettings(**{k: rule_preview["thresholds"][t] for k, t in (
        ("accept_threshold", "accept"), ("revise_floor", "revise_floor"), ("criterion_floor", "criterion_floor"),
        ("soundness_floor", "soundness_floor"), ("min_reviews", "min_reviews"))},
        accept_rule=rule_preview.get("accept_rule") or "full")
    preview = (f"Applied to this panel's scores, the rule gives: {rule_preview['rule_decision']}.\n"
               f"Mean overall {rule_preview['mean_overall']:.2f}. Criterion means: "
               + ", ".join(f"{c} {rule_preview['criterion_means'][c]:.2f}" for c in CRITERIA) + ".\n"
               + "\n".join(f"- {r}" for r in rule_preview["reasons"]))
    return fill_prompt("meta_review.md", venue=materials.venue, title=materials.title or "(no title)",
                       field=materials.field or "(not stated)", abstract=materials.abstract or "(no abstract)",
                       integrity=integrity_text(materials.integrity), rule=rule_text(st), rule_preview=preview,
                       chair_power=chair_text(st, to_chair=True),
                       check_standing="the rule only notes that reviewer's failed check: it is published with the decision"
                       if st.accept_rule == "overall" else "the rule still counts that reviewer's failed check: you cannot overturn it, "
                       "and the authors can answer it in a revision",
                       round_context=round_context(int(rule_preview.get("round") or 1), final_round, previous),
                       reviews="\n\n".join(clip(render_review_md(r), 12000) for r in reviews),
                       recommendations='"accept" | "reject"' if final_round else '"accept" | "revise" | "reject"')


def build_author_prompt(direction: str, reviews: list[dict], meta_review: dict | None, decision: dict | None, *, round: int,
                        venue: str = "this venue", python: str = "python") -> str:
    """The author agent's instructions for the revision (prompts/rebuttal_author.md, filled): the
    reviews of round `round`, and the direction a person wrote after reading them. The direction must
    come from a person; this function refuses an empty one rather than let the agent choose."""
    if not str(direction or "").strip():
        raise ReviewError("a revision needs the direction written by a person; there is none")
    return fill_prompt("rebuttal_author.md", venue=venue, python=python, round=round, next_round=round + 1,
                       direction=clip(str(direction).strip(), 12000),
                       reviews="\n\n".join(clip(render_review_md(r), 12000) for r in reviews),
                       meta_review=clip(render_meta_md(meta_review, decision), 12000) or "(no meta-review)")


# ============================================================================= a review round
Emit = Callable[[str, str], None]       # (kind, message)


def _failure(reviewer_ident: dict, err: Exception) -> dict:
    return {"reviewer": reviewer_ident, "error": blind.scrub(str(err)[:600]) or "no review was returned"}


CHAIR_ATTEMPTS = 3


def run_chair(chair, materials: Materials, reviews: list[dict], rule_preview: dict, *, round: int, previous: dict | None = None) -> dict:
    """The area chair's meta-review, normalised. The chair is required: it is asked up to three times
    (whatever the failure: an unusable reply, a process error, the time limit), and if there still is
    no meta-review this raises `ReviewError`: the round has no decision and can be run again."""
    if chair is None:
        raise ReviewError("no area chair is available on this host: the round cannot be decided")
    last: Exception | None = None
    for _attempt in range(CHAIR_ATTEMPTS):
        try:
            return normalize_meta_review(chair.meta_review(materials, reviews, rule_preview, previous=previous), chair, round)
        except Exception as e:
            last = e
    raise ReviewError(f"the area chair did not return a meta-review in {CHAIR_ATTEMPTS} attempts: {blind.scrub(str(last)[:400])}")


def run_round(materials: Materials, panel: list, chair, *, round: int, final_round: bool, integrity, previous: dict | None = None,
              parallel: bool = True, settings=None, emit: Emit | None = None) -> dict:
    """One review round: every panel reviewer writes its review independently (in parallel threads;
    none sees another's review of this round), then the area chair writes the meta-review, then
    `decide` applies the rule.

    `integrity` is the platform's deterministic number check: a bool, or its report (a dict with `ok`
    and `traced`, the number of values in the paper traced to logged runs).
    `previous`, required from round 2 on: {"reviews", "meta_review", "decision", "direction", "response"},
    the previous round's record, the direction a person wrote, and the author's response letter.

    A reviewer that fails (process error, time limit, unusable reply after one retry) is listed in
    `failed_reviewers` and the round goes on; with fewer than `min_reviews` valid reviews the round
    raises `ReviewError`, and so does a chair that returns no meta-review in three attempts: nothing
    is decided and the round can be run again.
    Returns {"reviews", "failed_reviewers", "meta_review", "decision"}."""
    st = review_settings(settings)
    say = emit or (lambda kind, message: None)
    if round > 1 and not previous:
        raise ReviewError("a revision round needs the previous round's reviews, the person's direction and the response letter")
    if len(panel) < st.min_reviews:
        raise ReviewError(f"the panel has {len(panel)} reviewer{'s' if len(panel) != 1 else ''}; the venue requires at least "
                          f"{st.min_reviews} reviews")
    if chair is None:
        raise ReviewError("no area chair is available on this host: the round cannot be decided")
    integrity_ok, traced = integrity_passed(integrity), integrity_traced(integrity)
    idents = [reviewer_identity(None, slot=i) for i in range(1, len(panel) + 1)]      # blind: a seat is its number

    def one(slot: int):
        reviewer, ident = panel[slot - 1], idents[slot - 1]
        prompt = build_review_prompt(materials, round=round, final_round=final_round, previous=previous, reviewer=ident,
                                     slot=slot, settings=st)
        last: Exception | None = None
        for _attempt in (1, 2):         # an unusable reply is asked for once more; a failed backend is not
            try:
                review = normalize_review(reviewer.review(materials, round=round, previous=previous, rubric_prompt=prompt),
                                          ident, round)
                review["slot"] = slot
                say("review", f"Reviewer {slot}: overall {review['overall']:g}, "
                              f"{review['recommendation']}, number check {review['number_check']['status']}")
                return review
            except MalformedReview as e:
                last = e
        raise last  # type: ignore[misc]

    slots = list(range(1, len(panel) + 1))
    outcomes: list = []
    if parallel and len(panel) > 1:
        with ThreadPoolExecutor(max_workers=len(panel), thread_name_prefix="review") as pool:
            futures = [pool.submit(one, s) for s in slots]
            for f in futures:
                try:
                    outcomes.append(f.result())
                except Exception as e:
                    outcomes.append(e)
    else:
        for s in slots:
            try:
                outcomes.append(one(s))
            except Exception as e:
                outcomes.append(e)
    reviews = [o for o in outcomes if not isinstance(o, Exception)]
    failed = [{**_failure(idents[s - 1], o), "slot": s} for s, o in zip(slots, outcomes) if isinstance(o, Exception)]
    for f in failed:
        say("error", f"Reviewer {f['slot']} did not return a review: {f['error'][:200]}")
    if not materials_unchanged(materials):
        raise ReviewError("the review copy of the submission changed during the round: the reviews cannot be trusted")
    if len(reviews) < st.min_reviews:
        raise ReviewError(f"only {len(reviews)} of {len(panel)} reviewers returned a valid review; the venue requires at least "
                          f"{st.min_reviews}: " + "; ".join(f"Reviewer {f['slot']}: {f['error'][:160]}" for f in failed))

    preview = decide(reviews, final_round=final_round, integrity_ok=integrity_ok, settings=st, round=round, traced=traced)
    meta = run_chair(chair, materials, reviews, preview, round=round, previous=previous)
    decision = decide(reviews, final_round=final_round, integrity_ok=integrity_ok, settings=st, round=round, traced=traced,
                      chair_recommendation=meta["recommendation"])
    say("decision", f"Round {round}: {decision['decision']} (mean overall {decision['mean_overall']:.2f})")
    return {"reviews": reviews, "failed_reviewers": failed, "meta_review": meta, "decision": decision}
