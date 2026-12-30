"""
n4-03 / OC-3: resolve-race fix verification (verify-only).

Attacks tonight's concurrent-resolve fix (PR #312): db_write_retry + resolve_reply.
Synthetic only. No fixes.
"""
import sqlite3
import time

import pytest
from fastapi import HTTPException

from app import ses


class Req:
    cookies = {}
    headers = {}


def _db(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    import app.outreach as outreach
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db, raising=False)
    conn = ses.connect()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS replies(
            id INTEGER PRIMARY KEY,
            dot_number TEXT,
            sender TEXT,
            subject TEXT,
            body TEXT,
            classification TEXT,
            drafted_reply TEXT,
            account_email TEXT,
            received_at TEXT,
            resolved_at TEXT,
            resolved_by TEXT,
            resolution_type TEXT,
            resolution_note TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS sender_accounts(
            id INTEGER PRIMARY KEY,
            sender_email TEXT,
            workspace_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS workspace_memberships(
            id INTEGER PRIMARY KEY,
            workspace_id INTEGER,
            user_email TEXT,
            role TEXT
        );
        CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY, name TEXT);
        """
    )
    conn.execute("INSERT INTO workspaces(id,name) VALUES(1,'ws1')")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,workspace_id) VALUES(1,'acct@example.com',1)")
    conn.execute("INSERT INTO workspace_memberships(id,workspace_id,user_email,role) VALUES(1,1,'owner@example.test','admin')")
    conn.execute(
        "INSERT INTO replies(id,dot_number,sender,subject,body,classification,account_email,created_at) VALUES(101,'D1','lead@example.com','s','b','','acct@example.com','2026-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    return db


def _auth(monkeypatch, email="owner@example.test"):
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: email)
    # bypass workspace role lookup complexity in isolated sqlite fixture
    import app.workspaces as ws
    monkeypatch.setattr(ws, "require_workspace_role", lambda conn, wid, email, minimum: "owner")


# --- db_write_retry jitter / behavior ---

def test_db_write_retry_jitter_decorrelates(monkeypatch):
    delays = []
    monkeypatch.setattr(time, "sleep", lambda d: delays.append(d))
    calls = {"n": 0}
    def flaky():
        calls["n"] += 1
        if calls["n"] < 4:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    # db_write_retry does `import random as _rnd` locally; patch the module function
    import random as _rnd
    seq = iter([0.0, 0.99, 0.5])
    monkeypatch.setattr(_rnd, "random", lambda: next(seq))

    out = ses.db_write_retry(flaky, attempts=5, base_delay=1.0)
    assert out == "ok"
    assert calls["n"] == 4
    # 3 sleeps for 3 failures; formula: base_delay*(i+1)*(0.5+random)
    assert delays == [1.0 * 1 * (0.5 + 0.0), 1.0 * 2 * (0.5 + 0.99), 1.0 * 3 * (0.5 + 0.5)]
    assert len(set(delays)) == len(delays)  # decorrelated (not identical)


def test_db_write_retry_raises_non_lock_operational_error(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda d: None)
    def boom():
        raise sqlite3.OperationalError("disk i/o error")
    with pytest.raises(sqlite3.OperationalError):
        ses.db_write_retry(boom, attempts=5, base_delay=0.01)


def test_db_write_retry_exhausts_lock_errors(monkeypatch):
    delays = []
    monkeypatch.setattr(time, "sleep", lambda d: delays.append(d))
    import random
    monkeypatch.setattr(random, "random", lambda: 0.0)
    def locked():
        raise sqlite3.OperationalError("database is locked")
    with pytest.raises(sqlite3.OperationalError):
        ses.db_write_retry(locked, attempts=3, base_delay=0.1)
    # current impl sleeps on every locked attempt (including last) before raising at end
    assert len(delays) == 3
    assert delays == [0.1*1*0.5, 0.1*2*0.5, 0.1*3*0.5]


# --- resolve_reply correctness ---

def test_resolve_first_wins_under_retry(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    _auth(monkeypatch)
    # force one transient lock to prove retry path works
    real = ses.db_write_retry
    calls = {"n": 0}
    def flaky_retry(fn, attempts=3, base_delay=0.7):
        def wrapped():
            calls["n"] += 1
            if calls["n"] == 1:
                raise sqlite3.OperationalError("database is locked")
            return fn()
        return real(wrapped, attempts=attempts, base_delay=0.001)
    monkeypatch.setattr(ses, "db_write_retry", flaky_retry)

    r = ses.resolve_reply(101, Req(), {"resolution": "resolved", "note": "ok"})
    assert r["resolved_at"]
    assert r["resolved_by"] == "owner@example.test"
    assert r["resolution_type"] == "resolved"
    assert r["resolution_note"] == "ok"


def test_resolve_fallback_returns_winner_state_when_retries_exhausted(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    _auth(monkeypatch)

    # Simulate: _unit always hits lock (loser), but another worker already resolved the row.
    def always_locked(fn, attempts=3, base_delay=0.7):
        # pre-seed winning resolution as the "other worker"
        conn = ses.connect()
        conn.execute("UPDATE replies SET resolved_at='2026-01-01T01:00:00Z', resolved_by='winner@example.test', resolution_type='no_action', resolution_note='won' WHERE id=101")
        conn.commit()
        conn.close()
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(ses, "db_write_retry", always_locked)
    r = ses.resolve_reply(101, Req(), {"resolution": "resolved", "note": "loser"})
    # must return the winner's first-wins state, never the loser's payload
    assert r["resolved_at"] == "2026-01-01T01:00:00Z"
    assert r["resolved_by"] == "winner@example.test"
    assert r["resolution_type"] == "no_action"
    assert r["resolution_note"] == "won"


def test_resolve_fallback_409_when_unresolved_and_retries_exhausted(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    _auth(monkeypatch)
    def always_locked(fn, attempts=3, base_delay=0.7):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(ses, "db_write_retry", always_locked)

    with pytest.raises(HTTPException) as ei:
        ses.resolve_reply(101, Req(), {"resolution": "resolved"})
    assert ei.value.status_code == 409
    assert "conflict" in ei.value.detail.lower()


def test_resolve_fallback_409_when_reply_missing_after_exhaustion(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    _auth(monkeypatch)
    def always_locked(fn, attempts=3, base_delay=0.7):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(ses, "db_write_retry", always_locked)
    # delete the row to simulate missing/stale id
    conn = ses.connect(); conn.execute("DELETE FROM replies WHERE id=101"); conn.commit(); conn.close()
    with pytest.raises(HTTPException) as ei:
        ses.resolve_reply(101, Req(), {"resolution": "resolved"})
    assert ei.value.status_code == 409


def test_reopen_then_resolve_fallback_returns_409_not_stale_resolution(tmp_path, monkeypatch):
    # models reopen+resolve race where retries exhausted and fallback read sees reopened (NULL) row
    _db(tmp_path, monkeypatch)
    _auth(monkeypatch)
    # row was resolved then reopened (resolved_at NULL)
    conn = ses.connect()
    conn.execute("UPDATE replies SET resolved_at=NULL, resolved_by='', resolution_type='', resolution_note='' WHERE id=101")
    conn.commit(); conn.close()

    def always_locked(fn, attempts=3, base_delay=0.7):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(ses, "db_write_retry", always_locked)

    with pytest.raises(HTTPException) as ei:
        ses.resolve_reply(101, Req(), {"resolution": "resolved"})
    # fallback must NOT fabricate a resolution; it must ask caller to retry
    assert ei.value.status_code == 409


def test_resolve_never_overwrites_first_resolution_even_with_racing_payload(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    _auth(monkeypatch)
    r1 = ses.resolve_reply(101, Req(), {"resolution": "dnc", "note": "first"})
    r2 = ses.resolve_reply(101, Req(), {"resolution": "resolved", "note": "second"})
    assert r2["resolved_at"] == r1["resolved_at"]
    assert r2["resolution_type"] == "dnc"
    assert r2["resolution_note"] == "first"
    assert r2["resolved_by"] == "owner@example.test"


def test_reopen_has_no_lock_retry_and_raises_on_locked_db(tmp_path, monkeypatch):
    # documents unprotected pattern: reopen_reply does plain write with no db_write_retry
    _db(tmp_path, monkeypatch)
    _auth(monkeypatch)

    real_connect = ses.connect
    class WrapConn:
        def __init__(self, inner):
            self._inner = inner
        def execute(self, sql, *a):
            if sql.strip().upper().startswith("UPDATE REPLIES SET RESOLVED_AT=NULL"):
                raise sqlite3.OperationalError("database is locked")
            return self._inner.execute(sql, *a)
        def __getattr__(self, n):
            return getattr(self._inner, n)

    def connect_wrap():
        return WrapConn(real_connect())
    monkeypatch.setattr(ses, "connect", connect_wrap)

    with pytest.raises(sqlite3.OperationalError):
        ses.reopen_reply(101, Req())


def test_classify_has_no_lock_retry_and_raises_on_locked_db(tmp_path, monkeypatch):
    # classify_reply mutates replies without db_write_retry
    _db(tmp_path, monkeypatch)
    _auth(monkeypatch)

    real_connect = ses.connect
    class WrapConn:
        def __init__(self, inner):
            self._inner = inner
        def execute(self, sql, *a):
            s = " ".join(sql.split()).lower()
            if s.startswith("update replies set classification"):
                raise sqlite3.OperationalError("database is locked")
            return self._inner.execute(sql, *a)
        def __getattr__(self, n):
            return getattr(self._inner, n)
    monkeypatch.setattr(ses, "connect", lambda: WrapConn(real_connect()))

    with pytest.raises(sqlite3.OperationalError):
        ses.classify_reply(Req(), {"reply_id": 101, "classification": "not_interested"})
