"""Hillclimbing for a study: `rh climb init | try | freeze | status`.

The study agent improves its method against a verifier it cannot move: the same command, run on the
validation split over fixed seeds, scored by one metric from research.yaml. One round = one targeted
change to the code in scope (method/ and experiments/configs/ by default); the change is kept (committed,
it becomes the champion) only if the mean score beats the champion by more than `min_delta`, otherwise
the scope is restored from the champion's commit. The climb stops at a round, minute or patience budget,
or at a target score. Before the main experiments the climb is frozen: the files that define the test
split were hash-locked at init and must be unchanged, and the main runs that the paper reports come after
the freeze (`rh check` holds the study to that).

Every verifier run is an ordinary `rh run` row (group `climb`, tags `climb` and `climb-r<N>`, config
`split: val`), so the climb is in the registry like any other result. A round that is reverted, and a
champion that is replaced, are superseded at once: the platform re-executes only ok rows, and the code
that produced those rows is gone. State lives in `results/climb.json`; a finished climb is archived to
`results/climb_history/` when a new one starts (the improve phase may climb again).
"""
from __future__ import annotations

import json
import math
import subprocess
import time
from pathlib import Path

from . import gitops, registry
from .paths import ProjectPaths

GROUP = "climb"
DEFAULT_SCOPE = ("method", "experiments/configs")
DEFAULTS = {"max_rounds": 4, "max_minutes": 20.0, "patience": 2, "min_delta": 0.0}
STOP_EXIT = 3                       # same code as `rh budget` when it is exhausted


class Stopped(Exception):
    """The climb's budget, patience or target says stop: no round was run."""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def state_path(pp: ProjectPaths) -> Path:
    return pp.results / "climb.json"


def load(pp: ProjectPaths) -> dict | None:
    p = state_path(pp)
    return json.loads(p.read_text()) if p.exists() else None


def save(pp: ProjectPaths, st: dict) -> None:
    p = state_path(pp)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, indent=2) + "\n")


def history(pp: ProjectPaths) -> list[dict]:
    d = pp.results / "climb_history"
    return [json.loads(f.read_text()) for f in sorted(d.glob("*.json"))] if d.is_dir() else []


# ------------------------------------------------------------------ git helpers
def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=check)


def _head(root: Path) -> str:
    r = _git(root, "rev-parse", "HEAD", check=False)
    if r.returncode != 0:
        raise SystemExit("the study has no commit yet: run `rh git commit -m \"setup: ...\"` before `rh climb init`")
    return r.stdout.strip()


def changed_files(root: Path, commit: str, scope: list[str]) -> list[str]:
    """Files in scope that differ from `commit`: tracked edits, deletions, and new (also untracked) files."""
    tracked = _git(root, "diff", "--name-only", commit, "--", *scope).stdout.split()
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "--", *scope).stdout.split()
    return sorted(set(tracked) | set(untracked))


def restore(root: Path, commit: str, scope: list[str]) -> list[str]:
    """Put every file in scope back as it was in `commit`; files that did not exist there are removed.
    Only paths inside the scope are touched: the registry, logs and paper never are."""
    files = changed_files(root, commit, scope)
    for f in files:
        if _git(root, "cat-file", "-e", f"{commit}:{f}", check=False).returncode == 0:
            _git(root, "checkout", commit, "--", f)
        else:
            p = root / f
            _git(root, "rm", "-q", "--cached", "--ignore-unmatch", "--", f, check=False)
            if p.is_file() or p.is_symlink():
                p.unlink()
    return files


# ------------------------------------------------------------------ scoring
def _existing(root: Path, scope: list[str]) -> list[str]:
    return [s for s in scope if (root / s).exists()]


def _hashes(root: Path, paths: list[str]) -> dict[str, str | None]:
    return {p: registry.sha256_file(root / p) for p in paths}


def _locked_changes(root: Path, st: dict) -> list[str]:
    return [p for p, h in (st.get("locked") or {}).items() if registry.sha256_file(root / p) != h]


def better(st: dict, score: float | None, ref: float | None) -> bool:
    if score is None or (isinstance(score, float) and math.isnan(score)):
        return False
    if ref is None:
        return True
    d = float(st.get("min_delta") or 0.0)
    return score > ref + d if st["higher_is_better"] else score < ref - d


def target_met(st: dict) -> bool:
    t, ch = st.get("target"), (st.get("champion") or {}).get("score")
    if t is None or ch is None:
        return False
    return ch >= t if st["higher_is_better"] else ch <= t


def used_minutes(st: dict) -> float:
    return round(sum(r.get("minutes") or 0.0 for r in st.get("rounds") or []), 2)


def streak(st: dict) -> int:
    n = 0
    for r in reversed([r for r in st.get("rounds") or [] if r["n"] > 0]):
        if r.get("kept"):
            break
        n += 1
    return n


def stop_reason(st: dict) -> str | None:
    if st.get("frozen"):
        return "the climb is frozen"
    if target_met(st):
        return f"target {st['target']} reached"
    tries = len([r for r in st.get("rounds") or [] if r["n"] > 0])
    if tries >= st["max_rounds"]:
        return f"round budget used ({tries}/{st['max_rounds']})"
    if used_minutes(st) >= st["max_minutes"]:
        return f"time budget used ({used_minutes(st)}/{st['max_minutes']} min)"
    if streak(st) >= st["patience"]:
        return f"{streak(st)} rounds in a row without a gain (patience {st['patience']})"
    return None


def _command(template: list[str], seed: int, out: Path) -> list[str]:
    return [t.replace("{seed}", str(seed)).replace("{out}", str(out)) for t in template]


def _score_round(pp: ProjectPaths, st: dict, n: int, change: str) -> dict:
    """Run the verifier once per seed on the validation split; one registry row per seed."""
    rows, t0 = [], time.time()
    raw = pp.results / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    for seed in st["seeds"]:
        out = raw / f"climb_r{n}_s{seed}.json"
        if out.exists():
            out.unlink()            # never read a stale metrics file
        row = registry.run_and_log(pp.runs, pp.logs, _command(st["command"], seed, out), kind="method", name=st["name"],
                                   group=GROUP, task=st["task"], seed=seed, metrics_file=out, cwd=pp.root,
                                   config={"split": "val", "climb_round": n}, tags=["climb", f"climb-r{n}"],
                                   note=f"climb r{n}: {change}"[:300], env={"RH_SPLIT": "val"},
                                   timeout=st.get("run_timeout_s"), project_root=pp.root)
        rows.append(row)
    vals = [float(r["metrics"][st["metric"]]) for r in rows if r["status"] == "ok" and st["metric"] in r["metrics"]]
    ok = len(vals) == len(rows)
    mean = sum(vals) / len(vals) if ok and vals else None
    return {"n": n, "change": change, "t": _now(), "score": mean, "scores": vals, "ok": ok,
            "run_ids": [r["run_id"] for r in rows], "minutes": round((time.time() - t0) / 60, 2)}


def _supersede_round(pp: ProjectPaths, st: dict, n: int, why: str) -> None:
    registry.supersede(pp.runs, group=GROUP, name=st["name"], tag=f"climb-r{n}", note=why)


# ------------------------------------------------------------------ commands
def init(pp: ProjectPaths, *, command: list[str], metric: str, task: str, seeds: list[int], name: str,
         higher_is_better: bool, lock: list[str], scope: list[str] | None = None, max_rounds: int | None = None,
         max_minutes: float | None = None, patience: int | None = None, min_delta: float | None = None,
         target: float | None = None, run_timeout_s: float | None = None) -> dict:
    root = pp.root
    cur = load(pp)
    if cur and not cur.get("frozen"):
        raise SystemExit("a climb is already open: finish it (`rh climb try` / `rh climb freeze`) first")
    if not command:
        raise SystemExit("usage: rh climb init [opts] -- <verifier command with {out} and {seed}>")
    if not any("{out}" in t for t in command):
        raise SystemExit("the verifier command must write its metrics JSON to {out} (e.g. `--out {out}`)")
    if len(seeds) > 1 and not any("{seed}" in t for t in command):
        raise SystemExit("several seeds but the command has no {seed}: every seed would run the same thing")
    low = [t.lower() for t in command]
    if "test" in low or any(t.endswith("=test") for t in low):
        raise SystemExit("the climb scores the validation split only; the command names the test split")
    if not lock:
        raise SystemExit("lock the files that define the test split (--lock PATH ...): the climb never sees them")
    missing = [p for p in lock if not (root / p).is_file()]
    if missing:
        raise SystemExit(f"--lock files not found: {missing}")
    scope = list(scope or DEFAULT_SCOPE)
    if any(s.startswith(("results", "paper", "reviews")) for s in scope):
        raise SystemExit("the climb scope is code and configs; results/, paper/ and reviews/ are never reverted")
    if cur:                                       # archive the finished climb
        d = pp.results / "climb_history"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{len(list(d.glob('*.json'))) + 1:03d}.json").write_text(json.dumps(cur, indent=2) + "\n")
    _head(root)
    if _existing(root, scope):
        gitops.commit(root, f"climb: baseline before round 1 ({metric} on validation)", paths=_existing(root, scope))
    st = {"started": _now(), "name": name, "metric": metric, "higher_is_better": bool(higher_is_better),
          "task": task, "seeds": [int(s) for s in seeds], "command": list(command), "scope": scope,
          "locked": _hashes(root, lock), "target": target, "run_timeout_s": run_timeout_s,
          "max_rounds": int(max_rounds if max_rounds is not None else DEFAULTS["max_rounds"]),
          "max_minutes": float(max_minutes if max_minutes is not None else DEFAULTS["max_minutes"]),
          "patience": int(patience if patience is not None else DEFAULTS["patience"]),
          "min_delta": float(min_delta if min_delta is not None else DEFAULTS["min_delta"]),
          "rounds": [], "champion": None, "frozen": None}
    r0 = _score_round(pp, st, 0, "baseline (current code)")
    r0.update({"kept": r0["ok"], "commit": _head(root)})
    st["rounds"].append(r0)
    if not r0["ok"]:
        save(pp, st)
        raise SystemExit("the verifier failed on the current code; fix it and run `rh climb init` again "
                         f"(logs of rows {r0['run_ids']})")
    st["champion"] = {"round": 0, "commit": r0["commit"], "score": r0["score"]}
    save(pp, st)
    return st


def try_round(pp: ProjectPaths, change: str) -> tuple[dict, dict]:
    st = load(pp)
    if not st:
        raise SystemExit("no climb: start one with `rh climb init`")
    why = stop_reason(st)
    if why:
        raise Stopped(why)
    if gitops.guard(change):
        raise SystemExit("the change description becomes a commit message and matches a forbidden pattern: reword it")
    root, ch = pp.root, st["champion"]
    bad = _locked_changes(root, st)
    if bad:
        raise SystemExit(f"locked file(s) changed: {bad}. The test split is frozen; restore them before a round")
    files = changed_files(root, ch["commit"], st["scope"])
    if not files:
        raise SystemExit(f"nothing in {st['scope']} differs from the champion (round {ch['round']}): make one change first")
    n = max(r["n"] for r in st["rounds"]) + 1
    rd = _score_round(pp, st, n, change)
    rd.update(files=files, vs={"round": ch["round"], "score": ch["score"]})
    if rd["ok"] and better(st, rd["score"], ch["score"]):
        out = gitops.commit(root, f"climb: round {n} kept: {change}"[:200], paths=_existing(root, st["scope"]))
        rd.update({"kept": True, "commit": _head(root) if out.get("committed") else ch["commit"]})
        _supersede_round(pp, st, ch["round"], f"replaced by climb round {n}")
        st["champion"] = {"round": n, "commit": rd["commit"], "score": rd["score"]}
    else:
        restore(root, ch["commit"], st["scope"])
        rd.update({"kept": False, "commit": None})
        _supersede_round(pp, st, n, "climb round reverted" if rd["ok"] else "climb round failed")
    st["rounds"].append(rd)
    save(pp, st)
    return st, rd


def revert(pp: ProjectPaths) -> list[str]:
    """Drop changes in scope that no round scored (e.g. an edit made after a STOP)."""
    st = load(pp)
    if not st:
        raise SystemExit("no climb in this study")
    return restore(pp.root, st["champion"]["commit"], st["scope"])


def freeze(pp: ProjectPaths) -> dict:
    st = load(pp)
    if not st:
        raise SystemExit("no climb to freeze")
    if st.get("frozen"):
        return st
    root, ch = pp.root, st["champion"]
    bad = _locked_changes(root, st)
    if bad:
        raise SystemExit(f"locked file(s) changed since `rh climb init`: {bad}. Restore them; the test split is frozen")
    left = changed_files(root, ch["commit"], st["scope"])
    if left:
        raise SystemExit(f"{left} differ from the champion: score them with `rh climb try` or drop them with `rh climb revert`")
    st["frozen"] = {"t": _now(), "commit": ch["commit"], "champion_round": ch["round"],
                    "changed": ch["round"] > 0, "score": ch["score"]}
    save(pp, st)
    return st


def render(st: dict | None) -> str:
    if not st:
        return "no climb in this study"
    arrow = "higher" if st["higher_is_better"] else "lower"
    out = [f"climb on {st['metric']} ({arrow} is better), task {st['task']}, validation split, seeds {st['seeds']}",
           f"budget: {st['max_rounds']} rounds, {st['max_minutes']} min, patience {st['patience']}, "
           f"min gain {st['min_delta']}" + (f", target {st['target']}" if st.get("target") is not None else ""),
           "", "| round | score | kept | min | change |", "|---|---|---|---|---|"]
    for r in st["rounds"]:
        s = "failed" if not r.get("ok") else f"{r['score']:.6g}"
        out.append(f"| {r['n']} | {s} | {'yes' if r.get('kept') else 'no'} | {r.get('minutes')} | {r['change'][:70]} |")
    ch = st.get("champion") or {}
    out.append("")
    out.append(f"champion: round {ch.get('round')} score {ch.get('score')} commit {str(ch.get('commit'))[:10]}; "
               f"{used_minutes(st)} min used")
    if st.get("frozen"):
        out.append(f"FROZEN {st['frozen']['t']}: run the main experiments on the test split now")
    else:
        why = stop_reason(st)
        out.append(f"STOP: {why}; next `rh climb freeze`" if why else "open: one change, then `rh climb try \"<change>\"`")
    return "\n".join(out)


# ------------------------------------------------------------------ rh check
def check_problems(pp: ProjectPaths, rows: list[dict] | None = None) -> list[str]:
    """Hard fails for `rh check`: an open climb, a moved test split, main results measured before the
    last freeze that changed the method."""
    st = load(pp)
    if not st:
        return []
    fails = []
    if not st.get("frozen"):
        fails.append("the hillclimb is not frozen: `rh climb freeze`, then run the main experiments on the test split")
    bad = _locked_changes(pp.root, st)
    if bad:
        fails.append(f"locked test-split file(s) changed after the climb started: {bad}")
    freezes = [c["frozen"]["t"] for c in history(pp) + [st] if (c.get("frozen") or {}).get("changed")]
    if freezes:
        last = max(freezes)
        rows = registry.read_rows(pp.runs) if rows is None else rows
        early = [r["run_id"] for r in rows if r.get("status") == "ok" and r.get("group") == "main"
                 and r.get("name") == st["name"] and str(r.get("logged") or "") <= last]      # same second: counts as before (fail safe)
        if early:
            fails.append(f"{len(early)} main run(s) of {st['name']} were measured before the climb was frozen "
                         f"({last}): supersede and re-run them with the champion ({early[:5]})")
    return fails
