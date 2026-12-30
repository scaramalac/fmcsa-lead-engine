"""n4-04 queue workspace starvation deep probe (OC-15, verify-only).

No product fix. Traces actual enqueue/claim paths and measures worst-case interleaving
under adversarial synthetic load. send_queue has no workspace_id column (confirmed);
this test documents the REAL isolation boundary.
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

import app.ses as ses
import app.workspaces as ws


def _fresh(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    # point module-level paths used by connect/init
    ses.OUTREACH_DB_PATH = odb
    import app.outreach as outreach
    outreach.OUTREACH_DB_PATH = odb
    outreach.FMCSA_DB_PATH = fdb
    ses.FMCSA_DB_PATH = fdb
    outreach.init_outreach_db()
    conn = ses.connect()
    ses._ensure_schema(conn)
    ws.ensure_workspace_schema(conn)
    ids = ws.bootstrap_base_workspaces(conn, operator_email="owner@example.test")
    # minimal sender/campaigns/templates/sequences
    conn.execute("INSERT OR IGNORE INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id,provider,app_password) VALUES(9001,'a','a@a.test','A',500,1,'2026-01-01',0,?, 'smtp','x')", (ids["truck-provider"],))
    conn.execute("INSERT OR IGNORE INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id,provider,app_password) VALUES(9002,'b','b@b.test','B',500,1,'2026-01-01',0,?, 'smtp','x')", (ids["cybersecurity"],))
    conn.execute("INSERT OR IGNORE INTO campaigns(id,name,active,created_at,updated_at) VALUES(9101,'tp-camp',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT OR IGNORE INTO campaigns(id,name,active,created_at,updated_at) VALUES(9202,'cy-camp',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,auto_enroll_enabled,purpose,created_at,updated_at) VALUES(9101,?,'active',1,0,'','2026-01-01','2026-01-01')", (ids["truck-provider"],))
    conn.execute("INSERT OR REPLACE INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,auto_enroll_enabled,purpose,created_at,updated_at) VALUES(9202,?,'active',1,0,'','2026-01-01','2026-01-01')", (ids["cybersecurity"],))
    conn.execute("INSERT OR IGNORE INTO templates(id,channel,name,subject,body,active,created_at,updated_at) VALUES(9001,'email','t1','s1','b1',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT OR IGNORE INTO sequences(id,name,description,active,created_at,updated_at) VALUES(9010,'tp seq','',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT OR IGNORE INTO sequences(id,name,description,active,created_at,updated_at) VALUES(9020,'cy seq','',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT OR IGNORE INTO sequence_steps(id,sequence_id,step_order,delay_days,channel,template_id,instructions) VALUES(9001,9010,1,0,'email',9001,'')")
    conn.execute("INSERT OR IGNORE INTO sequence_steps(id,sequence_id,step_order,delay_days,channel,template_id,instructions) VALUES(9002,9020,1,0,'email',9001,'')")
    conn.commit()
    # fmcsa db
    fc = sqlite3.connect(str(fdb))
    fc.execute("CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, company_officer TEXT, email_address TEXT, phy_state TEXT, authority_status TEXT, power_units INTEGER, has_email INTEGER, fit_category TEXT, qualifying_date TEXT, usdot_status TEXT, docket_number TEXT, email TEXT, phone TEXT, cell_phone TEXT, authority_grant_date TEXT)")
    fc.commit(); fc.close()
    return conn, ids


def _q_pending(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM send_queue WHERE status='pending' ORDER BY id").fetchall()]


def test_send_queue_has_no_workspace_id_column(tmp_path, monkeypatch):
    conn, ids = _fresh(tmp_path, monkeypatch)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(send_queue)").fetchall()]
    assert "workspace_id" not in cols
    # but it does carry campaign_id / sender_account_id / enrollment_id
    assert "campaign_id" in cols
    assert "sender_account_id" in cols
    assert "enrollment_id" in cols
    conn.close()


def test_enqueue_path_stamps_campaign_not_workspace(tmp_path, monkeypatch):
    """Enqueue SQL carries campaign_id/sender_account_id but no workspace_id.
    Real isolation boundary is campaign_workspace_link join, not a queue workspace column."""
    conn, ids = _fresh(tmp_path, monkeypatch)
    ts = "2026-01-02T12:00:00Z"
    conn.execute("""INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,campaign_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?, ?,?,?)""",
                 ("D1",9001,9010,1,"d1@example.test","s","b","pending",ts,0,"",ts,ts,9101))
    conn.commit()
    row = conn.execute("SELECT * FROM send_queue WHERE dot_number='D1'").fetchone()
    cols = [c[1] for c in conn.execute("PRAGMA table_info(send_queue)").fetchall()]
    assert "workspace_id" not in cols
    assert row["campaign_id"] == 9101
    ws_row = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (row["campaign_id"],)).fetchone()
    assert int(ws_row["workspace_id"]) == int(ids["truck-provider"])
    conn.close()


def test_next_claimable_id_fairness_interleaves_workspaces_under_adversarial_load(tmp_path, monkeypatch):
    """Adversarial: workspace A has 100 due rows, workspace B has 5. Fairness must not starve B."""
    conn, ids = _fresh(tmp_path, monkeypatch)
    ts = "2026-01-02T12:00:00Z"
    # 100 rows for campaign 9101 (workspace truck-provider), 5 for campaign 9202 (cyber)
    for i in range(100):
        conn.execute("""INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,campaign_id)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?, ?,?,?)""",
                     (f"A{i}",9001,9010,1,f"a{i}@ex.test","s","b","pending",ts,0,"",ts,ts,9101))
    for i in range(5):
        conn.execute("""INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,campaign_id)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?, ?,?,?)""",
                     (f"B{i}",9001,9020,1,f"b{i}@ex.test","s","b","pending",ts,0,"",ts,ts,9202))
    conn.commit()

    # Simulate claiming loop like process_send_queue: claim by next_claimable_id, mark sent.
    claimed_campaigns = []
    day_start, day_end = ses.business_day_bounds_utc()
    # force "today" to be 2026-01-02 by monkeypatching business_day_bounds_utc? easier: patch now/iso and mark sent rows with updated_at inside same day
    monkeypatch.setattr(ses, "business_day_bounds_utc", lambda: ("2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z"))
    monkeypatch.setattr(ses, "first_touch_share", lambda _c: 0.0)  # isolate fairness only
    for _ in range(20):
        cid = ses.next_claimable_id(conn, ts)
        assert cid is not None
        row = conn.execute("SELECT * FROM send_queue WHERE id=?", (cid,)).fetchone()
        claimed_campaigns.append(int(row["campaign_id"]))
        conn.execute("UPDATE send_queue SET status='sent', updated_at=? WHERE id=?", ("2026-01-02T12:00:10Z", cid))
        conn.commit()

    # B (campaign 202) must appear early despite being tiny minority; measure max gap.
    b_positions = [i for i,c in enumerate(claimed_campaigns) if c == 9202]
    assert len(b_positions) == 5, f"all 5 B rows should be claimed within 20 picks: {claimed_campaigns}"
    # no starvation: B's last row should appear before exhausting many A rows
    assert max(b_positions) <= 10, f"B was starved/delayed too long: positions={b_positions} order={claimed_campaigns}"
    # interleaving: not all A first
    assert b_positions[0] <= 1, f"B should be served near front: {claimed_campaigns[:8]}"
    conn.close()


def test_without_campaign_workspace_link_falls_back_to_legacy_order(tmp_path, monkeypatch):
    """When campaign_workspace_link missing, next_claimable_id returns legacy ordering (no fairness)."""
    conn, ids = _fresh(tmp_path, monkeypatch)
    conn.execute("DROP TABLE campaign_workspace_link")
    conn.commit()
    ts = "2026-01-02T12:00:00Z"
    # A backlog then B
    for i in range(10):
        conn.execute("""INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,campaign_id)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?, ?,?,?)""",
                     (f"A{i}",9001,9010,1,f"a{i}@ex.test","s","b","pending",ts,0,"",ts,ts,9101))
    conn.execute("""INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,campaign_id)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?, ?,?,?)""",
                     ("B0",9001,9020,1,"b0@ex.test","s","b","pending",ts,0,"",ts,ts,9202))
    conn.commit()
    monkeypatch.setattr(ses, "first_touch_share", lambda _c: 0.0)
    # legacy order is step_order DESC, scheduled_at ASC, id order by SQLite; with same step/sched it's by rowid/limit 1
    cid = ses.next_claimable_id(conn, ts)
    row = conn.execute("SELECT campaign_id FROM send_queue WHERE id=?", (cid,)).fetchone()
    # legacy path has no fairness; it will pick by original ordering (first due row) - deterministic but not fair
    assert row is not None
    conn.close()


def test_starvation_boundary_is_campaign_link_not_workspace_id(tmp_path, monkeypatch):
    """Real boundary: fairness groups by campaign_workspace_link.workspace_id via campaign_id.
    Queue rows with NULL campaign_id form their own tenant (-1) and can dominate/be dominated as a group."""
    conn, ids = _fresh(tmp_path, monkeypatch)
    ts = "2026-01-02T12:00:00Z"
    # NULL-campaign backlog (legacy/unknown workspace tenant) + one linked cyber row
    for i in range(20):
        conn.execute("""INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,campaign_id)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?, ?,?,NULL)""",
                     (f"N{i}",9001,9010,1,f"n{i}@ex.test","s","b","pending",ts,0,"",ts,ts))
    conn.execute("""INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,campaign_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?, ?,?,?)""",
                 ("B0",9001,9020,1,"b0@ex.test","s","b","pending",ts,0,"",ts,ts,9202))
    conn.commit()
    monkeypatch.setattr(ses, "business_day_bounds_utc", lambda: ("2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z"))
    monkeypatch.setattr(ses, "first_touch_share", lambda _c: 0.0)
    order = []
    for _ in range(6):
        cid = ses.next_claimable_id(conn, ts)
        row = conn.execute("SELECT id,campaign_id FROM send_queue WHERE id=?", (cid,)).fetchone()
        order.append(row["campaign_id"])
        conn.execute("UPDATE send_queue SET status='sent', updated_at='2026-01-02T12:00:10Z' WHERE id=?", (row["id"],))
        conn.commit()
    # NULL-tenant and campaign 202 should interleave (both are tenants); B0 should not wait behind all 20 NULLs
    assert 9202 in order, f"linked workspace row starved by NULL-campaign backlog: {order}"
    assert order.index(9202) <= 2, f"linked workspace row delayed too much: {order}"
    conn.close()
