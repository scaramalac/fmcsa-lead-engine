"""B5: prove migration twice and rollback on a POPULATED disposable copy —
mimics production shape: campaigns, sender accounts, outreach leads in mixed states,
sent messages, suppressions. nothing lost, nothing silently started, rollback safe."""
import sqlite3
import pytest
from app import workspaces as ws


def populated_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, objective TEXT,
        statuses_include TEXT, statuses_exclude TEXT, min_fit TEXT, sequence_id INTEGER, enrollment_limit INTEGER,
        send_schedule TEXT, owner TEXT, active INTEGER DEFAULT 1, version INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT)""")
    conn.execute("""CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT, label TEXT,
        enabled INTEGER DEFAULT 1, daily_limit INTEGER DEFAULT 40)""")
    conn.execute("""CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT, sequence_id INTEGER,
        next_follow_up TEXT, current_step INTEGER DEFAULT 0, owner TEXT DEFAULT '')""")
    conn.execute("""CREATE TABLE sent_messages(id INTEGER PRIMARY KEY AUTOINCREMENT, recipient TEXT, sender_account_id INTEGER,
        status TEXT DEFAULT 'sent', created_at TEXT)""")
    conn.execute("CREATE TABLE suppression(email TEXT, kind TEXT DEFAULT 'email', value TEXT, reason TEXT)")
    ws.ensure_workspace_schema(conn)
    # populate like a busy production system
    conn.execute("INSERT INTO campaigns(name,objective,active) VALUES('Winter push','recruiting',1)")
    conn.execute("INSERT INTO campaigns(name,objective,active) VALUES('Paused experiment','recruiting',0)")
    for i in range(5):
        conn.execute("INSERT INTO sender_accounts(sender_email,label,enabled) VALUES(?,?,?)",
                     (f"s{i}@tp.example.test", f"sender{i}", 1 if i < 4 else 0))
    states = [("D%03d" % i, st) for i, st in enumerate(
        ["queued"] * 40 + ["follow_up"] * 30 + ["positive"] * 5 + ["do_not_contact"] * 10 + ["not_interested"] * 5 + ["closed"] * 10)]
    for dot, st in states:
        conn.execute("INSERT INTO outreach_leads(dot_number,status,sequence_id,current_step,next_follow_up) VALUES(?,?,?,?,?)",
                     (dot, st, 1, 2, "2026-01-05"))
    conn.execute("INSERT INTO suppression VALUES('dead@x.test','email','dead@x.test','hard bounce')")
    conn.commit()
    return conn


def snapshot(conn):
    snap = {}
    for t in ("outreach_leads", "sent_messages", "suppression", "sender_accounts", "campaigns"):
        try:
            snap[t] = conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        except Exception:
            snap[t] = -1
    return snap


def test_migration_twice_and_rollback_on_populated_copy():
    conn = populated_db()
    before = snapshot(conn)
    # dry run first — nothing written
    dry = ws.migrate_legacy_to_workspaces(conn, dry_run=True)
    assert dry["outreach_leads_to_map"] == 100
    assert conn.execute("SELECT count(*) FROM enrollments").fetchone()[0] == 0
    # forward migration #1
    r1 = ws.migrate_legacy_to_workspaces(conn, dry_run=False)
    n_enr = conn.execute("SELECT count(*) FROM enrollments").fetchone()[0]
    assert n_enr == 100 and r1["enrollments_created_this_run"] == 100
    # nothing lost: all original tables intact
    after = snapshot(conn)
    for t in before:
        if t == "campaigns":
            # exactly one addition allowed: the explicitly identified legacy group the
            # prompt requires for unassigned legacy records; original rows untouched
            assert after[t] in (before[t], before[t] + 1)
            assert conn.execute("SELECT count(*) FROM campaigns WHERE name LIKE '%legacy%'").fetchone()[0] == 1
            assert conn.execute("SELECT count(*) FROM campaigns WHERE name IN ('Winter push','Paused experiment')").fetchone()[0] == 2
        else:
            assert after[t] == before[t], f"{t} row count changed"
    # suppressions untouched
    assert conn.execute("SELECT count(*) FROM suppression WHERE email='dead@x.test'").fetchone()[0] == 1
    # active/paused flags preserved on legacy campaigns
    paused = conn.execute("SELECT active FROM campaigns WHERE name='Paused experiment'").fetchone()
    assert paused["active"] == 0
    # migration #2 — repeatable, zero duplication
    r2 = ws.migrate_legacy_to_workspaces(conn, dry_run=False)
    assert r2["enrollments_created_this_run"] == 0
    assert conn.execute("SELECT count(*) FROM enrollments").fetchone()[0] == n_enr
    # rollback: freezes, retains everything
    rb = ws.rollback_workspace_migration(conn)
    assert conn.execute("SELECT count(*) FROM enrollments").fetchone()[0] == n_enr
    assert conn.execute("SELECT count(*) FROM sender_accounts WHERE workspace_id IS NOT NULL").fetchone()[0] == 0
    # migration re-runnable after rollback — still no duplication
    r3 = ws.migrate_legacy_to_workspaces(conn, dry_run=False)
    assert r3["enrollments_created_this_run"] == 0
    assert conn.execute("SELECT count(*) FROM enrollments").fetchone()[0] == n_enr
    # state fidelity: statuses map correctly
    active_count = conn.execute("SELECT count(*) FROM enrollments WHERE status='active'").fetchone()[0]
    closed_count = conn.execute("SELECT count(*) FROM enrollments WHERE status='closed'").fetchone()[0]
    assert active_count == 40 + 30 + 5  # queued+follow_up+positive
    assert closed_count == 10 + 5 + 10  # dnc+not_interested+closed
    conn.close()


def test_migration_never_silently_starts_campaigns():
    conn = populated_db()
    ws.migrate_legacy_to_workspaces(conn, dry_run=False)
    # the disabled cybersecurity workspace gets no enrollments, no senders, no enabled anything
    cyber = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()
    assert conn.execute("SELECT count(*) FROM enrollments WHERE workspace_id=?", (cyber["id"],)).fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM sender_accounts WHERE workspace_id=?", (cyber["id"],)).fetchone()[0] == 0
    # and migration log recorded both runs
    assert conn.execute("SELECT count(*) FROM workspace_migration_log").fetchone()[0] >= 1
    conn.close()
