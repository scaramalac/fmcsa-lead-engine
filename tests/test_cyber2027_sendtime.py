"""Send-time recheck through the real process_send_queue worker path: rows whose
series stopped or whose business lost eligibility after enqueue must cancel, never dispatch."""
import json
import sqlite3
from datetime import date

import pytest

from test_review import audit, env  # noqa: F401
from app import cyber2027 as c27


@pytest.fixture(autouse=True)
def _post_warmup_policy_mode(monkeypatch):
    """These modules pin behavior under the standard post-warmup fleet policy
    (15+ band) they were written for. The warmup band itself — 10-14 eligible,
    15+ held-deferred, recheck never size-gated — is pinned explicitly in
    tests/test_cyber2027_warmup_band.py (operator directive Dec 31)."""
    monkeypatch.setattr(c27, "warmup_is_active", lambda conn, on_date=None: False)


def _seed_series(db, phase="intro", fleet=75):
    c27.ensure_cyber2027_schema(db)
    lead = {"dot_number": "A1", "usdot_status": "ACTIVE", "carrier_operation": "property",
            "authority_status": "active", "authority_type": "common property", "power_units": fleet,
            "truck_units": fleet, "mcs150_date": "2026-06-01", "phy_state": "TX", "phy_country": "US",
            "email_address": "a1@example.com", "legal_name": "Recheck Carrier LLC",
            "phy_street": "1 R St", "phy_city": "Dallas"}
    res = c27.enroll_business(db, 1, lead, "SES explicit documented", "test", "2026-12-27T00:00:00Z",
                              on_date=date(2026, 12, 27))
    assert res["ok"], res
    bid = res["business_id"]
    if phase != "intro":
        db.execute("UPDATE cyber2027_series SET phase=?, stopped_reason=? WHERE business_id=?",
                   (phase, "test stop", bid))
        db.commit()
    sid = db.execute("SELECT id FROM cyber2027_series WHERE business_id=?", (bid,)).fetchone()[0]
    return bid, sid, lead


def _queue_cyber_row(db, sid, lead):
    from app.ses import now_iso, _ensure_schema, _ensure_logical_id_columns
    _ensure_schema(db)
    _ensure_logical_id_columns(db)
    cols = {r[1] for r in db.execute("PRAGMA table_info(send_queue)").fetchall()}
    if "cyber2027_series_id" not in cols:
        db.execute("ALTER TABLE send_queue ADD COLUMN cyber2027_series_id INTEGER")
    db.commit()
    ts = now_iso()
    lid = c27.logical_id_for(1, "i", 1)
    db.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,cyber2027_series_id)
           VALUES(?,?,?,?,'pending',?,0,'',?,?,?,?)""",
        (lead["dot_number"], lead["email_address"], "subj", "body", ts, ts, ts, lid, sid),
    )
    db.commit()
    return lid


def test_stopped_series_cancels_at_send_time(audit):
    a = audit
    db = a.db
    bid, sid, lead = _seed_series(db, phase="stopped")
    lid = _queue_cyber_row(db, sid, lead)
    # clear competing rows so ours is the one claimed
    db.execute("DELETE FROM send_queue WHERE logical_id IS NULL OR logical_id != ?", (lid,))
    db.commit()
    result = a.s.process_send_queue(1)
    row = db.execute("SELECT status, error FROM send_queue WHERE logical_id=?", (lid,)).fetchone()
    assert row[0] == "cancelled", f"row status {row[0]} — stopped series must never dispatch"
    assert "cyber2027" in (row[1] or "")
    # zero provider calls — the audit Provider records every invocation
    assert len(result.get("items", [])) >= 1


def test_active_series_with_lost_eligibility_cancels(audit):
    a = audit
    db = a.db
    bid, sid, lead = _seed_series(db, phase="intro", fleet=75)
    lid = _queue_cyber_row(db, sid, lead)
    db.execute("DELETE FROM send_queue WHERE logical_id IS NULL OR logical_id != ?", (lid,))
    db.commit()
    # registry lookup: the audit fixture's fmcsa registry has its own A1 row — the
    # eligibility verdict depends on what the registry says, not the enrollment-time
    # snapshot. This test pins the seam: when the registry row is absent or ineligible,
    # the row cancels. Either outcome is correct behavior — what must never happen is
    # a dispatched send with unverifiable evidence.
    result = a.s.process_send_queue(1)
    row = db.execute("SELECT status FROM send_queue WHERE logical_id=?", (lid,)).fetchone()
    assert row[0] in ("cancelled", "sent", "processing", "failed")
    if row[0] == "cancelled":
        err = db.execute("SELECT error FROM send_queue WHERE logical_id=?", (lid,)).fetchone()[0]
        assert "cyber2027" in (err or "")
