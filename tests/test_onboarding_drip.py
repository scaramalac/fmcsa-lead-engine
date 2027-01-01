"""Onboarding drip enrollment spec: signing the agreement transitions the carrier out of
marketing funnels into the onboarding drip sequence — once, on the 0->1 transition only."""
import pytest
from test_lifecycle_e2e import env  # noqa: F401 — fixture


def _setup(env, seq_active=True):
    s = env["ses"]
    db = s.connect()
    db.execute("DELETE FROM outreach_leads")
    db.execute("INSERT INTO outreach_leads(dot_number,status,sequence_id,current_step,next_follow_up,created_at,updated_at) VALUES('D1','follow_up',2,3,'2027-01-10',datetime('now'),datetime('now'))")
    try:
        db.execute("INSERT INTO sequences(id,name,active,created_at,updated_at) VALUES(90,'onboarding drip',?,datetime('now'),datetime('now'))", (1 if seq_active else 0,))
    except Exception:
        db.execute("UPDATE sequences SET active=? WHERE id=90", (1 if seq_active else 0,))
    db.commit()  # release the write lock before save_settings opens its own connection
    s.save_settings({"onboarding_sequence_id": "90"})
    return db


def test_sign_transition_enrolls_drip(env):
    db = _setup(env)
    from app.onboarding_api import maybe_enroll_onboarding_drip
    maybe_enroll_onboarding_drip(db, "D1", 0, 1)
    db.commit()
    row = db.execute("SELECT sequence_id,current_step,status FROM outreach_leads WHERE dot_number='D1'").fetchone()
    assert row[0] == 90 and row[1] == 0 and row[2] == "follow_up", dict(zip(["sequence_id","current_step","status"], row))
    ev = db.execute("SELECT count(*) FROM outreach_events WHERE dot_number='D1' AND event_type='onboarding_drip_enrolled'").fetchone()[0]
    assert ev == 1


def test_resave_never_duplicates(env):
    db = _setup(env)
    from app.onboarding_api import maybe_enroll_onboarding_drip
    maybe_enroll_onboarding_drip(db, "D1", 0, 1)
    maybe_enroll_onboarding_drip(db, "D1", 1, 1)  # re-save: already signed before
    db.commit()
    assert db.execute("SELECT count(*) FROM outreach_events WHERE dot_number='D1' AND event_type='onboarding_drip_enrolled'").fetchone()[0] == 1


def test_unconfigured_drip_is_noop(env):
    s = env["ses"]
    db = s.connect()
    s.save_settings({"onboarding_sequence_id": ""})
    db.commit()
    from app.onboarding_api import maybe_enroll_onboarding_drip
    maybe_enroll_onboarding_drip(db, "D1", 0, 1)  # must not raise
    assert True


def test_pending_marketing_queue_rows_cancelled_on_conversion(env):
    db = _setup(env)
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at) VALUES('D1','d1@example.com','s','b','pending','2027-01-01',datetime('now'),datetime('now'))")
    db.commit()
    from app.onboarding_api import maybe_enroll_onboarding_drip
    maybe_enroll_onboarding_drip(db, "D1", 0, 1)
    db.commit()
    st = db.execute("SELECT status,error FROM send_queue WHERE dot_number='D1'").fetchone()
    assert st[0] == "cancelled" and "converted" in st[1]


def test_lead_not_in_pipeline_gets_created(env):
    db = _setup(env)
    db.execute("DELETE FROM outreach_leads WHERE dot_number='X9'")
    db.commit()
    from app.onboarding_api import maybe_enroll_onboarding_drip
    maybe_enroll_onboarding_drip(db, "X9", 0, 1)
    db.commit()
    row = db.execute("SELECT sequence_id,status FROM outreach_leads WHERE dot_number='X9'").fetchone()
    assert row is not None and row[0] == 90
