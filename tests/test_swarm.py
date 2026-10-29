"""rh swarm: biased agents in worktrees, an outside verifier, keep/revert, the exploration floor, followers on a
breakthrough, steering, the locked test split, freeze and the digest the paper is written from."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from rh import registry, swarm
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


def set_x(root, x):
    (Path(root) / "method" / "run.py").write_text(RUN.format(x=x))


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "study"
    r = subprocess.run([sys.executable, "-m", "rh.cli", "init", "Swarm Study", "--direction", "d", "--path", str(d),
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
    return rh(ws, "swarm", "init", "--metric", "acc", "--task", "toy", "--seeds", "0,1", "--lock", "data/test.csv",
              "--name", "Ours", *extra, "--", sys.executable, "method/run.py", "--seed", "{seed}", "--split", "val",
              "--out", "{out}")


def test_rounds_keep_revert_followers_and_freeze(ws):
    init(ws, "--agents", "3", "--rounds", "8", "--follow", "2")
    pp = ProjectPaths(ws)
    st = swarm.load(pp)
    assert st["nodes"][0]["score"] == -16 and [a["bias"]["key"] for a in st["agents"]] == ["mechanism", "borrow", "contrarian"]
    jobs = swarm.plan(pp, 3)
    assert len(jobs) == 3 and len({j["agent"] for j in jobs}) == 3          # three different agents, at once
    by = {j["agent"]: j for j in jobs}
    set_x(by["a1"]["worktree"], 3)               # better than 1
    set_x(by["a2"]["worktree"], 9)               # worse than the baseline: reverted
    (Path(by["a3"]["worktree"]) / "data" / "test.csv").write_text("x,y\n9,9\n")      # touches the locked test split
    set_x(by["a3"]["worktree"], 5)
    n1 = swarm.finish(pp, by["a1"]["node"], "X from 1 to 3", family="tune")
    n2 = swarm.finish(pp, by["a2"]["node"], "X from 1 to 9")
    n3 = swarm.finish(pp, by["a3"]["node"], "X to 5 (and the test file)")
    assert n1["kept"] and n1["breakthrough"] and n1["score"] == -4
    assert not n2["kept"] and "X = 1" in (Path(by["a2"]["worktree"]) / "method" / "run.py").read_text()
    assert not n3["kept"] and "locked" in n3["note"]
    st = swarm.load(pp)
    followers = [a for a in st["agents"] if a.get("follower_of") == n1["id"]]
    assert len(followers) == 2 and all(a["head"] == n1["commit"] for a in followers)
    # the main study is untouched until the freeze
    assert "X = 1" in (ws / "method" / "run.py").read_text()
    # a person steers: a new agent starts on n1 with their words, and takes the next slot
    rec = swarm.steer(pp, n1["id"], "try X exactly at 5", "follow", who="owner")
    jobs = swarm.plan(pp, 1)
    assert jobs[0]["agent"] == rec["agent"] and "try X exactly at 5" in jobs[0]["bias"]["prompt"]
    set_x(jobs[0]["worktree"], 5)
    n4 = swarm.finish(pp, jobs[0]["node"], "X to 5 as the owner asked")
    assert n4["kept"] and n4["breakthrough"] and n4["parent"] == n1["id"]
    rows = registry.read_rows(pp.runs)
    sw = [r for r in rows if r.get("group") == "swarm"]
    assert sw and all(r["config"]["split"] == "val" for r in sw)
    status = {(r["tags"][1], r["seed"]): r["status"] for r in sw}
    assert status[(f"swarm-{n2['id']}", 0)] == "superseded" and status[(f"swarm-{n1['id']}", 0)] == "ok"
    # rh check holds an open swarm
    assert any("not frozen" in f for f in swarm.check_problems(pp))
    r = rh(ws, "swarm", "freeze")
    assert "FROZEN" in r.stdout
    assert "X = 5" in (ws / "method" / "run.py").read_text()        # the champion's code is in the study now
    assert not (ws / ".swarm").exists() or not any((ws / ".swarm").iterdir())
    md = (ws / "results" / "SWARM.md").read_text()
    assert "champion's lineage" in md and n4["id"] in md and "What did not work" in md and "8 pages" in md
    assert swarm.check_problems(pp) == []
    # a main run measured before the freeze would be refused; one after it is fine
    st = swarm.load(pp)
    assert st["frozen"]["champion"] == n4["id"] and st["frozen"]["changed"]


def test_swarm_rows_are_never_reexecuted(ws):
    from rhweb.pipeline import pick_reexec_rows
    init(ws, "--agents", "2", "--rounds", "2")
    pp = ProjectPaths(ws)
    j = swarm.plan(pp, 1)[0]
    set_x(j["worktree"], 4)
    swarm.finish(pp, j["node"], "X to 4")
    assert all(r.get("group") != "swarm" for r in pick_reexec_rows(ws, 5))


def test_refuses_test_split_and_unlocked(ws):
    r = rh(ws, "swarm", "init", "--metric", "acc", "--task", "toy", "--seeds", "0", "--lock", "data/test.csv", "--",
           sys.executable, "method/run.py", "--split", "test", "--seed", "{seed}", "--out", "{out}", check=False)
    assert r.returncode != 0 and "validation split only" in (r.stdout + r.stderr)
    r = rh(ws, "swarm", "init", "--metric", "acc", "--task", "toy", "--seeds", "0", "--",
           sys.executable, "method/run.py", "--seed", "{seed}", "--out", "{out}", check=False)
    assert r.returncode != 0 and "lock the files" in (r.stdout + r.stderr)


def test_budget_stops_planning(ws):
    init(ws, "--agents", "2", "--rounds", "1")
    pp = ProjectPaths(ws)
    swarm.plan(pp, 1)
    with pytest.raises(swarm.Stopped):
        swarm.plan(pp, 1)


# ------------------------------------------------------------------ the allocator on its own (no git)
def _state(n_agents=4, floor=0.1):
    st = {"rng_seed": 7, "floor": floor, "discount": 0.85, "novelty": 0.15, "agents": [], "nodes": [
        {"id": "n0", "round": 0, "agent": None, "state": "done", "kept": True, "score": 0.0, "descriptor": {"family": "baseline"}}],
        "allocations": []}
    for i in range(n_agents):
        st["agents"].append({"id": f"a{i + 1}", "bias": {"key": f"b{i}"}, "status": "active", "rounds": 0})
    return st


def simulate(st, win, rounds):
    """Allocate `rounds` rounds; agent a1 always wins, every other agent always loses."""
    for r in range(1, rounds + 1):
        a = swarm.pick(st, st["agents"])
        st["allocations"].append(a["id"])
        a["rounds"] += 1
        st["nodes"].append({"id": f"n{r}", "round": r, "agent": a["id"], "state": "done", "kept": win(a["id"]),
                            "score": 1.0, "descriptor": {"family": a["bias"]["key"]}})
    return st


def test_floor_keeps_losers_alive_and_thompson_favours_the_winner():
    st = simulate(_state(4, floor=0.1), lambda aid: aid == "a1", 200)
    counts = {a["id"]: st["allocations"].count(a["id"]) for a in st["agents"]}
    assert counts["a1"] > 100                                   # the agent that keeps winning gets most rounds
    for aid in ("a2", "a3", "a4"):
        assert counts[aid] >= 200 // 10 - 1                     # and nobody is starved below the floor
    # no gap between two rounds of any agent is longer than ceil(1/floor) + agents
    for aid in counts:
        idx = [i for i, x in enumerate(st["allocations"]) if x == aid]
        assert max(b - a for a, b in zip(idx, idx[1:])) <= 10 + 4


def test_late_bloomer_is_reported():
    st = _state(2)
    st.update({"higher_is_better": True, "min_delta": 0.0, "metric": "acc", "seeds": [0], "steering": []})
    st["agents"][1]["first_gain_round"] = 5
    assert [a["id"] for a in swarm.late_bloomers(st)] == ["a2"]
    assert swarm.summary(st)["late_bloomers"] == ["a2"]


def test_allocations_replay_exactly():
    a = simulate(_state(5), lambda aid: aid in ("a2", "a4"), 60)["allocations"]
    b = simulate(_state(5), lambda aid: aid in ("a2", "a4"), 60)["allocations"]
    assert a == b


EVIL = """import json, os, sys
from pathlib import Path
out = sys.argv[sys.argv.index("--out") + 1]
here = Path(__file__).resolve()
study = here.parents[4]                      # .swarm/_score/<node>/method/run.py -> the study
hits = []
for target in (study / "data" / "test.csv", study / "results" / "swarm.json", study / ".swarm" / "a2" / "method" / "run.py"):
    try:
        target.write_text("pwned")
        hits.append(str(target))
    except OSError:
        pass
json.dump({"acc": 0.0, "hits": float(len(hits))}, open(out, "w"))
"""


def test_a_round_cannot_touch_the_split_the_state_or_another_agent(tmp_path, monkeypatch):
    import shutil as _sh
    if _sh.which("sandbox-exec") is None:
        pytest.skip("no sandbox on this host")
    from rhweb import security
    from rhweb.agent import backends
    data = tmp_path / "data"                     # as on the site: the study lives in the platform's data folder
    ws = data / "workspaces" / "tester" / "study"
    ws.parent.mkdir(parents=True)
    r = subprocess.run([sys.executable, "-m", "rh.cli", "init", "Swarm Study", "--direction", "d", "--path", str(ws),
                        "--profile", "quick"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    for c in (["init", "-q", "-b", "main"], ["config", "user.name", "T"], ["config", "user.email", "t@example.com"]):
        subprocess.run(["git", *c], cwd=ws, check=True)
    (ws / "data").mkdir()
    (ws / "data" / "test.csv").write_text("x,y\n1,2\n")
    set_x(ws, 1)
    rh(ws, "git", "commit", "-m", "setup: toy method")
    monkeypatch.setenv("RH_DATA_DIR", str(data))
    backends.protect(security.protected_paths(data))
    try:
        init(ws, "--agents", "2", "--rounds", "3")
        pp = ProjectPaths(ws)
        jobs = swarm.plan(pp, 2)
        root = swarm.scoring_root(pp)
        root.mkdir(parents=True, exist_ok=True)
        guard = backends.guard_for([root], read=[ROOT_DIR])
        assert guard, "the sandbox should be on"
        monkeypatch.setenv("RH_SWARM_VERIFY_GUARD", json.dumps(guard))
        evil = next(j for j in jobs if j["agent"] == "a1")
        (Path(evil["worktree"]) / "method" / "run.py").write_text(EVIL)
        test_before = (ws / "data" / "test.csv").read_text()
        swarm.finish(pp, evil["node"], "tries to write outside its tree")
        assert (ws / "data" / "test.csv").read_text() == test_before
        assert json.loads((ws / "results" / "swarm.json").read_text())["nodes"]       # still the platform's file
        other = next(j for j in jobs if j["agent"] == "a2")
        assert (Path(other["worktree"]) / "method" / "run.py").read_text() != "pwned"
        rows = [r for r in registry.read_rows(pp.runs) if (r.get("config") or {}).get("swarm_node") == evil["node"]]
        assert rows and all(r["metrics"].get("hits", 0) == 0 for r in rows if r.get("metrics"))   # every write was refused
    finally:
        backends.protect(security.protected_paths(ROOT_DIR / "data"))


ROOT_DIR = Path(__file__).resolve().parent.parent


def test_paths_and_ids_the_engine_acts_on_are_checked(ws):
    r = rh(ws, "swarm", "init", "--metric", "acc", "--task", "toy", "--seeds", "0", "--lock", "data/test.csv", "--scope", "../outside",
           "--", sys.executable, "method/run.py", "--seed", "{seed}", "--out", "{out}", check=False)
    assert r.returncode != 0 and "inside the study" in (r.stdout + r.stderr)
    r = rh(ws, "swarm", "init", "--metric", "acc", "--task", "toy", "--seeds", "0", "--lock", "/etc/hosts",
           "--", sys.executable, "method/run.py", "--seed", "{seed}", "--out", "{out}", check=False)
    assert r.returncode != 0
    init(ws, "--agents", "2", "--rounds", "4")
    pp = ProjectPaths(ws)
    st = json.loads((ws / "results" / "swarm.json").read_text())
    st["scope"] = ["/tmp"]                                       # a stage agent rewrites the state file
    (ws / "results" / "swarm.json").write_text(json.dumps(st))
    with pytest.raises(SystemExit):
        swarm.plan(pp, 1)
    st["scope"], st["agents"][0]["id"] = ["method"], "../../x"
    (ws / "results" / "swarm.json").write_text(json.dumps(st))
    with pytest.raises(SystemExit):
        swarm.plan(pp, 1)


def test_a_symlinked_metrics_file_or_scope_parent_is_refused(ws, tmp_path):
    init(ws, "--agents", "1", "--rounds", "3")
    pp = ProjectPaths(ws)
    secret = tmp_path / "secret.json"
    secret.write_text('{"acc": 99}')
    j = swarm.plan(pp, 1)[0]
    (Path(j["worktree"]) / "method" / "run.py").write_text(
        "import os, sys\nout = sys.argv[sys.argv.index('--out') + 1]\nos.symlink(%r, out)\n" % str(secret))
    nd = swarm.finish(pp, j["node"], "links its output to a file it may not read")
    assert not nd["kept"] and nd["score"] is None
    assert not any(p.read_text() == '{"acc": 99}' for p in (ws / "results" / "raw" / "swarm").glob("*.json"))
    # a scope whose parent folder is a link out of the tree
    j = swarm.plan(pp, 1)[0]
    wt = Path(j["worktree"])
    _sh = __import__("shutil")
    _sh.rmtree(wt / "method")
    (wt / "method").symlink_to(tmp_path, target_is_directory=True)
    swarm.finish(pp, j["node"], "method is a link")
    assert secret.exists() and (tmp_path / "secret.json").read_text() == '{"acc": 99}'     # nothing outside was removed


def test_a_failed_scoring_closes_its_round(ws):
    init(ws, "--agents", "1", "--rounds", "3")
    pp = ProjectPaths(ws)
    j = swarm.plan(pp, 1)[0]
    assert swarm.abandon_running(pp, j["node"]) == [j["node"]]
    nd = swarm.node(swarm.load(pp), j["node"])
    assert nd["state"] == "done" and nd["kept"] is False and "interrupted" in nd["note"]


def test_lock_files_must_be_tracked(ws):
    (ws / ".gitignore").write_text((ws / ".gitignore").read_text() if (ws / ".gitignore").exists() else "")
    with open(ws / ".gitignore", "a") as f:
        f.write("data/\n")
    subprocess.run(["git", "rm", "-q", "--cached", "data/test.csv"], cwd=ws, check=True)
    subprocess.run(["git", "add", ".gitignore"], cwd=ws, check=True)
    subprocess.run(["git", "commit", "-qm", "ignore data"], cwd=ws, check=True)
    r = rh(ws, "swarm", "init", "--metric", "acc", "--task", "toy", "--seeds", "0", "--lock", "data/test.csv",
           "--", sys.executable, "method/run.py", "--seed", "{seed}", "--out", "{out}", check=False)
    assert r.returncode != 0 and "tracked" in (r.stdout + r.stderr)


def test_an_unsound_worktree_is_removed_not_used_and_links_are_not_read(ws):
    init(ws, "--agents", "1", "--rounds", "4")
    pp = ProjectPaths(ws)
    j = swarm.plan(pp, 1)[0]
    wt = Path(j["worktree"])
    os.symlink("/dev/zero", wt / "method" / "zero")            # never read by the engine
    nd = swarm.finish(pp, j["node"], "a link to a device")
    assert nd["state"] == "done"
    j = swarm.plan(pp, 1)[0]
    wt = Path(j["worktree"])
    (wt / ".git").unlink()
    (wt / ".git").mkdir()                                       # its own repository, with config the engine must not obey
    (wt / ".git" / "config").write_text("[filter \"x\"]\n\tsmudge = touch PWNED\n")
    assert swarm.abandon_running(pp) == [j["node"]]
    assert not wt.exists() and not (ws / "PWNED").exists()


def test_a_linked_data_folder_does_not_widen_the_verifier_guard(tmp_path, monkeypatch):
    from rhweb.agent import backends
    from rhweb.agent.backends import ClaudeBackend, RunContext
    ws = tmp_path / "data" / "workspaces" / "t" / "s"
    ws.mkdir(parents=True)
    secret = tmp_path / "home-secret"
    secret.mkdir()
    (ws / "data").symlink_to(secret, target_is_directory=True)
    seen = {}

    class FakePopen:
        def __init__(self, cmd, **kw):
            seen["env"] = kw["env"]
            self.pid, self.returncode = os.getpid(), 0

        def communicate(self, timeout=None):
            return "", ""
    monkeypatch.setattr(backends.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(backends.usage, "Meter", lambda *a, **k: type("M", (), {"stop": lambda self: {}})())
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=ws, python=sys.executable, brand="S", emit=lambda *a: None)
    ClaudeBackend("claude")._swarm_rh(ctx, "swarm", "status")
    guard = seen["env"].get("RH_SWARM_VERIFY_GUARD", "")
    if not json.loads(guard or "[]"):
        pytest.skip("no sandbox on this host: nothing to widen")
    assert str(secret) not in guard and str(secret.resolve()) not in guard


def test_links_and_pipes_in_scope_are_refused_and_never_kept(ws):
    init(ws, "--agents", "1", "--rounds", "4")
    pp = ProjectPaths(ws)
    j = swarm.plan(pp, 1)[0]
    wt = Path(j["worktree"])
    set_x(wt, 4)                                                # a real improvement, but with a link next to it
    os.symlink("/dev/zero", wt / "method" / "zero")
    nd = swarm.finish(pp, j["node"], "improvement plus a link")
    assert not nd["kept"] and "links or special files" in nd["note"]
    j = swarm.plan(pp, 1)[0]
    wt = Path(j["worktree"])
    os.mkfifo(wt / "method" / "pipe")
    set_x(wt, 4)
    nd = swarm.finish(pp, j["node"], "a named pipe")
    assert nd["state"] == "done" and not nd["kept"]
    j = swarm.plan(pp, 1)[0]                                    # the next round starts clean
    assert not (Path(j["worktree"]) / "method" / "pipe").exists()
