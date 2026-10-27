"""Run one command on a rented GPU for a GPU study: `python -m rh.gpuexec -- <command ...>`.

`rh run` wraps its command with this when the study's environment has RH_GPU_URL and RH_GPU_TICKET (the site sets
them for a paid GPU study only, rhweb/pipeline.py: _gpu_env). The current folder (without .git, virtualenvs, caches and
files over 50 MB) goes to the site, which runs the command on a GPU box (rhweb/gpu.py) and streams its output back;
this prints it, unpacks `outputs/` and the metrics file here, and exits with the command's exit code. The site decides
whether the account may, how long the job may run and what it costs; nothing here can raise a limit."""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tarfile
import uuid
from pathlib import Path

SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".beads", "outputs", ".mypy_cache", ".pytest_cache"}
MAX_FILE = 50 * 1024 * 1024
MAX_TOTAL = 150 * 1024 * 1024       # the whole folder, before compression (the site refuses more than 200 MB compressed)


def pack(root: Path) -> bytes:
    buf, total = io.BytesIO(), 0
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                p = Path(dirpath) / f
                if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_FILE:
                    continue
                total += p.stat().st_size
                if total > MAX_TOTAL:
                    raise SystemExit(f"[gpu] the study folder is over {MAX_TOTAL // 2**20} MB: download data inside the command instead")
                t.add(p, arcname=str(p.relative_to(root)))
    return buf.getvalue()


def unpack(data: bytes, root: Path) -> None:
    if data:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
            t.extractall(root, filter="data")        # no absolute paths, no "..", no links out


def main(argv: list[str] | None = None, post=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        print("usage: python -m rh.gpuexec -- <command ...>", file=sys.stderr)
        return 2
    root = Path.cwd()
    metrics = os.environ.get("RH_METRICS_FILE", "")
    rel = os.path.relpath(metrics, root) if metrics else "metrics.json"
    if rel.startswith(".."):
        rel = "metrics.json"
    body = {"command": argv, "tier": os.environ.get("RH_GPU_TIER", "gpu"), "files_b64": base64.b64encode(pack(root)).decode(),
            "metrics": rel, "idem": uuid.uuid4().hex}
    headers = {"X-Stemma-Project": os.environ.get("RH_GPU_PROJECT", ""), "X-Stemma-Ticket": os.environ.get("RH_GPU_TICKET", ""),
               "Content-Type": "application/json"}
    if post is None:
        import requests

        def post(url, data, headers):
            r = requests.post(url, data=data, headers=headers, stream=True, timeout=(30, 900))
            if r.status_code != 200:
                yield json.dumps({"refused": r.text[:500], "status": r.status_code})
                return
            yield from r.iter_lines(decode_unicode=True)
    code = 1
    for raw in post(os.environ["RH_GPU_URL"], json.dumps(body), headers):
        if not raw:
            continue
        msg = json.loads(raw)
        if "beat" in msg:
            continue
        if "log" in msg:
            print(msg["log"], flush=True)
        elif "refused" in msg:
            print(f"[gpu] refused ({msg.get('status')}): {msg['refused']}", flush=True)
            return 1
        elif "done" in msg:
            d = msg["done"]
            unpack(base64.b64decode(d.get("results") or ""), root)
            code = d.get("exit_code")
            code = int(code) if isinstance(code, int) else 1
            if d.get("status") != "succeeded" and code == 0:
                code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
