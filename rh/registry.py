"""Append-only results registry: results/runs.jsonl.

Every number that ends up in a table, figure, thesis or paper must trace back to a row here.
Rows are written either by `rh log` (metrics already known) or `rh run` (wraps a command,
captures its log, reads the metrics JSON it produced, records provenance).

Row schema (all keys always present):
  run_id       short unique id
  kind         method | baseline | ablation | sanity
  name         display name of the system (e.g. "Ours", "Ours w/o X", "MAPPO")
  group        experiment group used to build a table (e.g. "main", "abl_components")
  task         dataset / environment / benchmark identifier
  seed         int
  config       dict of hyperparameters relevant to the row (or a path to a config file)
  metrics      {metric_name: float}
  status       ok | failed
  provenance   {command, cwd, git_commit, host, gpu, started, duration_s, exit_code, log}
  tags         list[str]
  note         free text
"""
from __future__ import annotations

import json
import os
import platform
import shlex
import subprocess
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pandas is imported inside the functions that need it: `rh phase`, `rh run`,
    import pandas as pd  # `rh lit` and friends start in a fraction of a second without it

KINDS = ("method", "baseline", "ablation", "sanity")


def _git_commit(cwd: Path) -> str | None:
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=cwd,
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except Exception:
        return None


def _gpu() -> str | None:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], text=True,
            stderr=subprocess.DEVNULL)
        names = [l.strip() for l in out.splitlines() if l.strip()]
        return f"{len(names)}x {names[0]}" if names else None
    except Exception:
        return None


def parse_metric_args(items: list[str]) -> dict[str, float]:
    out = {}
    for it in items:
        if "=" not in it:
            raise SystemExit(f"metric must be name=value, got {it!r}")
        k, v = it.split("=", 1)
        out[k.strip()] = float(v)
    return out


def load_metrics_file(path: Path) -> dict[str, float]:
    """Accept a flat JSON dict, or a JSON dict with a 'metrics' key, or a one-row CSV."""
    if not path.exists():
        raise SystemExit(f"metrics file not found: {path}")
    if path.suffix == ".csv":
        import pandas as pd
        df = pd.read_csv(path)
        if len(df) != 1:
            raise SystemExit(f"{path}: expected exactly one row, got {len(df)}")
        return {k: float(v) for k, v in df.iloc[0].items() if pd.api.types.is_number(v)}
    data = json.loads(path.read_text())
    if isinstance(data, dict) and "metrics" in data and isinstance(data["metrics"], dict):
        data = data["metrics"]
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: expected a JSON object of metrics")
    return {k: float(v) for k, v in data.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


def make_row(kind: str, name: str, group: str, task: str, seed: int, metrics: dict,
             config: dict | str | None = None, status: str = "ok", provenance: dict | None = None,
             tags: list[str] | None = None, note: str = "") -> dict:
    if kind not in KINDS:
        raise SystemExit(f"kind must be one of {KINDS}")
    return {
        "run_id": uuid.uuid4().hex[:10],
        "kind": kind, "name": name, "group": group, "task": task, "seed": int(seed),
        "config": config or {}, "metrics": metrics, "status": status,
        "provenance": provenance or {}, "tags": tags or [], "note": note,
        "logged": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def append(runs_path: Path, row: dict) -> None:
    runs_path.parent.mkdir(parents=True, exist_ok=True)
    with runs_path.open("a") as f:
        f.write(json.dumps(row) + "\n")


def supersede(runs_path: Path, *, group: str, name: str, note: str = "", tag: str | None = None) -> dict:
    """Append a control row that marks all EARLIER ok rows with (group, name[, tag]) as superseded.
    Keeps the registry append-only while letting a new method version replace the champion."""
    row = {"run_id": uuid.uuid4().hex[:10], "kind": "control", "op": "supersede", "group": group,
           "name": name, "tag": tag, "note": note, "logged": time.strftime("%Y-%m-%dT%H:%M:%S")}
    append(runs_path, row)
    return row


def _apply_controls(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        if r.get("kind") == "control":
            if r.get("op") == "supersede":
                for prev in out:
                    if prev.get("kind") == "control":
                        continue
                    if prev["group"] == r["group"] and prev["name"] == r["name"] and \
                            (r.get("tag") is None or r["tag"] in (prev.get("tags") or [])):
                        if prev["status"] == "ok":
                            prev["status"] = "superseded"
                            prev["note"] = (prev.get("note", "") + f" | superseded by {r['run_id']}").strip(" |")
            continue
        out.append(r)
    return out


def read(runs_path: Path, ok_only: bool = True) -> pd.DataFrame:
    import pandas as pd
    if not runs_path.exists():
        return pd.DataFrame()
    rows = [json.loads(l) for l in runs_path.read_text().splitlines() if l.strip()]
    rows = _apply_controls(rows)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    if ok_only:
        df = df[df["status"] == "ok"]
    return df.reset_index(drop=True)


def gpu_hours(runs_path: Path) -> float:
    df = read(runs_path, ok_only=False)
    if df.empty or "provenance" not in df:
        return 0.0
    secs = df["provenance"].map(lambda p: (p or {}).get("duration_s") or 0.0)
    return float(secs.sum()) / 3600.0


def jobs(runs_path: Path, logs_dir: Path) -> list[dict]:
    """Runs in flight: `rh run` writes the log at start and the registry row at the end, so a log
    with no registry row referencing it is a running (or hard-killed) job."""
    df = read(runs_path, ok_only=False)
    logged = set()
    if not df.empty and "provenance" in df:
        logged = {str((p or {}).get("log")) for p in df["provenance"]}
    out = []
    for lp in sorted(logs_dir.glob("*.log")):
        if str(lp) in logged:
            continue
        head = lp.read_text(errors="ignore").splitlines()[:3]
        cmd = next((h[7:] for h in head if h.startswith("# cmd: ")), "")
        started = lp.stat().st_mtime if not head else _parse_started(head[0], lp)
        out.append({"log": str(lp), "name": lp.stem, "command": cmd, "started": started,
                    "running_min": round((time.time() - started) / 60, 1),
                    "last_write_min": round((time.time() - lp.stat().st_mtime) / 60, 1)})
    return out


def _parse_started(first_line: str, lp: Path) -> float:
    try:
        return time.mktime(time.strptime(first_line.split("| ", 1)[1].strip(), "%a %b %d %H:%M:%S %Y"))
    except Exception:
        return lp.stat().st_ctime


def long_metrics(df: pd.DataFrame) -> pd.DataFrame:
    """Explode metrics dict into long form: one row per (run, metric)."""
    import pandas as pd
    if df.empty:
        return df
    recs = []
    for _, r in df.iterrows():
        for m, v in (r["metrics"] or {}).items():
            recs.append({"run_id": r["run_id"], "kind": r["kind"], "name": r["name"],
                         "group": r["group"], "task": r["task"], "seed": r["seed"],
                         "metric": m, "value": float(v)})
    return pd.DataFrame(recs)


def run_and_log(runs_path: Path, logs_dir: Path, cmd: list[str], *, kind: str, name: str,
                group: str, task: str, seed: int, metrics_file: Path | None,
                cwd: Path | None = None, config: dict | str | None = None,
                tags: list[str] | None = None, note: str = "", env: dict | None = None,
                timeout: float | None = None) -> dict:
    """Run cmd, tee output to a log, read metrics_file afterwards, append a registry row."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    cwd = Path(cwd or Path.cwd())
    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in f"{group}_{name}_{task}_s{seed}")
    log_path = logs_dir / f"{stamp}_{safe}.log"
    started = time.time()
    full_env = {**os.environ, **(env or {}), "RH_SEED": str(seed), "RH_RUN_LOG": str(log_path)}
    if metrics_file:
        full_env["RH_METRICS_FILE"] = str(metrics_file)
    with log_path.open("w") as lf:
        lf.write(f"# rh run | {time.ctime(started)}\n# cwd: {cwd}\n# cmd: {shlex.join(cmd)}\n\n")
        lf.flush()
        try:
            proc = subprocess.run(cmd, cwd=cwd, env=full_env, stdout=lf, stderr=subprocess.STDOUT,
                                  timeout=timeout)
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            exit_code = -9
            lf.write("\n# rh: TIMEOUT\n")
    duration = time.time() - started
    status = "ok" if exit_code == 0 else "failed"
    metrics: dict[str, float] = {}
    if status == "ok" and metrics_file is not None:
        try:
            metrics = load_metrics_file(metrics_file)
        except SystemExit as e:
            status = "failed"
            note = (note + f" | metrics missing: {e}").strip(" |")
    prov = {"command": shlex.join(cmd), "cwd": str(cwd), "git_commit": _git_commit(cwd),
            "host": platform.node(), "gpu": _gpu(), "started": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(started)),
            "duration_s": round(duration, 1), "exit_code": exit_code, "log": str(log_path)}
    row = make_row(kind, name, group, task, seed, metrics, config=config, status=status,
                   provenance=prov, tags=tags, note=note)
    append(runs_path, row)
    return row
