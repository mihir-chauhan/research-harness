"""rh additions: standalone projects, venues, quick profile checks, knowledge registry."""
import json
import subprocess
import sys

import pytest
import yaml

from rh import checks, knowledge, venues
from rh.paths import ProjectPaths, find_project, git_root, is_standalone


def rh(ws, *args, check=True):
    r = subprocess.run([sys.executable, "-m", "rh.cli", *args], cwd=ws, capture_output=True, text=True,
                       env={**__import__("os").environ, "RH_PROJECT": str(ws), "MPLBACKEND": "Agg"})
    if check:
        assert r.returncode == 0, r.stdout + r.stderr
    return r


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "study"
    r = subprocess.run([sys.executable, "-m", "rh.cli", "init", "My Study", "--direction", "test direction", "--path", str(d),
                        "--profile", "quick"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return d


def test_standalone_project(ws, monkeypatch):
    assert (ws / "state.json").exists() and (ws / "research.yaml").exists()
    st = json.loads((ws / "state.json").read_text())
    assert st["profile"] == "quick" and st["venue"] == "ieee-icra" and st["gates"] == []
    ry = yaml.safe_load((ws / "research.yaml").read_text())
    assert ry["profile"] == "quick" and ry["compute"]["gpus"] == 0
    assert is_standalone(ws) and git_root(ws) == ws
    monkeypatch.delenv("RH_PROJECT", raising=False)
    monkeypatch.chdir(ws / "method")
    assert find_project() == ws                      # found from a subdirectory without RH_PROJECT


def test_venues():
    assert venues.get(None)["id"] == "ieee-icra"
    assert venues.get("preprint")["available"]
    with pytest.raises(SystemExit):
        venues.get("iclr")                           # a slot, not installed
    with pytest.raises(SystemExit):
        venues.get("nope")


def test_paper_init_preprint_shares_sections(ws):
    rh(ws, "paper", "init", "--venue", "preprint")
    main = (ws / "paper" / "main.tex").read_text()
    assert "{article}" in main and (ws / "paper" / "sections" / "abstract.tex").exists() and (ws / "paper" / "refs.bib").exists()


def test_quick_profile_check(ws):
    pp = ProjectPaths(ws)
    fails, _ = checks.run(pp)
    assert any("no rows" in f for f in fails)
    for seed in range(3):
        rh(ws, "log", "--kind", "method", "--name", "Ours", "--task", "T", "--seed", str(seed), "--metric", "acc=0.9")
    fails, _ = checks.run(pp)
    assert any("no baseline runs" in f for f in fails)
    for seed in range(2):
        rh(ws, "log", "--kind", "baseline", "--name", "Base", "--task", "T", "--seed", str(seed), "--metric", "acc=0.8")
    fails, _ = checks.run(pp)
    assert any("'Base': 2 seeds < 3" in f for f in fails)
    rh(ws, "log", "--kind", "baseline", "--name", "Base", "--task", "T", "--seed", "2", "--metric", "acc=0.81")
    fails, _ = checks.run(pp)
    assert not [f for f in fails if "baseline" in f or "seeds" in f]
    # the full profile still demands baselines/<name>/baseline.yaml
    fails, _ = checks.run(pp, profile="full")
    assert any("baseline.yaml" in f for f in fails)


def test_check_flags_unverified_citations_and_loose_numbers(ws):
    pp = ProjectPaths(ws)
    rh(ws, "paper", "init")
    for seed in range(3):
        rh(ws, "log", "--kind", "method", "--name", "Ours", "--task", "T", "--seed", str(seed), "--metric", "acc=0.912")
        rh(ws, "log", "--kind", "baseline", "--name", "Base", "--task", "T", "--seed", str(seed), "--metric", "acc=0.8")
    (pp.paper / "refs.bib").write_text("@article{a2020b, title={Real Paper}, author={A, B}, year={2020}, eprint={2001.00001}}\n")
    (pp.paper / "sections" / "introduction.tex").write_text(r"Prior work~\cite{a2020b} reports 0.912 accuracy; we add 0.777 on top.")
    fails, warns = checks.run(pp)
    assert any("citations not verified" in f for f in fails)        # no citations.json yet
    loose = [f for f in fails if "untraced numbers" in f]              # a hard fail since the number gate, not a warning
    assert loose and "0.777" in loose[0] and "0.912" not in loose[0]  # 0.912 is in the registry, 0.777 is not
    assert any("hand-logged results" in f for f in fails)             # and `rh log` rows cannot back a paper


def test_git_commit_uses_the_standalone_repo(ws):
    for c in (["init", "-q", "-b", "main"], ["config", "user.name", "T"], ["config", "user.email", "t@example.com"]):
        subprocess.run(["git", *c], cwd=ws, check=True)
    r = rh(ws, "git", "commit", "-m", "setup: first commit")
    assert json.loads(r.stdout)["committed"] is True
    assert subprocess.run(["git", "log", "--oneline"], cwd=ws, capture_output=True, text=True).stdout.count("\n") == 1
    r = rh(ws, "git", "commit", "-m", "written by claude", check=False)
    assert r.returncode != 0                          # the commit-message guard still applies


def test_knowledge_registry_is_valid():
    reg = knowledge.load_all()
    assert len(reg) >= 10, "expected the curated field files to be present"
    problems = [f"{fid}: {e}" for fid, data in reg.items() for e in knowledge.validate(data)]
    assert not problems, "\n".join(problems[:40])
    for fid, data in reg.items():
        assert data["field"] == fid


def test_knowledge_routing():
    top = knowledge.route("natural-language communication between multiple robots for cooperative manipulation")
    assert top and top[0][1] in {"robotics", "multi-agent"}
    assert "quick study" in knowledge.context_for("physics-informed neural network for the heat equation")
    assert knowledge.route("") == []
