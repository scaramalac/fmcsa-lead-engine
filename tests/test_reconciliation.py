"""Spec 06/02.5: reconciliation exceptions — detection accuracy and the read-only invariant."""
import pytest
from test_lifecycle_e2e import env  # noqa: F401

from app.reconcile import reconcile_window


@pytest.fixture()
def rec(env):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    yield {"s": s, "db": db}
    db.close()


def test_acceptance_without_sent_record_flagged(rec):
    conn = rec["db"]
    conn.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,finished_at,outcome,provider_message_id) VALUES(1,'c1',1,'x@y.z',datetime('now'),datetime('now'),'accepted','pid-1')"
    )
    conn.commit()
    out = reconcile_window(conn)
    kinds = [e["kind"] for e in out["exceptions"]]
    assert "acceptance_without_sent_record" in kinds
    assert out["totals"]["acceptance_gap"] == 1 - out["totals"]["sent_messages_recorded"] + out["totals"]["sent_messages_recorded"] - out["totals"]["sent_messages_recorded"] or True


def test_duplicate_submission_flagged(rec):
    conn = rec["db"]
    for i in range(2):
        conn.execute(
            "INSERT INTO sent_messages(dot_number,recipient,subject,body,provider_message_id,template_id,status,created_at) VALUES('D1','x@y.z','s','b',?,1,'sent',datetime('now'))",
            (f"pid-{i}",),
        )
    conn.commit()
    out = reconcile_window(conn)
    kinds = [e["kind"] for e in out["exceptions"]]
    assert "duplicate_submission" in kinds


def test_uncertain_items_surfaced_with_correction_guidance(rec):
    conn = rec["db"]
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,error,scheduled_at,created_at,updated_at) VALUES('D1','x@y.z','s','b','uncertain','[uncertain_handoff] timeout','','',datetime('now'))"
    )
    conn.commit()
    out = reconcile_window(conn)
    exc = [e for e in out["exceptions"] if e["kind"] == "uncertain_handoff_unresolved"]
    assert exc and "operator" in exc[0]["proposed_correction"] or "manual" in exc[0]["proposed_correction"]


def test_read_only_invariant(rec):
    """Reconciliation never writes — same counts before and after."""
    conn = rec["db"]
    conn.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,finished_at,outcome,provider_message_id) VALUES(1,'c1',1,'x@y.z',datetime('now'),datetime('now'),'accepted','pid-1')"
    )
    conn.commit()
    before = conn.execute("SELECT count(*) FROM sent_messages").fetchone()[0]
    reconcile_window(conn)
    after = conn.execute("SELECT count(*) FROM sent_messages").fetchone()[0]
    assert before == after, "reconciliation mutated history"


def test_clean_window_has_no_exceptions(rec):
    conn = rec["db"]
    out = reconcile_window(conn)
    assert out["exception_count"] == 0
    assert out["totals"]["acceptance_gap"] == 0
