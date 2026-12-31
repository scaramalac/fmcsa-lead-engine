"""n5-03 (OC-8): classify_reply race probe (verify-only).

Concurrent classify operations on same reply: pins observable failure mode.
No app-code fixes.
"""
from __future__ import annotations

import sqlite3
import threading
from types import SimpleNamespace

import pytest


def _mk_db(tmp_path):
    db = tmp_path / "outreach.db"
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE replies(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            sender TEXT,
            subject TEXT,
            snippet TEXT,
            body TEXT,
            account_email TEXT,
            classification TEXT,
            drafted_reply TEXT,
            created_at TEXT,
            resolved_at TEXT,
            resolved_by TEXT,
            resolution_type TEXT,
            resolution_note TEXT,
            responded_at TEXT,
            worked_at TEXT
        )"""
    )
    conn.execute("""CREATE TABLE outreach_events(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, event_type TEXT, channel TEXT, template_id TEXT, sequence_id TEXT, notes TEXT, created_at TEXT)""")
    conn.execute("""CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, sequence_id INTEGER, status TEXT, updated_at TEXT)""")
    conn.execute("""CREATE TABLE sequences(id INTEGER PRIMARY KEY, name TEXT, positive_sequence_id INTEGER, negative_sequence_id INTEGER)""")
    conn.execute("""CREATE TABLE send_queue(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, status TEXT, error TEXT, updated_at TEXT)""")
    conn.execute("""CREATE TABLE tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, due_date TEXT, note TEXT, done INTEGER, created_at TEXT)""")
    conn.execute("""CREATE TABLE suppressions(id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT, reason TEXT, source TEXT, created_at TEXT)""")
    conn.execute("""INSERT INTO outreach_leads(dot_number,sequence_id,status,updated_at) VALUES('D1',1,'new','2026-01-01T00:00:00+00:00')""")
    conn.execute("""INSERT INTO sequences(id,name,positive_sequence_id,negative_sequence_id) VALUES(1,'main',NULL,NULL)""")
    conn.execute("""INSERT INTO replies(id,dot_number,sender,subject,snippet,body,account_email,classification,created_at) VALUES(1,'D1','carrier@example.test','hi','hello','hello body','owner@example.test','','2026-01-01T00:00:00+00:00')""")
    conn.execute("""INSERT INTO send_queue(dot_number,status,error,updated_at) VALUES('D1','pending','','2026-01-01T00:00:00+00:00')""")
    conn.execute("""INSERT INTO send_queue(dot_number,status,error,updated_at) VALUES('D1','pending','','2026-01-01T00:00:00+00:00')""")
    conn.commit()
    conn.close()
    return db


def _fake_request():
    return SimpleNamespace(headers={}, cookies={}, client=SimpleNamespace(host="127.0.0.1"))


def _patch_common(monkeypatch, ses, db):
    import app.outreach as outreach
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db)
    monkeypatch.setattr(ses, "_resolve_actor", lambda req: "owner@example.test")
    monkeypatch.setattr(ses, "_enforce_reply_mutation", lambda conn, reply, email: None)
    monkeypatch.setattr(ses, "_ensure_schema", lambda conn: None)
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda conn: True)
    monkeypatch.setattr(ses, "llm_draft_reply", lambda *a, **k: None)


def test_classify_reply_has_no_lock_retry_source_level():
    from pathlib import Path
    src = Path("app/ses.py").read_text(encoding="utf-8")
    start = src.find("def classify_reply(")
    end = src.find("\ndef ", start + 1)
    block = src[start:end]
    assert "db_write_retry" not in block
    assert "UPDATE replies SET classification" in block


def test_concurrent_classify_opposite_outcomes_observable_state(tmp_path, monkeypatch):
    """Deterministic race: both threads read same reply before either writes classification."""
    import app.ses as ses
    db = _mk_db(tmp_path)
    _patch_common(monkeypatch, ses, db)

    barrier = threading.Barrier(2, timeout=30)
    real_connect = ses.connect
    lock = threading.Lock()
    call_n = {"n": 0}

    class WrappedConn:
        def __init__(self, inner):
            self._inner = inner
        def execute(self, sql, params=()):
            if "UPDATE replies SET classification" in str(sql):
                barrier.wait(timeout=30)
            return self._inner.execute(sql, params)
        def __getattr__(self, name):
            return getattr(self._inner, name)

    def wrapped_connect():
        inner = real_connect()
        with lock:
            call_n["n"] += 1
        return WrappedConn(inner)

    monkeypatch.setattr(ses, "connect", wrapped_connect)

    results = {}
    errors = {}

    def run(name, classification):
        try:
            results[name] = ses.classify_reply(_fake_request(), {"reply_id": 1, "classification": classification})
        except Exception as e:
            errors[name] = e

    t1 = threading.Thread(target=run, args=("t1", "positive"))
    t2 = threading.Thread(target=run, args=("t2", "not_interested"))
    t1.start(); t2.start()
    t1.join(timeout=40); t2.join(timeout=40)

    assert "t1" not in errors, f"t1 errored: {errors.get('t1')}"
    assert "t2" not in errors, f"t2 errored: {errors.get('t2')}"
    assert results["t1"]["ok"] is True
    assert results["t2"]["ok"] is True

    c = sqlite3.connect(str(db))
    c.row_factory = sqlite3.Row
    reply = c.execute("SELECT classification, resolved_at, resolution_type FROM replies WHERE id=1").fetchone()
    lead = c.execute("SELECT status FROM outreach_leads WHERE dot_number='D1'").fetchone()
    q = c.execute("SELECT status, error FROM send_queue WHERE dot_number='D1' ORDER BY id").fetchall()
    tasks = c.execute("SELECT note FROM tasks WHERE dot_number='D1'").fetchall()
    events = c.execute("SELECT event_type, notes FROM outreach_events WHERE dot_number='D1' ORDER BY id").fetchall()
    c.close()

    assert reply["classification"] in ("positive", "not_interested")
    task_notes = [r["note"] for r in tasks]
    queue_statuses = [r["status"] for r in q]
    event_types = [r["event_type"] for r in events]

    has_positive_task = any("CALL hot lead" in (n or "") for n in task_notes)
    queue_cancelled = any(s == "cancelled" for s in queue_statuses)
    has_positive_event = "reply_classified_positive" in event_types
    has_not_interested_event = "reply_classified_not_interested" in event_types

    # both requests committed their own event trail
    assert has_positive_event
    assert has_not_interested_event
    # opposite side effect committed: not_interested cancels queue
    assert queue_cancelled
    # Conflicting committed side effects / last-write-wins inconsistency.
    final = reply["classification"]
    mixed = (
        (final == "positive" and queue_cancelled)
        or (final == "not_interested" and has_positive_task)
        or (has_positive_event and has_not_interested_event and queue_cancelled)
    )
    assert mixed, (
        f"expected conflicting committed side effects; got classification={final} "
        f"lead={lead['status']} queue={queue_statuses} tasks={task_notes} events={event_types}"
    )


@pytest.mark.xfail(strict=True, reason="classify_reply lacks atomic/idempotent guard: concurrent opposite classifications commit conflicting event trails and mixed side effects")
def test_concurrent_classify_should_be_atomic_and_consistent(tmp_path, monkeypatch):
    """Desired property: one classification decision commits atomically (no conflicting side effects)."""
    import app.ses as ses
    db = _mk_db(tmp_path)
    _patch_common(monkeypatch, ses, db)

    barrier = threading.Barrier(2, timeout=30)
    real_connect = ses.connect
    lock = threading.Lock()
    call_n = {"n": 0}

    class WrappedConn:
        def __init__(self, inner):
            self._inner = inner
        def execute(self, sql, params=()):
            if "UPDATE replies SET classification" in str(sql):
                barrier.wait(timeout=30)
            return self._inner.execute(sql, params)
        def __getattr__(self, name):
            return getattr(self._inner, name)

    def wrapped_connect():
        inner = real_connect()
        with lock:
            call_n["n"] += 1
        return WrappedConn(inner)

    monkeypatch.setattr(ses, "connect", wrapped_connect)

    errors = []
    def run(classification):
        try:
            ses.classify_reply(_fake_request(), {"reply_id": 1, "classification": classification})
        except Exception as e:
            errors.append(e)

    t1 = threading.Thread(target=run, args=("positive",))
    t2 = threading.Thread(target=run, args=("not_interested",))
    t1.start(); t2.start(); t1.join(timeout=40); t2.join(timeout=40)
    assert not errors

    c = sqlite3.connect(str(db))
    c.row_factory = sqlite3.Row
    reply = c.execute("SELECT classification FROM replies WHERE id=1").fetchone()
    lead = c.execute("SELECT status FROM outreach_leads WHERE dot_number='D1'").fetchone()
    q = c.execute("SELECT status FROM send_queue WHERE dot_number='D1' ORDER BY id").fetchall()
    events = c.execute("SELECT event_type FROM outreach_events WHERE dot_number='D1' ORDER BY id").fetchall()
    c.close()

    queue_statuses = [r["status"] for r in q]
    event_types = [r["event_type"] for r in events]
    has_positive_event = "reply_classified_positive" in event_types
    has_not_interested_event = "reply_classified_not_interested" in event_types
    queue_cancelled = any(s == "cancelled" for s in queue_statuses)

    # Desired invariant (not met today): only one outcome's side effects/event trail commits.
    assert not (has_positive_event and has_not_interested_event)
    if reply["classification"] == "positive":
        assert not queue_cancelled
        assert lead["status"] == "positive"
    else:
        assert lead["status"] == "not_interested"
