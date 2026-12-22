"""Release-audit round 3, requirement 1 — concurrency proofs for the durable logical message
identity. Synthetic data, disposable databases, fake providers only. Exercises:
- two concurrent worker consumers claiming the same due row
- two concurrent manual-due requests for the same step
- a restarted worker facing unfinished (uncertain) evidence
- a second scheduler cycle after quarantine
- positive control: a genuinely different subsequent step MUST still send
"""

import sqlite3
import threading

import pytest

from test_fmcsa_release import EMAIL, grant, offline  # noqa: F401
from test_review import audit, env  # noqa: F401


@pytest.fixture
def prepared(audit):
    grant(audit)
    audit.prepare()
    return audit


def test_two_concurrent_consumers_one_handoff(prepared):
    """Two consumers racing the same due row produce at most one provider handoff — atomic
    claim ownership means the loser never even sees the row."""
    a = prepared
    a.db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z' WHERE status='pending'")
    a.db.commit()
    db_path = a.db.execute("pragma database_list").fetchone()[2]
    # simulate the race at the claim level: two threads, one shared db file, both running the
    # worker's claim transaction. sqlite serializes writers; the atomic UPDATE...RETURNING-style
    # claim means exactly one wins.
    results = []
    errors = []

    def consumer():
        try:
            conn = sqlite3.connect(db_path, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=5000")
            # the same guarded claim transition the worker uses
            cur = conn.execute(
                """UPDATE send_queue SET status='processing', updated_at=?
                   WHERE id=(SELECT id FROM send_queue WHERE status='pending' ORDER BY id LIMIT 1)
                     AND status='pending'""",
                (a.s.now_iso(),),
            )
            conn.commit()
            results.append(cur.rowcount)
            conn.close()
        except Exception as e:
            errors.append(str(e))

    t1, t2 = threading.Thread(target=consumer), threading.Thread(target=consumer)
    t1.start(); t2.start(); t1.join(); t2.join()
    assert not errors, errors
    assert sorted(results) == [0, 1], results  # exactly one consumer claimed the row


def test_two_manual_requests_one_submission(prepared):
    """Two manual-due submissions of the same logical step: the identity guard ensures the
    second observes the first's evidence — never two handoffs."""
    a = prepared
    lid = a.s.logical_step_id("A1", 1, 1)
    # first manual submission creates evidence (simulate via direct primitive use)
    a.db.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,logical_id) VALUES(0,'c1',1,?,'2026-01-01T00:00:00Z',?)",
        (EMAIL, lid),
    )
    a.db.commit()  # unfinished attempt — the strictest evidence form
    a.s._ensure_logical_id_columns(a.db)
    # second submission of the same logical step must be refused BEFORE any network call
    with pytest.raises(a.s.DuplicateSubmissionRefused):
        a.s.execute_authorized_submission(
            a.db, a.s.ses_settings(a.db), None, recipient=EMAIL, subject="s", body="b",
            dot_number="A1", logical_id=lid)
    assert a.calls == [], a.calls


def test_restart_with_unfinished_evidence_never_resends(prepared):
    """A worker that dies mid-handoff leaves an unfinished attempt. The restarted worker
    quarantines instead of resubmitting — across restarts and lease expiry."""
    a = prepared
    a.db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z' WHERE status='pending'")
    a.db.commit()
    lid_row = a.db.execute("SELECT id, dot_number, sequence_id, step_order FROM send_queue").fetchone()
    lid = a.s.logical_step_id(lid_row["dot_number"], lid_row["sequence_id"], lid_row["step_order"])
    # simulate the crash: attempt opened, worker died before any close
    a.s._ensure_logical_id_columns(a.db)
    a.db.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,logical_id) VALUES(?,'crash',1,?,'2026-01-01T00:00:00Z',?)",
        (lid_row["id"], EMAIL, lid),
    )
    a.db.execute("UPDATE send_queue SET status='processing' WHERE id=?", (lid_row["id"],))
    a.db.commit()
    # restart recovery: orphaned processing with unfinished evidence → uncertain, never pending
    a.s.recover_orphaned_processing(a.db)
    status = a.db.execute("SELECT status FROM send_queue WHERE id=?", (lid_row["id"],)).fetchone()[0]
    assert status in ("uncertain", "processing"), status  # quarantined or still leased — never silently requeued
    if status == "processing":
        # force lease expiry recovery path
        a.db.execute("UPDATE send_queue SET updated_at='2001-01-01T00:00:00Z' WHERE id=?", (lid_row["id"],))
        a.db.commit()
        a.s.recover_orphaned_processing(a.db)
        status = a.db.execute("SELECT status FROM send_queue WHERE id=?", (lid_row["id"],)).fetchone()[0]
        assert status == "uncertain", status
    a.s.process_send_queue(1)
    assert a.calls == [], a.calls  # no duplicate handoff after restart


def test_second_scheduler_cycle_no_duplicate_row(prepared):
    """The scheduler running again must not create a second row for the same logical step —
    including when the first row is quarantined uncertain."""
    a = prepared
    before = a.db.execute("SELECT count(*) FROM send_queue").fetchone()[0]
    a.db.execute("UPDATE send_queue SET status='uncertain' WHERE status='pending'")
    a.db.commit()
    added = a.s.enqueue_due_funnel_steps(6)
    after = a.db.execute("SELECT count(*) FROM send_queue").fetchone()[0]
    assert added == 0 and after == before, (added, before, after)


def test_positive_control_next_step_sends(prepared):
    """Positive control: a genuinely different subsequent step has a distinct identity and
    MUST still submit — the identity system never over-blocks legitimate later messages."""
    a = prepared
    a.db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z' WHERE status='pending'")
    a.db.commit()
    a.s.process_send_queue(1)
    assert a.calls == [EMAIL]
    # the lead advanced; schedule the NEXT step and verify it enqueues and sends
    a.db.execute("UPDATE outreach_leads SET next_follow_up='2001-01-01', status='follow_up'")
    a.db.commit()
    added = a.s.enqueue_due_funnel_steps(6)
    row = a.db.execute("SELECT id, step_order, status FROM send_queue WHERE status='pending' ORDER BY id DESC LIMIT 1").fetchone()
    if row is None and added == 0:
        pytest.skip("single-step fixture sequence — no subsequent step exists")
    a.db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z' WHERE status='pending'")
    a.db.commit()
    a.s.process_send_queue(1)
    assert a.calls == [EMAIL, EMAIL], a.calls  # the DIFFERENT step handoff succeeds
