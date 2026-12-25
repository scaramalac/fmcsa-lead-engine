"""Fair tenant scheduling — least-served workspace first.

next_claimable_id is the single source of truth the worker claims through; these tests
seed queue rows directly (no full dispatch machinery — the ORDERING policy is the unit
under test) and prove: least-served tenant wins, alternation happens as counts even out,
single-tenant ordering is unchanged, and legacy null-campaign rows form their own tenant.
"""
import sqlite3

import pytest

from test_lifecycle_e2e import env  # noqa: F401 — temp-DB fixture


def _now_z():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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
            "logical_id": f"l-{dot}-{step_order}", "campaign_id": campaign_id}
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
    db.commit()
    yield s, db
    db.close()


def test_least_served_tenant_goes_first(qseed):
    s, db = qseed
    # workspace 10 already sent 5 today; workspace 20 sent none — both have one due row.
    _seed_link(db, 101, 10)
    _seed_link(db, 102, 20)
    for i in range(5):
        _qrow(db, f"sent{i}", 101, status="sent", updated=_now_z())
    db.commit()
    row_a = _qrow(db, "dueA", 101)
    row_b = _qrow(db, "dueB", 102)
    db.commit()
    picked = s.next_claimable_id(db, _now_z())
    # NOTE: sent rows use a future updated_at inside the business day of the due rows.
    assert picked == row_b, "workspace with zero sends today must be served before the saturated one"


def test_alternation_as_counts_even_out(qseed):
    s, db = qseed
    _seed_link(db, 101, 10)
    _seed_link(db, 102, 20)
    db.commit()
    a1 = _qrow(db, "a1", 101)
    b1 = _qrow(db, "b1", 102)
    a2 = _qrow(db, "a2", 101)
    b2 = _qrow(db, "b2", 102)
    db.commit()
    order = []
    for _ in range(4):
        nxt = s.next_claimable_id(db, _now_z())
        assert nxt is not None
        order.append(nxt)
        db.execute("UPDATE send_queue SET status='sent', updated_at='2999-01-01T00:30:00Z' WHERE id=?", (nxt,))
        db.commit()
    tenants = {a1: 10, a2: 10, b1: 20, b2: 20}
    seq = [tenants[i] for i in order]
    # strict alternation — neither tenant may be served twice while the other waits
    assert seq[0] != seq[1] and seq[1] != seq[2] and seq[2] != seq[3], f"no starvation: {seq}"


def test_single_tenant_ordering_unchanged(qseed):
    s, db = qseed
    _seed_link(db, 101, 10)
    db.commit()
    # higher step_order first, then earlier scheduled_at — the pre-existing policy
    low = _qrow(db, "low", 101, step_order=1)
    high = _qrow(db, "high", 101, step_order=5)
    db.commit()
    assert s.next_claimable_id(db, _now_z()) == high
    db.execute("UPDATE send_queue SET status='sent' WHERE id=?", (high,))
    db.commit()
    assert s.next_claimable_id(db, _now_z()) == low


def test_legacy_null_campaign_is_its_own_tenant(qseed):
    s, db = qseed
    _seed_link(db, 101, 10)
    for i in range(3):
        _qrow(db, f"wsent{i}", 101, status="sent", updated=_now_z())
    db.commit()
    legacy = _qrow(db, "legacy", None)
    ws = _qrow(db, "ws", 101)
    db.commit()
    assert s.next_claimable_id(db, _now_z()) == legacy, \
        "unserved legacy funnel must not starve behind a workspace backlog"
