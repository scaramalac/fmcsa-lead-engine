"""Broadcast logical identity: atomic dedupe of identical re-queues; different templates stay legitimate."""
import json
import sqlite3
from test_review import audit, env  # noqa: F401 — shared fixtures


def _setup(a):
    conn = a.db
    ts = a.s.now_iso()
    conn.execute("INSERT INTO templates(name,channel,subject,body,active,created_at,updated_at) VALUES('t1','email','s','b',1,?,?)", (ts, ts))
    conn.execute("INSERT INTO templates(name,channel,subject,body,active,created_at,updated_at) VALUES('t2','email','s','b',1,?,?)", (ts, ts))
    conn.commit()
    t1 = conn.execute("SELECT id FROM templates WHERE name='t1'").fetchone()[0]
    t2 = conn.execute("SELECT id FROM templates WHERE name='t2'").fetchone()[0]
    a.reg.execute(
        "INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) VALUES('B1','bc','bc@example.com',1,'high_confidence',1,'active')")
    a.reg.commit()
    ts2 = a.s.now_iso()
    conn.execute("INSERT INTO outreach_leads(dot_number,status,current_step,created_at,updated_at) VALUES('B1','queued',0,?,?)", (ts2, ts2))
    conn.execute("DELETE FROM send_queue")
    conn.commit()
    return conn, t1, t2


def _broadcast(a, template_id):
    from app.outreach import create_broadcast
    class Req:
        headers = {}
        cookies = {}
    return create_broadcast(Req(), {"template_id": template_id, "audience": "queued"})


def test_identical_rebroadcast_dedupes_atomically(audit):
    a = audit
    conn, t1, t2 = _setup(a)
    _broadcast(a, t1)
    n1 = conn.execute("SELECT count(*) FROM send_queue WHERE step_order=98").fetchone()[0]
    lid = conn.execute("SELECT logical_id FROM send_queue WHERE step_order=98").fetchone()[0]
    assert n1 == 1 and lid.startswith("lb_"), (n1, lid)
    # identical rebroadcast — no second row
    _broadcast(a, t1)
    n2 = conn.execute("SELECT count(*) FROM send_queue WHERE step_order=98").fetchone()[0]
    assert n2 == 1, n2
    print(f"identical rebroadcast deduped atomically: {n2} row")


def test_different_template_stays_legitimate(audit):
    a = audit
    conn, t1, t2 = _setup(a)
    _broadcast(a, t1)
    _broadcast(a, t2)
    n = conn.execute("SELECT count(*) FROM send_queue WHERE step_order=98").fetchone()[0]
    assert n == 2, n
    print(f"different template passes as legitimate: {n} rows")
