"""rh climb: verifier on the validation split, keep/revert by score, budget stops, locked test split, rh check."""
import json
import os
import subprocess
import sys

import pytest

from rh import climb, registry
from rh.paths import ProjectPaths

RUN = """import json, os, sys
X = {x}
out = sys.argv[sys.argv.index("--out") + 1]
seed = int(sys.argv[sys.argv.index("--seed") + 1])
assert os.environ.get("RH_SPLIT") == "val"
json.dump({{"acc": -(X - 5) ** 2 + 0.0 * seed}}, open(out, "w"))
"""


def rh(ws, *args, check=True):
    r = subprocess.run([sys.executable, "-m", "rh.cli", *args], cwd=ws, capture_output=True, text=True,
                       env={**os.environ, "RH_PROJECT": str(ws), "MPLBACKEND": "Agg"})
    if check:
        assert r.returncode == 0, r.stdout + r.stderr
    return r


def set_x(ws, x):
    (ws / "method" / "run.py").write_text(RUN.format(x=x))


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "study"
    r = subprocess.run([sys.executable, "-m", "rh.cli", "init", "Climb Study", "--direction", "d", "--path", str(d),
                        "--profile", "quick"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    for c in (["init", "-q", "-b", "main"], ["config", "user.name", "T"], ["config", "user.email", "t@example.com"]):
        subprocess.run(["git", *c], cwd=d, check=True)
    (d / "data").mkdir()
    (d / "data" / "test.csv").write_text("x,y\n1,2\n")
    set_x(d, 1)
    rh(d, "git", "commit", "-m", "setup: toy method")
    return d


def init(ws, *extra):
    return rh(ws, "climb", "init", "--metric", "acc", "--task", "toy", "--seeds", "0,1", "--lock", "data/test.csv",
              "--name", "Ours", *extra, "--", sys.executable, "method/run.py", "--seed", "{seed}", "--split", "val",
              "--out", "{out}")


def test_keep_revert_freeze(ws):
    init(ws, "--rounds", "3", "--patience", "2")
    st = climb.load(ProjectPaths(ws))
    assert st["champion"]["score"] == -16 and st["higher_is_better"] is True
    set_x(ws, 3)
    r = rh(ws, "climb", "try", "X from 1 to 3")
    assert "KEPT" in r.stdout and "vs champion round 0 -16" in r.stdout
    set_x(ws, 10)
    (ws / "method" / "extra.py").write_text("print(1)\n")      # a new file in the reverted round goes too
    r = rh(ws, "climb", "try", "X from 3 to 10")
    assert "REVERTED" in r.stdout
    assert "X = 3" in (ws / "method" / "run.py").read_text() and not (ws / "method" / "extra.py").exists()
    rows = registry.read_rows(ProjectPaths(ws).runs)
    status = {(r["tags"][1], r["seed"]): r["status"] for r in rows if r["group"] == "climb"}
    assert status[("climb-r0", 0)] == "superseded" and status[("climb-r2", 1)] == "superseded"
    assert status[("climb-r1", 0)] == "ok"                       # only the champion's rows can be re-executed
    assert all(r["config"]["split"] == "val" for r in rows if r["group"] == "climb")
    r = rh(ws, "climb", "try", "nothing changed", check=False)
    assert r.returncode != 0 and "make one change" in r.stderr
    from rh import checks
    assert any("not frozen" in f for f in climb.check_problems(ProjectPaths(ws)))
    rh(ws, "climb", "freeze")
    assert climb.check_problems(ProjectPaths(ws)) == []
    st = climb.load(ProjectPaths(ws))
    assert st["frozen"]["changed"] and st["frozen"]["champion_round"] == 1
    r = rh(ws, "climb", "try", "after freeze", check=False)
    assert r.returncode == climb.STOP_EXIT and "frozen" in r.stdout


def test_main_runs_before_freeze_and_locked_split(ws):
    out = ws / "results" / "raw" / "main.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    rh(ws, "run", "--kind", "method", "--name", "Ours", "--group", "main", "--task", "toy", "--seed", "0",
       "--metrics-file", str(out), "--", sys.executable, "-c", f"import json; json.dump({{'acc': 1}}, open('{out}', 'w'))")
    init(ws)
    set_x(ws, 4)
    rh(ws, "climb", "try", "X to 4")
    rh(ws, "climb", "freeze")
    probs = climb.check_problems(ProjectPaths(ws))
    assert any("before the climb was frozen" in p for p in probs)
    (ws / "data" / "test.csv").write_text("x,y\n9,9\n")
    assert any("locked test-split" in p for p in climb.check_problems(ProjectPaths(ws)))


def test_budget_stop_and_guards(ws):
    r = rh(ws, "climb", "init", "--metric", "acc", "--task", "toy", "--lock", "data/test.csv", "--", sys.executable,
           "method/run.py", "--seed", "{seed}", "--split", "test", "--out", "{out}", check=False)
    assert r.returncode != 0 and "validation split only" in r.stderr
    r = rh(ws, "climb", "init", "--metric", "acc", "--task", "toy", "--seeds", "0", "--", sys.executable,
           "method/run.py", "--seed", "{seed}", "--out", "{out}", check=False)
    assert r.returncode != 0 and "--lock" in r.stderr
    init(ws, "--rounds", "1")
    set_x(ws, 0)
    r = rh(ws, "climb", "try", "X to 0", check=False)
    assert r.returncode == climb.STOP_EXIT and "REVERTED" in r.stdout and "round budget" in r.stdout
    set_x(ws, 5)
    r = rh(ws, "climb", "try", "X to 5", check=False)
    assert r.returncode == climb.STOP_EXIT and "No round was run" in r.stdout
    r = rh(ws, "climb", "freeze", check=False)
    assert r.returncode != 0 and "rh climb revert" in r.stderr
    assert "method/run.py" in rh(ws, "climb", "revert").stdout and "X = 1" in (ws / "method" / "run.py").read_text()
    rh(ws, "climb", "freeze")



def test_second_init_while_open(ws):
    init(ws)
    r = rh(ws, "climb", "init", "--metric", "acc", "--task", "toy", "--seeds", "0", "--lock", "data/test.csv", "--",
           sys.executable, "method/run.py", "--seed", "{seed}", "--out", "{out}", check=False)
    assert r.returncode != 0 and "already open" in r.stderr


def test_target_stops(ws):
    init(ws, "--target", "-1")
    set_x(ws, 5)
    r = rh(ws, "climb", "try", "X to 5", check=False)
    assert r.returncode == climb.STOP_EXIT and "target" in r.stdout
    assert "FROZEN" in rh(ws, "climb", "freeze").stdout
    init(ws)                                                    # a new climb archives the frozen one
    assert len(climb.history(ProjectPaths(ws))) == 1
