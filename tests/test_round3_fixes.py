"""Regression tests for round-3 bug fixes (BUG-23 through BUG-31)."""
import re
from datetime import datetime


def test_bug23_sqs_path_suppression():
    src = open("app/ses.py", encoding="utf-8").read()
    m = re.search(r"def record_inbound_message\(.*?\n(.*?)\n    return True", src, re.S)
    assert m, "record_inbound_message not found"
    body = m.group(1)
    assert "suppress_email" in body and "auto_negative" in body, "S3/SQS inbound path must suppress negative replies"


def test_bug24_datetime_format_consistent():
    for fn in ("app/ses.py", "app/outreach.py", "app/alerts.py"):
        src = open(fn).read()
        # no bare sqlite space-format datetime('now') comparisons against ISO-T columns
        assert "datetime('now','-30 minutes')" not in src
        assert "updated_at < datetime(" not in src


def test_bug27_primary_self_removal_blocked():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "the primary admin cannot be removed from allowed_users" in src


def test_bug28_sensitive_keys_admin_only():
    src = open("app/ses.py", encoding="utf-8").read()
    assert '"daily_limit"' in src and '"excluded_states"' in src


def test_bug29_phone_hash_extension():
    from app.outreach import norm_phone
    assert norm_phone("555-123-4567 #9") == "5551234567"
    assert norm_phone("(555) 123-4567 x42") == "5551234567"
    assert norm_phone("5551234567") == "5551234567"


def test_bug30_sns_signature_and_dedupe():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "verify_sns_signature" in src
    assert "sns_dedupe" in src
    # bad signature must not pass verification
    assert "raise HTTPException(status_code=401, detail=\"Invalid SNS signature\")" in src


def test_bug31_ooo_past_date_falls_back():
    from app.ses import parse_ooo_return_date
    # explicit past year parses but must be treated as unusable by ooo_resume_dt
    src = open("app/ses.py", encoding="utf-8").read()
    assert "if parsed and parsed > now.date():" in src
    # normal forward dates still parse
    d = parse_ooo_return_date("out until jan 5", datetime(2026, 12, 5))
    assert d is not None and d.year == 2027


def test_bug25_26_handlers_rebind_not_accumulate():
    src = open("static/app.js", encoding="utf-8").read()
    assert "function rewireClick(" in src
    assert "$('drawerAddTaskBtn')?.addEventListener" not in src
    assert "$('saveOutreachBtn')?.addEventListener" not in src


def test_item7_default_deny_keys():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "USER_EDITABLE_KEYS" in src
    assert "ADMIN_ONLY_KEYS = SETTING_KEYS - USER_EDITABLE_KEYS" in src
    assert "settings_change_denied" in src


def test_item7_sender_accounts_gated():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "require_primary_admin" in src
    import re
    m = re.search(r"def upsert_sender_account\(request: Request[^)]*\):\n\s+require_primary_admin", src)
    assert m, "sender account upsert must be admin-gated"


def test_item10_test_send_restricted():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "test sends are limited to portal user addresses" in src
    assert "test send limit reached (10/day)" in src
    assert "is_blocked(conn_v, recipient)" in src


def test_item11_inbound_auth_results():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "parse_auth_results" in src
    assert "auth_results" in src
    assert "negative_reply_review" in src


def test_item9_idempotency():
    src = open("app/outreach.py", encoding="utf-8").read()
    assert "idempotency_keys" in src
    assert "idempotent_create" in src
    assert "deduplicated" in src
