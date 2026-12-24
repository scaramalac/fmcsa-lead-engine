"""M2.7 message preflight + M1D acquisition-loop instrumentation — behavioral proof."""
import pytest
from test_review import audit, env, grant_synthetic_permission  # noqa: F401
from test_fmcsa_release import offline  # noqa: F401


def test_preflight_blocks_unexpanded_placeholder_in_worker(audit):
    """A queued message with raw merge syntax must cancel with a reviewable error —
    never reach the provider."""
    a = audit
    a.prepare()
    a.db.execute("UPDATE send_queue SET body='Hello {{company_name}} — never rendered body text here', scheduled_at='2001-01-01T00:00:00Z'")
    a.db.commit()
    a.s.process_send_queue(1)
    row = a.db.execute("SELECT status, error FROM send_queue").fetchone()
    assert row["status"] == "cancelled" and "preflight" in (row["error"] or ""), dict(row)
    assert not a.calls, "provider was called with a broken message"


def test_missing_postal_never_reaches_provider(audit):
    """Integration: postal missing -> the message never reaches the provider, however the
    stack prevents it (preflight block or the provider-boundary guard). unit-level proof
    that preflight itself emits the postal block is in test_preflight_unit_states."""
    a = audit
    a.prepare()
    a.db.execute("DELETE FROM settings WHERE key='postal_address'")
    a.db.execute("UPDATE send_queue SET body='A fully rendered, sufficiently long real message body here.', scheduled_at='2001-01-01T00:00:00Z'")
    a.db.commit()
    a.s.process_send_queue(1)
    row = a.db.execute("SELECT status, error FROM send_queue").fetchone()
    assert row["status"] != "sent" and not a.calls, (dict(row), a.calls)
    assert "postal" in (row["error"] or "").lower() or "preflight" in (row["error"] or "").lower(), dict(row)


def test_preflight_positive_control_clean_message_sends(audit):
    """Control: the normal compliant fixture path still sends — preflight blocks nothing."""
    a = audit
    a.prepare()
    out = a.s.process_send_queue(1)
    assert a.calls == ["a1@example.com"], out
    assert a.db.execute("select status from send_queue").fetchone()[0] == "sent"


def test_preflight_unit_states():
    from app.ses import message_preflight
    st = {"postal_address": "601 N East, Gardner, IL 60424", "sender_name": "Stan"}
    clean = message_preflight("Quick question",
                              "Hey, Stan here — real message body text. 601 N East, Gardner, IL 60424\nUnsubscribe: https://x/u", st)
    assert not [f for f in clean if f["severity"] == "block"], clean
    re_first = message_preflight("Re: your trucks", "Stan here, real body text enough. 601 N East, Gardner, IL 60424\nUnsubscribe: https://x/u", st, is_followup=False)
    assert any(f["check"] == "misleading_reply_prefix" for f in re_first)
    re_follow = message_preflight("Re: your trucks", "Stan here, real body text enough. 601 N East, Gardner, IL 60424\nUnsubscribe: https://x/u", st, is_followup=True)
    assert not any(f["check"] == "misleading_reply_prefix" for f in re_follow)
    no_postal = message_preflight("Quick question", "Stan here — sufficiently long real body text.\nUnsubscribe: https://x/u",
                                  {"postal_address": "[Add your postal address]", "sender_name": "Stan"})
    assert any(f["check"] == "postal_contact" and f["severity"] == "block" for f in no_postal), no_postal


def test_acquisition_health_reports_loop_state(audit):
    a = audit
    a.prepare()
    r = a.s.acquisition_health_api()
    assert r["read_only"] is True
    assert "registry" in r and r["registry"].get("total_rows", 0) >= 1
    assert "due_rows" in r and "count" in r["due_rows"]
    assert "recent_runs" in r


def test_sender_health_one_view(audit):
    """M2.5: the consolidated sender-health view reports per-identity outcome breakdowns
    with denominator-separated rates and honest unknowns."""
    a = audit
    a.prepare()
    a.s.process_send_queue(1)
    r = a.s.sender_health_api()
    assert r["read_only"] is True
    assert isinstance(r["senders"], list) and r["senders"]
    s0 = r["senders"][0]
    assert "d7" in s0 and "d30" in s0
    assert s0["d7"]["sends"] >= 1, s0["d7"]
    assert s0["d7"]["complaint_threshold_state"] in (None, "within-target", "above-0.1-warning", "above-0.3-danger")
    assert r["honest_gaps"], "delivery-unknown honesty label must be present"
