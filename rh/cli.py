"""`rh` command line. Run `rh --help`. Every subcommand is small and deterministic; the reasoning
lives in the Claude Code skills, the bookkeeping lives here."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml


from . import gitops, registry, state
from .paths import HARNESS_ROOT


class _Lazy:
    """Import an rh submodule on first use. pandas, scipy and matplotlib take seconds to import;
    bookkeeping commands (`rh phase`, `rh run`, `rh git`, `rh lit`) must not pay for them."""

    def __init__(self, name: str):
        self._name, self._mod = name, None

    def __getattr__(self, attr):
        if self._mod is None:
            import importlib
            self._mod = importlib.import_module(f"rh.{self._name}")
        return getattr(self._mod, attr)


checks, citations, figures, knowledge, lit, paper, tables, venues, verdict = (
    _Lazy(n) for n in ("checks", "citations", "figures", "knowledge", "lit", "paper", "tables", "venues", "verdict"))
numbers = _Lazy("numbers")
from .paths import PROJECTS, TEMPLATES, ProjectPaths, find_project, git_root


def _pp(args) -> ProjectPaths:
    return ProjectPaths(find_project(getattr(args, "project", None)))


def _slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:48] or "project"


def _metric_dirs(pp: ProjectPaths, higher: list[str] | None, lower: list[str] | None) -> set[str]:
    hi = set(higher or [])
    ry = yaml.safe_load(pp.research_yaml.read_text()) if pp.research_yaml.exists() else {}
    for m, spec in ((ry or {}).get("metrics") or {}).items():
        if isinstance(spec, dict) and spec.get("higher_is_better", True) or spec is None or spec is True:
            hi.add(m)
    for m in lower or []:
        hi.discard(m)
    return hi


def _all_metrics(pp: ProjectPaths) -> list[str]:
    ry = yaml.safe_load(pp.research_yaml.read_text()) if pp.research_yaml.exists() else {}
    return list(((ry or {}).get("metrics") or {}).keys())


def _ours(pp: ProjectPaths) -> str:
    ry = yaml.safe_load(pp.research_yaml.read_text()) if pp.research_yaml.exists() else {}
    return ((ry or {}).get("method") or {}).get("name", "Ours")


# ------------------------------------------------------------------ init / state
def cmd_init(a):
    slug = _slug(a.slug)
    root = Path(a.path).expanduser().resolve() if a.path else PROJECTS / slug
    if root.exists() and (root / "state.json").exists():
        raise SystemExit(f"project {slug} already exists at {root}")
    venue = venues.get(a.venue)  # fail early on an unknown venue
    pp = ProjectPaths(root)
    pp.ensure()
    paper.copy_tree_no_clobber(TEMPLATES / "project", root)
    st = state.new_state(slug, a.direction)
    st["profile"] = a.profile
    st["venue"] = venue["id"]
    if a.auto or a.profile == "quick":
        st["gates"] = []
    state.save(pp.state, st)
    ry = yaml.safe_load(pp.research_yaml.read_text())
    ry["slug"] = slug
    ry["direction"] = a.direction
    ry["profile"] = a.profile
    ry["venue"] = venue["id"]
    if a.profile == "quick":
        # a quick study is a first, small-scale look: CPU, minutes, honest about its reach
        ry["compute"] = {"gpus": 0, "max_minutes_per_run": 10, "max_total_minutes": 45}
        ry["ambition"]["target_tier"] = 2
        ry["ambition"]["gpu_hour_budget"] = 2
        ry["gates"] = []
    pp.research_yaml.write_text(yaml.safe_dump(ry, sort_keys=False, allow_unicode=True))
    print(f"created {root}")
    print(state.render(st))


def cmd_status(a):
    pp = _pp(a)
    st = state.load(pp.state)
    print(state.render(st))
    df = registry.read(pp.runs, ok_only=False)
    if not df.empty:
        ok = df[df.status == "ok"]
        print(f"\nruns: {len(ok)} ok / {len(df) - len(ok)} failed")
        summ = ok.groupby(["group", "kind", "name"]).agg(tasks=("task", "nunique"), seeds=("seed", "nunique"), runs=("run_id", "count"))
        print(summ.to_string())
    if a.json:
        print(json.dumps(st, indent=2))


def cmd_phase(a):
    pp = _pp(a)
    st = state.load(pp.state)
    state.set_phase(st, a.phase, a.status, note=a.note, artifacts=a.artifact)
    state.save(pp.state, st)
    print(state.render(st))


def cmd_decide(a):
    pp = _pp(a)
    st = state.load(pp.state)
    st["decisions"].append({"t": state.now(), "phase": a.phase, "decision": a.text})
    state.save(pp.state, st)
    print(f"recorded decision #{len(st['decisions'])}")


def cmd_next(a):
    pp = _pp(a)
    st = state.load(pp.state)
    print(state.next_phase(st) or "done")


# ------------------------------------------------------------------ registry
def cmd_log(a):
    pp = _pp(a)
    if a.from_run:
        return _log_copy(pp, a)
    metrics = registry.parse_metric_args(a.metric or [])
    if a.metrics_file:
        metrics.update(registry.load_metrics_file(Path(a.metrics_file)))
    if not metrics:
        raise SystemExit("no metrics given (use --metric k=v or --metrics-file)")
    cfg = _load_config(a.config)
    # hand_logged: the metrics were typed, not read from a command's output. `rh check` refuses such
    # a row in any group a paper uses, whatever --command says.
    row = registry.make_row(a.kind, a.name, a.group, a.task, a.seed, metrics, config=cfg,
                            tags=a.tag, note=a.note or "",
                            provenance={"command": a.command or "", "log": a.log or "", "hand_logged": True})
    registry.append(pp.runs, row)
    print(f"logged {row['run_id']} {a.kind}/{a.name} {a.task} seed={a.seed} {metrics}")
    print("note: hand-logged (no run behind it). A paper may only report numbers from `rh run` rows.")


def _log_copy(pp: ProjectPaths, a):
    """`rh log --from-run <id> --group <g>`: the same run, listed in another group (the method's rows in an
    ablation table). Metrics, config and provenance are copied from the registry, never typed."""
    if a.metric or a.metrics_file or a.command or a.log:
        raise SystemExit("--from-run copies a logged run: do not pass --metric, --metrics-file, --command or --log")
    src = next((r for r in registry.read_rows(pp.runs) if r.get("run_id") == a.from_run), None)
    if src is None or src.get("status") != "ok":
        raise SystemExit(f"no ok run {a.from_run!r} in the registry")
    if (src["name"], src["task"], int(src["seed"])) != (a.name, a.task, a.seed):
        raise SystemExit(f"run {a.from_run} is {src['name']!r} on {src['task']!r}, seed {src['seed']}: a copy keeps the system, task and seed")
    row = registry.make_row(a.kind, a.name, a.group, a.task, a.seed, dict(src["metrics"]), config=src.get("config"),
                            tags=a.tag, note=(f"copied from run {a.from_run}" + (f" | {a.note}" if a.note else "")),
                            provenance={**(src.get("provenance") or {}), "copied_from": a.from_run})
    registry.append(pp.runs, row)
    print(f"logged {row['run_id']} {a.kind}/{a.name} {a.task} seed={a.seed} in group {a.group}: copy of run {a.from_run}")


def _load_config(c):
    if not c:
        return {}
    p = Path(c)
    if p.exists():
        txt = p.read_text()
        try:
            return yaml.safe_load(txt) if p.suffix in (".yml", ".yaml") else json.loads(txt)
        except Exception:
            return {"config_path": str(p)}
    try:
        return json.loads(c)
    except Exception:
        return {"config": c}


def cmd_run(a):
    pp = _pp(a)
    cmd = a.cmd
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        raise SystemExit("usage: rh run [opts] -- <command ...>")
    mf = Path(a.metrics_file) if a.metrics_file else None
    if mf and mf.exists() and not a.keep_metrics:
        mf.unlink()  # never read a stale metrics file
    row = registry.run_and_log(pp.runs, pp.logs, cmd, kind=a.kind, name=a.name, group=a.group,
                               task=a.task, seed=a.seed, metrics_file=mf,
                               cwd=Path(a.cwd) if a.cwd else None, config=_load_config(a.config),
                               tags=a.tag, note=a.note or "", timeout=a.timeout, project_root=pp.root)
    status = row["status"]
    log = registry.resolve_path(pp.root, row["provenance"]["log"])
    print(f"[{status}] {row['run_id']} {a.kind}/{a.name} {a.task} seed={a.seed} "
          f"{row['metrics']} ({row['provenance']['duration_s']}s) log={log}")
    if status != "ok":
        print("--- tail of log ---")
        print("\n".join(log.read_text(errors="ignore").splitlines()[-30:]))
        sys.exit(1)


def cmd_runs(a):
    pp = _pp(a)
    df = registry.read(pp.runs, ok_only=not a.all)
    if df.empty:
        print("no runs")
        return
    if a.group:
        df = df[df.group == a.group]
    cols = ["run_id", "status", "kind", "group", "name", "task", "seed", "metrics"]
    print(df[cols].to_string(index=False))


def cmd_agg(a):
    pp = _pp(a)
    from .stats import aggregate
    long = registry.long_metrics(registry.read(pp.runs))
    if a.group:
        long = long[long.group == a.group]
    agg = aggregate(long)
    if agg.empty:
        print("no data")
        return
    print(agg.drop(columns=["seeds"]).to_string(index=False, float_format=lambda x: f"{x:.4g}"))


def cmd_compare(a):
    pp = _pp(a)
    from .stats import compare
    long = registry.long_metrics(registry.read(pp.runs))
    ref = a.ref or _ours(pp)
    df = compare(long, ref, a.group, a.metric, a.task)
    if df.empty:
        print("nothing to compare")
        return
    print(df.to_string(index=False, float_format=lambda x: f"{x:.4g}"))
    out = pp.tables / f"compare_{a.group}_{a.metric}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    print(f"wrote {out}")


# ------------------------------------------------------------------ tables / figures
def cmd_table(a):
    pp = _pp(a)
    long = registry.long_metrics(registry.read(pp.runs))
    metrics = a.metrics.split(",") if a.metrics else _all_metrics(pp) or sorted(set(long.metric))
    hi = _metric_dirs(pp, a.higher.split(",") if a.higher else None, a.lower.split(",") if a.lower else None)
    if not a.higher and not a.lower and not _all_metrics(pp):
        hi = set(metrics)  # default: higher is better
    built = tables.build(long, a.group, metrics, hi, order=a.order.split(",") if a.order else None,
                         prec=a.prec, ours=_ours(pp))
    md, tex, csv = tables.write(pp.tables, a.group, built)
    print(built["md"])
    print(f"\nwrote {md}\n      {tex}\n      {csv}")


def cmd_fig(a):
    pp = _pp(a)
    long = registry.long_metrics(registry.read(pp.runs))
    ours = a.ours or _ours(pp)
    if a.kind == "bars":
        paths = figures.bars(long, a.group, a.metric, pp.figures, ours=ours,
                             order=a.order.split(",") if a.order else None, ylabel=a.ylabel, name=a.name,
                             width_in=figures.IEEE_FULL_W if a.wide else figures.IEEE_COL_W)
    elif a.kind == "ablation":
        hi = a.metric in _metric_dirs(pp, None, None) if _all_metrics(pp) else not a.lower_is_better
        paths = figures.ablation(long, a.group, a.metric, pp.figures, full_name=ours, task=a.task,
                                 higher=hi, name=a.name)
    elif a.kind == "curves":
        paths = figures.curves(a.glob, pp.figures, x=a.x, y=a.y, smooth=a.smooth, ours=ours,
                               xlabel=a.xlabel, ylabel=a.ylabel, name=a.name or "curves",
                               width_in=figures.IEEE_FULL_W if a.wide else figures.IEEE_COL_W)
    elif a.kind == "sweep":
        df = registry.read(pp.runs)
        df = df[df.group == a.group].copy()
        df["param"] = df.config.map(lambda c: c.get(a.param) if isinstance(c, dict) else None)
        long = registry.long_metrics(df)
        long = long.merge(df[["run_id", "param"]], on="run_id")
        paths = figures.sweep(long, a.group, a.metric, a.param, pp.figures, ours=ours, name=a.name, logx=a.logx)
    for p in paths:
        print(f"wrote {p}")


# ------------------------------------------------------------------ literature
def cmd_lit(a):
    pp = _pp(a)
    if a.lit_cmd == "search":
        items = []
        srcs = a.source.split(",")
        if "library" in srcs:  # the platform's own published papers come first
            try:
                own = lit.library_search(a.query, min(a.limit, 10))
                items += own
                if own:
                    print(f"({len(own)} match(es) in the internal library)", file=sys.stderr)
            except Exception as e:
                print(f"(internal library not reachable: {e})", file=sys.stderr)
        if "arxiv" in srcs:
            try:
                items += lit.arxiv_search(a.query, a.limit, a.since)
            except Exception as e:
                print(f"(arxiv failed: {e})", file=sys.stderr)
        if "s2" in srcs:
            try:
                items += lit.s2_search(a.query, a.limit, a.since)
            except Exception as e:  # S2 is flaky without a key
                print(f"(semantic scholar failed: {e})", file=sys.stderr)
        if "openalex" in srcs:
            try:
                items += lit.openalex_search(a.query, a.limit, a.since)
            except Exception as e:
                print(f"(openalex failed: {e})", file=sys.stderr)
        if "openreview" in srcs:
            try:
                items += lit.openreview_search(a.query, a.limit, a.since)
            except Exception as e:
                print(f"(openreview failed: {e})", file=sys.stderr)
        items = lit.dedup(items)
        items.sort(key=lambda d: (d.get("source") != "library", -(d.get("citations") or 0), -(d.get("year") or 0)))
        n = lit.save_candidates(pp.literature / "candidates.jsonl", items, a.query)
        for it in items:
            cit = f"{it['citations']:>5}" if it.get("citations") is not None else "    ?"
            # the id column holds what `rh lit cite` accepts: an arXiv id. A library paper has none (its id is shown in the venue column).
            ax = it.get("arxiv") or (it["id"] if it["source"] == "arxiv" else "")
            venue = f"library {it['id']}" if it["source"] == "library" else (it.get("venue") or "")[:25]
            print(f"{it.get('year')}  {cit}  {ax:<12} {(it.get('title') or '')[:90]}  [{venue}]")
        print(f"\n{n} candidates appended to {pp.literature / 'candidates.jsonl'}")
    elif a.lit_cmd == "citations":
        items = lit.s2_citations(a.arxiv_id, a.limit, a.since)
        lit.save_candidates(pp.literature / "candidates.jsonl", items, f"citations:{a.arxiv_id}")
        for it in items:
            print(f"{it.get('year')}  {(it.get('citations') or 0):>5}  {(it.get('arxiv') or ''):<12} {(it.get('title') or '')[:90]}  [{(it.get('venue') or '')[:25]}]")
    elif a.lit_cmd == "repos":
        items = lit.github_repos(a.query, a.limit, a.since, a.min_stars)
        lit.save_candidates(pp.literature / "repos.jsonl", items, a.query)
        for it in items:
            flag = " ARCHIVED" if it["archived"] else ""
            print(f"{it['stars']:>6}  pushed {it['pushed']}  {it['full_name']:<45} {it['language'] or '':<8} {it['license'] or '':<10}{flag}\n        {it['description'][:110]}")
    elif a.lit_cmd == "cite":
        entries, failed = [], 0
        for ident in a.ids:
            try:
                b = lit.bibtex_for(ident)
                if b:
                    entries.append(b)
                else:
                    failed += 1
                    print(f"failed {ident}: no record found", file=sys.stderr)
            except Exception as e:
                failed += 1
                print(f"failed {ident}: {e}", file=sys.stderr)
        present: dict = {}
        added = lit.add_bib(pp.paper / "refs.bib", entries, present) if entries else []
        print(f"added keys: {added}" if added else "nothing added (already present or failed)")
        for ident, key in present.items():          # so nobody has to guess a key: generated keys can carry a suffix
            print(f"already in the bibliography: {ident} is \\cite{{{key}}}")
        if failed:
            sys.exit(1)
    elif a.lit_cmd == "verify":
        report = citations.verify_paper(pp.paper)
        print(citations.render(report))
        print(f"\nwrote {pp.paper / 'citations.json'}")
        sys.exit(0 if report["summary"]["ok"] else 1)


# ------------------------------------------------------------------ paper / thesis / check
def cmd_paper(a):
    pp = _pp(a)
    if a.paper_cmd == "init":
        st = state.load(pp.state) if pp.state.exists() else {}
        venue = venues.get(a.venue or st.get("venue"))
        made = paper.paper_init(pp.paper, venue["id"])
        print(f"created {len(made)} files under {pp.paper} (venue template: {venue['id']})")
    elif a.paper_cmd == "venues":
        print(venues.render())
    elif a.paper_cmd == "sync":
        copied = paper.sync(pp.tables, pp.figures, pp.paper)
        print("\n".join(str(c) for c in copied) or "nothing to sync (no tables/figures yet)")
    elif a.paper_cmd == "build":
        numbers.ensure_values_input(pp.paper / a.main)      # a paper created before \rhval existed
        paper.sync(pp.tables, pp.figures, pp.paper)         # tables, figures and generated/values.tex (the \rhval macros)
        rc, summary = paper.build(pp.paper, a.main)
        print(summary)
        pdf = pp.paper / (Path(a.main).stem + ".pdf")
        print(f"\n{'BUILD OK' if rc == 0 else 'BUILD FAILED'}  {pdf if pdf.exists() else ''}")
        sys.exit(rc)


def cmd_thesis(a):
    pp = _pp(a)
    made = paper.thesis_init(pp.thesis)
    print(f"created {len(made)} files under {pp.thesis}")


def cmd_know(a):
    if a.know_cmd == "list":
        print(knowledge.render_list())
    elif a.know_cmd == "show":
        print(knowledge.render_field(a.field, a.subfield))
    elif a.know_cmd == "route":
        for score, fid, sid in knowledge.route(a.seed)[: a.top]:
            print(f"{score:>5.1f}  {fid}{'/' + sid if sid else ''}")
    elif a.know_cmd == "json":
        print(json.dumps(knowledge.load_all(), indent=2))


def cmd_check(a):
    pp = _pp(a)
    fails, warns = checks.run(pp, min_seeds=a.min_seeds, profile=a.profile)
    print(checks.render(fails, warns))
    sys.exit(1 if fails else 0)


def cmd_numbers(a):
    """Trace every reported number of the paper to the registry; exit 1 when one cannot be traced."""
    pp = _pp(a)
    tr = numbers.trace(pp)
    out = numbers.write_trace(pp, tr)
    if a.json:
        print(json.dumps(tr, indent=1))
    else:
        print(numbers.render(tr, show_traced=not a.quiet))
        print(f"\nwrote {out}")
    sys.exit(0 if tr["summary"]["ok"] else 1)


def cmd_values(a):
    """Write paper/generated/values.tex (the \\rhval macros), or list the keys."""
    pp = _pp(a)
    if a.list:
        vals = numbers.values(pp)
        keys = [k for k in vals if not a.group or vals[k]["source"].get("group") == a.group]
        keys.sort(key=lambda k: (k.startswith("run/"), k))     # single runs last
        for k in keys:
            print(f"{k:<72} {vals[k]['text']}")
        print(f"\n{len(keys)} keys. In the paper: \\rhval{{<key>}}. Other formats: <key>:2 (two decimals), <key>:pct1 (times 100, "
              "one decimal), <key>:sci2.")
        return
    out = numbers.write_values(pp)
    print(f"wrote {out} ({len(numbers.values(pp))} keys)")


def cmd_const(a):
    pp = _pp(a)
    if a.const_cmd == "add":
        c = numbers.add_constant(pp, a.name, a.value, a.why)
        print(f"constant {c['name']} = {c['value']}: {c['why']}")
        print("A constant is a fact of the setup (a size, a step count, a physical constant), never a result; the reviewers see this list.")
    else:
        consts = numbers.constants(pp)
        for c in consts:
            print(f"{c['name']} = {c['value']}: {c['why']}")
        if not consts:
            print("no constants declared")


def cmd_baseline(a):
    """Scaffold baselines/<name>/ with baseline.yaml + run.sh + adapter.py."""
    pp = _pp(a)
    d = pp.baselines / _slug(a.name)
    if d.exists():
        raise SystemExit(f"{d} exists")
    d.mkdir(parents=True)
    (d / "baseline.yaml").write_text(yaml.safe_dump({
        "name": a.name, "repo": a.repo or "", "commit": "", "paper": a.paper or "", "year": a.year or None,
        "venue": "", "why_this_baseline": "", "official_code": True, "reported_numbers": {},
        "setup": ["# commands that create the env, e.g. uv venv .venv && uv pip install -r requirements.txt"],
        "run": "bash run.sh $TASK $SEED $RH_METRICS_FILE",
        "notes": "",
    }, sort_keys=False))
    (d / "run.sh").write_text("#!/usr/bin/env bash\n# usage: run.sh <task> <seed> <metrics_json_out>\n"
                              "set -euo pipefail\nTASK=$1; SEED=$2; OUT=$3\ncd \"$(dirname \"$0\")/repo\"\n"
                              "# TODO: activate env and launch the baseline with $TASK and $SEED\n"
                              "# then write metrics with: python ../adapter.py <raw_output> \"$OUT\"\n")
    (d / "adapter.py").write_text('"""Convert this baseline\'s raw output into the flat metrics JSON rh expects.\n'
                                  'usage: adapter.py <raw_output_path> <metrics_json_out>\n"""\n'
                                  "import json, sys\nraw, out = sys.argv[1], sys.argv[2]\n"
                                  "metrics = {}\n# TODO: parse `raw` and fill metrics with the SAME metric names as research.yaml\n"
                                  "json.dump(metrics, open(out, 'w'), indent=2)\n")
    (d / "run.sh").chmod(0o755)
    print(f"scaffolded {d}")


# ------------------------------------------------------------------ loop / improve
def cmd_verdict(a):
    pp = _pp(a)
    res = verdict.compute(pp)
    out = verdict.write(pp, res)
    print(verdict.render(res))
    print(f"\nwrote {out}")
    if a.json:
        print(json.dumps({k: v for k, v in res.items() if k != "ambition"}, default=str, indent=2))
    sys.exit(0 if res["tier"] >= res["target_tier"] else 2)


def cmd_iter(a):
    pp = _pp(a)
    st = state.load(pp.state)
    its = st.setdefault("iterations", [])
    itdir = pp.root / "iterations"
    itdir.mkdir(exist_ok=True)
    if a.iter_cmd == "new":
        n = len(its) + 1
        res = verdict.compute(pp)
        it = {"n": n, "t": state.now(), "hypothesis": a.hypothesis, "prediction": a.prediction or "",
              "move": a.move or "", "tier_before": res["tier"], "tier_after": None, "outcome": None, "note": ""}
        its.append(it)
        f = itdir / f"{n:03d}.md"
        f.write_text(f"""# Iteration {n:03d}

- started: {it['t']}
- tier before: {res['tier']} ({verdict.TIER_NAMES[res['tier']]}) / target {res['target_tier']}
- move type: {a.move or ''}

## Diagnosis (what the data says is limiting us)

## Hypothesis
{a.hypothesis}

## Pre-registered prediction (write BEFORE running)
{a.prediction or ''}

## Change (config/code diff summary, variant name, groups)

## Validation result (validation split / primary task only)

## Decision
<!-- promote | discard | pivot ; then `rh iter close {n} --outcome ...` -->
""")
        state.save(pp.state, st)
        print(f"iteration {n:03d} opened -> {f}")
    elif a.iter_cmd == "close":
        it = next((x for x in its if x["n"] == a.n), None)
        if not it:
            raise SystemExit(f"no iteration {a.n}")
        res = verdict.compute(pp)
        it.update({"outcome": a.outcome, "note": a.note or "", "tier_after": res["tier"], "closed": state.now()})
        state.save(pp.state, st)
        f = itdir / f"{a.n:03d}.md"
        if f.exists():
            f.write_text(f.read_text() + f"\n\n**Closed {it['closed']}: {a.outcome}** — tier {it['tier_before']} -> {res['tier']}. {a.note or ''}\n")
        print(f"iteration {a.n:03d} closed: {a.outcome}; tier {it['tier_before']} -> {res['tier']}")
    else:  # list
        if not its:
            print("no iterations yet")
            return
        for it in its:
            print(f"#{it['n']:03d} {it['t'][:16]} [{it.get('move') or '-':<10}] {it.get('outcome') or 'open':<9} "
                  f"tier {it['tier_before']}->{it.get('tier_after') if it.get('tier_after') is not None else '?'}  {it['hypothesis'][:80]}")
        outs = [it.get("outcome") for it in its]
        streak = 0
        for o in reversed(outs):
            if o in ("no_change", "worse", "failed"):
                streak += 1
            elif o is None:
                continue
            else:
                break
        print(f"\nconsecutive non-improving iterations: {streak}")


def cmd_climb(a):
    from . import climb
    pp = _pp(a)
    if a.climb_cmd == "init":
        cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
        ry = yaml.safe_load(pp.research_yaml.read_text()) if pp.research_yaml.exists() else {}
        hi = _metric_dirs(pp, None, None)
        seeds = [int(s) for s in a.seeds.split(",")] if a.seeds else [int(s) for s in (ry.get("seeds") or [0, 1, 2])[:3]]
        st = climb.init(pp, command=cmd, metric=a.metric, task=a.task, seeds=seeds, name=a.name or _ours(pp),
                        higher_is_better=bool(a.higher) or (not a.lower and (a.metric in hi or a.metric not in _all_metrics(pp))),
                        lock=a.lock or [], scope=a.scope.split(",") if a.scope else None, max_rounds=a.rounds,
                        max_minutes=a.minutes, patience=a.patience, min_delta=a.min_delta, target=a.target,
                        run_timeout_s=a.timeout)
        print(climb.render(st))
    elif a.climb_cmd == "try":
        try:
            st, rd = climb.try_round(pp, a.change)
        except climb.Stopped as e:
            print(f"STOP: {e}. No round was run; `rh climb revert` drops an unscored change, then `rh climb freeze`")
            sys.exit(climb.STOP_EXIT)
        vs = rd["vs"]
        verdict_ = "KEPT (new champion)" if rd["kept"] else ("FAILED, reverted" if not rd["ok"] else "REVERTED (no gain)")
        print(f"round {rd['n']}: {verdict_}; score {rd['score']} vs champion round {vs['round']} {vs['score']}")
        why = climb.stop_reason(st)
        if why:
            print(f"STOP: {why}; next: `rh climb freeze`")
            sys.exit(climb.STOP_EXIT)
    elif a.climb_cmd == "revert":
        files = climb.revert(pp)
        print("restored from the champion: " + (", ".join(files) if files else "nothing to restore"))
    elif a.climb_cmd == "freeze":
        print(climb.render(climb.freeze(pp)))
    else:
        print(climb.render(climb.load(pp)))


def cmd_swarm(a):
    from . import swarm
    pp = _pp(a)
    if a.swarm_cmd == "init":
        cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
        ry = yaml.safe_load(pp.research_yaml.read_text()) if pp.research_yaml.exists() else {}
        hi = _metric_dirs(pp, None, None)
        seeds = [int(s) for s in a.seeds.split(",")] if a.seeds else [int(s) for s in (ry.get("seeds") or [0, 1, 2])[:3]]
        biases = None
        if a.biases:
            pool = {b["key"]: b for b in swarm.BIASES}
            biases = [pool[k] for k in a.biases.split(",") if k in pool] or None
        st = swarm.init(pp, command=cmd, metric=a.metric, task=a.task, seeds=seeds, name=a.name or _ours(pp),
                        higher_is_better=bool(a.higher) or (not a.lower and (a.metric in hi or a.metric not in _all_metrics(pp))),
                        lock=a.lock or [], scope=a.scope.split(",") if a.scope else None, agents=a.agents, biases=biases,
                        max_rounds=a.rounds, max_minutes=a.minutes, max_parallel=a.parallel, floor=a.floor, follow=a.follow,
                        min_delta=a.min_delta, target=a.target, run_timeout_s=a.timeout)
        print(swarm.render(st))
    elif a.swarm_cmd == "plan":
        try:
            jobs = swarm.plan(pp, a.k)
        except swarm.Stopped as e:
            print(f"STOP: {e}; next: `rh swarm freeze`")
            sys.exit(swarm.STOP_EXIT)
        print(json.dumps(jobs, indent=2))
    elif a.swarm_cmd == "finish":
        nd = swarm.finish(pp, a.node, a.change, family=a.family)
        verdict_ = ("KEPT" + (" (new best of the swarm)" if nd.get("breakthrough") else "")) if nd["kept"] else \
            ("FAILED, reverted" if not nd.get("ok") else "REVERTED (no gain over the agent's best)")
        print(f"{nd['id']} ({nd['agent']}): {verdict_}; score {nd.get('score')}" + (f"; {nd['note']}" if nd.get("note") else ""))
    elif a.swarm_cmd == "steer":
        print(json.dumps(swarm.steer(pp, a.node, a.text, a.action), indent=2))
    elif a.swarm_cmd == "freeze":
        st = swarm.freeze(pp)
        swarm.cleanup(pp)
        print(swarm.render(st))
    elif a.swarm_cmd == "discard":
        print(swarm.discard(pp, a.why))
    elif a.swarm_cmd == "abandon":
        gone = swarm.abandon_running(pp, a.node)
        print("closed interrupted round(s): " + (", ".join(gone) if gone else "none"))
    elif a.swarm_cmd == "digest":
        st = swarm.load(pp)
        print(swarm.digest(swarm._validate(st)) if st else "no swarm in this study")
    else:
        st = swarm.load(pp)
        print(swarm.render(swarm._validate(st) if st else None))


def cmd_supersede(a):
    pp = _pp(a)
    row = registry.supersede(pp.runs, group=a.group, name=a.name, note=a.note or "", tag=a.tag)
    print(f"appended control row {row['run_id']}: earlier ok rows for ({a.group}, {a.name}{', tag=' + a.tag if a.tag else ''}) are now superseded")


def cmd_jobs(a):
    pp = _pp(a)
    js = registry.jobs(pp.runs, pp.logs)
    if not js:
        print("no runs in flight")
        return
    for j in js:
        stale = "  (no output for a while — check it)" if j["last_write_min"] > 30 else ""
        print(f"{j['running_min']:>7.1f} min  {j['name']}{stale}\n           {j['command'][:120]}")
    if a.json:
        print(json.dumps(js, indent=2))


def cmd_budget(a):
    pp = _pp(a)
    ry = verdict.load_manifest(pp)
    amb = verdict.ambition(ry)
    used = registry.gpu_hours(pp.runs)
    st = state.load(pp.state)
    its = st.get("iterations", [])
    print(f"gpu-hours used: {used:.1f} / {amb['gpu_hour_budget']:.0f}")
    print(f"iterations: {len(its)} / {amb['max_iterations']}")
    streak = 0
    for it in reversed(its):
        if it.get("outcome") in ("no_change", "worse", "failed"):
            streak += 1
        elif it.get("outcome") is None:
            continue
        else:
            break
    print(f"non-improving streak: {streak} / patience {amb['patience']}")
    exhausted = used >= amb["gpu_hour_budget"] or len(its) >= amb["max_iterations"]
    print("BUDGET EXHAUSTED" if exhausted else ("PATIENCE EXHAUSTED (pivot required)" if streak >= amb["patience"] else "budget ok"))
    sys.exit(3 if exhausted else 0)


def cmd_tick(a):
    """One orchestrator heartbeat: record the tick and print a compact machine-readable brief."""
    pp = _pp(a)
    st = state.tick(state.load(pp.state))
    if a.stop:
        st["loop"]["stop_reason"] = a.stop
    state.save(pp.state, st)
    js = registry.jobs(pp.runs, pp.logs)
    ry = verdict.load_manifest(pp)
    amb = verdict.ambition(ry)
    brief = {"tick": st["loop"]["ticks"], "next_phase": state.next_phase(st),
             "jobs_in_flight": len(js), "oldest_job_min": max([j["running_min"] for j in js], default=0),
             "max_hours_per_run": (ry.get("compute") or {}).get("max_hours_per_run"),
             "gpu_hours_used": round(registry.gpu_hours(pp.runs), 1), "gpu_hour_budget": amb["gpu_hour_budget"],
             "iterations": len(st.get("iterations", [])), "max_iterations": amb["max_iterations"],
             "gates": st.get("gates", []), "stop_reason": st["loop"].get("stop_reason")}
    if pp.runs.exists() and (pp.results / "VERDICT.md").exists():
        first = (pp.results / "VERDICT.md").read_text().splitlines()[0]
        brief["verdict"] = first.replace("# Verdict: ", "")
    print(json.dumps(brief, indent=2))


def cmd_reopen(a):
    pp = _pp(a)
    st = state.reopen(state.load(pp.state), a.phase)
    state.save(pp.state, st)
    print(state.render(st))


# ------------------------------------------------------------------ git
def _git_cwd(a) -> Path:
    """Standalone projects are their own repository; projects under projects/ live in the harness repo."""
    try:
        return git_root(find_project(getattr(a, "project", None)))
    except SystemExit:
        return HARNESS_ROOT


def cmd_git(a):
    cwd = _git_cwd(a)
    if a.git_cmd == "init":
        info = gitops.init(cwd, remote=a.remote, create=a.create, private=not a.public)
        print(json.dumps(info, indent=2))
    elif a.git_cmd == "guard":
        bad = gitops.guard(a.msg)
        print("forbidden: " + ", ".join(bad) if bad else "ok")
        sys.exit(1 if bad else 0)
    elif a.git_cmd == "commit":
        out = gitops.commit(cwd, a.message, paths=a.paths or None, push=a.push)
        print(json.dumps(out, indent=2))
        if a.push and not out.get("pushed") and out.get("committed"):
            sys.exit(4)
    elif a.git_cmd == "push":
        out = gitops.push_current(cwd)
        print(json.dumps(out, indent=2))
        sys.exit(0 if out.get("pushed") else 4)
    elif a.git_cmd == "status":
        print(gitops.status(cwd))


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rh", description=__doc__)
    p.add_argument("--project", "-p", help="project slug or path (default: inferred)")
    sp = p.add_subparsers(dest="cmd", required=True)

    s = sp.add_parser("init", help="create a project"); s.add_argument("slug"); s.add_argument("--direction", required=True)
    s.add_argument("--auto", action="store_true", help="no user gates; orchestrator runs all phases unattended")
    s.add_argument("--path", help="create a standalone project in this directory (its own repository) instead of projects/<slug>")
    s.add_argument("--profile", choices=["full", "quick"], default="full", help="quick: small-scale CPU study, no gates, relaxed baseline bookkeeping")
    s.add_argument("--venue", default=None, help="paper template id (see `rh paper venues`); default ieee-icra"); s.set_defaults(fn=cmd_init)
    s = sp.add_parser("status", help="phase status + run summary"); s.add_argument("--json", action="store_true"); s.set_defaults(fn=cmd_status)
    s = sp.add_parser("next", help="print next incomplete phase"); s.set_defaults(fn=cmd_next)
    s = sp.add_parser("phase", help="set phase status"); s.add_argument("phase", choices=state.PHASE_NAMES)
    s.add_argument("status", choices=state.STATUSES); s.add_argument("--note"); s.add_argument("--artifact", action="append"); s.set_defaults(fn=cmd_phase)
    s = sp.add_parser("decide", help="record a consequential decision"); s.add_argument("phase"); s.add_argument("text"); s.set_defaults(fn=cmd_decide)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--kind", choices=registry.KINDS, required=True)
    common.add_argument("--name", required=True, help="system display name, e.g. 'Ours', 'MAPPO', 'Ours w/o gate'")
    common.add_argument("--group", default="main", help="table group: main, abl_<x>, sweep_<x>, ...")
    common.add_argument("--task", required=True)
    common.add_argument("--seed", type=int, required=True)
    common.add_argument("--config", help="config file path or JSON string")
    common.add_argument("--tag", action="append"); common.add_argument("--note")
    s = sp.add_parser("log", parents=[common], help="log an already-known result")
    s.add_argument("--metric", action="append", help="name=value (repeatable)"); s.add_argument("--metrics-file")
    s.add_argument("--command"); s.add_argument("--log")
    s.add_argument("--from-run", help="copy a logged run (same system, task, seed) into --group instead of typing metrics"); s.set_defaults(fn=cmd_log)
    s = sp.add_parser("run", parents=[common], help="run a command, capture log, log metrics from --metrics-file")
    s.add_argument("--metrics-file", help="JSON/CSV the command writes; also exported as $RH_METRICS_FILE")
    s.add_argument("--keep-metrics", action="store_true", help="do not delete a pre-existing metrics file")
    s.add_argument("--cwd"); s.add_argument("--timeout", type=float)
    s.add_argument("cmd", nargs=argparse.REMAINDER); s.set_defaults(fn=cmd_run)
    s = sp.add_parser("runs", help="list runs"); s.add_argument("--group"); s.add_argument("--all", action="store_true"); s.set_defaults(fn=cmd_runs)
    s = sp.add_parser("agg", help="aggregate over seeds"); s.add_argument("--group"); s.set_defaults(fn=cmd_agg)
    s = sp.add_parser("compare", help="significance vs reference system"); s.add_argument("--group", default="main")
    s.add_argument("--metric", required=True); s.add_argument("--ref"); s.add_argument("--task"); s.set_defaults(fn=cmd_compare)

    s = sp.add_parser("table", help="build md+tex table for a group"); s.add_argument("--group", default="main")
    s.add_argument("--metrics", help="comma list (default: research.yaml metrics)"); s.add_argument("--higher"); s.add_argument("--lower")
    s.add_argument("--order", help="comma list of system names, top to bottom"); s.add_argument("--prec", type=int, default=2); s.set_defaults(fn=cmd_table)

    s = sp.add_parser("fig", help="make a figure"); s.add_argument("kind", choices=["bars", "ablation", "curves", "sweep"])
    s.add_argument("--group", default="main"); s.add_argument("--metric"); s.add_argument("--task"); s.add_argument("--param")
    s.add_argument("--glob"); s.add_argument("--x", default="step"); s.add_argument("--y", default="value"); s.add_argument("--smooth", type=int, default=1)
    s.add_argument("--order"); s.add_argument("--ours"); s.add_argument("--name"); s.add_argument("--xlabel"); s.add_argument("--ylabel")
    s.add_argument("--wide", action="store_true", help="double-column width"); s.add_argument("--logx", action="store_true")
    s.add_argument("--lower-is-better", action="store_true"); s.set_defaults(fn=cmd_fig)

    s = sp.add_parser("lit", help="literature / repo discovery"); ls = s.add_subparsers(dest="lit_cmd", required=True)
    q = ls.add_parser("search"); q.add_argument("query"); q.add_argument("--since", type=int); q.add_argument("--limit", type=int, default=25)
    q.add_argument("--source", default="library,arxiv,s2,openalex,openreview", help="comma list of library,arxiv,s2,openalex,openreview")
    q = ls.add_parser("citations"); q.add_argument("arxiv_id"); q.add_argument("--since", type=int); q.add_argument("--limit", type=int, default=50)
    q = ls.add_parser("repos"); q.add_argument("query"); q.add_argument("--since", type=int); q.add_argument("--limit", type=int, default=20); q.add_argument("--min-stars", type=int, default=5)
    q = ls.add_parser("cite"); q.add_argument("ids", nargs="+")
    ls.add_parser("verify", help="check every refs.bib entry resolves to a real paper; writes paper/citations.json")
    s.set_defaults(fn=cmd_lit)

    s = sp.add_parser("know", help="curated registry of standard datasets, benchmarks, simulators and baselines by field")
    ks = s.add_subparsers(dest="know_cmd", required=True)
    ks.add_parser("list"); ks.add_parser("json")
    q = ks.add_parser("show"); q.add_argument("field"); q.add_argument("subfield", nargs="?")
    q = ks.add_parser("route", help="rank fields/subfields for a research seed"); q.add_argument("seed"); q.add_argument("--top", type=int, default=5)
    s.set_defaults(fn=cmd_know)

    s = sp.add_parser("baseline", help="scaffold a baseline directory"); s.add_argument("name"); s.add_argument("--repo"); s.add_argument("--paper"); s.add_argument("--year", type=int); s.set_defaults(fn=cmd_baseline)
    s = sp.add_parser("paper", help="paper: init | sync | build | venues"); s.add_argument("paper_cmd", choices=["init", "sync", "build", "venues"]); s.add_argument("--main", default="main.tex")
    s.add_argument("--venue", help="template id for init (default: the project's venue, else ieee-icra)"); s.set_defaults(fn=cmd_paper)
    s = sp.add_parser("thesis", help="scaffold thesis document"); s.set_defaults(fn=cmd_thesis)
    s = sp.add_parser("verdict", help="ambition-ladder tier from the registry; exit 0 if target reached else 2"); s.add_argument("--json", action="store_true"); s.set_defaults(fn=cmd_verdict)
    s = sp.add_parser("iter", help="improve-phase iterations: new | close | list"); its = s.add_subparsers(dest="iter_cmd", required=True)
    q = its.add_parser("new"); q.add_argument("hypothesis"); q.add_argument("--prediction"); q.add_argument("--move", help="mechanism|regime|theory|efficiency|scale|combine|tune|pivot")
    q = its.add_parser("close"); q.add_argument("n", type=int); q.add_argument("--outcome", required=True, choices=["improved", "no_change", "worse", "failed", "pivot"]); q.add_argument("--note")
    its.add_parser("list"); s.set_defaults(fn=cmd_iter)
    s = sp.add_parser("climb", help="hillclimb the method on the validation split: init | try | freeze | status")
    cs = s.add_subparsers(dest="climb_cmd", required=True)
    q = cs.add_parser("init", help="lock the test split, score the current code (round 0); command after --, with {seed} and {out}")
    q.add_argument("--metric", required=True); q.add_argument("--task", required=True); q.add_argument("--seeds", help="e.g. 0,1,2")
    q.add_argument("--name", help="system name (default: method.name)"); q.add_argument("--lock", nargs="+", help="files that define the test split")
    q.add_argument("--scope", help="comma list of paths a round may change and a revert restores (default method,experiments/configs)")
    q.add_argument("--rounds", type=int, help="max rounds after round 0 (default 4)"); q.add_argument("--minutes", type=float, help="max verifier minutes (default 20)")
    q.add_argument("--patience", type=int, help="stop after this many rounds without a gain (default 2)")
    q.add_argument("--min-delta", type=float, help="a round must beat the champion by more than this (default 0)")
    q.add_argument("--target", type=float, help="stop once the champion reaches this score")
    q.add_argument("--higher", action="store_true"); q.add_argument("--lower", action="store_true")
    q.add_argument("--timeout", type=float, help="seconds per verifier run"); q.add_argument("cmd", nargs=argparse.REMAINDER)
    q = cs.add_parser("try", help="score the change in scope; keep it if it beats the champion, else restore the champion")
    q.add_argument("change", help="one line: what this round changed")
    cs.add_parser("revert", help="drop changes in scope that no round scored (restore the champion's code)")
    cs.add_parser("freeze", help="end the climb: the champion is the method for the main experiments on the test split")
    cs.add_parser("status"); s.set_defaults(fn=cmd_climb)
    s = sp.add_parser("swarm", help="several biased agents hillclimb together: init | plan | finish | steer | freeze | digest | status")
    ws_ = s.add_subparsers(dest="swarm_cmd", required=True)
    q = ws_.add_parser("init", help="lock the test split, score the current code (node n0), make the agents; command after --")
    q.add_argument("--metric", required=True); q.add_argument("--task", required=True); q.add_argument("--seeds", help="validation seeds, e.g. 100,101")
    q.add_argument("--name", help="system name (default: method.name)"); q.add_argument("--lock", nargs="+", help="files that define the test split")
    q.add_argument("--scope", help="comma list of paths a round may change (default method,experiments/configs)")
    q.add_argument("--agents", type=int, help="starting agents (default 4)"); q.add_argument("--biases", help="comma list of bias keys: " + ",".join(b["key"] for b in __import__("rh.swarm", fromlist=["BIASES"]).BIASES))
    q.add_argument("--rounds", type=int, help="round budget (default 24)"); q.add_argument("--minutes", type=float, help="verifier minutes (default 90)")
    q.add_argument("--parallel", type=int, help="rounds at once (default 3)"); q.add_argument("--floor", type=float, help="exploration floor (default 0.1)")
    q.add_argument("--follow", type=int, help="followers per new best (default 2)"); q.add_argument("--min-delta", type=float)
    q.add_argument("--target", type=float); q.add_argument("--higher", action="store_true"); q.add_argument("--lower", action="store_true")
    q.add_argument("--timeout", type=float, help="seconds per verifier run"); q.add_argument("cmd", nargs=argparse.REMAINDER)
    q = ws_.add_parser("plan", help="allocate the next rounds (JSON: node, agent, worktree, bias)"); q.add_argument("-k", type=int, default=1)
    q = ws_.add_parser("finish", help="score the change an agent made in its worktree; keep or revert")
    q.add_argument("node"); q.add_argument("change"); q.add_argument("--family", help="approach family of the change (MAP-Elites cell)")
    q = ws_.add_parser("steer", help="a direction on a node: follow | adjust | avoid"); q.add_argument("node"); q.add_argument("text")
    q.add_argument("--action", default="follow", choices=["follow", "adjust", "avoid"])
    ws_.add_parser("freeze", help="end the swarm: the champion's code comes into the study for the main runs")
    q = ws_.add_parser("discard", help="the platform gives up on a swarm that cannot be frozen: its record is kept aside, the study goes on without it")
    q.add_argument("why")
    ws_.add_parser("digest", help="results/SWARM.md: what the paper is written from")
    q = ws_.add_parser("abandon", help="close rounds an interrupted run left running (reverted)"); q.add_argument("--node")
    ws_.add_parser("status"); s.set_defaults(fn=cmd_swarm)
    s = sp.add_parser("supersede", help="retire earlier ok rows for (group, name) when a new method version replaces them"); s.add_argument("--group", required=True); s.add_argument("--name", required=True); s.add_argument("--tag"); s.add_argument("--note"); s.set_defaults(fn=cmd_supersede)
    s = sp.add_parser("jobs", help="runs in flight (log without registry row)"); s.add_argument("--json", action="store_true"); s.set_defaults(fn=cmd_jobs)
    s = sp.add_parser("budget", help="gpu-hours, iterations, patience vs research.yaml ambition; exit 3 if exhausted"); s.set_defaults(fn=cmd_budget)
    s = sp.add_parser("tick", help="record a loop heartbeat and print a JSON brief for the orchestrator"); s.add_argument("--stop", help="record why the loop is stopping"); s.set_defaults(fn=cmd_tick)
    s = sp.add_parser("reopen", help="set a phase and all later phases back to pending"); s.add_argument("phase", choices=state.PHASE_NAMES); s.set_defaults(fn=cmd_reopen)
    s = sp.add_parser("git", help="guarded commit/push under the logged-in user's git identity"); gs = s.add_subparsers(dest="git_cmd", required=True)
    q = gs.add_parser("init"); q.add_argument("--remote"); q.add_argument("--create", help="create a GitHub repo with this name (uses the user's stored credential)"); q.add_argument("--public", action="store_true")
    q = gs.add_parser("commit"); q.add_argument("-m", "--message", required=True); q.add_argument("--push", action="store_true"); q.add_argument("paths", nargs="*")
    gs.add_parser("push"); gs.add_parser("status")
    q = gs.add_parser("guard"); q.add_argument("msg")
    s.set_defaults(fn=cmd_git)
    s = sp.add_parser("numbers", help="trace every number in the paper to a logged run, statistic, setting or declared constant; exit 1 if one is untraced")
    s.add_argument("--json", action="store_true"); s.add_argument("--quiet", action="store_true", help="list only the untraced numbers"); s.set_defaults(fn=cmd_numbers)
    s = sp.add_parser("values", help="write paper/generated/values.tex (\\rhval{key} macros for every recorded value), or --list the keys")
    s.add_argument("--list", action="store_true"); s.add_argument("--group", help="with --list: only the keys of this run group")
    s.set_defaults(fn=cmd_values)
    s = sp.add_parser("const", help="setup constants a paper may state (research.yaml: constants): add | list"); cs = s.add_subparsers(dest="const_cmd", required=True)
    q = cs.add_parser("add"); q.add_argument("name"); q.add_argument("value", type=float); q.add_argument("--why", required=True, help="what the constant is")
    cs.add_parser("list"); s.set_defaults(fn=cmd_const)
    s = sp.add_parser("check", help="integrity / readiness report"); s.add_argument("--min-seeds", type=int, default=3)
    s.add_argument("--profile", choices=["full", "quick"], help="override the project's profile"); s.set_defaults(fn=cmd_check)
    return p


def main(argv=None):
    p = build_parser()
    a = p.parse_args(argv)
    try:
        a.fn(a)
        sys.stdout.flush()
    except BrokenPipeError:
        # the reader went away (`rh status | head`): not an error
        import os
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


if __name__ == "__main__":
    main()
