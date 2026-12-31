"""CRM hook wiring — assessment/booking/report completion record internal CRM activity,
and CRM failure can never break the customer journey."""
import sqlite3
import time

from app.fleetscore import crm


def _crm_rows(db):
    conn = sqlite3.connect(db)
    rows = conn.execute("SELECT domain, kind, detail FROM crm_activity ORDER BY ts").fetchall()
    conn.close()
    return rows


def test_record_activity_assessment_kind(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "crm.db"))
    aid = crm.record_activity("example.com", "assessment_completed", detail="score 72", source="landing")
    assert aid
    rows = _crm_rows(tmp_path / "crm.db")
    assert rows == [("example.com", "assessment_completed", "score 72")]
    conn = sqlite3.connect(tmp_path / "crm.db")
    assert conn.execute("SELECT source FROM crm_account WHERE domain='example.com'").fetchone()[0] == "landing"
    conn.close()


def test_booking_confirmed_kind_records(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "crm.db"))
    crm.record_activity("fleet.example.com", "booking_confirmed",
                        detail="2026-01-05T10:00 America/Chicago company=Acme", source="booking")
    rows = _crm_rows(tmp_path / "crm.db")
    assert rows[0][1] == "booking_confirmed"
    assert "Acme" in rows[0][2]


def test_pro_report_downloaded_kind(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "crm.db"))
    crm.record_activity("example.com", "pro_report_downloaded", source="report")
    rows = _crm_rows(tmp_path / "crm.db")
    assert rows[0][1] == "pro_report_downloaded"


def test_account_upsert_tracks_funnel_progression(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "crm.db"))
    crm.record_activity("example.com", "assessment_completed", now=1000.0)
    crm.record_activity("example.com", "pro_report_downloaded", now=2000.0)
    crm.record_activity("example.com", "booking_confirmed", now=3000.0)
    conn = sqlite3.connect(tmp_path / "crm.db")
    acct = conn.execute("SELECT first_seen, last_activity FROM crm_account WHERE domain='example.com'").fetchone()
    kinds = [r[0] for r in conn.execute("SELECT kind FROM crm_activity WHERE domain='example.com' ORDER BY ts")]
    conn.close()
    assert acct == (1000.0, 3000.0)
    assert kinds == ["assessment_completed", "pro_report_downloaded", "booking_confirmed"]


def test_check_endpoint_crm_failure_never_breaks(monkeypatch):
    """If the CRM write raises, scoring must still return the report."""
    import app.fleetscore.routes as routes
    src = open(routes.__file__).read()
    # structural pin: the hook is wrapped in try/except directly around the import+call
    assert "record_activity(domain, \"assessment_completed\"" in src
    idx = src.index("record_activity(domain, \"assessment_completed\"")
    context = src[max(0, idx - 200):idx + 400]
    assert "try:" in context and "except Exception" in context


def test_booking_hook_wrapped_and_after_confirmation():
    import app.fleetscore.booking as booking
    src = open(booking.__file__).read()
    idx = src.index('record_activity(email_domain, "booking_confirmed"')
    # hook must come AFTER the confirmed status update commit, never before
    assert src.index("status='confirmed'") < idx
    context = src[max(0, idx - 200):idx + 300]
    assert "try:" in context and "except Exception" in context


def test_report_hook_wrapped():
    import app.fleetscore.routes as routes
    src = open(routes.__file__).read()
    idx = src.index('record_activity(snap["domain"], "pro_report_downloaded"')
    context = src[max(0, idx - 200):idx + 300]
    assert "try:" in context and "except Exception" in context
