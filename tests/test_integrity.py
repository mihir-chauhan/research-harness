"""Number integrity: a paper may only report what a run the harness executed has logged.

Run records carry hashes and can be checked; every number in the paper is traced to the registry;
an untraced number, a hand-logged row or a tampered record is a hard fail in `rh check` and in the
platform's `verify_workspace`; the platform runs a sample of the logged commands again."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import confirmed, needs_tex, sign_in, wait_for
from rh import checks, cli, numbers, registry
from rh.paths import ProjectPaths
from rhweb import pipeline
from rhweb.agent import backends

ROOT = Path(__file__).resolve().parent.parent
SEED = "Does heavy-ball momentum help on badly conditioned least squares problems?"

# a deterministic experiment: the metrics depend on the system, the seed and --lr only
RUN_PY = '''import argparse, json, random
ap = argparse.ArgumentParser()
ap.add_argument("--system"); ap.add_argument("--seed", type=int); ap.add_argument("--out"); ap.add_argument("--lr", type=float, default=0.01)
a = ap.parse_args()
random.seed(a.seed * 7 + len(a.system))
acc = 0.8 + 0.05 * (a.system == "ours") + random.gauss(0, 0.01) - a.lr
json.dump({"accuracy": round(acc, 4), "loss": 3.2e-4 * (1 + a.seed), "steps": 1200 + a.seed}, open(a.out, "w"))
'''


def rh(ws, *args, code=0):
    """An `rh` subcommand in this process (fast); returns its exit code after checking it."""
    import os
    old = os.environ.get("RH_PROJECT")
    os.environ["RH_PROJECT"] = str(ws)
    try:
        try:
            cli.main([str(a) for a in args])
            rc = 0
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    finally:
        if old is None:
            os.environ.pop("RH_PROJECT", None)
        else:
            os.environ["RH_PROJECT"] = old
    assert code is None or rc == code, f"rh {' '.join(map(str, args))} exited {rc}"
    return rc


def run(ws, kind, name, system, seed, group="main", extra=(), config=None, out=None):
    pp = ProjectPaths(ws)
    out = out or pp.results / "raw" / f"{group}_{system}_{seed}{'_' + '_'.join(extra) if extra else ''}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    return registry.run_and_log(pp.runs, pp.logs, [sys.executable, "method/run.py", "--system", system, "--seed", str(seed), "--out", str(out), *extra],
                                kind=kind, name=name, group=group, task="T", seed=seed, metrics_file=out, cwd=ws, config=config, project_root=ws)


def rows_of(ws):
    return [json.loads(l) for l in (ws / "results" / "runs.jsonl").read_text().splitlines() if l.strip()]


def write_rows(ws, rows):
    (ws / "results" / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def section(ws, name, text):
    (ws / "paper" / "sections" / f"{name}.tex").write_text(text)


def traced(ws):
    tr = numbers.trace(ProjectPaths(ws))
    return {n["literal"]: n["source"] for n in tr["numbers"]}, [u["literal"] for u in tr["untraced"]]


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "study"
    r = subprocess.run([sys.executable, "-m", "rh.cli", "init", "My Study", "--direction", "test direction", "--path", str(d),
                        "--profile", "quick"], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    rh(d, "paper", "init")
    (d / "method" / "run.py").write_text(RUN_PY)
    ry = yaml.safe_load((d / "research.yaml").read_text())
    ry["method"]["name"] = "Ours"
    ry["metrics"] = {"accuracy": {"higher_is_better": True}, "loss": {"higher_is_better": False}}
    (d / "research.yaml").write_text(yaml.safe_dump(ry, sort_keys=False))
    return d


@pytest.fixture
def study(ws):
    """Three seeds of a method and a baseline, logged with `rh run`, a table and a comparison."""
    for seed in range(3):
        run(ws, "method", "Ours", "ours", seed)
        run(ws, "baseline", "Base", "base", seed, extra=("--lr", "0.02"), config={"lr": 0.02, "hidden": 256})
    rh(ws, "table", "--prec", "3")
    rh(ws, "compare", "--metric", "accuracy")
    return ws


# --------------------------------------------------------------------------- run records
def test_a_run_row_records_what_ran_and_can_be_checked(study):
    ws = study
    row = rows_of(ws)[0]
    prov = row["provenance"]
    assert prov["schema"] == 2 and prov["cwd"] == "." and prov["exit_code"] == 0
    assert prov["code_sha256"] == registry.code_sha256(ws) and len(prov["code_sha256"]) == 64
    log = ws / prov["log"]
    assert not Path(prov["log"]).is_absolute() and prov["log_sha256"] == hashlib.sha256(log.read_bytes()).hexdigest()
    assert prov["metrics_file"] == "results/raw/main_ours_0.json"
    assert prov["metrics_sha256"] == hashlib.sha256((ws / prov["metrics_file"]).read_bytes()).hexdigest()
    assert str(ws) not in prov["command"] and "--out results/raw/main_ours_0.json" in prov["command"]      # runnable from a copy
    last = log.read_text().splitlines()[-1]
    assert last.startswith("# rh metrics: ") and json.loads(last[len("# rh metrics: "):]) == row["metrics"]
    assert registry.metrics_from_log(log) == row["metrics"]
    assert all(registry.verify_row(ws, r) == [] for r in rows_of(ws))
    # the code hash follows the files under method/ and experiments/, not caches
    (ws / "method" / "__pycache__").mkdir()
    (ws / "method" / "__pycache__" / "run.cpython-313.pyc").write_bytes(b"x")
    assert registry.code_sha256(ws) == prov["code_sha256"]
    (ws / "experiments" / "PROTOCOL.md").write_text("changed\n")
    assert registry.code_sha256(ws) != prov["code_sha256"]
    assert registry.jobs(ws / "results" / "runs.jsonl", ws / "results" / "logs") == []     # every log belongs to a row


def test_a_tampered_log_metrics_file_or_row_is_reported_and_fails_the_check(study):
    ws, pp = study, ProjectPaths(study)
    row = rows_of(ws)[0]
    log, mf = ws / row["provenance"]["log"], ws / row["provenance"]["metrics_file"]
    assert not [f for f in checks.run(pp)[0] if "run record" in f]

    honest = log.read_text()
    log.write_text(honest.replace(str(row["metrics"]["accuracy"]), "0.9990"))
    assert any("log hash mismatch" in p for p in registry.verify_row(ws, row))
    fails = checks.run(pp)[0]
    assert any(f.startswith(f"run record {row['run_id']}") and "log hash mismatch" in f for f in fails)
    log.write_text(honest)

    kept = mf.read_text()
    mf.write_text(kept.replace(str(row["metrics"]["accuracy"]), "0.999"))
    assert any("metrics file hash mismatch" in p for p in registry.verify_row(ws, row))
    assert any("metrics file hash mismatch" in f for f in checks.run(pp)[0])
    mf.write_text(kept)
    assert registry.verify_row(ws, row) == []

    rows = rows_of(ws)                                                       # the value edited in the registry itself
    rows[0]["metrics"]["accuracy"] = 0.999
    write_rows(ws, rows)
    problems = registry.verify_row(ws, rows[0])
    assert any("differ from the metrics in the run's log" in p for p in problems) and any("differ from the values in" in p for p in problems)
    assert any("run record" in f and "0.999" in f for f in checks.run(pp)[0])

    mf.unlink()                                                              # results/raw is not committed: the hashed log still tells
    assert any("run's log" in p for p in registry.verify_row(ws, rows[0])) and registry.verify_row(ws, rows[1]) == []


def test_a_metrics_file_written_again_by_a_later_run_is_not_a_tamper(ws):
    shared = ws / "results" / "raw" / "metrics.json"
    first = run(ws, "sanity", "Ours", "ours", 0, group="smoke", out=shared)
    second = run(ws, "sanity", "Ours", "ours", 1, group="smoke", out=shared)
    assert registry.verify_row(ws, first) != [] and registry.verify_row(ws, second) == []      # alone, the first row looks changed
    assert [p for _, p in registry.verify_rows(ws, rows_of(ws))] == [[], []]                    # the registry knows who wrote last


def test_hand_logged_rows_cannot_back_a_paper(study):
    ws, pp = study, ProjectPaths(study)
    assert not [f for f in checks.run(pp)[0] if "hand-logged" in f]
    rh(ws, "log", "--kind", "baseline", "--name", "Typed", "--task", "T", "--seed", 0, "--metric", "accuracy=0.99",
       "--command", "python made_up.py", "--log", "results/logs/none.log")
    typed = rows_of(ws)[-1]
    assert typed["provenance"]["hand_logged"] is True and registry.is_hand_logged(typed)       # a typed --command does not make it a run
    assert registry.verify_row(ws, typed) and "no command" in registry.verify_row(ws, typed)[0]
    fails = checks.run(pp)[0]
    assert any("hand-logged results" in f and typed["run_id"] in f for f in fails)
    # the same row in a group the paper does not use is not the paper's problem
    rows = rows_of(ws)
    rows[-1]["group"] = "scratch"
    write_rows(ws, rows)
    assert not [f for f in checks.run(pp)[0] if "hand-logged" in f]
    # ... until the paper reports from that group
    section(ws, "results", "The scratch system reaches \\rhval{scratch/typed/t/accuracy/mean}.\n")
    assert any("hand-logged results" in f for f in checks.run(pp)[0])


def test_a_logged_run_can_be_listed_in_another_group_without_typing_its_metrics(study):
    ws = study
    src = rows_of(ws)[0]
    rh(ws, "log", "--kind", "method", "--name", "Ours", "--group", "abl_parts", "--task", "T", "--seed", 0, "--from-run", src["run_id"])
    copy = rows_of(ws)[-1]
    assert copy["group"] == "abl_parts" and copy["metrics"] == src["metrics"] and copy["provenance"]["copied_from"] == src["run_id"]
    assert not registry.is_hand_logged(copy) and registry.verify_row(ws, copy) == []
    assert rh(ws, "log", "--kind", "method", "--name", "Other", "--group", "abl_parts", "--task", "T", "--seed", 0, "--from-run", src["run_id"],
              code=None) != 0                                                # a copy cannot rename the system
    assert rh(ws, "log", "--kind", "method", "--name", "Ours", "--group", "abl_parts", "--task", "T", "--seed", 0, "--from-run", src["run_id"],
              "--metric", "accuracy=0.99", code=None) != 0                    # or bring its own numbers
    assert len(rows_of(ws)) == 7                                             # the six runs and the one copy


def test_legacy_rows_still_load_and_are_checked_for_what_they_can_show(ws):
    pp = ProjectPaths(ws)
    log = pp.logs / "old.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("# rh run | long ago\n")
    legacy = []
    for seed in range(3):
        for kind, name, acc in (("method", "Ours", 0.91 + seed / 100), ("baseline", "Base", 0.85)):
            legacy.append({"run_id": f"old{kind[0]}{seed}", "kind": kind, "name": name, "group": "main", "task": "T", "seed": seed, "config": {},
                           "metrics": {"accuracy": acc}, "status": "ok", "tags": [], "note": "", "logged": "2026-09-01T10:00:00",
                           "provenance": {"command": "python method/run.py --seed 1", "cwd": str(ws), "git_commit": None, "host": "h", "gpu": None,
                                          "started": "2026-09-01T10:00:00", "duration_s": 1.0, "exit_code": 0, "log": str(log)}})
    write_rows(ws, legacy)
    df = registry.read(pp.runs)
    assert len(df) == 6 and registry.schema_of(legacy[0]) == 0
    assert all(registry.verify_row(ws, r) == [] for r in legacy)             # a command and a log that exists: all a legacy row can show
    section(ws, "results", "Ours reaches 0.92 on average and \\rhval{main/base/t/accuracy/mean:2} for the baseline.\n")
    found, loose = traced(ws)
    assert found["0.92"]["type"] == "aggregate" and not loose
    assert not [f for f in checks.run(pp)[0] if "run record" in f or "hand-logged" in f or "untraced" in f]
    # a legacy row of a repository that was cloned elsewhere: the absolute log path is looked up below this project
    moved = dict(legacy[0], provenance={**legacy[0]["provenance"], "log": "/somewhere/else/study/results/logs/old.log"})
    assert registry.verify_row(ws, moved) == []
    log.unlink()
    assert registry.verify_row(ws, legacy[0]) == [f"log missing: {log}"]
    assert any("run record oldm0" in f and "log missing" in f for f in checks.run(pp)[0])


# --------------------------------------------------------------------------- tracing
def test_every_source_type_is_traced(study):
    ws, pp = study, ProjectPaths(study)
    rows = rows_of(ws)
    ours = [r for r in rows if r["name"] == "Ours"]
    mean = sum(r["metrics"]["accuracy"] for r in ours) / 3
    one = ours[1]["metrics"]["accuracy"]
    base_mean = sum(r["metrics"]["accuracy"] for r in rows if r["name"] == "Base") / 3
    bulk = [dict(rows[0], run_id=f"bulk{i:03d}", group="bulk", seed=i) for i in range(120)]      # 120 more rows of the same run
    write_rows(ws, rows + bulk)
    rh(ws, "const", "add", "image_side", 224, "--why", "side length of the input images in pixels")
    section(ws, "results",
            f"Ours reaches {mean:.3f} on average ({mean * 100:.1f}\\%), its second seed {one:.4f}. "
            f"The gap to the baseline is {mean - base_mean:.3f}, a relative gain of {(mean - base_mean) / base_mean * 100:.1f}\\%. "
            "The baseline uses a learning rate of 0.02 with 256 hidden units; inputs are 224 pixels wide; "
            "the registry holds 126 runs. The loss of the first seed is $3.2\\times10^{-4}$, or 3.2e-4.\n")
    found, loose = traced(ws)
    assert loose == []
    assert found[f"{mean:.3f}"]["type"] == "aggregate" and found[f"{mean:.3f}"]["stat"] == "mean" and found[f"{mean:.3f}"]["system"] == "Ours"
    assert len(found[f"{mean:.3f}"]["run_ids"]) == 3 and found[f"{mean:.3f}"]["group"] == "main" and found[f"{mean:.3f}"]["metric"] == "accuracy"
    pct = found[f"{mean * 100:.1f}\\%"]
    assert pct["type"] == "aggregate" and pct["form"] == "percent" and abs(pct["value"] - mean) < 1e-9
    assert found[f"{one:.4f}"]["type"] in ("run", "aggregate") and ours[1]["run_id"] in found[f"{one:.4f}"]["run_ids"]
    gap = found[f"{mean - base_mean:.3f}"]
    assert gap["type"] == "compare" and gap["stat"] == "delta" and gap["ref"] == "Ours" and gap["system"] == "Base"
    assert found[f"{(mean - base_mean) / base_mean * 100:.1f}\\%"]["stat"] == "rel_delta"
    assert found["0.02"]["type"] == "config" and found["256"]["type"] == "config" and found["256"]["stat"] == "config.hidden"
    assert found["224"]["type"] == "constant" and found["224"]["name"] == "image_side"
    assert found["126"]["type"] == "count" and found["126"]["stat"] == "runs"
    assert found["3.2\\times10^{-4}"]["metric"] == "loss" and found["3.2e-4"]["metric"] == "loss"
    # results are preferred over settings and constants when several records have the value
    rh(ws, "const", "add", "also_the_mean", round(mean, 3), "--why", "a constant that happens to equal a result")
    assert traced(ws)[0][f"{mean:.3f}"]["type"] == "aggregate"
    # a command-line setting that is in no config
    section(ws, "setup", "Our method is run with seed offset 7 and 0.02 as the baseline rate.\n")
    run(ws, "ablation", "Ours", "ours", 0, group="abl", extra=("--lr", "0.035"))
    section(ws, "ablations", "With a rate of 0.035 the accuracy drops.\n")
    assert traced(ws)[0]["0.035"]["stat"] == "command.lr"
    assert "main" in numbers.groups_used(pp)


def test_rounding_and_percent_forms(study):
    ws = study
    rows = rows_of(ws)
    rows[0]["metrics"] = {"accuracy": 0.87449, "half": 0.125, "pct": 87.449, "big": 12499.6}
    write_rows(ws, rows[:1])
    section(ws, "results", "A 0.87 B 0.874 C 0.8745 D 87\\% E 87.4\\% F 87.45 G 0.12 H 0.13 I 12,500 J 12{,}500 K 87.4 \\% L 12.5k\n")
    found, loose = traced(ws)
    assert loose == [] and len(found) == 12                                   # each at its own precision; a tie rounds either way
    section(ws, "results", "A 0.88 B 0.873 C 0.8746 D 86\\% E 87.6\\% F 0.14 G 12,400 H 874.5\n")
    found, loose = traced(ws)
    assert found == {} and loose == ["0.88", "0.873", "0.8746", "86\\%", "87.6\\%", "0.14", "12,400", "874.5"]


def test_contexts_that_are_not_reported_numbers_are_skipped(study):
    ws = study
    section(ws, "author", "\\IEEEauthorblockN{A. Author} 99.7 12345\n")       # never scanned
    section(ws, "title", "A 99.7 Percent Title\n")
    section(ws, "results",
            "% a comment with 0.4321 in it\n"
            "As shown in 2019 and 2024~\\cite[p.~412]{smith2020deep}, Table~\\ref{tab:9.75} and Section~\\ref{sec:123.4}, \\label{eq:0.999}\n"
            "with 3 seeds, 12 tasks and 64 units on CIFAR-100 and cond1000 (v0.29.1, x\\_512), see \\url{https://arxiv.org/abs/1412.6980}.\n"
            "\\begin{figure}[t]\\includegraphics[width=0.48\\textwidth]{fig_0.333.pdf}\\vspace{-0.5em}\\end{figure}\n"
            "\\begin{tabular}{p{2.5cm}l} a & b \\\\[2.5pt] \\end{tabular} \\input{generated/main.tex} \\hspace{1.25em} $x_{t+1} = x_t - g$ $10^{2}$\n"
            "\\begin{thebibliography}{99}\\bibitem{a} A. Author, 1999, pp. 123--456, vol. 12.5.\\end{thebibliography}\n")
    tr = numbers.trace(ProjectPaths(ws))
    assert [u for u in tr["untraced"] if u["section"] == "results.tex"] == []
    assert {n["section"] for n in tr["numbers"]} <= {"generated/main.tex"} and "author.tex" not in tr["summary"]["files"]
    # the same kinds of number as free text are all checked
    section(ws, "results", "We reach 0.4321, or 43.2\\%, after 512 steps with $\\pm0.017$ and 1e-7 tolerance, error $10^{-6}$, 5\\% noise.\n")
    assert traced(ws)[1] == ["0.4321", "43.2\\%", "512", "0.017", "1e-7", "10^{-6}", "5\\%"]
    tr = numbers.trace(ProjectPaths(ws))
    assert tr["untraced"][0]["section"] == "results.tex" and "We reach 0.4321, or" in tr["untraced"][0]["context"]


def test_a_table_edited_by_hand_is_caught(study):
    ws, pp = study, ProjectPaths(study)
    rh(ws, "paper", "sync")
    section(ws, "results", "\\begin{table}\\input{generated/main.tex}\\end{table}\n")
    tr = numbers.trace(pp)
    assert tr["untraced"] == [] and tr["summary"]["traced"] >= 8              # every cell of the generated table is an aggregate
    assert {n["source"]["type"] for n in tr["numbers"]} == {"aggregate"}
    table = pp.paper / "generated" / "main.tex"
    cell = next(n["literal"] for n in tr["numbers"] if n["source"]["metric"] == "accuracy" and n["source"]["stat"] == "mean")
    table.write_text(table.read_text().replace(cell, "0.999", 1))
    assert [u["literal"] for u in numbers.trace(pp)["untraced"]] == ["0.999"]
    assert any("untraced numbers" in f and "generated/main.tex: 0.999" in f for f in checks.run(pp)[0])
    # a table the paper does not input is not part of the paper; a file input from outside paper/ is
    section(ws, "results", "No table here.\n")
    assert numbers.trace(pp)["untraced"] == []
    (ws / "notes.tex").write_text("Accuracy 0.4242 from my notes.\n")
    section(ws, "results", "No table here. \\input{../notes}\n")
    tr = numbers.trace(pp)
    assert [(u["section"], u["literal"]) for u in tr["untraced"]] == [("../notes.tex", "0.4242")]


def test_rhval_keys_known_and_unknown(study):
    ws, pp = study, ProjectPaths(study)
    vals = numbers.values(pp)
    rid = rows_of(ws)[0]["run_id"]
    for key in ("main/ours/t/accuracy/mean", "main/base/t/accuracy/std", "main/ours/t/loss/max", "main/ours/t/accuracy/n",
                f"run/{rid}/accuracy", "cmp/main/base/t/accuracy/welch_p", "count/main/runs"):
        assert key in vals, key
    assert vals["main/ours/t/accuracy/n"]["text"] == "3" and vals[f"run/{rid}/accuracy"]["source"]["run_ids"] == [rid]
    section(ws, "results", "Ours: \\rhval{main/ours/t/accuracy/mean}, \\rhval{main/ours/t/accuracy/mean:pct1}\\%, one run \\rhval{run/" + rid +
            "/accuracy:3}. Missing: \\rhval{main/nobody/t/accuracy/mean} and \\rhval{main/ours/t/accuracy/mean:wide}.\n")
    tr = numbers.trace(pp)
    assert [n["source"]["type"] for n in tr["numbers"]] == ["aggregate", "aggregate", "run"]
    assert tr["numbers"][0]["source"]["key"] == "main/ours/t/accuracy/mean" and tr["numbers"][2]["source"]["run_ids"] == [rid]
    assert [u["literal"] for u in tr["untraced"]] == ["\\rhval{main/nobody/t/accuracy/mean}", "\\rhval{main/ours/t/accuracy/mean:wide}"]
    tex = numbers.values_tex(pp)
    mean = vals["main/ours/t/accuracy/mean"]["raw"]
    assert f"\\expandafter\\gdef\\csname rhv@main/ours/t/accuracy/mean\\endcsname{{{mean:.4f}}}" in tex
    assert f"\\csname rhv@main/ours/t/accuracy/mean:pct1\\endcsname{{{mean * 100:.1f}}}" in tex        # a format the paper asks for
    assert "rhv@main/nobody" not in tex and ":wide" not in tex and "\\rhvalUnknownKey" in tex
    assert numbers.format_value(0.000012345) == "\\ensuremath{1.234\\times 10^{-5}}" and numbers.format_value(-1.5, "2") == "\\ensuremath{-}1.50"
    assert numbers.format_value(float("nan")) == "n/a" and numbers.format_value(1.0, "wide") is None


def test_swept_settings_get_their_own_aggregates(ws):
    for lr in (0.01, 0.05):
        for seed in range(2):
            run(ws, "ablation", "Ours", "ours", seed, group="sweep_lr", extra=("--lr", str(lr)), config={"lr": lr})
    vals = numbers.values(ProjectPaths(ws))
    per_lr = vals["sweep_lr/ours@lr=0.05/t/accuracy/mean"]
    accs = [r["metrics"]["accuracy"] for r in rows_of(ws) if r["config"]["lr"] == 0.05]
    assert abs(per_lr["raw"] - sum(accs) / 2) < 1e-12 and per_lr["source"]["config"] == {"lr": 0.05} and len(per_lr["source"]["run_ids"]) == 2
    section(ws, "ablations", f"At a rate of 0.05 the mean accuracy is {sum(accs) / 2:.3f}.\n")
    assert traced(ws)[1] == []


def test_a_free_typed_result_fails_rh_numbers_and_rh_check(study, capsys):
    ws, pp = study, ProjectPaths(study)
    section(ws, "results", "\\input{generated/main.tex} Our method reaches \\rhval{main/ours/t/accuracy/mean:pct1}\\% accuracy.\n")
    rh(ws, "paper", "sync")
    assert rh(ws, "numbers") == 0 and "ALL NUMBERS TRACED" in capsys.readouterr().out
    assert checks.prose_numbers(pp) == [] and not [f for f in checks.run(pp)[0] if "untraced" in f]
    section(ws, "results", "\\input{generated/main.tex} Our method reaches an accuracy of 99.7\\% and a loss of 0.0123.\n")
    assert rh(ws, "numbers", code=1) == 1
    out = capsys.readouterr().out
    assert "UNTRACED (2)" in out and "x results.tex: 99.7\\%" in out and "NUMBERS NOT TRACED" in out
    trace = json.loads((pp.paper / "number_trace.json").read_text())
    assert [u["literal"] for u in trace["untraced"]] == ["99.7\\%", "0.0123"] and trace["summary"]["ok"] is False
    assert trace["untraced"][0]["section"] == "results.tex" and "accuracy of 99.7" in trace["untraced"][0]["context"]
    assert checks.prose_numbers(pp) == ["results.tex: 99.7\\%, 0.0123"]      # the format the platform has always shown
    fails, warns = checks.run(pp)
    assert any(f.startswith("untraced numbers in the paper (2") and "results.tex: 99.7\\%, 0.0123" in f for f in fails)
    assert not [w for w in warns if "99.7" in w]                             # a hard fail, no longer a warning
    assert rh(ws, "check", code=None) == 1 and "NOT READY" in capsys.readouterr().out


def test_const_add_makes_a_setup_constant_acceptable_but_not_a_result(study, capsys):
    ws, pp = study, ProjectPaths(study)
    section(ws, "setup", "The network has 512 hidden units and runs on Python 3.11.\n")
    assert traced(ws)[1] == ["512", "3.11"]
    rh(ws, "const", "add", "hidden_units", 512, "--why", "width of the hidden layer")
    rh(ws, "const", "add", "python", 3.11, "--why", "interpreter version used for all runs")
    found, loose = traced(ws)
    assert loose == [] and found["512"]["type"] == "constant" and found["512"]["why"] == "width of the hidden layer"
    consts = yaml.safe_load(pp.research_yaml.read_text())["constants"]
    assert consts == [{"name": "hidden_units", "value": 512, "why": "width of the hidden layer"},
                      {"name": "python", "value": 3.11, "why": "interpreter version used for all runs"}]
    assert numbers.trace(pp)["constants"] == consts                           # the list the reviewers get
    rh(ws, "const", "add", "hidden_units", 1024, "--why", "width of the hidden layer")      # declared again: replaced, not doubled
    assert [c["value"] for c in numbers.constants(pp)] == [3.11, 1024] and traced(ws)[1] == ["512"]
    capsys.readouterr()
    assert rh(ws, "const", "add", "accuracy", 0.997, "--why", "the accuracy we would like", code=None) != 0     # a metric is measured, not declared
    assert rh(ws, "const", "add", "x", 5, "--why", "", code=None) != 0
    rh(ws, "const", "list")
    assert "hidden_units = 1024: width of the hidden layer" in capsys.readouterr().out
    section(ws, "setup", "The network has \\rhval{const/hidden_units} hidden units.\n")
    assert traced(ws)[1] == []


@needs_tex
def test_values_tex_builds_and_an_unknown_key_breaks_the_build(study):
    ws, pp = study, ProjectPaths(study)
    (pp.paper / "refs.bib").write_text("@article{kingma2014adam, title={{Adam: A Method for Stochastic Optimization}}, "
                                       "author={Diederik P. Kingma and Jimmy Ba}, journal={arXiv preprint arXiv:1412.6980}, year={2014}}\n")
    section(ws, "title", "A Test Paper\n")
    section(ws, "introduction", "We use Adam~\\cite{kingma2014adam}.\n")
    mean = numbers.values(pp)["main/ours/t/accuracy/mean"]["raw"]
    section(ws, "results", "Ours reaches \\rhval{main/ours/t/accuracy/mean:3} (that is \\rhval{main/ours/t/accuracy/mean:pct1}\\%) with "
            "$p=\\rhval{cmp/main/base/t/accuracy/welch_p}$.\n\\begin{table}[t]\\centering\\caption{Mean loss "
            "\\rhval{main/ours/t/loss/mean}.}\\input{generated/main.tex}\\end{table}\n")
    main = pp.paper / "main.tex"
    assert "\\IfFileExists{generated/values.tex}{\\input{generated/values}}{}" in main.read_text()
    main.write_text(main.read_text().replace("\\IfFileExists{generated/values.tex}{\\input{generated/values}}{}", ""))     # a paper from before \rhval
    (pp.paper / "generated").mkdir(exist_ok=True)
    (pp.paper / "generated" / "values.tex").write_text("\\newcommand{\\rhval}[1]{99.9}\n")       # a forged values file is rewritten by the build
    env = {**__import__("os").environ, "RH_PROJECT": str(ws)}
    r = subprocess.run([sys.executable, "-m", "rh.cli", "paper", "build"], cwd=ws, capture_output=True, text=True, env=env)
    assert r.returncode == 0 and "BUILD OK" in r.stdout, r.stdout[-1500:]
    assert "generated/values" in main.read_text() and "99.9" not in (pp.paper / "generated" / "values.tex").read_text()
    if shutil.which("pdftotext"):
        text = subprocess.run(["pdftotext", str(pp.paper / "main.pdf"), "-"], capture_output=True, text=True).stdout
        assert f"Ours reaches {mean:.3f} (that is {mean * 100:.1f}%)" in " ".join(text.split())
    section(ws, "results", "Ours reaches \\rhval{main/ours/t/accuracy/meen}.\n")
    r = subprocess.run([sys.executable, "-m", "rh.cli", "paper", "build"], cwd=ws, capture_output=True, text=True, env=env)
    assert r.returncode != 0 and "BUILD FAILED" in r.stdout and "rhvalUnknownKey" in r.stdout


# --------------------------------------------------------------------------- re-execution
def test_reexecution_passes_on_honest_runs_and_catches_an_edited_value(study, monkeypatch):
    ws = study
    picks = pipeline.pick_reexec_rows(ws, 2)
    assert [r["kind"] for r in picks] == ["method", "baseline"] and all(r["group"] == "main" for r in picks)
    assert [r["run_id"] for r in pipeline.pick_reexec_rows(ws, 2)] == [r["run_id"] for r in picks]      # the same tree, the same sample
    assert len(pipeline.pick_reexec_rows(ws, 100)) == 6 and pipeline.pick_reexec_rows(ws, 0) == []
    before = {p.name: p.read_bytes() for p in (ws / "results" / "raw").iterdir()}
    res = pipeline.reexecute_runs(ws, 2)
    assert len(res) == 6 and all(r["match"] and r["logged"] == r["rerun"] for r in res)                # two runs, three metrics each
    assert {r["run_id"] for r in res} == {r["run_id"] for r in picks} and {r["metric"] for r in res} == {"accuracy", "loss", "steps"}
    assert {p.name: p.read_bytes() for p in (ws / "results" / "raw").iterdir()} == before               # it ran in a copy
    monkeypatch.setenv("RH_REEXEC_RUNS", "0")
    assert pipeline.reexecute_runs(ws) == []
    monkeypatch.setenv("RH_REEXEC_RUNS", "1")
    assert {r["system"] for r in pipeline.reexecute_runs(ws)} == {"Ours"}

    # A forgery that is consistent with itself: the row, the metrics file, the log and every hash say 0.999.
    rows = rows_of(ws)
    row = rows[0]
    honest = row["metrics"]["accuracy"]
    row["metrics"]["accuracy"] = 0.999
    mf, log = ws / row["provenance"]["metrics_file"], ws / row["provenance"]["log"]
    mf.write_text(json.dumps(row["metrics"]))
    log.write_text("\n".join(log.read_text().splitlines()[:-1] + ["# rh metrics: " + json.dumps(row["metrics"], sort_keys=True)]) + "\n")
    row["provenance"]["metrics_sha256"] = hashlib.sha256(mf.read_bytes()).hexdigest()
    row["provenance"]["log_sha256"] = hashlib.sha256(log.read_bytes()).hexdigest()
    write_rows(ws, rows)
    assert registry.verify_row(ws, row) == []                                 # the record checks out ...
    res = pipeline.reexecute_runs(ws, run_ids=[row["run_id"]])                # ... running the command again does not
    bad = [r for r in res if not r["match"]]
    assert len(res) == 3 and len(bad) == 1
    assert bad[0]["metric"] == "accuracy" and bad[0]["logged"] == 0.999 and bad[0]["rerun"] == honest and bad[0]["seed"] == 0


def test_runs_that_cannot_be_reproduced_fail_reexecution(ws):
    (ws / "method" / "clock.py").write_text("import json, random, sys\njson.dump({'t': random.random()}, open(sys.argv[1], 'w'))\n")     # unseeded
    (ws / "method" / "once.py").write_text("import json, os, sys\nassert os.path.exists('results/raw/token'), 'needs a file that is not in the repository'\n"
                                           "json.dump({'v': 1.0}, open(sys.argv[1], 'w'))\n")
    pp = ProjectPaths(ws)
    raw = pp.results / "raw"
    raw.mkdir(parents=True, exist_ok=True)

    def log(script, name, out):
        return registry.run_and_log(pp.runs, pp.logs, [sys.executable, f"method/{script}", str(out)], kind="sanity", name=name, group="smoke",
                                    task="T", seed=0, metrics_file=out, cwd=ws, project_root=ws)

    clock = log("clock.py", "Clock", raw / "clock.json")
    (raw / "token").write_text("x")
    once = log("once.py", "Once", raw / "once.json")
    outside = log("clock.py", "Outside", ws.parent / "outside.json")
    assert clock["status"] == once["status"] == outside["status"] == "ok"
    (raw / "token").unlink()
    res = {r["system"]: r for r in pipeline.reexecute_runs(ws, run_ids=[clock["run_id"], once["run_id"], outside["run_id"]])}
    assert res["Clock"]["match"] is False and res["Clock"]["metric"] == "t" and res["Clock"]["rerun"] != res["Clock"]["logged"]
    assert res["Once"]["match"] is False and "exited with code 1" in res["Once"]["error"] and "not in the repository" in res["Once"]["error"]
    assert res["Outside"]["match"] is False and "not inside the project" in res["Outside"]["error"]
    assert (ws.parent / "outside.json").read_text() == json.dumps({"t": outside["metrics"]["t"]})       # nothing outside the copy was run or written
    reasons = pipeline.integrity_reasons({"untraced": [], "hand_logged": [], "run_problems": [], "reexecuted": list(res.values())})
    assert len(reasons) == 3 and any("re-executing run" in r and "gave t =" in r for r in reasons)
    assert any("could not be re-executed" in r for r in reasons)


def test_a_legacy_row_is_reexecuted_from_its_recorded_absolute_paths(study):
    """Rows written before schema 2 name absolute paths and no metrics file: the command still runs in the copy."""
    ws = study
    rows = rows_of(ws)
    row = rows[0]
    out = ws / row["provenance"]["metrics_file"]
    row["provenance"] = {"command": f"{sys.executable} method/run.py --system ours --seed 0 --out {out}", "cwd": str(ws), "git_commit": None,
                         "duration_s": 0.1, "exit_code": 0, "log": str(ws / row["provenance"]["log"])}
    write_rows(ws, rows)
    res = pipeline.reexecute_runs(ws, run_ids=[row["run_id"]])
    assert len(res) == 3 and all(r["match"] for r in res)
    out.unlink()                                                             # a clone: results/raw was never committed
    assert all(r["match"] for r in pipeline.reexecute_runs(ws, run_ids=[row["run_id"]])) and not out.exists()


# --------------------------------------------------------------------------- the platform gate, end to end
def start_to_done(client):
    pid = client.post("/api/projects", json={"seed": SEED}).json()["id"]
    s = wait_for(client, pid, {"awaiting_answers"})
    answers = {q["id"]: q["options"][0] for q in s["questions"]["questions"]}
    assert client.post(f"/api/projects/{pid}/answers", json={"answers": answers}).status_code == 200
    wait_for(client, pid, {"awaiting_approval"})
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    s = wait_for(client, pid, {"done", "failed"}, timeout=420)
    assert s["status"] == "done", s["error"]
    return pid


@needs_tex
def test_the_platform_traces_reexecutes_and_refuses_what_does_not_check_out(client, settings, monkeypatch):
    sign_in(client)
    pid = start_to_done(client)
    ws = next((settings.workspaces_dir / "tester").iterdir())
    pp = ProjectPaths(ws)

    # ---- the honest demo study: every number traced, two runs executed again, both artefacts committed
    checks_ = json.loads((ws / "results" / "platform_check.json").read_text())
    integ = checks_["integrity"]
    assert checks_["passed"] and integ["ok"] and integ["untraced"] == [] and integ["hand_logged"] == [] and integ["run_problems"] == []
    assert integ["traced"] >= 20 and {c["name"] for c in integ["constants"]} == {"n_samples", "cond_hard", "steps"}
    rerun = integ["reexecuted"]
    assert len({r["run_id"] for r in rerun}) == 2 and all(r["match"] for r in rerun)
    assert "Momentum" in {r["system"] for r in rerun} and {r["system"] for r in rerun} & {"GD", "Adam"}       # the method and a baseline
    assert {r["metric"] for r in rerun} == {"final_loss", "steps_to_tol"}
    report = json.loads((ws / "results" / "integrity_report.json").read_text())
    assert report["ok"] is True and report["reexecuted"] == rerun
    trace = json.loads((pp.paper / "number_trace.json").read_text())
    assert trace["summary"]["ok"] and trace["summary"]["traced"] == integ["traced"] and trace["untraced"] == []
    kinds = {n["source"]["type"] for n in trace["numbers"]}
    assert {"aggregate", "constant"} <= kinds
    assert [n["literal"] for n in trace["numbers"] if n["section"] == "results.tex"] == [
        "\\rhval{main/momentum/cond1000/steps_to_tol/mean:1}", "\\rhval{main/gd/cond1000/steps_to_tol/mean:1}",
        "\\rhval{main/adam/cond1000/steps_to_tol/mean:1}"]
    tracked = subprocess.run(["git", "ls-files"], cwd=ws, capture_output=True, text=True).stdout.split()
    assert {"paper/number_trace.json", "results/integrity_report.json", "paper/generated/values.tex"} <= set(tracked)
    assert subprocess.run(["git", "status", "--porcelain"], cwd=ws, capture_output=True, text=True).stdout.strip() == ""
    row = registry.read_rows(pp.runs)[0]
    assert row["provenance"]["schema"] == 2 and str(ws) not in row["provenance"]["command"]

    def refused(*needles):
        r = client.post(f"/api/projects/{pid}/publish", json={})
        assert r.status_code == 422, r.text
        for needle in needles:
            assert needle in r.json()["error"], (needle, r.text)
        assert client.get("/api/v1/papers").json()["total"] == 0

    def restore():
        subprocess.run(["git", "checkout", "-q", "--", "."], cwd=ws, check=True)

    # ---- a result typed into the text
    results = pp.paper / "sections" / "results.tex"
    results.write_text(results.read_text() + "\nOn held-out problems the method reaches an accuracy of 99.7\\%.\n")
    refused("cannot be published", "not traced", "results.tex: 99.7")
    report = json.loads((ws / "results" / "integrity_report.json").read_text())
    assert report["ok"] is False and [u["literal"] for u in report["untraced"]] == ["99.7\\%"]
    restore()

    monkeypatch.setenv("RH_REEXEC_RUNS", "0")                                # the next two are about the records, not about running again
    # ---- a row logged by hand into the main group
    rh(ws, "log", "--kind", "baseline", "--name", "Typed", "--task", "cond10", "--seed", 0, "--metric", "steps_to_tol=3", "--metric", "final_loss=0")
    typed = registry.read_rows(pp.runs)[-1]["run_id"]
    refused("logged by hand", typed)
    restore()
    # ---- a log changed after the run
    log = ws / row["provenance"]["log"]
    log.write_text(log.read_text().replace("steps_to_tol", "steps_to_tol "))
    refused(f"run {row['run_id']}", "does not match its record", "log hash mismatch")
    restore()


@needs_tex
def test_a_self_consistent_forgery_is_only_caught_when_its_run_is_sampled(client, settings, monkeypatch):
    """The honest limit (docs/INTEGRITY.md): hashes cannot tell a forged record from a real one; re-execution can, for the runs it samples."""
    sign_in(client)
    pid = start_to_done(client)
    ws = next((settings.workspaces_dir / "tester").iterdir())
    rows = rows_of(ws)
    forged = next(r for r in rows if r["name"] == "Momentum" and r["group"] == "main" and r["task"] == "cond1000" and r["seed"] == 0)
    honest = forged["metrics"]["steps_to_tol"]
    forged["metrics"]["steps_to_tol"] = honest - 1.0
    log = ws / forged["provenance"]["log"]
    log.write_text("\n".join(log.read_text().splitlines()[:-1] + ["# rh metrics: " + json.dumps(forged["metrics"], sort_keys=True)]) + "\n")
    forged["provenance"]["log_sha256"] = hashlib.sha256(log.read_bytes()).hexdigest()
    mf = ws / forged["provenance"]["metrics_file"]
    mf.write_text(json.dumps(forged["metrics"]))
    forged["provenance"]["metrics_sha256"] = hashlib.sha256(mf.read_bytes()).hexdigest()
    write_rows(ws, rows)
    rh(ws, "table", "--group", "main", "--prec", "3")                        # tables and \rhval follow the forged registry
    assert registry.verify_row(ws, forged) == []

    monkeypatch.setenv("RH_REEXEC_RUNS", "0")                                # nothing is run again: the forgery passes every static check
    assert pipeline.verify_workspace(ws, client.app_ref.state.runner.resolver)["passed"] is True
    monkeypatch.setenv("RH_REEXEC_RUNS", "40")                               # every run is run again: it cannot
    r = client.post(f"/api/projects/{pid}/publish", json={})
    assert r.status_code == 422 and f"re-executing run {forged['run_id']}" in r.json()["error"], r.text
    assert f"gave steps_to_tol = {honest}, the registry says {honest - 1.0}" in r.json()["error"]
    report = json.loads((ws / "results" / "integrity_report.json").read_text())
    assert report["ok"] is False and len({x["run_id"] for x in report["reexecuted"]}) == 30
    assert [x["run_id"] for x in report["reexecuted"] if not x["match"]] == [forged["run_id"]]
    assert client.get("/api/v1/papers").json()["total"] == 0

    subprocess.run(["git", "checkout", "-q", "--", "."], cwd=ws, check=True)
    mf.write_text(json.dumps({**forged["metrics"], "steps_to_tol": honest}))  # results/raw is not tracked: put the honest file back
    monkeypatch.setenv("RH_REEXEC_RUNS", "2")
    r = client.post(f"/api/projects/{pid}/publish", json={})
    assert r.status_code == 200, r.text                                      # the honest study publishes, with its trace in the source snapshot
    import io
    import tarfile
    names = tarfile.open(fileobj=io.BytesIO(client.get(f"/papers/{r.json()['paper_id']}/source.tar.gz").content)).getnames()
    assert "paper/number_trace.json" in names and "results/integrity_report.json" in names


# --------------------------------------------------------------------------- the author's instructions
def test_the_study_prompt_states_the_number_rules_and_still_formats():
    text = (backends.PROMPTS / "quick_study.md").read_text().format(brand="B", python="/usr/bin/python3", max_run_minutes=10, max_total_minutes=45)
    for needle in ("\\rhval{<key>}", "rh values --list", "rh numbers", "rh const add <name> <value> --why", "cannot trace blocks the paper",
                   "never type one", "a claim to be tested, never a number to report"):
        assert needle in " ".join(text.split()), needle


def test_the_study_and_brief_prompts_aim_high_and_still_format():
    study = (backends.PROMPTS / "quick_study.md").read_text().format(brand="B", python="/usr/bin/python3", max_run_minutes=10, max_total_minutes=45)
    study = " ".join(study.split())
    for needle in ("## Aim high", "specific, hard target", "The judge is outside you", "replication auditor", "next experiment"):
        assert needle in study, needle
    assert study.index("## Aim high") < study.index("## Compute budget")
    brief = (backends.PROMPTS / "brief.md").read_text().format(brand="B", seed="s", answers="a", registry="r", max_total_minutes=45, compute="")
    brief = " ".join(brief.split())
    for needle in ("deeper version of the seed", "rawest data", "not anyone's opinion", "Reply with only a JSON object"):
        assert needle in brief, needle


def test_declared_wall_clock_metrics_are_listed_not_compared(tmp_path):
    from rhweb import pipeline
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "research.yaml").write_text("metrics:\n  accuracy: {higher_is_better: true}\n  train_time_s: {higher_is_better: false, nondeterministic: true}\n  bad: yes\n")
    assert pipeline.nondeterministic_metrics(ws) == {"train_time_s"}
    assert pipeline.nondeterministic_metrics(tmp_path / "missing") == set()


def test_a_metric_declared_non_deterministic_is_not_compared_and_never_counted_as_reproduced(ws):
    from rhweb import library
    from rhweb import review as rv
    (ws / "method" / "timed.py").write_text("import json, random, sys\njson.dump({'accuracy': 0.75, 'seconds': random.random()}, open(sys.argv[1], 'w'))\n")
    pp = ProjectPaths(ws)
    out = pp.results / "raw" / "timed.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    row = registry.run_and_log(pp.runs, pp.logs, [sys.executable, "method/timed.py", str(out)], kind="method", name="Ours", group="main",
                               task="T", seed=0, metrics_file=out, cwd=ws, project_root=ws)
    ry = yaml.safe_load((ws / "research.yaml").read_text())

    def declare(**metrics):
        ry["metrics"] = metrics
        (ws / "research.yaml").write_text(yaml.safe_dump(ry, sort_keys=False))

    declare(accuracy={"higher_is_better": True}, seconds={"higher_is_better": False, "nondeterministic": True})
    res = pipeline.reexecute_runs(ws, run_ids=[row["run_id"]])
    by = {r["metric"]: r for r in res}
    assert by["accuracy"]["match"] is True and by["seconds"]["match"] is None and "not compared" in by["seconds"]["skipped"]
    assert pipeline.compared(res) == [by["accuracy"]]
    assert pipeline.integrity_reasons({"untraced": [], "hand_logged": [], "run_problems": [], "reexecuted": res}) == []
    integ = pipeline.check_integrity(ws)
    assert integ["nondeterministic_metrics"] == ["seconds"] and not integ.get("error")
    summary = library.integrity_summary({"integrity": integ})
    assert summary["nondeterministic_metrics"] == ["seconds"]
    told = rv.integrity_text(summary)
    assert "NOT compared" in told and "declared non-deterministic" in told and "seconds" in told and "must FAIL" in told

    # the primary metric cannot be exempted, and a run with nothing left to compare fails
    declare(accuracy={"higher_is_better": True, "nondeterministic": True}, seconds={"higher_is_better": False, "nondeterministic": True})
    assert pipeline.primary_metric(ws) == "accuracy"
    integ = pipeline.check_integrity(ws)
    assert integ["ok"] is False and "primary metric (accuracy)" in integ["error"]
    assert any("primary metric" in r for r in pipeline.integrity_reasons(integ))
    res = pipeline.reexecute_runs(ws, run_ids=[row["run_id"]])
    assert len(res) == 1 and res[0]["match"] is False and "nothing could be compared" in res[0]["error"]


def test_a_macro_in_the_preamble_or_a_redefined_rhval_is_not_a_way_around_the_tracer(study):
    main = study / "paper" / "main.tex"
    clean, before = main.read_text(), traced(study)[1]
    assert "\\begin{document}" in clean

    def preamble(extra: str):
        main.write_text(clean.replace("\\begin{document}", extra + "\n\\begin{document}", 1))
        return [u for u in traced(study)[1] if u not in before]

    assert preamble("\\newcommand{\\best}{0.98731}") == ["0.98731"]
    assert preamble("\\newcommand{\\best}{\n0.98731\n}") == ["0.98731"]                    # a definition over several lines
    assert preamble("\\def\\best{%\n0.98731%\n}") == ["0.98731"]
    assert preamble("\\newcommand{\\best}%\n{0.98731}") == ["0.98731"]
    assert preamble("\\NewDocumentCommand{\\best}{}{0.98731}") == ["0.98731"]
    assert preamble("\\newcounter{best}\\setcounter{best}{98731}") == ["98731"]
    assert preamble("\\newcommand{\\colw}{3.4in}\n\\setlength{\\tabcolsep}{4.25pt}\n\\newcommand{\\figw}{0.48\\linewidth}") == []     # lengths
    assert preamble("\\usepackage{../method/extra}") == ["../method/extra"]
    (study / "paper" / "extra.sty").write_text("\\newcommand{\\best}{0.98731}\n")
    assert preamble("\\usepackage{extra}") == ["extra.sty"]                                     # a local package is not read: refused
    (study / "paper" / "extra.sty").unlink()
    assert preamble("\\def\\best{0.98731}") == ["0.98731"]
    assert preamble("\\setlength{\\textfloatsep}{8.125pt}\n\\def\\logo{T\\kern-.1667em\\lower.7ex\\hbox{E}\\kern-.125emX}") == []     # layout
    assert "\\rhval" in preamble("\\renewcommand{\\rhval}[1]{0.5}")
    main.write_text(clean)
    section(study, "results", "\\def\\rhval#1{0.731} Accuracy is \\rhval{anything}.")
    assert "\\rhval" in traced(study)[1]


def test_a_legacy_command_whose_output_path_contains_an_equals_sign_is_reexecuted(study):
    pp = ProjectPaths(study)
    out = pp.results / "raw" / "main_Replay(M=100)_0.json"
    row = registry.run_and_log(pp.runs, pp.logs, [sys.executable, "method/run.py", "--system", "ours", "--seed", "0", "--out", str(out)],
                               kind="ablation", name="Replay (M=100)", group="abl", task="T", seed=0, metrics_file=out, cwd=study, project_root=study)
    rows = rows_of(study)
    for r in rows:                                           # as a row logged before metrics files were recorded
        if r["run_id"] == row["run_id"]:
            r["provenance"] = {k: v for k, v in r["provenance"].items() if k in ("command", "cwd", "log", "duration_s")}
    write_rows(study, rows)
    res = pipeline.reexecute_runs(study, run_ids=[row["run_id"]])
    assert len(res) == 3 and all(r["match"] is True for r in res), res


# --------------------------------------------------------------------------- the owner's waiver of the run-record check
def test_an_owner_waiver_lets_named_run_records_through_and_nothing_else(study, monkeypatch):
    from rhweb import library, review, security
    ws, pp = study, ProjectPaths(study)
    monkeypatch.delenv(checks.WAIVED_ENV, raising=False)
    first, second = rows_of(ws)[0], rows_of(ws)[1]
    for row in (first, second):                     # two records whose logs were changed after the run
        log = ws / row["provenance"]["log"]
        log.write_text(log.read_text() + "overwritten by a second run\n")
    assert sum("log hash mismatch" in f for f in checks.run(pp)[0]) == 2

    # `rh check`: the named record becomes a warning that says what does not hold; the other one still fails
    fails, warns = checks.run(pp, waived={first["run_id"]})
    assert not any(first["run_id"] in f for f in fails) and any(f.startswith(f"run record {second['run_id']}") for f in fails)
    assert any(first["run_id"] in w and "waived" in w and "log hash mismatch" in w for w in warns)
    monkeypatch.setenv(checks.WAIVED_ENV, f"{first['run_id']}, {second['run_id']}")        # what the platform sets for the author
    assert not [f for f in checks.run(pp)[0] if "run record" in f]
    assert sum("log hash mismatch" in f for f in checks.run(pp, waived=set())[0]) == 2     # an explicit list wins over the environment

    # the platform never reads the environment: without the owner's file both records fail its check
    plain = pipeline.check_integrity(ws)
    assert plain["ok"] is False and {p["run_id"] for p in plain["run_problems"]} == {first["run_id"], second["run_id"]}
    assert "waived_run_problems" not in plain
    pins = {rid: hs[0] for rid, hs in pipeline.registry_line_hashes(pp.runs).items()}
    assert all(len(hs) == 1 for hs in pipeline.registry_line_hashes(pp.runs).values())
    waiver = {"records": {r["run_id"]: pins[r["run_id"]] for r in (first, second)}, "approved_by": "owner", "approved_at": "2026-10-10",
              "reason": "log file race"}
    integ = pipeline.check_integrity(ws, waiver)
    assert integ["run_problems"] == [] and integ["ok"] is True
    assert {p["run_id"] for p in integ["waived_run_problems"]} == {first["run_id"], second["run_id"]}
    assert all(p["status"] == "ok" and p["problems"] for p in integ["waived_run_problems"])
    assert integ["waiver"] == {"approved_by": "owner", "approved_at": "2026-10-10", "reason": "log file race"}
    assert json.loads((ws / "results" / "integrity_report.json").read_text())["waived_run_problems"] == integ["waived_run_problems"]
    half = pipeline.check_integrity(ws, {**waiver, "records": {first["run_id"]: pins[first["run_id"]]}})
    assert half["ok"] is False and [p["run_id"] for p in half["run_problems"]] == [second["run_id"]]

    # the waiver holds for the record the owner saw: a waived row that is edited, or whose id is used again, is checked again
    honest_registry = pp.runs.read_text()
    rows = rows_of(ws)
    rows[0]["metrics"]["accuracy"] = 0.7777
    write_rows(ws, rows)
    edited = pipeline.check_integrity(ws, waiver)
    assert edited["ok"] is False and first["run_id"] in {p["run_id"] for p in edited["run_problems"]}
    assert [p["run_id"] for p in edited["waived_run_problems"]] == [second["run_id"]]
    pp.runs.write_text(honest_registry + json.dumps({**second, "metrics": {**second["metrics"], "accuracy": 0.9999}}) + "\n")
    reused = pipeline.check_integrity(ws, waiver)
    assert reused["ok"] is False and second["run_id"] in {p["run_id"] for p in reused["run_problems"]}
    # ... also when the second row hides behind a separator that only the text reader splits on, or the file has a line that is no row
    forged = json.dumps({**second, "metrics": {**second["metrics"], "accuracy": 0.9999}})
    for sep in ("\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029", "\r"):
        pp.runs.write_text(honest_registry + '{"run_id": "zz"}' + sep + forged + "\n")
        assert len([r for r in registry.read_rows(pp.runs) if r.get("run_id") == second["run_id"]]) == 2, repr(sep)
        assert second["run_id"] not in pipeline.waived_records(ws, waiver), repr(sep)
        hidden = pipeline.check_integrity(ws, waiver)
        assert hidden["ok"] is False and second["run_id"] in {p["run_id"] for p in hidden["run_problems"]}, repr(sep)
    for junk in ("not a row\n", "[1, 2]\n", '"text"\n'):
        pp.runs.write_text(honest_registry + junk)
        assert pipeline.waived_records(ws, waiver) == set(), junk
    pp.runs.write_text(honest_registry.replace("\n", " \r\n"))            # the same rows with other line ends are the same records
    assert pipeline.waived_records(ws, waiver) == {first["run_id"], second["run_id"]}
    pp.runs.write_text(honest_registry)
    assert pipeline.check_integrity(ws, waiver)["ok"] is True
    assert pipeline.waived_records(ws, None) == set() and pipeline.waived_records(ws, waiver) == {first["run_id"], second["run_id"]}

    # a waiver does not cover anything but the record check: a changed number in the paper still fails
    monkeypatch.delenv(checks.WAIVED_ENV)
    results = pp.paper / "sections" / "results.tex"
    results.write_text(results.read_text() + "\nOur method reaches 0.123456 accuracy.\n")
    still = pipeline.check_integrity(ws, waiver)
    assert still["ok"] is False and still["untraced"]

    # the reviewers are told, with the records and who waived them
    summary = library.integrity_summary({"integrity": integ})
    assert summary["waived_run_problems"] == integ["waived_run_problems"] and summary["waiver"]["approved_by"] == "owner"
    told = review.integrity_text(summary)
    assert "NOT checked" in told and "owner" in told and "log file race" in told and first["run_id"] in told
    assert "NOT checked" not in review.integrity_text(library.integrity_summary({"integrity": pipeline.check_integrity(ws)}))
    assert str((ws / "integrity_waivers.json").resolve()) in security.protected_paths(ws)      # no agent may read or write the file


def test_a_waiver_entry_counts_only_when_it_names_runs_and_says_who_and_why(tmp_path):
    pin = "a" * 64
    good = {"records": {"ab12cd34ef": pin, "0a1c9ebd19": "0" * 64}, "approved_by": "mihir-chauhan", "approved_at": "2026-10-10T23:30",
            "reason": "log race"}
    (tmp_path / pipeline.WAIVERS_FILE).write_text(json.dumps({
        "p-good": good, "p-anon": {**good, "approved_by": " "}, "p-who": {**good, "approved_by": {"x": 1}}, "p-why": {**good, "reason": ""},
        "p-none": {**good, "records": {}}, "p-all": {**good, "records": "*"}, "p-ids": {"run_ids": ["ab12cd34ef"], **{k: v for k, v in good.items() if k != "records"}},
        "p-odd": {**good, "records": {"../x": pin}}, "p-nopin": {**good, "records": {"ab12cd34ef": "abc"}},
        "p-nullpin": {**good, "records": {"ab12cd34ef": None}}, "p-list": ["ab12cd34ef"]}))
    assert pipeline.integrity_waiver(tmp_path, "p-good") == {**good, "records": {"0a1c9ebd19": "0" * 64, "ab12cd34ef": pin},
                                                             "run_ids": ["0a1c9ebd19", "ab12cd34ef"]}
    for pid in ("p-anon", "p-who", "p-why", "p-none", "p-all", "p-ids", "p-odd", "p-nopin", "p-nullpin", "p-list", "p-other"):
        assert pipeline.integrity_waiver(tmp_path, pid) is None, pid
    assert pipeline.integrity_waiver(tmp_path / "nowhere", "p-good") is None
    (tmp_path / pipeline.WAIVERS_FILE).write_text("not json")
    assert pipeline.integrity_waiver(tmp_path, "p-good") is None


def test_the_platforms_check_takes_no_waiver_from_the_environment(study, monkeypatch):
    """`verify_workspace` end to end: RH_WAIVED_RUNS in the server's environment lets nothing through, the owner's waiver does."""
    ws, pp = study, ProjectPaths(study)
    row = rows_of(ws)[0]
    log = ws / row["provenance"]["log"]
    log.write_text(log.read_text() + "overwritten by a second run\n")
    monkeypatch.setenv(checks.WAIVED_ENV, row["run_id"])
    monkeypatch.setattr(pipeline, "build_paper", lambda ws: (False, "not built in this test"))
    monkeypatch.setattr(pipeline, "reexecute_runs", lambda ws: [])
    out = pipeline.verify_workspace(ws)
    assert out["integrity"]["ok"] is False and any(f.startswith(f"run record {row['run_id']}") for f in out["rh_check"]["fails"])
    waiver = {"records": {row["run_id"]: pipeline.registry_line_hashes(pp.runs)[row["run_id"]][0]}, "approved_by": "owner",
              "approved_at": "", "reason": "log file race"}
    out = pipeline.verify_workspace(ws, None, waiver)
    assert out["integrity"]["ok"] is True and not any("run record" in f for f in out["rh_check"]["fails"])
    assert any(row["run_id"] in w and "waived" in w for w in out["rh_check"]["warns"])
    assert [p["run_id"] for p in out["integrity"]["waived_run_problems"]] == [row["run_id"]]


def test_a_row_whose_run_id_is_not_a_string_is_reported_not_raised(study):
    """With or without a waiver: the registry is the author's file, and an id that cannot be a set member must fail like any other row."""
    ws, pp = study, ProjectPaths(study)
    rows = rows_of(ws)
    honest = rows[1]["run_id"]
    rows[0]["run_id"] = ["x"]
    rows[0]["provenance"]["log_sha256"] = "0" * 64
    write_rows(ws, rows)
    for waived in (None, set(), {honest, "x"}):
        fails = checks.run(pp, waived=waived)[0]
        assert any(f.startswith("run record ['x']") and "log hash mismatch" in f for f in fails), waived
    integ = pipeline.check_integrity(ws)
    assert integ["ok"] is False and [p["run_id"] for p in integ["run_problems"]] == [["x"]]
    kept, let = checks.split_waived([{"run_id": {"a": 1}, "problems": ["p"]}, {"run_id": "x", "problems": ["p"]}], {"x"})
    assert [p["run_id"] for p in kept] == [{"a": 1}] and [p["run_id"] for p in let] == ["x"]
