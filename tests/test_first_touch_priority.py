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


def test_step_order_zero_counts_as_first_touch(qseed):
    """OC-5 round-23 finding: the rest of the codebase treats coalesce(step_order,1)<=1 as
    first-touch — step_order 0 rows must get the same preference and ratio credit as 1."""
    s, db = qseed
    _seed_link(db, 101, 10)
    for i in range(6):
        _qrow(db, f"fu{i}", 101, status="sent", step_order=3, updated=_now_z())
    ft0 = _qrow(db, "new-lead-step0", 101, step_order=0)
    fu_row = _qrow(db, "followup-due", 101, step_order=4)
    db.commit()
    assert s.next_claimable_id(db, _now_z()) == ft0, "step_order=0 rows are first-touch everywhere else in the codebase — they must be preferred under deficit"
    # and ratio credit: a sent step-0 row counts toward the first-touch share
    db.execute("UPDATE send_queue SET status='sent', updated_at=? WHERE id=?", (_now_z(), ft0))
    db.commit()
    # 1 first-touch (step 0) of 7 total — below 0.5, still deficit; but now seed more ft-0 sends to meet share
    for i in range(5):
        _qrow(db, f"ftx{i}", 101, status="sent", step_order=0, updated=_now_z())
    db.commit()
    ft_row = _qrow(db, "new-lead-2", 101, step_order=1)
    fu2 = _qrow(db, "followup-due-2", 101, step_order=4)
    db.commit()
    # 6 first-touch (step 0) of 12 total = exactly 0.5 — share met, legacy ordering resumes:
    # a follow-up (either due step-4 row) is picked over the pending first-touch
    picked = s.next_claimable_id(db, _now_z())
    assert picked in (fu_row, fu2) and picked != ft_row, "sent step_order=0 rows must count in the share numerator — 6 of 12 first-touch meets the share, legacy ordering resumes"


def test_nan_share_falls_back_to_default(qseed):
    """OC-5 round-23 finding: float('nan')/inf parse successfully and bypass min/max clamping
    through IEEE semantics — a non-finite setting must mean the default 0.5, never an extreme."""
    s, db = qseed
    for bad in ("nan", "inf", "-inf", "NaN"):
        db.execute("DELETE FROM settings WHERE key='first_touch_share'")
        db.execute("INSERT INTO settings(key,value,updated_at) VALUES('first_touch_share',?,'2001-01-01T00:00:00Z')", (bad,))
        db.commit()
        share = s.first_touch_share(db)
        assert share == 0.5, f"{bad}: non-finite or malformed share must fall back to 0.5, got {share}"
    # sanity: normal values still pass through the clamp
    db.execute("UPDATE settings SET value='0.9' WHERE key='first_touch_share'")
    db.commit()
    assert s.first_touch_share(db) == 0.9
    db.execute("UPDATE settings SET value='5' WHERE key='first_touch_share'")
    db.commit()
    assert s.first_touch_share(db) == 1.0
    db.execute("UPDATE settings SET value='-2' WHERE key='first_touch_share'")
    db.commit()
    assert s.first_touch_share(db) == 0.0
