"""Round-26 proof lane (oc17): broadcast queueing machinery edges.

Surfaces: logical_broadcast_id dedupe across re-queued identical broadcasts,
different templates pass as legitimate later messages, broadcast rows carry no
sequence attribution and never collide with funnel rows.

Real behavior pinned to current implementation (synthetic fixtures only).
"""
from __future__ import annotations

import pytest

from test_review import audit, env  # noqa: F401 - shared fixtures


class _Req:
    headers = {}
    cookies = {}
    client = type("C", (), {"host": "127.0.0.1"})()


def _broadcast(a, payload):
    from app.outreach import create_broadcast

    return create_broadcast(_Req(), payload)


def _seed_template(a, name="t1", subject="Hi {{company_name}}", body="Hello {{company_name}}"):
    conn = a.db
    ts = a.s.now_iso()
    conn.execute(
        "INSERT INTO templates(name,channel,subject,body,active,created_at,updated_at) VALUES(?,'email',?,?,1,?,?)",
        (name, subject, body, ts, ts),
    )
    conn.commit()
    return int(
        conn.execute("SELECT id FROM templates WHERE name=? ORDER BY id DESC LIMIT 1", (name,)).fetchone()[0]
    )


def _seed_lead(a, dot, *, email, legal="Acme Trucking", officer="Pat", state="IL", status="queued"):
    ts = a.s.now_iso()
    a.reg.execute(
        "INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,company_officer,phy_state,power_units,fit_category,has_email,authority_status) "
        "VALUES(?,?,?,?,?,1,'high_confidence',1,'active')",
        (dot, legal, email, officer, state),
    )
    a.reg.commit()
    a.db.execute(
        "INSERT OR REPLACE INTO outreach_leads(dot_number,status,current_step,created_at,updated_at) VALUES(?, ?, 0, ?, ?)",
        (dot, status, ts, ts),
    )
    a.db.commit()


def _queue_rows(a, where="1=1", args=()):
    return [dict(r) for r in a.db.execute(f"SELECT * FROM send_queue WHERE {where} ORDER BY id", args).fetchall()]


def test_requeued_identical_broadcast_dedupes_pending_processing_uncertain(audit):
    """Same dot+template re-queued: atomic identity guard blocks when an existing row is
    pending/processing/uncertain. Second run reports skipped, no duplicate row created."""
    a = audit
    tid = _seed_template(a, name="same", subject="Subj {{company_name}}", body="Body {{company_name}}")
    _seed_lead(a, "D1", email="d1@example.com", legal="D1 Co", status="queued")

    r1 = _broadcast(a, {"template_id": tid, "audience": "queued"})
    assert r1["ok"] is True and r1["queued"] == 1 and r1["skipped"] == 0

    rows = _queue_rows(a, "dot_number='D1' AND template_id=?", (tid,))
    assert len(rows) == 1
    qid = rows[0]["id"]
    lid = rows[0]["logical_id"]
    assert lid and lid.startswith("lb_")

    # re-queue identical broadcast while row is pending -> deduped
    r2 = _broadcast(a, {"template_id": tid, "audience": "queued"})
    assert r2["ok"] is True and r2["queued"] == 0 and r2["skipped"] == 1
    assert len(_queue_rows(a, "dot_number='D1' AND template_id=?", (tid,))) == 1

    # processing also blocks
    a.db.execute("UPDATE send_queue SET status='processing', updated_at=? WHERE id=?", (a.s.now_iso(), qid))
    a.db.commit()
    r3 = _broadcast(a, {"template_id": tid, "audience": "queued"})
    assert r3["queued"] == 0 and r3["skipped"] == 1
    assert len(_queue_rows(a, "dot_number='D1' AND template_id=?", (tid,))) == 1

    # uncertain also blocks
    a.db.execute("UPDATE send_queue SET status='uncertain', updated_at=? WHERE id=?", (a.s.now_iso(), qid))
    a.db.commit()
    r4 = _broadcast(a, {"template_id": tid, "audience": "queued"})
    assert r4["queued"] == 0 and r4["skipped"] == 1
    rows_after = _queue_rows(a, "dot_number='D1' AND template_id=?", (tid,))
    assert len(rows_after) == 1
    assert rows_after[0]["logical_id"] == lid


def test_different_template_same_recipient_is_legitimate_later_message(audit):
    """Different template => different logical_broadcast_id, so both queue (no false dedupe)."""
    a = audit
    tid_a = _seed_template(a, name="tmpl_a", subject="A {{company_name}}", body="A {{company_name}}")
    tid_b = _seed_template(a, name="tmpl_b", subject="B {{company_name}}", body="B {{company_name}}")
    _seed_lead(a, "D2", email="d2@example.com", legal="D2 Co", status="queued")

    r1 = _broadcast(a, {"template_id": tid_a, "audience": "queued"})
    r2 = _broadcast(a, {"template_id": tid_b, "audience": "queued"})
    assert r1["queued"] == 1 and r1["skipped"] == 0
    assert r2["queued"] == 1 and r2["skipped"] == 0

    rows = _queue_rows(a, "dot_number='D2'")
    assert len(rows) == 2
    by_tid = {r["template_id"]: r for r in rows}
    assert set(by_tid.keys()) == {tid_a, tid_b}
    assert by_tid[tid_a]["logical_id"] != by_tid[tid_b]["logical_id"]
    # both are broadcast-shaped
    assert all(r["sequence_id"] is None for r in rows)
    assert all(r["step_order"] == 98 for r in rows)
    assert all((r["logical_id"] or "").startswith("lb_") for r in rows)

    # re-queue template A again: only A is deduped, B unaffected
    r3 = _broadcast(a, {"template_id": tid_a, "audience": "queued"})
    assert r3["queued"] == 0 and r3["skipped"] == 1
    assert len(_queue_rows(a, "dot_number='D2'")) == 2


def test_broadcast_rows_carry_no_sequence_attribution_even_with_campaign(audit):
    """Broadcast rows are sequence-less (sequence_id NULL, step_order 98) and use lb_ logical id.
    Campaign attribution, when explicitly provided, does not create sequence attribution."""
    a = audit
    tid = _seed_template(a, name="camp", subject="Hi {{company_name}}", body="Hi {{company_name}}")
    _seed_lead(a, "D3", email="d3@example.com", legal="D3 Co", status="queued")

    # create an active campaign to opt into attribution
    ts = a.s.now_iso()
    a.db.execute(
        "INSERT INTO campaigns(id,name,active,created_at,updated_at) VALUES(700,'BCamp',1,?,?)",
        (ts, ts),
    )
    a.db.commit()

    res = _broadcast(a, {"template_id": tid, "audience": "queued", "campaign_id": 700})
    assert res["queued"] == 1

    rows = _queue_rows(a, "dot_number='D3'")
    assert len(rows) == 1
    q = rows[0]
    assert q["sequence_id"] is None
    assert q["step_order"] == 98
    assert q["campaign_id"] == 700
    assert (q["logical_id"] or "").startswith("lb_")
    # logical id is pure function of dot+template (no campaign component) => stable
    from app.ses import logical_broadcast_id

    assert q["logical_id"] == logical_broadcast_id("D3", tid)

    # same dot+template but different campaign request still dedupes on the same lb_ identity
    a.db.execute("INSERT INTO campaigns(id,name,active,created_at,updated_at) VALUES(701,'BCamp2',1,?,?)", (ts, ts))
    a.db.commit()
    res2 = _broadcast(a, {"template_id": tid, "audience": "queued", "campaign_id": 701})
    assert res2["queued"] == 0 and res2["skipped"] == 1
    rows2 = _queue_rows(a, "dot_number='D3'")
    assert len(rows2) == 1
    assert rows2[0]["campaign_id"] == 700  # original row unchanged


def test_broadcast_never_collides_with_funnel_rows_same_dot(audit):
    """Broadcast lb_ identity is distinct from funnel logical ids; an existing funnel queue row
    for the same dot (and even same template id) does not block a broadcast, and a broadcast
    does not block a funnel-shaped row with a different logical id."""
    a = audit
    tid = _seed_template(a, name="funnelmix", subject="Hi {{company_name}}", body="Hi {{company_name}}")
    _seed_lead(a, "D4", email="d4@example.com", legal="D4 Co", status="follow_up")

    ts = a.s.now_iso()
    from app.ses import _ensure_logical_id_columns
    _ensure_logical_id_columns(a.db)
    # Simulate an existing funnel queue row (sequence-driven) for same dot+template.
    a.db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,scheduled_at,status,created_at,updated_at,logical_id,campaign_id)
           VALUES(?,?,?,?,?,?,?,?,?,?,?, ?, ?)""",
        ("D4", tid, 55, 2, "d4@example.com", "funnel subj", "funnel body", ts, "pending", ts, ts, "li_funnel_D4_seq55_step2", None),
    )
    a.db.commit()

    # broadcast must still queue (different logical identity namespace/payload)
    res = _broadcast(a, {"template_id": tid, "audience": "follow_up"})
    assert res["queued"] == 1 and res["skipped"] == 0

    rows = _queue_rows(a, "dot_number='D4'")
    assert len(rows) == 2
    broadcast_rows = [r for r in rows if r["step_order"] == 98]
    funnel_rows = [r for r in rows if r["step_order"] == 2]
    assert len(broadcast_rows) == 1
    assert len(funnel_rows) == 1
    assert broadcast_rows[0]["sequence_id"] is None
    assert broadcast_rows[0]["logical_id"].startswith("lb_")
    assert funnel_rows[0]["sequence_id"] == 55
    assert funnel_rows[0]["logical_id"] == "li_funnel_D4_seq55_step2"
    assert broadcast_rows[0]["logical_id"] != funnel_rows[0]["logical_id"]

    # Adding another funnel-style row with a different logical id is unaffected by broadcast presence.
    a.db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,scheduled_at,status,created_at,updated_at,logical_id,campaign_id)
           VALUES(?,?,?,?,?,?,?,?,?,?,?, ?, ?)""",
        ("D4", tid, 55, 3, "d4@example.com", "funnel2", "funnel2 body", ts, "pending", ts, ts, "li_funnel_D4_seq55_step3", None),
    )
    a.db.commit()
    rows2 = _queue_rows(a, "dot_number='D4'")
    assert len(rows2) == 3
    assert len([r for r in rows2 if (r["logical_id"] or "").startswith("lb_")]) == 1


def test_logical_broadcast_id_is_deterministic_and_scoped_to_dot_and_template(audit):
    """Identity is deterministic and scoped to (dot, template) only - no sequence/campaign leakage."""
    a = audit
    from app.ses import logical_broadcast_id

    tid_a = _seed_template(a, name="ida", subject="s", body="b")
    tid_b = _seed_template(a, name="idb", subject="s", body="b")

    id1 = logical_broadcast_id("DOTX", tid_a)
    id2 = logical_broadcast_id("DOTX", tid_a)
    id_other_dot = logical_broadcast_id("DOTY", tid_a)
    id_other_tpl = logical_broadcast_id("DOTX", tid_b)

    assert id1 == id2
    assert id1.startswith("lb_")
    assert id1 != id_other_dot
    assert id1 != id_other_tpl
    assert id_other_dot != id_other_tpl

    # same dot+template but different audience path yields same identity and therefore dedupes
    _seed_lead(a, "DOTX", email="dotx@example.com", legal="X Co", status="queued")
    r1 = _broadcast(a, {"template_id": tid_a, "audience": "queued"})
    assert r1["queued"] == 1
    # force status to non-deduping terminal state? cancelled is not in the dedupe statuses, so
    # a cancelled row would allow re-queue (identity guard only blocks pending/processing/uncertain
    # and accepted/unfinished attempts). Pin that actual behavior.
    row = _queue_rows(a, "dot_number='DOTX' AND template_id=?", (tid_a,))[0]
    a.db.execute("UPDATE send_queue SET status='cancelled', updated_at=? WHERE id=?", (a.s.now_iso(), row["id"]))
    a.db.commit()
    r2 = _broadcast(a, {"template_id": tid_a, "audience": "queued"})
    assert r2["queued"] == 1  # cancelled prior row does NOT block (only pending/processing/uncertain do)
    rows = _queue_rows(a, "dot_number='DOTX' AND template_id=?", (tid_a,))
    assert len(rows) == 2
    assert rows[0]["logical_id"] == rows[1]["logical_id"] == id1
    assert {r["status"] for r in rows} == {"cancelled", "pending"}

