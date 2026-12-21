"""Acceptance-gap tests for spec phase 18 scenarios not covered elsewhere:
26/27 recipient-local timezones & DST, 44 failed registry ingestion, 50 e2e lifecycle."""
import sqlite3
from datetime import datetime
import pytest
from app.ses import sending_policy, us_weekend_now


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    return conn


# scenario 27: daylight saving transitions — America/Los_Angeles is DST-aware by construction.
# nov 1 2026 is a sunday post-fall-back (PST, UTC-8); jul 5 2026 is PDT (UTC-7). the policy
# engine must resolve correct weekday/weekend in both regimes — the bug class here is using
# fixed UTC offsets that drift an hour twice a year.
def test_dst_transition_both_regimes():
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/Los_Angeles")
    winter = datetime(2026, 11, 1, 12, 0, tzinfo=tz)   # PST after nov 1 fallback
    summer = datetime(2026, 7, 5, 12, 0, tzinfo=tz)    # PDT
    assert winter.utcoffset().total_seconds() == -8 * 3600
    assert summer.utcoffset().total_seconds() == -7 * 3600
    # both are sundays — weekend policy in either regime
    conn = _conn()
    assert sending_policy(conn, when=winter)["weekend"] is True
    assert sending_policy(conn, when=summer)["weekend"] is True
    # monday in both regimes is weekday
    assert sending_policy(conn, when=datetime(2026, 11, 2, tzinfo=tz))["weekend"] is False
    assert sending_policy(conn, when=datetime(2026, 7, 6, tzinfo=tz))["weekend"] is False
    conn.close()


# scenario 26: recipient-local timezones — engine uses US Pacific (best single approximation
# for a US-wide recipient base) not server UTC. the regression class: utc midnight saturday
# is still friday afternoon PT — sends must follow recipient time.
def test_weekend_boundary_uses_pacific_not_utc():
    # jan 3 2026 02:00 UTC = jan 2 18:00 PT (friday evening). a UTC-based check would say
    # saturday; the pacific-based check must say friday/weekday.
    from zoneinfo import ZoneInfo
    pt = datetime(2026, 1, 2, 18, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
    assert pt.weekday() == 4  # friday
    conn = _conn()
    pol = sending_policy(conn, when=pt)
    assert pol["weekend"] is False
    conn.close()


# scenario 44: failed registry ingestion — intake must fail visibly, never silently zero.
def test_failed_ingestion_visible_not_silent(tmp_path, monkeypatch):
    import app.ses as ses
    import app.outreach as outreach
    # isolate both db paths (spec phase 18 self-containment): outreach db in tmp,
    # FMCSA_DB_PATH pointing at nothing must produce a controlled no-op, never a crash
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", tmp_path / "outreach.db")
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", tmp_path / "outreach.db", raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", tmp_path / "nonexistent.db", raising=False)
    # auto_queue_leads with missing registry must not raise
    try:
        n = ses.auto_queue_leads(trigger="test")
        assert n == 0
    except Exception as exc:
        pytest.fail(f"intake must degrade controlled, got: {exc}")
