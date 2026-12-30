"""n5-03 / OC-10: classify_reply race probe (verify-only).

Targets remaining unprotected read-then-write path in app/ses.py:classify_reply.
Constructs concurrent classify operations against the same reply and pins
observable failure modes (500s under sqlite lock contention, and/or lost update
inconsistent state when both commits land).
"""
from __future__ import annotations

import sqlite3
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.ses as ses


_ANCHORS = {}


def _mk_db(name: str) -> sqlite3.Connection:
    conn = sqlite3.connect(
        f"file:{name}?mode=memory&cache=shared",
        uri=True,
        check_same_thread=False,
    )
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


def _connect_factory(dbname: str):
    def _c():
        c = sqlite3.connect(
            f"file:{dbname}?mode=memory&cache=shared",
            uri=True,
            check_same_thread=False,
        )
        c.row_factory = sqlite3.Row
        return _NoClose(c)

    return _c


def _seed(dbname: str) -> None:
    conn = sqlite3.connect(
        f"file:{dbname}?mode=memory&cache=shared",
        uri=True,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("DELETE FROM replies")
    conn.execute("DELETE FROM sender_accounts")
    conn.execute("DELETE FROM outreach_leads")
    conn.execute("DELETE FROM sequences")
    conn.execute("DELETE FROM send_queue")
    conn.execute("DELETE FROM outreach_events")
    conn.execute("DELETE FROM suppression_list")
    conn.execute("DELETE FROM fmcsa_leads")
    conn.execute("INSERT INTO sender_accounts(sender_email,workspace_id) VALUES('agent@ws1.test',1)")
    conn.execute(
        "INSERT INTO replies(id,dot_number,sender,subject,snippet,account_email,classification,body,inbound_msg_id,created_at,drafted_reply) "
        "VALUES(1,'1001','carrier@example.test','Re: Quote','hi','agent@ws1.test','','hello body','mid-1','2026-01-01T00:00:00+00:00','stale draft')"
    )
    conn.execute("INSERT INTO sequences(id,name,positive_sequence_id,negative_sequence_id) VALUES(1,'Main',NULL,NULL)")
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,email,status,sequence_id,updated_at) "
        "VALUES('1001','carrier@example.test','replied',1,'2026-01-01T00:00:00+00:00')"
    )
    conn.execute("INSERT INTO send_queue(dot_number,status,error,updated_at) VALUES('1001','pending','','2026-01-01T00:00:00+00:00')")
    conn.commit()
    conn.close()


def _app(monkeypatch, dbname: str, email: str = "owner@ws1.test") -> FastAPI:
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


def _row(dbname: str) -> dict:
    conn = sqlite3.connect(f"file:{dbname}?mode=memory&cache=shared", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT id,dot_number,classification,drafted_reply,resolved_at,resolved_by,resolution_type FROM replies WHERE id=1"
    ).fetchone()
    conn.close()
    return dict(row)


def _lead(dbname: str) -> dict:
    conn = sqlite3.connect(f"file:{dbname}?mode=memory&cache=shared", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT dot_number,status,sequence_id FROM outreach_leads WHERE dot_number='1001'").fetchone()
    conn.close()
    return dict(row)


def _events(dbname: str) -> list[dict]:
    conn = sqlite3.connect(f"file:{dbname}?mode=memory&cache=shared", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT event_type,notes FROM outreach_events ORDER BY id").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _run_concurrent_classify(monkeypatch, dbname: str, cls_a: str, cls_b: str):
    _mk_db(dbname)
    _seed(dbname)
    app = _app(monkeypatch, dbname)
    client = TestClient(app, raise_server_exceptions=False)
    barrier = threading.Barrier(2)
    results = []

    def classify(cls):
        barrier.wait()
        r = client.post("/api/ses/replies/classify", json={"reply_id": 1, "classification": cls})
        results.append((cls, r.status_code, r.text))

    threads = [threading.Thread(target=classify, args=(cls_a,)), threading.Thread(target=classify, args=(cls_b,))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_concurrent_conflicting_classify_shows_race_failure_mode(monkeypatch):
    """Conflicting concurrent classify against same reply (unprotected read-then-write).

    classify_reply (app/ses.py:9421-9528) has no CAS/row lock/db_write_retry around the
    mutation transaction. Racing two conflicting classifications yields an observable
    failure mode: either 500 from sqlite lock contention (unguarded write), or both 200
    with lost update / inconsistent state (both audit events recorded, final row/lead
    reflects only last writer).
    """
    saw_500 = False
    saw_lost_update = False
    last = None
    for i in range(6):
        db = f"n5_classify_conflict_{i}"
        results = _run_concurrent_classify(monkeypatch, db, "positive", "not_interested")
        last = (db, results)
        codes = sorted(code for _, code, _ in results)
        if 500 in codes:
            saw_500 = True
        if codes == [200, 200]:
            evts = _events(db)
            row = _row(db)
            lead = _lead(db)
            evt_types = sorted(e["event_type"] for e in evts)
            if evt_types == ["reply_classified_not_interested", "reply_classified_positive"] and row["classification"] == lead["status"]:
                saw_lost_update = True
        if saw_500 or saw_lost_update:
            break

    assert saw_500 or saw_lost_update, f"no race symptom observed; last={last}"


@pytest.mark.xfail(strict=True, reason="confirmed race: classify_reply (ses.py:9421-9528) has no CAS/transaction guard/retry; concurrent conflicting classifications produce 500 or lost-update inconsistency")
def test_conflicting_concurrent_classify_should_be_atomic(monkeypatch):
    """Desired safe contract: one classification wins atomically, other rejected/no-op."""
    db = "n5_classify_atomic_contract"
    results = _run_concurrent_classify(monkeypatch, db, "positive", "not_interested")
    codes = sorted(code for _, code, _ in results)
    evts = _events(db)
    row = _row(db)
    lead = _lead(db)
    # Safe contract (currently broken): exactly one applied transition, no 500.
    assert codes == [200, 409]
    assert len(evts) == 1
    assert row["classification"] == lead["status"]
