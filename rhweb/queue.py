"""Who runs next. Studies and revisions wait here for one of the machine's places (`RH_MAX_JOBS`).

Two orders (`RH_QUEUE_ORDER`, docs/QUEUE.md):

- `fifo`, the default: first come, first served. The run that joined the line first gets the next place,
  whoever it belongs to.
- `fair`: a place goes to the account with the fewest runs going, among those to the account that was
  given a place longest ago, and then to the run that has waited longest: accounts take turns, so one
  person who queues ten studies does not hold up everyone who queued one after them.

The order is kept in memory and rebuilt from the database after a restart (each queued row carries the
time it joined, `projects.queued_at`), so a run keeps its place across a restart. `rhweb/pgqueue.py` is
the same line kept in Postgres.

The same rule gives every waiting run its position, which the study page shows.

A study can be queued more than once in its life (run again, revised), and a thread of an earlier attempt
can still be unwinding when the next one joins. So an entry is one *attempt*, named by that attempt's
cancel switch: a thread only ever waits on, takes out or gives back the entry of its own attempt."""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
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
    token: object                               # the attempt this entry belongs to (its cancel switch)
    entered: float = field(default_factory=time.time)   # when it joined this server's line: the wait limit counts from here
    turn: threading.Event = field(default_factory=threading.Event)


class RunQueue:
    """`capacity` runs at once, at most `per_user` of them one account's (0: no limit of its own),
    at most `max_waiting` in line (0: no limit)."""

    def __init__(self, capacity: int, per_user: int = 0, max_waiting: int = 0, order: str = "fifo"):
        self.capacity, self.per_user, self.max_waiting = max(1, int(capacity)), max(0, int(per_user)), max(0, int(max_waiting))
        self.fifo = order != "fair"
        self.lock = threading.Lock()
        self.waiting: dict[str, _Entry] = {}
        self.running: dict[str, _Entry] = {}
        self.served: dict[int, int] = {}        # user id -> when the account was last given a place (a counter, not a clock)
        self._turns = 0
        self.held = 0                           # places taken out of use (`acquire`): maintenance, and the tests' busy machine
        self.paused = 0                         # no place is handed out while this is set (`refilling`)
        self._seq = 0

    # ------------------------------------------------------------ the order
    def _going(self) -> dict[int, int]:
        n: dict[int, int] = {}
        for e in self.running.values():
            n[e.user_id] = n.get(e.user_id, 0) + 1
        return n

    def _key(self, e: _Entry, going: dict[int, int], served: dict[int, int]):
        if self.fifo:
            return (e.queued_at, e.seq)
        return (going.get(e.user_id, 0), served.get(e.user_id, 0), e.queued_at, e.seq)

    def _order(self) -> list[_Entry]:
        """The line as it stands, if places came free one at a time. (With `fair`, or a cap per account, an
        estimate: runs end in an order nobody knows, and the cap can hold a run back longer than its number says.)"""
        going, served, turns = self._going(), dict(self.served), self._turns
        left, out = sorted(self.waiting.values(), key=lambda x: (x.queued_at, x.seq)), []
        while left:
            e = min(left, key=lambda x: self._key(x, going, served))
            left.remove(e)
            out.append(e)
            turns += 1
            served[e.user_id] = turns
        return out

    def _grant(self) -> None:
        """Hand free places to the runs whose turn it is (called with the lock held)."""
        while not self.paused and len(self.running) + self.held < self.capacity:
            going = self._going()
            # not an account at its cap, and not a study whose earlier attempt still holds its place
            ready = [e for e in self.waiting.values()
                     if e.pid not in self.running and (not self.per_user or going.get(e.user_id, 0) < self.per_user)]
            if not ready:
                return
            e = min(ready, key=lambda x: self._key(x, going, self.served))
            del self.waiting[e.pid]
            self.running[e.pid] = e
            self._turns += 1
            self.served[e.user_id] = self._turns
            e.turn.set()

    # ------------------------------------------------------------ a run's life in the queue
    def check_room(self) -> None:
        """Raise QueueFull when the line is as long as it may get."""
        with self.lock:
            if self.max_waiting and len(self.waiting) >= self.max_waiting:
                raise QueueFull(len(self.waiting), self.max_waiting)

    def enter(self, pid: str, user_id: int, queued_at: float | None = None, token: object = None, *, new_attempt: bool = False) -> None:
        """The attempt `token` of study `pid` joins the line. In it already (waiting or with a place): no change.
        Another attempt of the study is waiting: it stays, unless this is a `new_attempt` (a start), which takes
        its place in the line. Another attempt still holds a place: this one waits until that place is given back."""
        with self.lock:
            cur = self.waiting.get(pid)
            if cur is not None and (cur.token is token or not new_attempt):
                return
            held = self.running.get(pid)
            if held is not None and (held.token is token or not new_attempt):
                return
            self._seq += 1
            self.waiting[pid] = _Entry(pid, user_id, time.time() if queued_at is None else float(queued_at), self._seq, token)
            self._grant()

    def wait_turn(self, pid: str, token: object, cancel: threading.Event, timeout_s: float = 0) -> str:
        """Block until the attempt has a place. Returns "run" (it holds a place: call `leave` when it ends),
        "cancelled" or "timeout" (it is out of the line and holds nothing). `timeout_s` counts from the
        time the run joined this server's line (a restart starts the count again); 0 waits for as long as it takes."""
        with self.lock:
            e = self.waiting.get(pid)
            if e is None or e.token is not token:           # not this attempt's entry: it has a place already, or it is not in the line
                held = self.running.get(pid)
                return "run" if held is not None and held.token is token else "cancelled"
        while not e.turn.wait(0.2):
            why = "cancelled" if cancel.is_set() else "timeout" if timeout_s and time.time() - e.entered > timeout_s else ""
            with self.lock:
                if self.running.get(pid) is e:
                    return "run"                # the place was granted while we looked: the attempt has it
                if self.waiting.get(pid) is not e:
                    return "cancelled"          # taken out of the line by someone else (`withdraw`, a newer attempt)
                if why:
                    del self.waiting[pid]
                    return why
        return "run"

    def withdraw(self, pid: str) -> bool:
        """Take the study's waiting run out of the line (a person stopped it). False when none is waiting: a
        run that already holds a place gives it back itself, when it has stopped."""
        with self.lock:
            return self.waiting.pop(pid, None) is not None

    def forget(self, user_id: int) -> None:
        """An account was deleted. This line keeps nothing once a run has left it."""

    def leave(self, pid: str, token: object) -> None:
        """The attempt is over: its place, or its spot in the line, is free. Another attempt's is not touched."""
        with self.lock:
            for d in (self.waiting, self.running):
                e = d.get(pid)
                if e is not None and e.token is token:
                    del d[pid]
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

    def stats(self) -> dict:
        return self.snapshot()

    def close(self) -> None:
        pass

    # ------------------------------------------------------------ taking a place out of use
    def acquire(self) -> None:
        with self.lock:
            self.held += 1

    def release(self) -> None:
        with self.lock:
            self.held = max(0, self.held - 1)
            self._grant()

    @contextmanager
    def refilling(self):
        """Enter many runs, then hand out the places among all of them at once (after a restart): without it
        the first to be entered would take the places, whoever's turn it is."""
        with self.lock:
            self.paused += 1
        try:
            yield
        finally:
            with self.lock:
                self.paused -= 1
                self._grant()
