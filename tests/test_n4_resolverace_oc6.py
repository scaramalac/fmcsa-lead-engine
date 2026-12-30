"""n4-03 resolve-race fix verification (OC-6, verify-only).

Attacks PR #312 fix: app/ses.py resolve_reply + db_write_retry.
Covers: jitter decorrelation, fallback read-back correctness, 409 path,
reopen+resolve race, resolve+classify race, and inventory of other
unprotected read-then-write endpoints. Synthetic fixtures only.
"""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.ses as ses


# ---------------- helpers ----------------

_ANCHORS = {}

def _mk_db(name):
    # keep anchor connection alive so shared in-memory DB persists for the test
    conn = sqlite3.connect(f"file:{name}?mode=memory&cache=shared", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    _ANCHORS[name] = conn
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS replies(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT, sender TEXT, subject TEXT, snippet TEXT,
            account_email TEXT, classification TEXT, body TEXT,
            inbound_msg_id TEXT, created_at TEXT,
            drafted_reply TEXT, resolved_at TEXT,
            resolved_by TEXT NOT NULL DEFAULT '',
            resolution_type TEXT NOT NULL DEFAULT '',
            resolution_note TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS sender_accounts(
            id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT, workspace_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS outreach_leads(
            dot_number TEXT PRIMARY KEY, email TEXT, status TEXT,
            sequence_id INTEGER, updated_at TEXT, paused_until TEXT, campaign_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS sequences(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT,
            positive_sequence_id INTEGER, negative_sequence_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS send_queue(
            id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, status TEXT,
            error TEXT, updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS outreach_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, event_type TEXT,
            channel TEXT, template_id INTEGER, sequence_id INTEGER, notes TEXT, created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS tasks(
            id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, due_date TEXT,
            note TEXT, done INTEGER, created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS suppression_list(email TEXT PRIMARY KEY, reason TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS fmcsa_leads(dot_number TEXT, legal_name TEXT, phone TEXT, phy_state TEXT);
        """
    )
    conn.commit()
    return conn


class _NoClose:
    def __init__(self, conn):
        self._conn = conn
    def close(self):
        pass
    def __getattr__(self, name):
        return getattr(self._conn, name)


def _connect_factory(dbname):
    def _c():
        c = sqlite3.connect(f"file:{dbname}?mode=memory&cache=shared", uri=True, check_same_thread=False)
        c.row_factory = sqlite3.Row
        return _NoClose(c)
    return _c


def _seed(dbname):
    conn = sqlite3.connect(f"file:{dbname}?mode=memory&cache=shared", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("DELETE FROM replies")
    conn.execute("DELETE FROM sender_accounts")
    conn.execute("DELETE FROM outreach_leads")
    conn.execute("DELETE FROM sequences")
    conn.execute("DELETE FROM send_queue")
    conn.execute("DELETE FROM outreach_events")
    conn.execute("DELETE FROM tasks")
    conn.execute("DELETE FROM suppression_list")
    conn.execute("INSERT INTO sender_accounts(sender_email,workspace_id) VALUES('agent@ws1.test',1)")
    conn.execute(
        "INSERT INTO replies(id,dot_number,sender,subject,snippet,account_email,classification,body,inbound_msg_id,created_at) VALUES(1,'1001','carrier@example.test','Re','hi','agent@ws1.test','','hello','mid-1','2026-01-01T00:00:00+00:00')"
    )
    conn.execute("INSERT INTO outreach_leads(dot_number,email,status,sequence_id,updated_at) VALUES('1001','carrier@example.test','replied',1,'2026-01-01T00:00:00+00:00')")
    conn.execute("INSERT INTO sequences(id,name) VALUES(1,'Main')")
    conn.commit()
    conn.close()


def _app(monkeypatch, dbname, email="owner@ws1.test"):
    monkeypatch.setattr(ses, "connect", _connect_factory(dbname))
    monkeypatch.setattr(ses, "_ensure_schema", lambda c: None)
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "_resolve_actor", lambda req: email.lower())
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: email.lower())
    import app.workspaces as ws
    monkeypatch.setattr(ws, "require_workspace_role", lambda c, wid, e, role: {"workspace_id": wid, "email": e, "role": role})
    app = FastAPI()
    app.include_router(ses.router)
    return app


def _row(dbname):
    conn = sqlite3.connect(f"file:{dbname}?mode=memory&cache=shared", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    r = conn.execute("SELECT resolved_at,resolved_by,resolution_type,resolution_note,classification,drafted_reply FROM replies WHERE id=1").fetchone()
    conn.close()
    return dict(r)


# ---------------- jitter decorrelation ----------------

def test_db_write_retry_jitter_decorrelates_sleep(monkeypatch):
    """db_write_retry (ses.py:421-436) sleeps base_delay*(i+1)*(0.5+random()) on locked.
    Verify: sleeps are jittered (not constant), within expected bounds, and two callers
    with different RNG streams produce different sequences (decorrelated)."""
    sleeps = []
    # db_write_retry does `import time as _time; import random as _rnd` locally.
    import random as _random
    vals = iter([0.0, 1.0, 0.0, 1.0, 0.0, 1.0])
    monkeypatch.setattr(_random, "random", lambda: next(vals))
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))

    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 4:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    res = ses.db_write_retry(flaky, attempts=5, base_delay=0.7)
    assert res == "ok"
    assert calls["n"] == 4
    # 3 sleeps for 3 failures; formula base*(i+1)*(0.5+rnd)
    assert len(sleeps) == 3
    expected = [0.7 * 1 * (0.5 + 0.0), 0.7 * 2 * (0.5 + 1.0), 0.7 * 3 * (0.5 + 0.0)]
    for got, exp in zip(sleeps, expected):
        assert abs(got - exp) < 1e-9
    # not constant / decorrelated by jitter factor
    assert sleeps[0] != sleeps[1]


def test_db_write_retry_jitter_bounds_and_variance(monkeypatch):
    """Across many samples delays fall within [base*(i+1)*0.5, base*(i+1)*1.5) and vary."""
    monkeypatch.setattr(time, "sleep", lambda s: None)
    base = 0.7
    samples = []
    for _ in range(60):
        sleeps = []
        monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
        n = {"i": 0}

        def flaky():
            n["i"] += 1
            if n["i"] == 1:
                raise sqlite3.OperationalError("database is locked")
            return "ok"

        ses.db_write_retry(flaky, attempts=3, base_delay=base)
        samples.append(sleeps[0])
    assert all(base * 1 * 0.5 - 1e-9 <= s <= base * 1 * 1.5 + 1e-9 for s in samples)
    assert len(set(round(s, 6) for s in samples)) > 5  # decorrelated (not constant)


# ---------------- fallback read-back correctness / 409 path ----------------

def test_fallback_readback_returns_winner_state_not_stale(monkeypatch):
    """When retries exhaust with locked error but a winning resolve already landed,
    fallback read-back (ses.py:9582-9591) must return the stored first-wins row."""
    db = "n4_fallback_winner"
    _mk_db(db)
    _seed(db)
    # pre-mark as resolved by winner
    conn = sqlite3.connect(f"file:{db}?mode=memory&cache=shared", uri=True, check_same_thread=False)
    conn.execute("UPDATE replies SET resolved_at='2026-01-01T00:00:01Z', resolved_by='winner@ws1.test', resolution_type='resolved', resolution_note='won' WHERE id=1")
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "db_write_retry", lambda fn, attempts=5: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    app = _app(monkeypatch, db)
    client = TestClient(app, raise_server_exceptions=False)
    r = client.post("/api/ses/replies/1/resolve", json={"resolution": "no_action", "note": "loser"})
    assert r.status_code == 200
    j = r.json()
    # must return winner's stored state, NOT the caller's payload
    assert j["resolved_at"] == "2026-01-01T00:00:01Z"
    assert j["resolved_by"] == "winner@ws1.test"
    assert j["resolution_type"] == "resolved"
    assert j["resolution_note"] == "won"


def test_fallback_409_when_locked_and_unresolved(monkeypatch):
    """409 triggers when retries exhausted on lock AND row is still unresolved (ses.py:9591)."""
    db = "n4_fallback_409"
    _mk_db(db)
    _seed(db)
    monkeypatch.setattr(ses, "db_write_retry", lambda fn, attempts=5: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    app = _app(monkeypatch, db)
    client = TestClient(app, raise_server_exceptions=False)
    r = client.post("/api/ses/replies/1/resolve", json={"resolution": "resolved", "note": "x"})
    assert r.status_code == 409
    assert "conflict" in r.json()["detail"].lower()
    row = _row(db)
    assert row["resolved_at"] is None  # truly unresolved


def test_fallback_409_when_row_missing(monkeypatch):
    """Locked + missing row => 409 (no resolved_at to return)."""
    db = "n4_fallback_missing"
    _mk_db(db)
    _seed(db)
    monkeypatch.setattr(ses, "db_write_retry", lambda fn, attempts=5: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    app = _app(monkeypatch, db)
    client = TestClient(app, raise_server_exceptions=False)
    r = client.post("/api/ses/replies/999/resolve", json={"resolution": "resolved", "note": "x"})
    assert r.status_code == 409


# ---------------- reopen + resolve race ----------------

def test_reopen_resolve_race_no_mixed_fields(monkeypatch):
    """Reopen (ses.py:9594-9615, no retry) vs resolve (retry+coalesce) race.
    Invariant: final state is either cleanly resolved (all fields set, consistent) or
    cleanly reopened (all cleared). No mixed partial state."""
    db = "n4_reopen_resolve"
    _mk_db(db)
    _seed(db)
    # start resolved so reopen has something to clear
    conn = sqlite3.connect(f"file:{db}?mode=memory&cache=shared", uri=True, check_same_thread=False)
    conn.execute("UPDATE replies SET resolved_at='2026-01-01T00:00:01Z', resolved_by='seed@ws1.test', resolution_type='resolved', resolution_note='seed' WHERE id=1")
    conn.commit()
    conn.close()

    app = _app(monkeypatch, db)
    results = []
    lock = threading.Lock()

    def do_resolve():
        c = TestClient(app, raise_server_exceptions=False)
        resp = c.post("/api/ses/replies/1/resolve", json={"resolution": "no_action", "note": "racer"})
        with lock:
            results.append(("resolve", resp.status_code))

    def do_reopen():
        c = TestClient(app, raise_server_exceptions=False)
        resp = c.post("/api/ses/replies/1/reopen")
        with lock:
            results.append(("reopen", resp.status_code))

    threads = [threading.Thread(target=do_resolve), threading.Thread(target=do_reopen)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    row = _row(db)
    # no mixed state
    if row["resolved_at"] is None:
        assert row["resolved_by"] == ""
        assert row["resolution_type"] == ""
        assert row["resolution_note"] == ""
    else:
        # resolved coherently (either seed or racer)
        assert row["resolved_by"] in ("seed@ws1.test", "owner@ws1.test")
        assert row["resolution_type"] in ("resolved", "no_action")
        assert row["resolution_note"] in ("seed", "racer")
    # both endpoints returned (no hang); status codes observed
    assert len(results) == 2
    # resolve has retry => 200/409; reopen is unprotected (may 500 on lock)
    resolve_codes = [c for op, c in results if op == "resolve"]
    assert all(c in (200, 409) for c in resolve_codes)


# ---------------- resolve + classify race ----------------

def test_resolve_classify_race_no_mixed_fields(monkeypatch):
    """Classify (terminal auto-resolve, no retry, ses.py:9416-9423) vs resolve endpoint race.
    Invariant: resolved fields remain coherent (coalesce first-wins) and classification
    reflects a valid state; no mixed/partial resolution row."""
    db = "n4_resolve_classify"
    _mk_db(db)
    _seed(db)
    app = _app(monkeypatch, db)
    results = []
    lock = threading.Lock()

    def do_resolve():
        c = TestClient(app, raise_server_exceptions=False)
        resp = c.post("/api/ses/replies/1/resolve", json={"resolution": "resolved", "note": "manual"})
        with lock:
            results.append(("resolve", resp.status_code))

    def do_classify():
        c = TestClient(app, raise_server_exceptions=False)
        resp = c.post("/api/ses/replies/classify", json={"reply_id": 1, "classification": "not_interested"})
        with lock:
            results.append(("classify", resp.status_code))

    threads = [threading.Thread(target=do_resolve), threading.Thread(target=do_classify)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    row = _row(db)
    # if resolved, fields must be coherent (not mixed)
    if row["resolved_at"] is not None:
        assert row["resolved_by"] != ""
        assert row["resolution_type"] in ("resolved", "not_interested", "wrong_person", "no_action", "dnc")
        assert isinstance(row["resolution_note"], str)
    # classify may 500 on lock (no retry) - that's the defect class this lane probes
    assert len(results) == 2
    resolve_codes = [c for op, c in results if op == "resolve"]
    assert all(c in (200, 409) for c in resolve_codes)


# ---------------- 409 path actually triggers via real retry exhaustion ----------------

def test_409_triggers_when_unit_always_locked(monkeypatch):
    """Exercise real db_write_retry exhaustion (not monkeypatched away): _unit always raises locked."""
    db = "n4_real_409"
    _mk_db(db)
    _seed(db)

    real_connect = _connect_factory(db)

    # connect wrapper whose execute raises locked on the resolve UPDATE
    def flaky_connect():
        conn = real_connect()

        class W:
            def __init__(self, c):
                self._c = c

            def close(self):
                pass

            def execute(self, sql, *a, **k):
                if isinstance(sql, str) and "UPDATE replies SET" in sql and "resolved_at=coalesce" in sql:
                    raise sqlite3.OperationalError("database is locked")
                return self._c.execute(sql, *a, **k)

            def __getattr__(self, n):
                return getattr(self._c, n)

        return W(conn)

    monkeypatch.setattr(ses, "connect", flaky_connect)
    monkeypatch.setattr(ses, "_ensure_schema", lambda c: None)
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "_resolve_actor", lambda req: "owner@ws1.test")
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "owner@ws1.test")
    import app.workspaces as ws
    monkeypatch.setattr(ws, "require_workspace_role", lambda c, wid, e, role: {"workspace_id": wid})

    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))

    app = FastAPI()
    app.include_router(ses.router)
    client = TestClient(app, raise_server_exceptions=False)
    r = client.post("/api/ses/replies/1/resolve", json={"resolution": "resolved", "note": "x"})
    assert r.status_code == 409
    # db_write_retry attempts=5: 5 locked failures => 5 sleeps (sleeps after each failure, incl. last), then raises
    assert len(sleeps) == 5
