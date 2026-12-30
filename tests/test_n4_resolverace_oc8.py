"""n4-03 (OC-8): resolve-race fix verification (verify-only).

Targets: app/ses.py resolve_reply + db_write_retry (PR #312).
Probes: jitter decorrelates, fallback read-back stale/wrong?, reopen+resolve race,
resolve+classify race, 409 path trigger, other unprotected read-then-write endpoints.
"""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest


def _mk_conn(tmp_path):
    db = tmp_path / "outreach.db"
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE replies(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            sender TEXT,
            subject TEXT,
            snippet TEXT,
            account_email TEXT,
            classification TEXT,
            drafted_reply TEXT,
            created_at TEXT,
            resolved_at TEXT,
            resolved_by TEXT,
            resolution_type TEXT,
            resolution_note TEXT,
            responded_at TEXT,
            worked_at TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE outreach_events(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, event_type TEXT, channel TEXT, template_id TEXT, sequence_id TEXT, notes TEXT, created_at TEXT)"""
    )
    conn.execute("""CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, sequence_id INTEGER, status TEXT, updated_at TEXT)""")
    conn.execute("""CREATE TABLE sequences(id INTEGER PRIMARY KEY, name TEXT, positive_sequence_id INTEGER, negative_sequence_id INTEGER)""")
    conn.execute("""CREATE TABLE send_queue(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, status TEXT, error TEXT, updated_at TEXT)""")
    conn.commit()
    return conn, db


def _fake_request():
    return SimpleNamespace(headers={}, cookies={}, client=SimpleNamespace(host="127.0.0.1"))


def test_db_write_retry_jitter_decorrelates(monkeypatch):
    from app import ses
    import time as _t
    import random as _r

    sleeps = []
    seq = iter([0.0, 1.0, 0.0, 1.0, 0.0, 1.0])
    monkeypatch.setattr(_t, "sleep", lambda s: sleeps.append(round(s, 6)))
    monkeypatch.setattr(_r, "random", lambda: next(seq))

    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 4:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    res = ses.db_write_retry(flaky, attempts=5, base_delay=0.7)
    assert res == "ok"
    assert sleeps == [
        round(0.7 * 1 * (0.5 + 0.0), 6),
        round(0.7 * 2 * (0.5 + 1.0), 6),
        round(0.7 * 3 * (0.5 + 0.0), 6),
    ]
    assert len(set(sleeps)) == len(sleeps)


def test_db_write_retry_raises_non_locked_immediately(monkeypatch):
    from app import ses
    import time as _t

    sleeps = []
    monkeypatch.setattr(_t, "sleep", lambda s: sleeps.append(s))

    def boom():
        raise sqlite3.OperationalError("disk I/O error")

    with pytest.raises(sqlite3.OperationalError):
        ses.db_write_retry(boom, attempts=5)
    assert sleeps == []


def test_resolve_reply_fallback_returns_winner_not_stale(monkeypatch, tmp_path):
    # When retries exhausted after lock contention, fallback must return current winner row.
    import app.ses as ses

    conn, db = _mk_conn(tmp_path)
    conn.execute("INSERT INTO replies(id,dot_number,sender,subject,snippet,account_email,created_at) VALUES(1,'D1','a@example.test','s','sn','owner@example.test','2026-01-01T00:00:00+00:00')")
    conn.execute("INSERT INTO replies(id,dot_number,sender,subject,snippet,account_email,created_at) VALUES(2,'D2','b@example.test','s','sn','owner@example.test','2026-01-01T00:00:00+00:00')")
    conn.commit()
    conn.close()

    import app.outreach as outreach
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db)
    monkeypatch.setattr(ses, "_resolve_actor", lambda req: "owner@example.test")
    monkeypatch.setattr(ses, "_enforce_reply_mutation", lambda conn, reply, email: None)
    monkeypatch.setattr(ses, "_ensure_schema", lambda conn: None)

    c2 = sqlite3.connect(str(db))
    c2.execute("UPDATE replies SET resolved_at='2026-01-01T01:00:00+00:00', resolved_by='winner@example.test', resolution_type='resolved', resolution_note='won' WHERE id=1")
    c2.commit()
    c2.close()

    def always_locked(fn, attempts=5, base_delay=0.7):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(ses, "db_write_retry", always_locked)

    row = ses.resolve_reply(1, _fake_request(), {"resolution": "resolved", "note": "loser"})
    assert row["resolved_at"] == "2026-01-01T01:00:00+00:00"
    assert row["resolved_by"] == "winner@example.test"
    assert row["resolution_type"] == "resolved"
    assert row["resolution_note"] == "won"


def test_resolve_reply_409_when_exhausted_and_not_resolved(monkeypatch, tmp_path):
    import app.ses as ses
    from fastapi import HTTPException

    conn, db = _mk_conn(tmp_path)
    conn.execute("INSERT INTO replies(id,dot_number,sender,subject,snippet,account_email,created_at) VALUES(1,'D1','a@example.test','s','sn','owner@example.test','2026-01-01T00:00:00+00:00')")
    conn.commit()
    conn.close()

    import app.outreach as outreach
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db)
    monkeypatch.setattr(ses, "_resolve_actor", lambda req: "owner@example.test")
    monkeypatch.setattr(ses, "_enforce_reply_mutation", lambda conn, reply, email: None)
    monkeypatch.setattr(ses, "_ensure_schema", lambda conn: None)

    def always_locked(fn, attempts=5, base_delay=0.7):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(ses, "db_write_retry", always_locked)

    with pytest.raises(HTTPException) as ei:
        ses.resolve_reply(1, _fake_request(), {"resolution": "resolved"})
    assert ei.value.status_code == 409
    assert "conflict" in ei.value.detail.lower()


def test_reopen_resolve_race_reopen_can_clobber_resolution(monkeypatch, tmp_path):
    # Probe: reopen_reply has no retry/guard and clears blindly; if it lands after resolve, it wipes resolution.
    import app.ses as ses

    conn, db = _mk_conn(tmp_path)
    conn.execute("INSERT INTO replies(id,dot_number,sender,subject,snippet,account_email,created_at) VALUES(1,'D1','a@example.test','s','sn','owner@example.test','2026-01-01T00:00:00+00:00')")
    conn.commit()
    conn.close()

    import app.outreach as outreach
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db)
    monkeypatch.setattr(ses, "_resolve_actor", lambda req: "owner@example.test")
    monkeypatch.setattr(ses, "_enforce_reply_mutation", lambda conn, reply, email: None)
    monkeypatch.setattr(ses, "_ensure_schema", lambda conn: None)

    row = ses.resolve_reply(1, _fake_request(), {"resolution": "resolved", "note": "done"})
    assert row["resolved_at"] is not None
    out = ses.reopen_reply(1, _fake_request())
    assert out["resolved_at"] is None
    c = sqlite3.connect(str(db))
    c.row_factory = sqlite3.Row
    final = c.execute("SELECT resolved_at, resolved_by, resolution_type, resolution_note FROM replies WHERE id=1").fetchone()
    c.close()
    assert final["resolved_at"] is None
    assert final["resolved_by"] == ""
    assert final["resolution_type"] == ""


def test_resolve_then_reopen_then_resolve_new_resolution(monkeypatch, tmp_path):
    # After reopen clears, a later resolve sets new state (original timestamp lost) - documents design.
    import app.ses as ses

    conn, db = _mk_conn(tmp_path)
    conn.execute("INSERT INTO replies(id,dot_number,sender,subject,snippet,account_email,created_at) VALUES(1,'D1','a@example.test','s','sn','owner@example.test','2026-01-01T00:00:00+00:00')")
    conn.commit()
    conn.close()
    import app.outreach as outreach
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db)
    monkeypatch.setattr(ses, "_resolve_actor", lambda req: "owner@example.test")
    monkeypatch.setattr(ses, "_enforce_reply_mutation", lambda conn, reply, email: None)
    monkeypatch.setattr(ses, "_ensure_schema", lambda conn: None)

    r1 = ses.resolve_reply(1, _fake_request(), {"resolution": "resolved", "note": "first"})
    assert r1["resolution_type"] == "resolved"
    ses.reopen_reply(1, _fake_request())
    r2 = ses.resolve_reply(1, _fake_request(), {"resolution": "no_action", "note": "second"})
    assert r2["resolved_at"] is not None
    assert r2["resolution_type"] == "no_action"
    assert r2["resolution_note"] == "second"


def test_classify_reply_has_no_lock_retry_and_can_conflict_with_resolve():
    # Probe source-level: classify_reply writes replies without db_write_retry; resolve path does.
    from pathlib import Path

    src = Path("app/ses.py").read_text(encoding="utf-8")
    c_start = src.find("def classify_reply(")
    c_end = src.find("\ndef ", c_start + 1)
    classify_block = src[c_start:c_end]
    assert "db_write_retry" not in classify_block
    assert "UPDATE replies SET classification" in classify_block
    r_start = src.find("def resolve_reply(")
    r_end = src.find("def reopen_reply(", r_start)
    resolve_block = src[r_start:r_end]
    assert "db_write_retry" in resolve_block


def test_reopen_has_lock_retry_source_level():
    # INVERTED (n4 integration): pinned the vulnerable pattern pre-fix; now pins the fix —
    # reopen MUST route through db_write_retry so concurrent resolves never 500.
    from pathlib import Path

    src = Path("app/ses.py").read_text(encoding="utf-8")
    r_start = src.find("def reopen_reply(")
    r_end = src.find("def thread_sla_map(", r_start)
    block = src[r_start:r_end]
    assert "db_write_retry" in block
    assert "UPDATE replies SET resolved_at=NULL" in block


def test_resolve_reply_uses_idempotent_first_wins_sql():
    # The UPDATE uses COALESCE/CASE WHEN resolved_at IS NULL THEN ... so first resolution wins.
    from pathlib import Path

    src = Path("app/ses.py").read_text(encoding="utf-8")
    r_start = src.find("def resolve_reply(")
    r_end = src.find("def reopen_reply(", r_start)
    block = src[r_start:r_end]
    assert "resolved_at=coalesce(resolved_at,?)" in block
    assert "CASE WHEN resolved_at IS NULL THEN ? ELSE resolved_by END" in block
    assert "CASE WHEN resolved_at IS NULL THEN ? ELSE resolution_type END" in block
    assert "CASE WHEN resolved_at IS NULL THEN ? ELSE resolution_note END" in block
