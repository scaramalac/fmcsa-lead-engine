"""Operator decision 2026-12-22: targeting switches govern intake only — mid-sequence
conversations finish. The send-time gate may cancel only under automated reputation holds."""


def test_sendtime_gate_never_hard_blocks_on_authority_holds():
    """Spec change jan 1 (operator directive): "even when some categories are on hold
    (auto or manual), the full daily available capacity should be used and it should be
    dynamic". authority holds are intake-priority signals only — the dispatcher must
    never hard-stop a send because of one. protections: per-email/per-domain bounce
    suppression, newest-first ordering, hold measurement/alerting."""
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find("verdict = dispatch_decision(")
    assert i > 0, "unified dispatch gate missing from worker"
    j = src.find("def dispatch_decision")
    nxt = src.find("\ndef ", j + 10)
    body = src[j:nxt if nxt > 0 else len(src)]
    assert "authority_hold" not in body, "dispatcher must not hard-block on authority holds"
    assert "send_status_" not in body, "dispatcher must not consult operator intake switches"


def test_intake_still_uses_full_eligibility():
    src = open("app/ses.py", encoding="utf-8").read()
    j = src.find("def auto_queue_leads")
    assert j > 0
    seg = src[j:j + 9000]
    assert "status_targeting_enabled" in seg, "enrollment must still honor both switches and holds"
