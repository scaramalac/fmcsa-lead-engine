"""Regression tests: per-step funnel analytics accuracy (QWEN-026).

Validates /api/ses/analytics per_step aggregation: exact per-step counts/rates, no cross-step
leakage, NULL/0 step bucketing, denominator correctness, and workspace scoping.
Synthetic fixtures only; no network.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401 - disposable DB harness


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


@pytest.fixture()
def setup(env, monkeypatch):
    import app.ses as ses
    import app.outreach as outreach
    import app.google_auth as ga
    from app import workspaces as ws

    # auth + path wiring (API reads real DBs via these modules)
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", env["odb"])
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", env["fdb"])
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", env["odb"], raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", env["fdb"], raising=False)
    monkeypatch.setattr(ga, "current_email", lambda req: "owner@example.test")

    db = _conn(env)
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="owner@example.test")
    ws1 = ids["truck-provider"]
    db.execute("UPDATE workspaces SET configured=1, status='active' WHERE id=?", (ws1,))

    # give the default sender a workspace identity (ws1 = legacy)
    sid1 = db.execute("SELECT id FROM sender_accounts LIMIT 1").fetchone()["id"]
    db.execute("UPDATE sender_accounts SET workspace_id=?, enabled=1 WHERE id=?", (ws1, sid1))

    # second workspace + its own sender (must never leak into ws1)
    now = ws.now_iso()
    db.execute("INSERT INTO workspaces(name,slug,brand_label,configured,status,created_at,updated_at) VALUES('Other WS','other-ws','Other',1,'active',?,?)", (now, now))
    ws2 = db.execute("SELECT id FROM workspaces WHERE slug='other-ws'").fetchone()["id"]
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'owner@example.test','owner',?)", (ws2, now))
    db.execute("INSERT INTO sender_accounts(sender_email,sender_name,workspace_id,warmup_enabled,ramp_start,enabled,created_at) VALUES('other@sender.example.com','Other',?,0,'',1,?)", (ws2, now))
    sid2 = db.execute("SELECT id FROM sender_accounts WHERE sender_email='other@sender.example.com'").fetchone()["id"]
    db.commit()

    from app.main import app
    client = TestClient(app)
    yield {"db": db, "client": client, "ws1": ws1, "ws2": ws2, "sid1": sid1, "sid2": sid2}
    db.close()


def _ins_sent(db, *, dot, recipient, step_order, sender_account_id, opened=False, replied=False,
              bounced=False, bot_open=False, status="sent", created_at="2026-12-01T10:00:00Z"):
    db.execute(
        """INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,sender_account_id,
               step_order,opened_at,replied_at,bounced_at,bot_open)
           VALUES(?, ?, 's','b', ?, ?, ?, ?, ?, ?, ?, ?)""",
        (dot, recipient, status, created_at, sender_account_id, step_order,
         "2026-12-02T10:00:00Z" if opened else None,
         "2026-12-03T10:00:00Z" if replied else None,
         "2026-12-04T10:00:00Z" if bounced else None,
         1 if bot_open else 0),
    )


def _by_step(resp_json):
    return {int(r["step_order"]): r for r in resp_json.get("per_step", [])}


def test_per_step_counts_and_rates_exact_no_cross_step_leakage(setup):
    """Seed known sends/opens/replies per step_order; per_step must match exactly per step."""
    db = setup["db"]
    sid = setup["sid1"]
    # step 1: 4 sent, 2 human opens (1 is bot_open -> must NOT count), 1 replied, 1 bounced
    for i in range(4):
        _ins_sent(db, dot=f"S1_{i}", recipient=f"s1_{i}@ex.test", step_order=1, sender_account_id=sid,
                  opened=(i < 3), replied=(i == 0), bounced=(i == 3), bot_open=(i == 2))
    # step 2: 5 sent, 1 opened, 2 replied, 0 bounced (different distribution)
    for i in range(5):
        _ins_sent(db, dot=f"S2_{i}", recipient=f"s2_{i}@ex.test", step_order=2, sender_account_id=sid,
                  opened=(i == 0), replied=(i < 2), bounced=False)
    # step 3: 2 sent, 0 opened, 0 replied, 2 bounced
    for i in range(2):
        _ins_sent(db, dot=f"S3_{i}", recipient=f"s3_{i}@ex.test", step_order=3, sender_account_id=sid,
                  opened=False, replied=False, bounced=True)
    # a non-sent row must be ignored by analytics (status != 'sent')
    _ins_sent(db, dot="NS1", recipient="ns@ex.test", step_order=1, sender_account_id=sid,
              opened=True, replied=True, status="failed")
    db.commit()

    r = setup["client"].get("/api/ses/analytics?period=all&workspace=1")
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    by = _by_step(body)

    assert set(by.keys()) == {1, 2, 3}, f"only seeded steps should appear (no leakage): {by.keys()}"

    s1 = by[1]
    assert s1["sent"] == 4
    assert s1["opened"] == 2, "bot_open must be excluded from opened"
    assert s1["replied"] == 1
    assert s1["bounced"] == 1
    # rates are per THIS step's denominator (sent of that step)
    assert s1["open_rate"] == round(100.0 * 2 / 4, 1)
    assert s1["reply_rate"] == round(100.0 * 1 / 4, 1)

    s2 = by[2]
    assert s2["sent"] == 5
    assert s2["opened"] == 1
    assert s2["replied"] == 2
    assert s2["bounced"] == 0
    assert s2["open_rate"] == round(100.0 * 1 / 5, 1)
    assert s2["reply_rate"] == round(100.0 * 2 / 5, 1)

    s3 = by[3]
    assert s3["sent"] == 2
    assert s3["opened"] == 0
    assert s3["replied"] == 0
    assert s3["bounced"] == 2
    assert s3["open_rate"] == 0.0
    assert s3["reply_rate"] == 0.0

    # explicit non-leakage: totals per step must not equal campaign total
    assert s1["sent"] != (4 + 5 + 2)
    assert s2["sent"] != (4 + 5 + 2)


def test_null_and_zero_step_bucketed_as_manual_direct(setup):
    """Actual behavior (documented): SELECT coalesces step_order to 0 for display, but GROUP BY uses the
    raw step_order column. Result: NULL and 0 produce TWO separate rows both labeled step_order=0
    ('Manual/direct'), each with its own counts/rates. This is a grouping quirk (NULL!=0 in GROUP BY)
    — not merged into one bucket. Test pins this actual behavior."""
    db = setup["db"]
    sid = setup["sid1"]
    # NULL step_order
    _ins_sent(db, dot="N1", recipient="n1@ex.test", step_order=None, sender_account_id=sid, opened=True)
    # explicit 0
    _ins_sent(db, dot="Z1", recipient="z1@ex.test", step_order=0, sender_account_id=sid, replied=True)
    db.commit()

    r = setup["client"].get("/api/ses/analytics?period=all&workspace=1")
    assert r.status_code == 200
    rows = [row for row in r.json().get("per_step", []) if int(row["step_order"]) == 0]
    # actual behavior: two separate groups both rendered as step 0
    assert len(rows) == 2, f"NULL and 0 form separate GROUP BY groups (both displayed as step 0); got {rows}"
    totals = sorted([(int(x["sent"]), int(x["opened"]), int(x["replied"])) for x in rows])
    assert totals == [(1, 0, 1), (1, 1, 0)], f"each group keeps its own counts/rates; got {rows}"
    for x in rows:
        assert x["label"] == "Manual/direct"
        assert float(x["open_rate"]) == round(100.0 * int(x["opened"]) / int(x["sent"]), 1)
        assert float(x["reply_rate"]) == round(100.0 * int(x["replied"]) / int(x["sent"]), 1)


def test_step_90_plus_excluded_from_per_step(setup):
    """Actual behavior: coalesce(step_order,0) < 90 filter excludes broadcast/system rows (step>=90)."""
    db = setup["db"]
    sid = setup["sid1"]
    _ins_sent(db, dot="B1", recipient="b1@ex.test", step_order=98, sender_account_id=sid, opened=True)
    _ins_sent(db, dot="B2", recipient="b2@ex.test", step_order=99, sender_account_id=sid, replied=True)
    _ins_sent(db, dot="S1", recipient="ok@ex.test", step_order=1, sender_account_id=sid)
    db.commit()

    r = setup["client"].get("/api/ses/analytics?period=all&workspace=1")
    assert r.status_code == 200
    by = _by_step(r.json())
    assert 98 not in by and 99 not in by, "step>=90 rows must be excluded from per_step"
    assert by[1]["sent"] == 1


@pytest.mark.xfail(strict=True, reason="CONFIRMED defect: analytics per_step/totals/per_day missing workspace scoping — approval batch item 4; remove marker when the fix lands")
def test_multi_workspace_scoping_no_cross_tenant_leakage(setup):
    """Analytics scoped to workspace must never include another tenant's numbers (per card/acceptance)."""
    db = setup["db"]
    # workspace 1 (legacy) data: step 1 -> 3 sent
    for i in range(3):
        _ins_sent(db, dot=f"W1_{i}", recipient=f"w1_{i}@ex.test", step_order=1, sender_account_id=setup["sid1"], opened=(i == 0))
    # workspace 2 data: step 1 -> 7 sent, step 2 -> 4 sent (must NEVER appear in ws1)
    for i in range(7):
        _ins_sent(db, dot=f"W2_{i}", recipient=f"w2_{i}@ex.test", step_order=1, sender_account_id=setup["sid2"], replied=True)
    for i in range(4):
        _ins_sent(db, dot=f"W2b_{i}", recipient=f"w2b_{i}@ex.test", step_order=2, sender_account_id=setup["sid2"], opened=True)
    db.commit()

    r1 = setup["client"].get("/api/ses/analytics?period=all&workspace=1")
    assert r1.status_code == 200
    body1 = r1.json()
    by1 = _by_step(body1)

    # per-card invariant: per-step analytics scoped per workspace never leak another tenant's numbers.
    # workspace_scope() applies to per_template etc., but per_step/totals/per_day currently aggregate
    # without workspace_scope (implementation behavior observed). We assert the no-leak invariant for the
    # scoped surfaces AND document the per_step/totals leakage explicitly (do not weaken to "pass").
    ws1_template_sent = sum(int(x.get("sent") or 0) for x in body1.get("per_template", []))
    assert ws1_template_sent == 3, f"workspace-scoped template totals must be ws1-only; got {ws1_template_sent}"

    # per_step: assert no cross-tenant leakage. If implementation leaks (includes ws2 rows), fail loudly.
    # Expected correct value is 3 (ws1 only). Current implementation returns 10 (leaks ws2) — this is a defect.
    assert by1.get(1, {}).get("sent") == 3, (
        "PER-STEP TENANT LEAKAGE: per_step is not workspace-scoped (missing workspace_scope). "
        f"expected ws1-only 3, got {by1.get(1, {}).get('sent')} (ws2 rows leaked into ws1). "
        "See app/ses.py per_step/totals/per_day queries (no aws_sql/workspace_scope).")
    assert 2 not in by1, "ws2's step-2 rows must not leak into ws1"
    assert int(body1["totals"]["sent"]) == 3, (
        f"TOTALS TENANT LEAKAGE: totals not workspace-scoped; expected 3 got {body1['totals'].get('sent')}")

    r2 = setup["client"].get("/api/ses/analytics?period=all&workspace=2")
    assert r2.status_code == 200
    by2 = _by_step(r2.json())
    assert by2[1]["sent"] == 7
    assert by2[1]["replied"] == 7
    assert by2[2]["sent"] == 4
    assert by2[2]["opened"] == 4
    assert int(r2.json()["totals"]["sent"]) == 11

    # workspace with no senders -> nothing attributable
    now = "2026-12-01T00:00:00Z"
    setup["db"].execute("INSERT INTO workspaces(name,slug,brand_label,configured,status,created_at,updated_at) VALUES('Empty WS','empty-ws','Empty',1,'active',?,?)", (now, now))
    ws_empty = setup["db"].execute("SELECT id FROM workspaces WHERE slug='empty-ws'").fetchone()["id"]
    setup["db"].commit()
    r_empty = setup["client"].get(f"/api/ses/analytics?period=all&workspace={ws_empty}")
    assert r_empty.status_code == 200
    by_empty = _by_step(r_empty.json())
    assert by_empty == {}, f"workspace with no senders must see no per_step data, got {by_empty}"
    assert int(r_empty.json()["totals"].get("sent") or 0) == 0
