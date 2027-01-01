"""Consultation reminder machinery spec: 24h/1h reminders queue exactly once each,
respect template activation, dedupe on retry, never fire for past/cancelled appointments."""
import sqlite3
from datetime import datetime, timedelta, timezone
import pytest
from test_lifecycle_e2e import env  # noqa: F401 — fixture


def _setup(env):
    s = env["ses"]
    db = s.connect()
    db.commit()
    s.save_settings({"consult_remind24_template_id": "91", "consult_remind1h_template_id": "92"})
    db.execute("INSERT OR REPLACE INTO templates(id,channel,name,subject,body,active,created_at,updated_at) VALUES(91,'email','remind24','Consultation tomorrow','See you in 24h {{contact_name}} at {{appointment_time}}',1,datetime('now'),datetime('now'))")
    db.execute("INSERT OR REPLACE INTO templates(id,channel,name,subject,body,active,created_at,updated_at) VALUES(92,'email','remind1h','Consultation in 1 hour','One hour out',1,datetime('now'),datetime('now'))")
    db.commit()
    from app.consultations import ensure
    ensure(db)
    db.commit()
    return db


def test_24h_reminder_queues_once(env):
    db = _setup(env)
    from app.consultations import record_consultation, sweep_consultation_reminders
    appt = (datetime.now(timezone.utc) + timedelta(hours=20)).isoformat()
    record_consultation(db, "owner@example.com", appt, dot_number="C1", contact_name="Mike")
    db.commit()
    n = sweep_consultation_reminders(db)
    assert n == 1
    rows = db.execute("SELECT * FROM send_queue WHERE recipient='owner@example.com'").fetchall()
    assert len(rows) == 1
    assert "See you in 24h Mike" in rows[0]["body"]
    # second sweep: no duplicates
    n2 = sweep_consultation_reminders(db)
    assert n2 == 0
    assert db.execute("SELECT count(*) FROM send_queue WHERE recipient='owner@example.com'").fetchone()[0] == 1


def test_far_future_appointment_no_reminder_yet(env):
    db = _setup(env)
    from app.consultations import record_consultation, sweep_consultation_reminders
    appt = (datetime.now(timezone.utc) + timedelta(hours=72)).isoformat()
    record_consultation(db, "far@example.com", appt)
    db.commit()
    assert sweep_consultation_reminders(db) == 0


def test_past_appointment_never_reminds(env):
    db = _setup(env)
    from app.consultations import record_consultation, sweep_consultation_reminders
    appt = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    record_consultation(db, "past@example.com", appt)
    db.commit()
    assert sweep_consultation_reminders(db) == 0


def test_record_dedupes_same_slot(env):
    db = _setup(env)
    from app.consultations import record_consultation
    appt = (datetime.now(timezone.utc) + timedelta(hours=20)).isoformat()
    r1 = record_consultation(db, "dup@example.com", appt)
    r2 = record_consultation(db, "dup@example.com", appt)
    assert r1["ok"] and r2.get("duplicate")
    assert db.execute("SELECT count(*) FROM consultations WHERE contact_email='dup@example.com'").fetchone()[0] == 1


def test_unconfigured_templates_noop(env):
    s = env["ses"]
    db = s.connect()
    db.commit()
    s.save_settings({"consult_remind24_template_id": "", "consult_remind1h_template_id": ""})
    from app.consultations import ensure, record_consultation, sweep_consultation_reminders
    ensure(db)
    appt = (datetime.now(timezone.utc) + timedelta(hours=20)).isoformat()
    record_consultation(db, "noop@example.com", appt)
    db.commit()
    assert sweep_consultation_reminders(db) == 0


def test_1h_reminder_uses_own_template(env):
    db = _setup(env)
    from app.consultations import record_consultation, sweep_consultation_reminders
    appt = (datetime.now(timezone.utc) + timedelta(minutes=50)).isoformat()
    record_consultation(db, "soon@example.com", appt, contact_name="Ava")
    db.commit()
    n = sweep_consultation_reminders(db)
    assert n >= 1
    rows = db.execute("SELECT subject FROM send_queue WHERE recipient='soon@example.com'").fetchall()
    assert any("1 hour" in (r["subject"] if hasattr(r, "keys") else r[0]) for r in rows)
