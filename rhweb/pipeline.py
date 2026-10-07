"""The job pipeline: seed -> clarifying questions -> brief -> novelty gate -> repository -> research run
(with the theory check after the main experiments) -> checks.

Stations shown to the user (in order): clarify, brief, repo, literature, experiments, results,
paper, publish. The harness's own phases (novelty, setup, baselines, experiments, ablations,
results, improve, paper) are mapped onto them. Work happens on background threads; every state
change is written to SQLite so a page reload or a server restart loses nothing.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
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

from . import billing, gates
from .agent.backends import AgentError, Cancelled, RunContext, _claude_env, default_python, harness_env, rh, signal_guard, stop_tree
from .db import DB
from . import mirror
from .github import GitHub, GitHubError, git

STATIONS = ["clarify", "brief", "repo", "literature", "experiments", "results", "paper", "publish"]     # "publish": submission and review
PHASE_TO_STATION = {"novelty": "literature", "setup": "experiments", "baselines": "experiments", "experiments": "experiments",
                    "ablations": "experiments", "results": "results", "improve": "results", "paper": "paper"}
ACTIVE = ("clarifying", "briefing", "surveying", "queued", "running")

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
    return (f"\\IEEEauthorblockN{{{tex_escape(name)}}}\n"
            f"\\IEEEauthorblockA{{\\textit{{github.com/{tex_escape(login)}}}{' \\\\ ' + repo if repo else ''}}}\n"
            f"\\thanks{{Produced by the {b} {PROVENANCE_PHRASE} from a research seed and direction given by the named author: "
            f"the pipeline ran the experiments and wrote the text. Every reported result is traced to logged runs in the linked "
            f"repository and every reference was checked against arXiv, Crossref, DataCite or OpenAlex.}}\n")


def byline(ws: Path) -> str:
    """The name in the paper's author block (what the PDF shows), read back from author.tex."""
    try:
        m = re.search(r"\\IEEEauthorblockN\{(.*?)\}", (ws / "paper" / "sections" / "author.tex").read_text(errors="ignore"))
    except OSError:
        m = None
    return re.sub(r"\\([&%$#_{}])", r"\1", m.group(1)).strip() if m else ""


def brief_md(seed: str, brief: dict, answers: dict | None, questions: dict | None, approved_automatically: str | None = None) -> str:
    """BRIEF.md. What the owner's Autopilot setting decided without asking (the questions skipped, the brief approved
    and the credits held) is said here, so the study's repository records it."""
    lines = [f"# {brief.get('title', 'Research brief')}", "", "## Seed", seed.strip(), ""]
    if answers and answers.get("autopilot"):
        lines += ["## Clarifications", "The clarifying questions were not asked: the owner's autonomy setting was Autopilot, and the first "
                                       "brief was written from the seed alone."]
        if answers.get("notes"):
            lines.append(f"- **Notes added later by the owner:** {answers['notes']}")
        lines.append("")
    elif questions and answers:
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
    if approved_automatically:
        lines += [f"Approval: this brief was approved and the credits for the run were held automatically ({approved_automatically}): the "
                  "owner's autonomy setting was Autopilot, and nobody clicked Approve.", ""]
    lines += [f"Field: {brief.get('field', '')} {brief.get('subfield', '')}".strip(),
              f"Scale: quick study, {brief.get('hardware', 'cpu')}, about {brief.get('est_minutes', 30)} minutes of experiments."]
    return "\n".join(lines) + "\n"


def scaffold_workspace(ws: Path, *, python: str, brand: str, seed: str, brief: dict, answers: dict | None, questions: dict | None,
                       user: dict, venue: str, repo_url: str | None, origin: str = "user", approved_automatically: str | None = None) -> None:
    """Create the standalone harness project that becomes the user's repository."""
    ws.parent.mkdir(parents=True, exist_ok=True)
    if not (ws / "state.json").exists():
        r = subprocess.run([python, "-m", "rh.cli", "init", brief["slug"], "--direction", seed, "--path", str(ws),
                            "--profile", "quick", "--venue", venue], capture_output=True, text=True, timeout=120, env=harness_env())
        if r.returncode != 0:
            raise AgentError(f"could not create the project: {(r.stdout + r.stderr)[-400:]}")
        rh(python, ws, "paper", "init")
    name = user.get("name") or user["login"]
    (ws / "paper" / "sections" / "author.tex").write_text(author_tex(brand, name, user["login"], repo_url, origin, key=brief["slug"]))
    (ws / "BRIEF.md").write_text(brief_md(seed, brief, answers, questions, approved_automatically))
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
    if not (ws / ".git").exists():
        git(["init", "-q", "-b", "main"], ws)
    git(["config", "user.name", name], ws)
    git(["config", "user.email", f"{user['login']}@users.noreply.github.com"], ws)
    gitops.init(ws)  # commit-msg hook


def keep_transcript_private(ws: Path) -> None:
    """A workspace made by an older version tracks the raw agent transcript: ignore and untrack it."""
    gi = ws / ".gitignore"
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
    if pdf.exists():                            # moved aside: whatever engine runs, a PDF that exists afterwards is this build's
        pdf.replace(kept)
    try:
        rc, output = _run_build(ws, timeout)
        ok, note = rc == 0 and pdf.exists(), ""
        if not ok:                              # the engine's own error lines, without this machine's paths
            lines = [l.strip().replace(str(ws) + "/", "").replace(str(ws), ".") for l in output.splitlines() if l.strip()]
            errs = [l for l in lines if l.lower().startswith(("error", "!")) or "undefined control sequence" in l.lower()]
            note = ("the sources do not compile: " + " | ".join((errs or lines[-2:])[:3]))[:300] if lines else "the sources do not compile"
    except (OSError, subprocess.SubprocessError) as e:
        ok, note = False, f"build did not run: {str(e)[:120]}"
    if ok:
        kept.unlink(missing_ok=True)
    elif kept.exists():                         # leave the workspace as it was found (a partial PDF of the failed build goes)
        kept.replace(pdf)
    return ok, note


def _run_build(ws: Path, timeout: int) -> tuple[int, str]:
    """`rh paper build` in its own session. On timeout the whole tree goes (the LaTeX engine runs below
    `rh`), so nothing writes a PDF after the previous one was put back."""
    # -P: the workspace (cwd) is not on the import path, so agent-written files cannot stand in for the harness
    proc = subprocess.Popen(signal_guard() + [sys.executable, "-P", "-m", "rh.cli", "paper", "build"], cwd=ws,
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
    rows = [r for r in registry.read_rows(pp.runs)
            if r.get("status") == "ok" and r.get("metrics") and not registry.is_hand_logged(r)]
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
    for t in targets:                           # the copy holds the metrics the original run wrote: never read those back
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
                                            "RH_RUN_LOG": str(scratch / f"{ident['run_id']}.rh.log")}))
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
            proc = subprocess.Popen(signal_guard() + argv, cwd=run_cwd, env=env, stdout=lf, stderr=subprocess.STDOUT,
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


def check_integrity(ws: Path) -> dict:
    """The platform's re-check of every number: the trace of the paper's numbers to the registry, the run
    records against their logs, and a sample of runs executed again. Writes paper/number_trace.json and
    results/integrity_report.json into the workspace (they are committed and published with the paper)."""
    from rh import numbers as rh_numbers
    pp = ProjectPaths(ws)
    try:
        tr = rh_numbers.trace(pp)
        hand, problems = rh_checks.run_records(pp, rh_numbers.groups_used(pp, tr))
        error = None
    except Exception as e:                      # a registry or source file that cannot be read is not a pass
        tr = {"numbers": [], "untraced": [], "constants": [], "summary": {"checked": 0, "traced": 0, "untraced": 0, "by_type": {}, "files": [], "ok": False}}
        hand, problems, error = [], [], f"the numbers could not be traced: {str(e)[:200]}"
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
    try:
        rh_numbers.write_trace(pp, tr)
        pp.results.mkdir(parents=True, exist_ok=True)
        (pp.results / "integrity_report.json").write_text(json.dumps(out, indent=1) + "\n")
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


def verify_workspace(ws: Path, resolver=None) -> dict:
    """The platform's own final check, independent of what the agent says: the PDF exists, the run
    registry has real rows, every cited reference resolves, every number in the paper is traced to
    the registry and a sample of runs gives the logged values when run again, and `rh check` is READY."""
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
    out["runs_failed"] = int(len(df) - len(ok)) if not df.empty else 0
    out["systems"] = sorted(set(main.name)) if not main.empty else []
    out["seeds"] = int(main.groupby("name").seed.nunique().min()) if not main.empty else 0
    out["compute_seconds"] = round(float(sum((p or {}).get("duration_s") or 0 for p in df.provenance)), 1) if not df.empty else 0.0
    try:
        rep = rh_citations.verify_paper(pp.paper, resolver or rh_citations.FreshResolver(), use_cache=False)
        out["citations"] = {**rep["summary"], "references": [
            {"key": r["key"], "status": r["status"], "title": (r.get("resolved") or {}).get("title") or r.get("title"),
             "url": (r.get("resolved") or {}).get("url"), "year": (r.get("resolved") or {}).get("year"),
             "authors": ((r.get("resolved") or {}).get("authors") or [])[:8]} for r in rep["entries"] if r.get("cited")]}
    except Exception as e:
        out["citations"] = {"ok": False, "error": str(e)[:300], "cited": 0, "cited_verified": 0, "references": []}
    out["integrity"] = check_integrity(ws)
    fails, warns = rh_checks.run(pp, min_seeds=3)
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


class Runner:
    """Background execution. One instance per app."""

    def __init__(self, settings, db: DB, backend, github_for, resolver=None, searcher=None):
        self.s, self.db, self.backend, self.github_for, self.resolver = settings, db, backend, github_for, resolver
        self.searcher = searcher                # the novelty gate's literature search; None = the scholarly indexes (gates.ScholarSearch)
        self.may_start = None                   # (user) -> why an Autopilot study may not be started now, or None (the app puts its limits here)
        self.ledger = billing.Ledger(db)
        self.slots = threading.BoundedSemaphore(max(1, settings.max_concurrent_jobs))
        self.cancels: dict[str, threading.Event] = {}
        self.threads: list[threading.Thread] = []
        self.lock = threading.Lock()
        self.stopping = False               # set by shutdown(): cancelled runs go back to "queued" and resume on restart
        self.user_cancelled: set[str] = set()   # a person pressed Stop: that run is cancelled even if the server stops too
        self.notes: dict[str, str] = {}         # project id -> how its previous attempt ended
        # review rounds are model calls, not study compute: their own, small number of slots
        self.review_slots = threading.BoundedSemaphore(max(1, int(getattr(settings, "max_reviews", 2))))
        self.make_panel = None                  # () -> (panel, chair); None = the configured panel (tests put their own here)

    # ------------------------------------------------------------ helpers
    def _spawn(self, fn, pid: str) -> None:
        t = threading.Thread(target=self._guard, args=(fn, pid), daemon=True, name=f"{fn.__name__}-{pid}")
        with self.lock:
            self.threads = [x for x in self.threads if x.is_alive()] + [t]
        t.start()

    def _guard(self, fn, pid: str) -> None:
        try:
            fn(pid)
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
                    (pid, user["id"], seed.strip(), "clarifying", "clarify", self.backend.name, _now(), _now()))
        self.db.event(pid, "phase", "Reading the seed and preparing questions", "clarify")
        self._spawn(self._clarify, pid)
        return pid

    def _clarify(self, pid: str) -> None:
        p = self.db.project(pid)
        try:
            q = self.backend.clarify(p["seed"])
        except AgentError as e:
            self.db.update_project(pid, status="failed", error=f"Could not prepare questions: {e}")
            self.db.event(pid, "error", str(e), "clarify")
            return
        if self.autonomy(p["user_id"]) == "autopilot":      # nobody is asked: the brief is written from the seed alone
            self.db.update_project(pid, questions=q, answers={"autopilot": True}, status="briefing", phase="brief",
                                   field=q.get("field"), subfield=q.get("subfield"))
            self.db.event(pid, "phase", "Autopilot: the questions are skipped and the brief is written from the seed", "brief")
            self._brief(pid)
            return
        self.db.update_project(pid, questions=q, status="awaiting_answers", field=q.get("field"), subfield=q.get("subfield"))
        self.db.event(pid, "phase", "Questions ready", "clarify")

    def submit_answers(self, pid: str, answers: dict) -> None:
        self.db.update_project(pid, answers=answers, status="briefing", phase="brief")
        self.db.event(pid, "phase", "Writing the research brief", "brief")
        self._spawn(self._brief, pid)

    def revise_brief(self, pid: str, note: str) -> None:
        """The owner asked for a change before approving: the note joins their earlier notes and the brief is written again."""
        p = self.db.project(pid)
        answers = dict(p["answers"] or {})
        answers["notes"] = (str(answers.get("notes", "")).strip() + "\n" + note.strip()).strip()[-3000:]     # the newest change is never the part cut off
        self.db.update_project(pid, answers=answers, status="briefing", phase="brief")
        self.db.event(pid, "phase", "Rewriting the research brief with your change", "brief")
        self._spawn(self._brief, pid)

    def _brief(self, pid: str) -> None:
        p = self.db.project(pid)
        try:
            b = self.backend.brief(p["seed"], p["answers"] or {}, p["questions"])
        except AgentError as e:
            if not self._back_to_gate(pid, f"The brief could not be rewritten ({str(e)[:200]}). Nothing changed: answer again."):
                self.db.update_project(pid, status="failed", error=f"Could not write the brief: {e}")
            self.db.event(pid, "error", str(e), "brief")
            return
        est = billing.estimate("quick", b.get("hardware", "cpu"), b.get("est_minutes", 30))
        self.db.update_project(pid, brief=b, title=b["title"], slug=b["slug"],
                               field=b.get("field") or p.get("field"), subfield=b.get("subfield") or p.get("subfield"),
                               est_credits=est["total"])
        self._after_brief(pid)

    # ------------------------------------------------------------ the novelty gate (rhweb/gates.py, docs/GATES.md)
    def autonomy(self, user_id) -> str:
        """The owner's setting now (hands_on | balanced | autopilot): read each time a gate is reached."""
        return gates.autonomy_of(self.db.one("SELECT autonomy FROM users WHERE id=?", (user_id,)))

    def _after_brief(self, pid: str) -> None:
        """A brief has been written: the novelty gate, then what the owner's autonomy setting makes of its outcome."""
        self._novelty_gate(pid)
        self._settle_novelty(pid)

    def _settle_novelty(self, pid: str) -> None:
        """Apply the owner's autonomy setting to where the novelty gate left the study. Autopilot: a stopped gate is
        continued, recorded as continued automatically, and the brief is approved. Hands-on: a report that did not
        stop the study still waits to be confirmed. Balanced: nothing to do."""
        p = self.db.project(pid)
        if not p or p["status"] not in ("awaiting_novelty", "awaiting_approval"):
            return
        level = self.autonomy(p["user_id"])
        novelty = dict(p["novelty"] or {})
        rounds = list(novelty.get("rounds") or [])
        last = rounds[-1] if rounds else None
        if level == "autopilot" and p["status"] == "awaiting_novelty" and last and not last.get("action"):
            rounds[-1] = {**last, "action": "proceed", "by": "autopilot", "decided": _now(),
                          "note": "Continued automatically: the owner's autonomy setting is Autopilot."}
            novelty["rounds"] = rounds
            if self.db.changed("UPDATE projects SET status='awaiting_approval', novelty=?, updated=? WHERE id=? AND status='awaiting_novelty'",
                               (json.dumps(novelty), _now(), pid)):
                self.db.event(pid, "phase", f"Autopilot: the novelty check judged this idea {last.get('verdict')}; the study continues "
                                            "without asking, and that is recorded with the prior-work report", "brief")
                self._prestudy(pid)
        elif level == "hands_on":
            self.confirm_first(pid)
        p = self.db.project(pid)
        if level == "autopilot" and p["status"] == "awaiting_approval" and p["brief"] and not p["paper_id"]:
            self._auto_start(pid)

    def confirm_first(self, pid: str) -> bool:
        """Hands-on: a prior-work report that did not stop the study and that its owner has not answered yet waits to be
        confirmed. True when the study is (now) waiting for that; also called before a start, so an unconfirmed report
        cannot be started past."""
        p = self.db.project(pid)
        novelty = dict((p or {}).get("novelty") or {})
        rounds = list(novelty.get("rounds") or [])
        if (not p or not rounds or not getattr(self.s, "novelty_gate", True) or self.autonomy(p["user_id"]) != "hands_on"
                or rounds[-1].get("stop") or rounds[-1].get("action")):
            return False
        if p["status"] == "awaiting_novelty":
            return True
        if p["status"] != "awaiting_approval" or rounds[-1].get("hold"):
            return False
        rounds[-1] = {**rounds[-1], "hold": "hands_on"}
        novelty["rounds"] = rounds
        if not self.db.changed("UPDATE projects SET status='awaiting_novelty', novelty=?, updated=? WHERE id=? AND status='awaiting_approval'",
                               (json.dumps(novelty), _now(), pid)):
            return (self.db.project(pid) or {}).get("status") == "awaiting_novelty"     # someone else applied it just now
        self.db.event(pid, "phase", "Hands-on: read the prior-work report and confirm before the brief is put to you", "brief")
        return True

    def _auto_start(self, pid: str) -> None:
        """Autopilot: approve the brief for the owner. The same limits apply as to a click on "Approve": the account's
        room for running studies and its credits. When either is missing the study waits for the owner, with the reason."""
        p = self.db.project(pid)
        user = self.db.one("SELECT * FROM users WHERE id=?", (p["user_id"],))
        try:
            why = self.may_start(user) if self.may_start else None
        except Exception as e:
            why = str(e)[:200] or "the account's limits could not be checked."
        if why:
            self.db.event(pid, "log", f"Autopilot did not start the study: {why} Approve it on this page when you are ready.", "brief")
            return
        try:
            if not self.start(pid, expect="awaiting_approval", auto=True):
                return                          # the owner got there first, or the study moved on: nothing was approved for them
        except billing.InsufficientCredits as e:
            self.db.event(pid, "log", f"Autopilot did not start the study: it needs {e.needed} credits and the account has {e.balance}. "
                                      "Add credits, then approve it on this page.", "brief")
            return
        self.db.event(pid, "log", "Autopilot: the brief was approved and the credits held automatically", "repo")

    def _novelty_gate(self, pid: str) -> None:
        """Search the literature for the brief, unless this very idea was searched already."""
        p = self.db.project(pid)
        novelty = dict(p["novelty"] or {})
        rounds = list(novelty.get("rounds") or [])
        last = rounds[-1] if rounds else None
        same = bool(last) and last.get("fingerprint") == gates.fingerprint(p["brief"])
        if getattr(self.s, "novelty_gate", True) and last and same and (not last.get("stop") or last.get("action") == "proceed"):
            # the same question, method and hypotheses as the last search, which passed or was overridden: that report stands
            self.db.update_project(pid, status="awaiting_approval")
            self.db.event(pid, "phase", "Brief ready for approval (the idea is the one already searched for)", "brief")
            return
        if getattr(self.s, "novelty_gate", True) and last and (same or len(rounds) >= gates.NOVELTY_MAX_ROUNDS):
            if same:                            # the owner revised, and the rewritten brief is the idea that was stopped: it still is
                again = {k: v for k, v in last.items() if k not in ("action", "note", "by", "decided")}
                again.update(at=_now(), repeated="same_idea")
                said = "The rewritten brief asks the same question with the same method, so the earlier search stands"
            else:                               # a different idea and no search left for it: it has not been checked, and the page says so
                again = {"at": _now(), "fingerprint": gates.fingerprint(p["brief"]), "queries": [], "sources": {"answered": [], "failed": {}},
                         "found": 0, "read": 0, "verdict": "unverified", "stop": True, "reasoning": "", "gap": "", "closest": [], "pivots": [],
                         "also_read": [], "dropped": {}, "judge": "", "repeated": "no_searches_left",
                         "why_unverified": "The brief has changed since the last search and this study has used all its literature "
                                           "searches, so the literature has not been searched for this idea."}
                said = "This study has used all its literature searches; the changed idea has not been searched for"
            novelty["rounds"] = rounds + [again]
            self.db.update_project(pid, novelty=novelty, status="awaiting_novelty")
            self.db.event(pid, "phase", said, "brief")
            self._prestudy(pid)
            return
        if not getattr(self.s, "novelty_gate", True):
            self.db.update_project(pid, status="awaiting_approval")
            self.db.event(pid, "phase", "Brief ready for approval", "brief")
            return
        self.db.update_project(pid, status="surveying")
        self._survey(pid, settle=False)

    def search_before_start(self, pid: str) -> bool:
        """True (and the search is started) when the brief about to run is not the one the last search was about: a
        study is never started on an idea the literature was not searched for. A study from before the gate existed
        has no search at all and starts as it always did."""
        with self.lock:
            p = self.db.project(pid)
            rounds = (p["novelty"] or {}).get("rounds") or []
            if not getattr(self.s, "novelty_gate", True) or not rounds or not p["brief"] \
                    or rounds[-1].get("fingerprint") == gates.fingerprint(p["brief"]):
                return False
            self.db.update_project(pid, status="surveying", phase="brief", error=None)
        self.db.event(pid, "log", "The brief is not the one the literature was searched for: searching before anything runs", "brief")
        self._spawn(self._survey, pid)
        return True

    def _back_to_gate(self, pid: str, why: str) -> bool:
        """A revision asked for at the novelty gate did not get as far as a new brief (the model failed, the server
        restarted): the study waits at the gate again with its last report, rather than ending as failed with no way
        on. False when the study did not come from the gate."""
        p = self.db.project(pid)
        novelty = dict((p or {}).get("novelty") or {})
        rounds = list(novelty.get("rounds") or [])
        if not rounds or not p["brief"] or rounds[-1].get("action") != "revise":
            return False
        rounds[-1] = {k: v for k, v in rounds[-1].items() if k not in ("action", "note", "by", "decided")}
        novelty["rounds"] = rounds
        self.db.update_project(pid, novelty=novelty, status="awaiting_novelty", error=None)
        self.db.event(pid, "log", why, "brief")
        return True

    def _survey(self, pid: str, settle: bool = True) -> None:
        """One round of the novelty gate. Whatever happens, the study ends up waiting for its owner: for the
        approval when nothing close was found, at the gate when something was or when the search could not be done."""
        p = self.db.project(pid)
        if not p or p["status"] != "surveying" or not p["brief"]:
            return
        self.db.event(pid, "phase", "Searching arXiv, Semantic Scholar, OpenAlex and OpenReview for work that already did this", "brief")
        try:
            report = gates.survey(p["brief"], self.backend, self.searcher, lambda m: self.db.event(pid, "log", m, "brief"),
                                  deadline_s=float(getattr(self.s, "survey_deadline_s", 420)))
        except Exception as e:                  # never a dead end: the owner is told the search did not work and may run it again
            traceback.print_exc()
            report = {"at": _now(), "fingerprint": gates.fingerprint(p["brief"]), "queries": [], "sources": {"answered": [], "failed": {}},
                      "found": 0, "read": 0, "verdict": "unverified", "stop": True, "reasoning": "", "gap": "", "closest": [], "pivots": [],
                      "also_read": [], "dropped": {}, "judge": "", "why_unverified": f"The search broke down ({type(e).__name__})."}
        p = self.db.project(pid)
        novelty = dict(p["novelty"] or {})
        if not report["stop"] and self.autonomy(p["user_id"]) == "hands_on":
            report["hold"] = "hands_on"         # decided in the write that makes the status visible: there is no moment in which it can be started
        novelty["rounds"] = list(novelty.get("rounds") or []) + [report]
        status = "awaiting_novelty" if report["stop"] or report.get("hold") else "awaiting_approval"
        if not self.db.changed("UPDATE projects SET status=?, novelty=?, updated=? WHERE id=? AND status='surveying'",
                               (status, json.dumps(novelty), _now(), pid)):
            return                              # dropped or changed while the search ran
        self._prestudy(pid)
        names = ", ".join(gates.SOURCE_NAMES.get(x, x) for x in report["sources"]["answered"]) or "no index"
        if report["verdict"] == "low":
            self.db.event(pid, "phase", f"Novelty check: existing papers already cover much of this idea ({report['read']} read, from {names}). "
                                        "Nothing runs until you revise the idea or choose to continue", "brief")
        elif report["verdict"] == "unverified":
            self.db.event(pid, "phase", "Novelty check: the literature search could not be completed. " + report.get("why_unverified", ""), "brief")
        else:
            self.db.event(pid, "phase", f"Novelty check: no paper that already does this among the {report['read']} read ({names}). "
                          + ("Hands-on: read the report and confirm before the brief is put to you" if report.get("hold") else "Brief ready for approval"), "brief")
        if settle:                              # a search started on its own (search again, a restart): the autonomy setting applies here
            self._settle_novelty(pid)

    def _prestudy(self, pid: str) -> None:
        """The brief and the prior-work report as files, for the assistant, while the study has no workspace yet."""
        p = self.db.project(pid)
        try:
            folder = prestudy_dir(self.s, pid)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "BRIEF.md").write_text(brief_md(p["seed"], p["brief"] or {}, p["answers"], p["questions"]))
            gates.write_novelty_files(folder, p["novelty"], self.s.brand)
        except OSError:
            pass

    def resolve_novelty(self, pid: str, user: dict, action: str, note="") -> str:
        """The owner's answer at the novelty gate: revise the idea (the brief is rewritten and the literature
        searched again), search again, continue with the idea as it is, or drop the study. Returns the new
        status. Raises gates.GateError when the study is not waiting there or the answer cannot be taken."""
        note = " ".join(str(note or "").split())[:1500]
        respawn = rebrief = None
        with self.lock:                         # two answers at once: the second finds the study no longer waiting
            p = self.db.project(pid)
            novelty = dict(p["novelty"] or {})
            rounds = list(novelty.get("rounds") or [])
            if p["status"] != "awaiting_novelty" or not rounds:
                raise gates.GateError("This study is not waiting at the novelty check.")
            if action not in ("revise", "retry", "proceed", "abandon"):
                raise gates.GateError("Choose to revise the idea, search again, continue, or drop the study.", 400)
            if action in ("revise", "retry") and len(rounds) >= gates.NOVELTY_MAX_ROUNDS:
                raise gates.GateError(f"The literature has been searched {len(rounds)} times for this study, which is the most one study "
                                      "gets. Continue with the idea as it is, or drop the study and start a new one.")
            if action == "revise" and len(note) < gates.NOTE_MIN:
                raise gates.GateError("Say how the idea should change.", 400)
            rounds[-1] = {**rounds[-1], "action": action, "note": note, "by": user["login"], "decided": _now()}
            novelty["rounds"] = rounds
            if action == "proceed":
                self.db.update_project(pid, novelty=novelty, status="awaiting_approval")
                status = "awaiting_approval"
            elif action == "abandon":
                self.db.update_project(pid, novelty=novelty, status="cancelled", error="Dropped at the novelty check by its owner.")
                status = "cancelled"
            elif action == "retry":
                self.db.update_project(pid, novelty=novelty, status="surveying")
                status, respawn = "surveying", True
            else:
                closest = ", ".join(c["label"] for c in (rounds[-1].get("closest") or [])[:3])
                rebrief = ("After the platform's search of prior work" + (f" (closest: {closest})" if closest else "")
                           + f", the owner changed the idea: {note}")
                self.db.update_project(pid, novelty=novelty, status="briefing", phase="brief")   # inside the lock: a second answer finds it gone
                status = "briefing"
        self._prestudy(pid)
        if action == "proceed":
            self.db.event(pid, "phase", "You chose to continue with this idea. The choice is recorded with the prior-work report. "
                                        "Brief ready for approval", "brief")
        elif action == "abandon":
            self.db.event(pid, "log", "Study dropped at the novelty check", "brief")
        elif respawn:
            self._spawn(self._survey, pid)
        else:
            self.revise_brief(pid, rebrief)
        return status

    # ------------------------------------------------------------ run
    def start(self, pid: str, expect: str | None = None, auto: bool = False) -> bool:
        """Hold the estimate and queue the run; True when this call queued it. Raises billing.InsufficientCredits.
        `expect`: start only from that status (Autopilot approves a brief, never a study that has moved on meanwhile).
        `auto`: the approval is Autopilot's, not a click; that is stored with the queueing, so the run writes it into the study."""
        with self.lock:                     # two start requests for one project: the second is a no-op
            p = self.db.project(pid)
            if p["status"] in ("queued", "running") or (expect and p["status"] != expect):
                return False
            self.ledger.hold(p["user_id"], pid, int(p["est_credits"] or 0))
            self.notes[pid] = p["error"] or ""      # a rerun is told why the last attempt ended
            self.user_cancelled.discard(pid)
            extra = {"novelty": {**(p["novelty"] or {}), "auto_started": _now()}} if auto else {}
            self.db.update_project(pid, status="queued", phase="repo", error=None, **extra)
            self.cancels[pid] = threading.Event()
        self.db.event(pid, "phase", "Queued", "repo")
        self._spawn(self._run, pid)
        return True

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
            self.db.update_project(pid, status="cancelled")
            self.ledger.settle(p["user_id"], pid, 0)
            if p["paper_id"]:                   # a queued revision: the paper waits for a direction again
                from . import venue
                venue.revision_failed(self.db, self.s, p["paper_id"])

    def resume_interrupted(self) -> int:
        """After a restart: re-queue runs that were in flight (the harness state is resumable)."""
        n = 0
        from . import venue
        for p in self.db.all("SELECT id, attempts, user_id, paper_id FROM projects WHERE status IN ('queued','running')"):
            if (p["attempts"] or 0) >= 3:
                self.db.update_project(p["id"], status="failed", error="The run was interrupted three times by a server restart.")
                self.ledger.settle(p["user_id"], p["id"], 0)
                if p["paper_id"]:
                    venue.revision_failed(self.db, self.s, p["paper_id"])
                continue
            self.db.update_project(p["id"], status="queued")
            self.db.event(p["id"], "log", "Server restarted; resuming the run")
            self.cancels[p["id"]] = threading.Event()
            self._spawn(self._revise if p["paper_id"] else self._run, p["id"])     # a study with a paper is being revised
            n += 1
        # review rounds that were running: the round starts again (it stores nothing until it has a decision)
        for paper in self.db.all("SELECT id FROM papers WHERE json_extract(decision, '$.pending') = 1"):
            self._spawn_review(paper["id"])
            n += 1
        for p in self.db.all("SELECT id FROM projects WHERE status='surveying'"):       # nothing was held: search again
            self._spawn(self._survey, p["id"])
        for p in self.db.all("SELECT id FROM projects WHERE status IN ('clarifying','briefing')"):
            if self._back_to_gate(p["id"], "The server restarted while the brief was being rewritten. Nothing changed: answer again."):
                continue
            self.db.update_project(p["id"], status="failed", error="Interrupted by a server restart. Start again from the home page.")
        return n

    def _emit(self, pid: str):
        def emit(kind: str, message: str, phase: str | None = None) -> None:
            station = PHASE_TO_STATION.get(phase or "", None)
            self.db.event(pid, kind, message, station)
            if kind == "phase" and station:
                self.db.update_project(pid, phase=station)
        return emit

    def _run(self, pid: str) -> None:
        cancel = self.cancels.setdefault(pid, threading.Event())
        with self.slots:
            p = self.db.project(pid)
            if p["status"] != "queued" or cancel.is_set():
                return
            user = self.db.one("SELECT * FROM users WHERE id=?", (p["user_id"],))
            started = time.time()
            theory = dict(p["theory"] or {})    # the theory check: registered predictions, rounds, what the owner chose
            pending = dict(theory.get("pending") or {})
            staged = bool(getattr(self.s, "theory_gate", True)) and not theory.get("cleared")
            resume = ((p["attempts"] or 0) > 0 or bool(theory.get("rounds"))) and bool(p["workspace"]) and Path(p["workspace"]).exists()
            self.db.update_project(pid, status="running", phase="repo", attempts=(p["attempts"] or 0) + 1)
            emit, python = self._emit(pid), default_python(self.s)
            ws = Path(p["workspace"]) if p["workspace"] else self.s.workspaces_dir / user["login"] / f"{p['slug']}-{pid[:6]}"
            gh: GitHub | None = None
            clone_url = None
            interrupted = completed = paused = False
            final: dict = {}                    # the terminal project fields, written once in `finally`
            final_event: tuple | None = None
            try:
                # --- repository
                gh = self.github_for(user)
                repo_url, full = p["repo_url"], p["repo_full_name"]
                if gh and not full:
                    repo = gh.create_repo(p["slug"], description=f"{p['title']} ({self.s.brand} study)"[:340], private=True)
                    full, repo_url = repo["full_name"], repo["html_url"]
                    self.db.event(pid, "artifact", f"Repository created: {repo_url}", "repo")
                elif not gh and not mirror.plain_url(self.s, user["login"], p["slug"], pid):
                    self.db.event(pid, "log", "No GitHub credential for this account: working in a local repository only", "repo")
                clone_url = f"https://github.com/{full}.git" if full else None
                self.db.update_project(pid, workspace=str(ws), repo_url=repo_url, repo_full_name=full)
                scaffold_workspace(ws, python=python, brand=self.s.brand, seed=p["seed"], brief=p["brief"], answers=p["answers"],
                                   questions=p["questions"], user=user, venue=p["venue"], repo_url=repo_url,
                                   approved_automatically=(p["novelty"] or {}).get("auto_started"))
                # what the platform found and what the owner chose, where the author and the readers of the repository see it
                gates.write_novelty_files(ws, p["novelty"], self.s.brand)
                gates.write_theory_files(ws, theory, self.s.brand)
                if commit_all(ws, "scaffold: project, brief, paper template and the platform's gate reports" if p["novelty"] or theory.get("rounds")
                              else "scaffold: project, brief and paper template"):
                    self._push(pid, gh, ws, clone_url)

                # --- research run
                def emit_and_push(kind: str, message: str, phase: str | None = None) -> None:
                    if (kind == "phase" and phase == "novelty" and message.startswith("novelty: done") and staged
                            and not theory.get("registered") and not theory.get("rounds")):
                        # the predictions as they stand before the main experiments: the platform's copy, which the check evaluates
                        try:
                            theory["registered"] = gates.snapshot_predictions(ws)
                            self.db.update_project(pid, theory=theory)
                        except Exception as e:
                            self.db.event(pid, "log", f"the predictions could not be read for registration: {str(e)[:200]}", "literature")
                    emit(kind, message, phase)
                    if kind == "phase" and message.split(": ")[-1].startswith("done"):
                        self._push(pid, gh, ws, clone_url)

                ctx = RunContext(project_id=pid, seed=p["seed"], brief=p["brief"], workspace=ws, python=python, brand=self.s.brand,
                                 emit=emit_and_push, cancel=cancel, timeout_s=self.s.job_timeout_s, resume=resume,
                                 transcript=self.s.data_dir / "logs" / f"{pid}.agent.jsonl", note=self.notes.pop(pid, ""),
                                 env={"RH_LIBRARY_URL": f"http://127.0.0.1:{self.s_port()}"},
                                 gate=author_gate(theory, staged))
                result = self.backend.run(ctx)
                if staged:
                    # --- the theory check: the registered predictions against the run registry, before anything is built on them
                    if cancel.is_set():
                        raise Cancelled("cancelled")
                    theory.pop("pending", None)
                    level = self.autonomy(p["user_id"])
                    report = self._theory_checkpoint(pid, ws, theory, p["brief"] or {}, ask=level != "autopilot")
                    auto = bool(report) and report["pause"] and level == "autopilot"
                    hold = bool(report) and not report["pause"] and level == "hands_on"
                    if auto:                    # Autopilot: nobody is asked; the study is finished as the result it is, and that is recorded
                        theory["rounds"][-1] = {**theory["rounds"][-1], "action": "continue", "by": "autopilot", "decided": _now()}
                        self.db.event(pid, "phase", "Autopilot: the results do not support the predictions; the study continues without "
                                                    "asking and is written up as the result it is", "experiments")
                    elif hold:                  # Hands-on: the check did not stop the study, and still waits to be confirmed
                        theory["rounds"][-1] = {**theory["rounds"][-1], "hold": "hands_on", "explanation": gates.plain_explanation(report),
                                                "explanation_by": "platform", "alternatives": [], "alternatives_by": "platform"}
                    if auto or hold:
                        gates.write_theory_files(ws, theory, self.s.brand)
                        self.db.update_project(pid, theory=theory)
                    commit_all(ws, "theory check: the platform's evaluation of the registered predictions")
                    self._push(pid, gh, ws, clone_url)
                    if report and (report["pause"] or hold) and not auto:
                        paused = True
                    else:
                        theory["cleared"] = True
                        self.db.update_project(pid, theory=theory)
                        ctx.gate, ctx.resume, ctx.note = author_gate(theory, False), True, ""
                        # the two sessions share the study's time limit (at least ten minutes are left for the second)
                        ctx.timeout_s = max(600, int(self.s.job_timeout_s - (time.time() - started)))
                        result = self.backend.run(ctx)
                elif theory.get("pending"):
                    theory.pop("pending", None)     # the owner's choice has been carried out
                    self.db.update_project(pid, theory=theory)
                if paused:
                    final = dict(status="awaiting_theory", phase="experiments", error=None)
                    final_event = ("phase", "Theory check: the measured results do not support the study's predictions. The study is "
                                            "paused: read the results, then revise it, continue, or stop it", "experiments") \
                        if theory["rounds"][-1].get("pause") else \
                        ("phase", "Hands-on: the main experiments have run and the theory check did not stop the study. It waits for "
                                  "your confirmation: read the measured results, then continue, revise, or stop", "experiments")
                    return
                completed = True                # the agent delivered a study; from here on the agent fee is owed

                # --- the platform's own verification
                self.db.update_project(pid, phase="paper")
                self.db.event(pid, "phase", "Checking the paper: build, run registry, citations", "paper")
                checks = require_pages(verify_workspace(ws, self.resolver), self.s.min_pages)
                checks["agent_summary"] = str(result.get("summary", ""))[:1000]
                checks["results"] = results_summary(ws)
                (ws / "results" / "platform_check.json").write_text(json.dumps(checks, indent=2) + "\n")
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
                if self.stopping and pid not in self.user_cancelled:
                    interrupted = True
                    final, final_event = dict(status="queued"), ("log", "Server stopping; the run continues when it is back", None)
                else:
                    final, final_event = dict(status="cancelled", error="Cancelled."), ("log", "Run cancelled", None)
            except (AgentError, GitHubError) as e:
                final, final_event = dict(status="failed", error=str(e)[:600]), ("error", str(e)[:1000], None)
            finally:
                # Settle and release first, then make the terminal status visible: the moment a person can
                # press "run again", this thread no longer holds the project's credit hold or its cancel switch.
                with self.lock:
                    if not interrupted:     # an interrupted run keeps its hold and is charged when it finishes
                        used = billing.actual("quick", (p["brief"] or {}).get("hardware", "cpu"), time.time() - started, completed)
                        charged = self.ledger.settle(p["user_id"], pid, used)
                        final["charged_credits"] = (p["charged_credits"] or 0) + charged
                    self.cancels.pop(pid, None)
                    self.user_cancelled.discard(pid)
                    if final:
                        self.db.update_project(pid, **final)
                if final_event:
                    self.db.event(pid, *final_event)

    # ------------------------------------------------------------ the theory check (rhweb/gates.py, docs/GATES.md)
    def _theory_checkpoint(self, pid: str, ws: Path, theory: dict, brief: dict, ask: bool = True) -> dict | None:
        """After the main experiments: evaluate the predictions against the registry and store the round. Before a
        failed check is put to the owner, a sample of the runs is executed again and an account is asked of the model
        (kept only if its numbers are the table's). Returns the report; None when the check itself could not run."""
        self.db.update_project(pid, phase="experiments")
        self.db.event(pid, "phase", "Theory check: evaluating the registered predictions against the logged runs", "experiments")
        # after a direction, the predictions were written with the earlier results known; a run that was only stopped and
        # started again, or interrupted, is still held to the predictions registered before its runs
        post_hoc = any(r.get("action") == "revise" for r in theory.get("rounds") or [])
        try:
            report = gates.theory_check(ws, None if post_hoc else theory.get("registered"))
        except Exception as e:                  # an unreadable registry is not a reason to stop here: the final checks will say so
            traceback.print_exc()
            self.db.event(pid, "log", f"the theory check could not be made ({type(e).__name__}: {str(e)[:200]}); the study continues", "experiments")
            return None
        report["post_hoc"] = post_hoc
        if report["pause"] and ask:             # (`ask` is False on Autopilot: nobody will read an account, so none is prepared)
            rerun = reexecute_runs(ws)
            report["reexecuted"] = {"runs": len({r.get("run_id") for r in rerun}),
                                    "ok": bool(compared(rerun)) and all(r.get("match") is True for r in rerun if not r.get("skipped")),
                                    "values": [{k: r.get(k) for k in ("run_id", "system", "task", "seed", "metric", "logged", "rerun", "match", "error")}
                                               for r in rerun if not r.get("skipped")][:12]}
            try:
                raw = self.backend.explain_theory(report, brief) if hasattr(self.backend, "explain_theory") else None
            except Exception as e:
                self.db.event(pid, "log", f"the model's account of the check was not available ({str(e)[:160]}); the platform's own is shown", "experiments")
                raw = None
            report.update(gates.validate_explanation(raw, report, gates.brief_text(brief) + " " + " ".join(
                str(x) for k in ("baselines", "tasks", "metrics") for x in (brief.get(k) or []))))
        theory["rounds"] = list(theory.get("rounds") or []) + [report]
        gates.write_theory_files(ws, theory, self.s.brand)
        self.db.update_project(pid, theory=theory)
        counts = {k: sum(x["outcome"] == k for x in report["predictions"]) for k in ("supported", "contradicted", "inconclusive")}
        self.db.event(pid, "log", f"Theory check ({report['runs_used']} logged runs): {counts['supported']} supported, "
                                  f"{counts['contradicted']} contradicted, {counts['inconclusive']} inconclusive", "experiments")
        return report

    def resolve_theory(self, pid: str, user: dict, action: str, direction="") -> str:
        """The owner's answer at a failed theory check: revise (a direction in their own words; the author carries
        it out and the check runs again), continue (finish the study as the negative or mixed result it is), or
        abort. Returns the new status. Raises gates.GateError, and billing.InsufficientCredits when the rest of the
        run cannot be held; in both cases nothing changes."""
        text = str(direction or "").strip()
        with self.lock:
            p = self.db.project(pid)
            theory = dict(p["theory"] or {})
            rounds = list(theory.get("rounds") or [])
            if p["status"] != "awaiting_theory" or not rounds:
                raise gates.GateError("This study is not waiting at the theory check.")
            if action not in ("revise", "continue", "abort"):
                raise gates.GateError("Choose to revise the study, continue, or stop it.", 400)
            ws = Path(p["workspace"]) if p["workspace"] else None
            if action == "revise":
                if sum(1 for r in rounds if r.get("action") == "revise") >= gates.THEORY_MAX_REVISIONS:
                    raise gates.GateError(f"This study has been given {gates.THEORY_MAX_REVISIONS} directions at the theory check, which is "
                                          "the most one study gets. Continue with the results as they are, or stop the study.")
                if not gates.DIRECTION_MIN <= len(text) <= gates.DIRECTION_MAX:
                    raise gates.GateError(f"Write your direction in {gates.DIRECTION_MIN} to {gates.DIRECTION_MAX} characters.", 400)
            else:
                text = ""
            if action != "abort":
                if not ws or not ws.exists():
                    raise gates.GateError("The study's workspace is not on this server: it cannot carry on here.")
                self.ledger.hold(p["user_id"], pid, int(p["est_credits"] or 0))
            rounds[-1] = {**rounds[-1], "action": action, "direction": text or None, "by": user["login"], "decided": _now()}
            theory["rounds"] = rounds
            theory.pop("pending", None)
            if action == "abort":
                self.db.update_project(pid, theory=theory, status="cancelled", error="Stopped at the theory check by its owner.")
            else:
                if action == "revise":      # (a continue is read back from the stored round: see `author_gate`)
                    theory["pending"] = {"decision": action, "direction": text, "round": len(rounds), "held": not rounds[-1].get("pause")}
                if action == "continue":
                    theory["cleared"] = True
                self.notes[pid] = ""
                self.user_cancelled.discard(pid)
                self.db.update_project(pid, theory=theory, status="queued", error=None, attempts=0)
                self.cancels[pid] = threading.Event()
        if action == "abort":
            self.db.event(pid, "log", "Study stopped at the theory check by its owner", "experiments")
            try:                                # the repository records how the study ended
                if ws and ws.exists():
                    gates.write_theory_files(ws, theory, self.s.brand)
                    if commit_all(ws, "theory check: stopped by the owner"):
                        self._push(pid, self.github_for(user), ws, f"https://github.com/{p['repo_full_name']}.git" if p["repo_full_name"] else None)
            except Exception as e:
                self.db.event(pid, "log", f"the decision could not be written to the repository: {str(e)[:200]}", "experiments")
            return "cancelled"
        self.db.event(pid, "phase", "Direction received at the theory check. The author carries it out, then the predictions are checked again"
                      if action == "revise" else "You chose to continue. The study is finished as the result it is" if rounds[-1].get("pause")
                      else "Confirmed. The study carries on", "experiments")
        self._spawn(self._run, pid)
        return "queued"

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

    def start_revision(self, pid: str, user: dict, text) -> None:
        """The owner sent a direction: store it (as the person wrote it), hold the estimate, queue the
        revision. Raises venue.VenueError (state, empty or oversized text) and billing.InsufficientCredits;
        in both cases nothing is stored and nothing starts."""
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
            self.ledger.hold(p["user_id"], pid, int(p["est_credits"] or 0))
            try:
                venue.record_direction(self.db, self.s, paper, user, text)
            except venue.VenueError:
                self.ledger.settle(p["user_id"], pid, 0)
                raise
            self.user_cancelled.discard(pid)
            self.db.update_project(pid, status="queued", phase="publish", error=None, attempts=0)
            self.cancels[pid] = threading.Event()
        self.db.event(pid, "phase", "Direction received. The revision is queued: the author will do what the direction says, "
                                    "and nothing else", "publish")
        self._spawn(self._revise, pid)

    def _revise(self, pid: str) -> None:
        """The revision run: the author backend carries out the stored direction in the study's workspace,
        the platform checks the result, the next version is stored and the final review round starts."""
        from . import venue
        from .library import PublishError
        cancel = self.cancels.setdefault(pid, threading.Event())
        new_paper = None
        with self.slots:
            p = self.db.project(pid)
            if p["status"] != "queued" or cancel.is_set():
                return
            paper = venue.get(self.db, p["paper_id"] or "")
            user = self.db.one("SELECT * FROM users WHERE id=?", (p["user_id"],))
            started = time.time()
            resume = (p["attempts"] or 0) > 0
            self.db.update_project(pid, status="running", phase="publish", attempts=(p["attempts"] or 0) + 1)
            emit, python = self._emit(pid), default_python(self.s)
            ws = Path(p["workspace"] or "/nonexistent")
            gh: GitHub | None = None
            clone_url = f"https://github.com/{p['repo_full_name']}.git" if p["repo_full_name"] else None
            interrupted = completed = False
            final: dict = {}
            final_event: tuple | None = None
            try:
                if not paper:
                    raise venue.VenueError("This study has not been submitted.")
                gh = self.github_for(user)

                def emit_and_push(kind: str, message: str, phase: str | None = None) -> None:
                    emit(kind, message, phase)
                    if kind == "phase" and message.split(": ")[-1].startswith("done"):
                        self._push(pid, gh, ws, clone_url)

                self.db.event(pid, "phase", "Revising: the author is carrying out your direction", "publish")
                try:
                    new_paper, checks, _ = venue.execute_revision(
                        self.db, self.s, self.backend, paper, ws, python=python, emit=emit_and_push, cancel=cancel,
                        timeout_s=self.s.job_timeout_s, resolver=self.resolver, resume=resume, project=p,
                        transcript=self.s.data_dir / "logs" / f"{pid}.agent.jsonl",
                        env={"RH_LIBRARY_URL": f"http://127.0.0.1:{self.s_port()}"})
                except venue.RevisionFailed as e:
                    completed = True            # the agent delivered a revision; it did not pass
                    self._push(pid, gh, ws, clone_url)
                    final = dict(status="failed", phase="publish", checks=e.checks,
                                 error="The revision did not pass the platform's checks: " + "; ".join(e.reasons[:4])
                                       + ". Send another direction, or withdraw the paper.")
                    final_event = ("error", "The revision did not pass the checks: " + "; ".join(e.reasons[:6]), "publish")
                else:
                    completed = True
                    self._push(pid, gh, ws, clone_url)
                    final = dict(status="done", phase="publish", checks=checks, error=None)
                    final_event = ("phase", f"Revision stored as version {new_paper['version']}. Review round "
                                            f"{new_paper['round']} starts", "publish")
            except Cancelled:
                if self.stopping and pid not in self.user_cancelled:
                    interrupted = True
                    final, final_event = dict(status="queued"), ("log", "Server stopping; the revision continues when it is back", None)
                else:
                    final, final_event = dict(status="cancelled", error="The revision was stopped. Send a direction again, or withdraw the paper."), \
                                         ("log", "Revision stopped", None)
            except (AgentError, GitHubError, venue.VenueError, PublishError) as e:
                final = dict(status="failed", error=f"The revision did not finish: {str(e)[:500]} Send another direction, or withdraw the paper.")
                final_event = ("error", str(e)[:1000], None)
            finally:
                with self.lock:
                    if not interrupted:
                        used = billing.actual("quick", (p["brief"] or {}).get("hardware", "cpu"), time.time() - started, completed)
                        charged = self.ledger.settle(p["user_id"], pid, used)
                        final["charged_credits"] = (p["charged_credits"] or 0) + charged
                        if new_paper is None and paper:     # no new version: the paper waits for a direction again
                            venue.revision_failed(self.db, self.s, paper["id"])
                    self.cancels.pop(pid, None)
                    self.user_cancelled.discard(pid)
                    if final:                   # (after an error nobody expected, `_guard` marks the study failed)
                        self.db.update_project(pid, **final)
                if final_event:
                    self.db.event(pid, *final_event)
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


def author_gate(theory: dict, staged: bool) -> dict:
    """What the author agent is told about the theory check for the session being started, from what is stored (so a
    session that is resumed or run again is told the same): a direction still to be carried out; that the run stops
    after the main experiments; or how the last check ended: it held, or it failed and the study was continued (by
    the owner, or automatically on Autopilot)."""
    pending = dict(theory.get("pending") or {})
    gate = {k: pending[k] for k in ("decision", "direction", "round", "held") if pending.get(k)}
    if staged:
        return {**gate, "until": "experiments"}
    rounds = theory.get("rounds") or []
    last = rounds[-1] if rounds else {}
    if theory.get("cleared") and last.get("pause") and last.get("action") == "continue":
        return {"decision": "continue", "auto": last.get("by") == "autopilot"}
    return {"cleared": True} if theory.get("cleared") else gate


def prestudy_dir(settings, pid: str) -> Path:
    """Where a study's brief and prior-work report are kept as files before it has a workspace (for the assistant)."""
    return Path(settings.data_dir) / "prestudy" / pid


def _now() -> str:
    from .db import now
    return now()
