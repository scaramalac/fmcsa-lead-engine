"""Round-26 OC-11: adversarial proofs for next_claimable_id fair tenant scheduling.

Read app/ses.py next_claimable_id + _claim_ordered:
- with campaign_workspace_link present, claim order is:
    COALESCE(sent-today-per-tenant,0) ASC  (tenant = COALESCE(workspace_id,-1))
    then sq.step_order DESC
    then sq.scheduled_at ASC
- first_touch_share preemption is orthogonal; these tests set share=0 to isolate fairness
  except where noted.
- no-link schema falls back to global step_order DESC, scheduled_at ASC.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from test_lifecycle_e2e import env  # noqa: F401


# Fixed moment: 2026-06-15 15:00:00Z = 10:00:00 CDT (inside CT business day)
NOW_UTC = datetime(2026, 6, 15, 15, 0, 0, tzinfo=timezone.utc)
NOW_Z = "2026-06-15T15:00:00Z"
DAY_SENT_AT = "2026-06-15T14:00:00Z"  # same business day


def _pin_clock(monkeypatch, ses):
    import app.clock as clock_mod

    monkeypatch.setattr(clock_mod, "now_utc", lambda: NOW_UTC)
    monkeypatch.setattr(ses, "now_iso", lambda: NOW_Z)


def _seed_link(db, campaign_id, workspace_id):
    cols = [r[1] for r in db.execute("PRAGMA table_info(campaign_workspace_link)").fetchall()]
    base = {
        "campaign_id": campaign_id,
        "workspace_id": workspace_id,
        "lifecycle": "active",
        "sending_enabled": 1,
        "auto_enroll_enabled": 0,
    }
    if "created_at" in cols:
        base["created_at"] = "2001-01-01T00:00:00Z"
    if "updated_at" in cols:
        base["updated_at"] = "2001-01-01T00:00:00Z"
    keys = [k for k in base if k in cols]
    db.execute(
        f"INSERT INTO campaign_workspace_link({','.join(keys)}) VALUES({','.join('?' for _ in keys)})",
        [base[k] for k in keys],
    )


def _qrow(
    db,
    dot,
    campaign_id,
    *,
    status="pending",
    step_order=1,
    scheduled="2001-01-01T00:00:00Z",
    updated="2001-01-01T00:00:00Z",
    recipient=None,
):
    cols = [r[1] for r in db.execute("PRAGMA table_info(send_queue)").fetchall()]
    base = {
        "dot_number": dot,
        "template_id": 1,
        "sequence_id": 1,
        "step_order": step_order,
        "recipient": recipient or f"{dot}@example.com",
        "subject": "s",
        "body": "b",
        "status": status,
        "scheduled_at": scheduled,
        "attempts": 0,
        "error": "",
        "created_at": "2001-01-01T00:00:00Z",
        "updated_at": updated,
        "logical_id": f"l-{dot}-{step_order}-{campaign_id}-{scheduled}",
        "campaign_id": campaign_id,
    }
    keys = [k for k in base if k in cols]
    cur = db.execute(
        f"INSERT INTO send_queue({','.join(keys)}) VALUES({','.join('?' for _ in keys)})",
        [base[k] for k in keys],
    )
    return int(cur.lastrowid)


@pytest.fixture()
def qseed(env, monkeypatch):
    s = env["ses"]
    db = s.connect()
    from app.workspaces import ensure_workspace_schema

    ensure_workspace_schema(db)
    # isolate fairness from first-touch preemption
    db.execute(
        "INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('first_touch_share','0','2001-01-01T00:00:00Z')"
    )
    db.commit()
    _pin_clock(monkeypatch, s)
    yield s, db
    db.close()


def _claim_loop(s, db, n):
    """Claim n rows via next_claimable_id, marking each sent (inside today's bounds)."""
    order = []
    for i in range(n):
        nxt = s.next_claimable_id(db, NOW_Z)
        if nxt is None:
            break
        order.append(nxt)
        db.execute(
            "UPDATE send_queue SET status='sent', updated_at=? WHERE id=?",
            (f"2026-06-15T15:{i:02d}:00Z", nxt),
        )
        db.commit()
    return order


def test_least_served_workspace_wins_across_three_workspaces(qseed):
    s, db = qseed
    for cid, wid in [(101, 10), (102, 20), (103, 30)]:
        _seed_link(db, cid, wid)
    for i in range(5):
        _qrow(db, f"s10-{i}", 101, status="sent", step_order=3, updated=DAY_SENT_AT)
    for i in range(2):
        _qrow(db, f"s20-{i}", 102, status="sent", step_order=3, updated=DAY_SENT_AT)
    _qrow(db, "due10", 101, step_order=5)
    _qrow(db, "due20", 102, step_order=5)
    due30 = _qrow(db, "due30", 103, step_order=5)
    db.commit()

    picked = s.next_claimable_id(db, NOW_Z)
    assert picked == due30


def test_starvation_impossible_round_robin_across_three_workspaces(qseed):
    """No workspace may be skipped while it has due rows when counts are being equalized."""
    s, db = qseed
    for cid, wid in [(101, 10), (102, 20), (103, 30)]:
        _seed_link(db, cid, wid)
    ids = {}
    # 2 due rows per workspace, same step/schedule so only fairness decides
    for wid, cid in [(10, 101), (20, 102), (30, 103)]:
        ids[(wid, "a")] = _qrow(db, f"w{wid}a", cid, step_order=1, scheduled="2001-01-01T00:00:00Z")
        ids[(wid, "b")] = _qrow(db, f"w{wid}b", cid, step_order=1, scheduled="2001-01-01T00:00:00Z")
    db.commit()

    order = _claim_loop(s, db, 6)
    assert len(order) == 6
    wid_by_id = {v: k[0] for k, v in ids.items()}
    seq = [wid_by_id[i] for i in order]
    assert sorted(seq) == [10, 10, 20, 20, 30, 30]
    # first cycle touches every workspace; no consecutive duplicates
    assert set(seq[:3]) == {10, 20, 30}
    assert set(seq[3:]) == {10, 20, 30}
    assert all(seq[i] != seq[i + 1] for i in range(len(seq) - 1)), seq


def test_single_workspace_degenerates_to_step_then_schedule_order(qseed):
    """Single-workspace: no fairness effect; ordering is step_order DESC, scheduled_at ASC."""
    s, db = qseed
    _seed_link(db, 101, 10)
    low_early = _qrow(db, "low-early", 101, step_order=1, scheduled="2001-01-01T01:00:00Z")
    low_late = _qrow(db, "low-late", 101, step_order=1, scheduled="2001-01-01T02:00:00Z")
    high_early = _qrow(db, "high-early", 101, step_order=5, scheduled="2001-01-01T03:00:00Z")
    high_late = _qrow(db, "high-late", 101, step_order=5, scheduled="2001-01-01T04:00:00Z")
    db.commit()

    order = _claim_loop(s, db, 4)
    assert order == [high_early, high_late, low_early, low_late]


def test_tie_on_served_count_breaks_deterministically_by_step_then_schedule(qseed):
    """Equal served counts fall through to step_order DESC, then scheduled_at ASC."""
    s, db = qseed
    _seed_link(db, 101, 10)
    _seed_link(db, 102, 20)
    # both served equally (1 each today)
    _qrow(db, "s10", 101, status="sent", step_order=1, updated=DAY_SENT_AT)
    _qrow(db, "s20", 102, status="sent", step_order=1, updated=DAY_SENT_AT)
    # tie on served count -> higher step_order wins
    _qrow(db, "due10", 101, step_order=1, scheduled="2001-01-01T01:00:00Z")
    ws20 = _qrow(db, "due20", 102, step_order=5, scheduled="2001-01-01T02:00:00Z")
    db.commit()
    assert s.next_claimable_id(db, NOW_Z) == ws20

    # tie on served count and step_order -> earlier scheduled_at wins
    db.execute("UPDATE send_queue SET status='cancelled' WHERE status='pending'")
    _qrow(db, "tieA", 101, step_order=2, scheduled="2001-01-01T05:00:00Z")
    b = _qrow(db, "tieB", 102, step_order=2, scheduled="2001-01-01T01:00:00Z")
    db.commit()
    assert s.next_claimable_id(db, NOW_Z) == b


def test_legacy_null_campaign_participates_as_own_tenant(qseed):
    """Legacy NULL-campaign rows are tenant -1 and participate in least-served fairness."""
    s, db = qseed
    _seed_link(db, 101, 10)
    _seed_link(db, 102, 20)
    for i in range(4):
        _qrow(db, f"s10-{i}", 101, status="sent", step_order=2, updated=DAY_SENT_AT)
    _qrow(db, "s20-0", 102, status="sent", step_order=2, updated=DAY_SENT_AT)
    due_ws10 = _qrow(db, "d10", 101, step_order=1)
    due_ws20 = _qrow(db, "d20", 102, step_order=1)
    due_legacy = _qrow(db, "dleg", None, step_order=1)
    db.commit()

    order = _claim_loop(s, db, 3)
    # least-served: legacy(0), ws20(1), ws10(4)
    assert order == [due_legacy, due_ws20, due_ws10]


def test_future_scheduled_rows_not_claimable_fairness_does_not_bypass(qseed):
    """A least-served tenant's future-scheduled row must not be claimed before a due row."""
    s, db = qseed
    _seed_link(db, 101, 10)
    _seed_link(db, 102, 20)
    future = _qrow(db, "future", 102, step_order=1, scheduled="2099-01-01T00:00:00Z")
    due = _qrow(db, "due", 101, step_order=1, scheduled="2001-01-01T00:00:00Z")
    db.commit()
    assert s.next_claimable_id(db, NOW_Z) == due
    row = db.execute("SELECT status FROM send_queue WHERE id=?", (future,)).fetchone()
    assert row["status"] == "pending"


def test_no_link_schema_falls_back_to_global_order_no_crash(qseed):
    """Missing campaign_workspace_link table => global ordering fallback (no fairness, no crash)."""
    s, db = qseed
    db.execute("DROP TABLE IF EXISTS campaign_workspace_link")
    db.commit()

    low = _qrow(db, "low", 101, step_order=1, scheduled="2001-01-01T00:00:00Z")
    high = _qrow(db, "high", 102, step_order=5, scheduled="2001-01-01T00:00:00Z")
    early = _qrow(db, "early", 103, step_order=5, scheduled="2000-01-01T00:00:00Z")
    db.commit()

    order = _claim_loop(s, db, 3)
    assert order == [early, high, low]
