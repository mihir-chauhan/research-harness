"""Integrity checks. `rh check` prints a readiness report; nonzero exit if any hard check fails.

Hard checks (fail):
  - runs.jsonl exists and parses; every ok row has >=1 metric
  - each baseline in baselines/*/baseline.yaml has >= min_seeds ok runs in the 'main' group
  - the method (research.yaml: method.name) has >= min_seeds ok runs in 'main' for every task a baseline ran on
  - every ablation listed in research.yaml has >= 1 ok run
  - paper .tex files contain no TODO / XXX / FIXME / \\placeholder / lorem / "??"
  - every \\input{generated/X} and \\includegraphics{generated/X} exists
  - every \\cite key exists in refs.bib
  - every cited reference is verified as a real paper (paper/citations.json from `rh lit verify`)
  - every number the paper reports is traced to a logged run, a statistic recomputed from the
    registry, a run setting or a declared constant (`rh numbers`; rh/numbers.py)
  - no result row in a group the paper uses was logged by hand (`rh log`): it must come from `rh run`
  - every `rh run` row is consistent with its log and metrics file (hashes; registry.verify_row)
Soft checks (warn):
  - baselines older than 2 years with no newer baseline present
  - any system with fewer seeds than the method
  - figures referenced in text but not in paper/generated

Profiles: `full` (default) is the complete programme. `quick` is a small-scale first study:
baselines may be reimplemented in the project (rows with kind=baseline) instead of living in
baselines/<name>/ with a pinned third-party repo, and the two-year recency rule is a warning.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import yaml

from . import citations, numbers, registry
from .paths import ProjectPaths


def _load_yaml(p: Path) -> dict:
    return yaml.safe_load(p.read_text()) or {} if p.exists() else {}


def prose_numbers(pp: ProjectPaths, df=None) -> list[str]:
    """Numbers in the paper that cannot be traced (`rh numbers`), as `<file>: a, b, c` per file.
    `df` is accepted for older callers and not used: the tracer reads the registry itself."""
    return numbers.untraced_by_file(numbers.trace(pp))


def run_records(pp: ProjectPaths, used_groups: set[str]) -> tuple[list[dict], list[dict]]:
    """(hand-logged rows, rows whose record does not check out).

    Hand-logged: ok rows without a command (`rh log`) in a group the paper uses. Problems: what
    `registry.verify_row` reports for any `rh run` row (schema 2), and for legacy rows of the used groups."""
    hand, problems = [], []
    rows = registry.read_rows(pp.runs)
    for row, found in registry.verify_rows(pp.root, rows):
        ident = {"run_id": row.get("run_id"), "group": row.get("group"), "system": row.get("name"), "task": row.get("task"),
                 "seed": row.get("seed")}
        in_paper = row.get("status") == "ok" and str(row.get("group")) in used_groups
        if registry.is_hand_logged(row):
            if in_paper:
                hand.append(ident)
        elif found and (registry.schema_of(row) >= registry.SCHEMA or in_paper):
            problems.append({**ident, "problems": found})
    return hand, problems


WAIVED_ENV = "RH_WAIVED_RUNS"


def waived_runs(waived=None) -> set[str]:
    """Run ids whose record check the platform's owner waived for this study. Given explicitly by the
    platform (which reads them from a file the author agent cannot touch); `rh check` on the command
    line takes them from RH_WAIVED_RUNS, which the platform sets for the author, so that the author sees
    the result the platform will see. Setting the variable by hand changes nothing the platform decides."""
    if waived is not None:
        return {str(x) for x in waived}
    return {x for x in re.split(r"[,\s]+", os.environ.get(WAIVED_ENV, "")) if x}


def split_waived(problems: list[dict], waived: set[str]) -> tuple[list[dict], list[dict]]:
    """(records that still fail, records whose check is waived). A waiver names run ids, nothing wider."""
    def named(p: dict) -> bool:             # a run id that is not a string (a forged row) names nothing and is never waived
        return isinstance(p.get("run_id"), str) and p["run_id"] in waived
    return [p for p in problems if not named(p)], [p for p in problems if named(p)]


def integrity(pp: ProjectPaths, tr: dict | None = None, waived=None, warns: list[str] | None = None) -> list[str]:
    """The hard fails of the number gate, one line each. Run records named in `waived` (see `waived_runs`)
    are reported in `warns` instead."""
    tr = tr or numbers.trace(pp)
    fails = []
    if tr["untraced"]:
        fails.append(f"untraced numbers in the paper ({len(tr['untraced'])}; no logged run, statistic, run setting or declared "
                     f"constant has the value): " + "; ".join(numbers.untraced_by_file(tr))
                     + ". See `rh numbers`; report results with \\rhval{<key>}, declare setup facts with `rh const add`")
    hand, problems = run_records(pp, numbers.groups_used(pp, tr))
    if hand:
        groups = sorted({h["group"] for h in hand})
        fails.append(f"hand-logged results ({len(hand)} rows in {', '.join(repr(g) for g in groups)} have no command behind them: "
                     f"`rh log` instead of `rh run`): run ids {[h['run_id'] for h in hand][:8]}")
    problems, let_through = split_waived(problems, waived_runs(waived))
    if warns is not None:
        warns += [f"run record {p['run_id']} ({p['system']}, {p['task']}, seed {p['seed']}) does not check out, and the platform's "
                  f"owner waived the check for it: " + "; ".join(p["problems"]) for p in let_through]
    for p in problems[:8]:
        fails.append(f"run record {p['run_id']} ({p['system']}, {p['task']}, seed {p['seed']}): " + "; ".join(p["problems"]))
    if len(problems) > 8:
        fails.append(f"run record problems in {len(problems) - 8} more rows")
    return fails


def run(pp: ProjectPaths, min_seeds: int = 3, profile: str | None = None, waived=None) -> tuple[list[str], list[str]]:
    fails, warns = [], []
    ry = _load_yaml(pp.research_yaml)
    profile = profile or ry.get("profile") or "full"
    method_name = (ry.get("method") or {}).get("name", "Ours")
    df = registry.read(pp.runs, ok_only=False)
    if df.empty:
        fails.append("results/runs.jsonl has no rows")
        ok = df
    else:
        ok = df[df.status == "ok"]
        bad = ok[ok.metrics.map(lambda m: not m)]
        if len(bad):
            fails.append(f"{len(bad)} ok runs have empty metrics: {bad.run_id.tolist()[:5]}")
        failed = df[df.status == "failed"]
        if len(failed):
            warns.append(f"{len(failed)} failed runs in registry (fine, but check they were rerun)")

    def n_seeds(name, group="main", task=None):
        if ok.empty:
            return 0
        s = ok[(ok.name == name) & (ok.group == group)]
        if task:
            s = s[s.task == task]
        return s.seed.nunique()

    # baselines
    bls = sorted(pp.baselines.glob("*/baseline.yaml"))
    if not bls and profile == "quick":
        # quick study: baselines are reimplemented in the project and logged with kind=baseline
        names = sorted(set(ok[(ok.kind == "baseline") & (ok.group == "main")].name)) if not ok.empty else []
        if not names:
            fails.append("no baseline runs (kind=baseline) in group 'main'")
        for nm in names:
            if n_seeds(nm, "main") < min_seeds:
                fails.append(f"baseline {nm!r}: {n_seeds(nm, 'main')} seeds < {min_seeds}")
        if not ok.empty and ok[(ok.kind == "method") & (ok.group == "main")].empty:
            fails.append("no method runs (kind=method) in group 'main'")
    elif not bls:
        fails.append("no baselines/*/baseline.yaml found")
    tasks = sorted(set(ok.task)) if not ok.empty else []
    newest_year = 0
    for b in bls:
        by = _load_yaml(b)
        nm = by.get("name", b.parent.name)
        yr = int(by.get("year", 0) or 0)
        newest_year = max(newest_year, yr)
        for t in tasks:
            n = n_seeds(nm, "main", t)
            if 0 < n < min_seeds:
                warns.append(f"baseline {nm} on {t}: only {n} seeds (< {min_seeds})")
        if n_seeds(nm, "main") == 0:
            fails.append(f"baseline {nm} has no ok runs in group 'main'")
        for k in ("repo", "commit", "paper", "year"):
            if not by.get(k):
                warns.append(f"baseline {nm}: baseline.yaml missing '{k}'")
    import datetime as _dt
    if bls and newest_year and newest_year < _dt.date.today().year - 2:
        (warns if profile == "quick" else fails).append(
            f"newest baseline is from {newest_year}; need at least one from the last 2 years")
    # method
    for t in tasks:
        n = n_seeds(method_name, "main", t)
        if n == 0:
            fails.append(f"method {method_name!r} has no ok runs on task {t} in group 'main'")
        elif n < min_seeds:
            fails.append(f"method {method_name!r} on {t}: {n} seeds < {min_seeds}")
    # ablations
    for ab in (ry.get("ablations") or []):
        nm = ab["name"] if isinstance(ab, dict) else str(ab)
        if ok.empty or ok[(ok.kind == "ablation") & (ok.name == nm)].empty:
            fails.append(f"ablation {nm!r} listed in research.yaml has no ok runs")
    # paper
    texs = list(pp.paper.rglob("*.tex")) if pp.paper.exists() else []
    if not texs:
        warns.append("paper/ has no .tex files yet")
    bib = pp.paper / "refs.bib"
    keys = set(re.findall(r"@\w+\{([^,\s]+),", bib.read_text())) if bib.exists() else set()
    for t in texs:
        if "generated" in t.parts:
            continue
        body = citations.strip_comments(t.read_text(errors="ignore"))
        for pat in (r"\bTODO\b", r"\bXXX\b", r"\bFIXME\b", r"\\placeholder", r"lorem ipsum", r"\?\?"):
            if re.search(pat, body, re.IGNORECASE):
                fails.append(f"{t.relative_to(pp.root)}: contains {pat}")
        for m in re.finditer(r"\\(?:input|include|includegraphics)(?:\[[^\]]*\])?\{([^}]+)\}", body):
            ref = m.group(1)
            cands = [pp.paper / ref, pp.paper / (ref + ".tex"), pp.paper / (ref + ".pdf"),
                     pp.paper / "generated" / ref, pp.paper / "generated" / (ref + ".pdf"),
                     pp.paper / "generated" / (ref + ".png")]
            if not any(c.exists() for c in cands):
                fails.append(f"{t.relative_to(pp.root)}: missing file {ref}")
        for m in re.finditer(r"\\cite[tp]?\*?(?:\[[^\]]*\])?\{([^}]+)\}", body):
            for k in m.group(1).split(","):
                k = k.strip()
                if k and k not in keys:
                    fails.append(f"{t.relative_to(pp.root)}: \\cite{{{k}}} not in refs.bib")
    # citations: every cited reference must be verified as a real publication
    cited = citations.cited_keys(pp.paper) if pp.paper.exists() else set()
    if cited:
        current, why = citations.report_is_current(pp.paper, citations.load_report(pp.paper))
        if not current:
            fails.append(f"citations not verified: {why}")
    elif texs and profile == "quick":
        fails.append("the paper cites nothing; related work must cite verified references")
    fails += integrity(pp, waived=waived, warns=warns)
    from . import climb, swarm
    fails += climb.check_problems(pp)
    fails += swarm.check_problems(pp)
    try:
        from . import verdict as _v
        res = _v.compute(pp)
        if res["tier"] < res["target_tier"]:
            warns.append(f"verdict tier {res['tier']} < target {res['target_tier']}: " + "; ".join(res["reasons"][-2:]))
    except Exception as e:  # verdict is advisory here
        warns.append(f"verdict could not be computed: {e}")
    return fails, warns


def render(fails: list[str], warns: list[str]) -> str:
    out = []
    out.append(f"HARD FAILS ({len(fails)}):" if fails else "HARD FAILS: none")
    out += [f"  x {f}" for f in fails]
    out.append(f"WARNINGS ({len(warns)}):" if warns else "WARNINGS: none")
    out += [f"  ! {w}" for w in warns]
    out.append("READY" if not fails else "NOT READY")
    return "\n".join(out)
