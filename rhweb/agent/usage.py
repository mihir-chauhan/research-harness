"""What one run's processes take: peak memory and CPU time, sampled from outside.

The kernel counts this exactly where the run has a control group (rhweb/agent/limits.py). Where it has none
(the Mac, a managed container), this is the measurement: every `interval` seconds the run's process tree is
read (`/proc` on Linux, `ps` elsewhere) and the largest total and the CPU time seen so far are kept. A
process that lived for less than one interval can be missed, so the CPU figure is a floor.

The tree is the run's first process and everything below it; in the container also every process of the
Unix user that owns the study's folder (a process that left the tree is still the study's)."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

_TICK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
_PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096


def _proc_table() -> dict[int, tuple[int, int, float, int]]:
    """{pid: (parent, resident bytes, cpu seconds, uid)} of every process (Linux)."""
    out = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat") as f:
                rest = f.read().rsplit(")", 1)[1].split()       # after the name, which may hold spaces and brackets
            uid = os.stat(f"/proc/{d}").st_uid
        except (OSError, IndexError):
            continue                            # it ended while we looked
        try:
            out[int(d)] = (int(rest[1]), int(rest[21]) * _PAGE, (int(rest[11]) + int(rest[12])) / _TICK, uid)
        except (ValueError, IndexError):
            continue
    return out


def _clock(text: str) -> float:
    """`ps` CPU time ([dd-]hh:mm:ss or mm:ss.cc) in seconds."""
    days, _, rest = text.rpartition("-")
    parts = [float(x) for x in rest.split(":")]
    secs = 0.0
    for x in parts:
        secs = secs * 60 + x
    return secs + (int(days) * 86400 if days.isdigit() else 0)


def _ps_table() -> dict[int, tuple[int, int, float, int]]:
    try:
        r = subprocess.run(["ps", "-axo", "pid=,ppid=,rss=,uid=,time="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {}
    out = {}
    for line in r.stdout.splitlines():
        f = line.split()
        try:
            out[int(f[0])] = (int(f[1]), int(f[2]) * 1024, _clock(f[4]), int(f[3]))
        except (ValueError, IndexError):
            continue
    return out


def table() -> dict[int, tuple[int, int, float, int]]:
    return _proc_table() if sys.platform.startswith("linux") and os.path.isdir("/proc/self") else _ps_table()


def tree(procs: dict, root: int, uid: int | None = None) -> set[int]:
    kids: dict[int, list[int]] = {}
    for pid, (parent, *_rest) in procs.items():
        kids.setdefault(parent, []).append(pid)
    seen, todo = set(), [root]
    while todo:
        p = todo.pop()
        if p in seen or p not in procs:
            continue
        seen.add(p)
        todo.extend(kids.get(p, []))
    if uid is not None:
        seen |= {pid for pid, row in procs.items() if row[3] == uid}
    return seen


class Meter:
    def __init__(self, pid: int, workspace: Path | None = None, interval: float = 2.0):
        self.pid, self.interval = int(pid), float(interval)
        self.uid = None
        try:                                    # the container: the study's own user (never root's, never this server's)
            from . import jail
            if workspace is not None and jail.enabled():
                owner = os.stat(workspace).st_uid
                self.uid = owner if jail.in_range(owner) else None
        except Exception:
            self.uid = None
        self.peak, self.cpu = 0, {}
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name=f"meter-{pid}")
        self._thread.start()

    def sample(self) -> None:
        procs = table()
        mine = tree(procs, self.pid, self.uid)
        self.peak = max(self.peak, sum(procs[p][1] for p in mine))
        for p in mine:
            self.cpu[p] = max(self.cpu.get(p, 0.0), procs[p][2])

    def _loop(self) -> None:
        while True:
            try:
                self.sample()
            except Exception:                   # a measurement; never the reason a run is disturbed
                pass
            if self._over.wait(self.interval):
                return

    def stop(self) -> dict:
        self._over.set()
        self._thread.join(timeout=10)
        if not self.cpu:
            return {}
        return {"peak_memory_mb": round(self.peak / 2**20), "cpu_seconds": round(sum(self.cpu.values()), 1)}
