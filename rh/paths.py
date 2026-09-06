from __future__ import annotations

import os
from pathlib import Path

HARNESS_ROOT = Path(os.environ.get("RH_ROOT", Path(__file__).resolve().parent.parent))
PROJECTS = HARNESS_ROOT / "projects"
TEMPLATES = HARNESS_ROOT / "templates"


def find_project(explicit: str | None = None) -> Path:
    """Resolve the active project directory.

    Order: --project flag, $RH_PROJECT, a projects/<slug> ancestor of cwd, the single project
    if only one exists.
    """
    if explicit:
        p = Path(explicit)
        if not p.is_absolute():
            p = PROJECTS / explicit
        if not (p / "state.json").exists():
            raise SystemExit(f"no project at {p} (missing state.json)")
        return p
    env = os.environ.get("RH_PROJECT")
    if env:
        return find_project(env)
    cwd = Path.cwd().resolve()
    for anc in [cwd, *cwd.parents]:
        if (anc / "state.json").exists() and anc.parent == PROJECTS:
            return anc
    if PROJECTS.exists():
        cands = [d for d in PROJECTS.iterdir() if (d / "state.json").exists()]
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            raise SystemExit(
                "several projects exist; pass --project <slug> or set RH_PROJECT: "
                + ", ".join(sorted(c.name for c in cands))
            )
    raise SystemExit("no project found; run `rh init <slug> --direction '...'` first")


class ProjectPaths:
    def __init__(self, root: Path):
        self.root = root
        self.state = root / "state.json"
        self.research_yaml = root / "research.yaml"
        self.literature = root / "literature"
        self.proposal = root / "proposal.md"
        self.method = root / "method"
        self.experiments = root / "experiments"
        self.baselines = root / "baselines"
        self.results = root / "results"
        self.runs = root / "results" / "runs.jsonl"
        self.tables = root / "results" / "tables"
        self.figures = root / "results" / "figures"
        self.logs = root / "results" / "logs"
        self.paper = root / "paper"
        self.thesis = root / "thesis"
        self.reviews = root / "reviews"

    def ensure(self):
        for p in [self.literature, self.method, self.experiments / "configs", self.baselines,
                  self.tables, self.figures, self.logs, self.paper, self.thesis, self.reviews]:
            p.mkdir(parents=True, exist_ok=True)
