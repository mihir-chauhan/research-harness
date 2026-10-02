"""Number tracing: every number a paper reports must come from the run registry.

  rh numbers               trace every numeric literal in the paper sources; writes paper/number_trace.json;
                           exit 1 when a number cannot be traced
  rh values                write paper/generated/values.tex: \\rhval{<key>} for every recorded value
  rh values --list         print the keys
  rh const add N V --why   declare a setup constant (research.yaml: constants)

What is checked (see docs/INTEGRITY.md for the full rules): numbers with a decimal point, numbers
followed by a percent sign, numbers in scientific notation and integers of three or more digits,
in every .tex file of the paper except the title and the author block. Small integers and years
are not checked.

What a number may be traced to, in this order of preference:
  aggregate   mean / std / min / max / median / n / CI bound of one (group, system, task, metric)
  run         a metric of one logged run with status ok
  compare     a statistic of `rh compare` (recomputed here from the registry, not read from the CSV)
  config      a value in a run's config, or a numeric token of the command that ran
  count       a count of runs, seeds, systems or tasks in the registry
  constant    a declared setup constant (`rh const add`)
A literal matches a recorded value when the value, rounded to the literal's own precision, is the
literal; a fraction may be written as a percentage. `\\rhval{key}` is traced when the key exists.
"""
from __future__ import annotations

import bisect
import json
import math
import os
import re
import shlex
import warnings
from pathlib import Path

import yaml

from . import registry
from .citations import strip_comments
from .paths import ProjectPaths

SKIP_FILES = {"sections/author.tex", "sections/title.tex", "generated/values.tex"}
TRACE_NAME = "number_trace.json"
VALUES_NAME = "values.tex"
TYPE_ORDER = {"aggregate": 0, "run": 1, "compare": 2, "config": 3, "count": 4, "constant": 5}
AGG_STATS = ("mean", "std", "min", "max", "median", "n", "ci_lo", "ci_hi")
CMP_STATS = ("delta", "rel_delta", "ratio", "inv_ratio", "welch_p", "paired_p", "cohen_d")
MAX_RUN_IDS = 60
_STAT_ORDER = {s: i for i, s in enumerate(AGG_STATS + CMP_STATS)}


# =============================================================================== recorded values
def slug(s) -> str:
    """Key component: lower case, only characters that are safe inside \\csname."""
    return re.sub(r"[^a-z0-9_.+-]+", "-", str(s).lower()).strip("-") or "x"


def _load_yaml(p: Path) -> dict:
    try:
        return (yaml.safe_load(p.read_text()) or {}) if p.exists() else {}
    except yaml.YAMLError:
        return {}


def constants(pp: ProjectPaths) -> list[dict]:
    """Declared setup constants: [{name, value, why}] from research.yaml."""
    out = []
    for c in (_load_yaml(pp.research_yaml).get("constants") or []):
        if isinstance(c, dict) and c.get("name") and isinstance(c.get("value"), (int, float)) and not isinstance(c.get("value"), bool):
            out.append({"name": str(c["name"]), "value": c["value"], "why": str(c.get("why") or "")})
    return out


def add_constant(pp: ProjectPaths, name: str, value: float, why: str) -> dict:
    """Append (or replace) a constant in research.yaml. A constant is a fact of the setup, never a result."""
    name, why = name.strip(), " ".join((why or "").split())
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", name):
        raise SystemExit("constant name must start with a letter and use only letters, digits, '_', '.', '-'")
    if len(why) < 8:
        raise SystemExit("--why must say what the constant is (a setup fact such as a grid size, a step count or a physical constant)")
    if not math.isfinite(value):
        raise SystemExit("constant value must be a finite number")
    ry = _load_yaml(pp.research_yaml)
    metric_names = {slug(m) for m in (ry.get("metrics") or {})}
    for r in registry.read_rows(pp.runs):
        metric_names |= {slug(m) for m in (r.get("metrics") or {})}
    if slug(name) in metric_names:
        raise SystemExit(f"{name!r} is the name of a metric: a measured result cannot be declared as a constant; report it with \\rhval{{...}}")
    value = int(value) if float(value).is_integer() and abs(value) < 1e15 else float(value)
    entry = {"name": name, "value": value, "why": why}
    consts = [c for c in (ry.get("constants") or []) if not (isinstance(c, dict) and c.get("name") == name)]
    ry["constants"] = consts + [entry]
    pp.research_yaml.write_text(yaml.safe_dump(ry, sort_keys=False, allow_unicode=True))
    return entry


def _num(x) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return float(x)


def _flat_config(cfg, prefix: str = ""):
    """(dotted key, value) for every number in a config dict (nested dicts and lists included)."""
    if isinstance(cfg, dict):
        for k, v in cfg.items():
            yield from _flat_config(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(cfg, (list, tuple)):
        for v in cfg:
            yield from _flat_config(v, prefix)
    else:
        v = _num(cfg)
        if v is not None and math.isfinite(v):
            yield prefix or "config", v


_NUM_TOKEN = re.compile(r"^[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?$")


def _command_numbers(command: str):
    """(name, value) for every numeric token of a command line: `--beta 0.9`, `--lr=1e-3`, `--sizes 64,128`."""
    try:
        toks = shlex.split(command or "")
    except ValueError:
        toks = (command or "").split()
    prev = ""
    for t in toks:
        name = prev.lstrip("-") if prev.startswith("-") and not _NUM_TOKEN.match(prev) else "arg"
        body = t
        if "=" in t and not _NUM_TOKEN.match(t):
            k, body = t.split("=", 1)
            name = k.lstrip("-") or name
        for piece in body.split(","):
            if _NUM_TOKEN.match(piece):
                v = float(piece)
                if math.isfinite(v):
                    yield name, v
        prev = t


def _source(type_: str, value, *, group=None, system=None, task=None, metric=None, stat=None, run_ids=None, **extra) -> dict:
    v = float(value) if value is not None else None
    return {"type": type_, "group": group, "system": system, "task": task, "metric": metric, "stat": stat,
            "run_ids": list(run_ids or [])[:MAX_RUN_IDS], "value": v if v is None or math.isfinite(v) else None, **extra}


def _cfg(row: dict) -> dict:
    return row["config"] if isinstance(row.get("config"), dict) else {}


def _varying_config(rows: list[dict]) -> list[str]:
    """Config keys (scalar values) that take two or more values among rows of one (group, system, task)."""
    seen: dict[str, set] = {}
    for r in rows:
        for k, v in _cfg(r).items():
            if isinstance(v, (int, float, str, bool)):
                seen.setdefault(str(k), set()).add(json.dumps(v))
    return sorted(k for k, vals in seen.items() if len(vals) > 1)


def records(pp: ProjectPaths) -> list[dict]:
    """Every recorded value a paper may report: [{"key": str | None, "raw": float, "source": {...}}].
    Everything is computed here from results/runs.jsonl and research.yaml; no generated file is trusted."""
    import numpy as np

    from .stats import aggregate, compare
    rows = registry.read_rows(pp.runs)
    ok = [r for r in rows if r.get("status") == "ok"]
    out: list[dict] = []
    taken: dict[str, tuple] = {}

    def add(key, ident, raw, source):
        if key is not None:
            base, n = key, 1
            while key in taken and taken[key] != ident:     # two names with one slug: the later one gets a suffix
                n += 1
                parts = base.split("/")
                parts[1 if len(parts) > 2 else 0] += f"-{n}"
                key = "/".join(parts)
            taken[key] = ident
            source = {**source, "key": key}
        out.append({"key": key, "raw": float(raw), "source": source})

    # ---- (a) single runs
    for r in ok:
        for m, v in (r.get("metrics") or {}).items():
            v = _num(v)
            if v is None:
                continue
            add(f"run/{r['run_id']}/{slug(m)}", ("run", r["run_id"], m), v,
                _source("run", v, group=r.get("group"), system=r.get("name"), task=r.get("task"), metric=m, stat="value",
                        run_ids=[r["run_id"]], seed=r.get("seed")))
    # ---- (b) aggregates, exactly as `rh agg` / `rh table` compute them
    if ok:
        import pandas as pd
        long = registry.long_metrics(pd.DataFrame(ok))
        cells = ["group", "task", "kind", "name", "metric"]
        ids = {k: g["run_id"].tolist() for k, g in long.groupby(cells, sort=False)} if not long.empty else {}
        vals = {k: g["value"].to_numpy(dtype=float) for k, g in long.groupby(cells, sort=False)} if not long.empty else {}
        by_name: dict[tuple, list[str]] = {}
        for (g, t, _kind, nm, m), rid in ids.items():
            by_name.setdefault((g, t, nm, m), []).extend(rid)
        agg = aggregate(long) if not long.empty else long
        for a in (agg.sort_values(["group", "name", "task", "metric"]).itertuples() if not agg.empty else []):
            k = (a.group, a.task, a.kind, a.name, a.metric)
            stats = {"mean": a.mean, "std": a.std, "min": a.min, "max": a.max, "median": float(np.median(vals[k])),
                     "n": a.n, "ci_lo": a.ci_lo, "ci_hi": a.ci_hi}
            for st in AGG_STATS:
                add(f"{slug(a.group)}/{slug(a.name)}/{slug(a.task)}/{slug(a.metric)}/{st}", ("agg", k, st), stats[st],
                    _source("aggregate", stats[st], group=a.group, system=a.name, task=a.task, metric=a.metric, stat=st, run_ids=ids[k]))
        # the same aggregates per value of a swept config key (rows of one system that differ in config)
        by_cell: dict[tuple, list[dict]] = {}
        for r in ok:
            by_cell.setdefault((r.get("group"), r.get("name"), r.get("task")), []).append(r)
        for (g, nm, t), cell in sorted(by_cell.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
            for param in _varying_config(cell):
                split: dict[str, list[dict]] = {}
                for r in cell:
                    v = _cfg(r).get(param)
                    split.setdefault(json.dumps(v if isinstance(v, (int, float, str, bool)) or v is None else str(v)), []).append(r)
                for pv, sub in sorted(split.items()):
                    pval = json.loads(pv)
                    for m in sorted({m for r in sub for m in (r.get("metrics") or {})}):
                        v = np.array([float(r["metrics"][m]) for r in sub if _num((r.get("metrics") or {}).get(m)) is not None], dtype=float)
                        if not len(v):
                            continue
                        stats = {"mean": float(v.mean()), "std": float(v.std(ddof=1)) if len(v) > 1 else 0.0, "min": float(v.min()),
                                 "max": float(v.max()), "median": float(np.median(v)), "n": len(v)}
                        rid = [r["run_id"] for r in sub if m in (r.get("metrics") or {})]
                        for st, sv in stats.items():
                            add(f"{slug(g)}/{slug(nm)}@{slug(param)}={slug(pval)}/{slug(t)}/{slug(m)}/{st}", ("cfg", g, nm, t, param, pv, m, st), sv,
                                _source("aggregate", sv, group=g, system=nm, task=t, metric=m, stat=st, run_ids=rid, config={param: pval}))
        # ---- (c) `rh compare`: the CSV says which comparison was made; the statistics are recomputed
        for csv in sorted(pp.tables.glob("compare_*.csv")):
            try:
                head = pd.read_csv(csv)
                refs, metrics = sorted(set(head["ref"].astype(str))), sorted(set(head["metric"].astype(str)))
            except Exception:
                continue
            for metric in metrics:
                stem = csv.stem[len("compare_"):]
                group = stem[:-len(metric) - 1] if stem.endswith("_" + metric) else None
                if not group or group not in set(long["group"]):
                    continue
                for ref in refs:
                    try:
                        with warnings.catch_warnings():     # scipy warns about near-identical samples; the p-value is still what `rh compare` printed
                            warnings.simplefilter("ignore")
                            cmp = compare(long, ref, group, metric)
                    except Exception:
                        continue
                    for c in (cmp.itertuples() if not cmp.empty else []):
                        rid = by_name.get((group, c.task, ref, metric), []) + by_name.get((group, c.task, c.name, metric), [])
                        stats = {"delta": c.delta, "rel_delta": c.delta / abs(c.mean) if c.mean else float("nan"),
                                 "ratio": c.ref_mean / c.mean if c.mean else float("nan"),
                                 "inv_ratio": c.mean / c.ref_mean if c.ref_mean else float("nan"),
                                 "welch_p": c.welch_p, "paired_p": c.paired_p, "cohen_d": c.cohen_d}
                        for st in CMP_STATS:
                            add(f"cmp/{slug(group)}/{slug(c.name)}/{slug(c.task)}/{slug(metric)}/{st}", ("cmp", group, ref, c.name, c.task, metric, st),
                                stats[st], _source("compare", stats[st], group=group, system=c.name, task=c.task, metric=metric, stat=st,
                                                   run_ids=rid, ref=ref))
    # ---- (d) settings: run configs and the numeric tokens of the commands that ran
    seen: dict[tuple, dict] = {}
    for r in ok:
        cfg = r.get("config")
        pairs = [("config." + k, v) for k, v in _flat_config(cfg)] if isinstance(cfg, (dict, list)) else []
        pairs += [("command." + k, v) for k, v in _command_numbers((r.get("provenance") or {}).get("command") or "")]
        for k, v in pairs:
            rec = seen.get((k, v))
            if rec is None:
                rec = seen[(k, v)] = {"key": None, "raw": v, "source": _source("config", v, stat=k, run_ids=[])}
                out.append(rec)
            if len(rec["source"]["run_ids"]) < MAX_RUN_IDS:
                rec["source"]["run_ids"].append(r["run_id"])
    # ---- (e) counts
    def count(key, n, stat, group=None, system=None, task=None):
        add(key, ("count", key), n, _source("count", n, group=group, system=system, task=task, stat=stat))

    if rows:
        count("count/runs", len(ok), "runs")
        count("count/runs_all", len(rows), "runs_all")
        count("count/runs_failed", sum(1 for r in rows if r.get("status") == "failed"), "runs_failed")
        count("count/seeds", len({r.get("seed") for r in ok}), "seeds")
        count("count/systems", len({r.get("name") for r in ok}), "systems")
        count("count/tasks", len({r.get("task") for r in ok}), "tasks")
        for g in sorted({str(r.get("group")) for r in ok}):
            sub = [r for r in ok if str(r.get("group")) == g]
            count(f"count/{slug(g)}/runs", len(sub), "runs", group=g)
            count(f"count/{slug(g)}/seeds", len({r.get("seed") for r in sub}), "seeds", group=g)
            count(f"count/{slug(g)}/systems", len({r.get("name") for r in sub}), "systems", group=g)
            count(f"count/{slug(g)}/tasks", len({r.get("task") for r in sub}), "tasks", group=g)
            for nm in sorted({str(r.get("name")) for r in sub}):
                count(f"count/{slug(g)}/{slug(nm)}/runs", sum(1 for r in sub if str(r.get("name")) == nm), "runs", group=g, system=nm)
    # ---- (f) declared constants
    for c in constants(pp):
        add(f"const/{slug(c['name'])}", ("const", c["name"]), c["value"],
            _source("constant", c["value"], stat=c["name"], name=c["name"], why=c["why"]))
    return out


# =============================================================================== \rhval macros
def format_value(v: float, spec: str = "") -> str | None:
    """The text a macro expands to. spec: "" (four significant digits), "N" (N decimals), "pctN" (the value
    times 100 with N decimals; write the \\% yourself), "sciN" (N decimals times a power of ten).
    None when the spec is not one of these."""
    m = re.fullmatch(r"(|pct|sci)(\d?)", spec or "")
    if not m:
        return None
    kind = m.group(1)
    digits = int(m.group(2)) if m.group(2) else {"": None, "pct": 0, "sci": 2}[kind]
    if v is None or not math.isfinite(v):
        return "n/a"

    def fixed(x: float, d: int) -> str:
        text = f"{abs(x):.{d}f}"
        return ("\\ensuremath{-}" if x < 0 and float(text) != 0 else "") + text

    def sci(x: float, d: int) -> str:
        if x == 0:
            return f"{0:.{d}f}"
        e = math.floor(math.log10(abs(x)))
        mant = abs(x) / 10 ** e
        if float(f"{mant:.{d}f}") >= 10:
            mant, e = mant / 10, e + 1
        return f"\\ensuremath{{{'-' if x < 0 else ''}{mant:.{d}f}\\times 10^{{{e}}}}}"

    if kind == "sci":
        return sci(v, digits)
    if kind == "pct":
        return fixed(v * 100, digits)
    if digits is not None:
        return fixed(v, digits)
    if float(v).is_integer() and abs(v) < 1e15:
        return fixed(v, 0)
    if abs(v) < 1e-4 or abs(v) >= 1e9:
        return sci(v, 3)
    return fixed(v, max(0, 3 - math.floor(math.log10(abs(v)))))


def split_key(key: str) -> tuple[str, str]:
    """`main/ours/t/acc/mean:2` -> ("main/ours/t/acc/mean", "2")."""
    base, _, spec = key.strip().partition(":")
    return base.strip(), spec.strip()


def values(pp: ProjectPaths, recs: list[dict] | None = None) -> dict[str, dict]:
    """key -> {"raw", "text" (default format), "source"} for every keyed recorded value."""
    out = {}
    for r in (records(pp) if recs is None else recs):
        if r["key"]:
            out[r["key"]] = {"raw": r["raw"], "text": format_value(r["raw"]), "source": r["source"]}
    return out


RHVAL_RE = re.compile(r"\\rhval\s*\{([^{}]*)\}")


_INPUT_RE = re.compile(r"\\(?:input|include|subfile|InputIfFileExists)\s*\{([^{}]+)\}|\\input\s+([^\s{}\\]+)")


def paper_files(pp: ProjectPaths) -> list[tuple[str, Path]]:
    """(name, path) of every source file whose numbers are part of the paper: every .tex file under paper/
    (the sections without title and author block, the body of main.tex) and every file they \\input,
    wherever it lies. Files in paper/generated/ count when the paper inputs them: an unused table is not
    part of the paper."""
    if not pp.paper.exists():
        return []
    gen = pp.paper / "generated"
    out: dict[Path, str] = {}

    def name_of(p: Path) -> str:
        try:
            rel = p.relative_to(pp.paper).as_posix()
        except ValueError:
            try:
                return "../" + p.relative_to(pp.root).as_posix()
            except ValueError:
                return str(p)
        return rel[len("sections/"):] if rel.startswith("sections/") and "/" not in rel[len("sections/"):] else rel

    def skipped(p: Path) -> bool:
        try:
            return p.relative_to(pp.paper).as_posix() in SKIP_FILES
        except ValueError:
            return False

    queue = [p for p in sorted(pp.paper.rglob("*.tex")) if p.is_file() and gen not in p.parents and not skipped(p)]
    for p in queue:
        out[p] = name_of(p)
    while queue:
        try:
            text = strip_comments(queue.pop(0).read_text(errors="ignore"))
        except OSError:
            continue
        for m in _INPUT_RE.finditer(text):
            arg = (m.group(1) or m.group(2)).strip()
            for cand in (pp.paper / arg, pp.paper / (arg + ".tex"), gen / arg, gen / (arg + ".tex")):
                if cand.is_file():
                    cand = Path(os.path.normpath(cand))
                    if cand not in out and not skipped(cand):
                        out[cand] = name_of(cand)
                        queue.append(cand)
                    break
    return sorted(((name, p) for p, name in out.items()), key=lambda item: item[0])


# The preamble of main.tex is read like the text: a macro defined there (on one line or several, with \newcommand,
# \def, \NewDocumentCommand, a counter ...) can carry a number into the paper. Only lengths are layout.
_RHVAL_DEF_RE = re.compile(r"\\(?:(?:re|provide)?newcommand|providecommand|DeclareRobustCommand|(?:New|Renew|Provide|Declare)(?:Expandable)?DocumentCommand)"
                           r"\*?\s*\{?\s*\\rhval\b|\\(?:g|e|x)?def\s*\\rhval\b|\\(?:global\s*)?let\s*\\rhval\b|rhv@")
_KERN_RE = re.compile(r"\\(?:kern|lower|raise|hskip|vskip|mkern|mskip)\s*[-+]?(?:\d+\.?\d*|\.\d+)\s*(?:pt|em|ex|mu|mm|cm|in|bp|sp)")
_PREAMBLE_DIM_RE = re.compile(r"(?<![\w.])(?:\d+\.?\d*|\.\d+)\s*(?:(?:pt|em|ex|in|cm|mm|bp|pc|sp|dd|cc|mu)(?![A-Za-z])"
                              r"|\\(?:textwidth|linewidth|columnwidth|textheight|paperwidth|paperheight|baselineskip)\b)")
# files TeX loads that the tracer does not read: none may sit beside the paper
_STYLE_SUFFIXES = {".sty", ".cls", ".def", ".cfg", ".clo", ".ltx", ".fd", ".lua"}
_PACKAGE_PATH_RE = re.compile(r"\\(?:usepackage|RequirePackage|documentclass|LoadClass)\s*(?:\[[^\]]*\]\s*)?\{([^{}]*/[^{}]*)\}")


def _read_tex(name: str, path: Path) -> str:
    text = strip_comments(path.read_text(errors="ignore"))
    if "/" not in name and path.parent.name != "sections" and "\\begin{document}" in text:
        head, _, body = text.partition("\\begin{document}")
        for rx in (_KERN_RE, _PREAMBLE_DIM_RE):                 # spacing and lengths (the BibTeX logo, \setlength ...)
            head = rx.sub(lambda m: " " * len(m.group()), head)
        text = head + "\\begin{document}" + body
    return text


def redefinitions(pp: ProjectPaths) -> list[dict]:
    """Places outside generated/values.tex that define \\rhval or one of its value macros (rhv@...): the recorded-value
    macros come from the registry only, so any such definition is reported as an untraced number."""
    out = []
    if not pp.paper.exists():
        return out
    for p in sorted(pp.paper.rglob("*.tex")):
        name = p.relative_to(pp.paper).as_posix()
        if name == "generated/" + VALUES_NAME or not p.is_file():
            continue
        try:
            text = strip_comments(p.read_text(errors="ignore"))
        except OSError:
            continue
        for m in _RHVAL_DEF_RE.finditer(text):
            out.append({"section": name, "literal": "\\rhval", "context": "the recorded-value macro is defined outside generated/values.tex: "
                        + " ".join(text[max(0, m.start() - 20):m.end() + 40].split())})
        for m in _PACKAGE_PATH_RE.finditer(text):
            out.append({"section": name, "literal": m.group(1).strip(), "context": "a class or package loaded by path is not read by the "
                        "tracer: " + " ".join(m.group(0).split())})
    for p in sorted(pp.paper.rglob("*")):
        if p.is_file() and p.suffix.lower() in _STYLE_SUFFIXES:
            out.append({"section": p.relative_to(pp.paper).as_posix(), "literal": p.name, "context": "a local class, package or definition "
                        "file is not read by the tracer: put what the paper needs in main.tex"})
    return out


def used_keys(pp: ProjectPaths) -> set[str]:
    """Every \\rhval{...} argument in the paper sources."""
    keys: set[str] = set()
    for name, p in paper_files(pp):
        keys.update(m.group(1).strip() for m in RHVAL_RE.finditer(_read_tex(name, p)))
    return keys


def values_tex(pp: ProjectPaths, recs: list[dict] | None = None) -> str:
    vals = values(pp, recs)
    lines = ["% Recorded values from results/runs.jsonl. Written by `rh values` and again by every `rh paper build`:",
             "% do not edit. \\rhval{<key>} prints a value; `rh values --list` shows the keys; a key that does not",
             "% exist stops the build with an undefined control sequence (\\rhvalUnknownKey).",
             "\\providecommand{\\rhval}{}",
             "\\renewcommand{\\rhval}[1]{\\ifcsname rhv@#1\\endcsname\\csname rhv@#1\\endcsname\\else\\rhvalUnknownKey{#1}\\fi}"]
    for key in sorted(vals):
        lines.append(f"\\expandafter\\gdef\\csname rhv@{key}\\endcsname{{{vals[key]['text']}}}")
    for used in sorted(used_keys(pp)):                      # formatted variants are defined when the paper asks for them
        base, spec = split_key(used)
        if spec and base in vals:
            text = format_value(vals[base]["raw"], spec)
            if text is not None:
                lines.append(f"\\expandafter\\gdef\\csname rhv@{used}\\endcsname{{{text}}}")
    return "\n".join(lines) + "\n"


def write_values(pp: ProjectPaths) -> Path:
    out = pp.paper / "generated" / VALUES_NAME
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(values_tex(pp))
    return out


def ensure_values_input(main_tex: Path) -> bool:
    """A paper created before `\\rhval` existed: add the \\input line to its main.tex. True when the file changed."""
    if not main_tex.is_file():
        return False
    text = main_tex.read_text(errors="ignore")
    if "generated/values" in strip_comments(text) or "\\begin{document}" not in text:
        return False
    line = "\\IfFileExists{generated/values.tex}{\\input{generated/values}}{}\n"
    main_tex.write_text(text.replace("\\begin{document}", line + "\\begin{document}", 1))
    return True


# =============================================================================== literals in the paper
# commands whose (first n) arguments are layout, names or references, never a reported number
_MASK_ARGS = {
    "ref": 1, "eqref": 1, "autoref": 1, "cref": 1, "Cref": 1, "pageref": 1, "nameref": 1, "label": 1, "input": 1, "include": 1,
    "includegraphics": 1, "bibliography": 1, "bibliographystyle": 1, "bibitem": 1, "url": 1, "href": 1, "path": 1,
    "usepackage": 1, "documentclass": 1, "vspace": 1, "hspace": 1, "scalebox": 1, "resizebox": 2, "parbox": 1, "raisebox": 1,
    "multicolumn": 2, "multirow": 2, "rule": 2, "setlength": 2, "addtolength": 2, "setcounter": 1, "addtocounter": 1,
    "fontsize": 2, "definecolor": 3, "textcolor": 1, "color": 1, "colorbox": 1, "rowcolor": 1, "cellcolor": 1, "cmidrule": 1,
    "cline": 1, "hypersetup": 1, "graphicspath": 1, "pagestyle": 1, "thispagestyle": 1, "linespread": 1,
    "enlargethispage": 1, "captionsetup": 1, "IfFileExists": 1, "end": 1,
}
_ENV_ARGS = {"tabular": 1, "tabular*": 2, "tabularx": 2, "tabulary": 2, "longtable": 1, "array": 1, "minipage": 1, "subfigure": 1,
             "subtable": 1, "wrapfigure": 2, "wraptable": 2, "thebibliography": 1, "adjustbox": 1}
_CMD_RE = re.compile(r"\\([A-Za-z]+)\*?")
_UNIT_RE = re.compile(r"(?<![\w.])(?:\d+\.?\d*|\.\d+)(?:pt|em|ex)(?![A-Za-z])"
                      r"|(?<![\w.])(?:\d+\.?\d*|\.\d+)?\s*\\(?:columnwidth|linewidth|textwidth|textheight|hsize|vsize|baselineskip|paperwidth|paperheight|tabcolsep|fill)\b")
_BREAK_RE = re.compile(r"\\\\\*?\s*\[[^\]]*\]")
_STRETCH_RE = re.compile(r"\\(?:re)?newcommand\*?\s*\{?\\(?:arraystretch|baselinestretch|tabcolsep|floatpagefraction|topfraction|bottomfraction|textfraction)\}?\s*\{[^{}]*\}")
_BIB_RE = re.compile(r"\\begin\{thebibliography\}.*?\\end\{thebibliography\}", re.DOTALL)

_NUM_RE = re.compile(r"(?<![\d.])(?P<mant>\d{1,3}(?:(?:,|\{,\})\d{3})+(?:\.\d+)?|\d+\.\d+|\.\d+|\d+)(?!\d)(?!\.\d)(?P<exp>[eE][-+]?\d+(?!\w)(?!\.\d))?")
_POW = r"10\s*\^\s*(?:\{\s*(?P<e1>[-+\u2212]?\s*\d+)\s*\}|(?P<e2>[-+\u2212]?\d))"
_TIMES_RE = re.compile(r"\s*(?:\$\s*)?(?:\\times|\\cdot|\u00d7|\u00b7)\s*(?:\$\s*)?" + _POW)
_BARE_POW_RE = re.compile(r"\s*\^\s*(?:\{\s*(?P<e1>[-+\u2212]?\s*\d+)\s*\}|(?P<e2>[-+\u2212]?\d))")
_PCT_RE = re.compile(r"(?:\s|~|\\,|\\;|\\!|\\ )*\\%")


def _group_end(text: str, i: int, open_: str = "{", close: str = "}") -> int | None:
    """Index just past the group that opens at text[i]; None when it never closes."""
    if i >= len(text) or text[i] != open_:
        return None
    depth, j = 0, i
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
            continue
        depth += (c == open_) - (c == close)
        j += 1
        if depth == 0:
            return j
    return None


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i] in " \t\n":
        i += 1
    return i


_PLACEMENT_RE = re.compile(r"\[[A-Za-z!]{0,6}\]")


def _layout_spans(text: str) -> list[tuple[int, int]]:
    """Spans of the text that never hold a reported number: reference and file arguments, lengths, column specs."""
    spans = [m.span() for rx in (_BIB_RE, _UNIT_RE, _BREAK_RE, _STRETCH_RE) for m in rx.finditer(text)]

    def optional(i: int, placement_only: bool) -> int:      # [t], [width=0.9\columnwidth], [p.~12]
        while True:
            j = _skip_ws(text, i)
            if j >= len(text) or text[j] != "[":
                return i
            end = _group_end(text, j, "[", "]")
            if end is None or (placement_only and not _PLACEMENT_RE.fullmatch(text[j:end])):
                return i
            spans.append((j, end))
            i = end

    for m in _CMD_RE.finditer(text):
        name = m.group(1)
        is_cite = "cite" in name.lower()
        if name == "begin":
            j = _skip_ws(text, m.end())
            end = _group_end(text, j)
            if end is None:
                continue
            n_args = _ENV_ARGS.get(text[j + 1:end - 1].strip(), 0)
            spans.append((j, end))
            i = end
        elif is_cite or name in _MASK_ARGS:
            n_args, i = (1 if is_cite else _MASK_ARGS[name]), m.end()
        else:
            continue
        i = optional(i, name == "begin" and n_args == 0)
        for _ in range(n_args):
            j = _skip_ws(text, i)
            end = _group_end(text, j)
            if end is None:
                break
            spans.append((j, end))
            i = optional(end, True) if name == "begin" else end
    return spans


def _blank(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for a, b in spans:
        for i in range(a, min(b, len(chars))):
            if chars[i] != "\n":
                chars[i] = " "
    return "".join(chars)


def _context(text: str, start: int, end: int, width: int = 40) -> str:
    return " ".join(text[max(0, start - width):min(len(text), end + width)].split())


def _glued(text: str, start: int) -> bool:
    """True when the number at `start` is part of a name (cond1000, v2, x_10): letters or an underscore directly
    before it. Letters of a control word do not count: `\\pm0.02` and `\\approx0.9` are numbers."""
    i = start - 1
    if i < 0:
        return False
    if text[i] == "_":
        return True
    if not text[i].isalpha():
        return False
    while i >= 0 and text[i].isalpha():
        i -= 1
    return not (i >= 0 and text[i] == "\\")


def _exp(m) -> int:
    return int((m.group("e1") or m.group("e2")).replace("\u2212", "-").replace(" ", ""))


def literals(text: str) -> tuple[list[dict], list[dict]]:
    """(checked numeric literals, \\rhval references) of one comment-free LaTeX source.
    A literal: {"literal", "start", "end", "value", "tol", "percent", "mults"}."""
    refs = [{"key": m.group(1).strip(), "literal": m.group(0), "start": m.start(), "end": m.end()} for m in RHVAL_RE.finditer(text)]
    masked = _blank(text, [m.span() for m in RHVAL_RE.finditer(text)] + _layout_spans(text))
    out, pos = [], 0
    while True:
        m = _NUM_RE.search(masked, pos)
        if not m:
            break
        start, end = m.start(), m.end()
        pos = end
        mant, exp = m.group("mant"), (int(m.group("exp")[1:]) if m.group("exp") else None)
        grouped = "," in mant
        digits = mant.replace("{,}", "").replace(",", "")
        if exp is None:                             # 3.2 \times 10^{-4}, and a bare 10^{-6}
            t = _TIMES_RE.match(masked, end)
            b = _BARE_POW_RE.match(masked, end) if digits == "10" else None
            if t:
                exp, end = _exp(t), t.end()
            elif b:
                if abs(_exp(b)) < 3:
                    pos = b.end()
                    continue
                digits, exp, end = "1", _exp(b), b.end()
            pos = max(pos, end)
        if _glued(masked, start):
            continue
        pct = _PCT_RE.match(masked, end)
        if pct:
            end = pct.end()
        has_point = "." in digits
        int_digits = len(digits.split(".")[0].lstrip("0")) if not has_point else len(digits.split(".")[0])
        plain_int = not has_point and exp is None and not pct
        if plain_int:
            if int_digits < 3:
                continue                            # small integers are not checked
            if not grouped and len(digits) == 4 and 1900 <= int(digits) <= 2100:
                continue                            # a year
            if start >= 2 and masked[start - 1] == "-" and masked[start - 2].isalpha():
                continue                            # CIFAR-100, ResNet-152: part of a name
        decimals = len(digits.split(".")[1]) if has_point else 0
        scale = 10.0 ** (exp or 0)
        mults = [1.0]
        nxt = masked[end:end + 2]
        if not pct and nxt[:1] in ("k", "K", "M") and not nxt[1:2].isalpha():       # 50k steps, 1.2M parameters
            mults.append(1e3 if nxt[0] in "kK" else 1e6)
        lit = {"literal": text[start:end].strip(), "start": start, "end": end, "value": float(digits) * scale,
               "tol": 0.5 * 10.0 ** (-decimals) * scale, "percent": bool(pct), "mults": mults}
        if grouped and exp is None and not has_point:   # 12,500 is one number; 100,200,300 may be a list
            lit["parts"] = [p for p in re.split(r",|\{,\}", mant) if p]
        out.append(lit)
    return out, refs


class _Index:
    """Recorded values sorted by magnitude, for range lookups."""

    def __init__(self, recs: list[dict]):
        self.recs = sorted((r for r in recs if math.isfinite(r["raw"])), key=lambda r: abs(r["raw"]))
        self.keys = [abs(r["raw"]) for r in self.recs]

    def within(self, lo: float, hi: float) -> list[dict]:
        return self.recs[bisect.bisect_left(self.keys, lo):bisect.bisect_right(self.keys, hi)]


def match(lit: dict, index: _Index) -> dict | None:
    """The recorded value a literal stands for, or None. The value matches when it lies within half a unit
    of the literal's last digit (rounding either way); a fraction may be written as a percentage."""
    best, seen = None, set()
    for mult in lit["mults"]:
        target, tol = lit["value"] * mult, lit["tol"] * mult
        fuzz = tol * 1e-9 + abs(target) * 1e-12
        for scale, form in ((1.0, None), (100.0, "percent")):
            if form and mult != 1.0:
                continue
            lo, hi = (target - tol - fuzz) / scale, (target + tol + fuzz) / scale
            for rec in index.within(max(lo, 0.0), hi):
                if form and abs(rec["raw"]) > 1.0 + 1e-9:
                    continue                        # only a fraction has a percent form
                src = rec["source"]
                seen.add(id(rec))
                stat = src.get("stat")
                rank = (TYPE_ORDER[src["type"]], 0 if form is None else 1, _STAT_ORDER.get(stat, len(_STAT_ORDER)),
                        abs(abs(rec["raw"]) * scale - target), src.get("key") or stat or "")
                if best is None or rank < best[0]:
                    best = (rank, rec, form)
    if best is None:
        return None
    src = dict(best[1]["source"])
    if best[2]:
        src["form"] = best[2]
    if len(seen) > 1:
        src["candidates"] = len(seen)           # how many recorded values the literal could stand for: the one shown is the preferred
    return src


def trace(pp: ProjectPaths) -> dict:
    """Where every reported number of the paper comes from.

    {"numbers": [{"section", "literal", "context", "source": {...}}], "untraced": [{"section", "literal", "context"}],
     "summary": {...}, "constants": [...]}"""
    recs = records(pp)
    index, vals = _Index(recs), values(pp, recs)
    numbers, untraced, files = [], [], []
    for name, path in paper_files(pp):
        text = _read_tex(name, path)
        lits, refs = literals(text)
        files.append(name)
        found = []
        for ref in refs:
            base, spec = split_key(ref["key"])
            ok = base in vals and (not spec or format_value(vals[base]["raw"], spec) is not None)
            found.append((ref["start"], ref["end"], ref["literal"], dict(vals[base]["source"]) if ok else None))
        for lit in lits:
            src = match(lit, index)
            if src is None and lit.get("parts"):    # not one number with thousands separators: perhaps a list (100,200,300)
                at, items = lit["start"], []
                for part in lit["parts"]:
                    at = text.index(part, at)
                    items += [(at, at + len(part), sub["literal"], match(sub, index)) for sub in literals(part)[0]]
                    at += len(part)
                if items and all(item[3] is not None for item in items):
                    found += items
                    continue
            found.append((lit["start"], lit["end"], lit["literal"], src))
        for start, end, literal, src in sorted(found, key=lambda f: f[0]):
            entry = {"section": name, "literal": literal, "context": _context(text, start, end)}
            if src is None:
                untraced.append(entry)
            else:
                numbers.append({**entry, "source": src})
    untraced += redefinitions(pp)
    by_type: dict[str, int] = {}
    for n in numbers:
        by_type[n["source"]["type"]] = by_type.get(n["source"]["type"], 0) + 1
    return {"numbers": numbers, "untraced": untraced, "constants": constants(pp),
            "summary": {"checked": len(numbers) + len(untraced), "traced": len(numbers), "untraced": len(untraced),
                        "by_type": dict(sorted(by_type.items())), "files": files, "ok": not untraced}}


def write_trace(pp: ProjectPaths, tr: dict) -> Path:
    out = pp.paper / TRACE_NAME
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(tr, indent=1, allow_nan=False) + "\n")
    return out


_GROUP_ARG_RE = re.compile(r"\\(?:input|include|includegraphics|rhval)\*?\s*(?:\[[^\]]*\]\s*)?\{([^{}]*)\}")


def groups_used(pp: ProjectPaths, tr: dict | None = None) -> set[str]:
    """Run groups the paper draws on: `main`, every group a traced number comes from, and every group whose
    name appears in a generated table, figure or \\rhval key the paper includes."""
    files = paper_files(pp)
    if not files:
        return set()
    groups = {str(r.get("group")) for r in registry.read_rows(pp.runs) if r.get("group") is not None}
    used = {"main"} & groups
    for n in (tr or trace(pp))["numbers"]:
        if n["source"].get("group") in groups:
            used.add(n["source"]["group"])
    args = " ".join(m.group(1) for name, p in files for m in _GROUP_ARG_RE.finditer(_read_tex(name, p)))
    for g in groups:
        if re.search(r"(?<![A-Za-z0-9])" + re.escape(g) + r"(?![A-Za-z0-9])", args) or \
                re.search(r"(?<![A-Za-z0-9])" + re.escape(slug(g)) + r"(?![A-Za-z0-9])", args):
            used.add(g)
    return used


# =============================================================================== reports
def describe(src: dict) -> str:
    """One readable line for a source."""
    t = src["type"]
    val = "" if src.get("value") is None else f" = {src['value']:.6g}"
    where = ", ".join(str(x) for x in (src.get("system"), src.get("task")) if x)
    grp = f" ({src['group']})" if src.get("group") else ""
    form = " as a percentage" if src.get("form") == "percent" else ""
    if t == "run":
        return f"run {src['run_ids'][0] if src['run_ids'] else '?'}: {src['metric']}, {where}, seed {src.get('seed')}{grp}{val}{form}"
    if t == "aggregate":
        cfg = "".join(f", {k}={v}" for k, v in (src.get("config") or {}).items())
        return f"{src['stat']} of {src['metric']}, {where}{cfg}{grp}, {len(src['run_ids'])} run(s){val}{form}"
    if t == "compare":
        return f"{src['stat']} of {src['metric']}: {src.get('ref')} vs {where}{grp}{val}{form}"
    if t == "config":
        return f"run setting {src['stat']} ({len(src['run_ids'])} run(s)){val}{form}"
    if t == "count":
        return f"count of {src['stat']}{' in ' + where if where else ''}{grp}{val}"
    return f"declared constant {src.get('name')}: {src.get('why')}{val}{form}"


def render(tr: dict, show_traced: bool = True) -> str:
    s = tr["summary"]
    out = [f"NUMBERS: {s['checked']} checked, {s['traced']} traced, {s['untraced']} untraced"
           + (" (" + ", ".join(f"{k} {v}" for k, v in s["by_type"].items()) + ")" if s["by_type"] else "")]
    if tr["untraced"]:
        out.append(f"UNTRACED ({len(tr['untraced'])}): no logged run, statistic, run setting or declared constant has this value")
        out += [f"  x {u['section']}: {u['literal']}    ... {u['context']} ..." for u in tr["untraced"]]
        out.append("  Report a result with \\rhval{<key>} (`rh values --list`) or a generated table; declare a setup fact with"
                   " `rh const add <name> <value> --why \"...\"`.")
    if show_traced and tr["numbers"]:
        out.append("TRACED:")
        out += [f"  {n['section']}: {n['literal']}  <-  {describe(n['source'])}" for n in tr["numbers"]]
    if tr["constants"]:
        out.append("DECLARED CONSTANTS (shown to the reviewers):")
        out += [f"  {c['name']} = {c['value']}: {c['why']}" for c in tr["constants"]]
    out.append("ALL NUMBERS TRACED" if s["ok"] else "NUMBERS NOT TRACED")
    return "\n".join(out)


def untraced_by_file(tr: dict, limit: int = 12) -> list[str]:
    """`<file>: a, b, c` per file, the format `rh check` and the platform have always shown."""
    per: dict[str, list[str]] = {}
    for u in tr["untraced"]:
        per.setdefault(u["section"], []).append(u["literal"])
    return [f"{name}: {', '.join(lits[:limit])}{' ...' if len(lits) > limit else ''}" for name, lits in per.items()]
