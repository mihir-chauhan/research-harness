"""Ambition ladder. Computes how strong the current result is, from the registry alone, so the
orchestrator can decide whether to keep iterating. Tiers:

  0  not best      ours is not the best system on the primary metric of the primary task
  1  marginal      best mean somewhere, but not significant (p >= alpha) or loses on some task
  2  solid         significantly better than the best baseline on every task (p < alpha)
  3  strong        tier 2 + relative gain >= min_relative_gain on every task + Cohen d >= 0.8
                   + every listed ablation hurts significantly (the mechanism is real)
  4  groundbreaking tier 3 + (relative gain >= groundbreaking_gain on the primary task
                   OR a qualitative claim accepted in reviews/breakthrough_review.md)

Thresholds and the target live in research.yaml under `ambition`. Direction of each metric comes
from research.yaml `metrics`. Nothing here is tunable at check time on purpose: the target is set
before results exist.
"""
from __future__ import annotations
import re
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from . import registry
from .paths import ProjectPaths

TIER_NAMES = {0: "not best", 1: "marginal", 2: "solid", 3: "strong", 4: "groundbreaking"}
DEFAULTS = {"target_tier": 4, "alpha": 0.05, "min_relative_gain": 0.10, "groundbreaking_gain": 0.30,
            "min_effect_size": 0.8, "max_iterations": 12, "patience": 3, "gpu_hour_budget": 96.0}


def load_manifest(pp: ProjectPaths) -> dict:
    return yaml.safe_load(pp.research_yaml.read_text()) or {}


def ambition(ry: dict) -> dict:
    a = {**DEFAULTS, **(ry.get("ambition") or {})}
    metrics = ry.get("metrics") or {}
    if not a.get("primary_metric"):
        a["primary_metric"] = next(iter(metrics), None)
    if not a.get("primary_task"):
        a["primary_task"] = (ry.get("tasks") or [None])[0]
    spec = metrics.get(a["primary_metric"]) or {}
    a["higher"] = bool(spec.get("higher_is_better", True)) if isinstance(spec, dict) else True
    return a


def _pvalue(a: np.ndarray, b: np.ndarray, sa: list, sb: list) -> float:
    if len(a) < 2 or len(b) < 2:
        return float("nan")
    if sorted(sa) == sorted(sb):
        from scipy import stats as sps
        return float(sps.ttest_rel(a, b).pvalue)
    from scipy import stats as sps
    return float(sps.ttest_ind(a, b, equal_var=False).pvalue)


def _cohen(a, b):
    if len(a) < 2 or len(b) < 2:
        return float("nan")
    pooled = np.sqrt((a.var(ddof=1) + b.var(ddof=1)) / 2)
    return float((a.mean() - b.mean()) / pooled) if pooled > 0 else float("inf")


def per_task(long: pd.DataFrame, ours: str, metric: str, higher: bool) -> pd.DataFrame:
    """For each task in group main: ours vs the best baseline on `metric`."""
    sub = long[(long.group == "main") & (long.metric == metric)]
    recs = []
    for task, g in sub.groupby("task"):
        o = g[(g.name == ours)]
        bl = g[(g.kind == "baseline")]
        if o.empty or bl.empty:
            recs.append({"task": task, "ours_mean": o.value.mean() if not o.empty else np.nan, "n_ours": o.seed.nunique(),
                         "best_baseline": None, "bl_mean": np.nan, "rel_gain": np.nan, "p": np.nan, "d": np.nan, "best": False})
            continue
        means = bl.groupby("name").value.mean()
        best_name = means.idxmax() if higher else means.idxmin()
        b = bl[bl.name == best_name]
        ov, bv = o.value.to_numpy(float), b.value.to_numpy(float)
        sign = 1 if higher else -1
        rel = sign * (ov.mean() - bv.mean()) / abs(bv.mean()) if bv.mean() != 0 else np.nan
        recs.append({"task": task, "ours_mean": ov.mean(), "n_ours": o.seed.nunique(), "best_baseline": best_name,
                     "bl_mean": bv.mean(), "rel_gain": rel, "p": _pvalue(ov, bv, o.seed.tolist(), b.seed.tolist()),
                     "d": sign * _cohen(ov, bv), "best": sign * (ov.mean() - bv.mean()) > 0})
    return pd.DataFrame(recs)


def ablation_check(long: pd.DataFrame, ry: dict, ours: str, metric: str, higher: bool, alpha: float) -> list[dict]:
    out = []
    for ab in ry.get("ablations") or []:
        nm = ab["name"] if isinstance(ab, dict) else str(ab)
        grp = ab.get("group", "abl_components") if isinstance(ab, dict) else "abl_components"
        g = long[(long.group == grp) & (long.metric == metric)]
        o, v = g[g.name == ours], g[g.name == nm]
        if o.empty or v.empty:
            out.append({"name": nm, "group": grp, "delta": np.nan, "p": np.nan, "hurts": False, "missing": True})
            continue
        ov, vv = o.value.to_numpy(float), v.value.to_numpy(float)
        sign = 1 if higher else -1
        p = _pvalue(ov, vv, o.seed.tolist(), v.seed.tolist())
        out.append({"name": nm, "group": grp, "delta": sign * (vv.mean() - ov.mean()), "p": p,
                    "hurts": (sign * (ov.mean() - vv.mean()) > 0) and (p < alpha), "missing": False})
    return out


def breakthrough_accepted(pp: ProjectPaths) -> tuple[bool, str]:
    f = pp.reviews / "breakthrough_review.md"
    if not f.exists():
        return False, "no reviews/breakthrough_review.md"
    txt = f.read_text()
    m = re.search(r"^verdict:\s*(accepted|rejected)", txt, re.I | re.M)
    if not m:
        return False, "breakthrough_review.md has no 'verdict: accepted|rejected' line"
    return m.group(1).lower() == "accepted", f"reviewer verdict: {m.group(1).lower()}"


def compute(pp: ProjectPaths) -> dict:
    ry = load_manifest(pp)
    a = ambition(ry)
    ours = (ry.get("method") or {}).get("name", "Ours")
    seeds = ry.get("seeds") or [0, 1, 2]
    long = registry.long_metrics(registry.read(pp.runs))
    res = {"ours": ours, "metric": a["primary_metric"], "primary_task": a["primary_task"], "target_tier": a["target_tier"],
           "tier": 0, "reasons": [], "next_tier_needs": [], "tasks": [], "ablations": [], "ambition": a}
    if long.empty or a["primary_metric"] is None:
        res["reasons"].append("no runs or no primary metric")
        return res
    pt = per_task(long, ours, a["primary_metric"], a["higher"])
    res["tasks"] = pt.to_dict("records")
    abl = ablation_check(long, ry, ours, a["primary_metric"], a["higher"], a["alpha"])
    res["ablations"] = abl
    if pt.empty:
        res["reasons"].append("no main-group rows")
        return res
    prim = pt[pt.task == a["primary_task"]] if a["primary_task"] in set(pt.task) else pt.iloc[:1]
    prim = prim.iloc[0]
    # ---- tier 0/1
    if not prim["best"]:
        res["reasons"].append(f"not best on {prim['task']}: ours {prim['ours_mean']:.4g} vs {prim['best_baseline']} {prim['bl_mean']:.4g}")
        res["next_tier_needs"].append("beat the best baseline on the primary task")
        return res
    res["tier"] = 1
    under_seeded = pt[pt.n_ours < len(seeds)]
    all_best = bool(pt["best"].all())
    all_sig = bool((pt["p"] < a["alpha"]).all()) and not pt["p"].isna().any()
    if not all_best:
        res["reasons"].append("loses on: " + ", ".join(pt[~pt.best].task))
        res["next_tier_needs"].append("win on every task (or drop/justify the task in PROTOCOL.md)")
    if not all_sig:
        res["reasons"].append("not significant on: " + ", ".join(pt[~(pt.p < a["alpha"])].task))
        res["next_tier_needs"].append(f"p < {a['alpha']} on every task (more seeds or a larger effect)")
    if len(under_seeded):
        res["reasons"].append("fewer seeds than planned on: " + ", ".join(under_seeded.task))
        res["next_tier_needs"].append(f"run all {len(seeds)} seeds")
    if not (all_best and all_sig and not len(under_seeded)):
        return res
    res["tier"] = 2
    # ---- tier 3
    gain_ok = bool((pt.rel_gain >= a["min_relative_gain"]).all())
    effect_ok = bool((pt.d >= a["min_effect_size"]).all())
    abl_ok = bool(abl) and all(x["hurts"] for x in abl)
    if not gain_ok:
        weak = pt[pt.rel_gain < a["min_relative_gain"]]
        res["reasons"].append("relative gain below " + f"{a['min_relative_gain']:.0%} on: " +
                              ", ".join(f"{r.task} ({r.rel_gain:+.1%})" for r in weak.itertuples()))
        res["next_tier_needs"].append(f"relative gain >= {a['min_relative_gain']:.0%} over the best baseline on every task")
    if not effect_ok:
        res["next_tier_needs"].append(f"Cohen d >= {a['min_effect_size']} on every task")
    if not abl_ok:
        bad = [x["name"] for x in abl if not x["hurts"]] or ["(no ablations listed)"]
        res["reasons"].append("ablations that do not significantly hurt: " + ", ".join(bad))
        res["next_tier_needs"].append("every claimed component must matter (or drop it from the method)")
    if not (gain_ok and effect_ok and abl_ok):
        return res
    res["tier"] = 3
    # ---- tier 4
    quant = bool(prim["rel_gain"] >= a["groundbreaking_gain"])
    qual, why = breakthrough_accepted(pp)
    if quant or qual:
        res["tier"] = 4
        res["reasons"].append("groundbreaking via " + ("quantitative gain" if quant else why))
    else:
        res["reasons"].append(f"primary-task gain {prim['rel_gain']:+.1%} < {a['groundbreaking_gain']:.0%}; {why}")
        res["next_tier_needs"].append(
            f"either relative gain >= {a['groundbreaking_gain']:.0%} on {prim['task']}, or a qualitative breakthrough "
            "(new capability / new regime / order-of-magnitude cost) with evidence group + accepted breakthrough_review.md")
    return res


def render(res: dict) -> str:
    t = res["tier"]
    lines = [f"# Verdict: tier {t} ({TIER_NAMES[t]}) — target tier {res['target_tier']} ({TIER_NAMES[res['target_tier']]})", ""]
    lines.append(f"Method: {res['ours']} | primary metric: {res['metric']} | primary task: {res['primary_task']}")
    lines.append("")
    if res["tasks"]:
        lines.append("| Task | Ours | Best baseline | Their mean | Rel. gain | p | Cohen d | n |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for r in res["tasks"]:
            lines.append(f"| {r['task']} | {r['ours_mean']:.4g} | {r['best_baseline']} | {r['bl_mean']:.4g} | "
                         f"{r['rel_gain']:+.1%} | {r['p']:.3g} | {r['d']:.2f} | {r['n_ours']} |"
                         if r["best_baseline"] else f"| {r['task']} | {r['ours_mean']:.4g} | — | — | — | — | — | {r['n_ours']} |")
        lines.append("")
    if res["ablations"]:
        lines.append("| Ablation | Delta vs full | p | Matters? |")
        lines.append("|---|---|---|---|")
        for x in res["ablations"]:
            delta = "missing" if x["missing"] else f"{x['delta']:+.4g}"
            pv = "" if x["missing"] else f"{x['p']:.3g}"
            lines.append(f"| {x['name']} | {delta} | {pv} | {'yes' if x['hurts'] else 'NO'} |")
        lines.append("")
    lines.append("## Why this tier")
    lines += [f"- {r}" for r in res["reasons"]] or ["- all criteria met"]
    if res["next_tier_needs"] and t < res["target_tier"]:
        lines.append("")
        lines.append("## To reach the next tier")
        lines += [f"- {r}" for r in res["next_tier_needs"]]
    lines.append("")
    lines.append("TARGET REACHED" if t >= res["target_tier"] else "TARGET NOT REACHED")
    return "\n".join(lines)


def write(pp: ProjectPaths, res: dict) -> Path:
    out = pp.results / "VERDICT.md"
    out.write_text(render(res) + "\n")
    return out
