"""Aggregation and significance. Kept simple and explicit so the paper can state exactly what
was done: mean +/- std over seeds, 95% bootstrap CI of the mean, Welch t-test against a reference
system, and paired-by-seed comparison when seeds align.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _sps():
    from scipy import stats  # imported on first use: scipy.stats alone takes seconds to load
    return stats


def bootstrap_ci(x: np.ndarray, n_boot: int = 10000, alpha: float = 0.05, rng_seed: int = 0):
    x = np.asarray(x, dtype=float)
    if len(x) < 2:
        return (float(x.mean()), float(x.mean())) if len(x) else (np.nan, np.nan)
    rng = np.random.default_rng(rng_seed)
    idx = rng.integers(0, len(x), size=(n_boot, len(x)))
    means = x[idx].mean(axis=1)
    return float(np.quantile(means, alpha / 2)), float(np.quantile(means, 1 - alpha / 2))


def aggregate(long: pd.DataFrame) -> pd.DataFrame:
    """long -> one row per (group, task, kind, name, metric) with n, mean, std, ci_lo, ci_hi."""
    if long.empty:
        return long
    recs = []
    keys = ["group", "task", "kind", "name", "metric"]
    for k, g in long.groupby(keys, sort=False):
        v = g["value"].to_numpy(dtype=float)
        lo, hi = bootstrap_ci(v)
        recs.append(dict(zip(keys, k)) | {
            "n": len(v), "mean": float(v.mean()), "std": float(v.std(ddof=1)) if len(v) > 1 else 0.0,
            "ci_lo": lo, "ci_hi": hi, "min": float(v.min()), "max": float(v.max()),
            "seeds": sorted(g["seed"].tolist())})
    return pd.DataFrame(recs)


def compare(long: pd.DataFrame, ref_name: str, group: str, metric: str, task: str | None = None) -> pd.DataFrame:
    """Compare every system in `group` against `ref_name` on `metric`.

    Returns per (task, name): delta of means, Welch p-value, paired p-value if seeds match,
    Cohen's d.
    """
    sub = long[(long["group"] == group) & (long["metric"] == metric)]
    if task:
        sub = sub[sub["task"] == task]
    recs = []
    for t, gt in sub.groupby("task"):
        ref = gt[gt["name"] == ref_name]
        if ref.empty:
            continue
        for name, gn in gt.groupby("name"):
            if name == ref_name:
                continue
            a = ref.sort_values("seed")
            b = gn.sort_values("seed")
            av, bv = a["value"].to_numpy(float), b["value"].to_numpy(float)
            rec = {"task": t, "ref": ref_name, "name": name, "metric": metric,
                   "ref_mean": av.mean(), "mean": bv.mean(), "delta": av.mean() - bv.mean(),
                   "n_ref": len(av), "n": len(bv), "welch_p": np.nan, "paired_p": np.nan, "cohen_d": np.nan}
            if len(av) > 1 and len(bv) > 1:
                rec["welch_p"] = float(_sps().ttest_ind(av, bv, equal_var=False).pvalue)
                pooled = np.sqrt((av.var(ddof=1) + bv.var(ddof=1)) / 2)
                rec["cohen_d"] = float((av.mean() - bv.mean()) / pooled) if pooled > 0 else np.nan
                if list(a["seed"]) == list(b["seed"]):
                    rec["paired_p"] = float(_sps().ttest_rel(av, bv).pvalue)
            recs.append(rec)
    return pd.DataFrame(recs)
