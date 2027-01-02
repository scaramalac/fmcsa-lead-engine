"""First-touch deliverability link policy (operator directive Dec 31, all campaigns):
first-touch emails never carry tracked/redirected links — click_base is blanked at the
shared submission primitive regardless of what the caller passed; follow-ups keep
click tracking. Pins the universal chokepoint so no future campaign path can bypass it."""
import pytest
from test_lifecycle_e2e import env  # noqa: F401

import app.ses as ses_mod


def _submit(env, monkeypatch, *, first_touch, click_base):
    s = env["ses"]
    conn = s.connect()
    s._ensure_schema(conn)
    captured = {}

    def spy(client, settings, recipient, subject, body, tracking_pixel_url="", unsubscribe_url="",
            account=None, click_base="", first_send=False, extra_headers=None, enforce_suppression=True):
        captured["click_base"] = click_base
        return "mid-test"

    monkeypatch.setattr(ses_mod, "send_email", spy, raising=False)
    acct_cols = {r[1] for r in conn.execute("PRAGMA table_info(sender_accounts)").fetchall()}
    if "workspace_id" not in acct_cols:
        conn.execute("ALTER TABLE sender_accounts ADD COLUMN workspace_id INTEGER")
    if "app_password" not in acct_cols:
        conn.execute("ALTER TABLE sender_accounts ADD COLUMN app_password TEXT")
    conn.execute(
        "INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,app_password,workspace_id) VALUES('lt','lt@x.com','LT',2000,1,'2026-01-01',0,'pw',1)"
    )
    # CAN-SPAM preflight is correctly fail-closed: a valid test needs postal configured
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('postal_address','123 Test St, Chicago IL 60607','2026-01-01')")
    conn.commit()
    settings = s.ses_settings(conn)
    acct = s.pick_sender_account(conn, settings)
    assert acct is not None, "fixture must have an enabled sender account"
    try:
        s.execute_authorized_submission(
            conn, settings, None, recipient="c@x.com", subject="hi",
            body='see <a href="https://truck-provider.com/x">link</a><br>123 Test St, Chicago IL 60607<br><a href="https://portal.truck-provider.com/api/unsub/tok">unsubscribe</a>', dot_number="A1",
            is_first_touch=first_touch, account_dict=acct, click_base=click_base, unsub_url="https://portal.truck-provider.com/api/unsub/tok",
        )
    except Exception:
        pass  # provider noise irrelevant — the capture is the assertion surface
    finally:
        conn.close()
    return captured


def test_first_touch_blanks_click_base_even_when_caller_passes_one(env, monkeypatch):
    captured = _submit(env, monkeypatch, first_touch=True,
                       click_base="https://portal.truck-provider.com/api/click/tok")
    assert captured.get("click_base") == "", f"first touch kept tracked links: {captured.get('click_base')!r}"


def test_followup_keeps_click_tracking(env, monkeypatch):
    # pin the business clock to a wednesday afternoon LA — the follow-up/day-policy gate is
    # calendar-dependent (weekend follow-ups are disabled by operator policy) and this test
    # must not become a weekend-only failure.
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo as _ZI
    import app.clock as _clock
    monkeypatch.setattr(_clock, "clock_override", _dt(2026, 12, 30, 20, 0))  # wed noon LA
    captured = _submit(env, monkeypatch, first_touch=False,
                       click_base="https://portal.truck-provider.com/api/click/tok")
    assert captured.get("click_base") == "https://portal.truck-provider.com/api/click/tok"


def test_empty_click_base_never_rewrites_links():
    body = '<p>see <a href="https://truck-provider.com/x">link</a></p>'
    out = ses_mod.rewrite_links_for_click_tracking(body, "")
    assert out == body  # no click_base, no rewriting — bare link preserved as-is
