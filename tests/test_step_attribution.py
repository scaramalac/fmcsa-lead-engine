"""QWEN-071: per-step funnel attribution conservation proofs.

Pins ACTUAL behavior of ses_analytics per_step + totals:
- conservation: sum(per_step.sent) equals total sent rows in same scope (all-time window,
  step_order < 90, workspace-scoped) and matches totals.sent for period=all.
- historical integrity: a send is attributed to the step_order stored on the sent row even
  after template content is edited later (attribution is by row.step_order, not template).
- A/B variant splits attribute to the correct step (grouped by step_order), not by variant
  template id.
- reply attribution: replied_at on a sent row is attributed to that row's step_order (the
  step that produced the send), not a different step.
- workspace scoping on every aggregate (per_step and totals).

Synthetic only, no network.
"""
import sqlite3
from datetime import datetime, timedelta

from app import ses


def _db(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", tmp_path / "fmcsa.db", raising=False)
    monkeypatch.setattr(ses, "_FMCSA_ATTACHED", False, raising=False)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE sent_messages(
            id INTEGER PRIMARY KEY,
            dot_number TEXT,
            template_id INTEGER,
            sender_account_id INTEGER,
            recipient TEXT,
            subject TEXT,
            status TEXT,
            created_at TEXT,
            opened_at TEXT,
            open_count INTEGER DEFAULT 0,
            clicked_at TEXT,
            replied_at TEXT,
            bounced_at TEXT,
            complained_at TEXT,
            bot_open INTEGER DEFAULT 0,
            bot_click INTEGER DEFAULT 0,
            step_order INTEGER DEFAULT 1,
            body_hash TEXT,
            body TEXT
        );
        CREATE TABLE templates(id INTEGER PRIMARY KEY, name TEXT, body TEXT);
        CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE send_queue(id INTEGER PRIMARY KEY, status TEXT, scheduled_at TEXT, sender_account_id INTEGER);
        CREATE TABLE replies(id INTEGER PRIMARY KEY, dot_number TEXT, classification TEXT, body TEXT, created_at TEXT, account_email TEXT);
        CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT);
        CREATE TABLE inbound_leads(id INTEGER PRIMARY KEY, status TEXT, created_at TEXT);
        CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY, sender_email TEXT, enabled INTEGER DEFAULT 1, provider TEXT, workspace_id INTEGER, daily_limit INTEGER DEFAULT 50);
        CREATE TABLE blacklist_checks(id INTEGER PRIMARY KEY, domain TEXT, list_name TEXT, listed INTEGER DEFAULT 0);
        CREATE TABLE signed_carriers(id INTEGER PRIMARY KEY, weekly_gross REAL DEFAULT 0);
        CREATE TABLE placement_probes(id INTEGER PRIMARY KEY);
        """
    )
    conn.commit()
    conn.close()
    return db


def _connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ses._reg_clock(conn)
    return conn


def _patch_common(monkeypatch, db):
    monkeypatch.setattr(ses, "connect", lambda: _connect(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "legacy_workspace_view", lambda ws: True)


def _seed_accounts(conn):
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ws1.com',1,'ses',1)")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(2,'b@ws2.com',1,'ses',2)")


def _insert_sent(conn, *, dot, sender_account_id=1, template_id=1, step_order=1, created_at, opened_at=None, replied_at=None, bounced_at=None, bot_open=0, status="sent", body="hello", body_hash="h1"):
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,replied_at,bounced_at,bot_open,bot_click,step_order,body,body_hash)
           VALUES(?,?,?,?,?,?,?,?,1,?,?,?,0,?,?,?)""",
        (dot, template_id, sender_account_id, f"{dot.lower()}@x.com", "S", status, created_at, opened_at, replied_at, bounced_at, bot_open, step_order, body, body_hash),
    )


def test_per_step_sum_equals_total_sends_same_window(tmp_path, monkeypatch):
    """Sum of per_step.sent equals total campaign sends for the same (all-time) window; no lost/double rows."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    now = datetime.utcnow()
    # 7 sends across steps 0,1,2,3 (all < 90) within all-time window
    rows = [
        ("D0", 0, (now - timedelta(days=10)).isoformat(timespec="seconds") + "Z"),
        ("D1a", 1, (now - timedelta(days=9)).isoformat(timespec="seconds") + "Z"),
        ("D1b", 1, (now - timedelta(days=8)).isoformat(timespec="seconds") + "Z"),
        ("D2a", 2, (now - timedelta(days=7)).isoformat(timespec="seconds") + "Z"),
        ("D2b", 2, (now - timedelta(days=6)).isoformat(timespec="seconds") + "Z"),
        ("D2c", 2, (now - timedelta(days=5)).isoformat(timespec="seconds") + "Z"),
        ("D3", 3, (now - timedelta(days=4)).isoformat(timespec="seconds") + "Z"),
    ]
    for dot, step, created in rows:
        _insert_sent(conn, dot=dot, step_order=step, created_at=created)
    # one failed row must NOT be counted
    _insert_sent(conn, dot="DFail", step_order=1, created_at=(now - timedelta(days=3)).isoformat(timespec="seconds") + "Z", status="failed")
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)
    res = ses.ses_analytics(period="all", workspace="")
    per_step = res["per_step"]
    totals = res["totals"]

    assert sum(int(r["sent"]) for r in per_step) == 7
    assert int(totals["sent"]) == 7
    # conservation: per-step sum == unbucketed total for same (all-time) window
    assert sum(int(r["sent"]) for r in per_step) == int(totals["sent"])
    # no double-count / no lost: each step count matches inserted
    by_step = {int(r["step_order"]): int(r["sent"]) for r in per_step}
    assert by_step == {0: 1, 1: 2, 2: 3, 3: 1}


def test_historical_integrity_step_attribution_survives_template_edit(tmp_path, monkeypatch):
    """A send is attributed to the step_order that produced it even when template is edited AFTER the send."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    now = datetime.utcnow()
    conn.execute("INSERT INTO templates(id,name,body) VALUES(10,'orig','Original body')")
    _insert_sent(conn, dot="H1", template_id=10, step_order=1, created_at=(now - timedelta(days=2)).isoformat(timespec="seconds") + "Z",
                 body="Original body", body_hash="orig_hash")
    conn.commit()
    # Edit template AFTER the send (historical mutation)
    conn.execute("UPDATE templates SET body='EDITED body', name='edited' WHERE id=10")
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)
    res = ses.ses_analytics(period="all", workspace="")
    per_step = res["per_step"]
    by_step = {int(r["step_order"]): int(r["sent"]) for r in per_step}
    # still attributed to step 1 (row.step_order), not lost/moved
    assert by_step.get(1) == 1
    assert sum(int(r["sent"]) for r in per_step) == 1
    # totals unchanged
    assert int(res["totals"]["sent"]) == 1


def test_ab_variant_splits_attribute_to_correct_step_not_variant_template(tmp_path, monkeypatch):
    """A/B variant splits attribute to the correct step, not the variant template id."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    now = datetime.utcnow()
    # Step 1: two different template variants (A/B) — both are step 1 sends
    _insert_sent(conn, dot="V1", template_id=101, step_order=1, created_at=(now - timedelta(days=5)).isoformat(timespec="seconds") + "Z", body="Variant A", body_hash="ha")
    _insert_sent(conn, dot="V2", template_id=102, step_order=1, created_at=(now - timedelta(days=5)).isoformat(timespec="seconds") + "Z", body="Variant B", body_hash="hb")
    # Step 2: one send using template 101 again (bump) — must attribute to step 2, not step 1 / not template
    _insert_sent(conn, dot="V1", template_id=101, step_order=2, created_at=(now - timedelta(days=2)).isoformat(timespec="seconds") + "Z", body="Variant A bump", body_hash="ha2")
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)
    res = ses.ses_analytics(period="all", workspace="")
    by_step = {int(r["step_order"]): int(r["sent"]) for r in res["per_step"]}
    # step 1 gets both A/B variants (2 sends), step 2 gets the bump (1) — attributed by step_order
    assert by_step.get(1) == 2
    assert by_step.get(2) == 1
    assert sum(int(r["sent"]) for r in res["per_step"]) == 3
    # per_template splits by template id (separate concern) — confirms variants are distinct templates
    by_tpl = {int(r["template_id"]): int(r["sent"]) for r in res["per_template"]}
    assert by_tpl.get(101) == 2  # variant A used at step 1 and step 2
    assert by_tpl.get(102) == 1  # variant B used at step 1 only


def test_reply_attribution_joins_to_step_that_preceded_reply(tmp_path, monkeypatch):
    """Reply attribution is on the sent row that actually got the reply (its step_order)."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    now = datetime.utcnow()
    # Step 1 got the reply (replied_at set on that row) — step 2 was sent but no reply
    _insert_sent(conn, dot="R1", step_order=1, created_at=(now - timedelta(days=5)).isoformat(timespec="seconds") + "Z",
                 opened_at=(now - timedelta(days=5, hours=-1)).isoformat(timespec="seconds") + "Z",
                 replied_at=(now - timedelta(days=4)).isoformat(timespec="seconds") + "Z")
    _insert_sent(conn, dot="R1", step_order=2, created_at=(now - timedelta(days=2)).isoformat(timespec="seconds") + "Z",
                 opened_at=(now - timedelta(days=2, hours=-1)).isoformat(timespec="seconds") + "Z",
                 replied_at=None)
    # Another lead: step 2 is the one that got reply
    _insert_sent(conn, dot="R2", step_order=1, created_at=(now - timedelta(days=6)).isoformat(timespec="seconds") + "Z", replied_at=None)
    _insert_sent(conn, dot="R2", step_order=2, created_at=(now - timedelta(days=3)).isoformat(timespec="seconds") + "Z",
                 replied_at=(now - timedelta(days=1)).isoformat(timespec="seconds") + "Z")
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)
    res = ses.ses_analytics(period="all", workspace="")
    by_step = {int(r["step_order"]): r for r in res["per_step"]}
    # step 1: 2 sends, 1 reply (R1). step 2: 2 sends, 1 reply (R2).
    assert int(by_step[1]["sent"]) == 2
    assert int(by_step[1]["replied"]) == 1
    assert int(by_step[2]["sent"]) == 2
    assert int(by_step[2]["replied"]) == 1
    # conservation still holds
    assert sum(int(r["sent"]) for r in res["per_step"]) == int(res["totals"]["sent"])
    assert sum(int(r["replied"]) for r in res["per_step"]) == int(res["totals"]["replied"])


def test_workspace_scoping_on_every_aggregate(tmp_path, monkeypatch):
    """Workspace scoping applies to per_step and totals; no foreign rows."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    now = datetime.utcnow()
    # ws1
    _insert_sent(conn, dot="W1A", sender_account_id=1, step_order=1, created_at=(now - timedelta(days=2)).isoformat(timespec="seconds") + "Z")
    _insert_sent(conn, dot="W1B", sender_account_id=1, step_order=2, created_at=(now - timedelta(days=1)).isoformat(timespec="seconds") + "Z",
                 replied_at=(now - timedelta(hours=12)).isoformat(timespec="seconds") + "Z")
    # ws2 (foreign)
    for i in range(4):
        _insert_sent(conn, dot=f"W2{i}", sender_account_id=2, step_order=1, created_at=(now - timedelta(days=2)).isoformat(timespec="seconds") + "Z")
    _insert_sent(conn, dot="W2X", sender_account_id=2, step_order=3, created_at=(now - timedelta(days=1)).isoformat(timespec="seconds") + "Z")
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)

    r1 = ses.ses_analytics(period="all", workspace="1")
    by1 = {int(r["step_order"]): int(r["sent"]) for r in r1["per_step"]}
    assert by1 == {1: 1, 2: 1}
    assert int(r1["totals"]["sent"]) == 2
    assert sum(int(r["sent"]) for r in r1["per_step"]) == int(r1["totals"]["sent"])
    assert sum(int(r["replied"]) for r in r1["per_step"]) == int(r1["totals"]["replied"]) == 1

    r2 = ses.ses_analytics(period="all", workspace="2")
    by2 = {int(r["step_order"]): int(r["sent"]) for r in r2["per_step"]}
    assert by2 == {1: 4, 3: 1}
    assert int(r2["totals"]["sent"]) == 5
    assert sum(int(r["sent"]) for r in r2["per_step"]) == int(r2["totals"]["sent"])
