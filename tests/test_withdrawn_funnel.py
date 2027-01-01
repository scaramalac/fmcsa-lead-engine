"""Withdrawn-restart funnel acceptance: the complete path from authority withdrawal
to restart-sequence enrollment — activation readiness verification (sequence content
and activation remain operator decisions)."""
import sqlite3
import pytest
from test_lifecycle_e2e import env  # noqa: F401 — fixture


def _setup(env, switch="1"):
    s = env["ses"]
    db = s.connect()
    db.commit()
    s.save_settings({"switch_funnel_on_status_change": switch, "seq_for_status_withdrawn": "80"})
    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(80,'withdrawn restart',1,datetime('now'),datetime('now'))")
    # status_history in the attached fmcsa registry
    reg = sqlite3.connect(env["fdb"])
    reg.execute("CREATE TABLE IF NOT EXISTS status_history(dot_number TEXT, field TEXT, new_value TEXT, changed_at TEXT)")
    reg.execute("DELETE FROM status_history")
    reg.execute("INSERT INTO status_history VALUES('W9','authority_status','Withdrawn',datetime('now'))")
    reg.execute("INSERT OR IGNORE INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status) VALUES('W9','w9 co','w9@example.com','TX',1,1,'qualified','2026-12-01','Withdrawn')")
    reg.commit()
    db.execute("DELETE FROM outreach_leads WHERE dot_number='W9'")
    db.execute("INSERT INTO outreach_leads(dot_number,status,sequence_id,current_step,next_follow_up,created_at,updated_at) VALUES('W9','nurture',5,7,'2999-02-15',datetime('now'),datetime('now'))")
    db.commit()
    return db


def test_status_change_switches_funnel_and_resets_clock(env):
    db = _setup(env)
    from app.ses import status_change_funnel_sweep
    moved = status_change_funnel_sweep()
    assert moved == 1
    row = db.execute("SELECT sequence_id,current_step,next_follow_up FROM outreach_leads WHERE dot_number='W9'").fetchone()
    assert row[0] == 80 and row[1] == 0
    # clock reset: a nurture-parked lead (2999!) must become due immediately, not in 45 days
    assert row[2] <= __import__("datetime").date.today().isoformat(), row[2]


def test_switch_off_records_event_without_moving(env):
    db = _setup(env, switch="0")
    from app.ses import status_change_funnel_sweep
    moved = status_change_funnel_sweep()
    assert moved == 0
    row = db.execute("SELECT sequence_id FROM outreach_leads WHERE dot_number='W9'").fetchone()
    assert row[0] == 5, "switch disabled — lead must stay in original sequence"
    ev = db.execute("SELECT count(*) FROM outreach_events WHERE dot_number='W9' AND event_type='authority_status_changed'").fetchone()[0]
    assert ev == 1, "the status change is always recorded even when switching is off"


def test_signed_leads_never_switch(env):
    db = _setup(env)
    db.execute("UPDATE outreach_leads SET status='signed' WHERE dot_number='W9'")
    db.commit()
    from app.ses import status_change_funnel_sweep
    moved = status_change_funnel_sweep()
    assert moved == 0


def test_inactive_target_sequence_blocks_switch(env):
    db = _setup(env)
    db.execute("UPDATE sequences SET active=0 WHERE id=80")
    db.commit()
    from app.ses import status_change_funnel_sweep
    moved = status_change_funnel_sweep()
    assert moved == 0
    row = db.execute("SELECT sequence_id FROM outreach_leads WHERE dot_number='W9'").fetchone()
    assert row[0] == 5
