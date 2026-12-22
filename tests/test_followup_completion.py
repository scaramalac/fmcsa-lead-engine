"""Operator decision 2026-12-22: targeting switches govern intake only — mid-sequence
conversations finish. The send-time gate may cancel only under automated reputation holds."""


def test_sendtime_gate_keys_off_holds_not_switches():
    src = open("app/ses.py").read()
    i = src.find("authority status reputation hold")
    assert i > 0, "send-time hold gate missing"
    region = src[max(0, i - 800):i + 400]
    assert 'get_setting(conn, "status_hold_"' in region, "gate must consult status_hold_"
    assert "status_targeting_enabled" not in region, "operator intake switches must not cancel follow-ups"


def test_intake_still_uses_full_eligibility():
    src = open("app/ses.py").read()
    j = src.find("def auto_queue_leads")
    assert j > 0
    seg = src[j:j + 9000]
    assert "status_targeting_enabled" in seg, "enrollment must still honor both switches and holds"
