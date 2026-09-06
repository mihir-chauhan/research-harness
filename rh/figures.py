"""Paper figures with matplotlib. Colors follow the harness palette (fixed categorical order,
never cycled; "ours" always slot 1). Output is PDF (for LaTeX) + PNG (for the thesis/markdown).

Figure kinds:
  bars     grouped bars with std error bars per task, one bar per system
  ablation horizontal bars: full method on top, each ablation below, with delta annotations
  curves   learning/training curves from CSV files (columns: step, value[, seed])
  sweep    line of metric vs. a hyperparameter with CI band
"""
from __future__ import annotations

import glob as _glob
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from .stats import aggregate, bootstrap_ci

# Light-mode categorical palette in fixed order (validated adjacent-pair CVD-safe).
PALETTE = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#4a3aa7", "#e34948"]
HATCHES = ["", "///", "\\\\\\", "...", "xx", "++", "oo", "--"]  # texture for grayscale print
TEXT = "#0b0b0b"
TEXT2 = "#52514e"
GRID = "#e6e5e1"

plt.rcParams.update({
    "font.size": 8, "axes.titlesize": 9, "axes.labelsize": 8, "legend.fontsize": 7,
    "xtick.labelsize": 7, "ytick.labelsize": 7, "axes.edgecolor": TEXT2, "axes.linewidth": 0.6,
    "axes.spines.top": False, "axes.spines.right": False, "grid.color": GRID, "grid.linewidth": 0.5,
    "axes.grid": True, "axes.grid.axis": "y", "axes.axisbelow": True, "text.color": TEXT,
    "axes.labelcolor": TEXT, "xtick.color": TEXT2, "ytick.color": TEXT2, "legend.frameon": False,
    "pdf.fonttype": 42, "ps.fonttype": 42, "savefig.dpi": 200, "savefig.bbox": "tight",
})
IEEE_COL_W = 3.5   # inches, single column
IEEE_FULL_W = 7.16  # inches, double column


def _save(fig, out: Path, name: str) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for ext in ("pdf", "png"):
        p = out / f"{name}.{ext}"
        fig.savefig(p)
        paths.append(p)
    plt.close(fig)
    return paths


def _colors(names: list[str], ours: str | None):
    """Fixed assignment: ours -> slot 1, others in given order -> slots 2..; stable across figures."""
    order = ([ours] if ours in names else []) + [n for n in names if n != ours]
    if len(order) > len(PALETTE):
        raise SystemExit(f"{len(order)} systems exceed the 8-slot palette; facet or fold into 'Other'")
    return {n: (PALETTE[i], HATCHES[i]) for i, n in enumerate(order)}


def bars(long: pd.DataFrame, group: str, metric: str, out: Path, *, ours: str | None = None,
         order: list[str] | None = None, ylabel: str | None = None, name: str | None = None,
         width_in: float = IEEE_COL_W) -> list[Path]:
    agg = aggregate(long[(long["group"] == group) & (long["metric"] == metric)])
    if agg.empty:
        raise SystemExit(f"no data for group={group} metric={metric}")
    tasks = list(dict.fromkeys(agg["task"]))
    names = order or list(dict.fromkeys(agg["name"]))
    cmap = _colors(names, ours)
    fig, ax = plt.subplots(figsize=(width_in, width_in * 0.62))
    k = len(names)
    bw = 0.8 / k
    x = np.arange(len(tasks))
    for i, nm in enumerate(names):
        sub = agg[agg["name"] == nm].set_index("task").reindex(tasks)
        col, hatch = cmap[nm]
        ax.bar(x + (i - (k - 1) / 2) * bw, sub["mean"], bw * 0.92, yerr=sub["std"].fillna(0),
               color=col, hatch=hatch, edgecolor="white", linewidth=0.6, label=nm,
               error_kw={"elinewidth": 0.7, "capsize": 1.5, "ecolor": TEXT2})
    ax.set_xticks(x)
    ax.set_xticklabels(tasks)
    ax.set_ylabel(ylabel or metric)
    if k >= 2:
        ax.legend(ncol=min(k, 4), loc="upper center", bbox_to_anchor=(0.5, -0.15))
    return _save(fig, out, name or f"bars_{group}_{metric}")


def ablation(long: pd.DataFrame, group: str, metric: str, out: Path, *, full_name: str,
             task: str | None = None, higher: bool = True, name: str | None = None,
             width_in: float = IEEE_COL_W) -> list[Path]:
    sub = long[(long["group"] == group) & (long["metric"] == metric)]
    if task:
        sub = sub[sub["task"] == task]
    agg = aggregate(sub)
    if agg.empty:
        raise SystemExit(f"no data for ablation group={group} metric={metric}")
    if len(set(agg["task"])) > 1:
        # average over tasks for the summary chart, but say so in the caption
        agg = agg.groupby("name", as_index=False).agg(mean=("mean", "mean"), std=("std", "mean"))
    if full_name not in set(agg["name"]):
        raise SystemExit(f"full method {full_name!r} has no runs in group {group!r}")
    full = float(agg.loc[agg["name"] == full_name, "mean"].iloc[0])
    others = agg[agg["name"] != full_name].sort_values("mean", ascending=not higher)
    rows = pd.concat([agg[agg["name"] == full_name], others])
    fig, ax = plt.subplots(figsize=(width_in, 0.32 * len(rows) + 0.6))
    y = np.arange(len(rows))[::-1]
    cols = [PALETTE[0] if n == full_name else "#b8b7b2" for n in rows["name"]]
    ax.barh(y, rows["mean"], xerr=rows["std"].fillna(0), color=cols, height=0.6,
            error_kw={"elinewidth": 0.7, "capsize": 1.5, "ecolor": TEXT2})
    ax.set_yticks(y)
    ax.set_yticklabels(rows["name"])
    ax.grid(axis="x")
    ax.grid(False, axis="y")
    for yi, (nm, m) in zip(y, zip(rows["name"], rows["mean"])):
        if nm != full_name:
            d = m - full
            ax.annotate(f"{d:+.2f}", (m, yi), xytext=(4, 0), textcoords="offset points",
                        va="center", fontsize=7, color=TEXT2)
    ax.set_xlabel(metric)
    return _save(fig, out, name or f"ablation_{group}_{metric}")


def curves(pattern: str, out: Path, *, x: str = "step", y: str = "value", series: str = "name",
           seed_col: str = "seed", smooth: int = 1, ours: str | None = None, xlabel: str | None = None,
           ylabel: str | None = None, name: str = "curves", width_in: float = IEEE_COL_W) -> list[Path]:
    files = sorted(_glob.glob(pattern))
    if not files:
        raise SystemExit(f"no files match {pattern}")
    df = pd.concat([pd.read_csv(f).assign(_file=f) for f in files], ignore_index=True)
    if series not in df:
        df[series] = df["_file"].map(lambda f: Path(f).stem)
    names = list(dict.fromkeys(df[series]))
    cmap = _colors(names, ours)
    fig, ax = plt.subplots(figsize=(width_in, width_in * 0.62))
    for nm in names:
        g = df[df[series] == nm]
        if seed_col in g:
            piv = g.pivot_table(index=x, columns=seed_col, values=y)
            xs = piv.index.to_numpy()
            mean = piv.mean(axis=1).to_numpy()
            lo, hi = np.array([bootstrap_ci(r[~np.isnan(r)], n_boot=2000) for r in piv.to_numpy()]).T
        else:
            xs, mean = g[x].to_numpy(), g[y].to_numpy()
            lo = hi = None
        if smooth > 1:
            kern = np.ones(smooth) / smooth
            mean = np.convolve(mean, kern, mode="same")
        col, _ = cmap[nm]
        ax.plot(xs, mean, color=col, lw=1.4, label=nm)
        if lo is not None:
            ax.fill_between(xs, lo, hi, color=col, alpha=0.18, lw=0)
    ax.set_xlabel(xlabel or x)
    ax.set_ylabel(ylabel or y)
    if len(names) >= 2:
        ax.legend()
    return _save(fig, out, name)


def sweep(long: pd.DataFrame, group: str, metric: str, param: str, out: Path, *,
          ours: str | None = None, name: str | None = None, logx: bool = False,
          width_in: float = IEEE_COL_W) -> list[Path]:
    """metric vs hyperparameter. Expects the registry rows' config[param] to be numeric and
    `long` to carry a 'param' column (built by cli from config)."""
    sub = long[(long["group"] == group) & (long["metric"] == metric)].dropna(subset=["param"])
    if sub.empty:
        raise SystemExit(f"no rows in group {group!r} with config[{param!r}]")
    names = list(dict.fromkeys(sub["name"]))
    cmap = _colors(names, ours)
    fig, ax = plt.subplots(figsize=(width_in, width_in * 0.62))
    for nm in names:
        g = sub[sub["name"] == nm].groupby("param")["value"]
        xs = np.array(sorted(g.groups))
        means = np.array([g.get_group(v).mean() for v in xs])
        cis = np.array([bootstrap_ci(g.get_group(v).to_numpy(), n_boot=2000) for v in xs])
        col, _ = cmap[nm]
        ax.plot(xs, means, "-o", color=col, lw=1.4, ms=3.5, label=nm)
        ax.fill_between(xs, cis[:, 0], cis[:, 1], color=col, alpha=0.18, lw=0)
    if logx:
        ax.set_xscale("log")
    ax.set_xlabel(param)
    ax.set_ylabel(metric)
    if len(names) >= 2:
        ax.legend()
    return _save(fig, out, name or f"sweep_{group}_{param}_{metric}")
