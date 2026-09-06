"""Results tables from the registry. Markdown for the thesis/notes, LaTeX (booktabs) for the paper.

Conventions: mean +/- std over seeds; best per (task, metric) in bold, second best underlined;
`n` column reports seeds. A metric's direction comes from research.yaml (metrics: {name: {higher_is_better}})
or from --higher/--lower flags.
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from .stats import aggregate


def _fmt(mean: float, std: float, n: int, prec: int) -> str:
    if n > 1:
        return f"{mean:.{prec}f} ± {std:.{prec}f}"
    return f"{mean:.{prec}f}"


def _fmt_tex(mean: float, std: float, n: int, prec: int) -> str:
    if n > 1:
        return f"{mean:.{prec}f} $\\pm$ {std:.{prec}f}"
    return f"{mean:.{prec}f}"


def _tex_escape(s: str) -> str:
    return re.sub(r"([&%$#_{}])", r"\\\1", str(s))


def build(long: pd.DataFrame, group: str, metrics: list[str], higher: set[str], *,
          order: list[str] | None = None, prec: int = 2, ours: str | None = None) -> dict:
    """Return {'md': str, 'tex': str, 'agg': DataFrame} for one group."""
    agg = aggregate(long[long["group"] == group])
    if agg.empty:
        raise SystemExit(f"no ok runs in group {group!r}")
    metrics = [m for m in metrics if m in set(agg["metric"])]
    if not metrics:
        raise SystemExit(f"none of the requested metrics exist in group {group!r}; have {sorted(set(agg['metric']))}")
    tasks = list(dict.fromkeys(agg["task"]))
    names = order or list(dict.fromkeys(agg.sort_values("kind", key=lambda s: s.map({"baseline": 0, "ablation": 1, "method": 2, "sanity": 3})) ["name"]))
    # rank per (task, metric)
    rank: dict[tuple, dict[str, int]] = {}
    for t in tasks:
        for m in metrics:
            sub = agg[(agg["task"] == t) & (agg["metric"] == m)]
            asc = m not in higher
            ordered = sub.sort_values("mean", ascending=asc)["name"].tolist()
            rank[(t, m)] = {nm: i for i, nm in enumerate(ordered)}
    lookup = {(r.task, r.name, r.metric): r for r in agg.itertuples()}

    def cell(t, nm, m, tex):
        r = lookup.get((t, nm, m))
        if r is None:
            return "--" if tex else "—"
        s = (_fmt_tex if tex else _fmt)(r.mean, r.std, r.n, prec)
        rk = rank[(t, m)].get(nm)
        if rk == 0:
            s = f"\\textbf{{{s}}}" if tex else f"**{s}**"
        elif rk == 1:
            s = f"\\underline{{{s}}}" if tex else f"_{s}_"
        return s

    def n_of(t, nm):
        ns = {lookup[(t, nm, m)].n for m in metrics if (t, nm, m) in lookup}
        return "/".join(str(x) for x in sorted(ns)) if ns else "0"

    multi = len(tasks) > 1
    # ---- markdown
    md = []
    hdr = ["Method"] + (["Task"] if multi else []) + metrics + ["n"]
    md.append("| " + " | ".join(hdr) + " |")
    md.append("|" + "|".join(["---"] * len(hdr)) + "|")
    for t in tasks:
        for nm in names:
            if not any((t, nm, m) in lookup for m in metrics):
                continue
            row = [nm] + ([t] if multi else []) + [cell(t, nm, m, False) for m in metrics] + [n_of(t, nm)]
            md.append("| " + " | ".join(row) + " |")
    arrows = ", ".join(f"{m} {'↑' if m in higher else '↓'}" for m in metrics)
    md.append("")
    md.append(f"Mean ± std over seeds; bold = best, underline = second. Directions: {arrows}.")
    # ---- latex
    cols = "l" + ("l" if multi else "") + "c" * len(metrics) + "c"
    tex = ["\\begin{tabular}{" + cols + "}", "\\toprule"]
    up, down = "$\\uparrow$", "$\\downarrow$"
    head = ["Method"] + (["Task"] if multi else []) + [
        f"{_tex_escape(m)} {up if m in higher else down}" for m in metrics] + ["$n$"]
    tex.append(" & ".join(head) + " \\\\")
    tex.append("\\midrule")
    for ti, t in enumerate(tasks):
        if ti and multi:
            tex.append("\\midrule")
        for nm in names:
            if not any((t, nm, m) in lookup for m in metrics):
                continue
            label = _tex_escape(nm)
            if ours and nm == ours:
                label = f"\\textbf{{{label}}}"
            row = [label] + ([_tex_escape(t)] if multi else []) + [cell(t, nm, m, True) for m in metrics] + [n_of(t, nm)]
            tex.append(" & ".join(row) + " \\\\")
    tex += ["\\bottomrule", "\\end{tabular}"]
    return {"md": "\n".join(md), "tex": "\n".join(tex), "agg": agg}


def write(out_dir: Path, group: str, built: dict) -> tuple[Path, Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md = out_dir / f"{group}.md"
    tex = out_dir / f"{group}.tex"
    csv = out_dir / f"{group}_agg.csv"
    md.write_text(built["md"] + "\n")
    tex.write_text(built["tex"] + "\n")
    built["agg"].drop(columns=["seeds"]).to_csv(csv, index=False)
    return md, tex, csv
