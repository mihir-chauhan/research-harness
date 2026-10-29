"""What a study made for people to look at besides the PDF: videos of simulations, recorded replays (trajectories),
molecular structures, diagrams of an argument, images, small tables.

A study lists them in `results/media/manifest.json` ({"items": [{"file", "kind", "title", "caption"}]}); the figures in
`results/figures/*.png` are included without being listed. Only plain files inside those two folders, with a known
extension and size, are ever read or served: the workspace is written by model-made code, so a link, an odd name or an
HTML/SVG file (which a browser would run) is simply not there for the site. On publication they are copied to the
paper's folder in the library (`publish`), so the paper page shows the same things for good.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from fastapi.responses import FileResponse

from . import security

TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
         ".mp4": "video/mp4", ".webm": "video/webm", ".json": "application/json", ".pdb": "text/plain; charset=utf-8",
         ".xyz": "text/plain; charset=utf-8", ".csv": "text/csv; charset=utf-8", ".txt": "text/plain; charset=utf-8"}
KINDS = ("image", "video", "trajectory", "molecule", "diagram", "table")
MAX_FILE = 25 * 1024 * 1024
MAX_TOTAL = 80 * 1024 * 1024
MAX_ITEMS = 24
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
FIG = "figure--"                     # served names of results/figures/*.png


def _kind_of(name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext in (".mp4", ".webm"):
        return "video"
    if ext in (".pdb", ".xyz"):
        return "molecule"
    if ext == ".csv":
        return "table"
    if ext == ".json":
        return "diagram"
    return "image"


def _ok_file(root: Path, rel: str) -> Path | None:
    if not NAME.fullmatch(rel or "") or Path(rel).suffix.lower() not in TYPES:
        return None
    f = security.inside(root, root / rel) if root.is_dir() else None
    if not f or not f.is_file() or f.is_symlink() or f.stat().st_size > MAX_FILE:
        return None
    return f


def items(ws: Path) -> list[dict]:
    """The study's media, in manifest order, then its PNG figures: [{"name", "kind", "title", "caption", "path"}]."""
    ws = Path(ws)
    out, seen = [], set()
    mdir = ws / "results" / "media"
    if security.inside_dir(ws, mdir):
        man = mdir / "manifest.json"
        try:
            listed = json.loads(man.read_text())["items"] if security.inside(ws, man) else []
        except (OSError, ValueError, KeyError, TypeError):
            listed = []
        for it in listed if isinstance(listed, list) else []:
            if not isinstance(it, dict):
                continue
            name = str(it.get("file") or "")
            f = _ok_file(mdir, name)
            if not f or name in seen:
                continue
            kind = it.get("kind") if it.get("kind") in KINDS else _kind_of(name)
            seen.add(name)
            out.append({"name": name, "kind": kind, "title": security.plain_text(it.get("title"))[:160] or name,
                        "caption": security.plain_text(it.get("caption"))[:600], "path": f})
    fdir = ws / "results" / "figures"
    if security.inside_dir(ws, fdir):
        for f in sorted(fdir.glob("*.png")):
            if _ok_file(fdir, f.name) and f"{FIG}{f.name}" not in seen:
                out.append({"name": f"{FIG}{f.name}", "kind": "image", "title": f.stem.replace("_", " "), "caption": "",
                            "path": fdir / f.name})
    return out[:MAX_ITEMS]


def listing(ws: Path, base: str) -> list[dict]:
    return [{k: v for k, v in it.items() if k != "path"} | {"url": base + it["name"]} for it in items(ws)]


def find(ws: Path, name: str) -> Path | None:
    for it in items(ws):
        if it["name"] == name:
            return it["path"]
    return None


def response(f: Path) -> FileResponse:
    return FileResponse(f, media_type=TYPES.get(f.suffix.lower(), "application/octet-stream"),
                        headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
                                 "Cache-Control": "private, max-age=60"})


# ------------------------------------------------------------------ the paper's copy
def publish(ws: Path, dest: Path) -> list[dict]:
    """Copy the study's media into the paper's library folder (dest/media/) with a manifest of what was copied."""
    out, total = [], 0
    target = Path(dest) / "media"
    if target.exists():
        shutil.rmtree(target)
    for it in items(ws):
        size = it["path"].stat().st_size
        if total + size > MAX_TOTAL:
            break
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(it["path"], target / it["name"])
        total += size
        out.append({k: v for k, v in it.items() if k != "path"})
    if out:
        (target / "manifest.json").write_text(json.dumps({"items": out}, indent=2) + "\n")
    return out


def published(paper_dir: Path) -> list[dict]:
    man = Path(paper_dir) / "media" / "manifest.json"
    try:
        got = json.loads(man.read_text())["items"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [it for it in got if isinstance(it, dict) and NAME.fullmatch(str(it.get("name") or ""))
            and (Path(paper_dir) / "media" / it["name"]).is_file()][:MAX_ITEMS]


def published_file(paper_dir: Path, name: str) -> Path | None:
    if not NAME.fullmatch(name or "") or Path(name).suffix.lower() not in TYPES or name == "manifest.json":
        return None
    f = security.inside(Path(paper_dir) / "media", Path(paper_dir) / "media" / name) if (Path(paper_dir) / "media").is_dir() else None
    return f if f and f.is_file() else None
