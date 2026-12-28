"""Operator decision 2026-12-22: targeting switches govern intake only — mid-sequence
conversations finish. The send-time gate may cancel only under automated reputation holds."""


def test_sendtime_gate_keys_off_holds_not_switches():
    src = open("app/ses.py", encoding="utf-8").read()
    # architecture after spec 01: the worker's per-claim gate delegates to the unified
    # dispatch_decision, whose authority rule consults status_hold_ only — operator intake
    # switches must never cancel follow-ups (behavioral proof: test_review.py hold cases)
    i = src.find("verdict = dispatch_decision(")
    assert i > 0, "unified dispatch gate missing from worker"
    j = src.find("def dispatch_decision")
    # scan the whole function body (to the next top-level def) — a fixed char window
    # brittle-breaks whenever the function gains a line, without any behavior change
    nxt = src.find("\ndef ", j + 10)
    body = src[j:nxt if nxt > 0 else len(src)]
    assert 'get_setting(conn, "status_hold_"' in body, "dispatcher must consult status_hold_"
    assert "send_status_" not in body, "dispatcher must not consult operator intake switches"


def test_intake_still_uses_full_eligibility():
    src = open("app/ses.py", encoding="utf-8").read()
    j = src.find("def auto_queue_leads")
    assert j > 0
    seg = src[j:j + 9000]
    assert "status_targeting_enabled" in seg, "enrollment must still honor both switches and holds"
