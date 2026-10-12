"""Blinding: nothing the site stores for the public or sends to a browser says which systems do the work.

Reviews are double blind. A seat is "Reviewer 1", "Reviewer 2", ... and the chair is "Area chair": the
record never holds a vendor, a model id or a tool name. The research pipeline is "the pipeline". Three
layers, so that one missed call does not leak:

  1. writers store blind identities (`seat`, `CHAIR`, `backend_tag`) and pass every platform-written
     message (activity log lines, error texts) through `scrub`;
  2. model-written prose that is published (reviews, meta-reviews, response letters) goes through
     `scrub_prose`, which removes self-identification and tool names and leaves the science alone;
  3. every record that leaves the server goes through `public`, which drops identity keys whatever
     an older row or a future writer put there.

`migrate` rewrites rows stored before this module existed. Pure Python, no web framework."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

WITHHELD = "[withheld]"
CHAIR = {"label": "Area chair"}
PIPELINE = "pipeline"           # what is stored where a backend name used to be; the demo stays "mock"

# Keys that identify a system. Dropped from every public record.
IDENTITY_KEYS = frozenset({"family", "model", "backend", "access", "duration_s", "spec", "model_name", "fast_model"})


def seat(slot: int | None) -> dict:
    """The public identity of a reviewer seat."""
    return {"label": f"Reviewer {int(slot)}"} if slot else {"label": "Reviewer"}


def backend_tag(name: str | None) -> str:
    return "mock" if str(name or "") == "mock" else PIPELINE


# ----------------------------------------------------------------------------- text
_HOME = str(Path.home())
_PATHS = [
    (re.compile(r"(?<![a-z0-9.])(?:/private)?/tmp/claude-\d+/[^\s'\";|)]*", re.I), "/tmp/scratch"),
    (re.compile(r"(?<![a-z0-9.])(?:/private)?/var/folders/[^\s'\";|)]*"), "/tmp/scratch"),
    (re.compile(r"(?<![a-z0-9.])/(?:Users|home|Volumes)/[^/\s'\";|)]+(?:/[^\s'\";|)]*)?"), "/redacted"),
]
_URLS = re.compile(r"https?://(?:[\w\-]{1,40}\.){0,4}(?:chatgpt\.com|openai\.com|anthropic\.com|claude\.ai|claude\.com)\b[^\s'\"<>)]*", re.I)
# Tool and vendor names. Longest first. Bare "gpt" is left alone: it is a subject of research, and a
# seat's model id never reaches text (it lived in identity keys, which are dropped).
_TOOLS = (r"claude[ \-]?code|codex[ \-]?cli|claude(?:-[a-z0-9][a-z0-9.\-]*)?|anthropic|codex|chatgpt|openai|"
          r"gpt-[4-9][a-z0-9.\-]*|sandbox-exec")
_TIERS = r"opus|sonnet|haiku"
_FILES = re.compile(r"(?<![\w/])(?:CLAUDE\.md|AGENTS\.md|\.claude(?:/[\w./\-]*)?|\.codex(?:/[\w./\-]*)?|\.cursor(?:/[\w./\-]*)?)", re.I)
_WORDS = re.compile(rf"[\w@.\-/]{{0,48}}(?<![A-Za-z0-9])(?:{_TOOLS}|{_TIERS}|gemini|deepseek)(?![A-Za-z])[\w.\-/]{{0,48}}(?:'s)?", re.I)      # with whatever it is glued to
# In prose a name can be research content: Claude Shannon, the anthropic principle, the CoDEx dataset stay.
_PROSE = re.compile(r"(?<![A-Za-z0-9\-])(?:(?i:claude[ \-]?code|codex[ \-]?cli|claude-[a-z0-9][a-z0-9.\-]*|chatgpt|sandbox-exec)"
                    r"|(?i:claude\s+(?:opus|sonnet|haiku))(?:[ \-]?\d[\d.]*)?"
                    r"|(?i:claude)(?!\s+(?:[A-Z]\.\s*)*[A-Z][a-z\u00c0-\u017f])"        # a person's name (Claude Shannon, Jean-Claude X) stays
                    r"|(?i:anthropic)(?!\s+(?:principle|bias|reasoning|argument|selection|shadow))"
                    r"|(?:[Cc]odex|CODEX)(?![\w\-])(?!\s*\((?:[A-Z]\w+\s+et\s+al|\d{4}))"   # the cited model and the CoDEx dataset stay
                    r"|(?i:(?:the\s+)?(?:opus|sonnet|haiku)(?:[ \-]?\d[\d.]*)?\s+model)|(?i:(?:opus|sonnet|haiku)[ \-]\d(?:\.\d+)?)(?![\d\-])"
                    r"|(?i:gemini[ \-](?:\d[\d.]*|pro|flash|ultra)[\w.\-]*))(?![A-Za-z0-9])(?:'s)?")
_ZERO_WIDTH = re.compile("[\u200b-\u200f\u2060\ufeff\u00ad]")
_TOOL_ERR = re.compile(r"invalid api key|please run /login|hit your usage limit|credit balance is too low|overloaded_error|cli\.js\b|"
                       r"node_modules/@|not logged in|oauth token", re.I)       # a tool's complaints about its own account or install, by their exact words
_EXIT = re.compile(r"\b(?:claude|codex|the agent process|the assistant)\s+exited(?: with code)?\s+(-?\d+)\s*:.*", re.I | re.S)
_SELF = re.compile(r"\b(?:I am|I'm|as)\s+(?:an?\s+)?(?:AI\s+)?(?:language\s+)?(?:model|assistant)\s+(?:made|built|created|trained|developed)\s+by\s+(?:Anthropic|OpenAI|Google|Meta|xAI|Mistral|DeepSeek|Microsoft)\b",
                   re.I)
_LIMIT = re.compile(r"usage limit|rate limit|quota|purchase more credits|try again at", re.I)
_SPACES = re.compile(rf"(?:{re.escape(WITHHELD)}[ ,]*){{2,}}")


def _tidy(text: str) -> str:
    return _SPACES.sub(WITHHELD + " ", text)


def scrub(text, roots: tuple = ()) -> str:
    """A platform-written message (an activity-log line, an error) with nothing in it that names a
    vendor, a model, a tool or a place on this machine. `roots` are directories shown as "."."""
    if not isinstance(text, str) or not text:
        return "" if text is None else str(text)
    out = _ZERO_WIDTH.sub("", text)
    m = _EXIT.search(out)
    if m:                                   # a tool's own stderr never reaches a user: it names the tool and its account
        detail = "it is temporarily unavailable" if _LIMIT.search(m.group(0)) else f"it stopped with code {m.group(1)}"
        out = out[:m.start()] + detail
    for root in roots:
        if root:
            out = out.replace(str(root).rstrip("/") + "/", "").replace(str(root).rstrip("/"), ".")
    if _TOOL_ERR.search(out):               # a tool's own complaint about its account or install: none of it is for a user
        head = out.split(":", 1)[0] if ":" in out[:160] else ""
        out = (head + ": " if head and not _TOOL_ERR.search(head) else "") + "the service is temporarily unavailable"
    out = _URLS.sub("[link removed]", out)
    out = scrub_paths(out)
    out = out.replace(_HOME, "/redacted")
    out = _FRAGMENT.sub("", out)
    out = _HOST_WORDS.sub(lambda m: "a " + m.group(1), out)
    out = _FILES.sub(WITHHELD, out)
    out = _WORDS.sub(WITHHELD, out)
    return _tidy(out)


_FRAGMENT = re.compile(r"^[^\s/]*(?:/[\w.@\-]+){2,}(?=[\s:])")      # the tail end of a path cut off by a length limit


def tail(text, n: int) -> str:
    """The last `n` characters of a tool's output, scrubbed BEFORE the cut (a cut through a path leaves a piece no rule knows)."""
    text = str(text or "").strip()[-max(8 * n, 4000):]       # a bounded window: a failed build can print megabytes
    return scrub(text)[-n:].strip()


# After a vendor's name, what shows it is research content and not a reviewer: a surname, a version, a product, a domain.
_NOT_A_SEAT = (r"(?!\.(?:com|ai|org)\b)(?!(?:'s)?\s+(?:[A-Z]\.\s*)*(?!(?:Reviewer|Review|Check|Number|Passed|Failed|Is|Was|Has|Did|And|But)\b)[A-Z][a-z\u00c0-\u017f])"
               r"(?!(?:'s)?\s+(?:\d+\.\d|\d+(?:\.\d+)?\s+(?i:sonnet|opus|haiku)|text-|gpt|o\d\b|principle|bias|et al|\(20))")


def scrub_prose(text, seats: dict | None = None) -> str:
    """Model-written text that is published (a review, a meta-review, a response letter): references
    to a seat by a vendor's name become "Reviewer N" (`seats`: lower-case name -> slot, for rows written
    before reviews were blind), self-identification and tool names are removed, host paths are hidden.
    Research content is left alone (a paper may be about GPT-2 or cite an OpenAI paper)."""
    if not isinstance(text, str) or not text:
        return "" if text is None else str(text)
    out = text
    for name, slot in sorted((seats or {}).items(), key=lambda kv: -len(kv[0])):
        if name.islower():                  # a family id ("openai"), never how a chair wrote of a reviewer
            continue
        who = f"Reviewer {slot}"
        n = r"(?<![/.\w\-])" + re.escape(name) + _NOT_A_SEAT
        out = re.sub(rf"\b[Tt]he {n}(?:'s)? (?:reviewer|review)\b", lambda m: who if m.group(0).endswith("reviewer") else f"{who}'s review", out)
        out = re.sub(rf"\b{n}'s reviewer's\b", f"{who}'s", out)
        out = re.sub(rf"\b{n}'s (?:reviewer|review)\b", lambda m: who if m.group(0).endswith("reviewer") else f"{who}'s review", out)
        out = re.sub(rf"\b{n} reviewer\b", who, out)
        out = re.sub(rf"\b{n}'s\b", f"{who}'s", out)
        out = re.sub(rf"{n}(?![A-Za-z0-9\-])", who, out)
    out = _ZERO_WIDTH.sub("", out)
    out = _SELF.sub(WITHHELD, out)
    out = _HOST_WORDS.sub(lambda m: "a " + m.group(1), out)
    out = re.sub(r"(?:\b[Tt]he host )?" + _HOSTNAME.pattern, "the host", out)
    out = _URLS.sub("[link removed]", out)
    out = scrub_paths(out) if _PATH_TRIGGER.search(out.encode("utf-8", "replace")) else out
    out = _FILES.sub(WITHHELD, out)
    out = _PROSE.sub(WITHHELD, out)
    return _tidy(out)


def leaks(text) -> list[str]:
    """Vendor, model, tool and host hints still present in a text (for tests and the migration's report)."""
    if not isinstance(text, str):
        text = json.dumps(text, default=str)
    found = [m.group(0) for m in _WORDS.finditer(text)] + [m.group(0) for m in _FILES.finditer(text)]
    found += [m.group(0) for rx, _ in _PATHS for m in rx.finditer(text)]
    return found


# ----------------------------------------------------------------------------- records
_SEAT_LABEL = re.compile(r"^(?:Reviewer(?: \d+)?|Area chair)$")
_TEXT_KEYS = ("summary", "text", "notes", "error")
_LIST_KEYS = ("strengths", "weaknesses", "questions", "required_changes", "reasons")


def public(obj, _key: str | None = None):
    """A copy of a record that is safe to send: identity keys dropped at any depth, and a seat's
    label replaced by its blind one. Idempotent; costs nothing on a record that is already blind."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in IDENTITY_KEYS:
                continue
            out[k] = public(v, k)
        if _key in ("reviewer", "chair") or (_key == "author" and "label" in out and "login" not in out):
            label = str(out.get("label") or "")
            if _key == "chair":
                out["label"] = CHAIR["label"]
            elif _key == "reviewer" and not _SEAT_LABEL.match(label):
                out["label"] = "Reviewer"
            elif _key == "author":
                out["label"] = scrub(label).replace(" author agent", "").replace(" agent", "")
        if "reviewer" in out and isinstance(out["reviewer"], dict) and out.get("slot"):
            out["reviewer"] = seat(out["slot"])
        return out
    if isinstance(obj, list):
        return [public(v, _key) for v in obj]
    return obj


def public_ai(ai) -> dict:
    """The `ai` disclosure of a paper as the public sees it: that it was machine-made and how the idea
    arose, never by what."""
    if not isinstance(ai, dict):
        return {"generated": True}
    out = {k: v for k, v in ai.items() if k not in IDENTITY_KEYS}
    if isinstance(out.get("note"), str):
        out["note"] = scrub(out["note"])
    return out


# ----------------------------------------------------------------------------- stored rows
def _slot(value, default: int) -> int:
    try:
        return int(value) if value else default
    except (TypeError, ValueError):
        return default


def _seat_names(reviews: list[dict]) -> dict:
    """Vendor-ish names used for the seats of one round (rows written before reviews were blind) -> slot."""
    names: dict[str, int] = {}
    for i, body in enumerate(reviews, 1):
        who = body.get("reviewer") if isinstance(body.get("reviewer"), dict) else {}
        slot = _slot(body.get("slot"), i)
        family, model, label = (str(who.get(k) or "") for k in ("family", "model", "label"))
        for name in {family, label, label.split(" (")[0], label.split(" ")[0]}:
            if name and not _SEAT_LABEL.match(name) and name.lower() not in ("mock", "none", "reviewer", "gpt", "chatgpt"):
                names.setdefault(name, slot)
        if family.lower() == "anthropic":
            names.setdefault("Claude", slot)
        if family.lower() == "openai":
            for name in ("Codex", "OpenAI"):
                names.setdefault(name, slot)
    return names


def _blind_text_fields(body: dict, seats: dict) -> None:
    for k in _TEXT_KEYS:
        if isinstance(body.get(k), str):
            body[k] = scrub_prose(body[k], seats)
    for k in _LIST_KEYS:
        if isinstance(body.get(k), list):
            body[k] = [scrub_prose(x, seats) if isinstance(x, str) else x for x in body[k]]
    for part in ("number_check", "reproduction"):
        sub = body.get(part)
        if isinstance(sub, dict):
            if isinstance(sub.get("notes"), str):
                sub["notes"] = scrub_prose(sub["notes"], seats)
            for m in sub.get("mismatches") or []:
                if isinstance(m, dict):
                    for k, v in list(m.items()):
                        if isinstance(v, str):
                            m[k] = scrub_prose(v, seats)


def blind_round(rows: list[dict]) -> list[dict]:
    """One round's review rows ({"kind", "author", "body"}, in order) made blind in place; returns them.
    Used by the migration, and safe on rows that are already blind."""
    reviews = [r["body"] for r in rows if r["kind"] == "review" and isinstance(r.get("body"), dict)]
    seats = _seat_names(reviews)
    by_label = {}
    for i, body in enumerate(reviews, 1):
        slot = _slot(body.get("slot"), i)
        old = (body.get("reviewer") or {}).get("label") if isinstance(body.get("reviewer"), dict) else None
        if old:
            by_label[old] = seat(slot)["label"]

    def relabel(x):
        return by_label.get(x) or scrub_prose(x, seats) if isinstance(x, str) else x

    n = 0
    for r in rows:
        body, kind = r.get("body"), r["kind"]
        if not isinstance(body, dict):
            continue
        if kind == "review":
            n += 1
            slot = _slot(body.get("slot"), n)
            body["slot"] = slot
            body["reviewer"] = seat(slot)
            r["author"] = seat(slot)
        elif kind == "meta_review":
            body["chair"] = dict(CHAIR)
            r["author"] = dict(CHAIR)
        elif kind == "response":
            r["author"] = {"label": "Response letter"}
        elif kind == "decision":
            for k in ("number_check_failed", "number_check_not_done", "reproduction_failed", "reproduction_not_done"):
                if isinstance(body.get(k), list):
                    body[k] = [relabel(x) for x in body[k]]
            for f in body.get("failed_reviewers") or []:
                if isinstance(f, dict):
                    f["reviewer"] = seat(f.get("slot"))
                    f["error"] = scrub(str(f.get("error") or ""))
            if isinstance(body.get("reasons"), list):
                body["reasons"] = [_relabel_reason(x, by_label, seats) for x in body["reasons"]]
        for k in IDENTITY_KEYS:
            body.pop(k, None)
        if kind in ("review", "meta_review", "response"):
            _blind_text_fields(body, seats)
    return rows


def _relabel_reason(text, by_label: dict, seats: dict):
    if not isinstance(text, str):
        return text
    for old, new in sorted(by_label.items(), key=lambda kv: -len(kv[0])):
        text = text.replace(old, new)
    return scrub_prose(text, seats)


_OLD_LABEL = r"(?:Claude [\w.\-]+ \(Anthropic, via Claude Code\)|OpenAI(?: [\w.\-]+)? \(via Codex CLI(?:, its default model)?\)|Mock (?:reviewer \d+|area chair) \(no model\))"


def _legacy(text: str) -> str:
    """Log lines and error texts written before reviews were blind: "Reviewer 2 (<who>)" is "Reviewer 2",
    a bare "<who>:" is "a reviewer:", and no exception class is named."""
    out = re.sub(rf"(Reviewer \d+) \({_OLD_LABEL}\)", r"\1", text)
    out = re.sub(rf"the area chair \({_OLD_LABEL}\)", "the area chair", out)
    out = re.sub(_OLD_LABEL, "a reviewer", out)
    return re.sub(r"\b(?:ReviewError|AgentError|MalformedReview|TimeoutExpired|RuntimeError): ", "", out)


_OWN = re.compile(r"(?<![A-Za-z0-9\-])(?:(?i:anthropic|openai)(?:'s)?\s+)?(?i:claude[ \-]?code|codex[ \-]?cli|claude-(?:opus|sonnet|haiku)[a-z0-9.\-]*|sandbox-exec)(?![A-Za-z0-9])")
_STRUCT_KEYS = frozenset({"id", "slug", "key", "name", "hardware", "field", "subfield", "venue", "url", "doi", "arxiv", "status", "systems", "options"})


_SELF_NAME = re.compile(r"\b(I am|I'm|[Tt]his is|[Yy]ou are talking to)\s+(?:Claude(?:\s+Code)?|ChatGPT|Codex(?:\s+CLI)?|Gemini|GPT[\w.\-]*)(?![A-Za-z])(?:,?\s+(?:made|built|created|trained|developed)\s+by\s+\w+)?")


def light(text: str) -> str:
    """A text of the study itself (a question, the brief): only what can be nothing but the platform speaking of
    itself goes (self-identification, the tools' own names, a path on this machine). A study about ChatGPT keeps its subject."""
    out = _SELF.sub(WITHHELD, _ZERO_WIDTH.sub("", text))
    out = _SELF_NAME.sub(lambda m: m.group(1) + " " + WITHHELD, out)
    return scrub_paths(out) if _PATH_TRIGGER.search(out.encode("utf-8", "replace")) else out


def prose(obj, _key: str | None = None):
    """The strings of a JSON-like value the pipeline wrote for the owner (questions, brief) through `light`;
    identifiers, options, names of systems and addresses are left exactly as they are (the pipeline reads them back)."""
    if isinstance(obj, str):
        return obj if _key in _STRUCT_KEYS else light(obj)
    if isinstance(obj, dict):
        return {k: (v if k in _STRUCT_KEYS else prose(v, k)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [prose(v, _key) for v in obj]
    return obj


def prose_json(text):
    if not text:
        return text
    try:
        return json.dumps(prose(json.loads(text)))
    except ValueError:
        return text


def migrate(conn) -> dict:
    """Rewrite what was stored before reviews were blind: review rows, papers' decisions and `ai`,
    projects' backend and errors, activity-log lines. Idempotent. `conn` is a sqlite3 connection;
    the caller owns the transaction. Returns counts of rows changed."""
    changed = {"reviews": 0, "papers": 0, "projects": 0, "events": 0}
    cur = conn.execute("SELECT id, paper_id, round, kind, author, body FROM reviews ORDER BY paper_id, round, id")
    rounds: dict[tuple, list] = {}
    for rid, paper_id, rnd, kind, author, body in cur.fetchall():
        try:
            row = {"id": rid, "kind": kind, "author": json.loads(author) if author else None, "body": json.loads(body), "_a": author, "_b": body}
        except ValueError:
            continue
        rounds.setdefault((paper_id, rnd), []).append(row)
    label_maps: dict[str, tuple] = {}
    for (paper_id, _rnd), rows in rounds.items():
        reviews = [r["body"] for r in rows if r["kind"] == "review" and isinstance(r["body"], dict)]
        seats = _seat_names(reviews)
        by_label = {(b.get("reviewer") or {}).get("label"): seat(_slot(b.get("slot"), i))["label"]
                    for i, b in enumerate(reviews, 1) if isinstance(b.get("reviewer"), dict) and (b.get("reviewer") or {}).get("label")}
        if seats or by_label:
            label_maps[paper_id] = (by_label, seats)        # the latest round's map serves the paper's `decision` column
        blind_round(rows)
        for r in rows:
            a = json.dumps(r["author"]) if r["author"] is not None else None
            b = json.dumps(r["body"])
            if a != r["_a"] or b != r["_b"]:
                conn.execute("UPDATE reviews SET author=?, body=? WHERE id=?", (a, b, r["id"]))
                changed["reviews"] += 1

    for pid, ai, decision in conn.execute("SELECT id, ai, decision FROM papers").fetchall():
        new_ai, new_dec = ai, decision
        try:
            j = json.loads(ai) if ai else None
            if isinstance(j, dict):
                was_mock = j.get("backend") == "mock"
                j = public_ai(j)
                j["backend"] = "mock" if was_mock else PIPELINE     # kept: the library hides demo papers by it; never sent
                new_ai = json.dumps(j)
        except ValueError:
            pass
        try:
            d = json.loads(decision) if decision else None
            if isinstance(d, dict):
                by_label, seats = label_maps.get(pid, ({}, {}))
                for k in ("number_check_failed", "number_check_not_done", "reproduction_failed", "reproduction_not_done"):
                    if isinstance(d.get(k), list):
                        d[k] = [by_label.get(x) or scrub(_legacy(x)) if isinstance(x, str) else x for x in d[k]]
                if isinstance(d.get("reasons"), list):
                    d["reasons"] = [scrub(_legacy(_relabel_reason(x, by_label, seats))) for x in d["reasons"]]
                blind_round([{"kind": "decision", "author": None, "body": d}])
                if isinstance(d.get("error"), str):
                    d["error"] = scrub(d["error"])
                new_dec = json.dumps(d)
        except ValueError:
            pass
        if new_ai != ai or new_dec != decision:
            conn.execute("UPDATE papers SET ai=?, decision=? WHERE id=?", (new_ai, new_dec, pid))
            changed["papers"] += 1

    for pid, questions, brief in conn.execute("SELECT id, questions, brief FROM projects").fetchall():
        new = [prose_json(x) for x in (questions, brief)]      # written by the pipeline, shown to the study's owner
        if new != [questions, brief]:
            conn.execute("UPDATE projects SET questions=?, brief=? WHERE id=?", (*new, pid))
    for mid, text in conn.execute("SELECT id, text FROM messages WHERE role != 'user'").fetchall():
        if scrub_prose(text) != text:
            conn.execute("UPDATE messages SET text=? WHERE id=?", (scrub_prose(text), mid))
    for pid, backend, error, workspace in conn.execute("SELECT id, backend, error, workspace FROM projects").fetchall():
        nb, ne = backend_tag(backend), scrub(_legacy(error), (workspace,)) if error else error
        if nb != backend or ne != error:
            conn.execute("UPDATE projects SET backend=?, error=? WHERE id=?", (nb, ne, pid))
            changed["projects"] += 1

    roots = {pid: ws for pid, ws in conn.execute("SELECT id, workspace FROM projects").fetchall()}
    for eid, pid, message in conn.execute("SELECT id, project_id, message FROM events").fetchall():
        new = scrub(_legacy(message), (roots.get(pid),))
        if new != message:
            conn.execute("UPDATE events SET message=? WHERE id=?", (new, eid))
            changed["events"] += 1
    return changed


# ----------------------------------------------------------------------------- published files
_INTERP = re.compile(r"(?<![a-z0-9.])(?:/private)?/(?:Users|home|root|var|opt|data|app)/[^\s\"':;,)]{0,400}?/bin/(python[\d.]*)(?![\w/])")
_STUDY_DIR = re.compile(r"(?<![a-z0-9.])(?:/private)?/(?:Users|home)/[^\s\"':;,)]{0,400}?/(?:workspaces/[^/\s\"':;,)]+|seed/work|review-copies)/[^/\s\"':;,)]+(/[^\s\"':;,)]*)?")
_HOST_PATH = re.compile(r"(?<![a-z0-9.])(?:/private)?/(?:Users|home|Volumes)/[^/\s\"':;,)]+(?:/[^\s\"':;,)]*)?")
_HOST_FIELD = re.compile(r'("host"\s*:\s*")[^"]*(")')
_HOSTNAME = re.compile(r"\b[\w\-]{1,63}\.itap\.purdue\.edu\b|\b[\w\-]{0,40}(?:[Mm]ac|MBP|iMac)[\w\-]{0,40}\.(?:local|lan)\b(?!\()")
_HOST_WORDS = re.compile(r"\b(?:an? |the )?(?:[\w\-]{1,40}\.){0,4}purdue\.edu(?:\s+(?:campus[\s\-]network\s+)?(machine|host|server|address|hostname))", re.I)
_TILDE_PATH = re.compile(r"~/(?:Donna|AJAP|research-harness|Library|Documents|Desktop|Downloads)\b[^\s\"':;,)]*")
_BREW_PY = re.compile(r"/opt/homebrew/Cellar/python@[\d.]+/[\w.]+/Frameworks/Python\.framework/Versions/[\d.]+")
_LOOPBACK = re.compile(r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::%s)(?!\d)" % (os.environ.get("RH_PORT") or "8787"))       # the platform's own address
_DROP_MEMBER = re.compile(r"(?:^|/)(?:(?:CLAUDE|AGENTS|GEMINI)\.md[^/]*|\.claude[^/]*|\.codex[^/]*|\.gemini[^/]*|\.cursor|\.agents|\.beads)(?:/|$)", re.I)
_REVIEW_HEAD = re.compile(r"^(#+ Reviewer (\d+)): (.+?)( \(round \d+\))$", re.M)
_CHAIR_HEAD = re.compile(r"^(#+ Meta-review by the area chair) \(.+\)(, round \d+)$", re.M)
_PROSE_MEMBER = re.compile(r"^(?:reviews/.*|[^/]*\.(?:md|txt))$", re.I)
_TEXT_LIMIT = 64 * 1024 * 1024
_PATH_TRIGGER = re.compile(rb"/Users/|/home/|\"host\"|\.itap\.|\.local\b|/tmp/claude|/var/folders/|/Volumes/|~/[A-Z]|/opt/homebrew|127\.0\.0\.1:|localhost:")
_NAME_TRIGGER = re.compile(rb"claude|anthropic|codex|chatgpt|openai|AGENTS\.md|Reviewer \d+: |purdue\.edu|author agent", re.I)
_AUTHOR_AGENT = ((re.compile(r"The author agent carries out this direction"), "The revision carries out this direction"),
                 (re.compile(r"\b(by|of|from) the author agent\b"), r"\1 the pipeline"), (re.compile(r"\bauthor agent\b"), "pipeline"))


def scrub_paths(text: str) -> str:
    """A file of a study as it is published: the interpreter is `python`, the study's own directory is
    `.`, and no other path on the machine that ran it is shown."""
    out = _INTERP.sub(r"\1", text)
    out = _STUDY_DIR.sub(lambda m: "." + (m.group(1) or ""), out)
    out = _PATHS[0][0].sub(_PATHS[0][1], out)
    out = _PATHS[1][0].sub(_PATHS[1][1], out)
    out = _HOST_FIELD.sub(r"\1worker\2", out)
    out = _HOSTNAME.sub("worker", out)
    out = _HOST_PATH.sub("/redacted", out)
    out = _TILDE_PATH.sub("/redacted", out)
    out = _BREW_PY.sub("/usr", out).replace("/opt/homebrew", "/usr/local")
    return _LOOPBACK.sub(os.environ.get("RH_PUBLIC_URL", "").rstrip("/") or "https://library.invalid", out)


def seats_in(text: str) -> dict:
    """Seat names read off the headings of a reviews file written before reviews were blind."""
    seats: dict[str, int] = {}
    for m in _REVIEW_HEAD.finditer(text):
        seats.update(_seat_names([{"slot": int(m.group(2)), "reviewer": {"label": m.group(3), "family": _family_of(m.group(3))}}]))
    return seats


_VENDOR_REVIEWER = re.compile(r"\b(?:[Tt]he\s+)?(?:OpenAI|Anthropic|Claude|Codex|ChatGPT)(?:'s)?\s+(reviewer|review)\b")


def blind_reviews_md(text: str, seats: dict | None = None) -> str:
    """reviews/roundN_reviews.md (and the like) as written before reviews were blind: headings without
    a seat's holder, and the prose without vendors' names. `seats` come from the snapshot's other
    reviews files (a response letter has no headings of its own)."""
    seats = {**(seats or {}), **seats_in(text)}
    out = _REVIEW_HEAD.sub(lambda m: m.group(1) + m.group(4), text)
    out = _CHAIR_HEAD.sub(lambda m: m.group(1) + m.group(2), out)
    out = out.replace("The author agent carries out this direction", "The revision carries out this direction")
    out = scrub_prose(out, seats)
    return _VENDOR_REVIEWER.sub(lambda m: "a " + m.group(1), out)      # a file whose round has no headings to map it by


def _family_of(label: str) -> str:
    low = label.lower()
    return "anthropic" if ("claude" in low or "anthropic" in low) else "openai" if ("openai" in low or "codex" in low or "gpt" in low) else ""


_BINARY = re.compile(r"\.(?:pdf|png|jpe?g|gif|npz|npy|pt|pth|pkl|pickle|gz|zip|bz2|xz|h5|hdf5|parquet|bin|so|dylib|ico|woff2?|ttf)$", re.I)
_MAGIC = (b"%PDF", b"\x89PNG", b"PK\x03\x04", b"\x1f\x8b", b"\x93NUMPY", b"\x80\x04", b"\x80\x05", b"GIF8", b"\xff\xd8\xff")


def blind_member(name: str, data: bytes, seats: dict | None = None) -> bytes | None:
    """One file of a source snapshot as it is published; None when the file is not published at all."""
    if _DROP_MEMBER.search(name):
        return None
    if len(data) > _TEXT_LIMIT:
        return data
    if _BINARY.search(name) or data[:8].startswith(_MAGIC):     # a real binary format is left alone; text under a binary's name is not
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return data
        if b"\x00" in data:
            return data
    paths, names = _PATH_TRIGGER.search(data) is not None, _NAME_TRIGGER.search(data) is not None
    if not paths and not names:             # most files of a study: nothing to look at
        return data
    text = data.decode("utf-8", "surrogateescape")      # a log with stray bytes is still a log: they pass through untouched
    out = scrub_paths(text) if paths else text
    if names and (name.startswith("reviews/") or name.endswith((".md", ".txt"))):
        for rx, to in _AUTHOR_AGENT:
            out = rx.sub(to, out)
    if name.startswith("reviews/"):
        out = blind_reviews_md(out, seats)
    elif names and _PROSE_MEMBER.match(name) and not name.startswith(("paper/", "results/", "literature/")):
        out = scrub_prose(out)
    return data if out == text else out.encode("utf-8", "surrogateescape")


_SHA256 = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")
NOTE_NAME = "BLINDING.md"
NOTE = """# About this snapshot

This is the public copy of the study's sources. Details of the machine that ran it were replaced: the interpreter's
path reads `python`, the study's own folder reads `.`, the host reads `worker`, and files of the tools that drove
the run are left out. Where a log changed for that reason, its `log_sha256` in `results/runs.jsonl` was recomputed
so that it matches the log published here. A `code_sha256` covers the files as they were when the run started and
may not match a file that was changed for the same reason. The platform ran every check on the unmodified files and
keeps them.
"""


def blind_tar(data: bytes) -> bytes:
    """A source snapshot (gzipped tar) with every member passed through `blind_member`, owners and
    times normalised, and the registry's log hashes brought in line with the logs as published.
    Returns the input unchanged when nothing in it needed changing."""
    import gzip
    import hashlib
    import io
    import tarfile
    changed, seats, members, rehash = False, {}, [], {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as src:
        for m in src:
            body = src.extractfile(m).read() if m.isfile() else None
            members.append((m, body))
            if body is not None and m.name.startswith("reviews/") and m.size < 4_000_000:   # who held which seat, from every reviews file
                seats.update(seats_in(body.decode("utf-8", "replace")))
    out_members = []
    for m, body in members:
        if _DROP_MEMBER.search(m.name) or m.name == "pax_global_header":
            changed = changed or m.name != "pax_global_header"
            continue
        if m.uname not in ("", "root") or m.gname not in ("", "root") or m.uid or m.gid:
            changed = True
        m.uname = m.gname = "root"
        m.uid = m.gid = 0
        m.pax_headers = {}
        if body is not None:
            new = blind_member(m.name, body, seats)
            if new is None:
                changed = True
                continue
            if new != body:
                changed = True
                rehash[hashlib.sha256(body).hexdigest()] = hashlib.sha256(new).hexdigest()
            out_members.append((m, new))
        elif m.issym() or m.islnk():
            if scrub_paths(m.linkname) != m.linkname or m.linkname.startswith("/"):
                changed = True              # a link out of the snapshot says where the study lived: not published
                continue
            out_members.append((m, None))
        else:
            out_members.append((m, None))
    if not changed:
        return data
    names = {m.name for m, _ in out_members}
    out_buf = io.BytesIO()
    with tarfile.open(fileobj=out_buf, mode="w", format=tarfile.PAX_FORMAT) as dst:
        for m, body in out_members:
            if body is None:
                dst.addfile(m)
                continue
            if rehash and m.name.endswith(".jsonl") and m.name.startswith("results/"):      # the registry pins each log by its hash
                text = body.decode("utf-8", "surrogateescape")      # one pass, however many logs changed
                text = _SHA256.sub(lambda h: rehash.get(h.group(0), h.group(0)), text)
                body = text.encode("utf-8", "surrogateescape")
            m.size = len(body)
            dst.addfile(m, io.BytesIO(body))
        if NOTE_NAME not in names:
            note = tarfile.TarInfo(NOTE_NAME)
            note.size, note.mode, note.uname, note.gname = len(NOTE.encode()), 0o644, "root", "root"
            dst.addfile(note, io.BytesIO(NOTE.encode()))
    return gzip.compress(out_buf.getvalue(), compresslevel=6, mtime=0)


FILES_VERSION = 2        # raise when the rules for published files change: every library is rewritten once more


def library_is_blind(library_dir) -> bool:
    try:
        return (Path(library_dir) / ".blind").read_text().strip() == str(FILES_VERSION)
    except OSError:
        return False


def blind_library(library_dir) -> dict:
    """Every published paper's source snapshots and text files (all versions) made blind in place.
    Idempotent. The PDFs are not rewritten: their document information names the typesetting engine only."""
    import fcntl
    import shutil
    done = {"snapshots": 0, "texts": 0, "papers": 0}
    Path(library_dir).mkdir(parents=True, exist_ok=True)
    with open(Path(library_dir) / ".blind.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)        # one rewriter at a time: the server's own thread, or `rhweb blind`
        if library_is_blind(library_dir):
            return done
        return _blind_library(Path(library_dir), done, shutil)


def _blind_library(library_dir: Path, done: dict, shutil) -> dict:
    for paper in sorted(Path(library_dir).glob("lib-*")):
        if not paper.is_dir():
            continue
        done["papers"] += 1
        for tar in [paper / "source.tar.gz", *sorted(paper.glob("v*/source.tar.gz"))]:
            if tar.is_file() and not tar.is_symlink():
                seen = tar.stat()
                data = tar.read_bytes()
                try:
                    new = blind_tar(data)
                except Exception:
                    done["failed"] = done.get("failed", 0) + 1       # not published until it can be rewritten (see `library_is_blind`)
                    continue
                if new is not data:
                    keep = tar.with_name("source.orig.tar.gz")      # the snapshot as verified stays beside it (never served)
                    if not keep.exists():
                        shutil.copy2(tar, keep)
                        keep.chmod(0o600)
                    tmp = tar.with_name(f".{tar.name}.{os.getpid()}.tmp")
                    tmp.write_bytes(new)
                    now = tar.stat()
                    if (now.st_mtime_ns, now.st_size, now.st_ino) != (seen.st_mtime_ns, seen.st_size, seen.st_ino):
                        tmp.unlink()            # a new version was stored here meanwhile (it is written blind): leave it
                        continue
                    tmp.replace(tar)
                    done["snapshots"] += 1
        for txt in [paper / "paper.txt", *sorted(paper.glob("v*/paper.txt")), *sorted(paper.glob("**/number_trace.json")),
                    *sorted(paper.glob("**/integrity_report.json"))]:
            if txt.is_file() and not txt.is_symlink():
                t = txt.read_text(errors="replace")
                n = scrub_paths(t)
                if n != t:
                    txt.write_text(n)
                    done["texts"] += 1
    if Path(library_dir).is_dir() and not done.get("failed"):
        (Path(library_dir) / ".blind").write_text(f"{FILES_VERSION}\n")
    return done
