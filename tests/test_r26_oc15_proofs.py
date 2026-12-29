"""R26 OC-15 proofs: outreach_events recording + query behavior (synthetic only)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401


def _db(env):
    db = env["ses"].connect()
    db.row_factory = sqlite3.Row
    return db


def _event_rows(db, where="1=1", args=()):
    return [dict(r) for r in db.execute(
        f"SELECT id,dot_number,event_type,channel,template_id,sequence_id,notes,created_at FROM outreach_events WHERE {where} ORDER BY id",
        args,
    ).fetchall()]


def test_record_event_inserts_exact_fields_once(env):
    ses = env["ses"]
    db = _db(env)
    try:
        before = db.execute("SELECT count(*) c FROM outreach_events").fetchone()["c"]
        ses.record_event(db, "12345", "call_attempt", "phone", template_id=7, sequence_id=9, notes="left vm")
        db.commit()
        rows = _event_rows(db, "dot_number='12345' AND event_type='call_attempt'")
        assert len(rows) == 1
        r = rows[0]
        assert r["dot_number"] == "12345"
        assert r["event_type"] == "call_attempt"
        assert r["channel"] == "phone"
        assert r["template_id"] == 7
        assert r["sequence_id"] == 9
        assert r["notes"] == "left vm"
        datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
        after = db.execute("SELECT count(*) c FROM outreach_events").fetchone()["c"]
        assert after == before + 1
    finally:
        db.close()


def test_upsert_outreach_emits_single_event_and_persists_business_mutation(env, monkeypatch):
    import app.outreach as outreach

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", env["odb"])
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", env["fdb"])
    outreach.init_outreach_db()

    lead = outreach.upsert_outreach(
        "DOT-EVT-1",
        {"status": "queued", "assigned_campaign": "main", "notes": "hello", "channel": "email", "event_notes": "created by test"},
        "lead_queued",
    )
    assert lead["dot_number"] == "DOT-EVT-1"
    assert lead["status"] == "queued"

    db = _db(env)
    try:
        lead_row = db.execute("SELECT dot_number,status,notes FROM outreach_leads WHERE dot_number='DOT-EVT-1'").fetchone()
        assert lead_row is not None
        assert lead_row["status"] == "queued"
        assert lead_row["notes"] == "hello"

        rows = _event_rows(db, "dot_number='DOT-EVT-1'")
        assert len(rows) == 1
        assert rows[0]["event_type"] == "lead_queued"
        assert rows[0]["channel"] == "email"
        assert rows[0]["notes"] == "created by test"
    finally:
        db.close()

    outreach.upsert_outreach("DOT-EVT-1", {"status": "contacted"}, None)
    db = _db(env)
    try:
        rows = _event_rows(db, "dot_number='DOT-EVT-1'")
        assert len(rows) == 1
        lead_row = db.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT-EVT-1'").fetchone()
        assert lead_row["status"] == "contacted"
    finally:
        db.close()


def test_bulk_status_emits_event_only_for_updated_rows(env, monkeypatch):
    import app.google_auth as ga
    import app.outreach as outreach

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", env["odb"])
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", env["fdb"])
    monkeypatch.setattr(ga, "current_email", lambda req: "test@example.com")
    outreach.init_outreach_db()

    outreach.upsert_outreach("D1", {"status": "queued"}, None)
    outreach.upsert_outreach("D2", {"status": "queued"}, None)

    from app.main import app
    client = TestClient(app)
    resp = client.post("/api/outreach/bulk-status", json={"dot_numbers": ["D1", "D2", "MISSING"], "status": "not_interested"})
    assert resp.status_code == 200
    assert resp.json()["updated"] == 2

    db = _db(env)
    try:
        rows = _event_rows(db, "event_type='bulk_status_change'")
        assert len(rows) == 2
        assert [r["dot_number"] for r in rows] == ["D1", "D2"]
        # actual notes format is "status -> not_interested" (unicode arrow in source)
        assert [r["notes"].endswith("not_interested") for r in rows] == [True, True]
        assert [r["notes"].startswith("status ") for r in rows] == [True, True]
        missing = _event_rows(db, "dot_number='MISSING'")
        assert missing == []
        q1 = db.execute("SELECT status FROM outreach_leads WHERE dot_number='D1'").fetchone()["status"]
        q2 = db.execute("SELECT status FROM outreach_leads WHERE dot_number='D2'").fetchone()["status"]
        assert q1 == "not_interested"
        assert q2 == "not_interested"
    finally:
        db.close()


def test_delete_lead_emits_removed_event_once_and_keeps_blocklist(env, monkeypatch):
    import app.google_auth as ga
    import app.outreach as outreach

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", env["odb"])
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", env["fdb"])
    monkeypatch.setattr(ga, "current_email", lambda req: "test@example.com")
    outreach.init_outreach_db()

    # create fmcsa lead row in attached schema used by delete_lead
    fdb = sqlite3.connect(str(env["fdb"]))
    try:
        fdb.execute("CREATE TABLE IF NOT EXISTS leads(dot_number TEXT, email_address TEXT, legal_name TEXT)")
        fdb.execute("INSERT OR REPLACE INTO leads(dot_number,email_address,legal_name) VALUES('DEL1','delete-me@example.com','Delete Me LLC')")
        fdb.commit()
    finally:
        fdb.close()
    outreach.upsert_outreach("DEL1", {"status": "queued", "notes": "x"}, None)

    from app.main import app
    client = TestClient(app)
    resp = client.delete("/api/outreach/leads/DEL1")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True

    db = _db(env)
    try:
        assert db.execute("SELECT 1 FROM outreach_leads WHERE dot_number='DEL1'").fetchone() is None
        evs = _event_rows(db, "dot_number='DEL1' AND event_type='removed_from_outreach'")
        assert len(evs) == 1
        assert evs[0]["notes"] == ""
        bl = db.execute("SELECT kind,reason FROM blocklist WHERE lower(value)=lower('delete-me@example.com')").fetchone()
        assert bl is not None
        assert bl["kind"] == "email"
        assert "GDPR suppression-on-delete" in (bl["reason"] or "")
    finally:
        db.close()


def test_events_endpoint_filters_by_dot_and_orders_desc(env, monkeypatch):
    import app.outreach as outreach

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", env["odb"])
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", env["fdb"])
    outreach.init_outreach_db()

    db = _db(env)
    try:
        db.execute("INSERT INTO outreach_events(dot_number,event_type,channel,template_id,sequence_id,notes,created_at) VALUES('A','e1','email',NULL,NULL,'n1','2026-01-01T00:00:00Z')")
        db.execute("INSERT INTO outreach_events(dot_number,event_type,channel,template_id,sequence_id,notes,created_at) VALUES('A','e2','sms',NULL,NULL,'n2','2026-01-02T00:00:00Z')")
        db.execute("INSERT INTO outreach_events(dot_number,event_type,channel,template_id,sequence_id,notes,created_at) VALUES('B','e3','email',NULL,NULL,'n3','2026-01-03T00:00:00Z')")
        db.commit()
    finally:
        db.close()

    from app.main import app
    client = TestClient(app)
    r = client.get("/api/outreach/events/A")
    assert r.status_code == 200
    rows = r.json()["rows"]
    assert [row["dot_number"] for row in rows] == ["A", "A"]
    assert [row["event_type"] for row in rows] == ["e2", "e1"]  # created_at desc
    assert all(row["dot_number"] != "B" for row in rows)


def test_activity_endpoint_returns_rows_and_total(env, monkeypatch):
    import app.outreach as outreach

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", env["odb"])
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", env["fdb"])
    outreach.init_outreach_db()

    db = _db(env)
    try:
        db.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES('X','evt_x','email','x','2026-01-01T00:00:00Z')")
        db.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES('Y','evt_y','email','y','2026-01-02T00:00:00Z')")
        db.commit()
    finally:
        db.close()

    from app.main import app
    client = TestClient(app)
    r = client.get("/api/outreach/activity?limit=10&offset=0&workspace=all")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 2
    assert any(row["dot_number"] == "X" and row["event_type"] == "evt_x" for row in body["rows"])
    assert any(row["dot_number"] == "Y" and row["event_type"] == "evt_y" for row in body["rows"])


@pytest.mark.xfail(strict=True, reason="app/outreach.py:541-549 inserts outreach event in same tx without isolation; event-insert failure rolls back business mutation")
def test_event_write_failure_does_not_rollback_business_mutation(env, monkeypatch):
    import app.outreach as outreach

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", env["odb"])
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", env["fdb"])
    outreach.init_outreach_db()

    real_connect = outreach.connect

    class _ProxyConn:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, params=()):
            if "INSERT INTO outreach_events" in str(sql):
                raise sqlite3.OperationalError("simulated event insert failure")
            return self._conn.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    def _connect():
        return _ProxyConn(real_connect())

    monkeypatch.setattr(outreach, "connect", _connect)

    with pytest.raises(sqlite3.OperationalError):
        outreach.upsert_outreach("DOT-FAIL", {"status": "queued", "notes": "keep me"}, "lead_queued")

    db = _db(env)
    try:
        row = db.execute("SELECT status,notes FROM outreach_leads WHERE dot_number='DOT-FAIL'").fetchone()
        # desired invariant: business mutation committed despite event-write failure
        assert row is not None
        assert row["status"] == "queued"
        assert row["notes"] == "keep me"
    finally:
        db.close()


def test_event_rows_can_be_filtered_by_channel_and_date(env):
    ses = env["ses"]
    db = _db(env)
    try:
        db.execute("INSERT INTO outreach_events(dot_number,event_type,channel,template_id,sequence_id,notes,created_at) VALUES('C1','touch','email',NULL,NULL,'e','2026-01-01T10:00:00Z')")
        db.execute("INSERT INTO outreach_events(dot_number,event_type,channel,template_id,sequence_id,notes,created_at) VALUES('C1','touch','sms',NULL,NULL,'s','2026-01-02T10:00:00Z')")
        db.execute("INSERT INTO outreach_events(dot_number,event_type,channel,template_id,sequence_id,notes,created_at) VALUES('C2','touch','email',NULL,NULL,'o','2026-01-03T10:00:00Z')")
        db.commit()

        email_rows = [dict(r) for r in db.execute("SELECT dot_number,channel,created_at FROM outreach_events WHERE channel=? ORDER BY id", ("email",)).fetchall()]
        assert [(r["dot_number"], r["channel"]) for r in email_rows[-2:]] == [("C1", "email"), ("C2", "email")]

        jan2 = [dict(r) for r in db.execute("SELECT dot_number,channel,created_at FROM outreach_events WHERE created_at>=? AND created_at<? ORDER BY id", ("2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z")).fetchall()]
        assert len(jan2) == 1
        assert jan2[0]["dot_number"] == "C1"
        assert jan2[0]["channel"] == "sms"

        dot_channel = [dict(r) for r in db.execute("SELECT dot_number,channel FROM outreach_events WHERE dot_number=? AND channel=? ORDER BY id", ("C1", "sms")).fetchall()]
        assert len(dot_channel) == 1
        assert dot_channel[0]["channel"] == "sms"
    finally:
        db.close()

