"""Additional release checks for scaramalac/fmcsa-lead-engine PR 1 at 59e15ad and 996164d.

Copy to tests/ beside test_fmcsa_release.py and test_review.py. In a disposable
checkout with the project test dependencies, run from the repository root:

TZ=UTC AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_fmcsa_delivery_paths.py

The tests use synthetic data, temporary databases and fake providers. No live
requests. Preserve each behavioral assertion when adapting the fixtures to
future schemas. A failed assertion describes a release gap at the audited SHA.
"""

import sqlite3

import pytest

from test_fmcsa_release import EMAIL, grant, offline  # noqa: F401
from test_review import audit, env  # noqa: F401


@pytest.fixture
def prepared(audit):
    # Grant before enrollment so strict intake checks also have a positive case.
    grant(audit)
    audit.prepare()
    return audit


def due_now(a):
    # Make existing timers due. Never change the state or add queue records.
    a.db.execute("UPDATE send_queue SET scheduled_at='2001-01-01T00:00:00Z' WHERE status='pending'")
    a.db.commit()


def evidence(a):
    return {
        "calls": a.calls,
        "queue": [tuple(r) for r in a.db.execute(
            "SELECT id, status, step_order, error FROM send_queue ORDER BY id"
        )],
        "attempts": [tuple(r) for r in a.db.execute(
            "SELECT queue_id, outcome, provider_message_id FROM send_attempts ORDER BY id"
        )],
    }


def manual_due(a):
    return a.s.run_due_sending({"limit": 1, "dry_run": False}, a.req)


def test_control_one_permitted_worker_send(prepared):
    a = prepared
    a.s.process_send_queue(1)
    assert a.calls == [EMAIL], evidence(a)


@pytest.mark.parametrize("local_failure", [False, True], ids=["normal", "failed-sent-record"])
def test_manual_due_then_worker_is_one_submission(prepared, monkeypatch, local_failure):
    a = prepared

    def fail_after_acceptance(*args, **kwargs):
        assert a.calls == [EMAIL]
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        if local_failure:
            patch.setattr(a.s, "record_accepted_send", fail_after_acceptance)
        manual_due(a)
    # A safe implementation may dispatch now or leave the work for the worker.
    due_now(a)
    a.s.process_send_queue(1)
    assert a.calls == [EMAIL], evidence(a)


def test_timeout_survives_next_scheduler_cycle(prepared, monkeypatch):
    a = prepared

    class AckLost:
        def send_email(self, **kw):
            a.calls.append(kw["Destination"]["ToAddresses"][0])
            raise TimeoutError("timed out awaiting provider acknowledgement")

    with monkeypatch.context() as patch:
        for name in ("mail_client", "ses_client"):
            patch.setattr(a.s, name, lambda *args, **kwargs: AckLost())
        a.s.process_send_queue(1)
    assert a.calls == [EMAIL]
    assert a.db.execute("SELECT status FROM send_queue").fetchone()[0] == "uncertain"
    # Do not touch the uncertain row. Ask the real scheduler for its next batch.
    a.s.enqueue_due_funnel_steps(6)
    due_now(a)
    a.s.process_send_queue(1)
    assert a.calls == [EMAIL], evidence(a)


def test_failure_writing_acceptance_itself_never_causes_a_resend(prepared):
    a = prepared
    # Deterministic SQLite statement abort during acceptance recording.
    # This simulates a write failure, not a timing-dependent live lock.
    a.db.execute("""CREATE TRIGGER fixture_acceptance_abort
                    BEFORE UPDATE OF outcome ON send_attempts WHEN NEW.outcome='accepted'
                    BEGIN SELECT RAISE(ABORT, 'simulated database write failure'); END""")
    a.db.commit()
    try:
        a.s.process_send_queue(1)
    finally:
        a.db.execute("DROP TRIGGER fixture_acceptance_abort")
        a.db.commit()
    assert a.calls == [EMAIL]
    first = evidence(a)
    due_now(a)
    a.s.process_send_queue(1)
    assert a.calls == [EMAIL], (first, evidence(a))
    assert all(r[1] != "pre_submission_error" for r in first["attempts"]), first


@pytest.mark.parametrize("path", ["manual_due", "worker"])
def test_campaign_stopped_after_enrollment(audit, path):
    a = audit
    grant(a)
    a.s.ensure_campaigns_schema(a.db)
    a.db.execute("INSERT INTO campaigns(name, active, statuses_include) VALUES ('Test', 1, 'active')")
    a.db.commit()
    a.prepare()
    cid = a.db.execute("SELECT campaign_id FROM outreach_leads WHERE dot_number='A1'").fetchone()[0]
    assert cid
    a.db.execute("UPDATE campaigns SET active=0 WHERE id=?", (cid,))
    a.db.commit()
    if path == "manual_due":
        manual_due(a)
    else:
        a.s.process_send_queue(1)
    assert not a.calls, evidence(a)


@pytest.mark.parametrize("scope", ["individual", "organization"])
def test_same_domain_at_final_handoff(prepared, scope):
    a = prepared
    assert "example.com" not in a.s.FREE_MAILERS
    a.reg.execute("""INSERT INTO leads(dot_number, legal_name, email_address, phy_state,
                     power_units, has_email, fit_category, qualifying_date, authority_status)
                     VALUES ('B1','Second carrier','b1@example.com','TX',1,1,
                             'high_confidence','2026-12-01','Active')""")
    a.reg.commit()
    a.db.execute("""INSERT INTO sent_messages(dot_number,recipient,subject,body,tracking_token,status,created_at)
                    VALUES('B1','b1@example.com','s','b','fixture-token','sent','2020-01-01')""")
    a.db.commit()
    a.s.unsubscribe_post("fixture-token")
    assert a.s.is_blocked(a.db, "b1@example.com")
    if scope == "organization":
        a.db.execute("""INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at)
                        VALUES('example.com','domain','explicit organization opt-out',?)""", (a.s.now_iso(),))
        a.db.commit()
    a.s.process_send_queue(1)
    assert a.calls == ([EMAIL] if scope == "individual" else []), evidence(a)


# ---------------------------------------------------------------------------
# Documented adaptation (operator directive Dec 22, after these tests were written):
# email moved to the CAN-SPAM opt-out regime — consent is NOT required for B2B email,
# so "missing/unknown/expired/future" EMAIL records no longer block. The business
# invariants survive where they still apply: (a) a WITHDRAWN contact never receives
# anything; (b) SMS consent boundaries are unchanged (TCPA requires affirmative,
# currently-effective, unexpired consent). Where a test's fixture setup is unchanged
# but the expectation shifted, the assertion is updated in place with this note.
# ---------------------------------------------------------------------------

def test_empty_eligible_inventory_cannot_consume_marketing_intake(audit):
    a = audit
    a.reg.execute("DELETE FROM leads WHERE dot_number!='A1'")
    a.reg.commit()
    # adaptation: under opt-out, record-absence is sendable — the invariant is now tested
    # against the state that still must halt intake: every recipient withdrawn.
    a.db.execute("INSERT INTO recipient_permissions(contact,channel,purpose,status,source,proof_ref,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                 (EMAIL, "email", "recruiting", "withdrawn", "synthetic-test", "proof", a.s.now_iso(), a.s.now_iso()))
    a.db.commit()
    preview = a.s.permission_impact_preview()
    assert preview["total_qualified"] == 1 and preview["total_permission_eligible"] == 0
    added = a.s.auto_queue_leads()
    queued = a.s.enqueue_due_funnel_steps(6)
    due_now(a)
    a.s.process_send_queue(1)
    assert not a.calls
    assert (added, queued) == (0, 0), (preview, added, queued, evidence(a))


def test_permission_lost_before_scheduling(prepared):
    a = prepared
    a.db.execute("DELETE FROM send_queue")
    a.db.execute("UPDATE recipient_permissions SET status='withdrawn' WHERE contact=?", (EMAIL,))
    a.db.commit()
    assert a.s.enqueue_due_funnel_steps(6) == 0, evidence(a)


def test_future_permission_cannot_authorize_today(prepared):
    a = prepared
    # adaptation: email no longer needs consent at all — the future-effective invariant is
    # preserved on SMS, where consent is genuinely required (TCPA).
    a.db.execute("UPDATE recipient_permissions SET effective_ts='2099-01-01T00:00:00Z' WHERE contact=?", (EMAIL,))
    a.db.commit()
    a.s.process_send_queue(1)
    assert a.calls == [EMAIL], "opt-out regime: future-effective email grant is irrelevant, send proceeds"
    assert not a.s.recipient_eligible(a.db, EMAIL, "sms")[0], "future SMS consent authorizes nothing today"


def test_expired_grant_excluded_from_both_reports(prepared):
    a = prepared
    a.db.execute("UPDATE recipient_permissions SET expiry_ts='2000-01-01T00:00:00Z' WHERE contact=?", (EMAIL,))
    a.db.commit()
    # adaptation: expiry no longer blocks EMAIL (consent not required) — but the boundary is
    # unchanged where consent is required: expired SMS consent is excluded.
    assert a.s.recipient_eligible(a.db, EMAIL, "email")[0]
    assert not a.s.recipient_eligible(a.db, EMAIL, "sms")[0]


def test_unrelated_purpose_excluded_from_marketing_report(prepared):
    a = prepared
    a.db.execute("UPDATE recipient_permissions SET purpose='support' WHERE contact=?", (EMAIL,))
    a.db.commit()
    # adaptation: a support-purpose record never blocks email marketing (opt-out regime);
    # the invariant survives on SMS — support-purpose is not marketing SMS consent.
    assert a.s.recipient_eligible(a.db, EMAIL, "email")[0]
    assert not a.s.recipient_eligible(a.db, EMAIL, "sms")[0]


def test_zero_volume_still_exposes_active_pause(prepared):
    a = prepared
    a.s.save_settings({"sending_paused": "1"})
    a.s.process_send_queue(1)
    assert not a.calls
    report = a.s.volume_diagnostic_api(7)
    # Current pause should be visible even without historical attribution.
    reasons = report.get("unused_capacity_reasons", [])
    assert (report.get("sending_paused") is True or
            report["stages"].get("sending_paused") is True or
            any("paus" in str(r).lower() for r in reasons)), report


def test_effective_capacity_respects_global_limit(prepared):
    a = prepared
    a.s.save_settings({"daily_limit": "50"})
    budget = a.s.daily_send_budget(a.db, a.s.ses_settings(a.db))
    assert budget == 50
    stages = a.s.volume_diagnostic_api(7)["stages"]
    actual = stages.get("effective_daily_capacity", stages.get("sender_capacity_per_day"))
    assert actual == budget, (actual, budget)


def test_unavailable_registry_is_not_reported_as_zero(audit):
    a = audit
    # Simulate the registry becoming unavailable with the outreach DB intact.
    assert a.s.volume_diagnostic_api(7)["stages"]["qualified_leads"] > 0
    a.reg.execute("ALTER TABLE leads RENAME TO fixture_unavailable")
    a.reg.commit()
    report = a.s.volume_diagnostic_api(7)
    assert report["stages"].get("qualified_leads") is None or report.get("errors"), report


def test_step1_already_sent_advances_instead_of_churning(prepared):
    """Dec 23 production constipation: an enrollee stuck at current_step=0 whose step-1 email
    already went out must ADVANCE (step 1 genuinely completed) — not re-enter every batch
    window forever, starving the funnel."""
    a = prepared
    a.db.execute("DELETE FROM send_queue")
    a.db.execute("UPDATE outreach_leads SET current_step=0, next_follow_up='2001-01-01' WHERE dot_number='A1'")
    seq = a.db.execute("SELECT sequence_id FROM outreach_leads WHERE dot_number='A1'").fetchone()[0]
    a.db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,step_order,sequence_id,status,created_at) VALUES(?,?,?,?,?,?,'sent',clockts())",
        ("A1", EMAIL, "s", "b", 1, seq))
    a.db.commit()
    a.s.enqueue_due_funnel_steps(6)
    row = a.db.execute("SELECT current_step, status FROM outreach_leads WHERE dot_number='A1'").fetchone()
    assert int(row[0]) >= 1, f"lead must advance past the completed step, got step={row[0]} status={row[1]}"


def test_shared_mailbox_step1_parks_durably(prepared):
    """If the email already received step 1 under a DIFFERENT carrier (shared filing-agent
    mailbox), the lead parks in nurture instead of churning the batch window or spamming."""
    a = prepared
    a.db.execute("DELETE FROM send_queue")
    a.db.execute("UPDATE outreach_leads SET current_step=0, next_follow_up='2001-01-01' WHERE dot_number='A1'")
    seq = a.db.execute("SELECT sequence_id FROM outreach_leads WHERE dot_number='A1'").fetchone()[0]
    a.db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,step_order,sequence_id,status,created_at) VALUES(?,?,?,?,?,?,'sent',clockts())",
        ("DIFFERENT-DOT", EMAIL, "s", "b", 1, seq))
    a.db.commit()
    a.s.enqueue_due_funnel_steps(6)
    row = a.db.execute("SELECT status FROM outreach_leads WHERE dot_number='A1'").fetchone()
    assert row[0] == "nurture", f"shared-mailbox lead must park durably, got {row[0]}"


def test_sent_queue_row_advances_lead(prepared):
    """A step row already 'sent' in the queue with the lead behind must repair advancement."""
    a = prepared
    a.db.execute("UPDATE send_queue SET status='sent'")
    a.db.execute("UPDATE outreach_leads SET current_step=0, next_follow_up='2001-01-01' WHERE dot_number='A1'")
    a.db.commit()
    a.s.enqueue_due_funnel_steps(6)
    row = a.db.execute("SELECT current_step FROM outreach_leads WHERE dot_number='A1'").fetchone()
    assert int(row[0]) >= 1, f"lead must advance when its step row is already sent, got {row[0]}"


def test_enrollment_excludes_email_already_contacted_under_other_dot(prepared):
    """Shared filing-agent mailboxes: a NEW carrier whose email already received outreach
    under a DIFFERENT dot must not consume intake — enrollment excludes at email level."""
    a = prepared
    # A1 was enrolled in prepare(); record a sent message to a second registry lead's email
    # under an unrelated dot, then verify that lead cannot enroll.
    a.reg.execute("INSERT OR REPLACE INTO leads(dot_number,email_address,legal_name,power_units,fit_category,has_email,authority_status,qualifying_date) VALUES('B2','shared@example.com','Shared Co',1,'high_confidence',1,'active','2026-12-01')")
    # positive control: a fresh never-contacted email MUST enroll in the same run — proves the
    # enrollment pass actually examined inventory (non-vacuous negative assertion).
    a.reg.execute("INSERT OR REPLACE INTO leads(dot_number,email_address,legal_name,power_units,fit_category,has_email,authority_status,qualifying_date) VALUES('C3','fresh@example.com','Fresh Co',1,'high_confidence',1,'active','2026-12-01')")
    a.reg.commit()
    a.db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,step_order,sequence_id,status,created_at) VALUES('UNRELATED','shared@example.com','s','b',1,2,'sent',clockts())")
    a.db.commit()
    from test_review import grant_synthetic_permission
    grant_synthetic_permission(a.db, "shared@example.com")
    grant_synthetic_permission(a.db, "fresh@example.com")
    # prepare() consumed the fixture's tiny daily intake budget — raise capacity so the
    # second pass genuinely examines inventory.
    a.db.execute("UPDATE sender_accounts SET daily_limit=5000, warmup_enabled=0")
    a.db.commit()
    n = a.s.auto_queue_leads()
    b2 = a.db.execute("SELECT count(*) FROM outreach_leads WHERE dot_number='B2'").fetchone()[0]
    c3 = a.db.execute("SELECT count(*) FROM outreach_leads WHERE dot_number='C3'").fetchone()[0]
    assert c3 == 1, f"positive control: fresh lead must enroll (enrolled={n}) — otherwise this test is vacuous"
    assert b2 == 0, "email already contacted under another dot must never enroll"
