"""First-touch capacity guarantee — dec 28 operator-approved sending-logic change.

Production observation dec 28: 865 follow-up sends consumed the entire ramp-capped morning;
zero first-touches went out despite 950 never-contacted leads waiting, because the claim
ordering is step_order DESC — step-1 rows are claimed dead last. The first_touch_share
setting (default 0.5) guarantees a minimum share of the day's sends to step-1 rows while
both classes are pending. These tests prove: first-touch is preferred under deficit,
follow-ups still flow when no first-touch is due, normal ordering resumes once the share
is met, share=0 restores byte-identical legacy behavior, and tenant fairness still applies
within the first-touch pick.
"""
import sqlite3

import pytest

from test_lifecycle_e2e import env  # noqa: F401 — temp-DB fixture
from test_fair_scheduling import _seed_link, _qrow, _now_z


@pytest.fixture()
def qseed(env):
    s = env["ses"]
    db = s.connect()
    from app.workspaces import ensure_workspace_schema
    ensure_workspace_schema(db)
    db.commit()
    yield s, db
    db.close()


def test_first_touch_preferred_under_deficit(qseed):
    s, db = qseed
    _seed_link(db, 101, 10)
    # saturating follow-up sends already happened today (zero first-touch among them)
    for i in range(6):
        _qrow(db, f"fu{i}", 101, status="sent", step_order=3, updated=_now_z())
    ft_row = _qrow(db, "new-lead", 101, step_order=1)
    fu_row = _qrow(db, "followup-due", 101, step_order=4)
    db.commit()
    picked = s.next_claimable_id(db, _now_z())
    assert picked == ft_row, "first-touch must be claimed before the higher-step follow-up while the day's share is below target"


def test_followups_flow_when_no_first_touch_due(qseed):
    s, db = qseed
    _seed_link(db, 101, 10)
    for i in range(6):
        _qrow(db, f"fu{i}", 101, status="sent", step_order=3, updated=_now_z())
    # first-touch row exists but is NOT due yet (future scheduled_at)
    _qrow(db, "new-lead-future", 101, step_order=1, scheduled="2099-01-01T00:00:00Z")
    fu_row = _qrow(db, "followup-due", 101, step_order=4)
    db.commit()
    picked = s.next_claimable_id(db, _now_z())
    assert picked == fu_row, "a not-yet-due first-touch row must not block due follow-ups"


def test_normal_ordering_resumes_once_share_met(qseed):
    s, db = qseed
    _seed_link(db, 101, 10)
    # half the day's sends already first-touch — share 0.5 exactly met
    for i in range(3):
        _qrow(db, f"ft{i}", 101, status="sent", step_order=1, updated=_now_z())
    for i in range(3):
        _qrow(db, f"fu{i}", 101, status="sent", step_order=3, updated=_now_z())
    ft_row = _qrow(db, "new-lead", 101, step_order=1)
    fu_row = _qrow(db, "followup-due", 101, step_order=4)
    db.commit()
    picked = s.next_claimable_id(db, _now_z())
    assert picked == fu_row, "once the share is met the original step_order DESC ordering must resume — higher steps first"


def test_share_zero_restores_legacy_ordering(qseed):
    s, db = qseed
    _seed_link(db, 101, 10)
    db.execute("INSERT INTO settings(key,value,updated_at) VALUES('first_touch_share','0','2001-01-01T00:00:00Z')")
    for i in range(6):
        _qrow(db, f"fu{i}", 101, status="sent", step_order=3, updated=_now_z())
    ft_row = _qrow(db, "new-lead", 101, step_order=1)
    fu_row = _qrow(db, "followup-due", 101, step_order=4)
    db.commit()
    picked = s.next_claimable_id(db, _now_z())
    assert picked == fu_row, "share=0 must disable the guarantee entirely — legacy step_order DESC ordering"


def test_day_start_zero_sends_keeps_legacy_ordering_then_engages(qseed):
    s, db = qseed
    _seed_link(db, 101, 10)
    # zero sends yet: the legacy step_order DESC ordering applies unchanged (byte-compat contract);
    # the share mechanism engages from the first send onward.
    ft_row = _qrow(db, "new-lead", 101, step_order=1)
    fu_row = _qrow(db, "followup-due", 101, step_order=4)
    db.commit()
    assert s.next_claimable_id(db, _now_z()) == fu_row, "day-start edge keeps legacy ordering — at most one send of priority is lost"
    # now simulate that follow-up having been sent — ratio 0/1, deficit, first-touch must be next
    db.execute("UPDATE send_queue SET status='sent', updated_at=? WHERE id=?", (_now_z(), fu_row))
    db.commit()
    assert s.next_claimable_id(db, _now_z()) == ft_row, "once one follow-up has sent, first-touch must be preferred from send two onward"


def test_tenant_fairness_within_first_touch_pick(qseed):
    s, db = qseed
    _seed_link(db, 101, 10)
    _seed_link(db, 102, 20)
    # tenant 10 sent 5 first-touches today; tenant 20 sent none — both have due first-touch rows
    for i in range(5):
        _qrow(db, f"ft{i}", 101, status="sent", step_order=1, updated=_now_z())
    ft_a = _qrow(db, "ftA", 101, step_order=1)
    ft_b = _qrow(db, "ftB", 102, step_order=1)
    db.commit()
    picked = s.next_claimable_id(db, _now_z())
    assert picked == ft_b, "tenant fairness must still apply within the first-touch class — least-served tenant first"


def test_share_configurable(qseed):
    s, db = qseed
    _seed_link(db, 101, 10)
    db.execute("INSERT INTO settings(key,value,updated_at) VALUES('first_touch_share','0.9','2001-01-01T00:00:00Z')")
    db.commit()
    # 1 of 4 sends first-touch = 25% — below the aggressive 0.9 share, so first-touch preferred
    _qrow(db, "ft0", 101, status="sent", step_order=1, updated=_now_z())
    for i in range(3):
        _qrow(db, f"fu{i}", 101, status="sent", step_order=3, updated=_now_z())
    ft_row = _qrow(db, "new-lead", 101, step_order=1)
    fu_row = _qrow(db, "followup-due", 101, step_order=4)
    db.commit()
    assert s.next_claimable_id(db, _now_z()) == ft_row


def test_no_first_touch_pending_anywhere_falls_through(qseed):
    s, db = qseed
    _seed_link(db, 101, 10)
    # zero sends today (deficit) but ONLY follow-ups pending — must not stall
    fu_row = _qrow(db, "followup-due", 101, step_order=4)
    db.commit()
    assert s.next_claimable_id(db, _now_z()) == fu_row
