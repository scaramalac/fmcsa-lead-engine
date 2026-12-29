"""Behavioral proofs: first-touch share vs queue conservation invariants.

Covers interaction gaps not pinned by tests/test_first_touch_priority.py:
- mass mixed queue: repeated claims keep first-touch share within band and neither class starves
- processing rows are never re-claimed
- not-yet-due future first-touch rows are not claimed even under deep deficit
- cancelled rows are never claimed
"""
from datetime import datetime, timezone

import pytest

from test_lifecycle_e2e import env  # noqa: F401 - temp-DB fixture
from test_fair_scheduling import _seed_link, _qrow, _now_z


@pytest.fixture()
def qseed(env):
    s = env["ses"]
    db = s.connect()
    from app.workspaces import ensure_workspace_schema
    ensure_workspace_schema(db)
    # align clock with _now_z() so business_day_bounds_utc() contains our timestamps
    import app.clock as clock
    clock.clock_override = datetime.now(timezone.utc)
    db.commit()
    yield s, db
    clock.clock_override = None
    db.close()


def _claim_and_mark_sent(db, s, row_id):
    ts = _now_z()
    cur = db.execute(
        "UPDATE send_queue SET status='sent', updated_at=? WHERE id=? AND status='pending'",
        (ts, row_id),
    )
    db.commit()
    assert cur.rowcount == 1
    return ts


def test_mass_queue_share_band_and_no_starvation(qseed):
    """40 pending follow-ups + 40 pending first-touches: repeated claims keep FT within share band
    and neither class is zero after enough claims."""
    s, db = qseed
    _seed_link(db, 101, 10)
    # no prior sends today
    ft_ids = []
    fu_ids = []
    for i in range(40):
        ft_ids.append(_qrow(db, f"ft{i}", 101, step_order=1, scheduled="2001-01-01T00:00:00Z"))
        fu_ids.append(_qrow(db, f"fu{i}", 101, step_order=3, scheduled="2001-01-01T00:00:00Z"))
    db.commit()

    claimed = []
    for _ in range(80):
        nxt = s.next_claimable_id(db, _now_z())
        if nxt is None:
            break
        row = db.execute("SELECT step_order, status FROM send_queue WHERE id=?", (nxt,)).fetchone()
        assert row["status"] == "pending"
        claimed.append(int(row["step_order"]))
        _claim_and_mark_sent(db, s, nxt)

    assert len(claimed) == 80

    # Check progressive conservation: after enough claims, neither class is starved and FT share is within band.
    # Day-start edge allows one legacy-ordered follow-up before share engages; thereafter share target is 0.5.
    for n in (10, 20, 40, 60, 80):
        prefix = claimed[:n]
        ft = sum(1 for x in prefix if x == 1)
        fu = sum(1 for x in prefix if x != 1)
        assert ft + fu == n
        # neither class starved after enough claims
        if n >= 10:
            assert ft > 0, f"first-touches starved at N={n}: {prefix}"
            assert fu > 0, f"follow-ups starved at N={n}: {prefix}"
        # share band around 0.5 (allow day-start + rounding slack)
        lower = int(0.5 * n) - 2
        upper = int(0.5 * n) + 2
        assert lower <= ft <= upper, f"FT share out of band at N={n}: ft={ft} fu={fu} claimed={prefix[:n]}"

    assert sum(1 for x in claimed if x == 1) == 40
    assert sum(1 for x in claimed if x != 1) == 40


def test_processing_row_never_reclaimed_even_under_deficit(qseed):
    """A row already in processing is never re-claimed regardless of share/deficit."""
    s, db = qseed
    _seed_link(db, 101, 10)
    # deep deficit: many follow-up sends, no first-touch sends
    for i in range(10):
        _qrow(db, f"sentfu{i}", 101, status="sent", step_order=3, updated=_now_z())

    processing_ft = _qrow(db, "ft-processing", 101, status="processing", step_order=1, scheduled="2001-01-01T00:00:00Z")
    pending_fu = _qrow(db, "fu-pending", 101, status="pending", step_order=3, scheduled="2001-01-01T00:00:00Z")
    db.commit()

    picked = s.next_claimable_id(db, _now_z())
    assert picked == pending_fu
    assert picked != processing_ft

    # even when only the processing FT exists as a first-touch, it must not be claimed
    db.execute("UPDATE send_queue SET status='cancelled' WHERE id=?", (pending_fu,))
    db.commit()
    picked2 = s.next_claimable_id(db, _now_z())
    assert picked2 is None


def test_future_first_touch_not_claimed_even_under_deep_deficit(qseed):
    """Not-yet-due first-touch rows do not get claimed even under deep deficit."""
    s, db = qseed
    _seed_link(db, 101, 10)
    for i in range(20):
        _qrow(db, f"sentfu{i}", 101, status="sent", step_order=3, updated=_now_z())

    future_ft = _qrow(db, "ft-future", 101, status="pending", step_order=1, scheduled="2099-01-01T00:00:00Z")
    due_fu = _qrow(db, "fu-due", 101, status="pending", step_order=3, scheduled="2001-01-01T00:00:00Z")
    db.commit()

    # deficit is extreme (0 FT of 20), but FT row is not due
    picked = s.next_claimable_id(db, _now_z())
    assert picked == due_fu
    assert picked != future_ft

    # with only future FT pending, nothing claimable
    db.execute("UPDATE send_queue SET status='cancelled' WHERE id=?", (due_fu,))
    db.commit()
    assert s.next_claimable_id(db, _now_z()) is None


def test_cancelled_rows_never_claimed(qseed):
    """Cancelled rows are never claimed, including when they would satisfy first-touch deficit."""
    s, db = qseed
    _seed_link(db, 101, 10)
    for i in range(10):
        _qrow(db, f"sentfu{i}", 101, status="sent", step_order=3, updated=_now_z())

    cancelled_ft = _qrow(db, "ft-cancelled", 101, status="cancelled", step_order=1, scheduled="2001-01-01T00:00:00Z")
    cancelled_fu = _qrow(db, "fu-cancelled", 101, status="cancelled", step_order=3, scheduled="2001-01-01T00:00:00Z")
    pending_fu = _qrow(db, "fu-pending", 101, status="pending", step_order=3, scheduled="2001-01-01T00:00:00Z")
    db.commit()

    picked = s.next_claimable_id(db, _now_z())
    assert picked == pending_fu
    assert picked not in (cancelled_ft, cancelled_fu)

    db.execute("UPDATE send_queue SET status='sent', updated_at=? WHERE id=?", (_now_z(), pending_fu))
    db.commit()
    assert s.next_claimable_id(db, _now_z()) is None
