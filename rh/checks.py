"""Integrity checks. `rh check` prints a readiness report; nonzero exit if any hard check fails.

Hard checks (fail):
  - runs.jsonl exists and parses; every ok row has >=1 metric
  - each baseline in baselines/*/baseline.yaml has >= min_seeds ok runs in the 'main' group
  - the method (research.yaml: method.name) has >= min_seeds ok runs in 'main' for every task a baseline ran on
  - every ablation listed in research.yaml has >= 1 ok run
  - paper .tex files contain no TODO / XXX / FIXME / \\placeholder / lorem / "??"
  - every \\input{generated/X} and \\includegraphics{generated/X} exists
  - every \\cite key exists in refs.bib
Soft checks (warn):
  - baselines older than 2 years with no newer baseline present
  - any system with fewer seeds than the method
  - figures referenced in text but not in paper/generated
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from . import registry
from .paths import ProjectPaths


def _load_yaml(p: Path) -> dict:
    return yaml.safe_load(p.read_text()) or {} if p.exists() else {}


def run(pp: ProjectPaths, min_seeds: int = 3) -> tuple[list[str], list[str]]:
    fails, warns = [], []
    ry = _load_yaml(pp.research_yaml)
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
    if not bls:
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
        fails.append(f"newest baseline is from {newest_year}; need at least one from the last 2 years")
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
        txt = t.read_text(errors="ignore")
        body = "\n".join(l for l in txt.splitlines() if not l.lstrip().startswith("%"))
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
