import sqlite3
from datetime import datetime

import app.clock as clock
import app.ses as ses
from app.outreach import init_outreach_db


def _env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(tmp_path / "fmcsa.db"))
    init_outreach_db()
    conn = sqlite3.connect(str(odb))
    conn.row_factory = sqlite3.Row
    ses.ensure_sender_accounts(conn, {})
    conn.commit()
    conn.close()
    return str(odb)


def _db(odb):
    conn = sqlite3.connect(odb)
    conn.row_factory = sqlite3.Row
    ses.ensure_sender_accounts(conn, {})
    return conn


def _add_sender(conn, *, sid, email, daily_limit=200, warmup=1, ramp_start="2026-01-01", created_at="2026-01-01T00:00:00Z", enabled=1, provider="ses"):
    conn.execute(
        """INSERT INTO sender_accounts
           (id,label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,warmup_enabled,ramp_start,provider,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, f"S{sid}", email, "S", email, "pw", "", daily_limit, enabled, warmup, ramp_start, provider, created_at),
    )
    conn.commit()


def test_ramp_day_boundaries_match_implemented_schedule(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        # now_utc().date() drives ramp day count.
        clock.clock_override = datetime(2026, 1, 10, 12, 0, 0)
        base = {"daily_limit": 500, "warmup_enabled": 1, "created_at": "2026-01-01"}
        # Implemented schedule: min(limit, 8 + max(0, days)*4)
        cases = {
            "2026-01-10": 8,   # day 0 (created today)
            "2026-01-09": 12,  # day 1
            "2026-01-08": 16,  # day 2
            "2026-01-03": 36,  # day 7 (boundary before cap-hit zone)
            "2026-01-02": 40,  # day 8 (exactly hits common 40 limit in next assertion)
            "2026-01-01": 44,  # day 9
        }
        for ramp_start, expected in cases.items():
            acct = dict(base, ramp_start=ramp_start)
            assert ses.effective_daily_cap(acct) == expected

        # Boundary against account daily_limit (the per-account hard ceiling).
        assert ses.effective_daily_cap({"daily_limit": 40, "warmup_enabled": 1, "ramp_start": "2026-01-03", "created_at": "2026-01-01"}) == 36  # day 7 under cap
        assert ses.effective_daily_cap({"daily_limit": 40, "warmup_enabled": 1, "ramp_start": "2026-01-02", "created_at": "2026-01-01"}) == 40  # day 8 exactly at cap
        assert ses.effective_daily_cap({"daily_limit": 40, "warmup_enabled": 1, "ramp_start": "2026-01-01", "created_at": "2026-01-01"}) == 40  # day 9 would be 44, clamped

        # Missing ramp_start falls back to created_at.
        assert ses.effective_daily_cap({"daily_limit": 200, "warmup_enabled": 1, "ramp_start": "", "created_at": "2026-01-09T00:00:00Z"}) == 12
    finally:
        clock.clock_override = old


def test_workspace_global_cap_conflicts_with_per_account_warmup_caps(tmp_path, monkeypatch):
    """Pin real conflict resolution: per-account cap is min(limit, warmup). Workspace/global daily_limit
    bounds the SUM of per-account effective caps; it does NOT raise a per-account cap."""
    odb = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 10, 12, 0, 0)  # day 9 => warmup formula 44
        conn = _db(odb)
        # Two enabled senders: warmup formula gives 44 each, but account limits differ.
        _add_sender(conn, sid=1, email="a@example.com", daily_limit=40, warmup=1, ramp_start="2026-01-01")  # eff 40
        _add_sender(conn, sid=2, email="b@example.com", daily_limit=200, warmup=1, ramp_start="2026-01-01") # eff 44
        conn.commit()

        # Per-account caps are computed independently (account limit wins per sender).
        rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM sender_accounts ORDER BY id").fetchall()}
        assert ses.effective_daily_cap(rows[1]) == 40
        assert ses.effective_daily_cap(rows[2]) == 44

        # Workspace/global cap lower than sum (84) => global wins for budget.
        assert ses.daily_send_budget(conn, {"daily_limit": "50"}) == 50
        # Workspace/global cap higher than sum => sum of per-account caps wins.
        assert ses.daily_send_budget(conn, {"daily_limit": "9999"}) == 84
        # Global cap equal to sum => sum.
        assert ses.daily_send_budget(conn, {"daily_limit": "84"}) == 84
        # Global cap zero => zero even though accounts have capacity.
        assert ses.daily_send_budget(conn, {"daily_limit": "0"}) == 0

        # A single sender cannot exceed its own account limit even if global is huge.
        conn2 = _db(odb)
        conn2.execute("UPDATE sender_accounts SET enabled=0 WHERE id=2")
        conn2.commit()
        assert ses.daily_send_budget(conn2, {"daily_limit": "9999"}) == 40
        conn.close(); conn2.close()
    finally:
        clock.clock_override = old


def test_ramp_start_reset_behavior_via_upsert_api(tmp_path, monkeypatch):
    """Pin real ramp_start triggers: upsert sets ramp_start only on INSERT (always ts[:10])
    or on UPDATE when warmup_enabled is truthy AND existing ramp_start is NULL/empty.
    It does NOT reset/clear when warmup is disabled, and does NOT overwrite an existing ramp_start."""
    odb = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 10, 12, 0, 0)
        conn = _db(odb)

        # INSERT path: ramp_start is set to ts[:10] (2026-01-10) regardless of warmup flag.
        ses.upsert_sender_account.__wrapped__  # just ensure it exists
    except Exception:
        pass
    finally:
        clock.clock_override = old

    # Use FastAPI router function through a lightweight request stub.
    from types import SimpleNamespace
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 10, 12, 0, 0)

        class Req:
            headers = {}

        # Bypass admin auth for direct call.
        monkeypatch.setattr(ses, "require_primary_admin", lambda request: None)

        # INSERT: warmup enabled -> ramp_start set.
        ses.upsert_sender_account(Req(), {"sender_email": "a@example.com", "warmup_enabled": True, "daily_limit": 40, "app_password": "pw"})
        conn = _db(odb)
        row = conn.execute("SELECT * FROM sender_accounts WHERE sender_email='a@example.com'").fetchone()
        assert row["ramp_start"] == "2026-01-10"
        aid = row["id"]

        # UPDATE with existing ramp_start: must NOT overwrite.
        clock.clock_override = datetime(2026, 2, 1, 12, 0, 0)
        ses.upsert_sender_account(Req(), {"id": aid, "sender_email": "a@example.com", "warmup_enabled": True, "daily_limit": 40})
        row = conn.execute("SELECT * FROM sender_accounts WHERE id=?", (aid,)).fetchone()
        assert row["ramp_start"] == "2026-01-10"

        # UPDATE disabling warmup does NOT clear ramp_start.
        ses.upsert_sender_account(Req(), {"id": aid, "sender_email": "a@example.com", "warmup_enabled": False, "daily_limit": 40})
        row = conn.execute("SELECT * FROM sender_accounts WHERE id=?", (aid,)).fetchone()
        assert row["warmup_enabled"] == 0
        assert row["ramp_start"] == "2026-01-10"

        # UPDATE re-enabling warmup when ramp_start is already set: still no reset.
        clock.clock_override = datetime(2026, 3, 1, 12, 0, 0)
        ses.upsert_sender_account(Req(), {"id": aid, "sender_email": "a@example.com", "warmup_enabled": True, "daily_limit": 40})
        row = conn.execute("SELECT * FROM sender_accounts WHERE id=?", (aid,)).fetchone()
        assert row["warmup_enabled"] == 1
        assert row["ramp_start"] == "2026-01-10"

        # But if ramp_start is empty/NULL and warmup enabled on UPDATE, it gets set.
        conn.execute("UPDATE sender_accounts SET ramp_start='' WHERE id=?", (aid,))
        conn.commit()
        ses.upsert_sender_account(Req(), {"id": aid, "sender_email": "a@example.com", "warmup_enabled": True, "daily_limit": 40})
        row = conn.execute("SELECT * FROM sender_accounts WHERE id=?", (aid,)).fetchone()
        assert row["ramp_start"] == "2026-03-01"

        # INSERT with warmup disabled still stores ramp_start=ts[:10] per implementation.
        clock.clock_override = datetime(2026, 4, 1, 12, 0, 0)
        ses.upsert_sender_account(Req(), {"sender_email": "b@example.com", "warmup_enabled": False, "daily_limit": 40, "app_password": "pw"})
        rowb = conn.execute("SELECT * FROM sender_accounts WHERE sender_email='b@example.com'").fetchone()
        assert rowb["warmup_enabled"] == 0
        assert rowb["ramp_start"] == "2026-04-01"
        conn.close()
    finally:
        clock.clock_override = old
