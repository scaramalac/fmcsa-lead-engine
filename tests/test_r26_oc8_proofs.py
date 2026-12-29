"""ROUND-26 (OC-8): warm-lead hotlist adversarial proofs (synthetic, no network).

Surface: /api/ses/warm-leads (opened but not replied) hotlist.
Pins: bot-open filtering, recency ordering, leave-on-reply/suppression, workspace scoping.
"""
from __future__ import annotations

import sqlite3

import pytest


def _build_env(tmp_path):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    import app.outreach as outreach
    import app.ses as ses
    from app import workspaces as ws

    outreach.OUTREACH_DB_PATH = odb
    ses.OUTREACH_DB_PATH = odb
    outreach.FMCSA_DB_PATH = fdb
    ses.FMCSA_DB_PATH = fdb
    outreach.init_outreach_db()
    c = ses.connect()
    ses._ensure_schema(c)
    ws.ensure_workspace_schema(c)
    ws.bootstrap_base_workspaces(c, operator_email="o@example.test")
    c.execute(
        """CREATE TABLE IF NOT EXISTS suppressions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT, domain TEXT, reason TEXT, source TEXT, created_at TEXT)"""
    )
    c.commit()
    c.close()

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        """CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT,
  power_units INTEGER, has_email INTEGER, fit_category TEXT, qualifying_date TEXT,
  authority_status TEXT, usdot_status TEXT, company_officer TEXT, docket_number TEXT, email TEXT,
  phone TEXT, cell_phone TEXT)"""
    )
    for dot, email, phone in [
        ("D1", "d1@example.test", "5550000001"),
        ("D2", "d2@example.test", "5550000002"),
        ("D3", "d3@example.test", "5550000003"),
        ("D4", "d4@example.test", "5550000004"),
    ]:
        fc.execute(
            """INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,
               qualifying_date,authority_status,usdot_status,company_officer,docket_number,email,phone,cell_phone)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (dot, f"{dot} Co", email, "TX", 1, 1, "high_confidence", "2026-01-01", "Active", "", "Owner", "", email, phone, ""),
        )
    fc.commit()
    fc.close()
    return {"odb": odb, "fdb": fdb, "ses": ses, "outreach": outreach}


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


def _mk_sender(db, *, ws_id=1, email="sender@example.test", label="s1"):
    db.execute(
        """INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id)
           VALUES(?,?,?,?,1,?,0,?)""",
        (label, email, label, 2000, "2026-01-01T00:00:00+00:00", ws_id),
    )
    return db.execute("SELECT id FROM sender_accounts WHERE sender_email=?", (email,)).fetchone()["id"]


def _insert_sent(db, *, dot, sid, opened_at=None, last_opened_at=None, bot_open=0, replied_at=None, bounced_at=None,
                 status="sent", open_count=1, created_at="2026-01-01T10:00:00+00:00"):
    db.execute(
        """INSERT INTO sent_messages(dot_number,sender_account_id,status,opened_at,last_opened_at,bot_open,replied_at,bounced_at,open_count,created_at,recipient,subject,body)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (dot, sid, status, opened_at, last_opened_at, bot_open, replied_at, bounced_at, open_count, created_at,
         f"{dot.lower()}@example.test", "sub", "body"),
    )


def _warm_leads(env, **kwargs):
    return env["ses"].warm_leads(**kwargs)


def test_bot_open_excluded_human_open_included(tmp_path):
    env = _build_env(tmp_path)
    db = _conn(env)
    sid = _mk_sender(db, ws_id=1)
    _insert_sent(db, dot="D1", sid=sid, opened_at="2026-01-02T10:00:00+00:00", last_opened_at="2026-01-02T10:00:00+00:00",
                 bot_open=1, open_count=5)
    _insert_sent(db, dot="D2", sid=sid, opened_at="2026-01-02T10:05:00+00:00", last_opened_at="2026-01-02T10:05:00+00:00",
                 bot_open=0, open_count=2)
    # bot_open=0 but never opened_at should not qualify (not opened)
    _insert_sent(db, dot="D3", sid=sid, opened_at=None, last_opened_at=None,
                 bot_open=0, open_count=0)
    db.commit()
    db.close()

    res = _warm_leads(env, limit=100, workspace="")
    dots = [r["dot_number"] for r in res["rows"]]
    assert "D1" not in dots, "scanner/bot open must be excluded"
    assert "D2" in dots, "human open must be included"
    assert "D3" not in dots, "no open_at means not a warm lead"
    d2 = next(r for r in res["rows"] if r["dot_number"] == "D2")
    assert d2["human_opened_count"] == 1
    assert d2["total_opens"] == 2


def test_ordering_by_total_opens_then_last_open_desc(tmp_path):
    env = _build_env(tmp_path)
    db = _conn(env)
    sid = _mk_sender(db, ws_id=1)
    _insert_sent(db, dot="D1", sid=sid, opened_at="2026-01-05T10:00:00+00:00", last_opened_at="2026-01-05T10:00:00+00:00",
                 bot_open=0, open_count=1)
    _insert_sent(db, dot="D2", sid=sid, opened_at="2026-01-02T10:00:00+00:00", last_opened_at="2026-01-02T10:00:00+00:00",
                 bot_open=0, open_count=7)
    _insert_sent(db, dot="D3", sid=sid, opened_at="2026-01-01T10:00:00+00:00", last_opened_at="2026-01-01T10:00:00+00:00",
                 bot_open=0, open_count=1)
    db.commit()
    db.close()

    res = _warm_leads(env, limit=100, workspace="")
    dots = [r["dot_number"] for r in res["rows"]]
    assert dots.index("D2") < dots.index("D1")
    assert dots.index("D1") < dots.index("D3")


def test_lead_leaves_hotlist_on_reply_and_suppression(tmp_path):
    env = _build_env(tmp_path)
    db = _conn(env)
    sid = _mk_sender(db, ws_id=1)
    _insert_sent(db, dot="D1", sid=sid, opened_at="2026-01-02T10:00:00+00:00", last_opened_at="2026-01-02T10:00:00+00:00",
                 bot_open=0, open_count=3, replied_at="2026-01-03T10:00:00+00:00")
    _insert_sent(db, dot="D2", sid=sid, opened_at="2026-01-02T10:00:00+00:00", last_opened_at="2026-01-02T10:00:00+00:00",
                 bot_open=0, open_count=3)
    db.execute(
        """INSERT INTO replies(dot_number, sender, subject, snippet, account_email, created_at)
           VALUES(?,?,?,?,?,?)""",
        ("D2", "d2@example.test", "re", "hi", "inbox@example.test", "2026-01-03T10:00:00+00:00"),
    )
    _insert_sent(db, dot="D3", sid=sid, opened_at="2026-01-02T10:00:00+00:00", last_opened_at="2026-01-02T10:00:00+00:00",
                 bot_open=0, open_count=3)
    db.execute(
        """INSERT INTO outreach_leads(dot_number, status, created_at, updated_at)
           VALUES(?,?,?,?)""",
        ("D3", "do_not_contact", "2026-01-01T00:00:00+00:00", "2026-01-03T00:00:00+00:00"),
    )
    _insert_sent(db, dot="D4", sid=sid, opened_at="2026-01-02T10:00:00+00:00", last_opened_at="2026-01-02T10:00:00+00:00",
                 bot_open=0, open_count=1)
    db.commit()
    db.close()

    res = _warm_leads(env, limit=100, workspace="")
    dots = [r["dot_number"] for r in res["rows"]]
    assert "D1" not in dots
    assert "D2" not in dots
    assert "D3" not in dots
    assert dots == ["D4"]


def test_workspace_scoping_enforced(tmp_path):
    env = _build_env(tmp_path)
    db = _conn(env)
    sid1 = _mk_sender(db, ws_id=1, email="s1@ws1.test", label="ws1")
    sid2 = _mk_sender(db, ws_id=2, email="s2@ws2.test", label="ws2")
    _insert_sent(db, dot="D1", sid=sid1, opened_at="2026-01-02T10:00:00+00:00", last_opened_at="2026-01-02T10:00:00+00:00",
                 bot_open=0, open_count=2)
    _insert_sent(db, dot="D2", sid=sid2, opened_at="2026-01-02T11:00:00+00:00", last_opened_at="2026-01-02T11:00:00+00:00",
                 bot_open=0, open_count=5)
    db.commit()
    db.close()

    res_ws1 = _warm_leads(env, limit=100, workspace="1")
    dots_ws1 = [r["dot_number"] for r in res_ws1["rows"]]
    assert "D1" in dots_ws1
    assert "D2" not in dots_ws1

    res_ws2 = _warm_leads(env, limit=100, workspace="2")
    dots_ws2 = [r["dot_number"] for r in res_ws2["rows"]]
    assert "D2" in dots_ws2
    assert "D1" not in dots_ws2

    res_all = _warm_leads(env, limit=100, workspace="")
    dots_all = [r["dot_number"] for r in res_all["rows"]]
    assert "D1" in dots_all and "D2" in dots_all


@pytest.mark.xfail(strict=True, reason="DEFECT app/ses.py:12130-12147 warm_leads_csv accepts workspace param but never applies workspace_scope; cross-workspace leak")
def test_warm_leads_csv_respects_workspace_scoping(tmp_path):
    env = _build_env(tmp_path)
    db = _conn(env)
    sid1 = _mk_sender(db, ws_id=1, email="s1@ws1.test", label="ws1")
    sid2 = _mk_sender(db, ws_id=2, email="s2@ws2.test", label="ws2")
    _insert_sent(db, dot="D1", sid=sid1, opened_at="2026-01-02T10:00:00+00:00", last_opened_at="2026-01-02T10:00:00+00:00",
                 bot_open=0, open_count=2)
    _insert_sent(db, dot="D2", sid=sid2, opened_at="2026-01-02T11:00:00+00:00", last_opened_at="2026-01-02T11:00:00+00:00",
                 bot_open=0, open_count=5)
    db.commit()
    db.close()

    resp = env["ses"].warm_leads_csv(workspace="1")
    body = resp.body.decode("utf-8") if hasattr(resp, "body") else str(resp)
    # D2 belongs to workspace 2 and must not appear in workspace 1 CSV export
    assert "D2" not in body
    assert "D1" in body
