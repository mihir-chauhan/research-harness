"""The job pipeline: seed -> clarifying questions -> brief -> repository -> research run -> checks.

Stations shown to the user (in order): clarify, brief, repo, literature, experiments, results,
paper, publish. The harness's own phases (novelty, setup, baselines, experiments, ablations,
results, improve, paper) are mapped onto them. Work happens on background threads; every state
change is written to SQLite so a page reload or a server restart loses nothing.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
from contextlib import contextmanager, nullcontext
import subprocess
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

from rh import checks as rh_checks
from rh import citations as rh_citations
from rh import gitops, registry
from rh.paths import ProjectPaths
from rh.stats import aggregate

from . import billing, blind, compute
from . import god
from . import swarm as swarm_view
from .agent import gitcred, jail
from .agent.backends import (AgentError, Cancelled, RunContext, _claude_env, default_python, guard_for, harness_env, jail_for, rh,
                             signal_guard, stop_tree)
from .db import DB
from . import mirror
from .queue import QueueFull, RunQueue
from .github import HOSTED_PROVIDERS, GitHub, GitHubAuthError, GitHubError, git

STATIONS = ["clarify", "brief", "repo", "literature", "experiments", "results", "paper", "publish"]     # "publish": submission and review
PHASE_TO_STATION = {"novelty": "literature", "setup": "experiments", "baselines": "experiments", "experiments": "experiments",
                    "ablations": "experiments", "results": "results", "improve": "results", "paper": "paper"}
ACTIVE = ("clarifying", "briefing", "queued", "running")

LICENSE_MIT = """MIT License

Copyright (c) {year} {holder}

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
log = logging.getLogger("rhweb.pipeline")
HOLD_CHECK_S = 20.0         # how often a running study's credit hold is checked against what it has used
TRANSCRIPT = "results/logs/agent.jsonl"   # where older versions wrote the raw agent transcript: never tracked, never published
GITIGNORE = ".venv/\n__pycache__/\n*.pyc\ndata/\nresults/raw/\n" + TRANSCRIPT + "\npaper/*.aux\npaper/*.log\npaper/*.out\npaper/*.bbl\npaper/*.blg\npaper/*.xdv\n.DS_Store\n"


def tex_escape(s: str) -> str:
    out = []
    for ch in s or "":
        out.append({"&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
                    "~": r"\textasciitilde{}", "^": r"\textasciicircum{}", "\\": r"\textbackslash{}"}.get(ch, ch))
    return "".join(out)


PROVENANCE_PHRASE = "autonomous AI research pipeline"      # the one sentence every paper carries about how it was made
CODE_WORDS = ("Kestrel", "Basalt", "Vega", "Quartz", "Osprey", "Altair", "Cobalt", "Tern", "Halite", "Rigel", "Juniper", "Onyx",
              "Petrel", "Sirius", "Garnet", "Heron", "Zircon", "Deneb", "Alder", "Mica", "Plover", "Antares", "Beryl", "Larch",
              "Wren", "Capella", "Feldspar", "Ibis", "Topaz", "Mira", "Cedar", "Gneiss", "Swift", "Pollux", "Jasper", "Rowan",
              "Curlew", "Arcturus", "Agate", "Linden", "Dunlin", "Spica", "Obsidian", "Hazel", "Merlin", "Procyon", "Pyrite", "Aspen")


def codename(key: str) -> str:
    """Byline of an autonomous seed-corpus study: a codename such as "Kestrel-41B", the same for the same study,
    different between studies. It is deliberately not a person's name: nobody wrote the paper by hand."""
    h = hashlib.sha256(key.encode()).digest()
    return f"{CODE_WORDS[h[0] % len(CODE_WORDS)]}-{10 + h[1] % 90}{'ABCDEFGHJKLMNPQRSTUVWXYZ'[h[2] % 24]}"


def author_tex(brand: str, name: str, login: str, repo_url: str | None, origin: str = "user", key: str = "") -> str:
    """Author block. `origin` is "user" (a person gave the seed and directs the study: the byline is that person) or
    "seed-corpus" (an autonomous study of the library's seed corpus: the byline is its codename, see `codename`).
    Either way the footnote says in one plain sentence how the paper was produced."""
    repo = f"\\url{{{repo_url}}}" if repo_url else ""
    b = tex_escape(brand)
    if origin == "seed-corpus":
        code = codename(key or name)
        return (f"\\IEEEauthorblockN{{{tex_escape(code)}}}\n"
                f"\\IEEEauthorblockA{{\\textit{{{b} seed corpus}}{' \\\\ ' + repo if repo else ''}}}\n"
                f"\\thanks{{{tex_escape(code)} is the codename of an autonomous study, not a person. Produced by the {b} "
                f"{PROVENANCE_PHRASE}; the topic was chosen to cover the field. Every reported result is traced to logged runs in "
                f"the linked repository and every reference was checked against arXiv, Crossref, DataCite or OpenAlex.}}\n")
    where = f"\\textit{{github.com/{tex_escape(login)}}}{' \\\\ ' + repo if repo else ''}" if login else repo      # (no login: not a GitHub account)
    return (f"\\IEEEauthorblockN{{{tex_escape(name)}}}\n"
            f"\\IEEEauthorblockA{{{where}}}\n"
            f"\\thanks{{Produced by the {b} {PROVENANCE_PHRASE} from a research seed and direction given by the named author: "
            f"the pipeline ran the experiments and wrote the text. Every reported result is traced to logged runs in the linked "
            f"repository and every reference was checked against arXiv, Crossref, DataCite or OpenAlex.}}\n")


def github_login(user: dict) -> str:
    """The person's GitHub login, or "" for an account that signed in another way (rhweb/google.py): its login here is
    not a GitHub account and is never shown as one."""
    return "" if (user or {}).get("provider") in HOSTED_PROVIDERS else str((user or {}).get("login") or "")


def byline(ws: Path) -> str:
    """The name in the paper's author block (what the PDF shows), read back from author.tex."""
    try:
        m = re.search(r"\\IEEEauthorblockN\{(.*?)\}", (ws / "paper" / "sections" / "author.tex").read_text(errors="ignore"))
    except OSError:
        m = None
    return re.sub(r"\\([&%$#_{}])", r"\1", m.group(1)).strip() if m else ""


def brief_md(seed: str, brief: dict, answers: dict | None, questions: dict | None) -> str:
    lines = [f"# {brief.get('title', 'Research brief')}", "", "## Seed", seed.strip(), ""]
    if questions and answers:
        lines.append("## Clarifications")
        for q in questions.get("questions", []):
            lines += [f"- **{q['question']}** {answers.get(q['id'], '(no answer)')}"]
        if answers.get("notes"):
            lines.append(f"- **Notes:** {answers['notes']}")
        lines.append("")
    lines += ["## Research question", brief.get("question", ""), ""]
    for key, head in (("hypotheses", "Hypotheses"), ("baselines", "Baselines"), ("tasks", "Tasks"), ("metrics", "Metrics"),
                      ("ablations", "Ablations"), ("plan", "Plan"), ("out_of_scope", "Out of scope")):
        if brief.get(key):
            lines += [f"## {head}"] + [f"- {x}" for x in brief[key]] + [""]
    if brief.get("method"):
        lines += ["## Method", brief["method"], ""]
    lines += [f"Field: {brief.get('field', '')} {brief.get('subfield', '')}".strip(),
              f"Scale: quick study, {brief.get('hardware', 'cpu')}, about {brief.get('est_minutes', 30)} minutes of experiments."]
    return "\n".join(lines) + "\n"


def scaffold_workspace(ws: Path, *, python: str, brand: str, seed: str, brief: dict, answers: dict | None, questions: dict | None,
                       user: dict, venue: str, repo_url: str | None, origin: str = "user") -> None:
    """Create the standalone harness project that becomes the user's repository."""
    ws.parent.mkdir(parents=True, exist_ok=True)
    if not (ws / "state.json").exists():
        # what a person or a model wrote is never read as an option: values are attached to their option with "=", and
        # the one positional (the slug) comes after "--". A seed such as "--venue=x" is a direction, nothing else.
        r = subprocess.run([python, "-m", "rh.cli", "init", f"--direction={seed}", f"--path={ws}", "--profile=quick", f"--venue={venue}",
                            "--", str(brief["slug"])], capture_output=True, text=True, timeout=120, env=harness_env())
        if r.returncode != 0:
            raise AgentError(f"could not create the project: {blind.tail(r.stdout + r.stderr, 400)}")
        rh(python, ws, "paper", "init")
    name = user.get("name") or user["login"]
    with jail.as_owner(ws):                     # the platform's own files in the study's directory: written as the study's user
        _scaffold_files(ws, brand=brand, seed=seed, brief=brief, answers=answers, questions=questions, user=user, name=name,
                        repo_url=repo_url, origin=origin)
    if not (ws / ".git").exists():
        git(["init", "-q", "-b", "main"], ws)
    git(["config", "user.name", name], ws)
    git(["config", "user.email", f"{user['login']}@users.noreply.github.com" if github_login(user) else f"{user['login']}@users.noreply.stemma.pub"], ws)
    if jail.required():                         # the container: the hook is written, and git is asked, as the study's user
        r = subprocess.run(jail_for(ws) + [python, "-P", "-s", "-c", "from pathlib import Path; from rh import gitops; gitops.init(Path('.'))"],
                           cwd=ws, env=_claude_env(harness_env({"RH_PROJECT": str(ws)})), capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise AgentError(f"could not prepare the study's repository: {(r.stdout + r.stderr)[-300:]}")
    else:
        gitops.init(ws)  # commit-msg hook


def _scaffold_files(ws: Path, *, brand: str, seed: str, brief: dict, answers, questions, user: dict, name: str, repo_url, origin: str) -> None:
    (ws / "paper" / "sections" / "author.tex").write_text(author_tex(brand, name, github_login(user), repo_url, origin, key=brief["slug"]))
    (ws / "BRIEF.md").write_text(brief_md(seed, brief, answers, questions))
    (ws / "LICENSE").write_text(LICENSE_MIT.format(year=time.strftime("%Y"), holder=name))
    (ws / ".gitignore").write_text(GITIGNORE)
    (ws / "README.md").write_text(
        f"# {brief.get('title', brief['slug'])}\n\n"
        + (f"An autonomous study of the {brand} seed corpus (byline {codename(brief['slug'])}), produced by the {brand} "
           f"{PROVENANCE_PHRASE}. The topic was chosen to cover the field.\n\n" if origin == "seed-corpus" else
           f"Seed and direction: {name} (@{user['login']}). Experiments, analysis and paper: the {brand} {PROVENANCE_PHRASE}.\n\n") +
        "- `BRIEF.md`: the approved research brief\n- `proposal.md`, `literature/`: the question, hypotheses and related work\n"
        "- `method/`: the implementation (method and reimplemented baselines)\n- `experiments/PROTOCOL.md`: the evaluation protocol\n"
        "- `results/runs.jsonl`: every run (append-only registry), `results/tables/`, `results/figures/`\n"
        "- `paper/`: the paper in IEEE conference format (`paper/main.pdf`), `paper/citations.json`: the reference check\n\n"
        "Every number in the paper comes from `results/runs.jsonl`. Reproduce a run with the command recorded in its "
        "`provenance.command` field. Code: MIT. Paper text and figures: CC BY 4.0.\n")


def keep_transcript_private(ws: Path) -> None:
    """A workspace made by an older version tracks the raw agent transcript: ignore and untrack it."""
    gi = ws / ".gitignore"
    with jail.as_owner(ws):
        text = gi.read_text() if gi.exists() else ""
        if TRANSCRIPT not in text.splitlines():
            gi.write_text(text + ("" if text.endswith("\n") or not text else "\n") + TRANSCRIPT + "\n")
    if git(["ls-files", "--error-unmatch", TRANSCRIPT], ws, check=False).returncode == 0:
        git(["rm", "--cached", "-q", TRANSCRIPT], ws)


def commit_all(ws: Path, message: str) -> bool:
    keep_transcript_private(ws)
    git(["add", "-A"], ws)
    if not git(["diff", "--cached", "--name-only"], ws).stdout.strip():
        return False
    git(["commit", "-q", "-m", message], ws)
    return True


def head_sha(ws: Path) -> str | None:
    r = git(["rev-parse", "HEAD"], ws, check=False)
    return r.stdout.strip() or None


def _scaffold_mark(ws: Path) -> Path:
    return Path(ws).parent / f".{Path(ws).name}.scaffolding"


@contextmanager
def fresh_scaffold(ws: Path):
    """Around the making of a NEW study folder, up to and including its first commit. A note beside the folder says
    it is being made; it is taken away when the making is over. A kill in between leaves the note, and the next
    attempt knows the folder is half made (`discard_half_made`). An error leaves it too: the next attempt starts clean."""
    mark = _scaffold_mark(ws)
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(f"{time.time():.0f}\n")
    yield
    mark.unlink(missing_ok=True)


def discard_half_made(ws: Path) -> bool:
    """Remove a study folder whose making was cut short, so that it is made again whole instead of a run continuing
    in half a folder. Only on that evidence (the note `fresh_scaffold` leaves): a folder without the note is never
    touched, whatever state it is in. True when one was removed."""
    ws, mark = Path(ws), _scaffold_mark(ws)
    if not mark.is_file() or mark.is_symlink():
        return False
    if ws.is_dir() and not ws.is_symlink():
        shutil.rmtree(ws, ignore_errors=True)
    if ws.exists() or ws.is_symlink():
        return False                            # it could not be removed: the note stays, nothing runs in it as if it were whole
    mark.unlink(missing_ok=True)
    return True


def pdf_pages(pdf: Path) -> int | None:
    if not shutil.which("pdfinfo"):
        return None
    try:
        out = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        if line.startswith("Pages:"):
            return int(line.split()[1])
    return None


def results_summary(ws: Path) -> list[dict]:
    """Aggregated main-group results (mean, std, n per system, task, metric) from the registry."""
    pp = ProjectPaths(ws)
    df = registry.read(pp.runs)
    if df.empty:
        return []
    long = registry.long_metrics(df[df.group == "main"])
    if long.empty:
        return []
    agg = aggregate(long)
    def num(x):                                 # NaN and infinity are not JSON: a metric a run could not compute is null
        x = float(x)
        return round(x, 6) if math.isfinite(x) else None

    return [{"system": r.name, "kind": r.kind, "task": r.task, "metric": r.metric, "mean": num(r.mean),
             "std": num(r.std), "n": int(r.n)} for r in agg.itertuples()]


def build_paper(ws: Path, timeout: int = 900) -> tuple[bool, str]:
    """Compile paper/main.pdf from the workspace sources (`rh paper build`: sync tables and figures, run
    the LaTeX engine). Runs behind the signal guard where there is one: the sources are agent-written."""
    pdf = ws / "paper" / "main.pdf"
    kept = pdf.with_name("main.pdf.before-platform-build")
    with jail.as_owner(ws):
        if pdf.exists():                        # moved aside: whatever engine runs, a PDF that exists afterwards is this build's
            pdf.replace(kept)
    try:
        rc, output = _run_build(ws, timeout)
        with jail.as_owner(ws):
            ok, note = rc == 0 and pdf.exists(), ""
        if not ok:                              # the engine's own error lines, without this machine's paths
            lines = [l.strip().replace(str(ws) + "/", "").replace(str(ws), ".") for l in output.splitlines() if l.strip()]
            errs = [l for l in lines if l.lower().startswith(("error", "!")) or "undefined control sequence" in l.lower()]
            note = ("the sources do not compile: " + " | ".join((errs or lines[-2:])[:3]))[:300] if lines else "the sources do not compile"
    except (OSError, subprocess.SubprocessError) as e:
        ok, note = False, f"build did not run: {str(e)[:120]}"
    with jail.as_owner(ws):
        if ok:
            kept.unlink(missing_ok=True)
        elif kept.exists():                     # leave the workspace as it was found (a partial PDF of the failed build goes)
            kept.replace(pdf)
    return ok, note


def _run_build(ws: Path, timeout: int) -> tuple[int, str]:
    """`rh paper build` in its own session. On timeout the whole tree goes (the LaTeX engine runs below
    `rh`), so nothing writes a PDF after the previous one was put back."""
    # -P: the workspace (cwd) is not on the import path, so agent-written files cannot stand in for the harness
    proc = subprocess.Popen(guard_for([ws]) + [sys.executable, "-P", "-s", "-m", "rh.cli", "paper", "build"], cwd=ws,
                            env=_claude_env(harness_env({"RH_PROJECT": str(ws)})), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            start_new_session=True)
    try:
        output, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        stop_tree(proc.pid)
        proc.communicate()
        return 124, f"error: the build exceeded {timeout} s and was stopped"
    return proc.returncode, output or ""


def has_disclosure(paper: Path) -> bool:
    """The provenance sentence ("produced by the ... autonomous AI research pipeline") is in the built PDF's text.
    Without `pdftotext` the sources are checked instead: the sentence in author.tex outside comments, and main.tex
    including that file."""
    def squash(t: str) -> str:               # letters only, so line breaks and hyphenation cannot hide or fake the sentence
        return re.sub(r"[^a-z]", "", t.lower())

    want = squash(PROVENANCE_PHRASE)
    text = ""
    if shutil.which("pdftotext"):
        try:
            text = subprocess.run(["pdftotext", "-l", "2", str(paper / "main.pdf"), "-"], capture_output=True, text=True, timeout=60).stdout
        except (OSError, subprocess.SubprocessError):
            text = ""
    if text.strip():
        return want in squash(text)
    author, main = paper / "sections" / "author.tex", paper / "main.tex"
    if not (author.exists() and main.exists()):
        return False
    included = "sections/author" in rh_citations.strip_comments(main.read_text(errors="ignore"))
    return included and want in squash(rh_citations.strip_comments(author.read_text(errors="ignore")))


def require_pages(checks: dict, min_pages: int) -> dict:
    """Apply the length rule to a `verify_workspace` result: at least `min_pages` pages, no upper limit."""
    pages = checks.get("pages")
    if min_pages > 1 and checks.get("pdf") and (pages is None or pages < min_pages):
        checks["passed"] = False
        checks.setdefault("reasons", []).insert(0, f"the paper has {pages if pages is not None else 'an unknown number of'} "
                                                    f"page{'' if pages == 1 else 's'}; the minimum is {min_pages}")
    checks["min_pages"] = min_pages
    return checks


def transcript_in_history(ws: Path) -> bool:
    """True when any commit of the study repository still contains the raw agent transcript (written
    there by an older version). Such a repository must not be made public."""
    r = git(["rev-list", "-1", "--all", "--", TRANSCRIPT], ws, check=False)
    return r.returncode != 0 or bool(r.stdout.strip())     # if git cannot say, assume it is there


# ---------------------------------------------------------------- number integrity (docs/INTEGRITY.md)
REEXEC_RUNS_DEFAULT = 2                     # RH_REEXEC_RUNS: how many logged runs the platform runs again (0 disables)
REEXEC_REL_TOL, REEXEC_ABS_TOL = 1e-6, 1e-9


def pick_reexec_rows(ws: Path, n: int) -> list[dict]:
    """The logged runs the platform runs again: one of the study's own method and one baseline from the
    main group first, then any other run. Each is drawn from the cheapest candidates (by recorded
    duration) with a generator seeded by the registry content and HEAD: the same tree gives the same sample."""
    import hashlib
    import random

    import yaml
    pp = ProjectPaths(ws)
    # a swarm round ran in an agent's own worktree (rh/swarm.py): that code is on the agent's branch, not in this tree
    rows = [r for r in registry.read_rows(pp.runs)
            if r.get("status") == "ok" and r.get("metrics") and not registry.is_hand_logged(r) and r.get("group") != "swarm"]
    if n <= 0 or not rows:
        return []
    seed = hashlib.sha256(pp.runs.read_bytes() + (head_sha(ws) or "").encode()).hexdigest()
    rng = random.Random(int(seed[:16], 16))
    try:
        method = ((yaml.safe_load(pp.research_yaml.read_text()) or {}).get("method") or {}).get("name")
    except (OSError, yaml.YAMLError):
        method = None

    def duration(r: dict) -> float:
        return float((r.get("provenance") or {}).get("duration_s") or 0.0)

    picks: list[dict] = []

    def draw(cands: list[dict]) -> None:
        cands = sorted((r for r in cands if r not in picks), key=lambda r: (duration(r), str(r.get("run_id"))))
        if cands and len(picks) < n:
            low = duration(cands[0])
            picks.append(rng.choice([r for r in cands if duration(r) <= max(2 * low, low + 5.0)]))

    main = [r for r in rows if r.get("group") == "main"]
    own = [r for r in main if r.get("kind") == "method" and r.get("name") == method] or [r for r in main if r.get("kind") == "method"]
    draw(own)
    draw([r for r in main if r.get("kind") == "baseline"])
    while len(picks) < n and len(picks) < len(rows):
        draw(rows)
    return picks


def _reexecute_row(ws: Path, copy: Path, row: dict, scratch: Path) -> list[dict]:
    """Run one logged command again inside `copy` and compare the metrics it writes with the registry row."""
    import os
    import re
    import shlex

    from .agent import backends
    prov = row.get("provenance") or {}
    ident = {"run_id": row.get("run_id"), "system": row.get("name"), "task": row.get("task"), "seed": row.get("seed")}
    logged = row.get("metrics") or {}

    def cannot(why: str) -> list[dict]:
        return [{**ident, "metric": None, "logged": None, "rerun": None, "match": False, "error": why[:400]}]

    def shown(x):                               # NaN and infinity are not JSON
        return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None

    command = str(prov.get("command") or "").strip()
    if registry.is_hand_logged(row) or not command:
        return cannot("the row has no command behind it (logged by hand)")
    if not logged:
        return cannot("the row has no metrics")
    # Where the project was when the run was logged: here, or (older rows of a repository that has moved
    # since) wherever the recorded log path says. Absolute paths into it are pointed at the copy.
    roots = registry._roots(ws)
    log_rec = str(prov.get("log") or "")
    if os.path.isabs(log_rec) and "/results/" in log_rec:
        roots.append(log_rec[:log_rec.rfind("/results/")])
    roots = sorted(set(roots), key=len, reverse=True)

    def into_copy(text: str) -> str:
        for r in roots:
            text = re.sub(r"(?<![\w./\-])" + re.escape(r) + r"(?![\w.\-])", lambda m: str(copy), text)
        return text

    def inside(p: Path) -> bool:
        return os.path.realpath(p) == str(copy) or os.path.realpath(p).startswith(str(copy) + os.sep)

    cwd_rec = str(prov.get("cwd") or ".")
    run_cwd = Path(into_copy(cwd_rec)) if os.path.isabs(cwd_rec) else copy / cwd_rec
    if not inside(run_cwd) or not run_cwd.is_dir():
        return cannot(f"its working directory ({cwd_rec}) is not inside the project: it cannot be run again in isolation")
    mf = prov.get("metrics_file")
    targets: list[Path] = []
    if mf:
        target = Path(into_copy(str(mf))) if os.path.isabs(str(mf)) else copy / str(mf)
        if not inside(target):
            return cannot(f"its metrics file ({mf}) is not inside the project: it cannot be run again in isolation")
    else:                                       # an older row does not say: the JSON/CSV path in the command, else $RH_METRICS_FILE
        target = copy / "results" / "raw" / f"reexec_{ident['run_id']}.json"
    try:
        argv = shlex.split(into_copy(command))
    except ValueError as e:
        return cannot(f"its command cannot be parsed: {e}")
    if not argv:
        return cannot("its command is empty")
    if not mf:
        for tok in argv[1:]:
            # a path given as its own argument (it may itself contain "="), or as --flag=path / key=path
            for piece in dict.fromkeys([tok] + tok.split("=")):
                q = Path(piece) if os.path.isabs(piece) else run_cwd / piece
                if not piece.endswith((".json", ".csv")) or not inside(q):
                    continue
                if q.exists():                  # an input (a config) stays; the file holding this run's metrics is the output
                    try:
                        if not set(logged) <= set(registry.load_metrics_file(q)):
                            continue
                    except (SystemExit, ValueError, OSError):
                        continue
                targets.append(q)
    targets.append(target)
    with jail.as_owner(copy):                   # the copy is full of the study's own files and links: as its user, not as root
        for t in targets:                       # the copy holds the metrics the original run wrote: never read those back
            t.unlink(missing_ok=True)
            t.parent.mkdir(parents=True, exist_ok=True)
    # the interpreter: the one the command names; a bare name is the recorded one, else the experiment interpreter's
    exe = argv[0]
    if os.sep not in exe:
        recorded, sibling = prov.get("executable"), Path(experiment_python()).parent / exe
        argv[0] = str(recorded) if recorded and os.access(str(recorded), os.X_OK) else str(sibling) if os.access(sibling, os.X_OK) else exe
    else:
        at = Path(exe) if os.path.isabs(exe) else run_cwd / exe
        if not at.exists() and inside(at):      # e.g. the workspace's own .venv, which is not copied
            original = ws / os.path.relpath(os.path.realpath(at), copy)
            at = original if original.exists() else at
        if not at.exists() and at.name.startswith("python"):
            at = Path(experiment_python())      # a bare "python": the interpreter experiments run with, not the server's
        argv[0] = str(at)
    env = backends._claude_env(harness_env({"RH_PROJECT": str(copy), "RH_SEED": str(row.get("seed")), "RH_METRICS_FILE": str(target),
                                            "RH_RUN_LOG": str(scratch / "runlogs" / f"{ident['run_id']}.rh.log")}))
    for k in [k for k in env if re.search(r"SECRET|TOKEN|PASSWORD|API_KEY", k, re.IGNORECASE)]:
        env.pop(k)                              # model-written code runs here: nothing of the server's goes with it
    recorded_env = prov.get("env") if isinstance(prov.get("env"), dict) else None
    threads = recorded_env if recorded_env is not None else {k: "2" for k in registry.THREAD_ENV if k != "PYTHONHASHSEED"}
    env.update({k: str(v) for k, v in threads.items() if k in registry.THREAD_ENV})
    env["PATH"] = os.pathsep.join([str(Path(experiment_python()).parent), env.get("PATH", "")])
    timeout = max(60.0, 5.0 * float(prov.get("duration_s") or 0.0))
    out_log = scratch / f"{ident['run_id']}.out"
    with out_log.open("w") as lf:
        try:
            # macOS: its scratch copy to write, the workspace to read (its own .venv is not copied); no other study's folders.
            # The container: the copy and a folder for the run's own log are the re-run's; the platform's log of it
            # (out_log, in the scratch folder itself) is not
            mine = [copy, scratch / "runlogs"] if jail.enabled() else [scratch]
            proc = subprocess.Popen(guard_for(mine, read=[ws]) + argv, cwd=run_cwd, env=env, stdout=lf, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        except OSError as e:
            return cannot(f"its command could not be started: {str(e).replace(str(copy), '.')}")
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            stop_tree(proc.pid)
            proc.wait()
            return cannot(f"running it again took more than {timeout:.0f} s (five times the recorded duration) and was stopped")
        backends.stop_group(proc.pid)           # nothing it started keeps running
    if rc != 0:
        tail = " ".join(out_log.read_text(errors="ignore").replace(str(copy), ".").split())[-200:]
        return cannot(f"running it again exited with code {rc}: {tail}")
    got = None
    with jail.as_owner(copy):
        for t in targets:
            try:
                found = registry.load_metrics_file(t) if t.is_file() else None
            except (SystemExit, ValueError, OSError):
                found = None
            if found is not None and (got is None or set(logged) <= set(found)):
                got = found
                if set(logged) <= set(found):
                    break
    if got is None:
        return cannot("running it again wrote no metrics file" + (f" at {mf}" if mf else ""))
    out = []
    loose = nondeterministic_metrics(copy)
    for m in sorted(logged):
        if m in loose:                          # wall-clock time and the like: logged, shown, not comparable
            out.append({**ident, "metric": m, "logged": shown(logged[m]), "rerun": shown(got.get(m)), "match": None,
                        "skipped": "declared non-deterministic in research.yaml: not compared"})
            continue
        match = m in got and registry.same_number(logged[m], got[m], rel_tol=REEXEC_REL_TOL, abs_tol=REEXEC_ABS_TOL)
        out.append({**ident, "metric": m, "logged": shown(logged[m]), "rerun": shown(got.get(m)), "match": bool(match)})
    if out and all(r.get("skipped") for r in out):
        return cannot("every metric of this run is declared non-deterministic, so nothing could be compared")
    return out


def experiment_python() -> str:
    """The interpreter studies run their experiments with (RH_PYTHON, the scientific stack) when it is configured
    and exists, else the server's own."""
    exe = os.environ.get("RH_PYTHON") or ""
    return exe if exe and Path(exe).exists() else sys.executable


def nondeterministic_metrics(ws: Path) -> set[str]:
    """Metrics the study declares as not reproducible to the digit (research.yaml: `metrics: {name: {nondeterministic:
    true}}`): wall-clock time, throughput. They are logged and traceable but cannot be confirmed by running again; the
    integrity report lists them so reviewers can see that no result metric hides here."""
    try:
        import yaml
        spec = (yaml.safe_load((ws / "research.yaml").read_text()) or {}).get("metrics") or {}
    except (OSError, ValueError, yaml.YAMLError):
        return set()
    return {str(k) for k, v in spec.items() if isinstance(v, dict) and v.get("nondeterministic") is True} if isinstance(spec, dict) else set()


def primary_metric(ws: Path) -> str | None:
    """The metric the study's verdict is taken on (research.yaml: ambition.primary_metric, else the first metric)."""
    try:
        import yaml
        ry = yaml.safe_load((ws / "research.yaml").read_text()) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return None
    metrics = ry.get("metrics") if isinstance(ry.get("metrics"), dict) else {}
    amb = ry.get("ambition") if isinstance(ry.get("ambition"), dict) else {}
    m = amb.get("primary_metric") or next(iter(metrics), None)
    return str(m) if m is not None else None


def compared(rows: list) -> list[dict]:
    """The re-executed values that were actually compared (not the ones declared non-deterministic, not the errors)."""
    return [r for r in rows or [] if isinstance(r, dict) and not r.get("skipped") and not r.get("error")]


def reexecute_runs(ws: Path, n: int | None = None, run_ids: list[str] | None = None) -> list[dict]:
    """The platform runs logged runs again and compares what they produce with what the registry says.

    A sample of `n` runs (RH_REEXEC_RUNS, default 2; see `pick_reexec_rows`), or exactly `run_ids`. The
    workspace is copied without .git to a temporary directory and each `provenance.command` runs there,
    behind the signal guard, in its own session, for at most max(60 s, five times the recorded duration).
    One entry per (run, metric): {run_id, system, task, seed, metric, logged, rerun, match}; a run that
    could not be run again is one entry with match False and an "error"."""
    import os
    import tempfile
    ws = Path(ws)
    if run_ids is not None:
        wanted = set(run_ids)
        rows = [r for r in registry.read_rows(ProjectPaths(ws).runs) if r.get("run_id") in wanted]
    else:
        if n is None:
            try:
                n = int(os.environ.get("RH_REEXEC_RUNS", REEXEC_RUNS_DEFAULT))
            except ValueError:
                n = REEXEC_RUNS_DEFAULT
        rows = pick_reexec_rows(ws, n)
    if not rows:
        return []
    scratch = Path(os.path.realpath(tempfile.mkdtemp(prefix="rh-reexec-")))
    try:
        copy = scratch / "project"
        try:
            (scratch / "runlogs").mkdir()
            if jail.enabled():
                # The copy is made with the study's own file permissions, into a folder that is the study's for
                # that moment: whatever the study left or swaps in while it is read, a link included, can bring
                # along nothing the study could not read itself. Then the copy becomes a new user's, never the study's.
                os.chmod(scratch, 0o711)        # the users pass through to the copy; the platform's logs here stay root's
                copy.mkdir()
                owner = os.lstat(ws).st_uid
                if jail.in_range(owner):
                    os.chown(copy, owner, owner)
                with jail.as_owner(ws):
                    shutil.copytree(ws, copy, symlinks=True, dirs_exist_ok=True,
                                    ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", "*.pyc"))
                jail.claim(copy, new_id=True)
            else:
                shutil.copytree(ws, copy, symlinks=True, ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", "*.pyc"))
        except (OSError, shutil.Error) as e:
            return [{"run_id": r.get("run_id"), "system": r.get("name"), "task": r.get("task"), "seed": r.get("seed"), "metric": None,
                     "logged": None, "rerun": None, "match": False, "error": f"the workspace could not be copied: {str(e)[:200]}"} for r in rows]
        out: list[dict] = []
        for row in rows:
            out += _reexecute_row(ws, copy, row, scratch)
        return out
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


WAIVERS_FILE = "integrity_waivers.json"


def integrity_waiver(data_dir: Path, paper_id: str) -> dict | None:
    """The owner's waiver of the run-record check for one paper, or None: {"records", "run_ids", "approved_by",
    "approved_at", "reason"} from <data dir>/integrity_waivers.json ({paper id: {...}}). The file is written
    by hand by the person who runs the platform and is among the paths no agent may read or write
    (rhweb/security.py). `records` maps a run id to the SHA-256 of that record's line in results/runs.jsonl
    as the owner saw it (`registry_line_hashes`): the waiver holds for that record as it was, not for whatever
    is later written under its id. A record that is not named still has to check out, and so does everything
    else (numbers traced, runs that reproduce, citations, the build). An entry that does not say who approved
    it and why is no waiver."""
    try:
        entry = json.loads((Path(data_dir) / WAIVERS_FILE).read_text()).get(paper_id)
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(entry, dict):
        return None
    records, who, why = entry.get("records"), entry.get("approved_by"), entry.get("reason")
    if not isinstance(records, dict) or not records or not all(
            isinstance(i, str) and re.fullmatch(r"[0-9A-Za-z_-]{1,64}", i) and isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h)
            for i, h in records.items()):
        return None
    if not isinstance(who, str) or not who.strip() or not isinstance(why, str) or not why.strip():
        return None
    return {"records": dict(sorted(records.items())), "run_ids": sorted(records), "approved_by": who.strip()[:80],
            "approved_at": str(entry.get("approved_at") or "")[:40], "reason": why.strip()[:600]}


def registry_line_hashes(runs_path: Path) -> dict[str, list[str]]:
    """Run id -> the SHA-256 of every line of the registry that carries that id (one, in an honest registry).
    The lines are the ones `rh.registry.read_rows` reads (the same split of the same text), so no row the
    checks see is missing here. Raises ValueError when a line is not a JSON object: such a registry pins nothing."""
    out: dict[str, list[str]] = {}
    for line in Path(runs_path).read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError("a registry line is not a JSON object")
        if isinstance(row.get("run_id"), str):
            out.setdefault(row["run_id"], []).append(hashlib.sha256(line.strip().encode()).hexdigest())
    return out


def waived_records(ws: Path, waiver: dict | None) -> set[str]:
    """The run ids the waiver covers in this workspace now: named in it, present once in the registry, and
    with the line the owner pinned. A record that was edited, or an id that was reused, is not covered; a
    registry that cannot be read line by line covers nothing."""
    if not waiver:
        return set()
    try:
        have = registry_line_hashes(ProjectPaths(ws).runs)
    except (OSError, ValueError):
        return set()
    return {rid for rid, pin in (waiver.get("records") or {}).items() if have.get(rid) == [pin]}


def check_integrity(ws: Path, waiver: dict | None = None) -> dict:
    """The platform's re-check of every number: the trace of the paper's numbers to the registry, the run
    records against their logs, and a sample of runs executed again. Writes paper/number_trace.json and
    results/integrity_report.json into the workspace (they are committed and published with the paper)."""
    from rh import numbers as rh_numbers
    pp = ProjectPaths(ws)
    try:
        tr = rh_numbers.trace(pp)
        hand, problems = rh_checks.run_records(pp, rh_numbers.groups_used(pp, tr))
        problems, let_through = rh_checks.split_waived(problems, waived_records(ws, waiver))
        error = None
    except Exception as e:                      # a registry or source file that cannot be read is not a pass
        tr = {"numbers": [], "untraced": [], "constants": [], "summary": {"checked": 0, "traced": 0, "untraced": 0, "by_type": {}, "files": [], "ok": False}}
        hand, problems, let_through, error = [], [], [], f"the numbers could not be traced: {str(e)[:200]}"
    reexec = [] if error else reexecute_runs(ws)
    loose = sorted(nondeterministic_metrics(ws))
    if not error and primary_metric(ws) in loose:   # a result cannot be exempted from being reproduced
        error = (f"the study's primary metric ({primary_metric(ws)}) is declared non-deterministic in research.yaml: only wall-clock "
                 "and throughput metrics may be, a result metric must reproduce when its run is executed again")
    out = {"traced": tr["summary"]["traced"], "untraced": tr["untraced"], "run_problems": problems, "hand_logged": hand,
           "reexecuted": reexec, "constants": tr["constants"], "by_type": tr["summary"]["by_type"],
           "nondeterministic_metrics": loose,
           "ok": not error and not tr["untraced"] and not hand and not problems
                 and all(r.get("match") is True for r in reexec if not r.get("skipped"))}
    if error:
        out["error"] = error
    if let_through:                 # said in the report that is published with the paper and handed to the reviewers
        status = {r.get("run_id"): r.get("status") for r in registry.read_rows(pp.runs)}
        out["waived_run_problems"] = [{**p, "status": status.get(p["run_id"])} for p in let_through]
        out["waiver"] = {k: waiver[k] for k in ("approved_by", "approved_at", "reason")}
    try:
        # both files are published with the paper. The folders are agent-written: each file is made new and moved into
        # place, so a link the agent left at that name is replaced, not written through to wherever it points; and in
        # the container they are written as the study's user, like every platform write there
        from . import security
        with jail.as_owner(ws):
            pp.paper.mkdir(parents=True, exist_ok=True)
            security.write_inside(ws, pp.paper / rh_numbers.TRACE_NAME, json.dumps(tr, indent=1, allow_nan=False) + "\n")
            pp.results.mkdir(parents=True, exist_ok=True)
            security.write_inside(ws, pp.results / "integrity_report.json", json.dumps(out, indent=1) + "\n")
    except (OSError, ValueError):
        pass
    return out


def integrity_reasons(integ: dict) -> list[str]:
    """Why the number gate refused, in the words shown to the person and handed to a rerun."""
    from rh import numbers as rh_numbers
    reasons = [integ["error"]] if integ.get("error") else []
    if integ["untraced"]:
        reasons.append(f"{len(integ['untraced'])} number(s) in the paper are not traced to a logged run, a recomputed statistic, a run "
                       "setting or a declared constant: " + "; ".join(rh_numbers.untraced_by_file(integ)[:6]))
    if integ["hand_logged"]:
        reasons.append(f"{len(integ['hand_logged'])} result row(s) the paper uses were logged by hand, not produced by `rh run`: "
                       + ", ".join(f"{h['run_id']} ({h['system']}, {h['task']}, seed {h['seed']})" for h in integ["hand_logged"][:4]))
    for p in integ["run_problems"][:3]:
        reasons.append(f"run {p['run_id']} ({p['system']}, {p['task']}, seed {p['seed']}) does not match its record: " + "; ".join(p["problems"][:2]))
    for r in integ["reexecuted"]:
        who = f"run {r['run_id']} ({r['system']}, {r['task']}, seed {r['seed']})"
        if r.get("error"):
            reasons.append(f"{who} could not be re-executed: {r['error']}")
        elif not r.get("skipped") and not r["match"]:
            reasons.append(f"re-executing {who} gave {r['metric']} = {r['rerun']}, the registry says {r['logged']}")
    return reasons


def paper_fingerprint(ws: Path) -> str:
    """One hash over the built PDF, the paper's sources and the run registry (names and bytes; links are
    recorded as links, never followed)."""
    pp = ProjectPaths(ws)
    h = hashlib.sha256()
    files = [pp.paper / "main.pdf", pp.runs] + sorted(f for pat in ("*.tex", "*.bib", "*.bst", "*.cls", "*.sty")
                                                      for f in pp.paper.rglob(pat) if "generated" not in f.parts or f.suffix == ".tex")
    for f in files:
        h.update(str(f.relative_to(ws) if f.is_relative_to(ws) else f).encode() + b"\0")
        try:
            h.update(b"link:" + os.readlink(f).encode() if f.is_symlink() else f.read_bytes())
        except OSError:
            h.update(b"<missing>")
        h.update(b"\0")
    return h.hexdigest()


def verify_workspace(ws: Path, resolver=None, waiver: dict | None = None) -> dict:
    """The platform's own final check, independent of what the agent says: the PDF exists, the run
    registry has real rows, every cited reference resolves, every number in the paper is traced to
    the registry and a sample of runs gives the logged values when run again, and `rh check` is READY.
    `waiver` (`integrity_waiver`) lets the named run records through the record check, and the report says so."""
    pp = ProjectPaths(ws)
    pdf = pp.paper / "main.pdf"
    # The PDF that is checked and published is one the platform compiled, now, from the sources it is
    # about to verify. A PDF the agent left behind may predate a removed citation or a regenerated table.
    built, build_note = build_paper(ws)
    sealed = paper_fingerprint(ws)          # what is being checked; the checks below run the study's own code again
    out: dict = {"pdf": built and pdf.exists() and pdf.stat().st_size > 5000, "pages": pdf_pages(pdf) if pdf.exists() else None,
                 "pdf_built_by_platform": built}
    out["disclosure"] = has_disclosure(pp.paper) if out["pdf"] else None     # None: no PDF to read it in
    df = registry.read(pp.runs, ok_only=False)
    ok = df[df.status == "ok"] if not df.empty else df
    main = ok[ok.group == "main"] if not ok.empty else ok
    out["runs_ok"] = int(len(ok))
    # failed: a run that did not finish; superseded: a run replaced by a newer one or a reverted hillclimb/swarm round
    # anything neither ok nor superseded (failed, or a status this code does not know) counts as failed
    out["runs_failed"] = int(len(df) - len(ok) - (df.status == "superseded").sum()) if not df.empty else 0
    out["runs_superseded"] = int((df.status == "superseded").sum()) if not df.empty else 0
    out["systems"] = sorted(set(main.name)) if not main.empty else []
    out["seeds"] = int(main.groupby("name").seed.nunique().min()) if not main.empty else 0
    out["compute_seconds"] = round(float(sum((p or {}).get("duration_s") or 0 for p in df.provenance)), 1) if not df.empty else 0.0
    try:
        with jail.as_owner(ws):                 # it writes paper/citations.json: as the study's user, like every platform write there
            rep = rh_citations.verify_paper(pp.paper, resolver or rh_citations.FreshResolver(), use_cache=False)
        out["citations"] = {**rep["summary"], "references": [
            {"key": r["key"], "status": r["status"], "title": (r.get("resolved") or {}).get("title") or r.get("title"),
             "url": (r.get("resolved") or {}).get("url"), "year": (r.get("resolved") or {}).get("year"),
             "authors": ((r.get("resolved") or {}).get("authors") or [])[:8]} for r in rep["entries"] if r.get("cited")]}
    except Exception as e:
        out["citations"] = {"ok": False, "error": str(e)[:300], "cited": 0, "cited_verified": 0, "references": []}
    out["integrity"] = check_integrity(ws, waiver) if waiver else check_integrity(ws)      # one argument without a waiver, as before
    fails, warns = rh_checks.run(pp, min_seeds=3, waived=waived_records(ws, waiver))   # an explicit set: never from the environment
    out["rh_check"] = {"ready": not fails, "fails": fails[:30], "warns": warns[:30]}
    out["unsupported_numbers"] = rh_checks.prose_numbers(pp, df)
    # Re-executed runs are the study's code: if the PDF, its sources or the run registry are not byte for byte what
    # was checked, the paper that would be published is not the paper that passed.
    out["unchanged_during_checks"] = paper_fingerprint(ws) == sealed
    out["passed"] = bool(out["pdf"] and out["disclosure"] is True and out["rh_check"]["ready"] and out["citations"].get("ok")
                         and len(out["systems"]) >= 2 and out["integrity"]["ok"] and out["unchanged_during_checks"])
    reasons = []
    if not out["unchanged_during_checks"]:
        reasons.append("the paper, its sources or the run registry changed while they were being checked (a re-executed run wrote to them)")
    if not out["pdf"]:
        reasons.append("paper/main.pdf was not built" + (f" ({build_note})" if build_note else ""))
    if out["disclosure"] is False:
        reasons.append("the provenance note is missing from the paper (paper/sections/author.tex must keep it)")
    if len(out["systems"]) < 2:
        reasons.append("fewer than two systems have runs in the main group")
    if not out["citations"].get("ok"):
        reasons.append("not every cited reference could be verified")
    reasons += integrity_reasons(out["integrity"])       # before the readiness lines: the first reasons are the ones shown
    reasons += [f for f in fails if not f.startswith(("untraced numbers", "hand-logged results", "run record"))][:6]
    out["reasons"] = reasons
    return out


def make_queue(settings):
    """The line of waiting runs: in Postgres when the site is given a database for it, otherwise in memory."""
    per_user, waiting = getattr(settings, "max_runs_per_user", 0), getattr(settings, "max_queue", 0)
    if getattr(settings, "queue_url", ""):
        from .pgqueue import PgQueue
        return PgQueue(settings.queue_url, settings.max_concurrent_jobs, per_user, waiting, site=getattr(settings, "queue_site", "default"))
    return RunQueue(settings.max_concurrent_jobs, per_user, waiting, order=getattr(settings, "queue_order", "fifo"))


def platform_checks(backend, ws: Path, resolver, min_pages: int, waiver: dict | None = None) -> dict:
    """The platform's checks of a study with the length rule applied. They build the paper and execute runs again,
    so a site that hands model work to an executor has them made there (`backend.checks`, rhweb/remote_backend.py)."""
    remote_checks = getattr(backend, "checks", None)
    if callable(remote_checks):
        return remote_checks(ws, waiver)
    return require_pages(verify_workspace(ws, resolver, waiver), min_pages)


class _Place:
    """A run's place on the machine: given back however the run ends."""

    def __init__(self, queue: RunQueue, pid: str, token: object):
        self.queue, self.pid, self.token = queue, pid, token

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.queue.leave(self.pid, self.token)
        return False


class Runner:
    """Background execution. One instance per app."""

    def _explore(self, p: dict) -> dict:
        """How this run explores: the level its owner chose and confirmed (rhweb/swarm.py: LEVELS). Exploring needs the
        site's RH_SWARM=on; with it off, or with the kill switch on, the run is a single pass whatever was chosen."""
        level = swarm_view.level_of(p)
        if level != "single" and (not swarm_view.enabled(self.s) or swarm_view.halted(self.db)):
            level = "single"
        return swarm_view.run_plan(self.s, level)

    def __init__(self, settings, db: DB, backend, github_for, resolver=None):
        self.s, self.db, self.backend, self.github_for, self.resolver = settings, db, backend, github_for, resolver
        self.ledger = billing.Ledger(db)
        # studies and revisions wait here for one of the machine's places: first come, first served (docs/QUEUE.md)
        self.queue = make_queue(settings)
        self.slots = self.queue                 # acquire()/release() take a place out of use
        self.cancels: dict[str, threading.Event] = {}
        self.threads: list[threading.Thread] = []
        self.lock = threading.Lock()
        self.stopping = False               # set by shutdown(): cancelled runs go back to "queued" and resume on restart
        self.user_cancelled: set[str] = set()   # a person pressed Stop: that run is cancelled even if the server stops too
        self.notes: dict[str, str] = {}         # project id -> how its previous attempt ended
        self.meters: dict[str, float] = {}      # project id -> the model usage of its run in progress (US$ at list price)
        self.meter_lock = threading.Lock()      # (its own: the charge is worked out while `lock` is held)
        self.out_of_credits: set[str] = set()   # runs stopped because the balance could not cover what they used
        # review rounds are model calls, not study compute: their own, small number of slots
        self.review_slots = threading.BoundedSemaphore(max(1, int(getattr(settings, "max_reviews", 2))))
        self.make_panel = None                  # () -> (panel, chair); None = the configured panel (tests put their own here)
        # the questions, a brief written before the line, and the study assistant: short model calls, a few at a time
        self.intake = threading.BoundedSemaphore(max(1, int(getattr(settings, "max_intake", 3))))
        self.mailer = None                      # rhweb/mail.py's, when the site has one: a mail when a study ends
        if hasattr(backend, "detach"):          # an executor's job outlives a restart of this site, not a person's Stop
            backend.detach = lambda project_id: self.stopping and project_id not in self.user_cancelled

    # ------------------------------------------------------------ helpers
    def _spawn(self, fn, pid: str, *args) -> None:
        t = threading.Thread(target=self._guard, args=(fn, pid, *args), daemon=True, name=f"{fn.__name__}-{pid}")
        with self.lock:
            self.threads = [x for x in self.threads if x.is_alive()] + [t]
        t.start()

    def _guard(self, fn, pid: str, *args) -> None:
        try:
            fn(pid, *args)
        except Exception as e:  # last line of defence: never leave a project stuck in an active state
            traceback.print_exc()
            self.db.event(pid, "error", f"internal error: {e}")
            p = self.db.project(pid)
            if p and p["status"] in ACTIVE:
                self.db.update_project(pid, status="failed", error=f"internal error: {str(e)[:300]}")
                self.ledger.settle(p["user_id"], pid, 0)

    def wait_idle(self, timeout: float = 120) -> bool:
        """Block until background work has finished (tests)."""
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                alive = [t for t in self.threads if t.is_alive()]
            if not alive:
                return True
            time.sleep(0.05)
        return False

    # ------------------------------------------------------------ intake
    def create_project(self, user: dict, seed: str) -> str:
        pid = uuid.uuid4().hex[:12]
        self.db.run("INSERT INTO projects(id, user_id, seed, status, phase, backend, created, updated) VALUES (?,?,?,?,?,?,?,?)",
                    (pid, user["id"], seed.strip(), "clarifying", "clarify", blind.backend_tag(self.backend.name), _now(), _now()))
        self.db.event(pid, "phase", "Reading the seed and preparing questions", "clarify")
        self._spawn(self._clarify, pid)
        return pid

    def _clarify(self, pid: str) -> None:
        problem = None
        with self.intake:                       # a few of these calls at once; the rest wait here
            p = self.db.project(pid)
            if not p or p["status"] != "clarifying" or self.stopping:
                return
            open_ = self.open_classes(p["user_id"])
            try:
                # the questions offer only what this account may run; whatever the model offered anyway is taken out here
                q = compute.filter_questions(self.backend.clarify(p["seed"], classes=open_), open_)
            except AgentError as e:
                q, problem = None, e
        if problem is not None:
            self.db.update_project(pid, status="failed", error=f"Could not prepare questions: {problem}")
            self.db.event(pid, "error", str(problem), "clarify")
            return
        self.db.update_project(pid, questions=q, status="awaiting_answers", field=q.get("field"), subfield=q.get("subfield"))
        self.db.event(pid, "phase", "Questions ready", "clarify")

    def open_classes(self, user_id: int) -> tuple[str, ...]:
        """The study classes this account may be offered and may start (rhweb/compute.py)."""
        return compute.open_classes(self.s, billing.plan_of(self.db, user_id))

    def submit_answers(self, pid: str, answers: dict) -> bool:
        """The answers are in: the brief, and with it the real estimate, is written now. Nothing is held and nothing
        joins the line until the owner has seen that estimate and confirmed it (`start`). False when this call changed
        nothing (the same answers arrived twice and the first is already being turned into a brief)."""
        with self.lock:
            p = self.db.project(pid)
            if not p or p["status"] != "awaiting_answers":
                return False
            self.db.update_project(pid, answers=answers, status="briefing", phase="brief")
        self.db.event(pid, "phase", "Writing the research brief and its estimate", "brief")
        self._spawn(self._brief, pid)
        return True

    def revise_brief(self, pid: str, note: str) -> None:
        """The owner asked for a change before approving: the note joins their earlier notes and the brief is written again."""
        p = self.db.project(pid)
        answers = dict(p["answers"] or {})
        answers["notes"] = (str(answers.get("notes", "")).strip() + "\n" + note.strip()).strip()[:3000]
        self.db.update_project(pid, answers=answers, status="briefing", phase="brief")
        self.db.event(pid, "phase", "Rewriting the research brief with your change", "brief")
        self._spawn(self._brief, pid)

    def _write_brief(self, p: dict) -> tuple[dict, dict]:
        """The brief for the classes this account may run, and its estimate. A brief that plans a closed class (a tool
        that needs Linux or a GPU) is written once more, told what to leave out; if it still does, it is kept with its
        class (`brief["compute"]`) and the start refuses it (`_hold`) until the setup is changed. Raises AgentError."""
        open_ = self.open_classes(p["user_id"])
        answers = p["answers"] or {}
        b = self.backend.brief(p["seed"], answers, p["questions"], classes=open_)
        cls, names = compute.brief_class(b)
        if cls not in open_:
            fix = (f"Note from the platform: the study must run on CPU only. Do not use {', '.join(names) or 'a GPU'}; "
                   "choose tools that install with pip on every common operating system and run without a GPU.")
            again = self.backend.brief(p["seed"], {**answers, "notes": (str(answers.get("notes", "")) + "\n" + fix).strip()},
                                       p["questions"], classes=open_)
            b, (cls, names) = again, compute.brief_class(again)
        b["hardware"] = billing.hardware_key(b.get("hardware"))     # one of our price rows, whatever word the brief used
        b["compute"], b["compute_needs"] = cls, names[:5]
        return b, swarm_view.estimate_for(b, swarm_view.level_of(p))       # at the exploration level the owner chose

    def _brief(self, pid: str) -> None:
        with self.intake:
            p = self.db.project(pid)
            if not p or p["status"] != "briefing" or self.stopping:
                return
            try:
                b, est = self._write_brief(p)
            except AgentError as e:
                self.db.update_project(pid, status="failed", error=f"Could not write the brief: {e}")
                self.db.event(pid, "error", str(e), "brief")
                return
        self.db.update_project(pid, brief=b, status="awaiting_approval", title=b["title"], slug=b["slug"],
                               field=b.get("field") or p.get("field"), subfield=b.get("subfield") or p.get("subfield"),
                               est_credits=est["total"])
        self.db.event(pid, "phase", f"Brief ready. Estimated cost: {est['total']} credits. Nothing is held until you confirm it", "brief")

    # ------------------------------------------------------------ run
    def _enqueue(self, pid: str, user_id: int, queued_at: float | None = None, **fields) -> threading.Event:
        """A new attempt of the run joins the line (called with the lock held, or before any thread of it exists).
        Returns the attempt's cancel switch, which is also its name in the line: hand it to the attempt's thread."""
        at = time.time() if queued_at is None else queued_at
        cancel = self.cancels[pid] = threading.Event()         # before the row says "queued": a Stop that sees the row finds this switch
        self.db.update_project(pid, status="queued", queued_at=at, **fields)
        self.queue.enter(pid, user_id, at, cancel, new_attempt=True)
        return cancel

    def _take_place(self, pid: str, cancel: threading.Event) -> bool:
        """Wait in line. True: the attempt holds a place (give it back with `queue.leave`). False: it is out of
        the line and holds nothing: stopped, or it waited longer than a run may (that run is failed here, uncharged)."""
        got = ""
        try:
            p = self.db.project(pid)
            if p and p["status"] == "queued":
                self.queue.enter(pid, p["user_id"], p["queued_at"], cancel)     # a queued run is in the line whoever queued it (in it already: no change)
                got = self.queue.wait_turn(pid, cancel, cancel, getattr(self.s, "queue_timeout_s", 0))
        finally:
            if got != "run":                    # stopped before it began, or an error here: whatever this attempt had in the line is given back
                self.queue.leave(pid, cancel)
        if got == "timeout":
            failed = False
            with self.lock:
                p = self.db.project(pid)
                if p and p["status"] == "queued" and self.cancels.get(pid) is cancel:      # still this attempt's row
                    hours = self.s.queue_timeout_s / 3600
                    self.db.update_project(pid, status="failed", error=f"The run waited {hours:g} hours for a free place and was "
                                           "taken out of the queue. Nothing was charged. Start it again when the site is less busy.")
                    self.ledger.settle(p["user_id"], pid, 0)
                    del self.cancels[pid]
                    failed = True
                    if p["paper_id"]:           # a queued revision: the paper waits for a direction again
                        from . import venue
                        venue.revision_failed(self.db, self.s, p["paper_id"])
            if failed:
                self.db.event(pid, "error", "Taken out of the queue: no place came free in time")
        return got == "run"

    def forget_github(self, uid: int) -> None:
        """GitHub refused the account's token: drop it (the app puts its own here, which does the same)."""
        self.db.run("UPDATE users SET token_enc=NULL, token_expires=NULL, refresh_enc=NULL WHERE id=?", (uid,))

    def _credential(self, pid: str, gh, repo: str | None, user: dict | None = None):
        """This run's own GitHub login (the owner's token, for the study's repository), or None: RH_RUN_GITHUB=platform,
        no repository, no token, or a host that cannot keep one run's login from another run. The caller closes it
        when the run ends, however it ends."""
        # (`shared`: the platform's own account, whose token reaches every hosted repository, is never handed to a run)
        if (gitcred.mode(self.s) != "token" or not repo or not getattr(gh, "token", None) or getattr(gh, "shared", False)
                or not getattr(self.backend, "uses_credential", False)):       # (a backend whose agent runs no git has no use for one)
            return None
        why = ""
        if (user or {}).get("auth") == "dev":   # the access-code session acts with this machine's own `gh` login: not a person's token
            why = "it was started from the owner's access-code session, which has no GitHub sign-in of its own"
        elif not signal_guard(allow=[self.s.workspaces_dir]):     # no per-run guard here: every run could read every run's login
            why = "this host cannot keep it from other runs"
        elif jail.enabled():                    # the per-study users: the login's folder is the platform's (root's), which the
            why = "a run under its own user cannot read it on this host"       # study's user cannot read (rhweb/agent/gitcred.py)
        elif self._seats_outside_the_guard():
            # (which seat is in docs/GITHUB.md: the activity log names no model)
            why = "the review panel has a seat that does not run behind the platform's guard and could read it"
        if why:
            self.db.event(pid, "log", f"No GitHub login for this run: {why}. The platform mirrors the study as usual", "repo")
            return None
        cred = gitcred.issue(self.s, pid, gh.token, repo)
        if cred is not None:
            try:
                self.db.event(pid, "log", f"This run is signed in to GitHub as its owner, for {repo} only, until its agent has finished", "repo")
            except BaseException:
                cred.close()
                raise
        return cred

    def _seats_outside_the_guard(self) -> list[str]:
        """Review seats whose model CLI runs in its own sandbox instead of the platform's (`reviewers.codex_guard`): that
        sandbox does not refuse the data folder, so such a reviewer could read the login of a run in flight."""
        import os
        seats = f"{os.environ.get('RH_REVIEW_PANEL') or self.s.review_panel},{os.environ.get('RH_REVIEW_CHAIR') or self.s.review_chair}"
        return sorted({x.strip() for x in seats.split(",") if x.strip().lower().split(":")[0] == "openai"})

    def _admit(self, pid: str, p: dict, cancel: threading.Event) -> bool:
        """A study that joined the line with its answers has its place: write its brief and hold its estimate. Only
        studies that joined the line before Oct 15 2026 (RH_AUTO_START, retired) come here: their owners agreed to that
        rule when they answered. A new study is held only once its owner confirms the estimate (`start`).
        False: it does not run (it failed here, was stopped, or the server is stopping), and nothing stays held unless
        it will continue."""
        self.db.update_project(pid, status="running", phase="brief")
        self.db.event(pid, "phase", "A place came free. Writing the research brief", "brief")
        self.ledger.settle(p["user_id"], pid, 0)        # a hold an earlier, cut-short attempt at this step left: there is one hold, made below
        problem = ""
        try:
            b, est = self._write_brief(p)
        except Cancelled:
            b = None
        except AgentError as e:
            b, problem = None, f"Could not write the brief: {str(e)[:500]}"
        if b is not None:
            # the hold first, the brief second: a study that has a brief has its hold (a kill between the two leaves a
            # hold and no brief, and this step is simply done again). The hold is the gate of every run (`_hold`):
            # a GPU brief written here is refused like one started by hand, and holds nothing.
            try:
                self._hold({**p, "brief": b, "est_credits": est["total"]})
            except compute.ClassUnavailable as e:
                problem = str(e)
            except billing.InsufficientCredits as e:
                problem = (e.message("This study") if e.paid_only else
                           f"This study needs {e.needed} credits and the account has {e.balance}. Add credits, then start it "
                           "from this page.")
            self.db.update_project(pid, brief=b, title=b["title"], slug=b["slug"], field=b.get("field") or p.get("field"),
                                   subfield=b.get("subfield") or p.get("subfield"), est_credits=est["total"])
            self.db.event(pid, "phase", "Brief ready", "brief")
        if b is not None and not problem and not cancel.is_set():
            return True
        with self.lock:
            if not problem and self.stopping and pid not in self.user_cancelled:
                self.db.update_project(pid, status="queued")           # it continues after the restart; a hold it has is kept
                self.db.event(pid, "log", "Server stopping; the study keeps its place in line")
            else:
                self.ledger.settle(p["user_id"], pid, 0)
                if problem:
                    self.db.update_project(pid, status="failed", error=problem)
                else:
                    self.db.update_project(pid, status="cancelled", error="Cancelled.")
                self.db.event(pid, "error" if problem else "log", problem or "Run cancelled", "brief")
            if self.cancels.get(pid) is cancel:
                del self.cancels[pid]
            self.user_cancelled.discard(pid)
        if problem:
            self._notify(pid)
        return False

    def _used(self, pid: str, p: dict, started: float, agent_began: float | None, live: bool = False) -> int:
        """Credits a run has used: its machine time and its model usage, as measured (billing.actual). On this machine
        the clock runs from the start. With an executor it runs from when a machine took the work: waiting for one is
        not the person's cost, and work no machine ever took costs nothing. `live`: the run is still going."""
        took = getattr(self.backend, "work_started" if live else "work_began", None)
        if callable(took):
            began = took(pid)
            if not began:
                return 0
            started = agent_began = max(float(began), started)
        with self.meter_lock:
            model_usd = self.meters.get(pid)
        return billing.actual((p["brief"] or {}).get("hardware", "cpu"), time.time() - started, model_usd,
                              agent_seconds=time.time() - agent_began if agent_began else 0.0)

    def _used_safely(self, pid: str, p: dict, started: float, agent_began: float | None) -> int:
        """`_used` for the settlement, which must happen whatever the meter said: on any error the run is charged its
        compute and its agent minutes (billing.actual without tokens)."""
        try:
            return self._used(pid, p, started, agent_began)
        except Exception:
            log.exception("the usage of %s could not be worked out from its meter; charging its minutes", pid)
            with self.meter_lock:
                self.meters.pop(pid, None)
            return self._used(pid, p, started, agent_began)

    def _keep_hold(self, pid: str, p: dict, started: float, agent_began, cancel: threading.Event, over: threading.Event) -> None:
        """While a run goes on (there is no time limit), keep its hold ahead of what it has used: when the usage comes
        within a margin of the hold, hold more from the balance. When the balance cannot cover what the run has already
        used, stop it (`out_of_credits`); its work is kept and it continues when it is run again. `agent_began()`: when
        the author agent started, or None."""
        gpu = billing.study_class((p["brief"] or {}).get("hardware")) == "gpu"
        step = max(50, int(p["est_credits"] or 0) // 2)             # what is held more at a time, and the margin kept
        while not over.wait(HOLD_CHECK_S):
            if cancel.is_set():
                return
            try:
                used = self._used(pid, p, started, agent_began(), live=True)
                with self.lock:                     # (the run's settlement takes this lock: no hold is added after it)
                    if over.is_set():
                        return
                    held = self.ledger.held(pid)
                    if used + step // 2 < held:
                        continue
                    added = self.ledger.top_up(p["user_id"], pid, used + step - held, paid_only=gpu)
                if added:
                    self.db.event(pid, "log", f"The study has used {used} credits so far; {added} more are held from your balance")
                if used >= held + added:            # the balance could not cover what the run has used: it stops here
                    with self.lock:
                        if over.is_set():
                            return
                        self.out_of_credits.add(pid)
                    self.db.event(pid, "error", billing.OUT_OF_CREDITS)
                    cancel.set()
                    return
            except Exception:                       # a missed check is made again at the next one; never the run's end
                log.exception("the credit hold of %s could not be checked", pid)

    def _notify(self, pid: str) -> None:
        """A mail to the study's owner about how it ended, where the site sends mail. Never the reason anything fails."""
        try:
            from . import notify
            notify.study_ended(self.db, self.s, self.mailer, pid)
        except Exception:
            traceback.print_exc()

    def _recent_runs(self) -> dict:
        """What the last finished studies took: minutes, and (where it was measured) memory and CPU."""
        rows = self.db.all("SELECT checks FROM projects WHERE status='done' AND checks IS NOT NULL ORDER BY updated DESC LIMIT 20")
        use = [u for u in ((r["checks"] or {}).get("usage") if isinstance(r["checks"], dict) else None for r in rows) if isinstance(u, dict)]
        out: dict = {}
        secs = [u["seconds"] for u in use if isinstance(u.get("seconds"), (int, float))]
        if secs:
            out["avg_run_minutes"] = round(sum(secs) / len(secs) / 60, 1)
        mem = [u["peak_memory_mb"] for u in use if isinstance(u.get("peak_memory_mb"), (int, float))]
        if mem:
            out["avg_peak_memory_mb"], out["max_peak_memory_mb"] = round(sum(mem) / len(mem)), round(max(mem))
        cpu = [u["cpu_seconds"] for u in use if isinstance(u.get("cpu_seconds"), (int, float))]
        if cpu:
            out["avg_cpu_minutes"] = round(sum(cpu) / len(cpu) / 60, 1)
        return out

    def queue_stats(self) -> dict:
        """The public numbers of the line (`GET /api/queue`)."""
        url = bool(getattr(self.s, "queue_url", ""))
        out = {**self.queue.snapshot(), "order": "fifo" if url else getattr(self.s, "queue_order", "fifo"),
               "store": "postgres" if url else "memory"}
        out.update(self._recent_runs())
        return out

    def queue_state(self, pid: str) -> dict | None:
        """Where a waiting run stands, for its study page."""
        pos = self.queue.position(pid)
        if pos is None:
            return None
        out = {"position": pos, "ahead": pos - 1, **self.queue.snapshot()}
        avg = self._recent_runs().get("avg_run_minutes")
        if avg:                                 # every `capacity` runs that end move the line up by that many
            out["eta_minutes"] = round(avg * (pos / max(1, out["capacity"])), 1)
        return out

    def _hold(self, p: dict) -> None:
        """The gate of every run. Only a study class that is open for the account starts (rhweb/compute.py: today a CPU
        study on a Mac). A CPU study may use the free allowance. A GPU study starts only where GPU studies are listed,
        for an account on the Pro plan and where a GPU host is connected (none of it exists yet: buying credits does not
        open it), and is then held against paid credits alone. Raises compute.ClassUnavailable (compute.GpuUnavailable
        for a GPU study) and billing.InsufficientCredits, and then holds nothing. A brief written before the classes
        existed has no `compute` and is a CPU study on a Mac unless its hardware names a GPU."""
        b = p["brief"] or {}
        gpu = billing.study_class(b.get("hardware")) == "gpu"
        cls = "gpu" if gpu else (b.get("compute") if b.get("compute") in compute.CLASSES else "cpu-mac")
        compute.check(self.s, billing.plan_of(self.db, p["user_id"]), cls, b.get("compute_needs"))
        self.ledger.hold(p["user_id"], p["id"], int(p["est_credits"] or 0), paid_only=gpu)

    def start(self, pid: str, confirmed: int | None = None) -> None:
        """The owner confirmed the estimate: hold it and queue the run. `confirmed` is the number of credits the owner
        was shown and agreed to; it must be the study's estimate as it stands, or nothing is held (a brief rewritten
        in another tab has a new estimate, which has to be confirmed in turn). Raises billing.NotConfirmed,
        billing.InsufficientCredits, compute.ClassUnavailable and queue.QueueFull."""
        with self.lock:                     # two start requests for one project: the second is a no-op
            p = self.db.project(pid)
            if p["status"] in ("queued", "running"):
                return
            if p["status"] not in ("awaiting_approval", "failed", "cancelled") or not p["brief"]:
                raise billing.NotConfirmed(int(p["est_credits"] or 0))     # its brief is being rewritten: a new estimate is coming
            billing.confirm(p["est_credits"], confirmed)
            self.queue.check_room()             # a full line refuses before anything is held
            self._hold(p)
            self.notes[pid] = p["error"] or ""      # a rerun is told why the last attempt ended
            self.user_cancelled.discard(pid)
            cancel = self._enqueue(pid, p["user_id"], phase="repo", error=None, started_at=None)
        self.db.event(pid, "phase", "Queued", "repo")
        self._spawn(self._run, pid, cancel)

    def shutdown(self, timeout: float = 25) -> None:
        """The server is stopping: stop every agent with it (they would otherwise keep running with no
        one watching) and leave their runs queued, so `resume_interrupted` continues them on restart."""
        self.stopping = True
        for ev in list(self.cancels.values()):
            ev.set()
        from .agent import reviewers
        reviewers.stop_running()                # reviewer processes of rounds in flight; those rounds start again on restart
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                if not any(t.is_alive() and t.name.startswith(("_run-", "_revise-", "_review-")) for t in self.threads):
                    return
            time.sleep(0.2)

    def cancel(self, pid: str) -> None:
        self.user_cancelled.add(pid)
        ev = self.cancels.get(pid)
        if ev:
            ev.set()
        p = self.db.project(pid)
        if p and p["status"] == "queued":
            self.queue.withdraw(pid)            # out of the line at once: the runs behind it move up
            self.db.update_project(pid, status="cancelled")
            self.ledger.settle(p["user_id"], pid, 0)
            if p["paper_id"]:                   # a queued revision: the paper waits for a direction again
                from . import venue
                venue.revision_failed(self.db, self.s, p["paper_id"])

    def resume_interrupted(self) -> int:
        """After a restart: re-queue runs that were in flight (the harness state is resumable)."""
        n = 0
        from . import venue
        # Runs that were going get their places back first, then the line in the order it was joined. Each group is
        # entered whole before any place is handed out, so the places go by turn and not to whoever is read first.
        rows = self.db.all("SELECT id, status, attempts, user_id, paper_id, queued_at FROM projects WHERE status IN ('queued','running') "
                           "ORDER BY COALESCE(queued_at, 0), created, id")
        starts = []
        for was in ("running", "queued"):
            with self.queue.refilling():
                for p in (r for r in rows if r["status"] == was):
                    if (p["attempts"] or 0) >= 3:
                        self.db.update_project(p["id"], status="failed", error="The run was interrupted three times by a server restart.")
                        self.ledger.settle(p["user_id"], p["id"], 0)
                        if p["paper_id"]:
                            venue.revision_failed(self.db, self.s, p["paper_id"])
                        continue
                    cancel = self._enqueue(p["id"], p["user_id"], p["queued_at"])
                    self.db.event(p["id"], "log", "Server restarted; resuming the run")
                    starts.append((self._revise if p["paper_id"] else self._run, p["id"], cancel))     # a study with a paper is being revised
        for fn, pid, cancel in starts:
            self._spawn(fn, pid, cancel)
            n += 1
        # review rounds that were running: the round starts again (it stores nothing until it has a decision)
        for paper in self.db.all("SELECT id FROM papers WHERE json_extract(decision, '$.pending') = 1"):
            self._spawn_review(paper["id"])
            n += 1
        # the questions and the brief are made from what is stored: they are simply made again
        for p in self.db.all("SELECT id, status FROM projects WHERE status IN ('clarifying','briefing') ORDER BY created, id"):
            self.db.event(p["id"], "log", "Server restarted; picking this up again")
            self._spawn(self._clarify if p["status"] == "clarifying" else self._brief, p["id"])
            n += 1
        return n

    def _emit(self, pid: str):
        def emit(kind: str, message: str, phase: str | None = None) -> None:
            if kind == "meter":                 # the backend's count of the run's model usage: for the charge, never shown
                try:
                    got = json.loads(message)
                    usd = float(got["model_usd"])
                except (ValueError, KeyError, TypeError, AttributeError):
                    return
                if not billing.usable_usd(usd):
                    log.warning("study %s: an unusable model-usage line was ignored", pid)
                    return
                with self.meter_lock:           # the total of this attempt, so it only grows; a new executor attempt starts over
                    self.meters[pid] = usd if got.get("reset") else max(usd, self.meters.get(pid, 0.0))
                return
            if kind == "swarm":                 # the research swarm's live state (rhweb/swarm.py): kept for the study page
                try:
                    said = swarm_view.record(self.db, pid, message)
                except Exception:
                    log.exception("study %s: a swarm line could not be kept", pid)
                    return
                if said:
                    self.db.event(pid, "log", said, "experiments")
                return
            station = PHASE_TO_STATION.get(phase or "", None)
            self.db.event(pid, kind, message, station)
            if kind == "phase" and station:
                self.db.update_project(pid, phase=station)
        return emit

    def _run(self, pid: str, cancel: threading.Event | None = None) -> None:
        cancel = cancel or self.cancels.setdefault(pid, threading.Event())     # this attempt's switch, and its name in the line
        if not self._take_place(pid, cancel):
            return
        with _Place(self.queue, pid, cancel):
            p = self.db.project(pid)
            if p["status"] != "queued" or cancel.is_set():
                return
            if not p.get("started_at"):         # when it first got a place this time in line (a restart does not move it)
                self.db.update_project(pid, started_at=time.time())
            if not p["brief"]:                  # it joined the line with its answers (auto_start): the brief is written now
                if not self._admit(pid, p, cancel):
                    return
                p = self.db.project(pid)
            user = self.db.one("SELECT * FROM users WHERE id=?", (p["user_id"],))
            started = time.time()
            resume = (p["attempts"] or 0) > 0 and bool(p["workspace"]) and Path(p["workspace"]).exists()
            self.db.update_project(pid, status="running", phase="repo", attempts=(p["attempts"] or 0) + 1)
            remote_ws = bool(getattr(self.backend, "makes_workspace", False))      # the folder is made where the agent runs
            emit, python = self._emit(pid), default_python(self.s)
            ws = Path(p["workspace"]) if p["workspace"] else self.s.workspaces_dir / user["login"] / f"{p['slug']}-{pid[:6]}"
            gh: GitHub | None = None
            clone_url = None
            interrupted = False
            credential = None                   # the run's own GitHub login, where the site hands one out
            agent_began = None                  # when the author agent started working (None: the run never got that far)
            final: dict = {}                    # the terminal project fields, written once in `finally`
            final_event: tuple | None = None
            free = False                        # the run never got going (GitHub refused it): nothing is charged
            with self.meter_lock:
                self.meters.pop(pid, None)      # this attempt's model usage, counted from nothing
            self.out_of_credits.discard(pid)
            over = threading.Event()            # the run has ended: the hold is no longer kept ahead of it
            threading.Thread(target=self._keep_hold, args=(pid, p, started, lambda: agent_began, cancel, over),
                             daemon=True, name=f"hold-{pid}").start()
            try:
                # --- repository
                gh = self.github_for(user)
                repo_url, full = p["repo_url"], p["repo_full_name"]
                own = user.get("provider") not in HOSTED_PROVIDERS and user.get("auth") == "github"
                if own and gh is None:          # a GitHub account whose token was dropped (refused, or run out) since it queued
                    raise GitHubAuthError("no GitHub token for this account")
                if gh is not None and not getattr(gh, "shared", False) and callable(getattr(gh, "check", None)) and gh.check() is False:
                    raise GitHubAuthError("GitHub refused the account's token")     # before anything is made or pushed with it
                if gh and not full:
                    repo = gh.create_repo(p["slug"], description=f"{p['title']} ({self.s.brand} study)"[:340], private=True)
                    full, repo_url = repo["full_name"], repo["html_url"]
                    self.db.event(pid, "artifact", f"Repository created: {repo_url}", "repo")
                elif not gh and not mirror.plain_url(self.s, user["login"], p["slug"], pid):
                    self.db.event(pid, "log", "No GitHub credential for this account: working in a local repository only", "repo")
                clone_url = f"https://github.com/{full}.git" if full else None
                self.db.update_project(pid, workspace=str(ws), repo_url=repo_url, repo_full_name=full)
                if not remote_ws:
                    if discard_half_made(ws):       # killed in the middle of making the folder: made again, and nothing to resume
                        resume = False
                    with (fresh_scaffold(ws) if not ws.exists() else nullcontext()):
                        scaffold_workspace(ws, python=python, brand=self.s.brand, seed=p["seed"], brief=p["brief"], answers=p["answers"],
                                           questions=p["questions"], user=user, venue=p["venue"], repo_url=repo_url)
                        committed = commit_all(ws, "scaffold: project, brief and paper template")
                    if committed:
                        self._push(pid, gh, ws, clone_url)

                # --- research run
                def emit_and_push(kind: str, message: str, phase: str | None = None) -> None:
                    emit(kind, message, phase)
                    if not remote_ws and kind == "phase" and message.split(": ")[-1].startswith("done"):
                        self._push(pid, gh, ws, clone_url)      # (with an executor the folder, and its history, arrive when the run ends)

                credential = self._credential(pid, gh, full, user)
                ctx = RunContext(project_id=pid, seed=p["seed"], brief=p["brief"], workspace=ws, python=python, brand=self.s.brand,
                                 emit=emit_and_push, cancel=cancel, resume=resume, credential=credential,
                                 transcript=self.s.data_dir / "logs" / f"{pid}.agent.jsonl", note=self.notes.pop(pid, ""),
                                 env={"RH_LIBRARY_URL": self.s.public_url or f"http://127.0.0.1:{self.s_port()}"},       # the sandbox closes this machine's own port
                                 steering=lambda: swarm_view.take_steer(self.db, pid),
                                 **self._explore(p),
                                 swarm_halt=swarm_view.Halt(self.db),
                                 swarm_biases=god.biases_for(self.s, p.get("field") or ""))
                if remote_ws:
                    ctx.scaffold = {"answers": p["answers"], "questions": p["questions"], "venue": p["venue"], "repo_url": repo_url,
                                    "user": {"login": user["login"], "name": user.get("name"), "provider": user.get("provider")}}
                agent_began = time.time()       # the author agent is at work from here (billing.actual)
                try:
                    result = self.backend.run(ctx)
                finally:
                    if credential is not None:  # the agent has finished: nothing that follows (checks, mirror) needs its login
                        credential.close()

                # --- the platform's own verification
                self.db.update_project(pid, phase="paper")
                self.db.event(pid, "phase", "Checking the paper: build, run registry, citations", "paper")
                checks = platform_checks(self.backend, ws, self.resolver, self.s.min_pages)
                checks["agent_summary"] = blind.scrub_prose(str(result.get("summary", ""))[:1000])
                checks["results"] = results_summary(ws)
                # what the run took, where it was measured: the number of places follows these (docs/QUEUE.md)
                checks["usage"] = {**{k: v for k, v in (getattr(ctx, "usage", None) or {}).items()
                                      if k in ("cpu_seconds", "peak_memory_mb", "oom_kills") and isinstance(v, (int, float))},
                                   "seconds": round(time.time() - agent_began)}
                from . import security
                with jail.as_owner(ws):
                    security.write_inside(ws, ws / "results" / "platform_check.json", json.dumps(checks, indent=2) + "\n")
                commit_all(ws, "checks: final verification report")
                self._push(pid, gh, ws, clone_url)
                if checks["passed"]:
                    final = dict(status="done", phase="publish", checks=checks, error=None)
                    final_event = ("phase", "Study finished. The paper is ready to read and publish.", "publish")
                else:
                    final = dict(status="failed", checks=checks,
                                 error="The study finished but did not pass the final checks: " + "; ".join(checks["reasons"][:4]))
                    final_event = ("error", "Final checks failed: " + "; ".join(checks["reasons"][:6]), "paper")
            except Cancelled:
                if pid in self.out_of_credits:
                    final, final_event = dict(status="failed", error=billing.OUT_OF_CREDITS), ("log", "Run stopped: credits ran out", None)
                elif self.stopping and pid not in self.user_cancelled:
                    interrupted = True
                    final, final_event = dict(status="queued"), ("log", "Server stopping; the run continues when it is back", None)
                else:
                    final, final_event = dict(status="cancelled", error="Cancelled."), ("log", "Run cancelled", None)
            except GitHubAuthError as e:
                free = agent_began is None
                if getattr(gh, "shared", False):    # the platform's own account (Google / email sign-ins): theirs is not at fault
                    log.error("hosted GitHub refused the platform's token for %s: %s", pid, e)
                    msg = ("The site's GitHub connection was refused while making the study's repository. This is on our side, "
                           "not your account. " + ("Nothing was charged. " if free else "") + "Try again later.")
                else:
                    if user.get("auth") == "github":    # (an owner-code run used this machine's `gh`: the stored token is not at fault)
                        self.forget_github(user["id"])
                    msg = ("Your GitHub sign-in has expired or was revoked, so the study's repository could not be "
                           + ("made. Nothing was charged. " if free else "written to. ") + "Sign in with GitHub again, then run the study again.")
                final, final_event = dict(status="failed", error=msg), ("error", msg, "repo")
            except (AgentError, GitHubError) as e:
                final, final_event = dict(status="failed", error=str(e)[:600]), ("error", str(e)[:1000], None)
            finally:
                if credential is not None:      # before anything else: the run is over, so is its login
                    credential.close()
                # Settle and release first, then make the terminal status visible: the moment a person can
                # press "run again", this thread no longer holds the project's credit hold or its cancel switch.
                over.set()
                gpu = billing.study_class((p["brief"] or {}).get("hardware")) == "gpu"
                with self.lock:
                    if not interrupted:     # an interrupted run keeps its hold and is charged when it finishes
                        used = 0 if free else self._used_safely(pid, p, started, agent_began)
                        charged = self.ledger.settle(p["user_id"], pid, used, paid_only=gpu)
                        final["charged_credits"] = (p["charged_credits"] or 0) + charged
                    self.out_of_credits.discard(pid)
                    with self.meter_lock:
                        self.meters.pop(pid, None)
                    if self.cancels.get(pid) is cancel:
                        del self.cancels[pid]
                    self.user_cancelled.discard(pid)
                    if final:
                        self.db.update_project(pid, **final)
                if final_event:
                    self.db.event(pid, *final_event)
                if not interrupted:
                    self._notify(pid)

    # ------------------------------------------------------------ the venue: review rounds and the revision
    def start_review(self, paper_id: str) -> None:
        """Start the paper's current review round in the background. Raises venue.VenueError when the
        paper is not waiting for one or a round is already running."""
        from . import venue
        venue.claim(self.db, paper_id)          # from here the paper is shown as under review
        self._spawn_review(paper_id)

    def _spawn_review(self, paper_id: str) -> None:
        t = threading.Thread(target=self._review, args=(paper_id,), daemon=True, name=f"_review-{paper_id}")
        with self.lock:
            self.threads = [x for x in self.threads if x.is_alive()] + [t]
        t.start()

    def _review(self, paper_id: str) -> None:
        from . import venue
        from .review import ReviewError
        paper = venue.get(self.db, paper_id)
        pid = paper.get("project_id") if paper else None

        def say(kind: str, message: str) -> None:       # the round's progress, in the study's activity log
            if pid:
                self.db.event(pid, {"review": "log", "decision": "phase"}.get(kind, kind), message, "publish")

        with self.review_slots:
            if self.stopping:
                return                          # still marked as running: starts again with the server
            if pid:
                self.db.update_project(pid, error=None)
            say("phase", f"Review round {paper.get('round') or 1}: the panel is reading the paper")
            try:
                panel, chair = self.make_panel() if self.make_panel else (None, None)
                out = venue.run_review(self.db, self.s, paper_id, panel=panel, chair=chair, claimed=True, emit=say)
            except (ReviewError, venue.VenueError) as e:
                if self.stopping:               # the server is stopping, the reviewers were stopped with it: run it again on restart
                    self.db.update_paper(paper_id, decision={"pending": True, "round": paper.get("round") or 1, "started": _now()})
                    return
                venue.release(self.db, paper_id)        # whatever failed, and wherever: the paper is not left marked as under review
                if pid:
                    self.db.update_project(pid, error=f"The review round did not finish: {str(e)[:400]} It can be run again.")
                say("error", f"The review round did not finish: {str(e)[:600]}")
                return
            except Exception as e:              # never leave a paper marked as under review with nothing running
                traceback.print_exc()
                venue.release(self.db, paper_id)
                if pid:
                    self.db.update_project(pid, error=f"The review round did not finish (internal error: {str(e)[:200]}). It can be run again.")
                say("error", f"internal error in the review round: {str(e)[:300]}")
                return
            if out["status"] in ("revise", "rejected"):
                say("phase", "The paper was not accepted in this round. Read the reviews, then write your direction for the "
                             "revision, or withdraw the paper.")

    def start_revision(self, pid: str, user: dict, text, confirmed: int | None = None) -> None:
        """The owner sent a direction and confirmed the estimate (`confirmed`, as in `start`): store it (as the person
        wrote it), hold the estimate, queue the revision. Raises venue.VenueError (state, empty or oversized text),
        billing.NotConfirmed, billing.InsufficientCredits and compute.ClassUnavailable; in each case nothing is stored and
        nothing starts."""
        from . import venue
        with self.lock:
            p = self.db.project(pid)
            paper = venue.get(self.db, p["paper_id"] or "")
            if not paper:
                raise venue.VenueError("This study has not been submitted.")
            if p["status"] in ("queued", "running"):
                raise venue.VenueError("The study is already running.")
            venue.check_direction(paper, text)
            if not p["workspace"] or not Path(p["workspace"]).exists():
                raise venue.VenueError("The study's workspace is not on this server: the revision cannot run here.")
            billing.confirm(p["est_credits"], confirmed)
            self.queue.check_room()
            self._hold(p)
            try:
                venue.record_direction(self.db, self.s, paper, user, text)
            except venue.VenueError:
                self.ledger.settle(p["user_id"], pid, 0)
                raise
            self.user_cancelled.discard(pid)
            cancel = self._enqueue(pid, p["user_id"], phase="publish", error=None, attempts=0, started_at=None)
        self.db.event(pid, "phase", "Direction received. The revision is queued: it carries out what your direction says, "
                                    "and nothing else", "publish")
        self._spawn(self._revise, pid, cancel)

    def _revise(self, pid: str, cancel: threading.Event | None = None) -> None:
        """The revision run: the author backend carries out the stored direction in the study's workspace,
        the platform checks the result, the next version is stored and the final review round starts."""
        from . import venue
        from .library import PublishError
        cancel = cancel or self.cancels.setdefault(pid, threading.Event())
        new_paper = None
        if not self._take_place(pid, cancel):
            return
        with _Place(self.queue, pid, cancel):
            p = self.db.project(pid)
            if p["status"] != "queued" or cancel.is_set():
                return
            if not p.get("started_at"):         # when it first got a place this time in line (a restart does not move it)
                self.db.update_project(pid, started_at=time.time())
            paper = venue.get(self.db, p["paper_id"] or "")
            user = self.db.one("SELECT * FROM users WHERE id=?", (p["user_id"],))
            started = time.time()
            resume = (p["attempts"] or 0) > 0
            self.db.update_project(pid, status="running", phase="publish", attempts=(p["attempts"] or 0) + 1)
            emit, python = self._emit(pid), default_python(self.s)
            ws = Path(p["workspace"] or "/nonexistent")
            gh: GitHub | None = None
            clone_url = f"https://github.com/{p['repo_full_name']}.git" if p["repo_full_name"] else None
            interrupted = False
            credential = None
            agent_began = None
            final: dict = {}
            final_event: tuple | None = None
            with self.meter_lock:
                self.meters.pop(pid, None)
            self.out_of_credits.discard(pid)
            over = threading.Event()
            threading.Thread(target=self._keep_hold, args=(pid, p, started, lambda: agent_began, cancel, over),
                             daemon=True, name=f"hold-{pid}").start()
            try:
                if not paper:
                    raise venue.VenueError("This study has not been submitted.")
                gh = self.github_for(user)

                def emit_and_push(kind: str, message: str, phase: str | None = None) -> None:
                    emit(kind, message, phase)
                    if kind == "phase" and message.split(": ")[-1].startswith("done"):
                        self._push(pid, gh, ws, clone_url)

                self.db.event(pid, "phase", "Revising: your direction is being carried out", "publish")
                credential = self._credential(pid, gh, p["repo_full_name"], user)
                agent_began = time.time()       # the author agent is at work from here (billing.actual)
                try:
                    new_paper, checks, _ = venue.execute_revision(
                        self.db, self.s, self.backend, paper, ws, python=python, emit=emit_and_push, cancel=cancel,
                        resolver=self.resolver, resume=resume, project=p,
                        transcript=self.s.data_dir / "logs" / f"{pid}.agent.jsonl", credential=credential,
                        env={"RH_LIBRARY_URL": self.s.public_url or f"http://127.0.0.1:{self.s_port()}"})       # the sandbox closes this machine's own port
                except venue.RevisionFailed as e:
                    self._push(pid, gh, ws, clone_url)
                    final = dict(status="failed", phase="publish", checks=e.checks,
                                 error="The revision did not pass the platform's checks: " + "; ".join(e.reasons[:4])
                                       + ". Send another direction, or withdraw the paper.")
                    final_event = ("error", "The revision did not pass the checks: " + "; ".join(e.reasons[:6]), "publish")
                else:
                    self._push(pid, gh, ws, clone_url)
                    final = dict(status="done", phase="publish", checks=checks, error=None)
                    final_event = ("phase", f"Revision stored as version {new_paper['version']}. Review round "
                                            f"{new_paper['round']} starts", "publish")
            except Cancelled:
                if pid in self.out_of_credits:
                    final = dict(status="failed", error="Your credits ran out while the revision was running, so it was stopped. "
                                                        "Add credits and send the direction again.")
                    final_event = ("log", "Revision stopped: credits ran out", None)
                elif self.stopping and pid not in self.user_cancelled:
                    interrupted = True
                    final, final_event = dict(status="queued"), ("log", "Server stopping; the revision continues when it is back", None)
                else:
                    final, final_event = dict(status="cancelled", error="The revision was stopped. Send a direction again, or withdraw the paper."), \
                                         ("log", "Revision stopped", None)
            except (AgentError, GitHubError, venue.VenueError, PublishError) as e:
                final = dict(status="failed", error=f"The revision did not finish: {str(e)[:500]} Send another direction, or withdraw the paper.")
                final_event = ("error", str(e)[:1000], None)
            finally:
                if credential is not None:
                    credential.close()
                over.set()
                gpu = billing.study_class((p["brief"] or {}).get("hardware")) == "gpu"
                with self.lock:
                    if not interrupted:
                        used = self._used_safely(pid, p, started, agent_began)
                        charged = self.ledger.settle(p["user_id"], pid, used, paid_only=gpu)
                        final["charged_credits"] = (p["charged_credits"] or 0) + charged
                        if new_paper is None and paper:     # no new version: the paper waits for a direction again
                            venue.revision_failed(self.db, self.s, paper["id"])
                    self.out_of_credits.discard(pid)
                    with self.meter_lock:
                        self.meters.pop(pid, None)
                    if self.cancels.get(pid) is cancel:
                        del self.cancels[pid]
                    self.user_cancelled.discard(pid)
                    if final:                   # (after an error nobody expected, `_guard` marks the study failed)
                        self.db.update_project(pid, **final)
                if final_event:
                    self.db.event(pid, *final_event)
                if not interrupted and final.get("status") == "failed":       # (a revision that passed goes on to its review round)
                    self._notify(pid)
        if new_paper is not None:
            try:
                self.start_review(new_paper["id"])
            except venue.VenueError as e:
                self.db.event(pid, "error", f"the final review round could not be started: {str(e)[:300]}", "publish")

    def s_port(self) -> int:
        import os
        return int(os.environ.get("RH_PORT", "8787"))

    def _push(self, pid: str, gh: GitHub | None, ws: Path, clone_url: str | None) -> None:
        """Mirror the workspace to the study's repositories; a change made there from outside is rejected (rhweb/mirror.py).
        A failed push never fails the study: the next push retries."""
        mirror.mirror_project(self.db, self.s, pid, ws, gh, clone_url)


def _now() -> str:
    from .db import now
    return now()
