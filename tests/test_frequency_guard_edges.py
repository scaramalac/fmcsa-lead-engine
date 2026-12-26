"""QWEN-036: cross-workspace frequency guard edge cases (synthetic, no network)."""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest


def _mk_db(tmp_path):
    db_path = tmp_path / "outreach.db"
    import app.outreach as outreach
    import app.ses as ses
    import app.workspaces as ws

    outreach.OUTREACH_DB_PATH = db_path
    ses.OUTREACH_DB_PATH = db_path
    outreach.init_outreach_db()
    c = ses.connect()
    ses._ensure_schema(c)
    c.close()

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(conn)
    ids = ws.bootstrap_base_workspaces(conn, operator_email="o@example.test")
    tp = ids["truck-provider"]
    cy = ids["cybersecurity"]
    # two workspaces, one sender each
    conn.execute(
        "INSERT INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES(1,'tp','a@tp.test','A',100,1,'2026-01-01',0,?)",
        (tp,),
    )
    conn.execute(
        "INSERT INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES(2,'cy','b@cy.test','B',100,1,'2026-01-01',0,?)",
        (cy,),
    )
    conn.commit()
    return conn, ws, tp, cy


def _sent(conn, *, dot, recipient, sender_account_id, created_at):
    conn.execute(
        """INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,sender_account_id)
           VALUES(?,?,?,?, 'sent', ?, ?)""",
        (dot, recipient, "s", "b", created_at, sender_account_id),
    )
    conn.commit()


class _FixedDateTime(datetime):
    fixed_now = datetime(2026, 6, 16, 15, 0, 0)

    @classmethod
    def utcnow(cls):
        return cls.fixed_now

    @classmethod
    def fromisoformat(cls, s):
        # preserve stdlib behavior for parsing
        return datetime.fromisoformat(s)


def _pin_now(monkeypatch, ws_mod, fixed):
    class _DT(datetime):
        @classmethod
        def utcnow(cls):
            return fixed

        @classmethod
        def fromisoformat(cls, s):
            return datetime.fromisoformat(s)

    monkeypatch.setattr(ws_mod, "datetime", _DT)


def test_cross_workspace_blocks_within_window_never_double_mail(tmp_path, monkeypatch):
    conn, ws, tp, cy = _mk_db(tmp_path)
    fixed = datetime(2026, 6, 16, 15, 0, 0)
    _pin_now(monkeypatch, ws, fixed)
    _sent(conn, dot="D1", recipient="person@example.test", sender_account_id=1, created_at="2026-06-14T15:00:00Z")  # 2 days ago, workspace A

    blocked = ws.shared_frequency_check(conn, "person@example.test", cy, min_days=7)

    assert blocked["eligible"] is False
    assert blocked["reason"] == "shared_frequency_guard"
    assert blocked["next_eligible_days"] == pytest.approx(5.0, abs=0.05)
    # same-workspace send does NOT block itself (guard is cross-business only)
    same = ws.shared_frequency_check(conn, "person@example.test", tp, min_days=7)
    assert same["eligible"] is True
    conn.close()


def test_window_expiry_repermits(tmp_path, monkeypatch):
    conn, ws, tp, cy = _mk_db(tmp_path)
    fixed = datetime(2026, 6, 16, 15, 0, 0)
    _pin_now(monkeypatch, ws, fixed)
    _sent(conn, dot="D1", recipient="person@example.test", sender_account_id=1, created_at="2026-06-01T15:00:00Z")  # 15 days ago

    allowed = ws.shared_frequency_check(conn, "person@example.test", cy, min_days=7)

    assert allowed["eligible"] is True
    assert "reason" not in allowed
    conn.close()


def test_different_recipients_same_domain_are_independent(tmp_path, monkeypatch):
    conn, ws, tp, cy = _mk_db(tmp_path)
    fixed = datetime(2026, 6, 16, 15, 0, 0)
    _pin_now(monkeypatch, ws, fixed)
    _sent(conn, dot="D1", recipient="alice@example.test", sender_account_id=1, created_at="2026-06-15T15:00:00Z")

    # different mailbox at same domain must NOT be blocked by alice's recent send
    other = ws.shared_frequency_check(conn, "bob@example.test", cy, min_days=7)
    same = ws.shared_frequency_check(conn, "alice@example.test", cy, min_days=7)

    assert other["eligible"] is True
    assert same["eligible"] is False
    conn.close()


def test_case_insensitive_recipient_match(tmp_path, monkeypatch):
    conn, ws, tp, cy = _mk_db(tmp_path)
    fixed = datetime(2026, 6, 16, 15, 0, 0)
    _pin_now(monkeypatch, ws, fixed)
    _sent(conn, dot="D1", recipient="Person@Example.TEST", sender_account_id=1, created_at="2026-06-15T12:00:00Z")

    blocked = ws.shared_frequency_check(conn, "  PERSON@example.test  ", cy, min_days=7)

    assert blocked["eligible"] is False
    assert blocked["reason"] == "shared_frequency_guard"
    conn.close()


def test_null_empty_recipient_never_crash_or_overblock(tmp_path, monkeypatch):
    conn, ws, tp, cy = _mk_db(tmp_path)
    fixed = datetime(2026, 6, 16, 15, 0, 0)
    _pin_now(monkeypatch, ws, fixed)
    # even if some other recipient was mailed recently, empty/null checks must not over-block
    _sent(conn, dot="D1", recipient="person@example.test", sender_account_id=1, created_at="2026-06-15T15:00:00Z")

    assert ws.shared_frequency_check(conn, "", cy, min_days=7) == {"eligible": True}
    assert ws.shared_frequency_check(conn, "   ", cy, min_days=7) == {"eligible": True}
    assert ws.shared_frequency_check(conn, None, cy, min_days=7) == {"eligible": True}
    conn.close()


def test_unreadable_history_fails_open_not_crash(tmp_path, monkeypatch):
    # defensive: if sent_messages schema is broken/missing, guard fails open (never crash dispatch path)
    db_path = tmp_path / "broken.db"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    import app.workspaces as ws

    res = ws.shared_frequency_check(conn, "person@example.test", 99, min_days=7)
    assert res["eligible"] is True
    conn.close()
