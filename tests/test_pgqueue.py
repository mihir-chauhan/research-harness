"""The Postgres line (rhweb/pgqueue.py). Needs a database: RH_TEST_PG_URL=postgresql://... ; skipped without one."""
import os
import threading
import time
import uuid

import pytest

URL = os.environ.get("RH_TEST_PG_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="RH_TEST_PG_URL is not set")


@pytest.fixture
def make():
    from rhweb.pgqueue import PgQueue
    site, made = "t-" + uuid.uuid4().hex[:10], []

    def _make(capacity=1, **kw):
        kw.setdefault("site", site)
        kw.setdefault("poll_s", 0.05)
        q = PgQueue(kw.pop("url", URL), capacity, **kw)
        made.append(q)
        return q
    yield _make
    for q in made:
        q.close()


def rows(q, where="TRUE"):
    with q.lock:
        return q._db().execute(f"SELECT project_id, state, outcome, recovered, attempts FROM rh_jobs WHERE site=%s AND {where} ORDER BY queued_at, id",
                               (q.site,)).fetchall()


def until(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_first_come_first_served_whoever_they_are(make):
    q = make(capacity=2)
    order, toks = [], {}
    t0 = time.time()
    # one account queues ten, then others queue one each: nobody is moved ahead of anybody
    users = [1] * 10 + list(range(2, 17))
    for i, u in enumerate(users):
        toks[f"p{i:02d}"] = object()
        q.enter(f"p{i:02d}", u, t0 + i * 0.01, toks[f"p{i:02d}"], new_attempt=True)
    assert until(lambda: q.snapshot() == {"running": 2, "waiting": 23, "capacity": 2})
    assert q.position("p02") == 1 and q.position("p24") == 23 and q.position("p00") is None

    def run(pid):
        assert q.wait_turn(pid, toks[pid], threading.Event()) == "run"
        order.append(pid)
        assert q.snapshot()["running"] <= 2
        time.sleep(0.03)
        q.leave(pid, toks[pid])

    ts = [threading.Thread(target=run, args=(p,)) for p in toks]
    [t.start() for t in ts]
    [t.join(20) for t in ts]
    assert len(order) == 25
    # two run at once, so neighbours may swap inside a pair; nobody starts before someone two or more ahead of them
    for i, pid in enumerate(order):
        assert abs(int(pid[1:]) - i) <= 1, order
    assert all(r[1] == "done" and r[2] == "finished" and r[4] == 1 for r in rows(q))
    assert q.snapshot() == {"running": 0, "waiting": 0, "capacity": 2}


def test_strictly_in_order_with_one_place(make):
    q = make(capacity=1)
    toks, order, t0 = {}, [], time.time()
    for i in range(12):
        toks[f"p{i:02d}"] = object()

    def submit(pid, i):
        q.enter(pid, i % 3, t0 + i * 0.001, toks[pid], new_attempt=True)
        assert q.wait_turn(pid, toks[pid], threading.Event()) == "run"
        order.append(pid)
        q.leave(pid, toks[pid])

    ts = [threading.Thread(target=submit, args=(p, i)) for i, p in enumerate(toks)]
    with q.refilling():                      # all twelve are in line before a place is handed out
        [t.start() for t in ts]
        assert until(lambda: len(rows(q)) == 12)
    [t.join(20) for t in ts]
    assert order == sorted(toks)


def test_a_restart_keeps_every_run_and_its_place(make):
    q1 = make(capacity=1, worker="first")
    t0 = time.time()
    ta = object()
    for i, pid in enumerate(["a", "b", "c"]):
        q1.enter(pid, 7, t0 + i, ta if pid == "a" else object(), new_attempt=True)
    assert q1.wait_turn("a", ta, threading.Event()) == "run"
    assert [r[:2] for r in rows(q1)] == [("a", "running"), ("b", "queued"), ("c", "queued")]
    q1.close()                               # the server dies: nothing leaves the line

    q2 = make(capacity=1, worker="second")
    assert q2.snapshot() == {"running": 1, "waiting": 2, "capacity": 1}       # the dead server's run still shows until it is taken back
    tok = {p: object() for p in "abc"}
    with q2.refilling():
        for i, pid in enumerate(["c", "a", "b"]):                           # whatever order the rows are read in
            q2.enter(pid, 7, t0 + "abc".index(pid), tok[pid], new_attempt=True)
    assert q2.wait_turn("a", tok["a"], threading.Event()) == "run"           # the run that was going goes first again
    assert q2.position("b") == 1 and q2.position("c") == 2
    got = rows(q2)
    assert [(r[0], r[1], r[3]) for r in got] == [("a", "running", 1), ("b", "queued", 0), ("c", "queued", 0)]       # same three rows, none new
    q2.leave("a", tok["a"])
    assert q2.wait_turn("b", tok["b"], threading.Event()) == "run"
    q2.leave("b", tok["b"])
    assert q2.wait_turn("c", tok["c"], threading.Event()) == "run"
    q2.leave("c", tok["c"])
    assert [r[1] for r in rows(q2)] == ["done"] * 3


def test_stop_while_waiting_moves_the_line_up(make):
    q = make(capacity=1)
    t0, tok = time.time(), {p: object() for p in "abcd"}
    for i, p in enumerate("abcd"):
        q.enter(p, i, t0 + i, tok[p], new_attempt=True)
    assert q.wait_turn("a", tok["a"], threading.Event()) == "run"
    assert q.position("d") == 3
    assert q.withdraw("b") is True and q.withdraw("b") is False
    assert q.position("c") == 1 and q.position("d") == 2
    stop = threading.Event()
    stop.set()
    assert q.wait_turn("c", tok["c"], stop) == "cancelled"
    assert q.position("d") == 1
    assert [(r[0], r[1], r[2]) for r in rows(q)] == [("a", "running", None), ("b", "cancelled", "stopped"), ("c", "cancelled", "stopped"),
                                                     ("d", "queued", None)]


def test_a_full_line_refuses(make):
    from rhweb.queue import QueueFull
    q = make(capacity=1, max_waiting=2)
    for i in range(3):
        q.enter(f"p{i}", i, time.time() + i, object(), new_attempt=True)
    assert until(lambda: q.snapshot()["waiting"] == 2)
    with pytest.raises(QueueFull):
        q.check_room()


def test_run_again_takes_a_new_place_at_the_end(make):
    q = make(capacity=1)
    t0 = time.time()
    q.acquire()                              # the machine is busy
    old, new = object(), object()
    q.enter("a", 1, t0, old, new_attempt=True)
    q.enter("b", 2, t0 + 1, object(), new_attempt=True)
    q.enter("a", 1, t0 + 2, new, new_attempt=True)
    assert q.position("b") == 1 and q.position("a") == 2
    assert q.wait_turn("a", old, threading.Event()) == "cancelled"
    assert [(r[0], r[1], r[2]) for r in rows(q)] == [("a", "cancelled", "replaced"), ("b", "queued", None), ("a", "queued", None)]


def test_a_row_nobody_waits_for_does_not_hold_up_the_line(make, monkeypatch):
    from rhweb import pgqueue
    monkeypatch.setattr(pgqueue, "ORPHAN_GRACE_S", 1.5)
    q = make(capacity=1)
    with q.lock:
        q._db().execute("INSERT INTO rh_jobs(site, project_id, user_id, state, queued_at) VALUES (%s,'ghost',1,'queued',%s)", (q.site, time.time() - 5))
    tok = object()
    q.enter("real", 2, time.time(), tok, new_attempt=True)
    assert q.position("real") == 2           # the ghost is ahead and is given time: its server may still be starting
    assert q.wait_turn("real", tok, threading.Event()) == "run"
    assert ("ghost", "cancelled", "orphaned") in [(r[0], r[1], r[2]) for r in rows(q)]


def test_two_servers_one_database_never_exceed_the_places(make):
    a, b = make(capacity=2, worker="A"), make(capacity=2, worker="B")
    t0, tok, peak, order, lock = time.time(), {}, [0], [], threading.Lock()
    going = [0]

    def run(q, pid, i):
        tok[pid] = object()
        q.enter(pid, i, t0 + i * 0.001, tok[pid], new_attempt=True)
        assert q.wait_turn(pid, tok[pid], threading.Event()) == "run"
        with lock:
            going[0] += 1
            peak[0] = max(peak[0], going[0])
            order.append(pid)
        time.sleep(0.05)
        with lock:
            going[0] -= 1
        q.leave(pid, tok[pid])

    ts = [threading.Thread(target=run, args=((a, b)[i % 2], f"p{i:02d}", i)) for i in range(10)]
    with a.refilling(), b.refilling():
        [t.start() for t in ts]
        assert until(lambda: len(rows(a)) == 10)
    [t.join(30) for t in ts]
    assert len(order) == 10 and peak[0] <= 2
    for i, pid in enumerate(order):
        assert abs(int(pid[1:]) - i) <= 1, order


def test_the_database_away_loses_nothing(make):
    from rhweb.pgqueue import PgQueue
    q = make(capacity=1, url="postgresql://nobody:x@127.0.0.1:1/none?connect_timeout=1")
    tok = object()
    q.enter("a", 1, time.time(), tok, new_attempt=True)          # does not raise; the run is in line in memory
    assert q.position("a") == 1 and q.snapshot()["waiting"] == 1
    got = []
    t = threading.Thread(target=lambda: got.append(q.wait_turn("a", tok, threading.Event())))
    t.start()
    time.sleep(0.3)
    assert not got                           # no place is handed out while the line cannot be read
    q.url = URL                              # the database is back
    t.join(10)
    assert got == ["run"]
    assert [(r[0], r[1]) for r in rows(q)] == [("a", "running")]
    q.leave("a", tok)
    assert [(r[0], r[1]) for r in rows(q)] == [("a", "done")]
