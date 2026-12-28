"""Send-window / quiet-hours / timezone compliance proofs (real behavior, test-only).

Pins (offline, monkeypatched clock + synthetic fixtures):
- 7am-7pm America/Chicago send window: dispatch never sends outside window.
  Boundaries at exactly 07:00:00 and 19:00:00 CT, plus DST spring-forward/fall-back.
- Weekend policy behavior on Sat/Sun CT for first-touches vs follow-ups (pinned to
  implemented policy: weekends allow first-touch, block follow-ups by default).
- Next-follow-up / scheduling: 18:59 CT is inside window (dispatch allowed); any
  deferral/reschedule lands inside next legal window (never dead hours). Next
  follow-up date computation uses weekday_only (pushes weekend to Monday).
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from test_lifecycle_e2e import env  # noqa: F401

CT = ZoneInfo("America/Chicago")


def _utc(y, m, d, hh, mm, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=timezone.utc)


def _set_clock(monkeypatch, ses_mod, dt_utc):
    import app.clock as clock_mod
    monkeypatch.setattr(clock_mod, "now_utc", lambda: dt_utc)
    monkeypatch.setattr(ses_mod, "now_iso", lambda: dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"))


def _set_window(s, db, **overrides):
    base = {
        "sender_email": "t@x.com",
        "sender_name": "T",
        "provider": "ses",
        "postal_address": "123 Test St",
        "public_base_url": "https://example.org",
        "send_window_start": "07:00",
        "send_window_end": "19:00",
        "send_weekdays_only": "0",
        "sched_we_first_touch": "1",
        "sched_we_followup": "0",
        "sched_wd_first_touch": "1",
        "sched_wd_followup": "1",
        "daily_limit": "500",
    }
    base.update(overrides)
    s.save_settings(base)
    # make fixture sender account pickable under ses provider
    db.execute("UPDATE sender_accounts SET provider='ses', sender_email=COALESCE(NULLIF(sender_email,''),'t@x.com')")
    db.commit()


def _patch_dispatch(s, monkeypatch, calls):
    class Provider:
        def send_email(self, **kw):
            calls.append(kw["Destination"]["ToAddresses"][0])
            return {"MessageId": f"fake-{len(calls)}"}

    monkeypatch.setattr(s, "mail_client", lambda *a, **k: Provider())
    monkeypatch.setattr(s, "ses_client", lambda *a, **k: Provider())
    monkeypatch.setattr(s, "validate_domain_for_sending", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(s, "recipient_valid", lambda *a, **k: True)
    monkeypatch.setattr(s, "verify_mailbox", lambda *a, **k: "valid")
    monkeypatch.setattr(s, "domain_dead_no_mx", lambda *a, **k: False)
    monkeypatch.setattr(s, "is_blocked", lambda *a, **k: False)
    monkeypatch.setattr(s, "is_filing_agent", lambda *a, **k: False)
    if hasattr(s, "suppression_reason"):
        monkeypatch.setattr(s, "suppression_reason", lambda *a, **k: None)
    monkeypatch.setattr(s, "shared_carrier_count", lambda *a, **k: 0)
    # isolate window/policy behavior from pacing/budget noise
    monkeypatch.setattr(s, "sent_today", lambda *a, **k: 0)
    monkeypatch.setattr(s, "sends_this_hour", lambda *a, **k: 0)
    monkeypatch.setattr(s, "hour_pace_allowance", lambda *a, **k: 999)
    monkeypatch.setattr(s, "hourly_send_budget", lambda *a, **k: 999)
    monkeypatch.setattr(s, "daily_send_budget", lambda *a, **k: 999)
    monkeypatch.setattr(s, "parse_daily_limit", lambda *a, **k: 999)


def _queue_one(s, db, *, step_order=1, scheduled_at="2001-01-01T00:00:00Z", dot="A1"):
    db.execute("DELETE FROM send_queue")
    cols = {r[1] for r in db.execute("PRAGMA table_info(send_queue)").fetchall()}
    base = {
        "dot_number": dot, "template_id": 1, "sequence_id": 1, "step_order": step_order,
        "recipient": "a1@x.com", "subject": "s", "body": "b", "status": "pending",
        "scheduled_at": scheduled_at, "attempts": 0, "error": "",
        "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
        "logical_id": f"lid-{dot}-{step_order}-w",
    }
    keys = [k for k in base if k in cols]
    db.execute(f"INSERT INTO send_queue({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", [base[k] for k in keys])
    db.commit()


def _q(db):
    return db.execute("SELECT status, scheduled_at, error FROM send_queue ORDER BY id DESC LIMIT 1").fetchone()


# -------- 1) 7am-7pm America/Chicago: boundaries + DST --------

def test_dispatch_at_exact_07_00_00_ct_sends(env, monkeypatch):
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    _queue_one(s, db)
    _set_clock(monkeypatch, s, _utc(2026, 6, 1, 12, 0, 0))  # 07:00:00 CDT
    out = s.process_send_queue(1)
    row = _q(db); db.close()
    assert row["status"] == "sent"
    assert calls == ["a1@x.com"]
    assert out["items"][0]["status"] == "sent"


def test_dispatch_at_exact_19_00_00_ct_sends(env, monkeypatch):
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    _queue_one(s, db)
    _set_clock(monkeypatch, s, _utc(2026, 6, 2, 0, 0, 0))  # 19:00:00 CDT
    s.process_send_queue(1)
    row = _q(db); db.close()
    assert row["status"] == "sent"
    assert calls == ["a1@x.com"]


def test_dispatch_at_06_59_59_ct_defers(env, monkeypatch):
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    _queue_one(s, db)
    _set_clock(monkeypatch, s, _utc(2026, 6, 1, 11, 59, 59))  # 06:59:59 CDT
    out = s.process_send_queue(1)
    row = _q(db); db.close()
    assert calls == []
    assert row["status"] == "pending"
    assert row["error"] == ""
    assert out["items"][0]["status"] == "deferred"
    assert out["items"][0]["reason"] == "recipient-local window"
    assert row["scheduled_at"] == "2026-06-01T12:00:00Z"  # next 07:00:00 CDT


def test_dispatch_at_19_00_01_ct_defers_to_next_day(env, monkeypatch):
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    _queue_one(s, db)
    _set_clock(monkeypatch, s, _utc(2026, 6, 2, 0, 0, 1))  # 19:00:01 CDT
    out = s.process_send_queue(1)
    row = _q(db); db.close()
    assert calls == []
    assert row["status"] == "pending"
    assert out["items"][0]["status"] == "deferred"
    assert row["scheduled_at"] == "2026-06-02T12:00:00Z"  # next day 07:00:00 CDT


def test_dst_spring_forward_2026_03_08_07_00_cdt_sends(env, monkeypatch):
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    _queue_one(s, db)
    # spring forward: 2026-03-08 02:00 CT jumps to 03:00 CDT (UTC-5). 07:00 CDT == 12:00 UTC.
    _set_clock(monkeypatch, s, _utc(2026, 3, 8, 12, 0, 0))
    s.process_send_queue(1)
    row = _q(db); db.close()
    assert row["status"] == "sent"
    assert calls == ["a1@x.com"]


def test_dst_spring_forward_2026_03_08_06_59_cdt_defers(env, monkeypatch):
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    _queue_one(s, db)
    _set_clock(monkeypatch, s, _utc(2026, 3, 8, 11, 59, 0))  # 06:59 CDT
    s.process_send_queue(1)
    row = _q(db); db.close()
    assert calls == []
    assert row["status"] == "pending"
    assert row["scheduled_at"] == "2026-03-08T12:00:00Z"  # 07:00 CDT


def test_dst_fall_back_2026_11_01_07_00_cst_sends(env, monkeypatch):
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    _queue_one(s, db)
    # fall back: 2026-11-01 02:00 CDT falls back to 01:00 CST (UTC-6). 07:00 CST == 13:00 UTC.
    _set_clock(monkeypatch, s, _utc(2026, 11, 1, 13, 0, 0))
    s.process_send_queue(1)
    row = _q(db); db.close()
    assert row["status"] == "sent"
    assert calls == ["a1@x.com"]


def test_dst_fall_back_2026_11_01_06_59_cst_defers(env, monkeypatch):
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    _queue_one(s, db)
    _set_clock(monkeypatch, s, _utc(2026, 11, 1, 12, 59, 0))  # 06:59 CST
    s.process_send_queue(1)
    row = _q(db); db.close()
    assert calls == []
    assert row["status"] == "pending"
    assert row["scheduled_at"] == "2026-11-01T13:00:00Z"  # 07:00 CST


# -------- 2) Weekend policy Sat/Sun CT for first-touches vs follow-ups --------

def test_weekend_first_touch_allowed_followup_blocked_on_saturday_ct(env, monkeypatch):
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    # 2026-06-06 Saturday 12:00 CT (CDT) == 17:00 UTC
    _set_clock(monkeypatch, s, _utc(2026, 6, 6, 17, 0, 0))

    _queue_one(s, db, step_order=1)  # first touch
    out = s.process_send_queue(1)
    row = _q(db)
    assert row["status"] == "sent"
    assert calls == ["a1@x.com"]
    assert out["items"][0]["status"] == "sent"

    _queue_one(s, db, step_order=2)  # follow-up
    out2 = s.process_send_queue(1)
    row2 = _q(db); db.close()
    assert calls == ["a1@x.com"]  # no second send
    assert row2["status"] == "pending"
    assert out2["items"][0]["status"] == "deferred"
    assert out2["items"][0]["reason"].startswith("day_policy_followup")


def test_weekend_first_touch_allowed_followup_blocked_on_sunday_ct(env, monkeypatch):
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    # 2026-06-07 Sunday 12:00 CT == 17:00 UTC
    _set_clock(monkeypatch, s, _utc(2026, 6, 7, 17, 0, 0))

    _queue_one(s, db, step_order=1)
    s.process_send_queue(1)
    row = _q(db)
    assert row["status"] == "sent"
    assert calls == ["a1@x.com"]

    _queue_one(s, db, step_order=2)
    out2 = s.process_send_queue(1)
    row2 = _q(db); db.close()
    assert calls == ["a1@x.com"]
    assert row2["status"] == "pending"
    assert out2["items"][0]["reason"].startswith("day_policy_followup")


def test_sending_policy_pins_sat_sun_default_first_touch_on_followup_off(env):
    s = env["ses"]
    db = s.connect()
    s.save_settings({
        "sched_we_first_touch": "1", "sched_we_followup": "0",
        "sched_wd_first_touch": "1", "sched_wd_followup": "1",
    })
    sat = s.sending_policy(db, when=datetime(2026, 6, 6, 12, 0, 0, tzinfo=ZoneInfo("America/Los_Angeles")))
    sun = s.sending_policy(db, when=datetime(2026, 6, 7, 12, 0, 0, tzinfo=ZoneInfo("America/Los_Angeles")))
    db.close()
    assert sat["weekend"] is True and sat["day"] == "sat" and sat["first_touch"] is True and sat["followup"] is False
    assert sun["weekend"] is True and sun["day"] == "sun" and sun["first_touch"] is True and sun["followup"] is False


# -------- 3) next-follow-up scheduling / no dead hours --------

def test_send_at_18_59_00_ct_is_inside_window_and_dispatches(env, monkeypatch):
    """18:59:00 CT is inside 07:00-19:00 window (<= end) so dispatch is allowed."""
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    _queue_one(s, db, step_order=1)
    _set_clock(monkeypatch, s, _utc(2026, 6, 1, 23, 59, 0))  # 18:59:00 CDT
    out = s.process_send_queue(1)
    row = _q(db); db.close()
    assert row["status"] == "sent"
    assert calls == ["a1@x.com"]
    assert out["items"][0]["status"] == "sent"


def test_outside_window_deferral_schedules_next_step_inside_next_legal_window(env, monkeypatch):
    """When dispatch occurs outside window (e.g. 18:59 CT send attempt deferred at 19:00:01),
    reschedule lands at next legal window start (07:00 CT), never in dead hours."""
    s = env["ses"]
    db = s.connect(); _set_window(s, db)
    calls = []; _patch_dispatch(s, monkeypatch, calls)
    _queue_one(s, db, step_order=1)
    _set_clock(monkeypatch, s, _utc(2026, 6, 2, 0, 0, 1))  # 19:00:01 CDT (just outside)
    out = s.process_send_queue(1)
    row = _q(db); db.close()
    assert calls == []
    assert row["status"] == "pending"
    assert out["items"][0]["reason"] == "recipient-local window"
    # next legal window: 2026-06-02 07:00:00 CT == 12:00:00 UTC
    assert row["scheduled_at"] == "2026-06-02T12:00:00Z"
    next_ct = datetime.strptime(row["scheduled_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(CT)
    assert (next_ct.hour, next_ct.minute, next_ct.second) == (7, 0, 0)
    assert 7 <= next_ct.hour < 19 or (next_ct.hour == 19 and next_ct.minute == 0 and next_ct.second == 0)


def test_next_follow_up_date_computation_pushes_weekend_to_monday(env):
    """Pin actual next_follow_up date helper: weekday_only() pushes Sat/Sun to Monday."""
    s = env["ses"]
    import datetime as _dt
    # Friday + 1 day => Saturday => Monday
    fri = _dt.date(2026, 6, 5)
    assert s.weekday_only(fri + _dt.timedelta(days=1)).isoformat() == "2026-06-08"
    # Sunday => Monday
    assert s.weekday_only(_dt.date(2026, 6, 7)).isoformat() == "2026-06-08"
    # Tuesday stays
    assert s.weekday_only(_dt.date(2026, 6, 9)).isoformat() == "2026-06-09"
