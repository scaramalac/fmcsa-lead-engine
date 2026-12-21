"""Spec phase 12: campaign stop conditions + version history."""
import json
import sqlite3

from app import ses


def _mkdb(tmp_path=None, monkeypatch=None):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, campaign_id INTEGER, status TEXT)")
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    conn.commit()
    return conn


def test_end_date_stop_condition_deactivates(tmp_path, monkeypatch):
    conn = _mkdb(tmp_path, monkeypatch)
    ses.ensure_campaigns_schema(conn)
    conn.execute(
        "INSERT INTO campaigns(name,objective,statuses_include,active,version,created_at,updated_at,stop_conditions) VALUES(?,?,?,1,1,?,?,?)",
        ("c1", "", "active", "2026-01-01", "2026-01-01", json.dumps({"end_date": "2026-12-20"})))
    conn.commit()
    deactivated = ses.evaluate_campaign_stop_conditions(conn, now_ts="2026-12-21T10:00:00")
    row = conn.execute("SELECT active FROM campaigns WHERE name='c1'").fetchone()
    assert deactivated and row["active"] == 0
    # version snapshot recorded the pre-stop state
    snap = conn.execute("SELECT snapshot, change_reason FROM campaign_versions").fetchone()
    assert snap is not None and "end_date" in snap["change_reason"]
    assert json.loads(snap["snapshot"])["active"] == 1
    conn.close()


def test_enrollment_cap_stop_condition(tmp_path, monkeypatch):
    conn = _mkdb(tmp_path, monkeypatch)
    ses.ensure_campaigns_schema(conn)
    conn.execute(
        "INSERT INTO campaigns(name,objective,statuses_include,active,version,created_at,updated_at,stop_conditions) VALUES(?,?,?,1,1,?,?,?)",
        ("c2", "", "", "2026-01-01", "2026-01-01", json.dumps({"enrollment_cap": 2})))
    conn.execute("INSERT INTO outreach_leads(dot_number,campaign_id) VALUES('1',1),('2',1)")
    conn.commit()
    deactivated = ses.evaluate_campaign_stop_conditions(conn, now_ts="2026-12-21T10:00:00")
    assert deactivated == [1]
    conn.close()


def test_no_conditions_no_deactivation_and_never_reactivates(tmp_path, monkeypatch):
    conn = _mkdb(tmp_path, monkeypatch)
    ses.ensure_campaigns_schema(conn)
    conn.execute(
        "INSERT INTO campaigns(name,objective,statuses_include,active,version,created_at,updated_at,stop_conditions) VALUES(?,?,?,1,1,?,?,?)",
        ("c3", "", "", "2026-01-01", "2026-01-01", ""))
    conn.execute(
        "INSERT INTO campaigns(name,objective,statuses_include,active,version,created_at,updated_at,stop_conditions) VALUES(?,?,?,0,1,?,?,?)",
        ("c4", "", "", "2026-01-01", "2026-01-01", json.dumps({"end_date": "2020-01-01"})))
    conn.commit()
    deactivated = ses.evaluate_campaign_stop_conditions(conn, now_ts="2026-12-21T10:00:00")
    assert deactivated == []
    assert conn.execute("SELECT active FROM campaigns WHERE name='c3'").fetchone()["active"] == 1
    # inactive campaigns are never auto-reactivated even if conditions no longer match
    assert conn.execute("SELECT active FROM campaigns WHERE name='c4'").fetchone()["active"] == 0
    conn.close()
