"""Project state machine. Phases run in order; each is pending -> in_progress -> done|blocked.

The orchestrator skill (/research) reads this to decide what to do next, so it is the single
source of truth for "where are we". Phase artifacts are recorded so a fresh session can pick up
without re-reading everything.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

PHASES = [
    ("novelty",     "Deep literature search, gap analysis, sharpened proposal"),
    ("setup",       "Implement method, data pipeline, configs; smoke test end-to-end"),
    ("baselines",   "Find SOTA + recent (<=2y) baselines, set up locally, reproduce"),
    ("experiments", "Main experiments: ours vs baselines, multiple seeds"),
    ("ablations",   "Ablation grid over method components and sensitivity"),
    ("results",     "Aggregate, tables, figures, statistical tests, verdict"),
    ("improve",     "Iterate: diagnose -> hypothesis -> variant -> validate -> promote, until target tier or budget"),
    ("paper",       "Thesis document + IEEE paper + adversarial review"),
]
PHASE_NAMES = [p for p, _ in PHASES]
STATUSES = ("pending", "in_progress", "done", "blocked")


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def new_state(slug: str, direction: str) -> dict:
    return {
        "slug": slug,
        "direction": direction,
        "created": now(),
        "updated": now(),
        "gates": ["proposal"],  # phases after which the orchestrator pauses for the user
        "phases": {
            name: {"status": "pending", "started": None, "finished": None,
                   "notes": [], "artifacts": []}
            for name in PHASE_NAMES
        },
        "decisions": [],  # free-form log of consequential choices (why X over Y)
        "iterations": [],  # improve-phase iterations: {n, hypothesis, prediction, outcome, tier_before, tier_after}
        "loop": {"ticks": 0, "last_tick": None, "stop_reason": None},
    }


def load(path: Path) -> dict:
    return json.loads(path.read_text())


def save(path: Path, st: dict) -> None:
    st["updated"] = now()
    path.write_text(json.dumps(st, indent=2) + "\n")


def set_phase(st: dict, phase: str, status: str, note: str | None = None,
              artifacts: list[str] | None = None) -> dict:
    if phase not in st["phases"]:
        raise SystemExit(f"unknown phase {phase!r}; choose from {PHASE_NAMES}")
    if status not in STATUSES:
        raise SystemExit(f"unknown status {status!r}; choose from {STATUSES}")
    ph = st["phases"][phase]
    ph["status"] = status
    if status == "in_progress" and not ph["started"]:
        ph["started"] = now()
    if status in ("done", "blocked"):
        ph["finished"] = now()
    if note:
        ph["notes"].append({"t": now(), "note": note})
    for a in artifacts or []:
        if a not in ph["artifacts"]:
            ph["artifacts"].append(a)
    return st


def reopen(st: dict, from_phase: str) -> dict:
    """Set `from_phase` and everything after it back to in_progress/pending (used when an improve
    iteration promotes a new method version and experiments must be redone)."""
    seen = False
    for name in PHASE_NAMES:
        if name == from_phase:
            seen = True
        if seen and st["phases"][name]["status"] == "done":
            st["phases"][name]["status"] = "pending"
            st["phases"][name]["finished"] = None
            st["phases"][name]["notes"].append({"t": now(), "note": f"reopened from {from_phase}"})
    return st


def tick(st: dict) -> dict:
    st.setdefault("loop", {"ticks": 0, "last_tick": None, "stop_reason": None})
    st["loop"]["ticks"] += 1
    st["loop"]["last_tick"] = now()
    return st


def next_phase(st: dict) -> str | None:
    for name in PHASE_NAMES:
        if st["phases"][name]["status"] != "done":
            return name
    return None


def render(st: dict) -> str:
    icon = {"pending": "[ ]", "in_progress": "[~]", "done": "[x]", "blocked": "[!]"}
    lines = [f"project: {st['slug']}", f"direction: {st['direction']}", f"gates: {st['gates']}", ""]
    for name, desc in PHASES:
        ph = st["phases"][name]
        lines.append(f"{icon[ph['status']]} {name:<12} {desc}")
        if ph["notes"]:
            lines.append(f"      last note: {ph['notes'][-1]['note']}")
        if ph["artifacts"]:
            lines.append(f"      artifacts: {', '.join(ph['artifacts'][-4:])}")
    nxt = next_phase(st)
    its = st.get("iterations", [])
    if its:
        last = its[-1]
        lines.append("")
        lines.append(f"iterations: {len(its)} (last: #{last['n']} {last.get('outcome') or 'open'} — {last['hypothesis'][:70]})")
    lp = st.get("loop") or {}
    if lp.get("ticks"):
        lines.append(f"loop ticks: {lp['ticks']} (last {lp.get('last_tick')})" + (f"  STOP: {lp['stop_reason']}" if lp.get("stop_reason") else ""))
    lines.append("")
    lines.append(f"next: {nxt or 'all phases done'}")
    return "\n".join(lines)
