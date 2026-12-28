"""Regression tests for audit findings B1-B13 + second-pass fixes.

Each test names the bug it guards. Run: python3 -m pytest tests/ -v
No network, no real sends — everything uses temp DBs and monkeypatched senders.
"""
import sqlite3
import sys
import os
import re

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.outreach import spintax, render_text, smart_case


# ---------- B3/B4: spintax correctness ----------

def test_b3_spintax_picks_one_alternative():
    out = spintax("{Hello|Hi|Hey} there")
    assert out in ("Hello there", "Hi there", "Hey there"), out
    assert "{" not in out and "|" not in out and "}" not in out


def test_b4_spintax_with_variables_inside_groups():
    out = spintax("{Still weighing options for {{company_name}}|Any movement on {{company_name}}s setup?}")
    # group must resolve structurally (no pipes, no single-brace spintax markers);
    # {{variables}} legitimately survive — render_text substitutes them in the pipeline
    assert "|" not in out, f"literal pipe leaked: {out}"
    assert out in ("Still weighing options for {{company_name}}", "Any movement on {{company_name}}s setup?"), out


def test_b3_spintax_no_literal_pipes_ever():
    samples = [
        "{a|b|c}",
        "text {x|y} more",
        "{multi word option|another multi word|third}",
    ]
    for s in samples:
        for _ in range(20):
            out = spintax(s)
            assert "|" not in out, f"literal pipe in output: {out}"
            assert "{" not in out, f"literal brace in output: {out}"


# ---------- B5: unsubscribe passthrough ----------

def test_b5_unsubscribe_url_survives_render():
    body = "Hi, unsubscribe here: {{unsubscribe_url}} thanks"
    out = render_text(body, {"company_name": "Test Co"})
    assert "{{unsubscribe_url}}" in out, "placeholder was blanked — emails go out with empty opt-out"


def test_render_blanks_unknown_vars_but_not_passthrough():
    lead = {"legal_name": "ACME TRUCKING LLC", "company_officer": "", "phy_state": "IL"}
    out = render_text("{{company_name}} {{unknown_var}} {{unsubscribe_url}}", lead)
    assert "Acme Trucking LLC" in out, out
    assert "{{unknown_var}}" not in out, "unknown variable not blanked"
    assert "{{unsubscribe_url}}" in out, "unsubscribe placeholder must survive render"


# ---------- B13: smart casing ----------

def test_b13_smart_case_fixes_shouting_caps():
    assert smart_case("OLIVERA PINEIRO SERVICES LLC") == "Olivera Pineiro Services LLC"
    # entity suffixes stay uppercase
    assert "LLC" in smart_case("SMITH LLC") or "Llc" not in smart_case("SMITH LLC")


# ---------- B2: guard keys must round-trip through the settings reader ----------

def test_b2_guard_keys_read_back():
    """ses_settings uses a SETTING_KEYS whitelist. Any key written as a once-daily
    guard must be readable — otherwise guards never fire and jobs repeat every minute.
    This test scans ses.py for written guard keys and asserts they're either in the
    whitelist or read via get_setting() directly."""
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "ses.py")).read()
    written = set(re.findall(r"VALUES\('(last_[a-z_]+)'", src)) | set(re.findall(r"VALUES\('(stall_[a-z_]+)'", src))
    assert written, "no guard keys found — scan broken"
    keys_m = re.search(r"SETTING_KEYS\s*=\s*[\{\[](.*?)[\}\]]", src, re.S)
    whitelist = set(re.findall(r'"([a-z_0-9]+)"', keys_m.group(1)))
    failures = []
    for key in written:
        if key in whitelist:
            continue
        # not whitelisted — must be read back via get_setting(conn, "key")
        if f'get_setting(conn, "{key}")' not in src:
            failures.append(key)
    assert not failures, f"guard keys written but never read back: {failures} — B2 regression!"


# ---------- CAN-SPAM: postal address + opt-out present in send path ----------

def test_can_spam_postal_appended_every_send():
    """Postal address must be appended whenever missing — not only first-touch.
    Verifies the send_email logic does not gate on first_send anymore."""
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "ses.py")).read()
    m = re.search(r"def send_email\(.*?\n(.*?)(?:\n    html_body)", src, re.S)
    body = m.group(1)
    assert "apply_compliance_footer(" in body, "send_email does not apply the compliance footer"
    fm = re.search(r"def apply_compliance_footer\(.*?\n(.*?)(?=\ndef )", src, re.S)
    assert fm, "apply_compliance_footer missing"
    fbody = fm.group(1)
    assert 'if first_send' not in fbody, "footer still gated on first_send — follow-ups lack required address"
    assert "postal_address" in fbody and "unsubscribe" in fbody, "footer must handle postal + unsubscribe"


def test_can_spam_templates_have_optout_language():
    """FIRST-TOUCH (step-1) templates must carry inline opt-out language — best practice.
    Follow-up steps rely on the send-time footer appender (verified separately in
    test_can_spam_postal_appended_every_send + send_email's unsubscribe fallback) —
    repeating heavy footers in threaded bump emails degrades copy quality, so inline
    language is required only where the first impression happens."""
    db = os.environ.get("OUTREACH_DB", "")
    if not db or not os.path.exists(db):
        import pytest
        pytest.skip("no production DB available — run on server with OUTREACH_DB set")
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    if not _table_exists(conn, "templates"):
        conn.close()
        import pytest
        pytest.skip("no templates table")
    rows = conn.execute(
        """
        SELECT t.id, t.name, t.body FROM templates t
        JOIN sequence_steps ss ON ss.template_id = t.id
        WHERE t.active=1 AND ss.step_order <= 1
        GROUP BY t.id
        """
    ).fetchall() if _table_exists(conn, "sequence_steps") else conn.execute(
        "SELECT id, name, body FROM templates WHERE active=1 AND (name LIKE '%capacity question%' OR name LIKE '%money angle%' OR name LIKE '%New authority%')"
    ).fetchall()
    conn.close()
    missing = []
    for r in rows:
        body = (r["body"] or "").lower()
        if "unsubscribe" not in body and "no thanks" not in body and "opt out" not in body and "remove" not in body:
            missing.append((r["id"], r["name"]))
    assert not missing, f"first-touch templates missing inline opt-out: {missing}"


def _table_exists(conn, name):
    return conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()[0] > 0


# ---------- send-time suppression re-check exists ----------

def test_suppression_rechecked_at_send_time():
    """The queue processor must re-verify suppression after claiming a row."""
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "ses.py")).read()
    i = src.find("def process_send_queue")
    seg = src[i:i + 8000]
    assert "suppressed at send time" in seg, "no send-time suppression re-check — race window open"
    assert "do_not_contact" in seg, "do_not_contact not checked at send time"


# ---------- link-scanner protection ----------

def test_unsub_get_never_mutates_dec22():
    """Dec 22 operator decision (supersedes Dec 11, explicit written approval): GET/HEAD
    never change subscription state — the confirmation page shows one button; POST is the
    only mutation path; RFC 8058 one-click stays intact. Behavioral coverage:
    tests/test_unsubscribe_flow.py."""
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "ses.py")).read()
    i = src.find("def unsubscribe_get")
    j = src.find("\ndef ", i + 10)
    seg = src[i:j]
    assert "perform_unsubscribe(" not in seg.replace("record_unsub_link_visit", ""), \
        "GET must never perform the unsubscribe — scanner bots were false-unsubscribing carriers"
    assert "UNSUB_CONFIRM_PAGE" in seg, "GET must render the confirmation page"


# ---------- click redirect requires valid token ----------

def test_click_redirect_requires_valid_token():
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "ses.py")).read()
    i = src.find("def track_click")
    seg = src[i:i + 1500]
    assert "valid_token" in seg, "open redirect — fake tokens still redirect"


# ---------- WAL mode ----------

def test_sqlite_wal_and_busy_timeout():
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "outreach.py")).read()
    assert "journal_mode=WAL" in src, "WAL not enabled — lock contention under concurrent writes"
    assert "busy_timeout" in src, "no busy_timeout — writes fail fast under load"


def test_unsub_footer_link_not_nested_in_href():
    """Dec 11 regression: the esc_u replace ran AFTER the footer link was appended,
    rewriting the url inside the footer's own href → nested broken html that rendered
    as visible text 'unsubscribe">Unsubscribe' in every html email."""
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import app.ses as ses

    calls = {}

    class FakeSES:
        def send_email(self, **kw):
            calls["raw"] = kw["Content"]["Raw"]["Data"]
            return {"MessageId": "t1"}

    # self-contained (spec phase 18): suppression enforcement is orthogonal to this
    # html-structure test and requires a live db — disable it explicitly.
    unsub = "https://portal.truck-provider.com/api/unsub/TOKabc"
    settings = {"provider": "ses", "postal_address": "X, 1 Main St, IL",
                "sender_email": "s@truckprovider.com", "sender_name": "S"}
    acct = {"sender_email": "s@truckprovider.com", "sender_name": "S", "provider": "ses",
            "reply_to": "", "app_password": "", "smtp_username": "", "smtp_host": "", "smtp_port": 0}
    ses.send_email(FakeSES(), settings, "r@example.com", "hi", "hello there",
                   tracking_pixel_url="https://portal.truck-provider.com/api/track/open/x.gif",
                   unsubscribe_url=unsub, account=acct,
                   click_base="https://portal.truck-provider.com/api/click/TT",
                   enforce_suppression=False)
    import email
    m = email.message_from_string(calls["raw"].decode())
    html_part = None
    for part in m.walk():
        if part.get_content_type() == "text/html":
            html_part = part.get_payload(decode=True).decode()
    assert html_part is not None
    assert '<a href="<a href' not in html_part, "nested anchor regression"
    assert f'<a href="{unsub}">Unsubscribe</a>' in html_part
    # mid-body embedded unsubscribe url must also be a link, not raw text
    calls.clear()
    ses.send_email(FakeSES(), settings, "r@example.com", "hi",
                   "hello\n\nunsubscribe here: {{unsubscribe_url}}",
                   unsubscribe_url=unsub, account=acct,
                   click_base="https://portal.truck-provider.com/api/click/TT",
                   enforce_suppression=False)
    m2 = email.message_from_string(calls["raw"].decode())
    html2 = None
    for part in m2.walk():
        if part.get_content_type() == "text/html":
            html2 = part.get_payload(decode=True).decode()
    assert '<a href="<a href' not in html2
    assert "unsubscribe here: http" not in html2, "raw mid-body unsub url leaked"


def test_upload_security_controls():
    """dec 11 external-audit round: filename sanitization strips traversal/markup chars,
    extension whitelist enforced, magic bytes validated, dot param sanitized for fs use."""
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "onboarding_api.py")).read()
    assert "ALLOWED_DOC_EXTS" in src
    assert "DOC_MAGIC" in src, "magic-byte content validation missing"
    assert "safe_dot" in src, "dot param must be sanitized before filesystem use"
    assert "realpath" in src, "download path confinement missing"
    # audit signature must be (request, conn, action, detail)
    assert "_audit(request, conn," in src, "audit call must pass request first"


def test_audit_signature_correct_order():
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import inspect
    from app.outreach import _audit
    params = list(inspect.signature(_audit).parameters)
    assert params[0] == "request", f"_audit first param must be request, got {params}"


def test_followups_never_land_on_weekend():
    """operator directive dec 11: follow-up sequence steps land Mon-Fri only;
    weekend dates push forward to Monday. First touches may still flow on weekends."""
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from app.ses import weekday_only
    from datetime import date
    # saturday -> monday
    assert weekday_only(date(2026, 12, 12)).weekday() == 0  # sat dec 12 2026 -> mon dec 14
    assert weekday_only(date(2026, 12, 12)) == date(2026, 12, 14)
    # sunday -> monday
    assert weekday_only(date(2026, 12, 13)) == date(2026, 12, 14)
    # weekday unchanged
    assert weekday_only(date(2026, 12, 11)) == date(2026, 12, 11)  # friday stays friday
    assert weekday_only(date(2026, 12, 9)).weekday() == 2

def test_admin_gate_structure():
    """Role-based access: only primary admin (stan@) may change settings-class config.
    Non-admin workspace users keep full access to operational tabs."""
    src = open("app/ses.py", encoding="utf-8").read()
    # gate exists
    assert "def require_primary_admin" in src
    # applied to every settings-class write surface
    i = src.find('def generate_webhook_token')
    assert "require_primary_admin(request)" in src[i:i+200], "webhook-token ungated"
    i = src.find('def create_domain_identity')
    assert "require_primary_admin(request)" in src[i:i+200], "domain creation ungated"
    i = src.find('def upsert_sender_account')
    assert "require_primary_admin(request)" in src[i:i+200], "sender accounts ungated"
    i = src.find('def delete_sender_account')
    assert "require_primary_admin(request)" in src[i:i+200], "sender account delete ungated"
    # settings write path checks caller against primary_admin
    i = src.find("def write_ses_settings")
    seg = src[i:i+2500]
    assert "primary_admin" in seg and "403" in seg
    # the gate fails closed — a broken lookup must never silently allow
    j = src.find("def require_primary_admin")
    gseg = src[j:j+1200]
    assert "raise HTTPException(status_code=403" in gseg
    # role discovery endpoint exists for the UI
    assert '"/api/me"' in src and "is_admin" in src


def test_me_endpoint_returns_admin_flag():
    import app.ses as ses
    assert hasattr(ses, "api_me")

def test_send_time_suppression_is_authoritative():
    """stress-test finding dec 12: the send-time suppression check must use the same
    authoritative oracle as enqueue (is_blocked covers domain-kind entries + complaint
    history, which the ad-hoc check missed)."""
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find("suppressed_now = ")
    assert i > 0
    seg = src[i:i+600]
    assert "is_blocked(conn, rcpt)" in seg, "send-time check missing the authoritative suppression oracle"
    # is_blocked itself covers all three suppression channels
    j = src.find("def is_blocked")
    bseg = src[j:j+1500]
    assert "kind='domain'" in bseg or "kind=\"domain\"" in bseg or "kind" in bseg and "domain" in bseg
    assert "complained_at IS NOT NULL" in bseg
    # fail-closed on lookup errors
    assert "return True" in bseg

