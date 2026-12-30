import os
import sqlite3

os.environ.setdefault("DISABLE_SCHEDULER", "1")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app import ses


def _mk_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE send_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            template_id INTEGER,
            sequence_id INTEGER,
            step_order INTEGER NOT NULL DEFAULT 0,
            recipient TEXT NOT NULL,
            subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            scheduled_at TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            sent_message_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            logical_id TEXT,
            sender_account_id INTEGER,
            campaign_id INTEGER,
            enrollment_id INTEGER
        );
        CREATE TABLE campaign_workspace_link(
            campaign_id INTEGER PRIMARY KEY,
            workspace_id INTEGER NOT NULL,
            lifecycle TEXT NOT NULL DEFAULT 'active',
            sending_enabled INTEGER NOT NULL DEFAULT 1,
            auto_enroll_enabled INTEGER NOT NULL DEFAULT 0,
            purpose TEXT NOT NULL DEFAULT '',
            approved_revision INTEGER,
            approval_confirmed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE workspace_settings(workspace_id INTEGER, key TEXT, value TEXT, updated_at TEXT, PRIMARY KEY(workspace_id,key));
        CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        """
    )
    return conn


def _ins(conn, qid, *, campaign_id, status="pending", scheduled="2026-01-01T10:00:00+00:00", step=1, updated="2026-01-01T10:00:00+00:00"):
    conn.execute(
        """INSERT INTO send_queue(id,dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,step_order,campaign_id)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (qid, str(qid), f"u{qid}@example.test", "s", "b", status, scheduled, 0, "", "2026-01-01T00:00:00+00:00", updated, step, campaign_id),
    )


def _link(conn, campaign_id, workspace_id):
    conn.execute(
        """INSERT OR REPLACE INTO campaign_workspace_link(campaign_id,workspace_id,created_at,updated_at)
           VALUES(?,?,?,?)""",
        (campaign_id, workspace_id, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
    )


def _claim_seq(conn, ts_now, n):
    out = []
    for _ in range(n):
        qid = ses.next_claimable_id(conn, ts_now)
        if qid is None:
            break
        conn.execute("UPDATE send_queue SET status='sent', updated_at=? WHERE id=?", (ts_now, qid))
        out.append(qid)
    return out


def test_claim_fairness_interleaves_two_workspaces_when_equal_backlog():
    conn = _mk_conn()
    _link(conn, 100, 1)
    _link(conn, 200, 2)
    for i in range(10):
        _ins(conn, 1000 + i, campaign_id=100, scheduled=f"2026-01-01T10:{i:02d}:00+00:00")
        _ins(conn, 2000 + i, campaign_id=200, scheduled=f"2026-01-01T10:{i:02d}:00+00:00")
    conn.commit()
    claimed = _claim_seq(conn, "2026-01-01T12:00:00+00:00", 10)
    ws = []
    for qid in claimed:
        row = conn.execute("SELECT campaign_id FROM send_queue WHERE id=?", (qid,)).fetchone()
        ws.append(1 if row["campaign_id"] == 100 else 2)
    assert ws.count(1) == 5
    assert ws.count(2) == 5
    runs = 1
    for a, b in zip(ws, ws[1:]):
        if a != b:
            runs += 1
    assert runs >= 8


def test_no_fairness_without_link_table_falls_back_global():
    conn = _mk_conn()
    conn.execute("DROP TABLE campaign_workspace_link")
    for i in range(5):
        _ins(conn, 100 + i, campaign_id=100, scheduled=f"2026-01-01T10:{i:02d}:00+00:00", step=1)
        _ins(conn, 200 + i, campaign_id=200, scheduled=f"2026-01-01T10:{i:02d}:00+00:00", step=1)
    conn.commit()
    claimed = _claim_seq(conn, "2026-01-01T12:00:00+00:00", 4)
    rows = [conn.execute("SELECT campaign_id FROM send_queue WHERE id=?", (qid,)).fetchone()["campaign_id"] for qid in claimed]
    assert len(rows) == 4


def test_single_workspace_can_monopolize_when_other_not_due():
    conn = _mk_conn()
    _link(conn, 100, 1)
    _link(conn, 200, 2)
    for i in range(5):
        _ins(conn, 100 + i, campaign_id=100, scheduled="2026-01-01T09:00:00+00:00")
        _ins(conn, 200 + i, campaign_id=200, scheduled="2026-01-01T23:00:00+00:00")
    conn.commit()
    claimed = _claim_seq(conn, "2026-01-01T12:00:00+00:00", 10)
    rows = [conn.execute("SELECT campaign_id FROM send_queue WHERE id=?", (qid,)).fetchone()["campaign_id"] for qid in claimed]
    assert rows == [100, 100, 100, 100, 100]


def test_null_campaign_rows_form_single_tenant_bucket():
    conn = _mk_conn()
    _link(conn, 100, 1)
    for i in range(5):
        _ins(conn, 100 + i, campaign_id=None, scheduled=f"2026-01-01T10:{i:02d}:00+00:00")
        _ins(conn, 200 + i, campaign_id=100, scheduled=f"2026-01-01T10:{i:02d}:00+00:00")
    conn.commit()
    claimed = _claim_seq(conn, "2026-01-01T12:00:00+00:00", 6)
    campaigns = [conn.execute("SELECT campaign_id FROM send_queue WHERE id=?", (qid,)).fetchone()["campaign_id"] for qid in claimed]
    assert campaigns.count(None) == 3
    assert campaigns.count(100) == 3


def test_large_backlog_workspace_catches_up_then_alternates():
    # "sent today" is counted by business_day_bounds_utc() (America/Chicago day containing now).
    # Use the real bounds so the test is deterministic relative to code behavior.
    conn = _mk_conn()
    day_start, _day_end = ses.business_day_bounds_utc()
    _link(conn, 100, 1)
    _link(conn, 200, 2)
    for i in range(100):
        _ins(conn, 5000 + i, campaign_id=100, status="sent", scheduled=day_start, updated=day_start)
    for i in range(10):
        _ins(conn, 1000 + i, campaign_id=100, scheduled=day_start)
        _ins(conn, 2000 + i, campaign_id=200, scheduled=day_start)
    conn.commit()
    claimed = _claim_seq(conn, day_start, 10)
    campaigns = [conn.execute("SELECT campaign_id FROM send_queue WHERE id=?", (qid,)).fetchone()["campaign_id"] for qid in claimed]
    assert campaigns[:10].count(200) == 10


def test_no_per_workspace_quota_only_sent_today_count_ordering():
    conn = _mk_conn()
    day_start, _day_end = ses.business_day_bounds_utc()
    _link(conn, 100, 1)
    _link(conn, 200, 2)
    _ins(conn, 9001, campaign_id=100, status="sent", scheduled=day_start, updated=day_start)
    for i in range(3):
        _ins(conn, 1000 + i, campaign_id=100, scheduled=day_start)
        _ins(conn, 2000 + i, campaign_id=200, scheduled=day_start)
    conn.commit()
    claimed = _claim_seq(conn, day_start, 4)
    campaigns = [conn.execute("SELECT campaign_id FROM send_queue WHERE id=?", (qid,)).fetchone()["campaign_id"] for qid in claimed]
    assert campaigns[0] == 200
    assert campaigns.count(100) >= 1
    assert campaigns.count(200) >= 2
