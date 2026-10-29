"""Append-only results registry: results/runs.jsonl.

Every number that ends up in a table, figure, thesis or paper must trace back to a row here.
Rows are written by `rh run` (wraps a command, captures its log, reads the metrics JSON it
produced, records provenance). `rh log` can append a row whose metrics were typed by hand; such a
row is marked `provenance.hand_logged` and may not back a number in a paper (see docs/INTEGRITY.md).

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
  provenance   {schema, command, cwd, git_commit, host, gpu, started, duration_s, exit_code, log,
                code_sha256, log_sha256, metrics_file, metrics_sha256, executable, env}
  tags         list[str]
  note         free text

Provenance schema 2 (every `rh run` row since the integrity work):
  command         the command that ran, with paths inside the project written relative to `cwd`
  cwd, log, metrics_file   relative to the project root (absolute only when outside the project)
  code_sha256     one hash over the files under method/ and experiments/ when the run started
  log_sha256      hash of the log file; its last line is `# rh metrics: {...}`, the metrics that were read
  metrics_sha256  hash of the metrics file the command wrote
Rows without `schema` are legacy: all that can be checked is that they name a command and a log
that exists. `verify_row` reports what does not hold for a row.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import shlex
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pandas is imported inside the functions that need it: `rh phase`, `rh run`,
    import pandas as pd  # `rh lit` and friends start in a fraction of a second without it

KINDS = ("method", "baseline", "ablation", "sanity")
SCHEMA = 2
CODE_DIRS = ("method", "experiments")
CODE_SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache",
                  ".ipynb_checkpoints", ".cache", "cache"}
CODE_SKIP_FILES = {".DS_Store"}
CODE_MAX_BYTES = 4 * 1024 * 1024
METRICS_LINE = "# rh metrics: "
THREAD_ENV = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "PYTHONHASHSEED")


# ------------------------------------------------------------------ hashes and paths
def sha256_file(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with Path(path).open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def code_files(project_root: Path) -> list[Path]:
    """The files that make up "the code that ran": everything under method/ and experiments/,
    without caches, compiled files and files over a few megabytes (checkpoints, datasets)."""
    out = []
    for d in CODE_DIRS:
        base = Path(project_root) / d
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(x for x in dirnames if x not in CODE_SKIP_DIRS)
            for name in filenames:
                p = Path(dirpath) / name
                if name in CODE_SKIP_FILES or name.endswith((".pyc", ".pyo")) or p.is_symlink() or not p.is_file():
                    continue
                try:
                    if p.stat().st_size > CODE_MAX_BYTES:
                        continue
                except OSError:
                    continue
                out.append(p)
    return sorted(out, key=lambda p: p.relative_to(project_root).as_posix())


def code_sha256(project_root: Path) -> str:
    """One hash over the sorted relative paths and contents of `code_files`."""
    h = hashlib.sha256()
    for p in code_files(project_root):
        h.update(p.relative_to(project_root).as_posix().encode() + b"\0")
        h.update((sha256_file(p) or "unreadable").encode() + b"\0")
    return h.hexdigest()


def _roots(project_root: Path) -> list[str]:
    """The project root as it may be spelled in a path: as given and with symlinks resolved."""
    out = []
    for r in (os.path.abspath(project_root), os.path.realpath(project_root)):
        if r not in out:
            out.append(r)
    return sorted(out, key=len, reverse=True)


def rel_path(project_root: Path, p: Path | str) -> str:
    """`p` relative to the project root ("." for the root itself); absolute when it lies outside."""
    for a in dict.fromkeys((os.path.abspath(p), os.path.realpath(p))):
        for r in _roots(project_root):
            if a == r:
                return "."
            if a.startswith(r + os.sep):
                return Path(a[len(r) + 1:]).as_posix()
    return os.path.abspath(p)


def resolve_path(project_root: Path, p: str | None) -> Path | None:
    """Where a path recorded in provenance is now. Relative paths are relative to the project root.
    An absolute path that no longer exists (a legacy row in a repository that was cloned somewhere
    else) is looked up at the same place below this project's results/ directory."""
    if not p:
        return None
    q = Path(p)
    if not q.is_absolute():
        return Path(project_root) / q
    if not q.exists():
        s = q.as_posix()
        i = s.rfind("/results/")
        if i >= 0 and (Path(project_root) / s[i + 1:]).exists():
            return Path(project_root) / s[i + 1:]
    return q


def portable_command(cmd: list[str], project_root: Path, cwd: Path) -> str:
    """The command as one string, with absolute paths into the project rewritten relative to `cwd`:
    the same command, runnable from a copy of the project somewhere else."""
    rel = os.path.relpath(os.path.realpath(project_root), os.path.realpath(cwd))
    out = []
    for tok in cmd:
        for r in _roots(project_root):
            pat = re.compile(r"(?<![\w./\-])" + re.escape(r) + r"(?:/(?=[\w.\-])|(?![\w.\-]))")
            tok = pat.sub(lambda m: ("" if rel == "." else rel + "/") if m.group(0).endswith("/") else rel, tok)
        out.append(tok)
    return shlex.join(out)


def same_number(a, b, rel_tol: float = 0.0, abs_tol: float = 0.0) -> bool:
    """Equality for metric values: NaN equals NaN (a metric a run could not compute), infinities by sign."""
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return False
    if math.isnan(a) or math.isnan(b):
        return math.isnan(a) and math.isnan(b)
    if math.isinf(a) or math.isinf(b):
        return a == b
    return a == b or math.isclose(a, b, rel_tol=rel_tol, abs_tol=abs_tol)


def same_metrics(a: dict | None, b: dict | None) -> bool:
    a, b = a or {}, b or {}
    return set(a) == set(b) and all(same_number(a[k], b[k]) for k in a)


def metrics_from_log(log: Path) -> dict | None:
    """The metrics `rh run` read after the command finished, from the last `# rh metrics:` line of its log."""
    try:
        lines = Path(log).read_text(errors="ignore").splitlines()
    except OSError:
        return None
    for line in reversed(lines[-50:]):
        if line.startswith(METRICS_LINE):
            try:
                data = json.loads(line[len(METRICS_LINE):])
            except ValueError:
                return None
            return data if isinstance(data, dict) else None
    return None


def is_hand_logged(row: dict) -> bool:
    prov = row.get("provenance") or {}
    return bool(prov.get("hand_logged")) or not str(prov.get("command") or "").strip()


def schema_of(row: dict) -> int:
    prov = row.get("provenance") or {}
    try:
        return int(prov.get("schema") or row.get("schema") or 0)
    except (TypeError, ValueError):
        return 0


def verify_row(project_root: Path, row: dict, check_metrics_file: bool = True) -> list[str]:
    """What does not hold for one registry row. Empty list: the record is consistent with the files
    it names. A legacy row (no schema) can only be checked for a command and an existing log.

    `check_metrics_file=False` skips the metrics file (a later run wrote to the same path); the
    metrics line in the hashed log still has to agree with the row."""
    prov = row.get("provenance") or {}
    if is_hand_logged(row):
        return ["no command: the metrics were logged by hand (`rh log`), not produced by `rh run`"]
    problems = []
    log = resolve_path(project_root, prov.get("log"))
    has_log = bool(log and log.is_file())
    if not has_log:
        problems.append(f"log missing: {prov.get('log') or '(none recorded)'}")
    metrics = row.get("metrics") or {}
    if schema_of(row) < SCHEMA:
        # a legacy row has no hashes; but if its log was written by a newer `rh run` it ends with the
        # metrics that were read, and a row that says otherwise is not what that run produced
        logged = metrics_from_log(log) if has_log and metrics else None
        if logged is not None and not same_metrics(logged, metrics):
            problems.append("the row's metrics differ from the metrics in the run's log: " + _diff(metrics, logged))
        return problems
    if has_log:
        if not prov.get("log_sha256"):
            problems.append("no log hash recorded")
        elif sha256_file(log) != prov["log_sha256"]:
            problems.append("log hash mismatch: the log was changed after the run")
        elif metrics:
            logged = metrics_from_log(log)
            if logged is None:
                problems.append("the log does not end with the metrics the run produced")
            elif not same_metrics(logged, metrics):
                problems.append("the row's metrics differ from the metrics in the run's log: " + _diff(metrics, logged))
    if not prov.get("code_sha256"):
        problems.append("no code hash recorded")
    mf = prov.get("metrics_file")
    if metrics and not mf:
        problems.append("metrics without a metrics file")
    if mf and metrics and check_metrics_file:
        p = resolve_path(project_root, mf)
        if p and p.is_file():           # results/raw/ is usually not committed: a missing file is not a problem, the log line stands in
            if sha256_file(p) != prov.get("metrics_sha256"):
                problems.append(f"metrics file hash mismatch: {mf} was changed after the run")
            else:
                try:
                    current = load_metrics_file(p)
                except (SystemExit, ValueError, OSError):
                    current = None
                if current is None or not same_metrics(current, metrics):
                    problems.append(f"the row's metrics differ from the values in {mf}: " + _diff(metrics, current or {}))
    return problems


def _diff(row_metrics: dict, other: dict) -> str:
    out = []
    for k in sorted(set(row_metrics) | set(other)):
        a, b = row_metrics.get(k), other.get(k)
        if a is None or b is None or not same_number(a, b):
            out.append(f"{k}: row {a!r}, recorded {b!r}")
    return "; ".join(out[:4])


def verify_rows(project_root: Path, rows: list[dict]) -> list[tuple[dict, list[str]]]:
    """`verify_row` for every run row. When several runs wrote the same metrics file, the file on
    disk belongs to the last of them and is only compared with that one."""
    last_writer: dict[str, str] = {}
    for r in rows:
        mf = (r.get("provenance") or {}).get("metrics_file")
        if mf:
            last_writer[mf] = r.get("run_id")
    out = []
    for r in rows:
        mf = (r.get("provenance") or {}).get("metrics_file")
        out.append((r, verify_row(project_root, r, check_metrics_file=not mf or last_writer.get(mf) == r.get("run_id"))))
    return out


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
    line = json.dumps(row) + "\n"
    with runs_path.open("a") as f:
        try:                                # several swarm rounds log at once (rh/swarm.py): one whole line at a time
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        f.write(line)
        f.flush()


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


def read_rows(runs_path: Path) -> list[dict]:
    """Every run row as a dict (control rows applied: superseded rows carry status "superseded")."""
    if not runs_path.exists():
        return []
    return _apply_controls([json.loads(l) for l in runs_path.read_text().splitlines() if l.strip()])


def read(runs_path: Path, ok_only: bool = True) -> pd.DataFrame:
    import pandas as pd
    rows = read_rows(runs_path)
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
    root = runs_path.parent.parent
    logged = set()
    for r in read_rows(runs_path):
        lp = resolve_path(root, (r.get("provenance") or {}).get("log"))
        if lp is not None:
            logged.add(os.path.realpath(lp))
    out = []
    for lp in sorted(logs_dir.glob("*.log")):
        if os.path.realpath(lp) in logged:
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
                timeout: float | None = None, project_root: Path | None = None, wrap: list[str] | None = None,
                no_links: bool = False) -> dict:
    """Run cmd, tee output to a log, read metrics_file afterwards, append a registry row.

    The row can be checked later (`verify_row`): it carries a hash of the code under method/ and
    experiments/ as it was when the run started, of the log (which ends with the metrics that were
    read) and of the metrics file."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    root = Path(project_root) if project_root else runs_path.parent.parent
    cwd = Path(cwd or Path.cwd())
    if metrics_file is not None:
        metrics_file = Path(os.path.abspath(metrics_file))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in f"{group}_{name}_{task}_s{seed}")
    log_path = logs_dir / f"{stamp}_{safe}.log"
    n = 1
    while True:                                 # two runs of one system in the same second (a swarm's parallel rounds): one log each
        try:
            with log_path.open("x"):            # claimed atomically: no other run can take the same name
                break
        except FileExistsError:
            n += 1
            log_path = logs_dir / f"{stamp}_{safe}_{n}.log"
    code_hash = code_sha256(root)
    command = portable_command(cmd, root, cwd)
    started = time.time()
    full_env = {**os.environ, **(env or {}), "RH_SEED": str(seed), "RH_RUN_LOG": str(log_path)}
    if metrics_file:
        full_env["RH_METRICS_FILE"] = str(metrics_file)
    with log_path.open("w") as lf:
        lf.write(f"# rh run | {time.ctime(started)}\n# cwd: {rel_path(root, cwd)}\n# cmd: {command}\n\n")
        lf.flush()
        try:
            # `wrap`: a guard put around the command (a swarm's verifier); it is how the command runs, not what it is,
            # so the row records the command alone
            proc = subprocess.run([*(wrap or []), *cmd], cwd=cwd, env=full_env, stdout=lf, stderr=subprocess.STDOUT,
                                  timeout=timeout, start_new_session=bool(wrap))
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            exit_code = -9
            lf.write("\n# rh: TIMEOUT\n")
    duration = time.time() - started
    status = "ok" if exit_code == 0 else "failed"
    metrics: dict[str, float] = {}
    if (wrap or no_links) and metrics_file is not None and metrics_file.is_symlink():   # a guarded run's output is a file, not a link
        status, note = "failed", (note + " | metrics file is a symbolic link: refused").strip(" |")
    if status == "ok" and metrics_file is not None:
        try:
            metrics = load_metrics_file(metrics_file)
        except SystemExit as e:
            status = "failed"
            note = (note + f" | metrics missing: {e}").strip(" |")
    with log_path.open("a") as lf:              # the log ends with what was read: the hashed log alone shows the row's metrics
        lf.write(f"\n# rh: exit code {exit_code} after {duration:.1f} s\n")
        if metrics:
            lf.write(METRICS_LINE + json.dumps(metrics, sort_keys=True) + "\n")
    prov = {"schema": SCHEMA, "command": command, "cwd": rel_path(root, cwd), "git_commit": _git_commit(cwd),
            "host": os.environ.get("RH_HOST_LABEL") or platform.node(), "gpu": _gpu(), "started": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(started)),
            "duration_s": round(duration, 1), "exit_code": exit_code, "log": rel_path(root, log_path),
            "code_sha256": code_hash, "log_sha256": sha256_file(log_path),
            "metrics_file": rel_path(root, metrics_file) if metrics_file else None,
            "metrics_sha256": sha256_file(metrics_file) if metrics_file and metrics_file.is_file() else None,
            "executable": shutil.which(cmd[0]) if os.sep not in cmd[0] else None,
            "env": {k: full_env[k] for k in THREAD_ENV if k in full_env}}
    row = make_row(kind, name, group, task, seed, metrics, config=config, status=status,
                   provenance=prov, tags=tags, note=note)
    append(runs_path, row)
    return row
