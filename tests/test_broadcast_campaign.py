"""Broadcast campaign attribution — approved item 4b (Dec 29): the picker passes campaign_id,
the API validates it references an ACTIVE campaign, queue rows carry it, and absent means
honest unattributed (NULL) — never silent corruption of analytics."""
import pytest
from fastapi import HTTPException
from test_review import audit, env  # noqa: F401 — shared fixtures


def _setup(a):
    conn = a.db
    ts = a.s.now_iso()
    conn.execute("INSERT INTO templates(name,channel,subject,body,active,created_at,updated_at) VALUES('t1','email','s','b',1,?,?)", (ts, ts))
    conn.execute("INSERT INTO campaigns(name, sequence_id, active) VALUES('Live Camp', NULL, 1)")
    conn.execute("INSERT INTO campaigns(name, sequence_id, active) VALUES('Dormant Camp', NULL, 0)")
    conn.commit()
    tid = conn.execute("SELECT id FROM templates WHERE name='t1'").fetchone()[0]
    live = conn.execute("SELECT id FROM campaigns WHERE name='Live Camp'").fetchone()[0]
    dormant = conn.execute("SELECT id FROM campaigns WHERE name='Dormant Camp'").fetchone()[0]
    a.reg.execute(
        "INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) VALUES('BC1','bc','bc@example.com',1,'high_confidence',1,'active')")
    a.reg.commit()
    conn.execute("INSERT INTO outreach_leads(dot_number,status,current_step,created_at,updated_at) VALUES('BC1','queued',0,?,?)", (ts, ts))
    conn.execute("DELETE FROM send_queue")
    conn.commit()
    return conn, tid, live, dormant


def _broadcast(template_id, campaign_id=None):
    from app.outreach import create_broadcast
    class Req:
        headers = {}
        cookies = {}
    payload = {"template_id": template_id, "audience": "queued"}
    if campaign_id is not None:
        payload["campaign_id"] = campaign_id
    return create_broadcast(Req(), payload)


def test_broadcast_with_active_campaign_attributes_queue_rows(audit):
    conn, tid, live, _ = _setup(audit)
    out = _broadcast(tid, campaign_id=live)
    assert out["queued"] == 1
    row = conn.execute("SELECT campaign_id FROM send_queue WHERE step_order=98").fetchone()
    assert row[0] == live


def test_broadcast_without_campaign_stays_honestly_unattributed(audit):
    conn, tid, live, _ = _setup(audit)
    out = _broadcast(tid)
    assert out["queued"] == 1
    row = conn.execute("SELECT campaign_id FROM send_queue WHERE step_order=98").fetchone()
    assert row[0] is None


def test_inactive_campaign_rejected_and_nothing_queued(audit):
    conn, tid, _, dormant = _setup(audit)
    with pytest.raises(HTTPException) as exc:
        _broadcast(tid, campaign_id=dormant)
    assert exc.value.status_code == 422
    n = conn.execute("SELECT count(*) FROM send_queue WHERE step_order=98").fetchone()[0]
    assert n == 0


def test_nonexistent_campaign_rejected(audit):
    conn, tid, _, _ = _setup(audit)
    with pytest.raises(HTTPException) as exc:
        _broadcast(tid, campaign_id=99999)
    assert exc.value.status_code == 422
    n = conn.execute("SELECT count(*) FROM send_queue WHERE step_order=98").fetchone()[0]
    assert n == 0


def test_broadcasts_row_records_campaign(audit):
    conn, tid, live, _ = _setup(audit)
    _broadcast(tid, campaign_id=live)
    row = conn.execute("SELECT campaign_id FROM broadcasts ORDER BY id DESC LIMIT 1").fetchone()
    assert row[0] == live
