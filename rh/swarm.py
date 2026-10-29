"""A swarm of agents that hillclimb one study together: `rh swarm init | plan | begin | finish | steer | freeze | status`.

`rh climb` is one agent improving its method against a verifier it cannot move. The swarm is the same
contract for a population: several agents, each started with a different bias (a stance on where the
improvement is: a mechanism borrowed from another field, a contrarian setting, the simplest thing, ...), each
on its own branch and git worktree (`.swarm/<agent>`), each round one change in scope that the platform
scores on the validation split (the outside judge: the agent never grades itself), kept when it beats the
agent's own best and reverted otherwise. The test split is hash-locked at init in every worktree, and the
main experiments come after `rh swarm freeze`, exactly like a climb.

Who gets the next round is decided by an allocator that is deliberately not greedy, because an agent that
is behind now may find the better basin later:
- Thompson sampling on each agent's (recency-discounted) record of kept rounds: lucky agents get more rounds;
- an exploration floor: every agent gets at least one round in every `ceil(1/floor)` allocations, however
  badly it is doing (nobody is retired; a late first gain is reported as a "late bloomer");
- a novelty bonus from a MAP-Elites archive (cells = approach family x size of the change): an agent working
  in a crowded cell is worth a little less than one in an empty one;
- followers: when a round sets a new best for the whole swarm, up to `follow` new agents start from that
  node with follower biases (refine it, stress it, transplant the runner-up's idea into it);
- steering: a person can point at any node ("pursue this", "adjust it to have X", "avoid this"); a steered
  follower starts there with the person's words as its bias and has the next free slot.

Every attempt is a node (parent, agent, bias, change, score per seed, kept or reverted, descriptor), so the
whole search tree is visible and the paper is written from it (`rh swarm digest` -> results/SWARM.md: the
champion's lineage, the elites of each cell, what never worked). Verifier runs are ordinary `rh run` rows
(group `swarm`, split val); reverted rounds are superseded at once, as in a climb.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import gitops, registry
from .climb import _existing, _hashes, _head, changed_files, restore
from .paths import ProjectPaths

GROUP = "swarm"
DIR = ".swarm"
DEFAULT_SCOPE = ("method", "experiments/configs")
DEFAULTS = {"agents": 4, "max_rounds": 24, "max_minutes": 90.0, "max_parallel": 3, "floor": 0.1, "follow": 2,
            "max_agents": 10, "min_delta": 0.0, "discount": 0.85, "novelty": 0.15}
STOP_EXIT = 3

# The starting stances. Each is a different prior about where the improvement is; together they spread the
# first rounds over different basins instead of five copies of the obvious move.
BIASES = [
    {"key": "mechanism", "label": "Mechanism first",
     "prompt": "Find the mechanism that limits the current method (read its failures, its curves) and change exactly that."},
    {"key": "borrow", "label": "Borrow from another field",
     "prompt": "Take a method that works for an analogous problem in another field (physics, control, statistics, "
               "biology, operations research) and transplant it. Name the field and the source in your change."},
    {"key": "contrarian", "label": "Contrarian",
     "prompt": "Assume the default choices of this field are wrong. Try the setting or design the literature avoids, "
               "and keep it only if the verifier agrees."},
    {"key": "simplify", "label": "Simplest thing",
     "prompt": "Remove or simplify a component. A smaller method that scores the same is progress; so is a baseline trick "
               "the method lacks."},
    {"key": "scale", "label": "Sweep the regime",
     "prompt": "Move along one axis at a time (step size, capacity, horizon, data) to find where the method's regime "
               "changes; keep the setting the verifier prefers."},
    {"key": "theory", "label": "Theory guided",
     "prompt": "Derive what an analysis of the problem predicts is optimal (a rate, a bound, a fixed point) and set the "
               "method there."},
]
FOLLOWER_BIASES = [
    {"key": "refine", "label": "Refine the breakthrough",
     "prompt": "This node is the best the swarm has found. Make the smallest change that improves it further."},
    {"key": "stress", "label": "Stress the breakthrough",
     "prompt": "This node is the best the swarm has found. Find the condition where it breaks and fix that."},
    {"key": "transplant", "label": "Combine with the runner-up",
     "prompt": "This node is the best the swarm has found. Bring the best idea of a different lineage into it."},
]


class Stopped(Exception):
    """The swarm's budget, target or freeze says stop: nothing was allocated."""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def state_path(pp: ProjectPaths) -> Path:
    return pp.results / "swarm.json"


def load(pp: ProjectPaths) -> dict | None:
    p = state_path(pp)
    if not p.exists():
        return None
    try:
        state = json.loads(p.read_text())
    except ValueError:
        raise SystemExit(f"{p} is not valid JSON: restore it from git (`git checkout -- results/swarm.json`)") from None
    if not isinstance(state, dict):
        raise SystemExit(f"{p} must contain a JSON object")
    return state


def save(pp: ProjectPaths, st: dict) -> None:
    p = state_path(pp)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, indent=2) + "\n")
    os.replace(tmp, p)              # several rounds finish at once: a reader never sees half a file


@contextlib.contextmanager
def locked(pp: ProjectPaths):
    """One writer of swarm.json at a time (rounds finish in parallel threads or processes)."""
    import fcntl
    pp.results.mkdir(parents=True, exist_ok=True)
    with open(pp.results / ".swarm.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _no_hooks() -> None:
    """Every git command of the swarm runs with no hooks and no fsmonitor: an agent's worktree is model-written, and a hook
    or a monitor it planted must never run as the platform (the climb's helpers inherit this through the environment)."""
    os.environ.update({"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "/dev/null",
                       "GIT_CONFIG_KEY_1": "core.fsmonitor", "GIT_CONFIG_VALUE_1": "false"})


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    _no_hooks()
    env = {**os.environ, "GIT_LITERAL_PATHSPECS": "1"}
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=check, env=env)


def _commit(root: Path, msg: str, paths: list[str] | None = None) -> bool:
    """A commit made by the platform (hooks off); the message is checked like `rh git commit` checks it."""
    if gitops.guard(msg):
        raise SystemExit("refusing commit: the message matches a forbidden pattern")
    _git(root, "add", "-A", "--", *(paths or ["."]))
    if not _git(root, "diff", "--cached", "--name-only").stdout.strip():
        return False
    _git(root, "commit", "-q", "-m", msg)
    return True


PRIVATE = ".swarm_private.json"      # the owner's own words (directions): never committed, never published


def _ignore_swarm_dir(root: Path) -> None:
    """Every name the swarm keeps out of git, each added if missing (a study whose .gitignore already had `.swarm/` still
    gets the private file's line)."""
    gi = root / ".gitignore"
    have = gi.read_text() if gi.exists() else ""
    want = [f"{DIR}/", "results/.swarm.lock", f"results/{PRIVATE}", "results/.swarm_platform.json"]
    missing = [w for w in want if w not in have.split()]
    if missing:
        gi.write_text(have + ("" if not have or have.endswith("\n") else "\n") + "\n".join(missing) + "\n")


def _private(pp: ProjectPaths) -> dict:
    try:
        return json.loads((pp.results / PRIVATE).read_text())
    except (OSError, ValueError):
        return {}


STEERED_CHANGE = "a change the study's owner asked for"


def _write_private(pp: ProjectPaths, key: str, text: str) -> None:
    _ignore_swarm_dir(pp.root)          # never committed, whatever the .gitignore had before
    if _git(pp.root, "ls-files", "--error-unmatch", f"results/{PRIVATE}", check=False).returncode == 0:
        _git(pp.root, "rm", "-q", "--cached", f"results/{PRIVATE}", check=False)       # tracked by hand once: not any more
    priv = _private(pp)
    priv[key] = text
    (pp.results / PRIVATE).write_text(json.dumps(priv, indent=2) + "\n")


def steered(a: dict) -> bool:
    """An agent a person's direction made: what it says about its changes may repeat that person's words."""
    return bool(a.get("steered")) or (a.get("bias") or {}).get("key") == "steered"


def change_text(pp: ProjectPaths, nd: dict) -> str:
    """A round's description as its own agent wrote it: for a steered agent that is kept in the private file only."""
    return _private(pp).get(f"change:{nd.get('id')}") or str(nd.get("change") or "")


def bias_for(pp: ProjectPaths, a: dict) -> dict:
    """An agent's bias as its agent reads it: a direction's words come from the private file, not from swarm.json
    (which is committed and published with the paper)."""
    b = dict(a.get("bias") or {})
    ref = b.pop("private", None)
    if ref:
        text = _private(pp).get(str(ref), "")
        b["prompt"] = b.get("prompt", "") + (f" The owner's words: {text}" if text else "")
    return b


# ------------------------------------------------------------------ verdicts and scores
def better(st: dict, score: float | None, ref: float | None) -> bool:
    if score is None or (isinstance(score, float) and math.isnan(score)):
        return False
    if ref is None:
        return True
    d = st["min_delta"]
    return score > ref + d if st["higher_is_better"] else score < ref - d


def best_node(st: dict) -> dict | None:
    kept = [n for n in st["nodes"] if n.get("kept") and n.get("score") is not None]
    if not kept:
        return None
    key = (lambda n: -n["score"]) if st["higher_is_better"] else (lambda n: n["score"])
    return sorted(kept, key=lambda n: (key(n), n["round"]))[0]


def node(st: dict, nid: str) -> dict:
    for n in st["nodes"]:
        if n["id"] == nid:
            return n
    raise SystemExit(f"no node {nid} in this swarm")


def agent(st: dict, aid: str) -> dict:
    for a in st["agents"]:
        if a["id"] == aid:
            return a
    raise SystemExit(f"no agent {aid} in this swarm")


def tries(st: dict) -> int:
    return len([n for n in st["nodes"] if n["round"] > 0 and n.get("state") != "running"])


def used_minutes(st: dict) -> float:
    return round(sum(n.get("minutes") or 0.0 for n in st["nodes"]), 2)


def target_met(st: dict) -> bool:
    t, b = st.get("target"), best_node(st)
    if t is None or b is None:
        return False
    return b["score"] >= t if st["higher_is_better"] else b["score"] <= t


def stop_reason(st: dict) -> str | None:
    if st.get("frozen"):
        return "the swarm is frozen"
    if target_met(st):
        return f"target {st['target']} reached"
    running = len([n for n in st["nodes"] if n.get("state") == "running"])
    if tries(st) + running >= st["max_rounds"]:
        return f"round budget used ({tries(st)}/{st['max_rounds']})"
    if used_minutes(st) >= st["max_minutes"]:
        return f"time budget used ({used_minutes(st)}/{st['max_minutes']} min)"
    return None


# ------------------------------------------------------------------ descriptors (MAP-Elites) and novelty
def size_bin(lines: int) -> str:
    return "small" if lines <= 10 else ("medium" if lines <= 60 else "large")


def cell(n: dict) -> str:
    d = n.get("descriptor") or {}
    return f"{d.get('family', '?')}|{d.get('size', '?')}"


def archive(st: dict) -> dict[str, dict]:
    """MAP-Elites: the best kept node of every cell (approach family x size of the change)."""
    out: dict[str, dict] = {}
    for n in st["nodes"]:
        if not n.get("kept") or n.get("score") is None or n["round"] == 0:
            continue
        c = cell(n)
        if c not in out or better(st, n["score"], out[c]["score"]):
            out[c] = n
    return out


def novelty(st: dict, a: dict) -> float:
    """1 for an agent whose cell nobody has tried yet, falling as its cell fills up."""
    fam = a["bias"]["key"]
    same = len([n for n in st["nodes"] if n["round"] > 0 and (n.get("descriptor") or {}).get("family") == fam])
    return 1.0 / (1.0 + same)


# ------------------------------------------------------------------ allocation
def posterior(st: dict, a: dict) -> tuple[float, float]:
    """Beta(1 + discounted kept rounds, 1 + discounted reverted ones): older outcomes count less, so a long
    losing streak does not bury an agent for good."""
    g, al, be, w = st["discount"], 1.0, 1.0, 1.0
    mine = [n for n in st["nodes"] if n["agent"] == a["id"] and n["round"] > 0 and n.get("state") == "done"]
    for n in reversed(mine):
        if n.get("kept"):
            al += w
        else:
            be += w
        w *= g
    return al, be


def _since_last(st: dict, aid: str) -> int:
    """Allocations since this agent last had one (every allocation so far if it never had one)."""
    log = st.get("allocations") or []
    for i, x in enumerate(reversed(log)):
        if x == aid:
            return i
    return len(log) + 1


def plan(pp: ProjectPaths, k: int = 1) -> list[dict]:
    """Allocate the next k rounds and mark them running. Returns the jobs: {node, agent, parent, worktree}."""
    with locked(pp):
        st = _open(pp)
        jobs = []
        for _ in range(max(0, k)):
            why = stop_reason(st)
            if why:
                if not jobs:
                    save(pp, st)
                    raise Stopped(why)
                break
            busy = {n["agent"] for n in st["nodes"] if n.get("state") == "running"}
            free = [a for a in st["agents"] if a["id"] not in busy and a.get("status", "active") == "active"]
            if not free:
                break
            a = pick(st, free)
            jobs.append(_open_round(pp, st, a))
        save(pp, st)
        return jobs


def pick(st: dict, free: list[dict]) -> dict:
    """Steered agents first; then the floor (an agent starved for ceil(1/floor) allocations); then Thompson
    sampling with a novelty bonus. Seeded from the swarm's own rng seed and the allocation count, so a
    swarm's allocations can be replayed exactly."""
    rng = random.Random(f"{st['rng_seed']}:{len(st.get('allocations') or [])}")
    steered = [a for a in free if a.get("steered") and not a.get("rounds")]
    if steered:
        return steered[0]
    gap = max(1, math.ceil(1.0 / st["floor"])) if st["floor"] > 0 else 10 ** 9
    starved = sorted((a for a in free if _since_last(st, a["id"]) >= gap), key=lambda a: -_since_last(st, a["id"]))
    if starved:
        return starved[0]
    best, chosen = -1.0, free[0]
    for a in free:
        al, be = posterior(st, a)
        v = rng.betavariate(al, be) + st["novelty"] * novelty(st, a)
        if v > best:
            best, chosen = v, a
    return chosen


def _worktree(pp: ProjectPaths, aid: str) -> Path:
    if not AGENT_ID.fullmatch(str(aid)):
        raise SystemExit(f"not an agent id: {aid!r}")
    return pp.root / DIR / aid


def _sound(pp: ProjectPaths, wt: Path) -> bool:
    """The worktree's .git is still the pointer git wrote (an agent could replace it with a repository of its own,
    whose hooks or config the platform's git commands would then use)."""
    g = wt / ".git"
    if not g.is_file() or g.is_symlink():
        return False
    try:
        line = g.read_text().strip()
    except OSError:
        return False
    want = (pp.root / ".git" / "worktrees" / wt.name).resolve()
    return line.startswith("gitdir:") and Path(line.split(":", 1)[1].strip()).resolve() == want


def _ensure_worktree(pp: ProjectPaths, a: dict) -> Path:
    wt = _worktree(pp, a["id"])
    branch = f"swarm/{a['id']}"
    if wt.exists() and not _sound(pp, wt):
        shutil.rmtree(wt, ignore_errors=True)
    if wt.is_symlink():                 # a link at the worktree's name is removed, never followed
        wt.unlink()
    if not wt.exists():
        real_dir(pp.root, DIR)
        _git(pp.root, "worktree", "prune", check=False)
        _git(pp.root, "worktree", "add", "-f", "-B", branch, str(wt), a["head"])
    else:                               # back to the agent's best: every edit no round kept is dropped, in scope or not
        _git(wt, "checkout", "-q", "-f", "-B", branch, a["head"])
        _git(wt, "reset", "-q", "--hard", a["head"])
        _git(wt, "clean", "-q", "-fdx")
        for f in list(wt.rglob("*")):  # what git clean leaves (a named pipe, a socket) goes too; never below a link
            try:
                if not f.is_symlink() and f.exists() and not f.is_file() and not f.is_dir() and _no_link_between(wt, f):
                    f.unlink()
            except OSError:
                pass
    _link_data(pp, wt)
    return wt


def _open_round(pp: ProjectPaths, st: dict, a: dict) -> dict:
    n = max(x["round"] for x in st["nodes"]) + 1
    nid = f"n{n}"
    a["scope"] = st["scope"]
    wt = _ensure_worktree(pp, a)
    nd = {"id": nid, "round": n, "agent": a["id"], "parent": a["head_node"], "bias": a["bias"]["key"], "state": "running",
          "started": _now(), "change": "", "score": None, "scores": [], "kept": None, "commit": None}
    st["nodes"].append(nd)
    st.setdefault("allocations", []).append(a["id"])
    a["rounds"] = a.get("rounds", 0) + 1
    return {"node": nid, "agent": a["id"], "parent": a["head_node"], "worktree": str(wt), "bias": bias_for(pp, a),
            "parent_commit": a["head"]}


# ------------------------------------------------------------------ one round
def _command(template: list[str], seed: int, out: Path) -> list[str]:
    return [t.replace("{seed}", str(seed)).replace("{out}", str(out)) for t in template]


SCORE_DIR = "_score"                 # under .swarm/: where a round is scored, a fresh tree per round
RUN_TIMEOUT_S = 900                  # a verifier run with no timeout of its own is stopped after this


def scoring_root(pp: ProjectPaths) -> Path:
    return pp.root / DIR / SCORE_DIR


def real_dir(root: Path, *parts: str) -> Path:
    """`root/parts...` as real folders of the study, made where missing: a link, file or device a stage agent put at
    any of those names is removed (never followed, never written through) before the folder is made, and the result must
    resolve inside `root`. The platform grants a verifier write access to `.swarm/_score`, so that name must never lead
    out of the study (another workspace, the platform's own files)."""
    cur = Path(root)
    for part in parts:
        if part in ("", ".", "..") or "/" in part:
            raise SystemExit(f"not a folder name: {part!r}")
        cur = cur / part
        if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
            cur.unlink()
        cur.mkdir(exist_ok=True)
        if cur.is_symlink() or not cur.is_dir():
            raise SystemExit(f"{cur} is not a folder of the study: refused")
    try:
        inside = Path(root).resolve() in cur.resolve().parents
    except OSError:
        inside = False
    if not inside:
        raise SystemExit(f"{cur} leads out of the study: refused")
    return cur


def safe_scoring_root(pp: ProjectPaths) -> Path:
    """The scoring folder, checked and made (`real_dir`); what the platform names in a verifier's guard."""
    return real_dir(pp.root, DIR, SCORE_DIR)


def _wrap() -> list[str]:
    """The guard the platform puts around a verifier run (RH_SWARM_VERIFY_GUARD: a JSON list, the prefix that lets the
    command write only under the scoring folder). Empty when the swarm runs by hand or for the demo agent."""
    try:
        w = json.loads(os.environ.get("RH_SWARM_VERIFY_GUARD") or "[]")
    except ValueError:
        raise SystemExit("RH_SWARM_VERIFY_GUARD is not a JSON list") from None
    return [str(x) for x in w] if isinstance(w, list) else []


def _scoring_tree(pp: ProjectPaths, st: dict, wt: Path, nid: str) -> Path:
    """A fresh checkout of the swarm's base commit with only the agent's files in scope copied in: the verifier, the
    evaluation code, the data and the split are the base commit's, whatever the agent did to its own copies."""
    tree = safe_scoring_root(pp) / nid
    if tree.is_symlink():
        tree.unlink()
    if tree.exists():
        _git(pp.root, "worktree", "remove", "--force", str(tree), check=False)
        shutil.rmtree(tree, ignore_errors=True)
    _git(pp.root, "worktree", "prune", check=False)
    _git(pp.root, "worktree", "add", "-f", "--detach", str(tree), st["nodes"][0]["commit"])
    for sc in st["scope"]:
        dst, src = tree / sc, wt / sc
        if not _rel_ok(sc) or not _no_link_between(tree, dst) or not _no_link_between(wt, src):
            raise SystemExit(f"scope path {sc!r} leads through a symbolic link: refused")
        if dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst)
        elif dst.exists() or dst.is_symlink():
            dst.unlink()
        if src.is_dir() and not src.is_symlink():
            shutil.copytree(src, dst, symlinks=False, ignore_dangling_symlinks=True,
                            ignore=lambda d, names: [n for n in names if (Path(d) / n).is_symlink() or n in ("__pycache__", ".git")])
        elif src.is_file() and not src.is_symlink():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
    _link_data(pp, tree)
    (tree / "_out").mkdir(exist_ok=True)
    return tree


def _link_data(pp: ProjectPaths, tree: Path) -> None:
    """The study's data/ folder is ignored by git (datasets are not committed), so a fresh tree has none: it gets a link
    to the study's own (the guard lets a verifier read it, not write it)."""
    d = pp.root / "data"
    if d.is_dir() and not d.is_symlink() and not (tree / "data").exists() and not (tree / "data").is_symlink():
        (tree / "data").symlink_to(d.resolve(), target_is_directory=True)


def _drop_tree(pp: ProjectPaths, tree: Path) -> None:
    _git(pp.root, "worktree", "remove", "--force", str(tree), check=False)
    shutil.rmtree(tree, ignore_errors=True)
    _git(pp.root, "worktree", "prune", check=False)


def _score(pp: ProjectPaths, st: dict, wt: Path, nd: dict) -> dict:
    """The verifier: the swarm's command on the validation seeds, run by the platform in a fresh scoring tree (base
    commit + the agent's in-scope files), behind a guard that lets it write only there; one registry row per seed."""
    rows, t0 = [], time.time()
    raw = pp.results / "raw" / "swarm"
    raw.mkdir(parents=True, exist_ok=True)
    tree = pp.root
    try:
        if nd.get("round"):
            tree = scoring_root(pp) / nd["id"]      # dropped below even when making it is refused half way
            tree = _scoring_tree(pp, st, wt, nd["id"])
        for seed in st["seeds"]:
            out = (tree / "_out" if nd.get("round") else raw) / f"{nd['id']}_s{seed}.json"
            if out.exists():
                out.unlink()
            row = registry.run_and_log(pp.runs, pp.logs, _command(st["command"], seed, out), kind="method", name=st["name"],
                                       group=GROUP, task=st["task"], seed=seed, metrics_file=out, cwd=tree,
                                       config={"split": "val", "swarm_node": nd["id"], "agent": nd["agent"]},
                                       tags=["swarm", f"swarm-{nd['id']}", f"agent-{nd['agent']}"],
                                       note=f"swarm {nd['id']} ({nd['agent']}): {nd.get('change', '')}"[:300],
                                       env={"RH_SPLIT": "val"}, timeout=st.get("run_timeout_s") or RUN_TIMEOUT_S,
                                       project_root=pp.root, wrap=_wrap() if nd.get("round") else None,
                                       no_links=bool(nd.get("round")))
            rows.append(row)
            if out.parent != raw and out.is_file() and not out.is_symlink() and _no_link_between(tree, out):
                with open(out, "rb", opener=lambda p, f: os.open(p, f | getattr(os, "O_NOFOLLOW", 0))) as fh:
                    (raw / out.name).write_bytes(fh.read(4 << 20))      # the metrics file stays with the study after the tree goes
    finally:
        if nd.get("round") and tree != pp.root:
            _drop_tree(pp, tree)
    vals = [float(r["metrics"][st["metric"]]) for r in rows if r["status"] == "ok" and st["metric"] in r["metrics"]]
    ok = len(vals) == len(rows) and bool(vals)
    extra = {}
    for m in st.get("extra_metrics") or []:
        xs = [float(r["metrics"][m]) for r in rows if r["status"] == "ok" and m in r["metrics"]]
        if xs:
            extra[m] = sum(xs) / len(xs)
    return {"score": sum(vals) / len(vals) if ok else None, "scores": vals, "ok": ok, "extra": extra,
            "run_ids": [r["run_id"] for r in rows], "minutes": round((time.time() - t0) / 60, 3)}


def _diff_lines(wt: Path, commit: str, scope: list[str]) -> int:
    r = _git(wt, "diff", "--numstat", commit, "--", *scope, check=False)
    n = 0
    for line in r.stdout.splitlines():
        a, b, *_ = (line.split("\t") + ["0", "0"])[:3]
        n += (int(a) if a.isdigit() else 0) + (int(b) if b.isdigit() else 0)
    untracked = [f for f in _git(wt, "ls-files", "--others", "--exclude-standard", "--", *scope, check=False).stdout.splitlines() if f]
    for f in untracked:                 # a regular file of the worktree only, and only its first 4 MB: never a link or a device
        p = wt / f
        if p.is_symlink() or not p.is_file() or not _no_link_between(wt, p):
            continue
        try:
            with open(p, "rb", opener=lambda q, fl: os.open(q, fl | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))) as fh:
                n += fh.read(4 << 20).count(b"\n")
        except OSError:
            pass
    return n


def _plain_hashes(root: Path, paths: list[str]) -> dict[str, str | None]:
    """Hashes of files an agent could have touched: a link, a device or anything not a plain file inside `root` hashes
    to a marker that matches no recorded hash (it counts as changed), and nothing is read through it."""
    out = {}
    for p in paths:
        f = root / p
        if f.is_symlink() or (f.exists() and not f.is_file()) or not _no_link_between(root, f):
            out[p] = "not-a-plain-file"
        else:
            out[p] = registry.sha256_file(f)
    return out


def finish(pp: ProjectPaths, nid: str, change: str, *, family: str | None = None, artifacts: list | None = None) -> dict:
    """Score the change the agent made in its worktree for round `nid`; keep it (commit on the agent's branch)
    when it beats the agent's own best, otherwise put the worktree back. A new best for the whole swarm spawns
    followers. Returns the finished node."""
    change = " ".join(str(change or "").split())[:400] or "(no description)"
    if gitops.guard(change):
        change = "(description withheld: it matched a forbidden pattern)"
    with locked(pp):
        st = _open(pp)
        nd = node(st, nid)
        if nd.get("state") != "running":
            raise SystemExit(f"{nid} is not a running round")
        a = agent(st, nd["agent"])
        if steered(a):                  # the words stay out of swarm.json, the registry, the commits and SWARM.md
            _write_private(pp, f"change:{nid}", change)
            change = STEERED_CHANGE
        nd["change"] = change
        head, scope = a["head"], st["scope"]
    wt = _worktree(pp, a["id"])
    _no_hooks()
    if not _sound(pp, wt):              # the agent replaced its worktree's .git: nothing of this round is used
        shutil.rmtree(wt, ignore_errors=True)
        _ensure_worktree(pp, a)
    files = changed_files(wt, head, scope)
    odd = [f for f in files if (wt / f).is_symlink() or ((wt / f).exists() and not (wt / f).is_file())]
    bad = [p for p, h in _plain_hashes(wt, list(st["locked"])).items() if h != st["locked"][p]]
    fam = re.sub(r"[^a-z0-9_-]", "", (family or a["bias"]["key"]).lower())[:24] or a["bias"]["key"]
    nd_upd = {"files": files[:40], "descriptor": {"family": fam, "size": size_bin(_diff_lines(wt, head, scope)) if files else "none"}}
    if bad:
        res = {"score": None, "scores": [], "ok": False, "extra": {}, "run_ids": [], "minutes": 0.0}
        nd_upd["note"] = f"refused: locked test-split file(s) changed: {bad}"
    elif odd:                           # only plain files are scored, so only plain files may be kept
        res = {"score": None, "scores": [], "ok": False, "extra": {}, "run_ids": [], "minutes": 0.0}
        nd_upd["note"] = f"refused: links or special files in scope: {odd[:5]}"
    elif not files:
        res = {"score": None, "scores": [], "ok": False, "extra": {}, "run_ids": [], "minutes": 0.0}
        nd_upd["note"] = "nothing in scope changed"
    else:
        try:
            res = _score(pp, st, wt, {**nd, "change": change})
        except (SystemExit, shutil.Error, OSError) as e:    # the platform refused or could not copy it: a refused round
            res = {"score": None, "scores": [], "ok": False, "extra": {}, "run_ids": [], "minutes": 0.0}
            nd_upd["note"] = f"refused: {e}"[:300]
    with locked(pp):
        st = _open(pp)
        nd, a = node(st, nid), agent(st, nd["agent"])
        nd["change"] = change
        nd.update(nd_upd)
        nd.update({k: res[k] for k in ("score", "scores", "ok", "extra", "run_ids", "minutes")})
        nd["artifacts"] = [str(x)[:200] for x in (artifacts or [])][:12]
        prev_best = best_node(st)
        if res["ok"] and better(st, res["score"], a["head_score"]):
            made = _commit(wt, f"swarm {nid} ({a['id']}, {a['bias']['key']}): {change}"[:200], paths=_existing(wt, scope))
            commit = _git(wt, "rev-parse", "HEAD").stdout.strip() if made else a["head"]
            nd.update({"kept": True, "commit": commit})
            a.update({"head": commit, "head_node": nid, "head_score": res["score"], "wins": a.get("wins", 0) + 1})
            if a.get("first_gain_round") is None:
                a["first_gain_round"] = a.get("rounds", 1)
        else:
            _git(wt, "reset", "-q", "--hard", head, check=False)
            _git(wt, "clean", "-q", "-fdx", check=False)
            nd.update({"kept": False})
            if True:                    # also rows a verifier logged before it failed part way (run_ids is then empty)
                registry.supersede(pp.runs, group=GROUP, name=st["name"], tag=f"swarm-{nid}",
                                   note="swarm round reverted" if res["ok"] else "swarm round failed")
        nd["state"], nd["finished"] = "done", _now()
        if nd["kept"] and (prev_best is None or better(st, nd["score"], prev_best["score"])):
            nd["breakthrough"] = True
            st.setdefault("events", []).append({"t": _now(), "kind": "breakthrough", "node": nid, "score": nd["score"]})
            _spawn_followers(st, nd)
        save(pp, st)
        return nd


def _new_agent(st: dict, bias: dict, start: dict, *, follower_of: str | None = None, steered: dict | None = None) -> dict:
    aid = f"a{len(st['agents']) + 1}"
    a = {"id": aid, "bias": bias, "status": "active", "head": start["commit"], "head_node": start["id"],
         "head_score": start["score"], "origin": start["id"], "rounds": 0, "wins": 0, "first_gain_round": None,
         "follower_of": follower_of, "steered": steered, "created": _now()}
    st["agents"].append(a)
    return a


def _spawn_followers(st: dict, nd: dict) -> list[dict]:
    room = st["max_agents"] - len(st["agents"])
    made = []
    for b in FOLLOWER_BIASES[:max(0, min(st["follow"], room))]:
        made.append(_new_agent(st, b, nd, follower_of=nd["id"]))
    return made


def steer(pp: ProjectPaths, nid: str, text: str, action: str = "follow", who: str = "") -> dict:
    """A person's direction on a node. `follow`: a new agent starts at the node with the person's words as its bias
    and takes the next free slot; `avoid`: the node's agent is parked (it can be resumed); `adjust`: like follow,
    framed as a change to the node's idea."""
    text = " ".join(str(text or "").split())[:600]
    if action not in ("follow", "adjust", "avoid"):
        raise SystemExit("action must be follow, adjust or avoid")
    with locked(pp):
        st = _open(pp)
        nd = node(st, nid)
        sid = f"s{len(st.get('steering') or []) + 1}"
        rec = {"t": _now(), "node": nid, "action": action, "id": sid}       # the words stay out of swarm.json
        if text:
            _write_private(pp, sid, text)
        st.setdefault("steering", []).append(rec)
        if action == "avoid":
            a = agent(st, nd["agent"])
            a["status"] = "parked"
            rec["agent"] = a["id"]
        else:
            start = nd if nd.get("kept") or nd["round"] == 0 else node(st, nd["parent"])
            if len(st["agents"]) >= st["max_agents"] + 4:       # people may add a few beyond the swarm's own cap, not without end
                raise SystemExit("this swarm has as many agents as it can take; park one first")
            what = "Pursue this direction" if action == "follow" else "Adjust this idea"
            bias = {"key": "steered", "label": "Steered by the owner",
                    "prompt": f"{what}, as the study's owner asked." if text else f"{what}: the owner chose this node.",
                    **({"private": sid} if text else {})}
            a = _new_agent(st, bias, start, steered=rec)
            rec["agent"] = a["id"]
            # a few more rounds so the person's direction does not come out of the swarm's own budget
            st["max_rounds"] = st["max_rounds"] + 2
        save(pp, st)
        return rec


# ------------------------------------------------------------------ commands
REL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*(/[A-Za-z0-9_][A-Za-z0-9_.\-]*)*")
AGENT_ID = re.compile(r"a\d{1,4}")
NODE_ID = re.compile(r"n\d{1,5}")
SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


def _rel_ok(p: str) -> bool:
    """A path inside the study, as text: relative, no "..", no hidden first part, plain characters."""
    return bool(REL.fullmatch(p or "")) and ".." not in p.split("/") and not p.startswith(".")


def _validate(st: dict) -> dict:
    """swarm.json is a file in the study that a stage agent can write: every path and id the engine acts on is checked
    before it is used (the engine is the platform's code and runs outside the sandbox)."""
    bad = [s for s in st.get("scope") or [] if not _rel_ok(s) or s.startswith(("results", "paper", "reviews"))]
    bad += [p for p in (st.get("locked") or {}) if not _rel_ok(p)]
    bad += [a.get("id") for a in st.get("agents") or [] if not AGENT_ID.fullmatch(str(a.get("id")))]
    bad += [n.get("id") for n in st.get("nodes") or [] if not NODE_ID.fullmatch(str(n.get("id")))]
    bad += [x for x in [a.get("head") for a in st.get("agents") or []] + [n.get("commit") for n in st.get("nodes") or []]
            if x is not None and not SHA.fullmatch(str(x))]
    if bad:
        raise SystemExit(f"results/swarm.json names paths or ids the swarm does not accept: {bad[:5]}")
    return st


def _no_link_between(root: Path, path: Path) -> bool:
    """True when no part of `path` below `root` is a symbolic link and it resolves inside `root`."""
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    try:
        return root.resolve() in (path.resolve(strict=False), *path.resolve(strict=False).parents)
    except OSError:
        return False


def _open(pp: ProjectPaths) -> dict:
    st = load(pp)
    if not st:
        raise SystemExit("no swarm: start one with `rh swarm init`")
    return _validate(st)


def init(pp: ProjectPaths, *, command: list[str], metric: str, task: str, seeds: list[int], name: str,
         higher_is_better: bool, lock: list[str], scope: list[str] | None = None, agents: int | None = None,
         biases: list[dict] | None = None, max_rounds: int | None = None, max_minutes: float | None = None,
         max_parallel: int | None = None, floor: float | None = None, follow: int | None = None,
         max_agents: int | None = None, min_delta: float | None = None, target: float | None = None,
         run_timeout_s: float | None = None, extra_metrics: list[str] | None = None, rng_seed: int = 0,
         sota: dict | None = None) -> dict:
    root = pp.root
    cur = load(pp)
    if cur and not cur.get("frozen"):
        raise SystemExit("a swarm is already open: finish it (`rh swarm freeze`) first")
    if not command or not any("{out}" in t for t in command):
        raise SystemExit("the verifier command must write its metrics JSON to {out} (e.g. `--out {out}`)")
    if len(seeds) > 1 and not any("{seed}" in t for t in command):
        raise SystemExit("several seeds but the command has no {seed}: every seed would run the same thing")
    low = [t.lower() for t in command]
    if "test" in low or any(t.endswith("=test") for t in low):
        raise SystemExit("the swarm scores the validation split only; the command names the test split")
    if not lock:
        raise SystemExit("lock the files that define the test split (--lock PATH ...): the swarm never sees them")
    missing = [p for p in lock if not (root / p).is_file()]
    if missing:
        raise SystemExit(f"--lock files not found: {missing}")
    scope = [x.strip().rstrip("/") for x in (scope or DEFAULT_SCOPE)]
    if any(not _rel_ok(x) for x in scope) or any(not _rel_ok(p) for p in lock):
        raise SystemExit("--scope and --lock take paths inside the study: relative, no '..', no hidden folders")
    if any(x.startswith(("results", "paper", "reviews")) for x in scope):
        raise SystemExit("the swarm scope is code and configs; results/, paper/ and reviews/ are never reverted")
    if any(_rel_ok(x) and (root / x).is_symlink() for x in scope + list(lock)):
        raise SystemExit("--scope and --lock paths must not be symbolic links")
    if cur:
        d = pp.results / "swarm_history"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{len(list(d.glob('*.json'))) + 1:03d}.json").write_text(json.dumps(cur, indent=2) + "\n")
    _head(root)
    _ignore_swarm_dir(root)
    # the whole study as it is (not only the scope): every agent's worktree starts from this commit, so the locked split,
    # the data and the code outside the scope must be in it
    _no_hooks()                         # (check-ignore takes no pathspec magic, so not through _git; 1 = not ignored)
    tracked = {p for p in lock if _git(root, "ls-files", "--error-unmatch", "--", p, check=False).returncode == 0}
    ignored = [p for p in lock if p not in tracked and subprocess.run(["git", "check-ignore", "-q", "--no-index", "--", p], cwd=root,
                                                                      capture_output=True).returncode != 1]
    if ignored:                         # an ignored file (data/ is) is never in the commit every round is scored from
        raise SystemExit(f"--lock files must be tracked by git (these are ignored): {ignored}. Keep the split's "
                         "definition in a tracked file such as experiments/split.json")
    _commit(root, f"swarm: baseline before round 1 ({metric} on validation)")
    v = lambda x, k: x if x is not None else DEFAULTS[k]       # noqa: E731
    st = {"started": _now(), "name": name, "metric": metric, "higher_is_better": bool(higher_is_better), "task": task,
          "seeds": [int(s) for s in seeds], "command": list(command), "scope": scope, "locked": _hashes(root, lock),
          "target": target, "run_timeout_s": run_timeout_s, "extra_metrics": list(extra_metrics or []),
          "max_rounds": int(v(max_rounds, "max_rounds")), "max_minutes": float(v(max_minutes, "max_minutes")),
          "max_parallel": int(v(max_parallel, "max_parallel")), "floor": float(v(floor, "floor")),
          "follow": int(v(follow, "follow")), "max_agents": int(v(max_agents, "max_agents")),
          "min_delta": float(v(min_delta, "min_delta")), "discount": DEFAULTS["discount"], "novelty": DEFAULTS["novelty"],
          "rng_seed": int(rng_seed), "sota": sota or None,
          "agents": [], "nodes": [], "allocations": [], "steering": [], "events": [], "frozen": None}
    base_commit = _head(root)
    n0 = {"id": "n0", "round": 0, "agent": None, "parent": None, "bias": "baseline", "state": "running", "started": _now(),
          "change": "baseline (the method as set up)", "commit": base_commit, "descriptor": {"family": "baseline", "size": "none"}}
    st["nodes"].append(n0)
    res = _score(pp, st, root, n0)
    n0.update({k: res[k] for k in ("score", "scores", "ok", "extra", "run_ids", "minutes")})
    n0.update({"state": "done", "kept": res["ok"], "finished": _now()})
    if not res["ok"]:
        save(pp, st)
        raise SystemExit(f"the verifier failed on the current code; fix it and run `rh swarm init` again (rows {res['run_ids']})")
    pool = list(biases or BIASES)
    for i in range(int(v(agents, "agents"))):
        _new_agent(st, pool[i % len(pool)], n0)
    save(pp, st)
    return st


def _moved_locks(pp: ProjectPaths, st: dict) -> list[str]:
    """Locked files of the study that differ from the swarm's record OR from the base commit itself (swarm.json is a
    file in the study; the base commit is in its history, which no round can write)."""
    import hashlib
    bad = [p for p, h in _plain_hashes(pp.root, list(st["locked"])).items() if h != st["locked"][p]]
    base = (st.get("nodes") or [{}])[0].get("commit")
    for p in st["locked"]:
        if p in bad or not base:
            continue
        # (the study's folder may belong to the study's own user: git is told it is safe to read; when git still cannot
        # answer, the lock counts as moved)
        r = subprocess.run(["git", "-c", f"safe.directory={pp.root}", "-c", "safe.directory=*", "show", f"{base}:{p}"],
                           cwd=pp.root, capture_output=True)
        if r.returncode != 0 or hashlib.sha256(r.stdout).hexdigest() != registry.sha256_file(pp.root / p):
            bad.append(p)
    return bad


def freeze(pp: ProjectPaths) -> dict:
    """Stop the swarm and bring the champion's code into the study itself (only the files in scope), so the main
    experiments run the champion on the locked test split."""
    with locked(pp):
        st = _open(pp)
        if st.get("frozen"):
            return st
        running = [n["id"] for n in st["nodes"] if n.get("state") == "running"]
        if running:
            raise SystemExit(f"round(s) {running} are still running: finish them first")
        bad = _moved_locks(pp, st)
        if bad:
            raise SystemExit(f"locked file(s) changed since `rh swarm init`: {bad}. Restore them; the test split is frozen")
        champ = best_node(st)
        restore(pp.root, champ["commit"], st["scope"])
        moved = changed_files(pp.root, _head(pp.root), st["scope"])
        if moved:
            _commit(pp.root, f"swarm: champion {champ['id']} ({st['metric']} {champ['score']:.6g} on validation)",
                    paths=_existing(pp.root, st["scope"]))
        st["frozen"] = {"t": _now(), "champion": champ["id"], "commit": _head(pp.root), "score": champ["score"],
                        "changed": champ["round"] > 0, "elites": {c: n["id"] for c, n in archive(st).items()}}
        save(pp, st)
    (pp.results / "SWARM.md").write_text(digest(st))
    return st


def abandon_running(pp: ProjectPaths, only: str | None = None) -> list[str]:
    """Close the rounds an interrupted attempt left running (their agent is gone), or the one round `only` whose scoring
    failed: reverted, with a note, and the agent's worktree put back to its best. Returns their ids."""
    with locked(pp):
        st = load(pp)
        if not st:
            return []
        _validate(st)
        gone = []
        for nd in st["nodes"]:
            if nd.get("state") == "running" and (only is None or nd["id"] == only):
                a = agent(st, nd["agent"])
                wt = _worktree(pp, a["id"])
                if wt.exists() and not _sound(pp, wt):     # a replaced .git: no git command runs in it, the folder goes
                    shutil.rmtree(wt, ignore_errors=True)
                elif (wt / ".git").exists():
                    _git(wt, "reset", "-q", "--hard", a["head"], check=False)
                    _git(wt, "clean", "-q", "-fdx", check=False)
                nd.update({"state": "done", "kept": False, "ok": False, "score": None, "scores": [], "finished": _now(),
                           "note": "interrupted: the run stopped before this round was scored"})
                # rows a verifier logged before it was stopped part way are not this round's result
                registry.supersede(pp.runs, group=GROUP, name=st["name"], tag=f"swarm-{nd['id']}", note="swarm round interrupted")
                gone.append(nd["id"])
        if gone:
            save(pp, st)
        return gone


def discard(pp: ProjectPaths, why: str) -> str:
    """A swarm the platform could not finish (it broke, or nothing in it could be scored): its state goes to
    results/swarm_discarded.json, kept as a record, and its worktrees go, so the study goes on as a single-agent study
    on its own code (and `rh check` does not wait for a freeze that will never come)."""
    with locked(pp):
        try:
            st = load(pp)
        except SystemExit:              # a state file that is not JSON any more is discarded as well
            st = {"unreadable": True}
        if not st:
            st = {}                     # failed setup may never have created state; remember fallback on resume
        st["discarded"] = {"t": _now(), "why": " ".join(str(why or "").split())[:300]}
        (pp.results / "swarm_discarded.json").write_text(json.dumps(st, indent=2, default=str) + "\n")
        state_path(pp).unlink(missing_ok=True)
    cleanup(pp)
    return f"swarm discarded: {st['discarded']['why']}"


def cleanup(pp: ProjectPaths) -> None:
    """Remove the agents' worktrees (their branches, and so every kept commit, stay in the repository)."""
    for wt in sorted((pp.root / DIR).glob("*")) if (pp.root / DIR).is_dir() else []:
        _git(pp.root, "worktree", "remove", "--force", str(wt), check=False)
    _git(pp.root, "worktree", "prune", check=False)
    shutil.rmtree(pp.root / DIR, ignore_errors=True)


# ------------------------------------------------------------------ reading the swarm
def lineage(st: dict, nid: str) -> list[dict]:
    out, seen = [], set()
    cur = node(st, nid)
    while cur is not None and cur["id"] not in seen:
        seen.add(cur["id"])
        out.append(cur)
        cur = node(st, cur["parent"]) if cur.get("parent") else None
    return out[::-1]


def late_bloomers(st: dict, after: int = 2) -> list[dict]:
    """Agents whose first kept round came after at least `after` reverted ones: the reason none is retired early."""
    return [a for a in st["agents"] if a.get("first_gain_round") and a["first_gain_round"] > after]


def summary(st: dict) -> dict:
    """The swarm in numbers, for the study page, the paper digest and the cross-study aggregate."""
    done = [n for n in st["nodes"] if n["round"] > 0 and n.get("state") == "done"]
    b = best_node(st)
    base = st["nodes"][0].get("score") if st["nodes"] else None
    per = {}
    for a in st["agents"]:
        mine = [n for n in done if n["agent"] == a["id"]]
        per[a["id"]] = {"bias": a["bias"]["key"], "label": a["bias"].get("label", a["bias"]["key"]), "rounds": len(mine),
                        "kept": len([n for n in mine if n.get("kept")]), "best": a.get("head_score"),
                        "status": a.get("status", "active"), "follower_of": a.get("follower_of"),
                        "steered": bool(a.get("steered")), "first_gain_round": a.get("first_gain_round")}
    gain = None
    if b is not None and base is not None:
        gain = (b["score"] - base) if st["higher_is_better"] else (base - b["score"])
    return {"metric": st["metric"], "higher_is_better": st["higher_is_better"], "rounds": len(done),
            "kept": len([n for n in done if n.get("kept")]), "failed": len([n for n in done if not n.get("ok")]),
            "agents": len(st["agents"]), "baseline": base, "best": b["score"] if b else None, "best_node": b["id"] if b else None,
            "gain": gain, "cells": len(archive(st)), "breakthroughs": len([n for n in done if n.get("breakthrough")]),
            "late_bloomers": [a["id"] for a in late_bloomers(st)], "per_agent": per,
            "steered": len(st.get("steering") or []), "frozen": bool(st.get("frozen")), "minutes": used_minutes(st)}


def digest(st: dict) -> str:
    """results/SWARM.md: what the paper is written from. Many rounds in; the few that carry the story out."""
    s = summary(st)
    arrow = "higher" if st["higher_is_better"] else "lower"
    fmt = lambda x: "n/a" if x is None else f"{x:.6g}"      # noqa: E731
    out = [f"# Swarm digest: {st['metric']} ({arrow} is better), validation split, seeds {st['seeds']}", "",
           f"{s['rounds']} rounds by {s['agents']} agents ({s['kept']} kept, {s['failed']} failed), {s['minutes']} min of "
           f"verifier time. Baseline {fmt(s['baseline'])}; best {fmt(s['best'])} (node {s['best_node']}). "
           f"{s['cells']} distinct approach cells reached; {s['breakthroughs']} new bests for the whole swarm.", ""]
    if st.get("sota"):
        out += [f"State of the art the swarm was measured against: {json.dumps(st['sota'])[:400]}", ""]
    b = best_node(st)
    if b:
        out += ["## The champion's lineage (the story of the result)", ""]
        for n in lineage(st, b["id"]):
            who = n.get("agent") or "setup"
            out.append(f"- {n['id']} ({who}, {n.get('bias')}): {fmt(n.get('score'))}: {n.get('change')}")
        out.append("")
    el = archive(st)
    if el:
        out += ["## Elites: the best node of each approach cell (diversity, for the discussion)", "",
                "| cell | node | agent | score | change |", "|---|---|---|---|---|"]
        for c, n in sorted(el.items(), key=lambda kv: kv[1]["score"], reverse=st["higher_is_better"]):
            out.append(f"| {c} | {n['id']} | {n['agent']} | {fmt(n['score'])} | {n['change'][:90]} |")
        out.append("")
    out += ["## Agents", "", "| agent | bias | rounds | kept | best | first gain at round | note |", "|---|---|---|---|---|---|---|"]
    for aid, x in s["per_agent"].items():
        note = ("follower of " + x["follower_of"]) if x["follower_of"] else ("steered by the owner" if x["steered"] else "")
        if x["status"] != "active":
            note = (note + "; " if note else "") + x["status"]
        out.append(f"| {aid} | {x['label']} | {x['rounds']} | {x['kept']} | {fmt(x['best'])} | {x['first_gain_round'] or '-'} | {note} |")
    out.append("")
    never = [aid for aid, x in s["per_agent"].items() if x["rounds"] and not x["kept"]]
    if never:
        out += ["## What did not work (report it: negative results are results)", ""]
        for aid in never:
            tried = [n for n in st["nodes"] if n.get("agent") == aid and n.get("state") == "done"][:4]
            out.append(f"- {aid} ({s['per_agent'][aid]['label']}): " + "; ".join(f"{n['change'][:80]} -> {fmt(n.get('score'))}" for n in tried))
        out.append("")
    if s["late_bloomers"]:
        out += [f"Late bloomers (first gain after 2+ reverted rounds): {', '.join(s['late_bloomers'])}.", ""]
    if st.get("steering"):              # when and where; the words are the owner's and stay private
        out += ["## Directions from the owner", ""] + [f"- {r['t']} on {r['node']} ({r['action']}) -> agent {r.get('agent', '-')}"
                                                       for r in st["steering"]] + [""]
    out += ["## Writing the paper from this", "",
            "Report the champion on the locked test split (main runs after the freeze), the lineage above as the method's "
            "development, one table of elites as the design space, and the agents that never improved as negative results. "
            "Every number comes from `results/runs.jsonl` (group `swarm` for the search, `main` for the test split). "
            "Keep the main text to at most 8 pages: the search is the evidence, not the story."]
    return "\n".join(out) + "\n"


def render(st: dict | None) -> str:
    if not st:
        return "no swarm in this study"
    s = summary(st)
    fmt = lambda x: "n/a" if x is None else f"{x:.6g}"      # noqa: E731
    out = [f"swarm on {st['metric']} ({'higher' if st['higher_is_better'] else 'lower'} is better), task {st['task']}, "
           f"validation seeds {st['seeds']}",
           f"budget {st['max_rounds']} rounds / {st['max_minutes']} min, {st['max_parallel']} at once, floor {st['floor']}, "
           f"follow {st['follow']}, at most {st['max_agents']} agents", "",
           "| node | parent | agent | bias | score | kept | change |", "|---|---|---|---|---|---|---|"]
    for n in st["nodes"]:
        sc = "running" if n.get("state") == "running" else ("failed" if not n.get("ok") else fmt(n.get("score")))
        out.append(f"| {n['id']} | {n.get('parent') or '-'} | {n.get('agent') or '-'} | {n.get('bias')} | {sc} | "
                   f"{'yes' if n.get('kept') else 'no'}{' *' if n.get('breakthrough') else ''} | {str(n.get('change'))[:60]} |")
    out += ["", f"best {fmt(s['best'])} at {s['best_node']} (baseline {fmt(s['baseline'])}); {s['rounds']} rounds, "
            f"{s['kept']} kept, {s['agents']} agents, {s['cells']} cells"]
    if st.get("frozen"):
        out.append(f"FROZEN {st['frozen']['t']}: run the main experiments on the test split now")
    else:
        why = stop_reason(st)
        out.append(f"STOP: {why}; next `rh swarm freeze`" if why else "open: `rh swarm plan`, then work, then `rh swarm finish`")
    return "\n".join(out)


def check_problems(pp: ProjectPaths, rows: list[dict] | None = None) -> list[str]:
    """Hard fails for `rh check`: an open swarm, a moved test split, main results measured before the freeze."""
    st = load(pp)
    if not st:
        return []
    fails = []
    if not st.get("frozen"):
        fails.append("the swarm is not frozen: `rh swarm freeze`, then run the main experiments on the test split")
        return fails
    bad = _moved_locks(pp, st)
    if bad:
        fails.append(f"locked test-split file(s) changed after the swarm started: {bad}")
    if st["frozen"].get("changed"):
        rows = registry.read_rows(pp.runs) if rows is None else rows
        early = [r["run_id"] for r in rows if r.get("status") == "ok" and r.get("group") == "main"
                 and r.get("name") == st["name"] and str(r.get("logged") or "") <= st["frozen"]["t"]]   # same second: before (fail safe)
        if early:
            fails.append(f"{len(early)} main run(s) of {st['name']} were measured before the swarm was frozen: re-run them "
                         f"with the champion ({early[:5]})")
    return fails
