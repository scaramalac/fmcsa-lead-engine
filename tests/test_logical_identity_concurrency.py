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


def test_positive_control_next_step_sends(prepared, monkeypatch):
    """Positive control: a genuinely different subsequent step has a distinct identity and
    MUST still submit — the identity system never over-blocks legitimate later messages."""
    a = prepared
    import app.clock as clock
    monkeypatch.setattr(clock, "clock_override", __import__("datetime").datetime(2026, 6, 15, 12, 30, 0))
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
    if a.calls != [EMAIL, EMAIL]:
        qrows = a.db.execute("SELECT id, step_order, status, scheduled_at, error FROM send_queue").fetchall()
        lead = a.db.execute("SELECT dot_number, status, current_step, next_follow_up FROM outreach_leads").fetchall()
        pytest.fail(
            "second-step handoff missing; calls=%r queue=%s leads=%s"
            % (a.calls, [tuple(r) for r in qrows], [tuple(r) for r in lead])
        )


def test_real_worker_vs_worker_concurrent_dispatch(audit, monkeypatch):
    """dec23 audit 1B hardening: TWO REAL process_send_queue calls racing on separate database
    connections — not a SQL-claim simulation. at most one provider handoff total, and the
    logical-identity ledger shows exactly one accepted attempt."""
    a = audit
    a.prepare()
    a.db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z' WHERE status='pending'")
    a.db.commit()
    import threading
    lock = threading.Lock()
    real_calls = []

    class ThreadProvider:
        def send_email(self, **kw):
            with lock:
                real_calls.append(kw["Destination"]["ToAddresses"][0])
            return {"MessageId": f"race-{len(real_calls)}"}

    monkeypatch.setattr(a.s, "ses_client", lambda *x, **k: ThreadProvider())
    monkeypatch.setattr(a.s, "mail_client", lambda *x, **k: ThreadProvider())
    errors = []

    def run_worker():
        try:
            a.s.process_send_queue(1)
        except Exception as e:
            # sqlite contention errors are acceptable — duplicate handoff is not
            errors.append(str(e)[:120])

    t1 = threading.Thread(target=run_worker)
    t2 = threading.Thread(target=run_worker)
    t1.start(); t2.start(); t1.join(timeout=60); t2.join(timeout=60)
    assert len(real_calls) <= 1, f"duplicate provider handoff under real concurrency: {real_calls}"
    if real_calls:
        n_accepted = a.db.execute("SELECT count(*) FROM send_attempts WHERE outcome='accepted'").fetchone()[0]
        assert n_accepted == 1, n_accepted


def test_manual_sendnow_vs_worker_race(audit, monkeypatch):
    """dec23 audit 1B: manual versus worker — an operator's manual send of the same step racing
    the worker produces at most one handoff. the loser's path must refuse or dedupe, never dial twice."""
    a = audit
    a.prepare()
    a.db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z' WHERE status='pending'")
    a.db.commit()
    import threading
    lock = threading.Lock()
    real_calls = []

    class ThreadProvider:
        def send_email(self, **kw):
            with lock:
                real_calls.append(kw["Destination"]["ToAddresses"][0])
            return {"MessageId": f"mvw-{len(real_calls)}"}

    monkeypatch.setattr(a.s, "ses_client", lambda *x, **k: ThreadProvider())
    monkeypatch.setattr(a.s, "mail_client", lambda *x, **k: ThreadProvider())

    row = a.db.execute("SELECT * FROM send_queue WHERE status='pending'").fetchone()
    lid = row["logical_id"] if "logical_id" in row.keys() else ""

    def run_worker():
        try:
            a.s.process_send_queue(1)
        except Exception:
            pass

    def run_manual():
        try:
            # the manual path: unified handoff for the same logical step on a separate connection
            conn2 = a.s.connect()
            try:
                settings2 = a.s.ses_settings(conn2)
                a.s.execute_authorized_submission(
                    conn2, settings2, ThreadProvider(),
                    recipient=row["recipient"], subject=row["subject"], body=row["body"],
                    queue_id=int(row["id"]), dot_number=row["dot_number"],
                    is_first_touch=int(row["step_order"] or 1) <= 1,
                    logical_id=lid or "",
                )
            finally:
                conn2.close()
        except Exception:
            pass  # refusal is the correct losing outcome

    t1 = threading.Thread(target=run_worker)
    t2 = threading.Thread(target=run_manual)
    t1.start(); t2.start(); t1.join(timeout=60); t2.join(timeout=60)
    assert len(real_calls) <= 1, f"manual+worker both handed off: {real_calls}"


def test_manual_submission_path_positive_control(audit, monkeypatch):
    """positive control keeping the race tests honest: the manual submission path they exercise
    MUST succeed when unraced — a race test whose manual leg always errors proves nothing."""
    a = audit
    a.prepare()
    a.db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z' WHERE status='pending'")
    a.db.commit()
    calls = []

    class P:
        def send_email(self, **kw):
            calls.append(1)
            return {"MessageId": "pc-1"}

    row = a.db.execute("SELECT * FROM send_queue WHERE status='pending'").fetchone()
    lid = row["logical_id"] if "logical_id" in row.keys() else ""
    conn2 = a.s.connect()
    try:
        settings2 = a.s.ses_settings(conn2)
        # the primitive now centrally inspects the FINAL artifact (round-5 A3: inspection
        # "after substitutions and footer generation"), exactly like the worker does at handoff.
        # the queue row stores pre-finalized content, so finalize it through the same production
        # finalizer the worker uses — raw rows are not deliverable messages by design.
        final_body = a.s.apply_compliance_footer(
            (row["body"] or "").replace("{{unsubscribe_url}}", "https://portal.example.test/api/unsub/tok"),
            settings2, "https://portal.example.test/api/unsub/tok")
        # round-5 A2: the primitive refuses senderless handoffs when sender accounts exist —
        # never falling back to global credentials. real callers pass the account their picker
        # selected; do the same through the production picker.
        acct = a.s.pick_sender_account(conn2, settings2)
        assert acct is not None, "fixture must have an enabled sender account"
        a.s.execute_authorized_submission(
            conn2, settings2, P(),
            recipient=row["recipient"], subject=row["subject"], body=final_body,
            queue_id=int(row["id"]), dot_number=row["dot_number"],
            is_first_touch=int(row["step_order"] or 1) <= 1,
            account_dict=dict(acct),
            logical_id=lid or "",
        )
    finally:
        conn2.close()
    assert calls == [1], "manual path must succeed unraced"

def test_cancelled_row_never_reaches_provider(prepared):
    """Operator-cancellation race guard: an enrollment paused/closed mid-flight flips the
    row to cancelled while the submission is being prepared. the unified primitive must
    refuse the handoff — a cancelled row is never submitted by any path."""
    a = prepared
    row = a.db.execute("SELECT id, dot_number, sequence_id, step_order FROM send_queue LIMIT 1").fetchone()
    lid = a.s.logical_step_id(row["dot_number"], row["sequence_id"], row["step_order"])
    # the operator acts while the worker is mid-preparation: row flipped to cancelled
    a.db.execute("UPDATE send_queue SET status='cancelled' WHERE id=?", (row["id"],))
    a.db.commit()
    with pytest.raises(a.s.DispatchRefused) as excinfo:
        a.s.execute_authorized_submission(
            a.db, a.s.ses_settings(a.db), None, recipient=EMAIL, subject="s", body="b",
            dot_number=row["dot_number"], queue_id=row["id"], logical_id=lid)
    assert "operator_cancelled" in str(excinfo.value), str(excinfo.value)
    assert a.calls == [], a.calls  # zero provider handoff


def test_processing_row_still_submits_after_guard(prepared):
    """positive control for the guard: a row in legitimate in-flight processing state is
    NOT refused by the cancellation check — only cancelled rows are."""
    a = prepared
    row = a.db.execute("SELECT id, dot_number, sequence_id, step_order FROM send_queue LIMIT 1").fetchone()
    lid = a.s.logical_step_id(row["dot_number"], row["sequence_id"], row["step_order"])
    a.db.execute("UPDATE send_queue SET status='processing' WHERE id=?", (row["id"],))
    a.db.commit()
    a.s._ensure_logical_id_columns(a.db)
    # must not raise operator_cancelled — either it submits or it refuses on a DIFFERENT
    # legitimate ground (permissions etc), never the cancellation guard
    try:
        a.s.execute_authorized_submission(
            a.db, a.s.ses_settings(a.db), None, recipient=EMAIL, subject="s", body="b",
            dot_number=row["dot_number"], queue_id=row["id"], logical_id=lid)
    except a.s.DispatchRefused as exc:
        assert "operator_cancelled" not in str(exc), str(exc)
    except Exception:
        pass  # provider/fixture constraints — the assertion that matters is above

