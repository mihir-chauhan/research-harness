"""Who runs next. Studies and revisions wait here for one of the machine's places (`RH_MAX_JOBS`).

A place goes to the account with the fewest runs going, among those to the account that was given a
place longest ago, and then to the run that has waited longest: accounts take turns, so one person who
queues ten studies does not hold up everyone who queued one after them. The
order is kept in memory and rebuilt from the database after a restart (each queued row carries the
time it joined, `projects.queued_at`), so a run keeps its place across a restart.

The same rule gives every waiting run its position, which the study page shows."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


class QueueFull(Exception):
    def __init__(self, waiting: int, limit: int):
        super().__init__(f"The queue is full: {waiting} runs are waiting, which is the most it holds. Try again later.")
        self.waiting, self.limit = waiting, limit


@dataclass
class _Entry:
    pid: str
    user_id: int
    queued_at: float
    seq: int
    entered: float = field(default_factory=time.time)   # when it joined this server's line: the wait limit counts from here
    turn: threading.Event = field(default_factory=threading.Event)


class RunQueue:
    """`capacity` runs at once, at most `per_user` of them one account's (0: no limit of its own),
    at most `max_waiting` in line (0: no limit)."""

    def __init__(self, capacity: int, per_user: int = 0, max_waiting: int = 0):
        self.capacity, self.per_user, self.max_waiting = max(1, int(capacity)), max(0, int(per_user)), max(0, int(max_waiting))
        self.lock = threading.Lock()
        self.waiting: dict[str, _Entry] = {}
        self.running: dict[str, int] = {}       # project id -> user id
        self.served: dict[int, int] = {}        # user id -> when the account was last given a place (a counter, not a clock)
        self._turns = 0
        self.held = 0                           # places taken out of use (`acquire`): maintenance, and the tests' busy machine
        self._seq = 0

    # ------------------------------------------------------------ the order
    def _going(self) -> dict[int, int]:
        n: dict[int, int] = {}
        for uid in self.running.values():
            n[uid] = n.get(uid, 0) + 1
        return n

    @staticmethod
    def _key(e: _Entry, going: dict[int, int], served: dict[int, int]):
        return (going.get(e.user_id, 0), served.get(e.user_id, 0), e.queued_at, e.seq)

    def _order(self) -> list[_Entry]:
        """The line as it stands, if places came free one at a time: accounts take turns."""
        going, served, turns = self._going(), dict(self.served), self._turns
        left, out = list(self.waiting.values()), []
        while left:
            e = min(left, key=lambda x: self._key(x, going, served))
            left.remove(e)
            out.append(e)
            turns += 1
            served[e.user_id] = turns
        return out

    def _grant(self) -> None:
        """Hand free places to the runs whose turn it is (called with the lock held)."""
        while len(self.running) + self.held < self.capacity:
            going = self._going()
            ready = [e for e in self.waiting.values() if not self.per_user or going.get(e.user_id, 0) < self.per_user]
            if not ready:
                return
            e = min(ready, key=lambda x: self._key(x, going, self.served))
            del self.waiting[e.pid]
            self.running[e.pid] = e.user_id
            self._turns += 1
            self.served[e.user_id] = self._turns
            e.turn.set()

    # ------------------------------------------------------------ a run's life in the queue
    def check_room(self) -> None:
        """Raise QueueFull when the line is as long as it may get."""
        with self.lock:
            if self.max_waiting and len(self.waiting) >= self.max_waiting:
                raise QueueFull(len(self.waiting), self.max_waiting)

    def enter(self, pid: str, user_id: int, queued_at: float | None = None) -> None:
        with self.lock:
            if pid in self.waiting or pid in self.running:
                return
            self._seq += 1
            self.waiting[pid] = _Entry(pid, user_id, time.time() if queued_at is None else float(queued_at), self._seq)
            self._grant()

    def wait_turn(self, pid: str, cancel: threading.Event, timeout_s: float = 0) -> str:
        """Block until the run has a place. Returns "run" (it holds a place: call `leave` when it ends),
        "cancelled" or "timeout" (it has left the line and holds nothing). `timeout_s` counts from the
        time the run joined this server's line (a restart starts the count again); 0 waits for as long as it takes."""
        with self.lock:
            e = self.waiting.get(pid)
            if e is None:
                return "run" if pid in self.running else "cancelled"
        while not e.turn.wait(0.2):
            why = "cancelled" if cancel.is_set() else "timeout" if timeout_s and time.time() - e.entered > timeout_s else ""
            if why:
                with self.lock:
                    if self.waiting.pop(pid, None) is not None or pid not in self.running:
                        return why              # out of the line (here, or already taken out by `withdraw`)
                    return "run"                # the place was granted while we looked: the run has it
        return "run"

    def withdraw(self, pid: str) -> bool:
        """Take a waiting run out of the line (a person stopped it). False when it is not waiting: a run that
        already holds a place gives it back itself, when it has stopped."""
        with self.lock:
            return self.waiting.pop(pid, None) is not None

    def leave(self, pid: str) -> None:
        with self.lock:
            self.waiting.pop(pid, None)
            self.running.pop(pid, None)
            self._grant()

    # ------------------------------------------------------------ what a person is shown
    def position(self, pid: str) -> int | None:
        """1 for the run that gets the next free place; None for a run that is not waiting."""
        with self.lock:
            if pid not in self.waiting:
                return None
            return next(i for i, e in enumerate(self._order(), 1) if e.pid == pid)

    def snapshot(self) -> dict:
        with self.lock:
            return {"running": len(self.running), "waiting": len(self.waiting), "capacity": self.capacity}

    # ------------------------------------------------------------ taking a place out of use
    def acquire(self) -> None:
        with self.lock:
            self.held += 1

    def release(self) -> None:
        with self.lock:
            self.held = max(0, self.held - 1)
            self._grant()
