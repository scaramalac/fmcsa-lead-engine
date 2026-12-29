"""Time/timezone correctness proofs for first-touch share accounting.

Pins the documented semantics of business_day_bounds_utc() and the share/deficit
counting in next_claimable_id() (app/ses.py):
- bounds are [start, end) in America/Chicago local time, converted independently to UTC
- rows with updated_at just before/after the boundary fall into the correct business day
- a row exactly at the start boundary is counted in that day; exactly at end is not
- deficit evaluation is deterministic under a pinned clock (app.clock.clock_override) and
  independent of host timezone (host tz never consulted; bounds derived from explicit
  ZoneInfo("America/Chicago") + UTC clock)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from test_lifecycle_e2e import env  # noqa: F401 - temp-DB fixture


def _seed_link(db, campaign_id, workspace_id):
    cols = [r[1] for r in db.execute("PRAGMA table_info(campaign_workspace_link)").fetchall()]
    base = {"campaign_id": campaign_id, "workspace_id": workspace_id, "lifecycle": "active",
            "sending_enabled": 1, "auto_enroll_enabled": 0}
    if "created_at" in cols:
        base["created_at"] = "2001-01-01T00:00:00Z"
    if "updated_at" in cols:
        base["updated_at"] = "2001-01-01T00:00:00Z"
    keys = [k for k in base if k in cols]
    db.execute(
        f"INSERT INTO campaign_workspace_link({','.join(keys)}) VALUES({','.join('?' for _ in keys)})",
        [base[k] for k in keys],
    )


def _qrow(db, dot, campaign_id, status="pending", step_order=1, scheduled="2001-01-01T00:00:00Z", updated=None, recipient=None):
    cols = [r[1] for r in db.execute("PRAGMA table_info(send_queue)").fetchall()]
    base = {"dot_number": dot, "template_id": 1, "sequence_id": 1, "step_order": step_order,
            "recipient": recipient or f"{dot}@example.com", "subject": "s", "body": "b",
            "status": status, "scheduled_at": scheduled, "attempts": 0, "error": "",
            "created_at": "2001-01-01T00:00:00Z", "updated_at": updated or "2001-01-01T00:00:00Z",
            "logical_id": f"l-{dot}-{step_order}-{status}-{updated}", "campaign_id": campaign_id}
    keys = [k for k in base if k in cols]
    cur = db.execute(
        f"INSERT INTO send_queue({','.join(keys)}) VALUES({','.join('?' for _ in keys)})",
        [base[k] for k in keys],
    )
    return int(cur.lastrowid)


@pytest.fixture()
def qseed(env):
    s = env["ses"]
    db = s.connect()
    from app.workspaces import ensure_workspace_schema
    ensure_workspace_schema(db)
    # pin share to 0.5 (default) explicitly for determinism
    db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('first_touch_share','0.5','2026-01-01T00:00:00Z')")
    db.commit()
    yield s, db
    db.close()


def _set_clock(s, dt_utc):
    import app.clock as clock_mod
    clock_mod.clock_override = dt_utc
    # next_claimable_id receives ts_now separately (used for scheduled_at<=ts_now); keep it consistent
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _clear_clock():
    import app.clock as clock_mod
    clock_mod.clock_override = None
def test_business_day_bounds_utc_chicago_cst_boundary(qseed):
    """2026-01-15 in America/Chicago is CST (UTC-6): local midnight -> 06:00:00Z start, next midnight -> 06:00:00Z end."""
    s, db = qseed
    try:
        # mid-day in Chicago CST = 18:00Z
        ts_now = _set_clock(s, datetime(2026, 1, 15, 18, 0, 0, tzinfo=timezone.utc))
        start, end = s.business_day_bounds_utc()
        assert start == "2026-01-15T06:00:00Z"
        assert end == "2026-01-16T06:00:00Z"
        # bounds are independent of the ts_now arg to next_claimable_id (it uses clock)
        _ = ts_now
    finally:
        _clear_clock()


def test_boundary_rows_counted_in_correct_day(qseed):
    """Rows just before start are yesterday; at start and just before end are today; at end is next day.

    Counting query semantics (next_claimable_id): status='sent' AND updated_at >= day_start AND updated_at < day_end.
    """
    s, db = qseed
    try:
        ts_now = _set_clock(s, datetime(2026, 1, 15, 18, 0, 0, tzinfo=timezone.utc))  # CST mid-day
        start, end = s.business_day_bounds_utc()
        assert (start, end) == ("2026-01-15T06:00:00Z", "2026-01-16T06:00:00Z")

        _seed_link(db, 101, 10)
        _seed_link(db, 102, 20)

        # yesterday (just before start) - must NOT count toward today's total
        _qrow(db, "y1", 101, status="sent", step_order=2, updated="2026-01-15T05:59:59Z")
        # exactly at start - MUST count (>= start)
        _qrow(db, "s0", 101, status="sent", step_order=2, updated="2026-01-15T06:00:00Z")
        # just before end - MUST count (< end)
        _qrow(db, "s1", 101, status="sent", step_order=2, updated="2026-01-16T05:59:59Z")
        # exactly at end - must NOT count (< end is exclusive)
        _qrow(db, "n0", 101, status="sent", step_order=2, updated="2026-01-16T06:00:00Z")
        db.commit()

        row = db.execute(
            "SELECT count(*) total, sum(case when step_order=1 then 1 else 0 end) ft FROM send_queue WHERE status='sent' AND updated_at>=? AND updated_at<?",
            (start, end),
        ).fetchone()
        assert int(row["total"]) == 2  # s0 + s1 only
        assert int(row["ft"]) == 0

        # tie across workspaces: ws10 has 2 today sends, ws20 has 0 -> ws20 wins
        a = _qrow(db, "dueA", 101, status="pending", step_order=2)
        b = _qrow(db, "dueB", 102, status="pending", step_order=2)
        db.commit()
        picked = s.next_claimable_id(db, ts_now)
        assert picked == b
        _ = a
    finally:
        _clear_clock()


def test_exact_boundary_instant_assigned_to_start_day(qseed):
    """A row whose updated_at is exactly at the boundary instant is in the day that starts at that instant (inclusive start)."""
    s, db = qseed
    try:
        ts_now = _set_clock(s, datetime(2026, 1, 15, 18, 0, 0, tzinfo=timezone.utc))
        start, end = s.business_day_bounds_utc()

        _seed_link(db, 101, 10)
        _seed_link(db, 102, 20)
        # exactly at start: counts for today
        _qrow(db, "boundary", 101, status="sent", step_order=2, updated=start)
        # exactly at end: belongs to next day, not today
        _qrow(db, "nextboundary", 101, status="sent", step_order=2, updated=end)
        db.commit()

        row = db.execute(
            "SELECT count(*) FROM send_queue WHERE status='sent' AND updated_at>=? AND updated_at<?",
            (start, end),
        ).fetchone()
        assert int(row[0]) == 1
    finally:
        _clear_clock()


def test_first_touch_deficit_respects_business_day_boundary(qseed):
    """Deficit uses only today's (Chicago) sent rows. A follow-up sent yesterday doesn't satisfy today's count; a first-touch sent yesterday doesn't fill today's share."""
    s, db = qseed
    try:
        ts_now = _set_clock(s, datetime(2026, 1, 15, 18, 0, 0, tzinfo=timezone.utc))
        start, end = s.business_day_bounds_utc()
        _seed_link(db, 101, 10)
        # yesterday: 1 FT + 1 FU (would be 50% if counted) - must be ignored
        _qrow(db, "y_ft", 101, status="sent", step_order=1, updated="2026-01-15T05:59:59Z")
        _qrow(db, "y_fu", 101, status="sent", step_order=2, updated="2026-01-15T05:59:50Z")
        # today: 1 follow-up only => total=1, ft=0, ratio 0 < 0.5 => deficit
        _qrow(db, "t_fu", 101, status="sent", step_order=2, updated="2026-01-15T06:00:00Z")
        db.commit()

        row = db.execute(
            "SELECT count(*) total, sum(case when step_order=1 then 1 else 0 end) ft FROM send_queue WHERE status='sent' AND updated_at>=? AND updated_at<?",
            (start, end),
        ).fetchone()
        assert (int(row["total"]), int(row["ft"])) == (1, 0)

        ft = _qrow(db, "ft_due", 101, status="pending", step_order=1)
        fu = _qrow(db, "fu_due", 101, status="pending", step_order=2)
        db.commit()
        picked = s.next_claimable_id(db, ts_now)
        assert picked == ft, "today's deficit (ignoring yesterday) must prefer first-touch"
        _ = fu
    finally:
        _clear_clock()
def test_deterministic_under_pinned_clock_not_host_tz(qseed):
    """Same seeded state + pinned clock => same bounds and same claim outcome. Host TZ is irrelevant because
    business_day_bounds_utc() derives bounds from clock_override (UTC) + explicit ZoneInfo("America/Chicago") only."""
    s, db = qseed
    try:
        ts_now = _set_clock(s, datetime(2026, 6, 15, 18, 30, 0, tzinfo=timezone.utc))  # CDT mid-day
        start1, end1 = s.business_day_bounds_utc()
        # CDT is UTC-5 => local midnight 05:00Z
        assert (start1, end1) == ("2026-06-15T05:00:00Z", "2026-06-16T05:00:00Z")

        _seed_link(db, 101, 10)
        # one follow-up sent today, no first-touch => deficit
        _qrow(db, "t_fu", 101, status="sent", step_order=2, updated="2026-06-15T05:00:00Z")
        ft = _qrow(db, "ft_due", 101, status="pending", step_order=1)
        fu = _qrow(db, "fu_due", 101, status="pending", step_order=2)
        db.commit()

        picked1 = s.next_claimable_id(db, ts_now)
        picked2 = s.next_claimable_id(db, ts_now)
        start2, end2 = s.business_day_bounds_utc()
        assert picked1 == ft
        assert picked2 == ft
        assert (start1, end1) == (start2, end2)
        _ = fu

        # Prove host TZ does not affect bounds: business_day_bounds_utc() reads only
        # app.clock.clock_override (UTC) and explicit ZoneInfo("America/Chicago"); it never
        # consults host local time or OS TZ. Run in subprocesses with different TZ envs.
        code = r"""
import json, os, sys
from datetime import datetime, timezone
import app.clock as clock_mod, app.ses as ses
clock_mod.clock_override = datetime(2026, 6, 15, 18, 30, 0, tzinfo=timezone.utc)
start,end = ses.business_day_bounds_utc()
print(json.dumps({"start":start,"end":end,"tz":os.environ.get("TZ")}))
"""
        results = []
        for tz in ("UTC", "US/Eastern", "Asia/Tokyo"):
            env_db = os.environ.copy()
            env_db["TZ"] = tz
            env_db["PYTHONPATH"] = os.getcwd() + os.pathsep + env_db.get("PYTHONPATH", "")
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env_db, cwd=os.getcwd())
            assert r.returncode == 0, r.stdout + "\n" + r.stderr
            results.append(json.loads(r.stdout.strip().splitlines()[-1]))
        # All host-TZ settings yield identical Chicago-derived UTC bounds
        assert all(r["start"] == "2026-06-15T05:00:00Z" and r["end"] == "2026-06-16T05:00:00Z" for r in results)
    finally:
        _clear_clock()
