"""Polling reuses a connection without caching authorization or crossing worker threads."""
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import sign_in
from rhweb.db import DB
from rhweb.security import Sessions


def test_scope_closes_after_error_and_nested_scope_does_not_close_outer(tmp_path):
    db = DB(tmp_path / 'db')
    with pytest.raises(RuntimeError):
        with db.connection_scope():
            with db.conn() as outer:
                with db.connection_scope(), db.conn() as inner:
                    assert inner is outer
                assert outer.execute('SELECT 1').fetchone()[0] == 1
            raise RuntimeError('handler failed')
    with pytest.raises(sqlite3.ProgrammingError):
        outer.execute('SELECT 1')
    assert db.one('SELECT 2 AS n')['n'] == 2


def test_scopes_are_thread_confined_and_see_external_commits(tmp_path):
    db = DB(tmp_path / 'db')
    db.run('CREATE TABLE scope_probe (n INTEGER)')
    db.run('INSERT INTO scope_probe VALUES (0)')
    barrier = threading.Barrier(2)
    def read():
        with db.connection_scope(), db.conn() as c:
            assert db.one('SELECT n FROM scope_probe')['n'] == 0
            barrier.wait(timeout=5)
            barrier.wait(timeout=5)
            return c, db.one('SELECT n FROM scope_probe')['n']
    def write():
        with db.connection_scope(), db.conn() as c:
            barrier.wait(timeout=5)
            db.run('UPDATE scope_probe SET n=9')
            barrier.wait(timeout=5)
            return c
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(read), pool.submit(write)
        (reader, value), writer = a.result(), b.result()
    assert value == 9 and reader is not writer


@pytest.mark.parametrize('suffix', ['', '/swarm'])
def test_poll_rechecks_session_and_owner_with_one_connection(make_client, monkeypatch, suffix):
    client = make_client(swarm='on')
    sign_in(client)
    db = client.app_ref.state.db
    uid = db.one('SELECT id FROM users WHERE login=?', ('tester',))['id']
    pid = 'abcdef012345'
    db.run("INSERT INTO projects(id,user_id,seed,status,backend,created,updated) VALUES (?,?,?,'awaiting_answers','mock','now','now')", (pid, uid, 'Synthetic polling test'))
    path = f'/api/projects/{pid}{suffix}'
    connect = sqlite3.connect
    opened = []
    def counted(*args, **kwargs):
        c = connect(*args, **kwargs); opened.append(c); return c
    monkeypatch.setattr(sqlite3, 'connect', counted)
    assert client.get(path).status_code == 200
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute('SELECT 1')
    # Ownership changes and session revocation must be visible on the next poll.
    other = db.run("INSERT INTO users(login,auth,created) VALUES ('other','dev','now')")
    db.run('UPDATE projects SET user_id=? WHERE id=?', (other, pid))
    assert client.get(path).status_code == 404
    db.run('UPDATE projects SET user_id=? WHERE id=?', (uid, pid))
    assert client.get(path).status_code == 200
    Sessions(db).close_all(uid)
    assert client.get(path).status_code == 401
