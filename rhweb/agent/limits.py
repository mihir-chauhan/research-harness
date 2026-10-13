"""CPU, memory and process limits for one run, enforced by the kernel (Linux control groups, v2).

With many runs on one machine, each run's whole process tree (the agent, the experiments it starts,
the paper build) lives in its own control group under `RH_CGROUP_ROOT`: `cpu.max` caps the cores it
can use, `memory.max` is a hard limit (the kernel stops the run's biggest process, not a neighbour's),
`pids.max` caps its processes. When the run ends everything left in the group is killed.

The root is a directory the operator hands over (docs/DEPLOY.md): it must exist, be writable by the
server and have the cpu, memory and pids controllers. Without one (the Mac, a plain container) runs
start as before, unless `RH_RUN_LIMITS=require`, which refuses them instead.

The limits bind a run that cannot write to the control group files. Those belong to the server's user, so a
run under the same user (the Mac's sandbox-exec set-up, a container without the per-study users) could raise
its own limit or leave its group: there the limits stop accidents, not a run that works against them. With
each study under its own Unix user (rhweb/agent/jail.py, PR #50) the files are not the run's to write."""
from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

NEEDED = ("cpu", "memory", "pids")
MODES = ("auto", "require", "off")
PERIOD_US = 100_000
# the run's first process puts itself in the group, then becomes the command: nothing of the run is ever outside it
ENTER = 'echo $$ > "$0" && exec "$@"'


class LimitsUnavailable(Exception):
    pass


def _root(settings) -> Path | None:
    r = str(getattr(settings, "cgroup_root", "") or "").strip()
    return Path(r) if r else None


def problem(settings) -> str:
    """Why runs cannot be limited here ("" when they can)."""
    root = _root(settings)
    if root is None:
        return "RH_CGROUP_ROOT is not set"
    try:
        have = (root / "cgroup.controllers").read_text().split()
    except OSError as e:
        return f"{root} is not a control group this server can read ({e.strerror or e})"
    missing = [c for c in NEEDED if c not in have]
    if missing:
        return f"{root} lacks the {', '.join(missing)} controller(s)"
    if not os.access(root, os.W_OK):
        return f"{root} is not writable by the server"
    return ""


def mode(settings) -> str:
    m = str(getattr(settings, "run_limits", "auto") or "auto").strip().lower()
    return m if m in MODES else "require"       # a value we do not know is not a reason to run unlimited (load_settings refuses it)


def active(settings) -> bool:
    return mode(settings) != "off" and not problem(settings)


@dataclass
class Cage:
    """One run's control group. `wrap` the command, run it, then `close`."""
    path: Path

    def wrap(self, cmd: list[str]) -> list[str]:
        return ["/bin/sh", "-c", ENTER, str(self.path / "cgroup.procs"), *cmd]

    def usage(self) -> dict:
        """What the run used so far: CPU seconds, peak memory in MB, and how often the memory limit stopped a process."""
        out: dict = {}
        try:
            m = re.search(r"^usage_usec (\d+)", (self.path / "cpu.stat").read_text(), re.M)
            if m:
                out["cpu_seconds"] = round(int(m.group(1)) / 1e6, 1)
        except OSError:
            pass
        try:
            out["peak_memory_mb"] = round(int((self.path / "memory.peak").read_text()) / 2**20)
        except (OSError, ValueError):
            pass
        try:
            m = re.search(r"^oom_kill (\d+)", (self.path / "memory.events").read_text(), re.M)
            if m:
                out["oom_kills"] = int(m.group(1))
        except OSError:
            pass
        return out

    def close(self) -> dict:
        """Kill whatever the run left behind, remove the group, and return what it used."""
        used = self.usage()
        try:
            (self.path / "cgroup.kill").write_text("1")
        except OSError:
            pass
        for _ in range(50):                     # the kernel empties the group a moment after the kill
            try:
                self.path.rmdir()
                break
            except FileNotFoundError:
                break
            except OSError:
                time.sleep(0.1)
        return used


def open_cage(settings, name: str) -> Cage | None:
    """A control group for the run called `name`, with the configured limits. None when limits are off
    or not available here and not required; raises LimitsUnavailable when they are required."""
    m = mode(settings)
    if m == "off":
        return None
    why = problem(settings)
    if why:
        if m == "require":
            raise LimitsUnavailable(f"per-run limits are required (RH_RUN_LIMITS=require) but cannot be applied: {why}")
        return None
    root = _root(settings)
    path = root / ("run-" + re.sub(r"[^A-Za-z0-9_.-]", "_", name)[:80])
    try:
        on = (root / "cgroup.subtree_control").read_text().split()
        if any(c not in on for c in NEEDED):
            (root / "cgroup.subtree_control").write_text(" ".join("+" + c for c in NEEDED))
        if path.exists():                       # a run of this name that a dead server left behind
            Cage(path).close()
        path.mkdir()
        cpus, mem, pids = float(settings.run_cpus), int(settings.run_memory_mb), int(settings.run_pids)
        (path / "cpu.max").write_text(f"{int(cpus * PERIOD_US)} {PERIOD_US}" if cpus > 0 else "max")
        (path / "memory.max").write_text(str(mem * 2**20) if mem > 0 else "max")
        if mem > 0 and (path / "memory.swap.max").exists():
            (path / "memory.swap.max").write_text("0")          # a hard limit: no swapping around it
        (path / "pids.max").write_text(str(pids) if pids > 0 else "max")
    except OSError as e:
        try:
            path.rmdir()
        except OSError:
            pass
        if m == "require":
            raise LimitsUnavailable(f"per-run limits are required but the control group could not be set up: {e}")
        logging.getLogger("rhweb.agent").warning("run %s starts WITHOUT kernel limits: its control group could not be set up: %s", name, e)
        return None
    return Cage(path)


def describe(settings) -> str:
    """One line for the server's start-up log and `rhweb doctor`-style output."""
    why = problem(settings)
    if mode(settings) == "off":
        return "per-run limits: off"
    if why:
        return f"per-run limits: not applied ({why})" + ("; runs are refused" if mode(settings) == "require" else "")
    return (f"per-run limits: {settings.run_cpus:g} CPU, {settings.run_memory_mb} MB memory, {settings.run_pids} processes "
            f"(control groups under {_root(settings)})")
