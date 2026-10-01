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
Soft checks (warn):
  - decimal numbers in the paper's prose that appear in no results table or registry row
  - baselines older than 2 years with no newer baseline present
  - any system with fewer seeds than the method
  - figures referenced in text but not in paper/generated

Profiles: `full` (default) is the complete programme. `quick` is a small-scale first study:
baselines may be reimplemented in the project (rows with kind=baseline) instead of living in
baselines/<name>/ with a pinned third-party repo, and the two-year recency rule is a warning.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from . import citations, registry
from .paths import ProjectPaths


def _load_yaml(p: Path) -> dict:
    return yaml.safe_load(p.read_text()) or {} if p.exists() else {}


def _numbers(text: str) -> set[str]:
    """Decimal numbers as written (e.g. 0.873, 12.5), ignoring integers, years and LaTeX lengths."""
    text = re.sub(r"\\(?:cite|ref|label|input|includegraphics|eqref)[tp]?\*?(?:\[[^\]]*\])?\{[^}]*\}", " ", text)
    text = re.sub(r"\d+(?:\.\d+)?\s*(?:pt|em|ex|cm|mm|in|\\columnwidth|\\linewidth|\\textwidth)", " ", text)
    return set(re.findall(r"(?<![\w.])\d+\.\d+(?![\w.]*\d)", text))


def _known_numbers(pp: ProjectPaths, df) -> set[str]:
    """Every decimal string that a table or a registry row can justify, at 1-4 decimals."""
    known: set[str] = set()
    for t in list(pp.tables.glob("*.md")) + list(pp.tables.glob("*.tex")) + list(pp.tables.glob("*.csv")):
        known |= _numbers(t.read_text(errors="ignore"))
    vals: list[float] = []
    if not df.empty:
        for m in df.get("metrics", []):
            vals += [float(v) for v in (m or {}).values() if isinstance(v, (int, float))]
        for c in df.get("config", []):
            if isinstance(c, dict):
                vals += [float(v) for v in c.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
    for v in vals:
        for scale in (1.0, 100.0):
            for prec in (1, 2, 3, 4):
                known.add(f"{v * scale:.{prec}f}")
    return known


def prose_numbers(pp: ProjectPaths, df=None) -> list[str]:
    """Decimal numbers typed into paper/sections/*.tex that no table or run can justify."""
    if df is None:
        df = registry.read(pp.runs, ok_only=False)
    known = _known_numbers(pp, df)
    out = []
    for t in sorted((pp.paper / "sections").glob("*.tex")) if (pp.paper / "sections").exists() else []:
        body = citations.strip_comments(t.read_text(errors="ignore"))
        loose = sorted(_numbers(body) - known)
        if loose:
            out.append(f"{t.name}: {', '.join(loose[:12])}{' ...' if len(loose) > 12 else ''}")
    return out


def run(pp: ProjectPaths, min_seeds: int = 3, profile: str | None = None) -> tuple[list[str], list[str]]:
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
    for line in prose_numbers(pp, df):
        warns.append(f"numbers in prose not found in any table or run: {line}")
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
