"""The two points where a study stops and asks its owner (docs/GATES.md).

The novelty gate runs after the brief is written and before anything is approved: the platform itself
searches the scholarly indexes (`rh/lit.py`: arXiv, Semantic Scholar, OpenAlex, OpenReview), a model
judges the idea against the records that came back, and the platform checks that judgement against
those records before a word of it is shown. Low novelty stops the study until its owner answers.

The theory check runs inside the study, after the main experiments: the platform evaluates the
predictions the study registered against the run registry (rows `rh run` produced, records verified),
and pauses when the results contradict them or support none of them.

Nothing here writes a result. What a model says is kept only where it can be checked: a paper it names
must be one the search returned, a quoted result must be in that paper's abstract, and a number in its
text must be a number in the abstract (novelty) or in the measured table (theory).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path
from typing import Callable

from rh import registry
from rh.citations import norm_title, similarity
from rh.paths import ProjectPaths

SOURCE_NAMES = {"arxiv": "arXiv", "s2": "Semantic Scholar", "openalex": "OpenAlex", "openreview": "OpenReview"}
PER_QUERY = 12                  # records asked of each index for each query
MAX_QUERIES, MAX_FOLLOW_UP = 6, 3
SHORTLIST = 40                  # records the judgement reads (title and abstract)
MIN_SOURCES = 2                 # indexes that must have answered for the search to count as done
NOVELTY_MAX_ROUNDS = 6          # searches one study may ask for; after that its owner continues or drops it
THEORY_MAX_REVISIONS = 3        # directions a person may give at the theory check of one study
NOTE_MIN, DIRECTION_MIN, DIRECTION_MAX = 5, 20, 4000
LEVELS = ("same", "close", "related")
# How much the owner wants to be asked (users.autonomy; the account's setting, read each time a gate is reached):
#   hands_on   every gate waits for a confirmation, also when the search found nothing close and the predictions hold
#   balanced   the default: the gates stop only on low novelty (or an undone search) and on a failed theory check
#   autopilot  nothing waits: questions are skipped, the brief is approved, a stopped gate is continued and recorded as
#              continued automatically; only a hard failure (an error, missing credits, failed final checks) stops the study
AUTONOMY = {"hands_on": ("Hands-on", "Confirm at every gate: the questions, the prior-work report even when nothing close was found, the "
                                     "brief, and the check of the predictions even when they hold."),
            "balanced": ("Balanced", "Answer the questions and approve the brief. After that the study stops only when the literature "
                                     "search finds the idea already done, or the results do not support the predictions."),
            "autopilot": ("Autopilot", "Runs end to end without asking: the questions are skipped, the brief is approved and credits are held "
                                       "automatically, and a low-novelty result, a literature search that could not be completed or a "
                                       "failed-prediction result is recorded and the study carries on. It stops only for a hard failure. A summary of what was decided for you is shown at the end.")}
DEFAULT_AUTONOMY = "balanced"
ALPHA = 0.05
URL = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
RUN = re.compile(r"[\w.,+\-]*\d[\w.,+\-]*")                 # anything written around a digit, up to the next space or bracket
NUMERIC = re.compile(r"[+\-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?")
CARDINAL = {w: float(i) for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
                                               "sixteen seventeen eighteen nineteen".split())}
CARDINAL.update({w: float(v) for w, v in zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10))})
# a quantity written in words: a count ("seven of ten"), a size ("hundreds", "a dozen"), a share or a ratio ("a third", "twice",
# "three times", "five-fold", "an order of magnitude", "by a factor of")
QUANTITY = re.compile(r"\b(?:" + "|".join(CARDINAL) + r"|hundreds?|thousands?|millions?|billions?|dozens?|percent\w*|twice|thrice|doubl\w*|"
                      r"tripl\w*|quadrupl\w*|halv\w*|half|quarters?|thirds?|fourths?|fifths?|sixths?|sevenths?|eighths?|ninths?|tenths?|"
                      r"times|\w*-?fold|factor|magnitude|majority|minority)\b", re.IGNORECASE)
# how a paper is cited from memory. The model is told to name papers by record id only, so the first group never belongs in its text.
CITED = re.compile(r"\barxiv\b|\bdoi\b|\b(?:neurips|nips|icml|iclr|cvpr|iccv|eccv|emnlp|naacl|aaai|ijcai|icra|iros|corl|tmlr|jmlr|"
                   r"aistats|uai|colt|kdd|siggraph|interspeech|icassp)\b|\(\s*(?:19|20)\d{2}[a-z]?\s*\)|\[\s*(?:19|20)\d{2}[a-z]?\s*\]", re.IGNORECASE)
NAMED_WORK = re.compile(r"\b[A-Z][\w'-]+\s+(?:and|&)\s+[A-Z][\w'-]+,?\s*\(?(?:19|20)\d{2}"
                        r"|\b(?!(?:In|Since|By|From|Until|After|Before|During|Around|Between|Circa|And|To)\b)[A-Z][\w'-]+,?\s+\(?(?:19|20)\d{2}\)?"
                        r"|[\"“][^\"”]{12,}[\"”]|(?<![\w])'[^']{12,}'(?![\w])")
ET_AL = re.compile(r"((?:[A-Z][\w'\u2019-]+)?)\s*,?\s*\bet\.?\s+al\b", re.IGNORECASE)
TITLE_RUN = re.compile(r"(?:[A-Z][\w'-]*\s+(?:(?:of|the|a|an|in|on|for|and|is|to|with|by|from)\s+)?){3,}[A-Z][\w'-]*")
# words a sentence may start with, capitalised, without being a name
COMMON = set("""a about above across after again against all almost along already also although among an and another any anyone anything are as at
back based because before being below between both but by can cannot close closest compared compares comparing consider considers could
despite did different does during each earlier either even every evidence existing few finally first five for found four from further given
gives has have having he her here however if in indeed instead into is it its itself just later least less like likewise many may meanwhile
might more moreover most much neither nevertheless next no none nor not nothing now of on once one only or other others our out over overall
part per perhaps prior rather related same several she should shows showing similar similarly since so some still studies studying such taken
ten than that the their them then there therefore these they this those though three through thus to together too two under unlike until up
upon uses using very was we were what when where whereas whether which while who whose why will with within without work works would yet
abstract abstracts adds addresses applies argues asks authors baseline baselines brief changing claims code comparison covers data different
direct evaluates examines experiments explores extends finds focuses gap here hypothesis idea introduces investigates its leaves makes measures
method methods model models novelty offers only open overlap paper papers presents prior proposes provides question records related reports
result results search setting show shown study task tasks test tests trains treats uses whether keep narrow change predict report run rerun
replace compare add drop measure vary restrict widen move ask try separate hold fix swap repeat extend shift focus look reframe pick choose
inconclusive supported contradicted untestable measured predicted outcome prediction predictions seeds runs mean means difference neither
continuing revising stopping see note notes say says said read reads take takes let lets make use try give gives
showed used tested compared reported trained measured studied proposed introduced evaluated applied examined explored extended analysed analyzed
argued claimed observed obtained achieved reached needed required considered derived developed designed demonstrated demonstrates established
identified implemented improved investigated presented provided ran showed suggested suggests indicates indicated confirms confirmed remains
lacks leaves left means nobody anything everything something someone whichever whatever whenever wherever how also especially notably
supports support sweep sweeps vary varies train fit fits evaluate check checks probe probes isolate isolates isolated control controls match
matches track tracks plot plots log logs sample samples scale scales reduce reduces increase increases decrease decreases remove removes include
includes exclude excludes combine combines contrast contrasts explain explains determine determines verify verifies validate validates quantify
quantifies characterise characterises characterize characterizes analyse analyze analyses analyzes derive derives build builds start starts stop
stops begin begins end ends order orders sort sorts group groups split splits freeze freezes tune tunes select selects apply estimate estimates
detect detects observe observes record count counts set sets define defines state states identify identifies map maps link links relate relates
connect connects distinguish distinguishes differs differ holds needs requires allows enables prevents delays accelerates speeds slows improves
hurts helps matters depends exists appears occurs happens emerges arises follows precedes leads causes drives yields produces generates keeps
new recent nearest indirect main key central single small large short long high low strong weak clear unclear likely unlikely possible unknown
known closed unrelated unless hence furthermore additionally second lastly otherwise nonetheless nearly roughly around whereas because although
restricts restricted widens widened orders ordered measures measured compares trains tests tested reports uses used asks asked adds added
finds found treats treated separates separated fine tunes tuned pretrained scratch replicate replicates reproduce reproduces rerun reruns
swap swaps hold fix fixes pick picks choose chooses ask look looks focus focuses shift shifts extend extends repeat repeats move moves""".split())
STOP = set("a an the of on in for to and or with without by from at as is are be can do does we our this that these those it its "
           "using use via new study paper method methods approach based towards toward than then into over under between which "
           "what how when where why not no more less better worse quick small cpu reimplemented".split())


class GateError(Exception):
    """A gate action that cannot be taken now; `code` is the HTTP status the site answers with."""

    def __init__(self, message: str, code: int = 409):
        super().__init__(message)
        self.code = code


def autonomy_of(user: dict | None) -> str:
    level = (user or {}).get("autonomy")
    return level if level in AUTONOMY else DEFAULT_AUTONOMY


def autopilot_summary(project: dict) -> list[str]:
    """What was decided without asking the owner, in the order it happened: shown at the end of an Autopilot study."""
    out = []
    novelty = project.get("novelty") or {}
    if isinstance(project.get("answers"), dict) and project["answers"].get("autopilot"):
        out.append("The clarifying questions were skipped: the first brief was written from the seed alone.")
    for i, r in enumerate((novelty.get("rounds") or []), 1):
        if r.get("by") == "autopilot":
            out.append(f"Novelty check (search {i}): judged {r.get('verdict')}"
                       + (f"; closest: {', '.join(c['label'] for c in (r.get('closest') or [])[:3])}" if r.get("closest") else "")
                       + ". The study was continued without asking.")
    if novelty.get("auto_started"):
        out.append("The brief was approved and the credits were held automatically.")
    for i, r in enumerate(((project.get("theory") or {}).get("rounds") or []), 1):
        if r.get("by") == "autopilot":
            out.append(f"Theory check (round {i}): {str(r.get('verdict')).replace('_', ' ')}. The study was finished as the result it is, without asking.")
    return out


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def plain(text, limit: int) -> str:
    """Model text as it may be shown: one paragraph, no web addresses (a link on the page comes from a search record)."""
    return " ".join(URL.sub("", str(text or "")).split())[:limit].strip()


def digit_tokens(text: str) -> list[str]:
    """Everything in `text` that carries a digit, one token each: "0.047", ".93", "3,750", "1e-3", and also "x47",
    "2.5x" or "1.2.3", which are not numbers and so can never be confirmed as one. "300-step" gives "300"."""
    out = []
    for run in RUN.findall(text or ""):
        run = run.rstrip(".,+-").lstrip(",+")
        if NUMERIC.fullmatch(run):
            out.append(run)
        else:
            out += [p.strip(".,") for p in re.split(r"[+\-]", run) if re.search(r"\d", p)]
    return [x for x in out if x]


def as_number(tok: str) -> float | None:
    if not NUMERIC.fullmatch(tok or ""):
        return None
    try:
        return abs(float(tok.replace(",", "")))
    except ValueError:
        return None


def numbers_in(text: str) -> set[float]:
    return {v for v in (as_number(t) for t in digit_tokens(text)) if v is not None}


def _stands_in(tok: str, src: str) -> bool:
    return bool(re.search(r"(?<![\w.])" + re.escape(tok.lower()) + r"(?![\w]|[.,]\d)", src))


def unsupported_quantities(text: str, source: str) -> list[str]:
    """What `text` states as a quantity that `source` does not: a number whose value is not a number of the source,
    a digit-bearing token that is neither a number nor a name the source writes ("x47"), and a quantity in words
    ("seven of ten", "twice", "three times", "five-fold", "percent") that the source does not write."""
    have, src = numbers_in(source), (source or "").lower()
    bad = []
    for tok in digit_tokens(text):
        v = as_number(tok)
        if (v not in have) if v is not None else not _stands_in(tok, src):
            bad.append(tok)
    for w in QUANTITY.findall(text or ""):
        w = w.lower()
        if not _stands_in(w, src) and CARDINAL.get(w) not in have:
            bad.append(w)
    return bad


def names_other_work(text: str, source: str) -> bool:
    """True when `text` names something the source does not. A citation marker ("et al.", a year in brackets, a venue,
    an arXiv id or DOI) always counts: papers are named by record id. So does a name with a year, a quoted title or a
    run of capitalised words that the source does not write, and any capitalised word inside a sentence that is not a
    word of the source (a surname, a method, a system). A sentence's first word passes when it is an ordinary word or
    shares its stem with a word of the source."""
    text = text or ""
    if CITED.search(text):
        return True
    src = " ".join((source or "").lower().replace("’", "'").split())
    for m in ET_AL.finditer(text):              # "Power et al." is allowed only where the source itself writes "Power et al."
        if not m.group(1) or not re.search(r"\b" + re.escape(m.group(1).lower()) + r",? et\.? al\b", src):
            return True
    for m in NAMED_WORK.finditer(text):
        if " ".join(m.group(0).lower().strip("\"'“”").split()) not in src:
            return True
    for m in TITLE_RUN.finditer(text):          # a run of capitalised words: a title, unless the source writes it (a sentence's first word aside)
        run = " ".join(m.group(0).lower().split())
        if run not in src and run.split(" ", 1)[-1] not in src:
            return True
    known = set(re.findall(r"[a-z0-9]+", src))

    def ordinary(part: str, first: bool) -> bool:
        if part in known or part in COMMON:
            return True
        return first and len(part) >= 5 and any(k.startswith(part[:5]) for k in known)

    for sentence in re.split(r"(?<=[.!?:;])\s+", text):
        for i, w in enumerate(re.findall(r"[A-Za-z][\w'\u2019-]*", sentence)):
            if not any(ch.isupper() for ch in w):
                continue
            if re.search(r"[\d_]", w):          # "H1", "cond1000", "steps_to_tol": a token with a digit is the quantity check's business
                if w.lower() not in src:
                    return True
                continue
            base = re.sub(r"['’]s$", "", w.lower())
            first = i == 0 and w[1:] == w[1:].lower()       # plainly capitalised at the start of a sentence
            if not all(ordinary(p, first) for p in re.split(r"['’-]", base) if p):
                return True
    return False


def words(text: str) -> list[str]:
    return [w for w in norm_title(text).split() if len(w) > 2 and w not in STOP]


# =============================================================================== novelty: the search
def brief_text(brief: dict) -> str:
    return " ".join([str(brief.get("title", "")), str(brief.get("question", "")), str(brief.get("method", "")),
                     " ".join(map(str, brief.get("hypotheses") or []))])


def fingerprint(brief: dict) -> str:
    """What the search is about. A brief changed only in its seeds or its plan is the same idea: it is not searched again."""
    return hashlib.sha256(json.dumps([brief.get(k) for k in ("title", "question", "method", "hypotheses")], sort_keys=True).encode()).hexdigest()[:16]


def fallback_queries(brief: dict) -> list[str]:
    """Queries made from the brief's own words, for a backend with no model and for a model that returned none."""
    def key(text: str, n: int) -> str:
        seen, out = set(), []
        for w in words(text):
            if w not in seen:
                seen.add(w)
                out.append(w)
        return " ".join(out[:n])

    cands = [key(str(brief.get("title", "")), 9), key(str(brief.get("question", "")), 10), key(str(brief.get("method", "")), 10),
             key(str(brief.get("title", "")) + " " + " ".join(map(str, brief.get("baselines") or [])), 10)]
    return clean_queries(cands)


def clean_queries(raw, limit: int = MAX_QUERIES) -> list[str]:
    out, seen = [], set()
    for q in raw if isinstance(raw, (list, tuple)) else []:
        q = plain(q, 200)
        k = norm_title(q)
        if len(k) >= 6 and k not in seen:
            seen.add(k)
            out.append(q)
    return out[:limit]


class ScholarSearch:
    """One query against every index, each behind its own failure: an index that is down is recorded,
    never guessed around. `rh/netpace.py` paces the calls across every process on this machine."""

    def __call__(self, query: str, limit: int = PER_QUERY) -> dict:
        from rh import lit
        papers, answered, failed = [], [], {}
        for name, call in (("arxiv", lambda: lit.arxiv_search(query, limit, retries=2, timeout=30)),
                           ("s2", lambda: lit.s2_search(query, limit, retries=2, timeout=30)),
                           ("openalex", lambda: lit.openalex_search(query, limit, retries=2, timeout=30)),
                           ("openreview", lambda: lit.openreview_search(query, limit))):
            try:
                papers += call()
                answered.append(name)
            except Exception as e:              # network, rate limit, a changed reply: this index did not answer
                failed[name] = f"{type(e).__name__}: {str(e)[:160]}"
        return {"papers": papers, "answered": answered, "failed": failed}


def paper_record(it: dict) -> dict | None:
    """A search hit as the platform keeps it. The address is built from the record's own identifier."""
    title = " ".join(str(it.get("title") or "").split())
    if len(title) < 8:
        return None
    arxiv = str(it.get("arxiv") or (it.get("id") if it.get("source") == "arxiv" else "") or "").strip()
    arxiv = re.sub(r"v\d+$", "", arxiv) if re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", arxiv) else ""
    doi = str(it.get("doi") or "").strip()
    doi = doi if re.fullmatch(r"10\.\d{4,9}/\S{1,200}", doi) else ""
    given = str(it.get("url") or "").strip()
    url = f"https://arxiv.org/abs/{arxiv}" if arxiv else f"https://doi.org/{doi}" if doi else given
    if not re.match(r"https?://[^\s<>\"']+$", url):
        return None
    year = it.get("year")
    authors = [" ".join(str(a).split())[:80] for a in (it.get("authors") or []) if str(a or "").strip()][:8]
    return {"source": str(it.get("source") or ""), "title": title[:300], "authors": authors,
            "year": int(year) if isinstance(year, (int, float)) and 1800 < year < 2200 else None,
            "venue": " ".join(str(it.get("venue") or "").split())[:120], "abstract": " ".join(str(it.get("abstract") or "").split())[:3000],
            "url": url[:400], "arxiv": arxiv or None, "doi": doi or None,
            "citations": int(it["citations"]) if isinstance(it.get("citations"), (int, float)) else None}


def merge(found: dict[str, dict], hits: list[dict]) -> None:
    """Add hits to `found` (keyed by identifier, else title). The same paper from two indexes is one record:
    the longer abstract wins and the identifiers are joined."""
    for it in hits:
        rec = paper_record(it) if isinstance(it, dict) else None
        if not rec:
            continue
        keys = [k for k in (rec["arxiv"] and "arxiv:" + rec["arxiv"], rec["doi"] and "doi:" + rec["doi"].lower(),
                            "title:" + norm_title(rec["title"])[:90]) if k]
        have = next((found[k] for k in keys if k in found), None)
        if have is None:
            have = rec
        else:
            if len(rec["abstract"]) > len(have["abstract"]):
                have["abstract"] = rec["abstract"]
            for k in ("arxiv", "doi", "year", "venue", "citations"):
                have[k] = have[k] or rec[k]
            if rec["arxiv"] and not have["url"].startswith("https://arxiv.org/abs/"):
                have["url"] = rec["url"]
            have["authors"] = have["authors"] or rec["authors"]
        for k in keys:
            found[k] = have


def shortlist(found: dict[str, dict], brief: dict, n: int = SHORTLIST) -> list[dict]:
    """The records the judgement reads: the ones whose title and abstract share most with the brief."""
    want = set(words(brief_text(brief)))
    title = str(brief.get("title", ""))
    uniq = list({id(r): r for r in found.values()}.values())

    def score(r: dict) -> float:
        t, a = set(words(r["title"])), set(words(r["abstract"]))
        return 3.0 * len(want & t) / max(1, len(t)) + len(want & a) / max(1, len(want)) + 2.0 * similarity(title, r["title"]) \
            + (0.0 if r["abstract"] else -0.5)

    ranked = sorted(uniq, key=lambda r: (-score(r), r["title"]))[:n]
    return [{**r, "id": f"P{i}"} for i, r in enumerate(ranked, 1)]


def label(p: dict) -> str:
    """How a paper is named in running text: first author's surname and the year."""
    first = (p.get("authors") or ["Anonymous"])[0].split()
    return f"{first[-1] if first else 'Anonymous'}{' et al.' if len(p.get('authors') or []) > 1 else ''} {p.get('year') or 'n.d.'}"


# =============================================================================== novelty: checking the judgement
def _sentences(text: str) -> list[str]:
    """Sentences of an abstract. "Fig. 3", "Eq. 2", "e.g. X", "et al. Y" do not end one."""
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(])", text or "")
    out: list[str] = []
    for s in parts:
        if out and re.search(r"(?:\b(?:Fig|Figs|Eq|Eqs|Sec|Tab|No|vs|cf|al|e\.g|i\.e|approx|resp|Ref|Refs|App|Thm|Prop|Lem|Alg|Def)\.)$", out[-1]):
            out[-1] += " " + s
        else:
            out.append(s)
    return [s.strip() for s in out if s.strip()]


def quote_in(quote: str, source: str) -> str | None:
    """The sentence(s) of `source` in which `quote` stands word for word (spacing, case and typographic quotes aside),
    as the source writes them; None when it does not. Whole sentences, because a clause cut out of one can say the
    opposite of it ("does not improve accuracy" -> "improve accuracy")."""
    def squash(s: str) -> str:
        s = s.translate(str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-"}))
        return s.lower()

    q, src = " ".join(squash(str(quote or "")).split()).strip(" .\"'"), " ".join(str(source or "").split())
    if len(q) < 12:
        return None
    at = squash(src).find(q)
    if at < 0:
        return None
    start, spans = 0, []
    for s in _sentences(src):                   # the sentences in order, with where each stands
        i = src.find(s, start)
        spans.append((i, i + len(s)))
        start = i + len(s)
    inside = [(i, j) for i, j in spans if i < at + len(q) and j > at]
    whole = src[inside[0][0]:inside[-1][1]] if inside else ""
    return whole if 0 < len(whole) <= 700 else None      # too long to show whole: not shown at all


def validate_assessment(raw: dict, papers: list[dict], brief: dict) -> dict:
    """The model's judgement, kept only where the search records bear it out. Returns the assessment that may be
    shown, with `dropped` counting what was removed and why."""
    by_id = {p["id"]: p for p in papers}
    dropped = {"unknown_papers": 0, "unquoted_results": 0, "unsupported_numbers": 0, "named_from_memory": 0}
    brief_src = brief_text(brief) + " " + " ".join(map(str, (brief.get("baselines") or []) + (brief.get("tasks") or []) + (brief.get("metrics") or [])))
    corpus = brief_src + " " + " ".join(p["title"] + " " + p["abstract"] for p in papers)

    def cite(text: str) -> str:
        """Paper ids in running text become author and year; an id the search did not return is taken out."""
        def sub(m):
            p = by_id.get(m.group(0))
            if not p:
                dropped["unknown_papers"] += 1
                return "(a paper that is not in the search results)"
            return label(p)
        return re.sub(r"\bP\d{1,3}\b", sub, text)

    def checked(text, limit: int, source: str, fallback: str = "") -> str:
        """Model text, or `fallback` when it states a quantity the source does not or names work from memory."""
        text = plain(text, limit)
        bare = re.sub(r"\bP\d{1,3}\b", " ", text)
        if names_other_work(bare, source):
            dropped["named_from_memory"] += 1
            return fallback
        if unsupported_quantities(bare, source):
            dropped["unsupported_numbers"] += 1
            return fallback
        return cite(text)

    raw = raw if isinstance(raw, dict) else {}
    closest, seen = [], set()
    for c in (raw.get("closest") if isinstance(raw.get("closest"), list) else [])[:10]:
        p = by_id.get(str((c or {}).get("ref") if isinstance(c, dict) else "").strip())
        if not p:
            dropped["unknown_papers"] += 1
            continue
        if p["id"] in seen:
            continue
        seen.add(p["id"])
        own = p["title"] + " " + p["abstract"] + " " + brief_src
        first = (_sentences(p["abstract"]) or [""])[0][:400]
        reading = checked(c.get("what_it_did"), 500, own)
        reported = quote_in(c.get("reported_result"), p["abstract"]) if c.get("reported_result") else None
        if c.get("reported_result") and not reported:
            dropped["unquoted_results"] += 1
        closest.append({"id": p["id"], "level": c.get("level") if c.get("level") in LEVELS else "related",
                        "reading": reading or first, "reading_by": "model" if reading else "abstract",
                        "reported": reported, "overlap": checked(c.get("overlap"), 400, own)})
    closest = closest[:8]
    novelty = str(raw.get("novelty") or "").strip().lower()
    novelty = novelty if novelty in ("low", "moderate", "high") else "unverified"
    if novelty != "unverified" and any(c["level"] == "same" for c in closest):
        novelty = "low"                         # a paper judged to do the same thing: the rule, whatever the headline says
    pivots = []
    for v in (raw.get("pivots") if isinstance(raw.get("pivots"), list) else [])[:5]:
        v = v if isinstance(v, dict) else {"direction": v}
        direction = checked(v.get("direction"), 320, corpus)
        if len(direction) >= 12:
            pivots.append({"direction": direction, "why": checked(v.get("why"), 420, corpus)})
    withheld = ("The model's reasoning is not shown: it stated a figure or named work that is not in the search results. "
                "The papers below are the records the search returned.") if plain(raw.get("reasoning"), 1400) else ""
    return {"novelty": novelty, "reasoning": checked(raw.get("reasoning"), 1400, corpus, withheld),
            "gap": checked(raw.get("gap"), 700, corpus), "closest": closest, "pivots": pivots,
            "more_queries": clean_queries(raw.get("more_queries"), MAX_FOLLOW_UP), "dropped": dropped}


def lexical_assessment(brief: dict, papers: list[dict]) -> dict:
    """A judgement without a model, for the demo backend: titles are compared as strings, each paper is described
    by its own first sentence and its result is the first sentence of its abstract that carries a number."""
    title = str(brief.get("title", ""))
    scored = sorted(((similarity(title, p["title"]), p) for p in papers), key=lambda x: (-x[0], x[1]["id"]))
    closest = []
    for sim, p in scored[:5]:
        level = "same" if sim >= 0.85 else "close" if sim >= 0.6 else "related"
        sents = _sentences(p["abstract"])
        closest.append({"ref": p["id"], "level": level, "what_it_did": sents[0][:400] if sents else "",
                        "reported_result": next((s for s in sents if re.search(r"\d", s)), None),
                        "overlap": "Its title is close to this study's title." if level != "related" else ""})
    same, close = sum(c["level"] == "same" for c in closest), sum(c["level"] == "close" for c in closest)
    novelty = "low" if same or close >= 2 else "moderate"
    return {"novelty": novelty,
            "reasoning": ("The demo backend has no language model: it compared titles as strings. "
                          + ("A paper with nearly this title exists." if same else "Several papers have close titles." if close >= 2
                             else "No paper with a close title was found, which says nothing about papers with other titles.")),
            "gap": "", "closest": closest,
            "pivots": ([{"direction": "Test a regime the closest paper did not: another task family, scale or noise level.",
                         "why": "A generic suggestion from the demo backend, not a reading of the papers."},
                        {"direction": "Ask why the known effect holds, with an ablation the closest paper does not have.",
                         "why": "A generic suggestion from the demo backend, not a reading of the papers."}] if novelty == "low" else [])}


def survey(brief: dict, backend, searcher: Callable | None = None, emit: Callable[[str], None] | None = None,
           deadline_s: float = 420.0) -> dict:
    """One round of the novelty gate: queries, the search, the judgement, its validation, the rule.
    Never raises: a search or a judgement that could not be made is a report that says so."""
    say = emit or (lambda _m: None)
    searcher = searcher or ScholarSearch()
    started, found, answered, failed, asked = time.time(), {}, set(), {}, []
    try:
        queries = clean_queries(backend.novelty_queries(brief)) if hasattr(backend, "novelty_queries") else []
    except Exception as e:
        queries = []
        say(f"Search terms from the model were not available ({str(e)[:120]}); using the brief's own words")
    queries = queries or fallback_queries(brief)

    def search(batch: list[str]) -> None:
        for q in batch:
            if time.time() - started > deadline_s:
                say("The search ran out of time; judging what was found so far")
                return
            try:
                res = searcher(q, PER_QUERY)
            except Exception as e:              # a searcher that breaks outright: every index failed for this query
                res = {"papers": [], "answered": [], "failed": {"search": f"{type(e).__name__}: {str(e)[:160]}"}}
            merge(found, res.get("papers") or [])
            answered.update(res.get("answered") or [])
            for k, v in (res.get("failed") or {}).items():
                failed.setdefault(k, str(v)[:200])
            asked.append(q)
            say(f"Searched: {q} ({len({id(r) for r in found.values()})} papers so far)")

    def judge(papers: list[dict]) -> dict:
        if not papers:
            return validate_assessment({}, papers, brief)
        try:
            raw = backend.assess_novelty(brief, papers) if hasattr(backend, "assess_novelty") else lexical_assessment(brief, papers)
        except Exception as e:
            say(f"The judgement could not be made: {str(e)[:200]}")
            return {**validate_assessment({}, papers, brief), "error": str(e)[:300]}
        return validate_assessment(raw, papers, brief)

    search(queries)
    papers = shortlist(found, brief)
    assessment = judge(papers)
    follow = [q for q in assessment.get("more_queries") or [] if norm_title(q) not in {norm_title(a) for a in asked}]
    if follow and time.time() - started < deadline_s:
        say("Following up on what the first search turned up")
        before = len({id(r) for r in found.values()})
        search(follow)
        if len({id(r) for r in found.values()}) > before:
            papers = shortlist(found, brief)
            assessment = judge(papers)
    for k in [k for k in failed if k in answered]:       # an index that answered some query did answer
        failed.pop(k)
    by_id = {p["id"]: p for p in papers}
    enough = len(answered) >= MIN_SOURCES and bool(papers)
    verdict = assessment["novelty"] if enough else "unverified"
    why = ""
    if not enough:
        why = (f"Only {len(answered)} of the scholarly indexes answered, so the search is not a search of the literature."
               if papers else "The search returned no papers: the indexes did not answer, or nothing matched the search terms.")
    elif verdict == "unverified":
        why = "The papers were found, but the judgement of how close they are could not be made."
    shown = []
    for c in assessment["closest"]:
        p = by_id[c["id"]]
        shown.append({**{k: p[k] for k in ("title", "authors", "year", "venue", "url", "arxiv", "doi", "source")},
                      "label": label(p), "abstract": p["abstract"][:900], **{k: c[k] for k in ("level", "reading", "reading_by", "reported", "overlap")}})
    named = {c["id"] for c in assessment["closest"]}
    return {"at": now(), "fingerprint": fingerprint(brief), "queries": asked,
            "sources": {"answered": sorted(answered), "failed": failed}, "found": len({id(r) for r in found.values()}), "read": len(papers),
            "verdict": verdict, "stop": verdict in ("low", "unverified"), "why_unverified": why,
            "reasoning": assessment["reasoning"], "gap": assessment["gap"], "closest": shown, "pivots": assessment["pivots"],
            "also_read": [{"title": p["title"], "url": p["url"], "year": p["year"], "label": label(p)} for p in papers if p["id"] not in named][:32],
            "dropped": assessment["dropped"], "judge": str(getattr(backend, "model", "") or getattr(backend, "name", "")),
            "seconds": round(time.time() - started, 1)}


def novelty_view(novelty: dict | None) -> dict | None:
    """What the study page gets: the latest round in full, the earlier ones in a line each."""
    rounds = (novelty or {}).get("rounds") or []
    if not rounds:
        return None
    last = rounds[-1]
    return {"rounds": len(rounds), "max_rounds": NOVELTY_MAX_ROUNDS, "can_search_again": len(rounds) < NOVELTY_MAX_ROUNDS,
            "note_min": NOTE_MIN, **{k: last.get(k) for k in (
                "at", "queries", "sources", "found", "read", "verdict", "stop", "why_unverified", "reasoning", "gap", "closest",
                "pivots", "also_read", "dropped", "judge", "action", "note", "repeated", "hold", "by")},
            "source_names": SOURCE_NAMES,
            "history": [{"round": i, "at": r.get("at"), "verdict": r.get("verdict"), "action": r.get("action"), "by": r.get("by"), "note": (r.get("note") or "")[:300],
                         "closest": [c.get("label") for c in (r.get("closest") or [])[:3]]} for i, r in enumerate(rounds[:-1], 1)]}


def novelty_blocks(novelty: dict | None) -> bool:
    """True while the latest search stopped the study and its owner has not chosen to continue with the idea."""
    rounds = (novelty or {}).get("rounds") or []
    if not rounds:
        return False
    last = rounds[-1]
    if last.get("stop"):
        return last.get("action") != "proceed"
    return bool(last.get("hold")) and last.get("action") in (None, "abandon")     # Hands-on: the report waits to be confirmed


def novelty_md(novelty: dict, brand: str = "the platform") -> str:
    """The prior-work report as it goes into the study repository (literature/novelty_gate.md)."""
    rounds = (novelty or {}).get("rounds") or []
    if not rounds:
        return ""
    r = rounds[-1]
    names = ", ".join(SOURCE_NAMES.get(s, s) for s in r["sources"]["answered"]) or "no index"
    out = [f"# Prior work: the novelty check before this study", "",
           f"Written by {brand} before the study was approved. The platform searched {names} with the queries below, "
           f"found {r['found']} papers and read the titles and abstracts of the {r['read']} closest to the brief. Every paper "
           "listed is a record one of those indexes returned; results are quoted from the abstracts as the authors reported "
           "them, and none of them was measured here.", "",
           f"- Judgement: novelty **{r['verdict']}**" + (f" ({r['why_unverified']})" if r.get("why_unverified") else ""),
           f"- Search rounds for this study: {len(rounds)}", f"- Queries: " + "; ".join(f"`{q}`" for q in r["queries"])]
    if r["sources"]["failed"]:
        out.append("- Indexes that did not answer: " + ", ".join(SOURCE_NAMES.get(s, s) for s in r["sources"]["failed"]))
    decided = next((x for x in reversed(rounds) if x.get("action") == "proceed"), None)
    if decided and decided.get("stop"):
        who = ("**The study was continued automatically although the check stopped it** (the owner's autonomy setting is Autopilot, "
               if decided.get("by") == "autopilot" else
               f"**The owner chose to continue with this idea although the check stopped the study** ({decided.get('by', 'owner')}, ")
        out += ["", who + f"{decided.get('decided', '')})" + (f": {decided['note']}" if decided.get("note") and decided.get("by") != "autopilot" else "."),
                "The paper must say what the closest work already showed and where this study differs." if r.get("closest") else
                "No prior work was read for this idea: the paper must not claim that none exists."]
    if r.get("reasoning"):
        out += ["", "## Judgement", r["reasoning"]]
    if r.get("gap"):
        out += ["", "## What the existing work leaves open", r["gap"]]
    out += ["", "## Closest papers"]
    for i, c in enumerate(r["closest"], 1):
        ident = f"arXiv:{c['arxiv']}" if c.get("arxiv") else f"doi:{c['doi']}" if c.get("doi") else "no arXiv id or DOI"
        out += ["", f"### {i}. {c['title']}", f"{', '.join(c['authors'][:6]) or 'Authors not listed'} ({c['year'] or 'n.d.'}). "
                    f"{c['venue'] or ''} <{c['url']}> ({ident}). Closeness: {c['level']}.", "",
                f"- What it did ({'the model reading the abstract' if c['reading_by'] == 'model' else 'first sentence of the abstract'}): {c['reading']}"]
        if c.get("reported"):
            out.append(f"- Reported result (quoted from the abstract): \"{c['reported']}\"")
        if c.get("overlap"):
            out.append(f"- Overlap with this study: {c['overlap']}")
    if r.get("also_read"):
        out += ["", "## Also read", ""] + [f"- {p['title']} ({p['year'] or 'n.d.'}) <{p['url']}>" for p in r["also_read"]]
    history = [x for x in rounds[:-1] if x.get("action")]
    if history:
        out += ["", "## Earlier rounds", ""] + [
            f"- Round {i}: novelty {x.get('verdict')}; the owner chose to {x.get('action')}" + (f": {x['note']}" if x.get("note") else "")
            for i, x in enumerate(rounds[:-1], 1) if x.get("action")]
    return "\n".join(out) + "\n"


def write_novelty_files(folder: Path, novelty: dict | None, brand: str = "the platform") -> bool:
    """literature/novelty_gate.md and .json under `folder` (the study workspace, or the folder the assistant reads
    before a workspace exists). False when there is no report to write."""
    text = novelty_md(novelty or {}, brand)
    if not text:
        return False
    lit = Path(folder) / "literature"
    lit.mkdir(parents=True, exist_ok=True)
    (lit / "novelty_gate.md").write_text(text)
    (lit / "novelty_gate.json").write_text(json.dumps(novelty, indent=1) + "\n")
    return True


# =============================================================================== theory: the predictions
def _manifest(ws: Path) -> dict:
    import yaml
    try:
        ry = yaml.safe_load((Path(ws) / "research.yaml").read_text()) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    return ry if isinstance(ry, dict) else {}


def read_predictions(ws: Path) -> list[dict]:
    """The study's hypotheses from research.yaml. A hypothesis is checkable when its `test` is a mapping
    {metric, system, versus, expect: higher|lower, task?, group?}; anything else is kept as text only."""
    out = []
    listed = _manifest(ws).get("hypotheses")
    for i, h in enumerate((listed if isinstance(listed, list) else [])[:12], 1):
        h = h if isinstance(h, dict) else {"statement": h}
        t = h.get("test")
        test = None
        if isinstance(t, dict) and all(str(t.get(k) or "").strip() for k in ("metric", "system", "versus")) \
                and str(t.get("expect") or "").strip().lower() in ("higher", "lower"):
            test = {"metric": str(t["metric"]).strip(), "system": str(t["system"]).strip(), "versus": str(t["versus"]).strip(),
                    "expect": str(t["expect"]).strip().lower(), "task": str(t.get("task") or "").strip() or None,
                    "group": str(t.get("group") or "main").strip() or "main"}
        out.append({"id": plain(h.get("id") or f"H{i}", 16), "statement": plain(h.get("statement"), 600), "test": test})
    return out


def snapshot_predictions(ws: Path) -> dict:
    """The predictions as they stand now, with how many main-group runs existed when they were read: taken by the
    platform when the study's first phase ends, so a prediction rewritten after the results is seen to differ."""
    main = [r for r in registry.read_rows(ProjectPaths(Path(ws)).runs) if r.get("group") == "main" and r.get("status") == "ok"]
    return {"at": now(), "hypotheses": read_predictions(ws), "main_runs_at_registration": len(main)}


def _num(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return float(f"{x:.6g}") if math.isfinite(x) else None


def _side(values: dict[int, float]) -> dict:
    import numpy as np
    v = np.array([values[s] for s in sorted(values)], dtype=float)
    return {"mean": _num(v.mean()) if len(v) else None, "std": _num(v.std(ddof=1)) if len(v) > 1 else None, "n": int(len(v)),
            "seeds": sorted(int(s) for s in values)}


def compare(a: dict[int, float], b: dict[int, float], expect: str, alpha: float = ALPHA) -> dict:
    """One prediction on one task: values per seed of the system (`a`) and of what it is compared with (`b`)."""
    import numpy as np
    out = {"a": _side(a), "b": _side(b), "diff": None, "p": None, "test": None, "outcome": "untestable", "note": ""}
    if not a or not b:
        out["note"] = "no logged runs for " + ("either system" if not a and not b else "the system" if not a else "the comparison")
        return out
    va, vb = np.array([a[s] for s in sorted(a)], float), np.array([b[s] for s in sorted(b)], float)
    diff = float(va.mean() - vb.mean())
    out["diff"] = _num(diff)
    as_predicted = diff > 0 if expect == "higher" else diff < 0
    if len(va) < 2 or len(vb) < 2:
        out.update(outcome="inconclusive", note="fewer than two seeds on one side: no test is possible")
        return out
    if diff == 0:
        out.update(outcome="inconclusive", note="the two means are equal")
        return out
    from scipy import stats as sps
    paired = sorted(a) == sorted(b)
    spread = float(np.std(va - vb)) if paired else float(np.std(va) + np.std(vb))
    if spread == 0:                             # every seed gives the same difference: there is no noise to test against
        p, out["test"] = 0.0, "no variation across seeds"
    else:
        p = float(sps.ttest_rel(va, vb).pvalue if paired else sps.ttest_ind(va, vb, equal_var=False).pvalue)
        out["test"] = "paired t-test over seeds" if paired else "Welch t-test"
    out["p"] = _num(p)
    if p is None or not math.isfinite(p) or p >= alpha:
        out.update(outcome="inconclusive", note=("the difference leans the predicted way" if as_predicted else "the difference leans against the prediction")
                                                + f" and is within the noise of the seeds (p >= {alpha:g})")
    else:
        out["outcome"] = "supported" if as_predicted else "contradicted"
    return out


def theory_check(ws: Path, registered: dict | None = None, alpha: float = ALPHA) -> dict:
    """Evaluate the study's predictions against its run registry. Only rows `rh run` produced whose records check
    out against their logs are used; every number in the result is a statistic of those rows."""
    ws = Path(ws)
    pp, ry = ProjectPaths(ws), _manifest(ws)
    rows = registry.read_rows(pp.runs)
    excluded, usable = [], []
    problems = {id(row): found for row, found in registry.verify_rows(ws, rows)}
    for row in rows:
        if row.get("status") != "ok" or not row.get("metrics"):
            continue
        ident = {"run_id": row.get("run_id"), "system": row.get("name"), "task": row.get("task"), "seed": row.get("seed")}
        if registry.is_hand_logged(row):
            excluded.append({**ident, "why": "logged by hand, not produced by a run"})
        elif problems.get(id(row)):
            excluded.append({**ident, "why": "; ".join(problems[id(row)][:2])[:300]})
        else:
            usable.append(row)

    def values(group: str, system: str, task: str, metric: str) -> dict[int, float]:
        out = {}
        for r in usable:                        # a seed logged twice: the later row stands, as in the tables
            if r.get("group") == group and r.get("name") == system and str(r.get("task")) == task and metric in r["metrics"]:
                v = _num(r["metrics"][metric])
                if v is not None:
                    out[int(r.get("seed") or 0)] = float(r["metrics"][metric])
        return out

    def tasks_of(group: str, metric: str) -> list[str]:
        return sorted({str(r.get("task")) for r in usable if r.get("group") == group and metric in r["metrics"]})

    current = read_predictions(ws)
    # The platform's copy from before the runs is what is evaluated, even when it holds no checkable prediction (the
    # comparison below then falls back to the method against its best baseline): a prediction that appears in
    # research.yaml only afterwards is never treated as registered.
    snap = isinstance(registered, dict) and isinstance(registered.get("hypotheses"), list)
    reg = registered["hypotheses"] if snap else None
    hyps = reg if snap else current
    registration = {"registered_at": registered.get("at") if snap else None, "by_platform_snapshot": snap,
                    "changed_since": snap and [(h["id"], h["test"]) for h in reg] != [(h["id"], h["test"]) for h in current],
                    "after_main_runs": snap and int(registered.get("main_runs_at_registration") or 0) > 0}
    predictions = []
    for h in hyps:
        t = h.get("test")
        if not t:
            predictions.append({"id": h["id"], "statement": h["statement"], "test": None, "rows": [], "outcome": "untestable",
                                "note": "written as text only: no rule can evaluate it"})
            continue
        rows_ = []
        for task in ([t["task"]] if t["task"] else tasks_of(t["group"], t["metric"])):
            rows_.append({"task": task, "system": t["system"], "versus": t["versus"], "metric": t["metric"], "expect": t["expect"],
                          **compare(values(t["group"], t["system"], task, t["metric"]), values(t["group"], t["versus"], task, t["metric"]),
                                    t["expect"], alpha)})
        predictions.append({"id": h["id"], "statement": h["statement"], "test": t, "rows": rows_, "outcome": _overall(rows_),
                            "note": "" if rows_ else "no logged runs carry this metric"})
    source = "registered"
    if not any(p["outcome"] != "untestable" for p in predictions):
        # no prediction a rule can evaluate: the comparison every study implies, the method against its best baseline
        source, default = "default", []
        metrics = ry.get("metrics") if isinstance(ry.get("metrics"), dict) else {}
        amb = ry.get("ambition") if isinstance(ry.get("ambition"), dict) else {}
        metric = str(amb.get("primary_metric") or next(iter(metrics), "") or "")
        spec = metrics.get(metric) if isinstance(metrics.get(metric), dict) else {}
        expect = "higher" if spec.get("higher_is_better", True) else "lower"
        method = str((ry.get("method") or {}).get("name") or "") if isinstance(ry.get("method"), dict) else ""
        for task in tasks_of("main", metric) if metric and method else []:
            ours = values("main", method, task, metric)
            base = {}
            for r in usable:
                if r.get("group") == "main" and r.get("kind") == "baseline" and str(r.get("task")) == task and metric in r["metrics"]:
                    base.setdefault(r["name"], values("main", r["name"], task, metric))
            if not ours or not base:
                continue
            mean = lambda d: sum(d.values()) / len(d)
            best = (max if expect == "higher" else min)(base, key=lambda k: mean(base[k]))
            row = {"task": task, "system": method, "versus": best, "metric": metric, "expect": expect, **compare(ours, base[best], expect, alpha)}
            default.append({"id": f"D{len(default) + 1}", "test": {"metric": metric, "system": method, "versus": best, "expect": expect, "task": task, "group": "main"},
                            "statement": f"{method} is {'higher' if expect == 'higher' else 'lower'} than the best baseline ({best}) on {metric}, task {task}.",
                            "rows": [row], "outcome": row["outcome"], "note": ""})
        predictions = predictions + default      # the registered ones stay listed, as untestable
    tested = [p for p in predictions if p["outcome"] != "untestable"]
    if not tested:
        verdict = "not_tested"
    elif any(p["outcome"] == "contradicted" for p in tested):
        verdict = "contradicted"
    elif not any(p["outcome"] == "supported" for p in tested):
        verdict = "not_supported"
    else:
        verdict = "holding"
    return {"at": now(), "alpha": alpha, "source": source, "verdict": verdict, "pause": verdict in ("contradicted", "not_supported"),
            "predictions": predictions, "runs_used": len(usable), "excluded": excluded[:20], "registration": registration}


def _overall(rows: list[dict]) -> str:
    kinds = [r["outcome"] for r in rows if r["outcome"] != "untestable"]
    if not kinds:
        return "untestable"
    if "contradicted" in kinds:
        return "contradicted"
    return "supported" if all(k == "supported" for k in kinds) else "inconclusive"


def report_numbers(report: dict) -> tuple[list[float], str]:
    """What a text about the report may state: every number of the measured table and the counts beside it, and
    the report's own words (ids, statements, names of systems, tasks and metrics), in which a name such as
    "cond1000" may carry digits."""
    out = [float(report.get("alpha") or ALPHA), float(report.get("runs_used") or 0), float(len(report.get("predictions") or []))]
    text = []
    for p in report.get("predictions") or []:
        text += [str(p.get("id", "")), str(p.get("statement", ""))]
        for r in p.get("rows") or []:
            text += [str(r.get("task", "")), str(r.get("system", "")), str(r.get("versus", "")), str(r.get("metric", ""))]
            for side in (r.get("a") or {}, r.get("b") or {}):
                out += [x for x in (side.get("mean"), side.get("std"), side.get("n")) if x is not None] + [float(s) for s in side.get("seeds") or []]
            out += [x for x in (r.get("diff"), r.get("p")) if x is not None]
    out += [float(sum(p.get("outcome") == kind for p in report.get("predictions") or []))
            for kind in ("supported", "contradicted", "inconclusive", "untestable")]
    return out, " ".join(text)


def numbers_supported(text: str, allowed: list[float], names: str = "") -> bool:
    """True when every quantity written in `text` is one of `allowed` at the precision the text writes it with (a mean
    of 212.333 may be written 212.3 or 212), or is a number or a name that `names` writes. Nothing is converted: a share
    is not a percentage and a p-value of 0.0004 is not 0.04. A token that carries a digit and is not a number ("x47",
    "2.5x"), and a quantity in words ("twice", "seven of ten", "three times") that is neither written in `names` nor a
    count in `allowed`, are not supported."""
    src = (names or "").lower()
    named = numbers_in(names)
    exact = {abs(float(x)) for x in allowed} | named
    for tok in digit_tokens(text):
        v = as_number(tok)
        if v is None:
            if not _stands_in(tok, src):
                return False
            continue
        if v in named:
            continue
        if "e" in tok.lower():
            if not any(x and abs(abs(x) - v) <= abs(x) * 0.06 for x in allowed):
                return False
            continue
        body = tok.replace(",", "").lstrip("+-")
        dec = len(body.split(".")[1]) if "." in body else 0
        if not any(round(abs(x), dec) == v for x in allowed):
            return False
    for w in QUANTITY.findall(text or ""):
        w = w.lower()
        if not _stands_in(w, src) and CARDINAL.get(w) not in exact:
            return False
    return True


def plain_explanation(report: dict) -> str:
    """What the check found, in sentences the platform writes itself from the table."""
    parts = []
    for p in report.get("predictions") or []:
        if p["outcome"] == "untestable":
            continue
        for r in p["rows"]:
            if r["outcome"] == "untestable":
                continue
            a, b = r["a"], r["b"]
            parts.append(f"{p['id']} predicted {r['system']} {r['expect']} than {r['versus']} on {r['metric']} ({r['task']}). Measured: "
                         f"{r['system']} {a['mean']:g} over {a['n']} seeds, {r['versus']} {b['mean']:g} over {b['n']} seeds"
                         + (f", p = {r['p']:.3g}" if r.get("p") is not None else "") + f". Outcome: {r['outcome']}"
                         + (f" ({r['note']})" if r.get("note") else "") + ".")
    head = {"contradicted": "The measured results contradict at least one registered prediction.",
            "not_supported": "The measured results support none of the registered predictions.",
            "holding": "The measured results support the registered predictions that could be tested.",
            "not_tested": "No prediction could be tested against the logged runs."}[report.get("verdict", "not_tested")]
    return " ".join([head] + parts)


GENERIC_ALTERNATIVES = [
    {"direction": "Narrow the claim to the tasks or conditions where the measured difference goes the predicted way, and test only that.",
     "why": "A smaller claim the runs support is a result; a broad one they contradict is not."},
    {"direction": "Change one part of the method that the measurements point at, state a new prediction, and run the main comparison again.",
     "why": "The earlier runs stay in the registry and the paper reports that the first prediction did not hold."},
    {"direction": "Keep the method and report the negative result with an analysis of why the prediction failed.",
     "why": "This is what continuing does: no new claim, an honest account of what was measured."},
]


def validate_explanation(raw: dict | None, report: dict, brief_words: str = "") -> dict:
    """The model's account of a failed check, kept only if every quantity in it is in the measured table and it names
    nothing but what the report and the brief (`brief_words`) name."""
    allowed, names = report_numbers(report)
    vocabulary = names + " " + str(brief_words or "") + " t-test welch paired p alpha"      # what the account may name
    raw = raw if isinstance(raw, dict) else {}
    text = plain(raw.get("explanation"), 1800)
    ok = len(text) >= 40 and numbers_supported(text, allowed, names) and not names_other_work(text, vocabulary)
    alts = []
    for a in (raw.get("alternatives") if isinstance(raw.get("alternatives"), list) else [])[:5]:
        a = a if isinstance(a, dict) else {"direction": a}
        d, w = plain(a.get("direction"), 400), plain(a.get("why"), 400)
        if len(d) >= 12 and numbers_supported(d + " " + w, allowed, names) and not names_other_work(d + " " + w, vocabulary):
            alts.append({"direction": d, "why": w})
    return {"explanation": text if ok else plain_explanation(report), "explanation_by": "model" if ok else "platform",
            "alternatives": alts or GENERIC_ALTERNATIVES, "alternatives_by": "model" if alts else "platform"}


def theory_view(theory: dict | None) -> dict | None:
    rounds = (theory or {}).get("rounds") or []
    if not rounds:
        return None
    last = rounds[-1]
    revisions = sum(1 for r in rounds if r.get("action") == "revise")
    return {"rounds": len(rounds), "revisions": revisions, "can_revise": revisions < THEORY_MAX_REVISIONS, "max_revisions": THEORY_MAX_REVISIONS,
            "direction_limits": {"min": DIRECTION_MIN, "max": DIRECTION_MAX}, "cleared": bool((theory or {}).get("cleared")),
            **{k: last.get(k) for k in ("at", "alpha", "source", "verdict", "pause", "predictions", "runs_used", "excluded", "registration",
                                        "explanation", "explanation_by", "alternatives", "alternatives_by", "reexecuted", "action", "direction",
                                        "post_hoc", "hold", "by")},
            "history": [{"round": i, "at": r.get("at"), "verdict": r.get("verdict"), "action": r.get("action"),
                         "direction": (r.get("direction") or "")[:400]} for i, r in enumerate(rounds[:-1], 1)]}


def theory_md(theory: dict, brand: str = "the platform") -> str:
    """results/THEORY_CHECK.md: every round of the check and what the owner decided, for the repository's readers."""
    rounds = (theory or {}).get("rounds") or []
    if not rounds:
        return ""
    out = ["# Theory check", "",
           f"Written by {brand}, not by the study's author. After the main experiments the platform evaluates the study's registered "
           "predictions against the run registry (`results/runs.jsonl`): only rows produced by `rh run` whose records agree with "
           "their logs are used, and every number below is a statistic of those rows."]
    for i, r in enumerate(rounds, 1):
        out += ["", f"## Round {i} ({r.get('at', '')}): {str(r.get('verdict', '')).replace('_', ' ')}", ""]
        if r.get("post_hoc"):
            out += ["These predictions were written after the results of the earlier rounds were known.", ""]
        reg = r.get("registration") or {}
        if not reg.get("by_platform_snapshot") and not r.get("post_hoc"):
            out += ["The platform has no copy of the predictions from before the runs; the ones in research.yaml at the time of the check were evaluated.", ""]
        if reg.get("changed_since"):
            out += ["The predictions in research.yaml differ from the ones registered before the runs; the registered ones were evaluated.", ""]
        if reg.get("after_main_runs"):
            out += ["Main-group runs already existed when the predictions were registered.", ""]
        if r.get("source") == "default":
            out += ["No prediction was registered in a form a rule can evaluate, so the method was compared with its best baseline on the primary metric.", ""]
        out += ["| Prediction | Task | Metric | System (mean, sd, n) | Compared with (mean, sd, n) | p | Outcome |", "|---|---|---|---|---|---|---|"]
        for p in r.get("predictions") or []:
            for row in p.get("rows") or []:
                side = lambda name, s: f"{name}: {s['mean']}, {s['std']}, {s['n']}" if s.get("n") else f"{name}: no runs"
                out.append(f"| {p['id']} ({row['expect']}) | {row['task']} | {row['metric']} | {side(row['system'], row['a'])} | "
                           f"{side(row['versus'], row['b'])} | {row['p'] if row.get('p') is not None else ''} | {row['outcome']} |")
            if not p.get("rows"):
                out.append(f"| {p['id']} | | | | | | {p['outcome']}: {p.get('note', '')} |")
        out += [""] + [f"- {p['id']}: {p['statement']}" for p in r.get("predictions") or [] if p.get("statement")]
        if r.get("excluded"):
            out += ["", f"Rows left out ({len(r['excluded'])}): " + "; ".join(f"{e['run_id']} ({e['why']})" for e in r["excluded"][:6])]
        rx = r.get("reexecuted")
        if rx:
            out += ["", f"Before asking the owner the platform ran {rx['runs']} logged run(s) again: "
                        + ("every compared metric matched the registry." if rx["ok"] else "NOT every metric matched the registry.")]
        if r.get("hold") and not r.get("pause"):
            out += ["", "The owner's autonomy setting is Hands-on: the study waited for a confirmation although the check did not stop it."]
        if r.get("action") and r.get("by") == "autopilot":
            out += ["", f"**Continued automatically ({r.get('decided', '')}): the owner's autonomy setting is Autopilot. Nobody was asked.**"]
        elif r.get("action"):
            out += ["", f"**Decision of the owner ({r.get('by', 'owner')}, {r.get('decided', '')}): {r['action']}.**"]
            if r.get("direction"):
                out += ["", "\n".join("> " + line for line in str(r["direction"]).splitlines())]
    return "\n".join(out) + "\n"


def write_theory_files(ws: Path, theory: dict | None, brand: str = "the platform") -> bool:
    text = theory_md(theory or {}, brand)
    if not text:
        return False
    res = Path(ws) / "results"
    res.mkdir(parents=True, exist_ok=True)
    (res / "THEORY_CHECK.md").write_text(text)
    (res / "theory_check.json").write_text(json.dumps({"rounds": (theory or {}).get("rounds") or [],
                                                       "registered": (theory or {}).get("registered")}, indent=1) + "\n")
    return True
