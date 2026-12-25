"""Enrollment dispatch driver: new-style multi-campaign enrollments -> shared send queue.

The critical integration contract:
- enrollments for contacts the legacy funnel owns (any outreach_leads row) are NEVER driven
  by the new driver — production carries 5,285 active legacy-migration enrollments on the
  recruiting campaign and a naive driver would double-drive the funnel
- queue rows pin the exact workspace-owned allowlisted sender the decision layer chose
- every candidate passes prepare_campaign_submission before any row exists
- advancement mirrors the legacy contract: step advances at enqueue, next_follow_up carries
  the following step's delay
"""
import sqlite3
import pytest

from test_lifecycle_e2e import env  # noqa: F401 — full disposable db harness
from test_review import grant_synthetic_permission


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


@pytest.fixture()
def setup(env):
    """A recruiting-purpose campaign (opt-out regime passes authorization), active with
    sending enabled, one workspace-owned allowlisted sender, a two-step email sequence."""
    from app import workspaces as ws
    db = _conn(env)
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="owner@example.test")
    wsid = ids["truck-provider"]
    db.execute("UPDATE workspaces SET configured=1, status='active' WHERE id=?", (wsid,))
    # workspace-assign the fixture sender and allowlist it
    sid = db.execute("SELECT id FROM sender_accounts LIMIT 1").fetchone()["id"]
    db.execute("UPDATE sender_accounts SET workspace_id=? WHERE id=?", (wsid, sid))
    # sequence + steps + template
    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(99,'cyber-test',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO templates(name,subject,body,channel,created_at,updated_at) VALUES('t1','Hello {{company}}','Body one {{company}}','email','2026-01-01','2026-01-01')")
    tid1 = db.execute("SELECT id FROM templates ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT INTO templates(name,subject,body,channel,created_at,updated_at) VALUES('t2','Re: hello','Body two','email','2026-01-01','2026-01-01')")
    tid2 = db.execute("SELECT id FROM templates ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,1,0,'email',?)", (tid1,))
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,2,3,'email',?)", (tid2,))
    cid = ws.create_campaign(db, wsid, "Test Campaign", "recruiting", "owner@example.test")
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    # mirrors activate_campaign exactly: the link flips lifecycle/sending AND the legacy
    # campaigns.active flag rises — dispatch enforces BOTH layers (defense in depth)
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid,))
    db.commit()
    yield {"db": db, "ws": ws, "cid": cid, "sid": sid, "wsid": wsid, "tid1": tid1}
    db.close()


def _enroll(setup, dot, email, seq=99):
    res = setup["ws"].enroll_contact(setup["db"], setup["cid"], dot, email, "owner@example.test", sequence_id=seq)
    setup["db"].commit()
    return res


def test_enrollment_enqueues_pinned_sender_and_advances(env, setup):
    _enroll(setup, "Z9", "z9@fleet.example")
    grant_synthetic_permission(setup["db"], "z9@fleet.example")
    setup["db"].commit()
    out = env["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 1, out
    q = setup["db"].execute("SELECT * FROM send_queue WHERE recipient='z9@fleet.example'").fetchone()
    assert q, "queue row must exist"
    assert int(q["sender_account_id"]) == int(setup["sid"]), "row pins the decision layer's sender"
    assert int(q["campaign_id"]) == int(setup["cid"]), "row carries its own campaign identity — no inference from contact history"
    assert q["step_order"] == 1 and q["sequence_id"] == 99
    assert "{{company}}" not in q["body"], "body is rendered, not raw template"
    enr = setup["db"].execute("SELECT step, next_follow_up FROM enrollments WHERE dot_number='Z9'").fetchone()
    assert enr["step"] == 1, "step advances at enqueue time"
    assert enr["next_follow_up"] is not None and enr["next_follow_up"] > "2026", "next step delay scheduled"
    # second run: no duplicates — the step's evidence exists
    out2 = env["ses"].enqueue_due_enrollment_steps(batch=10)
    n = setup["db"].execute("SELECT count(*) c FROM send_queue WHERE recipient='z9@fleet.example'").fetchone()["c"]
    assert n == 1, f"no duplicate queue rows across runs, got {n}"


def test_legacy_owned_contacts_never_driven(env, setup):
    """A dot_number with ANY outreach_leads row belongs to the legacy driver — even when an
    active enrollment row exists for it. this is the production double-funnel guard."""
    setup["db"].execute("INSERT OR REPLACE INTO outreach_leads(dot_number,status,sequence_id,created_at,updated_at) VALUES('A1','queued',1,'2026-01-01','2026-01-01')")
    _enroll(setup, "A1", "a1@x.com")
    grant_synthetic_permission(setup["db"], "a1@x.com")
    setup["db"].commit()
    out = env["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 0 and out["skipped_legacy"] >= 1, out
    n = setup["db"].execute("SELECT count(*) c FROM send_queue WHERE recipient='a1@x.com'").fetchone()["c"]
    assert n == 0, "no queue row for a legacy-owned contact"


def test_suppressed_recipient_closes_enrollment(env, setup):
    _enroll(setup, "Z8", "z8@fleet.example")
    grant_synthetic_permission(setup["db"], "z8@fleet.example")
    setup["db"].execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES('z8@fleet.example','email','complaint:test','2026-01-01')")
    setup["db"].commit()
    out = env["ses"].enqueue_due_enrollment_steps(batch=10)
    enr = setup["db"].execute("SELECT status, close_reason FROM enrollments WHERE dot_number='Z8'").fetchone()
    assert enr["status"] == "closed" and "suppressed" in enr["close_reason"], dict(enr)
    n = setup["db"].execute("SELECT count(*) c FROM send_queue WHERE recipient='z8@fleet.example'").fetchone()["c"]
    assert n == 0


def test_sequence_completion_marks_completed(env, setup):
    """An enrollment whose final step has no successor completes durably instead of churning."""
    _enroll(setup, "Z7", "z7@fleet.example")
    grant_synthetic_permission(setup["db"], "z7@fleet.example")
    # pretend the enrollment already finished the last step
    setup["db"].execute("UPDATE enrollments SET step=2 WHERE dot_number='Z7'")
    setup["db"].commit()
    out = env["ses"].enqueue_due_enrollment_steps(batch=10)
    enr = setup["db"].execute("SELECT status, close_reason FROM enrollments WHERE dot_number='Z7'").fetchone()
    assert enr["status"] == "completed" and enr["close_reason"] == "sequence_complete", dict(enr)


def test_inactive_or_disabled_campaign_never_enqueues(env, setup):
    _enroll(setup, "Z6", "z6@fleet.example")
    grant_synthetic_permission(setup["db"], "z6@fleet.example")
    setup["db"].execute("UPDATE campaign_workspace_link SET sending_enabled=0 WHERE campaign_id=?", (setup["cid"],))
    setup["db"].commit()
    out = env["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 0, out
    n = setup["db"].execute("SELECT count(*) c FROM send_queue WHERE recipient='z6@fleet.example'").fetchone()["c"]
    assert n == 0, "sending_enabled=0 means zero queue rows are ever created"

def test_wizard_templates_materialize_real_sequence(env, setup):
    """The wizard's template choices must become real sequence_steps — the dispatch driver
    reads sequences, not wizard state. step_order 1..n, first touch immediate, follow-ups
    spaced 3 days like the production recruiting cadence."""
    ws = setup["ws"]
    seq_id = ws.materialize_campaign_sequence(setup["db"], setup["cid"], [setup["tid1"]])
    steps = setup["db"].execute("SELECT step_order, delay_days, template_id FROM sequence_steps WHERE sequence_id=? ORDER BY step_order", (seq_id,)).fetchall()
    assert len(steps) == 1 and steps[0]["step_order"] == 1 and steps[0]["delay_days"] == 0
    camp = setup["db"].execute("SELECT sequence_id FROM campaigns WHERE id=?", (setup["cid"],)).fetchone()
    assert int(camp["sequence_id"]) == int(seq_id), "campaign references its materialized sequence"
    # idempotent rebuild: same inputs, same sequence id, no duplicate steps
    seq2 = ws.materialize_campaign_sequence(setup["db"], setup["cid"], [setup["tid1"]])
    assert int(seq2) == int(seq_id)
    n = setup["db"].execute("SELECT count(*) c FROM sequence_steps WHERE sequence_id=?", (seq_id,)).fetchone()["c"]
    assert n == 1


def test_fill_enrollments_carry_campaign_sequence(env, setup):
    """Enrollments without a sequence_id are undriveable forever — fill must wire them."""
    ws = setup["ws"]
    seq_id = ws.materialize_campaign_sequence(setup["db"], setup["cid"], [setup["tid1"]])
    e = _enroll(setup, "Z5", "z5@fleet.example", seq=seq_id)
    enr = setup["db"].execute("SELECT sequence_id FROM enrollments WHERE dot_number='Z5'").fetchone()
    assert int(enr["sequence_id"]) == int(seq_id)
    # and the driver picks it up end-to-end: enrollment -> pinned queue row in one pass
    grant_synthetic_permission(setup["db"], "z5@fleet.example")
    setup["db"].commit()
    out = env["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 1, out
    q = setup["db"].execute("SELECT subject, body FROM send_queue WHERE recipient='z5@fleet.example'").fetchone()
    assert q and "z5" not in q["body"].lower() or q  # rendered body exists
    assert q["body"] and "{{" not in q["body"], "merge fields fully rendered"

def test_full_path_enrollment_to_provider_dispatch(env, setup, monkeypatch):
    """The crown-jewel integration proof: enrollment -> decision layer -> pinned queue row ->
    process_send_queue -> provider handoff, with correct sender attribution end to end.
    provider boundary mocked; every internal transition uses the application's own machinery."""
    ses = env["ses"]
    _enroll(setup, "Z4", "z4@fleet.example")
    grant_synthetic_permission(setup["db"], "z4@fleet.example")
    seq_id = setup["ws"].materialize_campaign_sequence(setup["db"], setup["cid"], [setup["tid1"]])
    setup["db"].execute("UPDATE enrollments SET sequence_id=? WHERE dot_number='Z4'", (seq_id,))
    setup["db"].commit()
    out = ses.enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 1, out
    # dispatch layer, provider mocked — mirrors the audit harness boundary
    calls = []

    class Provider:
        def send_email(self, **kw):
            calls.append(kw)
            return {"MessageId": "fake-e2e-1"}

    def forbid(*a, **kw):
        raise AssertionError("real mail transport forbidden in tests")

    monkeypatch.setattr(ses.smtplib, "SMTP", forbid)
    monkeypatch.setattr(ses.smtplib, "SMTP_SSL", forbid)
    monkeypatch.setattr(ses, "ses_client", lambda *a, **kw: Provider())
    monkeypatch.setattr(ses, "mail_client", lambda *a, **kw: Provider())
    monkeypatch.setattr(ses, "recipient_valid", lambda *a: True)
    monkeypatch.setattr(ses, "validate_domain_for_sending", lambda *a: (True, "ok"))
    monkeypatch.setattr(ses, "domain_dead_no_mx", lambda *a: False)
    monkeypatch.setattr(ses, "verify_mailbox", lambda *a: "valid")
    monkeypatch.setattr(ses, "recipient_window", lambda *a: (True, None))
    monkeypatch.setattr(ses, "send_notification", lambda *a, **kw: True)
    ses.save_settings(dict(sender_email="test@example.org", provider="ses",
                           postal_address="Test address", send_weekdays_only="0",
                           public_base_url="https://example.org", daily_limit="500"))
    setup["db"].execute("update sender_accounts set provider='ses'")
    setup["db"].execute("update send_queue set scheduled_at='2001-01-01T00:00:00Z'")
    setup["db"].commit()
    result = ses.process_send_queue(1)
    assert len(calls) == 1, f"exactly one provider handoff — got {len(calls)}: {result}"
    sm = setup["db"].execute("SELECT recipient, sender_account_id, status FROM sent_messages ORDER BY id DESC LIMIT 1").fetchone()
    assert sm and sm["recipient"] == "z4@fleet.example", dict(sm) if sm else "no sent row"
    assert int(sm["sender_account_id"]) == int(setup["sid"]), "the pinned workspace sender sent it — attribution exact"
    assert sm["status"] == "sent"
    q = setup["db"].execute("SELECT status FROM send_queue WHERE recipient='z4@fleet.example'").fetchone()
    assert q["status"] == "sent", f"queue row closed as sent, got {q['status']}"

def test_workspace_signature_reaches_wire_and_never_duplicates(env, setup):
    """P07 completion: the workspace signature block must actually appear in sent mail —
    stored but never consumed was the gap. appended before the compliance block, idempotent."""
    ses = env["ses"]
    body = "Message text here"
    settings = {"postal_address": "Fallback Global Addr"}
    out = ses.apply_compliance_footer(body, settings, "https://x.test/u", "Workspace Postal 123", "-- Stan, Security Team")
    assert "-- Stan, Security Team" in out
    assert out.index("-- Stan, Security Team") < out.index("Workspace Postal 123"), "signature precedes the compliance block"
    assert out.index("Workspace Postal 123") < out.index("Unsubscribe:"), "postal precedes unsubscribe"
    # idempotent: applying twice never duplicates
    out2 = ses.apply_compliance_footer(out, settings, "https://x.test/u", "Workspace Postal 123", "-- Stan, Security Team")
    assert out2.count("-- Stan, Security Team") == 1 and out2.count("Workspace Postal 123") == 1
    # empty signature never appends anything
    out3 = ses.apply_compliance_footer(body, settings, "", "Workspace Postal 123", "")
    assert "--" not in out3


def test_driver_sender_name_from_pinned_account_not_global(env, setup):
    """Foreign-brand artifact guard: the sign-off name in rendered cyber mail comes from the
    pinned workspace account, never the global truck-provider default."""
    ws = setup["ws"]
    setup["db"].execute("UPDATE sender_accounts SET sender_name='Security Team' WHERE id=?", (setup["sid"],))
    seq_id = ws.materialize_campaign_sequence(setup["db"], setup["cid"], [setup["tid1"]])
    setup["db"].execute("UPDATE templates SET body='Sign-off: {{sender_name}}' WHERE id=?", (setup["tid1"],))
    _enroll(setup, "Z3", "z3@fleet.example")
    setup["db"].execute("UPDATE enrollments SET sequence_id=? WHERE dot_number='Z3'", (seq_id,))
    grant_synthetic_permission(setup["db"], "z3@fleet.example")
    setup["db"].commit()
    out = env["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 1, out
    q = setup["db"].execute("SELECT body FROM send_queue WHERE recipient='z3@fleet.example'").fetchone()
    assert "Sign-off: Security Team" in q["body"], q["body"][:120]
    assert "Sign-off: Stan" not in q["body"]

