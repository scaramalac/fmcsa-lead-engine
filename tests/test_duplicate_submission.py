"""P0 (independent audit, commit d32f2db): provider acceptance + local persistence failure
must NEVER produce a duplicate provider submission. End-to-end coverage lives in
test_fmcsa_release.py::test_accepted_before_local_failure_never_submits_twice (proper fixture,
exact injection). This file keeps the unit-level evidence-guard coverage."""
import pytest
from test_lifecycle_e2e import env  # noqa: F401


@pytest.fixture()
def ds(env):
    s = env["ses"]
    db = s.connect()
    s._ensure_schema(db)
    db.execute(
        "INSERT INTO send_queue(id,dot_number,recipient,subject,body,status,attempts,scheduled_at,created_at,updated_at) VALUES(99,'D1','c@x.com','s','b','pending',0,'','2026-01-01','2026-01-01')"
    )
    db.commit()
    yield {"s": s, "db": db}
    db.close()


def test_accepted_attempt_blocks_new_submission(ds):
    """If ANY accepted attempt exists for the queue row, a new provider handoff is forbidden —
    regardless of how the queue row later came back to pending."""
    conn, s = ds["db"], ds["s"]
    conn.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,finished_at,outcome,provider_message_id) VALUES(99,'c1',1,'c@x.com','2026-01-01','2026-01-01','accepted','pid-1')"
    )
    conn.commit()
    assert s.submission_already_evidenced(conn, 99) is True


def test_unfinished_attempt_also_blocks(ds):
    """An attempt opened but never closed (crash mid-handoff) is equally damning evidence."""
    conn, s = ds["db"], ds["s"]
    conn.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at) VALUES(99,'c2',1,'c@x.com','2026-01-01')"
    )
    conn.commit()
    assert s.submission_already_evidenced(conn, 99) is True


def test_no_evidence_allows_submission(ds):
    conn, s = ds["db"], ds["s"]
    assert s.submission_already_evidenced(conn, 99) is False


def test_closed_pre_submission_error_allows_retry(ds):
    """A pre-submission failure (provider never involved) is NOT evidence — retry is safe."""
    conn, s = ds["db"], ds["s"]
    conn.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,finished_at,outcome,error) VALUES(99,'c3',1,'c@x.com','2026-01-01','2026-01-01','pre_submission_error','dns failure')"
    )
    conn.commit()
    assert s.submission_already_evidenced(conn, 99) is False
