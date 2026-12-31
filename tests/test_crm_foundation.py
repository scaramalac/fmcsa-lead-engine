"""P0 CRM foundation — inactive-by-design invariants: recording is internal-only,
commission math is exact, validation rejects sloppy money inputs, nothing transmits."""
import os
import sqlite3
import pytest

import app.fleetscore.crm as crm


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    conn = crm._conn()
    yield conn
    conn.close()


def test_activity_creates_account_and_record(db):
    aid = crm.record_activity("Example.COM", "assessment_completed", source="landing")
    assert aid
    acc = db.execute("SELECT * FROM crm_account WHERE domain='example.com'").fetchone()
    assert acc and acc["first_seen"] > 0
    acts = db.execute("SELECT * FROM crm_activity WHERE domain='example.com'").fetchall()
    assert len(acts) == 1 and acts[0]["kind"] == "assessment_completed"
    assert acts[0]["halo_synced"] == 0  # never synced — nothing transmits


def test_repeat_activity_updates_last_seen(db):
    crm.record_activity("x.com", "assessment_completed", now=1000.0)
    crm.record_activity("x.com", "booking_confirmed", now=2000.0)
    acc = db.execute("SELECT * FROM crm_account WHERE domain='x.com'").fetchone()
    assert acc["first_seen"] == 1000.0
    assert acc["last_activity"] == 2000.0
    assert db.execute("SELECT COUNT(*) c FROM crm_account").fetchone()["c"] == 1


def test_empty_inputs_rejected(db):
    assert crm.record_activity("", "x") is None
    assert crm.record_activity("x.com", "") is None


def test_commission_math_exact(db):
    db.execute("INSERT INTO partner_agreement VALUES('ag1','efros',1.0,0.5,0,1000.0)")
    cid = crm.record_commission(db, "ag1", "x.com", "onboarding_fee", 100000, 1.0, "2027-01")
    db.commit()
    row = db.execute("SELECT * FROM commission_ledger WHERE id=?", (cid,)).fetchone()
    assert row["commission_cents"] == 100000  # 100% onboarding share
    cid2 = crm.record_commission(db, "ag1", "x.com", "recurring_margin", 40000, 0.5, "2027-01")
    db.commit()
    row2 = db.execute("SELECT * FROM commission_ledger WHERE id=?", (cid2,)).fetchone()
    assert row2["commission_cents"] == 20000  # 50% recurring margin


def test_commission_rounding_conservative(db):
    """Odd cents round via round() — 333 cents at 50% = 166 or 167, never negative, never inflated beyond gross."""
    db.execute("INSERT INTO partner_agreement VALUES('ag1','efros',1.0,0.5,0,1000.0)")
    cid = crm.record_commission(db, "ag1", "x.com", "recurring_margin", 333, 0.5, "2027-01")
    db.commit()
    row = db.execute("SELECT * FROM commission_ledger WHERE id=?", (cid,)).fetchone()
    assert row["commission_cents"] in (166, 167)
    assert row["commission_cents"] <= row["gross_cents"]


@pytest.mark.parametrize("kind,share,gross,period", [
    ("bogus_kind", 0.5, 1000, "2027-01"),
    ("onboarding_fee", 0, 1000, "2027-01"),      # zero share invalid
    ("onboarding_fee", 1.5, 1000, "2027-01"),    # share >100% invalid
    ("onboarding_fee", 0.5, 0, "2027-01"),       # zero gross invalid
    ("onboarding_fee", 0.5, -500, "2027-01"),    # negative gross invalid
    ("onboarding_fee", 0.5, 1000, "Jan 2027"),   # bad period shape
])
def test_sloppy_money_inputs_rejected(db, kind, share, gross, period):
    with pytest.raises(ValueError):
        crm.record_commission(db, "ag1", "x.com", kind, gross, share, period)


def test_summary_honestly_empty(db):
    s = crm.commission_summary(db)
    assert s["periods"] == []
    assert s["active"] is False


def test_halo_disabled_by_default(db):
    assert crm.halo_enabled() is False
    # pending view is a reporting view only
    crm.record_activity("x.com", "assessment_completed")
    pending = crm.halo_sync_pending(db)
    assert len(pending) == 1  # visible internally, never transmitted
