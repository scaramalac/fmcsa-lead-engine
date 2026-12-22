"""Spec 07A: carrier opportunity intelligence — transition detection, dedupe, confidence,
and the hard invariant that an event never enrolls anyone."""
import sqlite3

import pytest
from test_lifecycle_e2e import env  # noqa: F401


@pytest.fixture()
def opp(env):
    s = env["ses"]
    db = s.connect()
    db.execute("""CREATE TABLE IF NOT EXISTS carrier_state(
        dot_number TEXT PRIMARY KEY, authority_status TEXT NOT NULL DEFAULT '',
        power_units TEXT NOT NULL DEFAULT '', freight_tags TEXT NOT NULL DEFAULT '',
        first_seen TEXT NOT NULL DEFAULT '', last_seen TEXT NOT NULL DEFAULT '')""")
    db.execute("""CREATE TABLE IF NOT EXISTS opportunity_events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT NOT NULL, event_kind TEXT NOT NULL,
        prior_value TEXT NOT NULL DEFAULT '', current_value TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'registry_diff', event_date TEXT NOT NULL DEFAULT '',
        observed_at TEXT NOT NULL DEFAULT '', confidence TEXT NOT NULL DEFAULT 'medium',
        dedupe_key TEXT NOT NULL DEFAULT '', owner TEXT NOT NULL DEFAULT '',
        worked_at TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '', UNIQUE(dedupe_key))""")
    db.commit()
    yield {"s": s, "db": db, "fdb": env["fdb"]}
    db.close()


def _reg(fdb):
    r = sqlite3.connect(str(fdb))
    r.row_factory = sqlite3.Row
    return r


def test_revocation_detected_with_prior_and_current(opp):
    s, db, fdb = opp["s"], opp["db"], opp["fdb"]
    # first scan establishes baseline (records initial state, no transitions)
    s.scan_opportunities(db, "2026-12-01")
    assert db.execute("select count(*) from opportunity_events where event_kind like 'authority_lost%'").fetchone()[0] == 0
    # carrier A1 loses authority
    reg = _reg(fdb)
    reg.execute("update leads set authority_status='Revoked' where dot_number='A1'")
    reg.commit()
    reg.close()
    s.scan_opportunities(db, "2026-12-02")
    row = db.execute("select * from opportunity_events where dot_number='A1' and event_kind='authority_lost_revoked'").fetchone()
    assert row, "revocation transition not detected"
    assert row["prior_value"] == "active" and row["current_value"] == "revoked"
    assert row["confidence"] == "high"


def test_rescan_is_idempotent(opp):
    s, db, fdb = opp["s"], opp["db"], opp["fdb"]
    s.scan_opportunities(db, "2026-12-01")
    reg = _reg(fdb)
    reg.execute("update leads set authority_status='Withdrawn' where dot_number='A2'")
    reg.commit()
    reg.close()
    s.scan_opportunities(db, "2026-12-02")
    n1 = db.execute("select count(*) from opportunity_events").fetchone()[0]
    s.scan_opportunities(db, "2026-12-02")
    n2 = db.execute("select count(*) from opportunity_events").fetchone()[0]
    assert n1 == n2, "repeat scan produced duplicate events"


def test_reinstatement_detected(opp):
    s, db, fdb = opp["s"], opp["db"], opp["fdb"]
    s.scan_opportunities(db, "2026-12-01")
    reg = _reg(fdb)
    reg.execute("update leads set authority_status='Suspended' where dot_number='A1'")
    reg.commit()
    reg.close()
    s.scan_opportunities(db, "2026-12-02")
    reg = _reg(fdb)
    reg.execute("update leads set authority_status='Active' where dot_number='A1'")
    reg.commit()
    reg.close()
    s.scan_opportunities(db, "2026-12-03")
    row = db.execute("select * from opportunity_events where dot_number='A1' and event_kind='authority_reinstated'").fetchone()
    assert row, "reinstatement not detected"
    assert row["prior_value"] == "suspended"


def test_events_never_enroll(opp):
    """The hard invariant (spec 07A): scanning produces intelligence only — zero enrollment side effects."""
    s, db, fdb = opp["s"], opp["db"], opp["fdb"]
    s.scan_opportunities(db, "2026-12-01")
    reg = _reg(fdb)
    reg.execute("update leads set authority_status='Revoked'")
    reg.commit()
    reg.close()
    s.scan_opportunities(db, "2026-12-02")
    assert db.execute("select count(*) from outreach_leads").fetchone()[0] == 0, "opportunity scan enrolled recipients"
    assert db.execute("select count(*) from send_queue").fetchone()[0] == 0, "opportunity scan queued sends"


def test_fleet_reduction_detected(opp):
    s, db, fdb = opp["s"], opp["db"], opp["fdb"]
    reg = _reg(fdb)
    reg.execute("update leads set power_units=3 where dot_number='A1'")
    reg.commit()
    reg.close()
    s.scan_opportunities(db, "2026-12-01")
    reg = _reg(fdb)
    reg.execute("update leads set power_units=1 where dot_number='A1'")
    reg.commit()
    reg.close()
    s.scan_opportunities(db, "2026-12-02")
    row = db.execute("select * from opportunity_events where dot_number='A1' and event_kind='fleet_reduced_to_one'").fetchone()
    assert row, "fleet reduction not detected"
    assert row["prior_value"] == "3" and row["current_value"] == "1"
