"""The venue: what happens to a paper after it is submitted (docs/REVIEW.md).

  submitted --round 1--> accepted
                     \\-> revise | rejected   the owner reads the reviews and writes a direction, or withdraws
  revise | rejected --direction (a person's text)--> revising --author agent carries it out, checks pass--> submitted (round 2)
                    --withdraw--> withdrawn
  submitted --round 2 (final)--> accepted | rejected_final

Every step is a row of the `reviews` table (integrity, review, meta_review, decision, direction,
response, withdrawal) and is public. The decision is made by rhweb/review.py; this module stores
it, keeps the paper's status, and guards the one rule no code path may break: the author agent
revises only on a direction that a person wrote and that is stored here.

Used by the web app (through `pipeline.Runner`) and by the `rhweb` command line.
"""
from __future__ import annotations

import json
import secrets
import threading
from pathlib import Path

from rh import checks as rh_checks

from . import blind, library
from . import review as rv
from .agent import jail
from .agent.backends import RunContext
from .agent.reviewers import build_panel
from .db import DB, now
from .pipeline import commit_all, integrity_waiver, platform_checks, results_summary

DIRECTION_MIN, DIRECTION_MAX = 20, 4000
ROUND_KINDS = ("review", "meta_review", "decision")        # what a round writes (and what running it again replaces)


class VenueError(Exception):
    """A step that the paper's state does not allow. `code` is the HTTP status the web app answers with."""

    def __init__(self, message: str, code: int = 409):
        super().__init__(message)
        self.code = code


class RevisionFailed(Exception):
    """The author agent finished, but the revised study did not pass the platform's checks."""

    def __init__(self, reasons: list[str], checks: dict):
        super().__init__("; ".join(reasons[:5]))
        self.reasons, self.checks = reasons, checks


def get(db: DB, paper_id: str) -> dict | None:
    """A paper by id, whatever its status and whether or not this server lists it."""
    if not library.PAPER_ID.fullmatch(paper_id or ""):
        return None
    return db.one("SELECT * FROM papers WHERE id=?", (paper_id,))


def owner(db: DB, paper: dict) -> dict | None:
    """The account that submitted the paper: the only one that may direct its revision or withdraw it."""
    return db.one("SELECT * FROM users WHERE id=?", (paper.get("user_id"),)) if paper.get("user_id") else None


# ============================================================================= the public record
def rounds(db: DB, paper: dict) -> list[dict]:
    """Every step of the paper's review, round by round, as stored."""
    by_round: dict[int, list[dict]] = {}
    for row in db.review_rows(paper["id"]):
        by_round.setdefault(int(row["round"]), []).append(row)
    out = []
    for n in sorted(by_round):
        rows = by_round[n]
        last = lambda kind: next((r for r in reversed(rows) if r["kind"] == kind), None)
        body = lambda r: r["body"] if r else None
        directions = [{"author": r["author"], "text": (r["body"] or {}).get("text", ""), "created": r["created"]}
                      for r in rows if r["kind"] == "direction"]
        response, withdrawal = last("response"), last("withdrawal")
        out.append({"round": n, "version": min(n, int(paper.get("version") or 1)),
                    "integrity": body(last("integrity")),
                    "reviews": [r["body"] for r in rows if r["kind"] == "review"],
                    "meta_review": body(last("meta_review")), "decision": body(last("decision")),
                    "directions": directions, "direction": directions[-1] if directions else None,
                    "response": {"author": response["author"], "text": (response["body"] or {}).get("text", ""),
                                 "created": response["created"]} if response else None,
                    "withdrawal": {"author": withdrawal["author"], "created": withdrawal["created"]} if withdrawal else None})
    return blind.public(out)                # double blind, whatever an old row holds


def record(db: DB, paper: dict, base: str = "") -> dict:
    """The review record of a paper (`/papers/{id}/reviews.json`): status, round, score, latest decision,
    every round's steps, and where each version's files are."""
    return {"id": paper["id"], "title": paper["title"], "version": paper["version"],
            **library.review_summary(paper, base, rounds(db, paper))}


def _refresh_metadata(db: DB, settings, paper_id: str) -> dict:
    paper = get(db, paper_id)
    library.write_metadata(settings, paper, rounds(db, paper))
    return paper


def _decision_row(db: DB, paper_id: str, round_n: int | None = None) -> dict | None:
    rows = db.review_rows(paper_id, round_n, "decision")
    return rows[-1]["body"] if rows else None


def _integrity(db: DB, paper_id: str, round_n: int) -> dict:
    rows = db.review_rows(paper_id, round_n, "integrity")
    if rows and isinstance(rows[-1]["body"], dict):
        return rows[-1]["body"]
    # a paper submitted before the review system stored an integrity result: none is on record, which is not a pass
    return dict(library.NOT_CHECKED)


def _previous(db: DB, paper: dict, round_n: int) -> dict | None:
    """What the reviewers of round `round_n` are given about the round before it."""
    if round_n <= 1:
        return None
    before = next((r for r in rounds(db, paper) if r["round"] == round_n - 1), None)
    if not before:
        return None
    return {"reviews": before["reviews"], "meta_review": before["meta_review"], "decision": before["decision"],
            "direction": (before["direction"] or {}).get("text", ""), "direction_author": (before["direction"] or {}).get("author"),
            "response": (before["response"] or {}).get("text", "")}


# ============================================================================= a review round
_claim_lock = threading.Lock()


def claim(db: DB, paper_id: str, *, force: bool = False) -> dict:
    """Mark the paper's current round as running, so that it is shown as under review and no second
    run of the same round starts. Refuses a paper that is not waiting for a review, unless `force`
    (run the current round again: an operator's tool, see `run_review`)."""
    with _claim_lock:
        p = get(db, paper_id)
        if not p:
            raise VenueError("No such paper.", 404)
        round_n = int(p.get("round") or 1)
        if force:
            if p["status"] in ("revising", "withdrawn"):
                raise VenueError(f"{paper_id} is {p['status']}: there is no round to run.")
        else:
            if p["status"] not in ("submitted", "published"):
                raise VenueError(f"{paper_id} is not waiting for a review (status: {p['status']}).")
            if library.pending(p):
                raise VenueError(f"A review round of {paper_id} is already running.")
            if db.review_rows(paper_id, round_n, "decision"):
                raise VenueError(f"Round {round_n} of {paper_id} is already decided.")
        db.update_paper(paper_id, decision={"pending": True, "round": round_n, "started": now()})
        return get(db, paper_id)


def release(db: DB, paper_id: str, status: str | None = None) -> None:
    """Undo `claim` after a round that produced no decision: the paper is as it was before."""
    last = _decision_row(db, paper_id)             # the latest stored decision, or none
    db.run("UPDATE papers SET decision=?, updated_at=? WHERE id=?", (json.dumps(last) if last else None, now(), paper_id))
    if status:
        db.run("UPDATE papers SET status=? WHERE id=?", (status, paper_id))


def status_after(decision: dict) -> str:
    if decision["decision"] == "accept":
        return "accepted"
    if decision["final_round"]:
        return "rejected_final"
    return "revise" if decision["decision"] == "revise" else "rejected"


def run_review(db: DB, settings, paper_id: str, *, panel=None, chair=None, force: bool = False, claimed: bool = False,
               emit=None) -> dict:
    """Run the paper's current review round, synchronously, and store it: the reviews, the meta-review
    and the decision become rows of the record, and the paper's status follows the decision.

    The reviewers read a copy made from the source snapshot of the submitted version, and the
    platform's integrity result for that version. `panel` and `chair` default to the configured panel
    (`build_panel`). `claimed` says the caller already marked the round as running (`claim`).
    `force` runs the current round again, replacing its reviews, meta-review and decision.

    Raises `VenueError` when the paper is not waiting for a review, and `review.ReviewError` when the
    round produced no decision (too few reviews, no meta-review): then nothing is stored, the paper
    is as it was, and the round can be run again. Returns {"paper", "round", "decision", ...}."""
    p = get(db, paper_id)
    if not p:
        raise VenueError("No such paper.", 404)
    before_status = p["status"]
    if not claimed:
        p = claim(db, paper_id, force=force)
    round_n = int(p.get("round") or 1)
    final_round = round_n >= max(1, int(getattr(settings, "max_rounds", 2)))
    copy = Path(settings.review_copies_dir) / f"{paper_id}-r{round_n}-{secrets.token_hex(4)}"
    materials = None
    try:
        integrity = _integrity(db, paper_id, round_n)
        previous = _previous(db, p, round_n)
        if round_n > 1 and not previous:
            raise rv.ReviewError(f"round {round_n} needs the record of round {round_n - 1}, and there is none")
        materials = rv.materials_from_snapshot(library.review_snapshot(settings, paper_id) or Path("/nonexistent"), copy,
                                               commit=p.get("commit_sha"), title=p["title"], abstract=p["abstract"],
                                               field=" / ".join(x for x in (p.get("field"), p.get("subfield")) if x),
                                               integrity=integrity, venue=settings.brand)
        # input data the study keeps outside its repository (data/ is not tracked): the reviewers' reruns need it, as the
        # platform's own re-execution had it
        project = db.project(p["project_id"]) if p.get("project_id") else None
        data = Path((project or {}).get("workspace") or "/nonexistent") / "data"
        materials.inputs = str(data) if data.is_dir() and not data.is_symlink() else None
        if panel is None:
            if getattr(settings, "agent_backend", None) == "mock" and (p.get("ai") or {}).get("backend") != "mock":
                # the demo panel returns fixed scores: it must never decide a paper a real agent wrote
                raise VenueError(f"{paper_id} was not written by the demo backend, and this process is configured with the demo "
                                 "(mock) review panel: run the review with the site's own settings.")
            panel, default_chair = build_panel(settings)
            chair = chair or default_chair
        result = rv.run_round(materials, panel, chair, round=round_n, final_round=final_round, integrity=integrity,
                              previous=previous, settings=settings, emit=emit)
    except BaseException:
        release(db, paper_id, status=before_status if force else None)
        raise
    finally:
        if materials is not None:
            rv.discard_materials(materials)
        elif copy.exists():
            rv.discard_materials(copy)
    decision = {**result["decision"], "failed_reviewers": result["failed_reviewers"]}
    try:
        _store_round(db, settings, paper_id, round_n, result, decision)
    except BaseException:
        release(db, paper_id, status=before_status if force else None)
        raise
    paper = _refresh_metadata(db, settings, paper_id)
    return {"paper": paper_id, "status": paper["status"], "label": library.status_label(paper), "round": round_n,
            "decision": decision, "reviews": len(result["reviews"])}


REDECIDABLE = ("accepted", "revise", "rejected", "rejected_final")       # a decided round, with nothing running and nothing being revised


def redecide(db: DB, settings) -> list[dict]:
    """Decide stored rounds again where the venue's rule has changed since they were decided (RH_REDECIDE=1, at start).

    Only the rule is applied again, to the reviews, the chair's recommendation and the integrity result that
    are stored: no review is run. A paper is touched only when its latest round has a decision made under other
    thresholds or another `accept_rule`, and only while it rests on that decision (not while a round runs, a
    revision is being written, or after a withdrawal). The earlier decision row stays in the table; the new one
    is appended and says what the earlier one was. Running it twice changes nothing the second time. Returns
    one entry per paper decided again: {"paper", "from", "to", "score"}."""
    st = rv.review_settings(settings)
    changed = []
    for paper in db.all(f"SELECT * FROM papers WHERE status IN ({', '.join('?' for _ in REDECIDABLE)}) ORDER BY id", REDECIDABLE):
        if library.pending(paper):
            continue
        decisions = db.review_rows(paper["id"], kind="decision")
        old = decisions[-1]["body"] if decisions else None
        if not isinstance(old, dict) or "thresholds" not in old:
            continue
        if old["thresholds"] == st.thresholds() and (old.get("accept_rule") or "full") == st.accept_rule:
            continue
        round_n = int(decisions[-1]["round"])
        reviews = [r["body"] for r in db.review_rows(paper["id"], round_n, "review")]
        try:
            new = rv.decide(reviews, final_round=bool(old.get("final_round")), integrity_ok=bool(old.get("integrity_ok")), settings=st,
                            chair_recommendation=old.get("chair_recommendation"), round=round_n, traced=int(old.get("traced") or 0))
        except (rv.ReviewError, KeyError, TypeError, ValueError) as e:       # a row from before a field existed: left as it is
            print(f"redecide: {paper['id']} left as it is ({type(e).__name__}: {e})", flush=True)
            continue
        was = {"decision": old.get("decision"), "accept": old["thresholds"].get("accept"), "accept_rule": old.get("accept_rule") or "full",
               "status": paper["status"]}
        new = {**new, "failed_reviewers": old.get("failed_reviewers") or [], "redecided": {"at": now(), "was": was}}
        new["reasons"] = new["reasons"] + [f"decided again from the stored reviews after the venue's rule changed; the decision at the "
                                           f"time, with {was['accept']:g} needed to accept, was {was['decision']}"]
        body = library.finite(blind.public(new))
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute("INSERT INTO reviews(paper_id, round, kind, author, body, created) VALUES (?,?,?,?,?,?)",
                      (paper["id"], round_n, "decision", decisions[-1]["author"] if isinstance(decisions[-1]["author"], str)
                       else json.dumps(decisions[-1]["author"]), json.dumps(body), now()))
            c.execute("UPDATE papers SET status=?, decision=?, score=?, updated_at=? WHERE id=?",
                      (status_after(new), json.dumps(body), new["mean_overall"], now(), paper["id"]))
            c.execute("COMMIT")
        try:
            _refresh_metadata(db, settings, paper["id"])
        except Exception as e:                # the files of the library follow at the next write; the record is the database
            print(f"redecide: metadata of {paper['id']} not rewritten ({type(e).__name__}: {e})", flush=True)
        changed.append({"paper": paper["id"], "from": paper["status"], "to": status_after(new), "score": new["mean_overall"]})
    return changed


def _store_round(db: DB, settings, paper_id: str, round_n: int, result: dict, decision: dict) -> None:
    with db.conn() as c:                    # one transaction: a reader never sees half a round
        c.execute("BEGIN IMMEDIATE")
        c.execute(f"DELETE FROM reviews WHERE paper_id=? AND round=? AND kind IN ({', '.join('?' for _ in ROUND_KINDS)})",
                  (paper_id, round_n, *ROUND_KINDS))
        rows = [("review", r["reviewer"], r) for r in result["reviews"]]
        rows += [("meta_review", result["meta_review"]["chair"], result["meta_review"]),
                 ("decision", {"label": f"{settings.brand} decision rule, with the area chair's recommendation"}, decision)]
        rows = [(kind, blind.public(author, "reviewer" if kind == "review" else "chair" if kind == "meta_review" else None),
                 blind.public(body)) for kind, author, body in rows]        # nothing that names a system is ever stored
        for kind, author, body in rows:
            c.execute("INSERT INTO reviews(paper_id, round, kind, author, body, created) VALUES (?,?,?,?,?,?)",
                      (paper_id, round_n, kind, json.dumps(author), json.dumps(library.finite(body)), now()))
        c.execute("UPDATE papers SET status=?, decision=?, score=?, updated_at=? WHERE id=?",
                  (status_after(decision), json.dumps(library.finite(blind.public(decision))), decision["mean_overall"], now(), paper_id))
        c.execute("COMMIT")


# ============================================================================= the person's direction, and withdrawal
def check_direction(paper: dict, text) -> str:
    """The direction as it will be stored, or a `VenueError` saying why it is refused. A direction is
    text a person typed: there is no default, no suggestion and no way to leave it empty."""
    if paper["status"] not in library.WAITING:
        raise VenueError("This paper is not waiting for a direction: a direction is given after a round that did not accept it "
                         f"(status: {paper['status']}).")
    text = str(text or "").strip() if isinstance(text, str) else ""
    if len(text) < DIRECTION_MIN:
        raise VenueError(f"Write your direction for the revision: what you will do next (at least {DIRECTION_MIN} characters).", 400)
    if len(text) > DIRECTION_MAX:
        raise VenueError(f"The direction is too long: at most {DIRECTION_MAX} characters.", 400)
    return text


def person(user: dict) -> dict:
    return {"login": user["login"], "name": user.get("name") or user["login"]}


def record_direction(db: DB, settings, paper: dict, user: dict, text) -> dict:
    """Store the direction a person wrote for the revision, attributed to that person, and put the paper
    in `revising`. Only the paper's owner may; the text is stored and published as written."""
    if not user or user.get("id") != paper.get("user_id"):
        raise VenueError("Only the account that submitted this paper can direct its revision.", 403)
    text = check_direction(paper, text)
    round_n = int(paper.get("round") or 1)
    db.add_review_row(paper["id"], round_n, "direction", person(user), {"text": text})
    db.update_paper(paper["id"], status="revising")
    return _refresh_metadata(db, settings, paper["id"])


def withdraw(db: DB, settings, paper: dict, user: dict) -> dict:
    """The owner withdraws the paper instead of revising it. The paper and its reviews stay public, marked withdrawn."""
    if not user or user.get("id") != paper.get("user_id"):
        raise VenueError("Only the account that submitted this paper can withdraw it.", 403)
    if paper["status"] not in library.WAITING:
        raise VenueError(f"This paper cannot be withdrawn now (status: {paper['status']}).")
    db.add_review_row(paper["id"], int(paper.get("round") or 1), "withdrawal", person(user), {})
    db.update_paper(paper["id"], status="withdrawn")
    return _refresh_metadata(db, settings, paper["id"])


# ============================================================================= the revision
def revision_context(db: DB, paper: dict) -> dict:
    """What the author agent is given for a revision: the round's reviews, meta-review and decision, and
    the direction a person stored. Without a stored direction this raises: nothing may start a
    revision that no person directed."""
    if paper["status"] != "revising":
        raise VenueError(f"This paper is not being revised (status: {paper['status']}).")
    round_n = int(paper.get("round") or 1)
    directions = db.review_rows(paper["id"], round_n, "direction")
    text = str((directions[-1]["body"] or {}).get("text") or "").strip() if directions else ""
    if not text:
        raise VenueError("No direction from a person is stored for this paper: a revision cannot start.")
    this = next((r for r in rounds(db, paper) if r["round"] == round_n), None) or {}
    return {"round": round_n, "direction": text, "direction_author": directions[-1]["author"], "reviews": this.get("reviews") or [],
            "meta_review": this.get("meta_review"), "decision": this.get("decision")}


def revision_failed(db: DB, settings, paper_id: str) -> None:
    """The revision did not produce a new version: the paper waits for a direction again (or a withdrawal)."""
    p = get(db, paper_id)
    if p and p["status"] == "revising":
        last = _decision_row(db, paper_id, int(p.get("round") or 1)) or {}
        db.update_paper(paper_id, status="revise" if last.get("decision") == "revise" else "rejected")
        _refresh_metadata(db, settings, paper_id)


def write_review_files(ws: Path, ctx: dict) -> None:
    """The round's reviews and the person's direction, as files of the study repository, so the
    repository carries the record the revision answers."""
    with jail.as_owner(ws):                     # written into the study's directory as the study's user (rhweb/agent/jail.py)
        _write_review_files(ws, ctx)


def _write_review_files(ws: Path, ctx: dict) -> None:
    d = ws / "reviews"
    d.mkdir(exist_ok=True)
    n = ctx["round"]
    parts = [f"# Reviews of round {n}", ""] + [rv.render_review_md(r, "##") + "\n" for r in ctx["reviews"]]
    parts.append(rv.render_meta_md(ctx.get("meta_review"), ctx.get("decision"), "##"))
    (d / f"round{n}_reviews.md").write_text("\n".join(parts).rstrip() + "\n")
    who = ctx.get("direction_author") or {}
    (d / f"round{n}_direction.md").write_text(
        f"# The author's direction for the revision after round {n}\n\nWritten by {who.get('name') or who.get('login') or 'the author'}"
        f"{' (@' + who['login'] + ')' if who.get('login') else ''}. The revision carries out this direction and nothing else.\n\n"
        f"{ctx['direction']}\n")


def execute_revision(db: DB, settings, backend, paper: dict, ws: Path, *, python: str, emit, cancel: threading.Event | None = None,
                     timeout_s: int | None = None, resolver=None, transcript: Path | None = None, env: dict | None = None,
                     resume: bool = False, project: dict | None = None, credential=None) -> tuple[dict, dict, dict]:
    """Carry out the stored direction: the author backend revises the study in `ws`, the platform checks
    the result with the same gate as a submission, and the revised study becomes the paper's next
    version (status `submitted`, next round). Returns (paper, checks, the agent's result).

    Raises `VenueError` when no direction is stored (the backend is not called), `RevisionFailed` when
    the checks fail or the response letter is missing, and whatever the backend raises. On any of
    those the paper is still `revising`: the caller puts it back with `revision_failed`."""
    ctx_rev = revision_context(db, paper)           # no stored direction from a person: stops here
    n = ctx_rev["round"]
    ws = Path(ws)
    if not (ws / "paper" / "sections").is_dir():
        raise VenueError("The study's workspace is not on this machine: the revision cannot run here.")
    write_review_files(ws, ctx_rev)
    waiver = integrity_waiver(settings.data_dir, paper["id"])     # the owner's, for named run records of this paper only
    # the author's own `rh check` shows what the platform will see: the waived ids, and none inherited from the server's environment
    env = {**(env or {}), rh_checks.WAIVED_ENV: ",".join(waiver["run_ids"]) if waiver else ""}
    if waiver:
        emit("say", f"The owner ({waiver['approved_by']}) waived the run-record check for {len(waiver['run_ids'])} named run record(s) "
                    "of this paper; every other check applies as before.", "paper")
    ctx = RunContext(project_id=(project or {}).get("id") or paper["id"], seed=(project or {}).get("seed") or "",
                     brief=(project or {}).get("brief") or {}, workspace=ws, python=python, brand=settings.brand, emit=emit,
                     cancel=cancel or threading.Event(), timeout_s=timeout_s or settings.job_timeout_s, env=env or {}, resume=resume,
                     transcript=transcript, revision=ctx_rev, credential=credential)
    ctx.waiver = waiver                             # an executor makes the checks where it runs the revision (rhweb/remote_backend.py)
    result = backend.revise(ctx)
    emit("phase", "Checking the revised paper: build, run registry, citations", "paper")
    checks = platform_checks(backend, ws, resolver, settings.min_pages, waiver)
    checks["agent_summary"] = blind.scrub_prose(str((result or {}).get("summary", ""))[:1000])
    checks["results"] = results_summary(ws)
    letter = ws / "reviews" / f"response_round{n}.md"
    response = letter.read_text(errors="replace").strip() if letter.is_file() and not letter.is_symlink() else ""
    reasons = list(checks.get("reasons") or [])
    if not response:
        checks["passed"] = False
        reasons.insert(0, f"the revision produced no response letter (reviews/response_round{n}.md)")
        checks["reasons"] = reasons
    with jail.as_owner(ws):
        (ws / "results" / "platform_check.json").write_text(json.dumps(checks, indent=2) + "\n")
    commit_all(ws, f"checks: verification of the revision after round {n}")
    if not checks["passed"]:
        raise RevisionFailed(reasons or ["the revised study did not pass the platform's checks"], checks)
    try:
        new = library.store_revision(db, settings, paper, ws, checks=checks)
    except library.PublishError as e:
        raise RevisionFailed([str(e)], checks) from e
    db.add_review_row(paper["id"], n, "response", {"label": "Response letter"}, {"text": blind.scrub_prose(response[:60000])})
    return _refresh_metadata(db, settings, new["id"]), checks, result or {}
