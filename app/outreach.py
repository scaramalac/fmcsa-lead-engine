"""Durable outreach CRM layer.

Kept in a separate SQLite database because the FMCSA lead database is rebuilt
atomically during refreshes. User-owned pipeline state must survive those rebuilds.
"""
from __future__ import annotations

import os
import csv
import io
import json
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Body
from fastapi.responses import StreamingResponse

ROOT = Path(__file__).resolve().parents[1]
OUTREACH_DB_PATH = ROOT / "data" / "outreach.db"
FMCSA_DB_PATH = ROOT / "data" / "fmcsa_leads.db"


def outreach_db_path() -> str:
    """env override read at CALL time so tests get disposable databases via
    monkeypatch.setenv without module-reload ordering games; production never sets it."""
    return os.environ.get("OUTREACH_DB_PATH") or str(OUTREACH_DB_PATH)


def fmcsa_db_path() -> str:
    return os.environ.get("FMCSA_DB_PATH") or str(FMCSA_DB_PATH)

STATUSES = [
    "queued",
    "contacted",
    "follow_up",
    "replied",
    "positive",
    "interested",
    "negotiating",
    "signed",
    "active",
    "nurture",
    "not_interested",
    "do_not_contact",
    "closed",
]

router = APIRouter()


def now_iso() -> str:
    from app.clock import now_iso as _clock_now_iso
    return _clock_now_iso()


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(outreach_db_path(), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    try:
        from app.clock import register_clock
        register_clock(conn)
    except Exception:
        pass
    return conn


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def init_outreach_db() -> None:
    Path(outreach_db_path()).parent.mkdir(exist_ok=True)
    conn = connect()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS outreach_leads (
                dot_number TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'queued',
                assigned_campaign TEXT NOT NULL DEFAULT 'default',
                notes TEXT NOT NULL DEFAULT '',
                next_follow_up TEXT,
                last_contacted_at TEXT,
                sequence_id INTEGER,
                current_step INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS outreach_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dot_number TEXT NOT NULL,
                event_type TEXT NOT NULL,
                channel TEXT,
                template_id INTEGER,
                sequence_id INTEGER,
                notes TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel TEXT NOT NULL CHECK(channel IN ('email','sms','call')),
                name TEXT NOT NULL,
                subject TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sequences (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sequence_steps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sequence_id INTEGER NOT NULL,
                step_order INTEGER NOT NULL,
                delay_days INTEGER NOT NULL DEFAULT 0,
                channel TEXT NOT NULL CHECK(channel IN ('email','sms','call')),
                template_id INTEGER,
                instructions TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS workspace_settings (
                workspace_id INTEGER NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY(workspace_id, key)
            );
            CREATE TABLE IF NOT EXISTS sent_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dot_number TEXT NOT NULL,
                template_id INTEGER,
                sequence_id INTEGER,
                step_order INTEGER,
                recipient TEXT NOT NULL,
                subject TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL DEFAULT '',
                provider_message_id TEXT NOT NULL DEFAULT '',
                tracking_token TEXT NOT NULL DEFAULT '',
                opened_at TEXT,
                open_count INTEGER NOT NULL DEFAULT 0,
                last_opened_at TEXT,
                status TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ses_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS send_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dot_number TEXT NOT NULL,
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
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sender_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL DEFAULT '',
                sender_email TEXT NOT NULL,
                sender_name TEXT NOT NULL DEFAULT '',
                smtp_username TEXT NOT NULL DEFAULT '',
                app_password TEXT NOT NULL DEFAULT '',
                reply_to TEXT NOT NULL DEFAULT '',
                daily_limit INTEGER NOT NULL DEFAULT 40,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            """
        )
        sent_columns = {row["name"] for row in conn.execute("PRAGMA table_info(sent_messages)")}
        sent_migrations = {
            "tracking_token": "ALTER TABLE sent_messages ADD COLUMN tracking_token TEXT NOT NULL DEFAULT ''",
            "opened_at": "ALTER TABLE sent_messages ADD COLUMN opened_at TEXT",
            "open_count": "ALTER TABLE sent_messages ADD COLUMN open_count INTEGER NOT NULL DEFAULT 0",
            "last_opened_at": "ALTER TABLE sent_messages ADD COLUMN last_opened_at TEXT",
            "sender_account_id": "ALTER TABLE sent_messages ADD COLUMN sender_account_id INTEGER",
            "bounced_at": "ALTER TABLE sent_messages ADD COLUMN bounced_at TEXT",
            "replied_at": "ALTER TABLE sent_messages ADD COLUMN replied_at TEXT",
            "clicked_at": "ALTER TABLE sent_messages ADD COLUMN clicked_at TEXT",
            "click_count": "ALTER TABLE sent_messages ADD COLUMN click_count INTEGER NOT NULL DEFAULT 0",
            "rfc_message_id": "ALTER TABLE sent_messages ADD COLUMN rfc_message_id TEXT NOT NULL DEFAULT ''",
            "bot_open": "ALTER TABLE sent_messages ADD COLUMN bot_open INTEGER NOT NULL DEFAULT 0",
            "bot_click": "ALTER TABLE sent_messages ADD COLUMN bot_click INTEGER NOT NULL DEFAULT 0",
            "click_user_agent": "ALTER TABLE sent_messages ADD COLUMN click_user_agent TEXT NOT NULL DEFAULT ''",
            "complained_at": "ALTER TABLE sent_messages ADD COLUMN complained_at TEXT",
        "user_agent": "ALTER TABLE sent_messages ADD COLUMN user_agent TEXT",
        "body_hash": "ALTER TABLE sent_messages ADD COLUMN body_hash TEXT",
        }
        for column, statement in sent_migrations.items():
            if column not in sent_columns:
                conn.execute(statement)
        queue_columns = {row["name"] for row in conn.execute("PRAGMA table_info(send_queue)")}
        if "sender_account_id" not in queue_columns:
            conn.execute("ALTER TABLE send_queue ADD COLUMN sender_account_id INTEGER")
        if "campaign_id" not in queue_columns:
            conn.execute("ALTER TABLE send_queue ADD COLUMN campaign_id INTEGER")
        if "enrollment_id" not in queue_columns:
            conn.execute("ALTER TABLE send_queue ADD COLUMN enrollment_id INTEGER")
        lead_cols = {row["name"] for row in conn.execute("PRAGMA table_info(outreach_leads)")}
        lead_migrations = {
            "tags": "ALTER TABLE outreach_leads ADD COLUMN tags TEXT",
            "score": "ALTER TABLE outreach_leads ADD COLUMN score INTEGER NOT NULL DEFAULT 0",
            "ai_first_line": "ALTER TABLE outreach_leads ADD COLUMN ai_first_line TEXT NOT NULL DEFAULT ''",
            "next_follow_up": "ALTER TABLE outreach_leads ADD COLUMN next_follow_up TEXT",
            "last_contacted_at": "ALTER TABLE outreach_leads ADD COLUMN last_contacted_at TEXT",
            "sequence_id": "ALTER TABLE outreach_leads ADD COLUMN sequence_id INTEGER",
            "current_step": "ALTER TABLE outreach_leads ADD COLUMN current_step INTEGER NOT NULL DEFAULT 0",
            "assigned_campaign": "ALTER TABLE outreach_leads ADD COLUMN assigned_campaign TEXT NOT NULL DEFAULT 'default'",
            "notes": "ALTER TABLE outreach_leads ADD COLUMN notes TEXT NOT NULL DEFAULT ''",
            "status": "ALTER TABLE outreach_leads ADD COLUMN status TEXT NOT NULL DEFAULT 'queued'",
            "created_at": "ALTER TABLE outreach_leads ADD COLUMN created_at TEXT NOT NULL DEFAULT ''",
            "updated_at": "ALTER TABLE outreach_leads ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''",
        }
        for column, statement in lead_migrations.items():
            if column not in lead_cols:
                conn.execute(statement)
        if conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='inbound_leads'").fetchone():
            inbound_cols = {row["name"] for row in conn.execute("PRAGMA table_info(inbound_leads)")}
            if "welcomed_at" not in inbound_cols:
                conn.execute("ALTER TABLE inbound_leads ADD COLUMN welcomed_at TEXT")
        for idx_sql in (
            "CREATE INDEX IF NOT EXISTS idx_outreach_status ON outreach_leads(status)",
            "CREATE INDEX IF NOT EXISTS idx_events_dot ON outreach_events(dot_number, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_sent_messages_created ON sent_messages(created_at)",
            "CREATE INDEX IF NOT EXISTS idx_sent_dot ON sent_messages(dot_number)",
            "CREATE INDEX IF NOT EXISTS idx_queue_status ON send_queue(status)",
            "CREATE INDEX IF NOT EXISTS idx_outreach_followup ON outreach_leads(next_follow_up)",
            "CREATE INDEX IF NOT EXISTS idx_send_queue_due ON send_queue(status,scheduled_at)",
        ):
            try:
                conn.execute(idx_sql)
            except Exception:
                pass
        account_columns = {row["name"] for row in conn.execute("PRAGMA table_info(sender_accounts)")}
        if "warmup_enabled" not in account_columns:
            conn.execute("ALTER TABLE sender_accounts ADD COLUMN warmup_enabled INTEGER NOT NULL DEFAULT 0")
        if "ramp_start" not in account_columns:
            conn.execute("ALTER TABLE sender_accounts ADD COLUMN ramp_start TEXT NOT NULL DEFAULT ''")
        for col, ddl in {
            "smtp_host": "ALTER TABLE sender_accounts ADD COLUMN smtp_host TEXT NOT NULL DEFAULT ''",
            "smtp_port": "ALTER TABLE sender_accounts ADD COLUMN smtp_port INTEGER NOT NULL DEFAULT 0",
            "imap_host": "ALTER TABLE sender_accounts ADD COLUMN imap_host TEXT NOT NULL DEFAULT ''",
            "imap_port": "ALTER TABLE sender_accounts ADD COLUMN imap_port INTEGER NOT NULL DEFAULT 0",
            "provider": "ALTER TABLE sender_accounts ADD COLUMN provider TEXT NOT NULL DEFAULT 'smtp'",
        }.items():
            if col not in account_columns:
                conn.execute(ddl)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS replies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dot_number TEXT NOT NULL DEFAULT '',
                sender TEXT NOT NULL DEFAULT '',
                subject TEXT NOT NULL DEFAULT '',
                snippet TEXT NOT NULL DEFAULT '',
                account_email TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        reply_columns = {row["name"] for row in conn.execute("PRAGMA table_info(replies)")}
        if "classification" not in reply_columns:
            conn.execute("ALTER TABLE replies ADD COLUMN classification TEXT NOT NULL DEFAULT ''")
        if "body" not in reply_columns:
            conn.execute("ALTER TABLE replies ADD COLUMN body TEXT NOT NULL DEFAULT ''")
        if "inbound_msg_id" not in reply_columns:
            conn.execute("ALTER TABLE replies ADD COLUMN inbound_msg_id TEXT NOT NULL DEFAULT ''")
        sequence_columns = {row["name"] for row in conn.execute("PRAGMA table_info(sequences)")}
        if "positive_sequence_id" not in sequence_columns:
            conn.execute("ALTER TABLE sequences ADD COLUMN positive_sequence_id INTEGER")
        if "negative_sequence_id" not in sequence_columns:
            conn.execute("ALTER TABLE sequences ADD COLUMN negative_sequence_id INTEGER")
        step_columns = {row["name"] for row in conn.execute("PRAGMA table_info(sequence_steps)")}
        if "template_b_id" not in step_columns:
            conn.execute("ALTER TABLE sequence_steps ADD COLUMN template_b_id INTEGER")
        if "template_engaged_id" not in step_columns:
            conn.execute("ALTER TABLE sequence_steps ADD COLUMN template_engaged_id INTEGER")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inbound_leads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL DEFAULT '',
                phone TEXT NOT NULL DEFAULT '',
                email TEXT NOT NULL DEFAULT '',
                equipment TEXT NOT NULL DEFAULT '',
                authority TEXT NOT NULL DEFAULT '',
                message TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'new',
                notes TEXT NOT NULL DEFAULT '',
                welcomed_at TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS blocklist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                value TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL DEFAULT 'email',
                reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dot_number TEXT NOT NULL DEFAULT '',
                due_date TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                done INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_sent_messages_tracking ON sent_messages(tracking_token) WHERE tracking_token != ''")
        seed_defaults(conn)
        update_offer_templates(conn)
        conn.commit()
    finally:
        conn.close()


def seed_defaults(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT count(*) FROM templates").fetchone()[0]:
        return
    ts = now_iso()
    templates = [
        (
            "email",
            "New authority — capacity question",
            "Quick question",
            "Hi {{officer_first_name}},\n\nI saw {{company_name}} recently received operating authority in {{state}}.\n\nQuick question: are you already running flatbed or step-deck freight, or are you still getting set up?\n\nTruck Provider works only with flatbed and step-deck carriers. We provide dispatch and back-office support for 12% of gross. Trailer rental is available, and we generally target roughly $12k–$15k weekly gross with rates averaging around $4/mile depending on lanes and market conditions.\n\nWorth a quick conversation?\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}\n\nIf this is not relevant, reply \"no thanks\" and I will remove you, or unsubscribe here: {{unsubscribe_url}}",
        ),
        (
            "email",
            "Same-thread bump",
            "Re: {{previous_subject}}",
            "Hi {{officer_first_name}},\n\nJust bringing this back up. If you are running flatbed or step-deck, Truck Provider can handle dispatch and back-office support for 12% of gross, with trailer rental available.\n\nWe generally target about $12k–$15k weekly gross and around $4/mile depending on the market. Are you already covered, or open to seeing the details?\n\nA simple yes or no is fine.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}\n\nIf this is not relevant, reply \"no thanks\" and I will remove you, or unsubscribe here: {{unsubscribe_url}}",
        ),
        (
            "email",
            "Close the loop",
            "Should I close this out?",
            "Hi {{officer_first_name}},\n\nI do not want to keep cluttering your inbox. Should I close this out for now?\n\nIf flatbed or step-deck dispatch is relevant for {{company_name}}, I can send the details on the 15%-of-gross program, trailer rental, target weekly gross, and back-office support.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}\n\nIf this is not relevant, reply \"no thanks\" and I will remove you, or unsubscribe here: {{unsubscribe_url}}",
        ),
        (
            "sms",
            "Positive reply — scheduling",
            "",
            "Hi {{officer_first_name}}, thanks for your reply. This is {{sender_name}} from Truck Provider. The flatbed/step-deck dispatch program is 12% of gross, with back-office support and trailer rental available. Would you prefer a quick call today/tomorrow, or should I send the details here first?",
        ),
        (
            "call",
            "Manual call opener",
            "",
            "Hi {{officer_first_name}}, this is {{sender_name}} from Truck Provider. I emailed because {{company_name}} recently received authority. We only work with flatbed and step-deck carriers: dispatch and back-office support are 12% of gross, trailer rental is available, and we generally target $12k–$15k weekly gross at around $4/mile depending on lanes and market. Is that potentially relevant for you?",
        ),
    ]
    ids = {}
    for channel, name, subject, body in templates:
        cur = conn.execute(
            "INSERT INTO templates(channel,name,subject,body,active,created_at,updated_at) VALUES(?,?,?,?,1,?,?)",
            (channel, name, subject, body, ts, ts),
        )
        ids[name] = cur.lastrowid
    cur = conn.execute(
        "INSERT INTO sequences(name,description,active,created_at,updated_at) VALUES(?,?,1,?,?)",
        ("New authority email-first funnel", "Truck Provider flatbed/step-deck offer. Cold email first; SMS only after a positive reply or explicit opt-in.", ts, ts),
    )
    seq_id = cur.lastrowid
    steps = [
        (1, 0, "email", ids["New authority — capacity question"], "Initial cold email. Honor unsubscribe immediately."),
        (2, 1, "email", ids["Same-thread bump"], "Send as a same-thread reply."),
        (3, 3, "email", ids["Close the loop"], "Final email for now."),
        (4, 7, "call", ids["Manual call opener"], "Manual call only after DNC scrub; do not use automated voice or ringless voicemail."),
        (5, 0, "sms", ids["Positive reply — scheduling"], "Use only after positive reply or explicit opt-in."),
    ]
    conn.executemany(
        "INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id,instructions) VALUES(?,?,?,?,?,?)",
        [(seq_id, *step) for step in steps],
    )


def update_offer_templates(conn: sqlite3.Connection) -> None:
    ts_now = now_iso()
    unsub_marker = conn.execute("SELECT value FROM settings WHERE key='unsub_templates_v2'").fetchone()
    if not unsub_marker:
        old_line = 'If this is not relevant, reply "no thanks" and I will remove you.'
        new_line = 'If this is not relevant, reply "no thanks" and I will remove you, or unsubscribe here: {{unsubscribe_url}}'
        conn.execute(
            "UPDATE templates SET body=replace(body, ?, ?), updated_at=? WHERE channel='email' AND instr(body, ?) > 0",
            (old_line, new_line, ts_now, old_line),
        )
        conn.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES('unsub_templates_v2','1',?) ON CONFLICT(key) DO UPDATE SET value='1',updated_at=excluded.updated_at",
            (ts_now,),
        )
    marker = conn.execute("SELECT value FROM settings WHERE key='offer_templates_v1'").fetchone()
    if marker:
        return
    offer_updates = {
        "New authority — capacity question": (
            "Quick question",
            "Hi {{officer_first_name}},\n\nI saw {{company_name}} recently received operating authority in {{state}}.\n\nQuick question: are you already running flatbed or step-deck freight, or are you still getting set up?\n\nTruck Provider works only with flatbed and step-deck carriers. We provide dispatch and back-office support for 12% of gross. Trailer rental is available, and we generally target roughly $12k–$15k weekly gross with rates averaging around $4/mile depending on lanes and market conditions.\n\nWorth a quick conversation?\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}\n\nIf this is not relevant, reply \"no thanks\" and I will remove you, or unsubscribe here: {{unsubscribe_url}}",
        ),
        "Same-thread bump": (
            "Re: {{previous_subject}}",
            "Hi {{officer_first_name}},\n\nJust bringing this back up. If you are running flatbed or step-deck, Truck Provider can handle dispatch and back-office support for 12% of gross, with trailer rental available.\n\nWe generally target about $12k–$15k weekly gross and around $4/mile depending on the market. Are you already covered, or open to seeing the details?\n\nA simple yes or no is fine.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}\n\nIf this is not relevant, reply \"no thanks\" and I will remove you, or unsubscribe here: {{unsubscribe_url}}",
        ),
        "Close the loop": (
            "Should I close this out?",
            "Hi {{officer_first_name}},\n\nI do not want to keep cluttering your inbox. Should I close this out for now?\n\nIf flatbed or step-deck dispatch is relevant for {{company_name}}, I can send the details on the 15%-of-gross program, trailer rental, target weekly gross, and back-office support.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}\n\nIf this is not relevant, reply \"no thanks\" and I will remove you, or unsubscribe here: {{unsubscribe_url}}",
        ),
        "Positive reply — scheduling": (
            "",
            "Hi {{officer_first_name}}, thanks for your reply. This is {{sender_name}} from Truck Provider. The flatbed/step-deck dispatch program is 12% of gross, with back-office support and trailer rental available. Would you prefer a quick call today/tomorrow, or should I send the details here first?",
        ),
        "Manual call opener": (
            "",
            "Hi {{officer_first_name}}, this is {{sender_name}} from Truck Provider. I emailed because {{company_name}} recently received authority. We only work with flatbed and step-deck carriers: dispatch and back-office support are 12% of gross, trailer rental is available, and we generally target $12k–$15k weekly gross at around $4/mile depending on lanes and market. Is that potentially relevant for you?",
        ),
    }
    ts = now_iso()
    for name, (subject, body) in offer_updates.items():
        conn.execute("UPDATE templates SET subject=?,body=?,updated_at=? WHERE name=?", (subject, body, ts, name))
    conn.execute(
        "UPDATE sequences SET description=?,updated_at=? WHERE name=?",
        ("Truck Provider flatbed/step-deck offer. Cold email first; SMS only after a positive reply or explicit opt-in.", ts, "New authority email-first funnel"),
    )
    conn.execute(
        "INSERT INTO settings(key,value,updated_at) VALUES('offer_templates_v1','1',?) ON CONFLICT(key) DO UPDATE SET value='1',updated_at=excluded.updated_at",
        (ts,),
    )


def ensure_template_workspace(conn: sqlite3.Connection) -> None:
    """Multi-workspace separation: every template belongs to exactly one workspace.
    Legacy rows predate workspaces and belong to workspace 1 (truck provider)."""
    try:
        conn.execute("SELECT workspace_id FROM templates LIMIT 1")
    except Exception:
        try:
            conn.execute("ALTER TABLE templates ADD COLUMN workspace_id INTEGER NOT NULL DEFAULT 1")
            conn.commit()
        except Exception:
            pass


def template_list(conn: sqlite3.Connection, workspace: str = "") -> list[dict[str, Any]]:
    ensure_template_workspace(conn)
    wp = (workspace or "").strip()
    if wp and wp != "all":
        try:
            return rows(conn, "SELECT * FROM templates WHERE workspace_id=? ORDER BY active DESC, id", (int(wp),))
        except Exception:
            return rows(conn, "SELECT * FROM templates WHERE workspace_id=? ORDER BY active DESC, id", (1,))
    return rows(conn, "SELECT * FROM templates ORDER BY active DESC, id")


def sequence_list(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    seqs = rows(conn, "SELECT * FROM sequences ORDER BY active DESC, id")
    for seq in seqs:
        seq["steps"] = rows(conn, "SELECT * FROM sequence_steps WHERE sequence_id=? ORDER BY step_order", (seq["id"],))
        counts = {r["current_step"]: r["n"] for r in conn.execute("SELECT current_step,count(*) n FROM outreach_leads WHERE sequence_id=? AND status NOT IN ('do_not_contact','not_interested','closed','nurture') GROUP BY current_step", (seq["id"],))}
        seq["enrolled"] = sum(counts.values())
        seq["step_counts"] = {str(k): v for k, v in counts.items()}
    return seqs


def upsert_outreach(dot: str, payload: dict[str, Any], event_type: str | None = None) -> dict[str, Any]:
    allowed = {"status", "assigned_campaign", "notes", "next_follow_up", "last_contacted_at", "sequence_id", "current_step"}
    updates = {k: payload.get(k) for k in allowed if k in payload}
    if "status" in updates and updates["status"] not in STATUSES:
        raise HTTPException(status_code=400, detail="Invalid outreach status")
    conn = connect()
    try:
        existing = conn.execute("SELECT * FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
        ts = now_iso()
        if updates.get("sequence_id") and "next_follow_up" not in updates:
            sequence_changed = not existing or str(existing["sequence_id"] or "") != str(updates.get("sequence_id"))
            if sequence_changed or not (existing and existing["next_follow_up"]):
                step = conn.execute("SELECT delay_days FROM sequence_steps WHERE sequence_id=? ORDER BY step_order LIMIT 1", (updates["sequence_id"],)).fetchone()
                updates["next_follow_up"] = (date.today() + timedelta(days=int(step["delay_days"] if step else 0))).isoformat()
        if existing:
            assignments = []
            params = []
            for key, value in updates.items():
                assignments.append(f"{key}=?")
                params.append(value)
            assignments.append("updated_at=?")
            params.extend([ts, dot])
            conn.execute(f"UPDATE outreach_leads SET {','.join(assignments)} WHERE dot_number=?", params)
        else:
            conn.execute(
                "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,next_follow_up,last_contacted_at,sequence_id,current_step,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    dot,
                    updates.get("status") or "queued",
                    updates.get("assigned_campaign") or "default",
                    updates.get("notes") or "",
                    updates.get("next_follow_up"),
                    updates.get("last_contacted_at"),
                    updates.get("sequence_id"),
                    int(updates.get("current_step") or 0),
                    ts,
                    ts,
                ),
            )
        if event_type:
            conn.execute(
                "INSERT INTO outreach_events(dot_number,event_type,channel,template_id,sequence_id,notes,created_at) VALUES(?,?,?,?,?,?,?)",
                (dot, event_type, payload.get("channel"), payload.get("template_id"), payload.get("sequence_id"), payload.get("event_notes") or payload.get("notes") or "", ts),
            )
        conn.commit()
        row = conn.execute("SELECT * FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
        return dict(row)
    finally:
        conn.close()


@router.get("/api/outreach/notifications")
def notifications(hours: int = 72, workspace: str = ""):
    conn = connect()
    try:
        cutoff = f"-{max(1, min(int(hours), 720))} hours"
        items = []
        nws, nwp = "", []
        if workspace.strip() and workspace.strip() not in ("all",):
            try:
                from app.ses import workspace_replies_scope
                nws, nwp = workspace_replies_scope(conn, workspace)
            except Exception:
                pass
        try:
            for r in conn.execute(
                "SELECT id, dot_number, sender, coalesce(subject,'') subject, coalesce(classification,'') cls, created_at FROM replies WHERE created_at >= clockts(?)" + nws + " ORDER BY created_at DESC LIMIT 30",
                (cutoff, *nwp),
            ):
                items.append({
                    "type": "reply_pos" if r[4] in ("positive", "positive-auto") else "reply_neg" if r[4] in ("negative", "negative-auto", "not_interested") else "reply",
                    "text": f"Reply from {r[2]} — {r[3][:60] or '(no subject)'}",
                    "dot": r[1], "ts": r[5], "view": "inboxView", "reply_id": r[0],
                })
        except Exception:
            pass
        try:
            for r in conn.execute(
                "SELECT id, coalesce(name,''), coalesce(email,''), created_at FROM inbound_leads WHERE created_at >= clockts(?) ORDER BY created_at DESC LIMIT 20",
                (cutoff,),
            ):
                items.append({"type": "inbound", "text": f"New application: {r[1] or r[2]}", "dot": None, "ts": r[3], "view": "inboundView"})
        except Exception:
            pass
        try:
            conn2 = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='outreach_leads'").fetchone()
            if conn2:
                import os as _os
                fmcsa_path = _os.path.join(_os.path.dirname(str(OUTREACH_DB_PATH)), "fmcsa_leads.db")
                if _os.path.exists(fmcsa_path):
                    conn.execute("ATTACH DATABASE ? AS fmcsa", (fmcsa_path,))
                    tbl = conn.execute("SELECT name FROM fmcsa.sqlite_master WHERE type='table' AND name='status_history'").fetchone()
                    if tbl:
                        act_rows = conn.execute(
                            """SELECT sh.dot_number, sh.changed_at, l.legal_name FROM fmcsa.status_history sh
                               JOIN outreach_leads ol ON ol.dot_number = sh.dot_number
                               LEFT JOIN fmcsa.leads l ON l.dot_number = sh.dot_number
                               WHERE sh.field='authority_status' AND lower(coalesce(sh.new_value,''))='active'
                                 AND lower(coalesce(sh.old_value,'')) IN ('pending','')
                                 AND sh.changed_at >= clockts(?)
                               ORDER BY sh.changed_at DESC LIMIT 20""",
                            (cutoff,),
                        ).fetchall()
                        # collapse into one summary line — individually these bury replies in noise
                        if len(act_rows) == 1:
                            r = act_rows[0]
                            items.append({"type": "status_change", "text": f"Authority went ACTIVE: {r[2] or r[0]} (was Pending)", "dot": r[0], "ts": r[1], "view": "pipelineView"})
                        elif act_rows:
                            items.append({"type": "status_change", "text": f"{len(act_rows)} carriers' authorities went ACTIVE — already auto-queued", "dot": act_rows[0][0], "ts": act_rows[0][1], "view": "pipelineView"})
        except Exception:
            pass
        try:
            for r in conn.execute(
                "SELECT dot_number, count(*) c, max(opened_at) lasto FROM sent_messages WHERE opened_at >= clockts(?) AND coalesce(bot_open,0)=0 GROUP BY dot_number HAVING c >= 2 ORDER BY lasto DESC LIMIT 15",
                (cutoff,),
            ):
                items.append({"type": "hot", "text": f"Hot lead: DOT {r[0]} opened {r[1]}× — call them", "dot": r[0], "ts": r[2], "view": "calllistView"})
        except Exception:
            pass
        prio = {"reply_pos": 0, "inbound": 1, "hot": 2, "reply": 3, "reply_neg": 4}
        items.sort(key=lambda x: (prio.get(x["type"], 9), x["ts"] or ""), reverse=False)
        items.sort(key=lambda x: x["ts"] or "", reverse=True)
        return {"items": items[:50], "generated_at": __import__("datetime").datetime.utcnow().isoformat(timespec="seconds") + "Z"}
    finally:
        conn.close()

@router.get("/api/outreach/queue-summary")
def queue_summary(workspace: str = ""):
    conn = connect()
    try:
        if workspace.strip() and workspace.strip() not in ("all", "1"):
            return {"total": 0, "active": 0, "by_status": {}, "by_step": []}
        by_status = {r[0]: r[1] for r in conn.execute("SELECT status,count(*) FROM outreach_leads GROUP BY status")}
        step_rows = conn.execute("SELECT current_step,count(*) FROM outreach_leads WHERE status NOT IN ('do_not_contact','not_interested','closed','unsubscribed','bounced') GROUP BY current_step ORDER BY current_step").fetchall()
        total = sum(by_status.values())
        active = sum(n for s, n in by_status.items() if s not in ('do_not_contact', 'not_interested', 'closed', 'unsubscribed', 'bounced'))
        return {"total": total, "active": active, "by_status": by_status, "by_step": [{"step": s, "count": n} for s, n in step_rows]}
    finally:
        conn.close()

@router.get("/api/outreach/meta")
def outreach_meta(workspace: str = ""):
    conn = connect()
    try:
        nonlegacy = workspace.strip() and workspace.strip() not in ("all", "1")
        return {
            "statuses": STATUSES,
            "templates": template_list(conn, workspace),
            "sequences": sequence_list(conn) if not nonlegacy else [],
            "counts": {} if nonlegacy else {r["status"]: r["n"] for r in conn.execute("SELECT status,count(*) n FROM outreach_leads GROUP BY status")},
        }
    finally:
        conn.close()


def _audit(request, conn, action, detail=""):
    try:
        from app import authx
        from app.google_auth import current_email
        authx.audit(conn, current_email(request), action, detail, request.client.host if request.client else "")
    except Exception:
        pass

@router.post("/api/outreach/leads/{dot_number}")
def save_outreach_lead(dot_number: str, request: Request, payload: dict[str, Any]):
    out = upsert_outreach(dot_number, payload, payload.get("event_type"))
    conn = connect()
    try:
        _audit(request, conn, "lead_status_override", f"dot {dot_number}: {payload.get('status') or 'update'}")
    finally:
        conn.close()
    return out


@router.delete("/api/outreach/leads/{dot_number}")
def remove_outreach_lead(dot_number: str, request: Request):
    conn = connect()
    try:
        # GDPR/CCPA suppression-on-delete: blocklist the lead's emails BEFORE deleting so the
        # nightly FMCSA re-ingest can never resurrect contactability. The deletion erases the
        # lead record; the blocklist keeps only the address string needed to honor the erasure.
        try:
            try:
                conn.execute("SELECT 1 FROM fmcsa.leads LIMIT 1")
            except Exception:
                from app.ses import FMCSA_DB_PATH
                conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
            em_rows = conn.execute("SELECT email_address FROM fmcsa.leads WHERE dot_number=?", (dot_number,)).fetchall()
            ts_dl = now_iso()
            conn.execute("CREATE TABLE IF NOT EXISTS blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'email', reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)")
            for em_row in em_rows:
                em = (em_row["email_address"] if hasattr(em_row, "keys") else em_row[0] or "").strip().lower()
                if em and "@" in em:
                    conn.execute(
                        "INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)",
                        (em, "email", "deleted by operator (GDPR suppression-on-delete)", ts_dl),
                    )
        except Exception as exc:
            print(f"delete-suppression error for dot {dot_number} (continuing with delete): {exc}", flush=True)
        conn.execute("DELETE FROM outreach_leads WHERE dot_number=?", (dot_number,))
        _audit(request, conn, "lead_delete", f"dot {dot_number}")
        conn.execute(
            "INSERT INTO outreach_events(dot_number,event_type,notes,created_at) VALUES(?,?,?,?)",
            (dot_number, "removed_from_outreach", "", now_iso()),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@router.post("/api/outreach/bulk")
def bulk_save_outreach(request: Request, payload: dict[str, Any]):
    dots = [str(x) for x in (payload.get("dot_numbers") or []) if str(x).strip()]
    if not dots:
        raise HTTPException(status_code=400, detail="dot_numbers is required")
    if len(dots) > 500:
        raise HTTPException(status_code=400, detail="Bulk updates are limited to 500 leads")
    base = {
        "status": payload.get("status") or "queued",
        "assigned_campaign": payload.get("assigned_campaign") or "default",
        "sequence_id": payload.get("sequence_id"),
        "event_type": payload.get("event_type") or "bulk_queued",
    }
    for dot in dots:
        upsert_outreach(dot, base, base["event_type"])
    conn = connect()
    try:
        _audit(request, conn, "bulk_assign", f"{len(dots)} leads, campaign {base['assigned_campaign']}, seq {base.get('sequence_id')}")
    finally:
        conn.close()
    return {"ok": True, "updated": len(dots)}


@router.post("/api/outreach/leads/{dot_number}/events")
def add_outreach_event(dot_number: str, payload: dict[str, Any]):
    event_type = payload.get("event_type") or "note"
    result = upsert_outreach(dot_number, payload, event_type)
    return {"ok": True, "lead": result}


@router.get("/api/outreach/leads")
def list_outreach_leads(
    status: str | None = None,
    campaign: str | None = None,
    q: str | None = None,
    sort: str | None = None,
    tag: str | None = None,
    page: int = Query(1),
    page_size: int = Query(100),
    workspace: str = "",
):
    if not FMCSA_DB_PATH.exists():
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    nonlegacy_ws = workspace.strip() and workspace.strip() not in ("all", "1")
    conn = connect()
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        if nonlegacy_ws:
            # workspace-scoped pipeline — n7-01 fix: union enrollments AND legacy outreach_leads.
            # legacy leads predate the enrollment architecture but ARE the operating pipeline
            # (production: the nurture/re-engagement pools live in outreach_leads only) — hiding
            # them made leads vanish from search and broke count/list agreement with the sidebar.
            try:
                wid = int(workspace.strip())
            except Exception:
                return {"rows": [], "total": 0, "page": 1, "page_size": page_size, "pages": 0}
            # uniform filters apply to BOTH sources in the outer query
            uwhere = ["1=1"]
            uparams: list[Any] = []
            if status and status != "all":
                uwhere.append("u.status=?")
                uparams.append(status)
            if campaign:
                uwhere.append("u.assigned_campaign=?")
                uparams.append(campaign)
            if tag:
                uwhere.append("(u.tags LIKE ? OR u.tags LIKE ? OR u.tags LIKE ? OR u.tags=?)")
                t = tag.strip().lower()
                uparams.extend([t+",%", "%,"+t+",%", "%,"+t, t])
            if q:
                like = f"%{q.strip()}%"
                uwhere.append("(l.legal_name LIKE ? OR l.dba_name LIKE ? OR l.email_address LIKE ? OR u.dot_number LIKE ?)")
                uparams.extend([like] * 4)
            usql_where = " AND ".join(uwhere)
            union_sql = """
                SELECT e.dot_number dot_number, e.status status, '' tags, '' assigned_campaign,
                       NULL next_follow_up, e.enrolled_at updated_at, e.enrolled_at created_at
                FROM enrollments e WHERE e.workspace_id=?
                UNION
                SELECT ol.dot_number, ol.status, coalesce(ol.tags,''), coalesce(ol.assigned_campaign,''),
                       ol.next_follow_up, ol.updated_at, ol.created_at
                FROM outreach_leads ol
                WHERE ol.dot_number NOT IN (SELECT dot_number FROM enrollments WHERE workspace_id=?)
            """
            base = f"FROM ({union_sql}) u LEFT JOIN fmcsa.leads l ON l.dot_number=u.dot_number WHERE {usql_where}"
            base_joined = f"FROM ({union_sql}) u LEFT JOIN fmcsa.leads l ON l.dot_number=u.dot_number LEFT JOIN (SELECT dot_number, sum(case when coalesce(bot_open,0)=0 then coalesce(open_count,0) else 0 end) opens, count(replied_at) replies, count(clicked_at) clicks, count(bounced_at) bounces FROM sent_messages GROUP BY dot_number) sm ON sm.dot_number=u.dot_number WHERE {usql_where}"
            try:
                total = conn.execute(f"SELECT count(*) {base}", [wid, wid] + uparams).fetchone()[0]
            except Exception as exc:
                return {"rows": [], "total": 0, "page": 1, "page_size": page_size, "pages": 0, "error": str(exc)}
            page = max(page, 1)
            page_size = min(max(page_size, 10), 500)
            order = "l.power_units DESC, u.updated_at DESC" if sort in (None, "", "trucks") else "u.updated_at DESC"
            data = rows(
                conn,
                f"""
                SELECT u.dot_number, u.status, u.tags, u.assigned_campaign, u.next_follow_up,
                       u.updated_at, u.created_at,
                       l.legal_name, l.dba_name, l.company_officer, l.email_address, l.phone, l.cell_phone,
                       l.power_units, l.phy_city, l.phy_state, l.qualifying_date, l.fit_category,
                       coalesce(sm.opens,0) eng_opens, coalesce(sm.replies,0) eng_replies,
                       coalesce(sm.clicks,0) eng_clicks, coalesce(sm.bounces,0) eng_bounces,
                       (coalesce(sm.opens,0)*2 + coalesce(sm.replies,0)*15 + coalesce(sm.clicks,0)*5 - coalesce(sm.bounces,0)*10) engagement_score
{base_joined}
                ORDER BY {order}
                LIMIT ? OFFSET ?
                """,
                ([wid, wid] + uparams) + [page_size, (page - 1) * page_size],
            )
            return {"rows": data, "total": total, "page": page, "page_size": page_size, "pages": max((total + page_size - 1) // page_size, 1), "workspace_pipeline": True}
        where = ["1=1"]
        params: list[Any] = []
        if status and status != "all":
            where.append("ol.status=?")
            params.append(status)
        if campaign:
            where.append("ol.assigned_campaign=?")
            params.append(campaign)
        if tag:
            where.append("(ol.tags LIKE ? OR ol.tags LIKE ? OR ol.tags LIKE ? OR ol.tags=?)")
            t = tag.strip().lower()
            params.extend([t+",%", "%,"+t+",%", "%,"+t, t])
        if q:
            like = f"%{q.strip()}%"
            where.append("(l.legal_name LIKE ? OR l.dba_name LIKE ? OR l.email_address LIKE ? OR ol.dot_number LIKE ? OR l.docket_number LIKE ?)")
            params.extend([like] * 5)
        sql_where = " AND ".join(where)
        total = conn.execute(f"SELECT count(*) FROM outreach_leads ol LEFT JOIN fmcsa.leads l ON l.dot_number=ol.dot_number WHERE {sql_where}", params).fetchone()[0]
        page = max(page, 1)
        page_size = min(max(page_size, 10), 500)
        order = "CASE WHEN ol.next_follow_up IS NULL THEN 1 ELSE 0 END, ol.next_follow_up ASC, ol.updated_at DESC"
        if sort == "score":
            order = "coalesce(ol.score,0) DESC, engagement_score DESC, ol.updated_at DESC"
        data = rows(
            conn,
            f"""
            SELECT ol.*, l.legal_name,l.dba_name,l.company_officer,l.email_address,l.phone,l.cell_phone,l.power_units,l.phy_city,l.phy_state,l.qualifying_date,l.fit_category,
                   coalesce(sm.opens,0) eng_opens, coalesce(sm.replies,0) eng_replies, coalesce(sm.clicks,0) eng_clicks, coalesce(sm.bounces,0) eng_bounces,
                   (coalesce(sm.opens,0)*2 + coalesce(sm.replies,0)*15 + coalesce(sm.clicks,0)*5 - coalesce(sm.bounces,0)*10) engagement_score
            FROM outreach_leads ol LEFT JOIN fmcsa.leads l ON l.dot_number=ol.dot_number
            LEFT JOIN (
                SELECT dot_number,
                       sum(case when coalesce(bot_open,0)=0 then coalesce(open_count,0) else 0 end) opens,
                       count(replied_at) replies,
                       count(clicked_at) clicks,
                       count(bounced_at) bounces
                FROM sent_messages GROUP BY dot_number
            ) sm ON sm.dot_number = ol.dot_number
            WHERE {sql_where}
            ORDER BY {order}
            LIMIT ? OFFSET ?
            """,
            (*params, page_size, (page - 1) * page_size),
        )
        return {"rows": data, "total": total, "page": page, "page_size": page_size, "pages": max((total + page_size - 1) // page_size, 1)}
    finally:
        conn.close()




@router.get("/api/outreach/activity")
def outreach_activity(limit: int = Query(100), offset: int = Query(0), workspace: str = ""):
    conn = connect()
    try:
        if workspace.strip() and workspace.strip() not in ("all", "1"):
            return {"rows": []}
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        data = rows(
            conn,
            """
            SELECT oe.dot_number, oe.event_type, oe.notes, oe.created_at, coalesce(l.legal_name, '') company
            FROM outreach_events oe LEFT JOIN fmcsa.leads l ON l.dot_number = oe.dot_number
            ORDER BY oe.id DESC LIMIT ? OFFSET ?
            """,
            (min(max(limit, 10), 500), max(0, offset)),
        )
        total = conn.execute("SELECT count(*) FROM outreach_events").fetchone()[0]
        return {"rows": data, "total": total}
    finally:
        conn.close()


@router.get("/api/outreach/today-preview")
def today_preview(workspace: str = ""):
    conn = connect()
    try:
        if workspace.strip() and workspace.strip() not in ("all", "1"):
            return {"by_hour": [], "total_pending": 0, "sent_today": 0}
        now = now_iso()
        today = now[:10]
        data = rows(
            conn,
            """
            SELECT substr(scheduled_at,12,2) hour, count(*) c
            FROM send_queue WHERE status='pending' AND substr(scheduled_at,1,10)<=?
            GROUP BY hour ORDER BY hour
            """,
            (today,),
        )
        total = conn.execute("SELECT count(*) c FROM send_queue WHERE status='pending'").fetchone()["c"]
        sent = conn.execute("SELECT count(*) c FROM send_queue WHERE status='sent' AND substr(updated_at,1,10)=?", (today,)).fetchone()["c"]
        return {"by_hour": data, "total_pending": total, "sent_today": sent}
    finally:
        conn.close()



@router.get("/api/outreach/signed-carriers")
def list_signed_carriers(workspace: str = ""):
    conn = connect()
    try:
        if workspace.strip() and workspace.strip() not in ("all", "1"):
            return {"rows": []}
        conn.execute("""CREATE TABLE IF NOT EXISTS signed_carriers(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT UNIQUE, company_name TEXT, mc_number TEXT, trucks INTEGER,
            start_date TEXT, weekly_gross REAL, notes TEXT, created_at TEXT, updated_at TEXT)""")
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        data = rows(
            conn,
            """SELECT sc.*, l.legal_name, l.phone, l.email_address FROM signed_carriers sc
               LEFT JOIN fmcsa.leads l ON l.dot_number=sc.dot_number ORDER BY sc.created_at DESC""",
        )
        total_weekly = sum(float(r["weekly_gross"] or 0) for r in data)
        return {"rows": data, "total_weekly_gross": total_weekly, "count": len(data)}
    finally:
        conn.close()


@router.post("/api/outreach/signed-carriers")
def upsert_signed_carrier(payload: dict[str, Any] = Body(...)):
    dot = (payload.get("dot_number") or "").strip()
    if not dot:
        raise HTTPException(status_code=400, detail="dot_number required")
    conn = connect()
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS signed_carriers(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT UNIQUE, company_name TEXT, mc_number TEXT, trucks INTEGER,
            start_date TEXT, weekly_gross REAL, notes TEXT, created_at TEXT, updated_at TEXT)""")
        ts = now_iso()
        existing = conn.execute("SELECT id FROM signed_carriers WHERE dot_number=?", (dot,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE signed_carriers SET company_name=?, mc_number=?, trucks=?, start_date=?, weekly_gross=?, notes=?, updated_at=? WHERE dot_number=?",
                (payload.get("company_name") or "", payload.get("mc_number") or "", int(payload.get("trucks") or 1),
                 payload.get("start_date") or "", float(payload.get("weekly_gross") or 0), payload.get("notes") or "", ts, dot),
            )
        else:
            conn.execute(
                "INSERT INTO signed_carriers(dot_number,company_name,mc_number,trucks,start_date,weekly_gross,notes,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (dot, payload.get("company_name") or "", payload.get("mc_number") or "", int(payload.get("trucks") or 1),
                 payload.get("start_date") or "", float(payload.get("weekly_gross") or 0), payload.get("notes") or "", ts, ts),
            )
        conn.execute(
            "INSERT INTO outreach_events(dot_number,event_type,notes,created_at) VALUES(?,?,?,clockts())",
            (dot, "carrier_signed", f"signed — {payload.get('trucks') or 1} truck(s), weekly gross {payload.get('weekly_gross') or 0}"),
        )
        conn.execute("UPDATE outreach_leads SET status='signed', updated_at=clockts() WHERE dot_number=?", (dot,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@router.post("/api/outreach/bulk-status")
def bulk_status(request: Request, payload: dict[str, Any]):
    dots = payload.get("dot_numbers") or []
    new_status = (payload.get("status") or "").strip()
    valid = {"queued", "contacted", "follow_up", "interested", "negotiating", "positive", "signed", "active", "not_interested", "nurture", "do_not_contact", "closed"}
    if new_status not in valid:
        raise HTTPException(status_code=400, detail="invalid status")
    if not dots or len(dots) > 500:
        raise HTTPException(status_code=400, detail="provide 1-500 dot numbers")
    conn = connect()
    updated = 0
    try:
        ts = now_iso()
        for dot in dots:
            cur = conn.execute("UPDATE outreach_leads SET status=?,updated_at=? WHERE dot_number=?", (new_status, ts, str(dot)))
            if cur.rowcount:
                updated += 1
                conn.execute(
                    "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                    (str(dot), "bulk_status_change", "email", f"status → {new_status}", ts),
                )
            if new_status in {"do_not_contact", "not_interested", "closed"}:
                conn.execute("UPDATE send_queue SET status='cancelled',error='pipeline status change',updated_at=? WHERE dot_number=? AND status='pending'", (ts, str(dot)))
        conn.commit()
        _audit(request, conn, "bulk_status", f"{updated} leads -> {new_status}")
    finally:
        conn.close()
    return {"ok": True, "updated": updated}

@router.get("/api/outreach/export.csv")
def export_outreach(status: str | None = Query("queued"), campaign: str | None = None):
    if not FMCSA_DB_PATH.exists():
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    conn = connect()
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        where = ["1=1"]
        params: list[Any] = []
        if status and status != "all":
            where.append("ol.status=?")
            params.append(status)
        if campaign:
            where.append("ol.assigned_campaign=?")
            params.append(campaign)
        data = rows(
            conn,
            f"""
            SELECT ol.status,ol.assigned_campaign,ol.next_follow_up,ol.notes,l.*
            FROM outreach_leads ol JOIN fmcsa.leads l ON l.dot_number=ol.dot_number
            WHERE {' AND '.join(where)} ORDER BY ol.updated_at DESC LIMIT 50000
            """,
            params,
        )
    finally:
        conn.close()
    output = io.StringIO()
    fields = ["email_address", "phone", "cell_phone", "company_officer", "legal_name", "dba_name", "dot_number", "docket_number", "power_units", "phy_city", "phy_state", "qualifying_date", "status", "assigned_campaign", "next_follow_up", "notes"]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for row in data:
        def _fcsv(v):
            s = str(v or "")
            if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
                s = "'" + s
            return s
        writer.writerow({k: _fcsv(row.get(k, "")) for k in fields})
    output.seek(0)
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="fmcsa-outreach-queue.csv"'})


def ensure_template_versions(conn: sqlite3.Connection) -> None:
    """P18: content versioning — every edit snapshots the prior state. compliance-critical:
    what exactly was sent to whom must be reconstructable historically."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS template_versions(
        id INTEGER PRIMARY KEY AUTOINCREMENT, template_id INTEGER NOT NULL, version INTEGER NOT NULL,
        channel TEXT, name TEXT, subject TEXT, body TEXT, active INTEGER,
        created_at TEXT NOT NULL)"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_template_versions ON template_versions(template_id, version)")
    conn.commit()


def snapshot_template_version(conn: sqlite3.Connection, template_id: int) -> None:
    try:
        ensure_template_versions(conn)
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM templates WHERE id=?", (template_id,)).fetchone()
        if not row:
            return
        nxt = conn.execute("SELECT coalesce(max(version),0)+1 v FROM template_versions WHERE template_id=?", (template_id,)).fetchone()["v"]
        conn.execute(
            "INSERT INTO template_versions(template_id,version,channel,name,subject,body,active,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (template_id, nxt, row["channel"], row["name"], row["subject"], row["body"], row["active"], now_iso()),
        )
        conn.commit()
    except Exception:
        pass  # versioning must never block an edit


@router.get("/api/templates/{template_id}/versions")
def template_versions_api(template_id: int):
    conn = connect()
    try:
        ensure_template_versions(conn)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, template_id, version, name, subject, active, created_at, length(body) body_len FROM template_versions WHERE template_id=? ORDER BY version DESC LIMIT 50",
            (template_id,),
        ).fetchall()
        return {"versions": [dict(r) for r in rows]}
    finally:
        conn.close()


@router.get("/api/templates/{template_id}/versions/{version}")
def template_version_detail_api(template_id: int, version: int):
    conn = connect()
    try:
        ensure_template_versions(conn)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM template_versions WHERE template_id=? AND version=?", (template_id, version)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="version not found")
        return dict(row)
    finally:
        conn.close()


def _enforce_content_mutation(conn, request, workspace_id: int) -> None:
    """Templates and sequences feed the sending pipeline: mutating them is recruiter-level
    work inside the workspace that owns the content. Sequences are legacy shared assets
    without workspace identity — they enforce against workspace 1 until per-workspace
    sequence ownership is designed."""
    from app.google_auth import current_email
    from app.workspaces import require_workspace_role
    email = current_email(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    try:
        require_workspace_role(conn, int(workspace_id or 1), email, "recruiter")
    except PermissionError:
        raise HTTPException(status_code=403, detail="recruiter role required in this workspace")


@router.post("/api/templates")

def save_template(payload: dict[str, Any], request: Request):
    channel = payload.get("channel") or "email"
    if channel not in {"email", "sms", "call"}:
        raise HTTPException(status_code=400, detail="Invalid template channel")
    if not payload.get("name") or not payload.get("body"):
        raise HTTPException(status_code=400, detail="Template name and body are required")
    conn = connect()
    try:
        ts = now_iso()
        template_id = payload.get("id")
        if template_id:
            existing = conn.execute("SELECT workspace_id FROM templates WHERE id=?", (int(template_id),)).fetchone()
            if existing is not None:
                _enforce_content_mutation(conn, request, existing["workspace_id"] if hasattr(existing, "keys") else existing[0])
        else:
            try:
                target_ws = int(payload.get("workspace_id") or 1)
            except Exception:
                target_ws = 1
            _enforce_content_mutation(conn, request, target_ws)
        if template_id:
            snapshot_template_version(conn, int(template_id))
            conn.execute(
                "UPDATE templates SET channel=?,name=?,subject=?,body=?,active=?,updated_at=? WHERE id=?",
                (channel, payload["name"], payload.get("subject") or "", payload["body"], int(bool(payload.get("active", 1))), ts, template_id),
            )
            if payload.get("workspace_id"):
                try:
                    conn.execute("UPDATE templates SET workspace_id=? WHERE id=?", (int(payload["workspace_id"]), template_id))
                except Exception:
                    pass
        else:
            ensure_template_workspace(conn)
            try:
                ws_id = int(payload.get("workspace_id") or 1)
            except Exception:
                ws_id = 1
            cur = conn.execute(
                "INSERT INTO templates(channel,name,subject,body,active,created_at,updated_at,workspace_id) VALUES(?,?,?,?,?,?,?,?)",
                (channel, payload["name"], payload.get("subject") or "", payload["body"], int(bool(payload.get("active", 1))), ts, ts, ws_id),
            )
            template_id = cur.lastrowid
        conn.commit()
        out = dict(conn.execute("SELECT * FROM templates WHERE id=?", (template_id,)).fetchone())
        out["warnings"] = subject_warnings(payload.get("subject") or "", payload.get("body") or "")
        return out
    finally:
        conn.close()


DECEPTIVE_SUBJECT_PATTERNS = [
    (r"^\s*re\s*:", "starts with 'Re:' — implies a prior conversation that never happened"),
    (r"^\s*fwd?\s*:", "starts with 'Fwd:' — implies forwarded prior correspondence"),
    (r"following up on our (call|conversation|chat)", "references a call/conversation that never happened"),
    (r"as (we )?discussed", "references a discussion that never happened"),
    (r"per our (conversation|call)", "references a conversation that never happened"),
    (r"great (talking|speaking) (to|with) you", "implies prior contact that never happened"),
]


def subject_warnings(subject: str, body: str = "") -> list[str]:
    import re as _re
    warnings = []
    s = (subject or "").strip()
    if _re.match(r"^\s*re\s*:\s*\{\{", s, _re.I):
        s = s  # genuine template threading — skip Re: warning
        patterns = [p for p in DECEPTIVE_SUBJECT_PATTERNS if not p[0].startswith("^\\s*re")]
    else:
        patterns = DECEPTIVE_SUBJECT_PATTERNS
    for pattern, why in patterns:
        if _re.search(pattern, s, _re.I):
            warnings.append(f"Subject {why}. First-touch cold email with this subject violates CAN-SPAM deception rules — and it is a criminal statute in Washington state.")
    if s and "re:" not in s.lower()[:5] and not s.lower().startswith("re:"):
        pass
    return warnings


@router.delete("/api/templates/{template_id}")
def delete_template(template_id: int, request: Request):
    conn = connect()
    try:
        existing = conn.execute("SELECT workspace_id FROM templates WHERE id=?", (template_id,)).fetchone()
        if existing is not None:
            wsid = existing["workspace_id"] if hasattr(existing, "keys") else existing[0]
            _enforce_content_mutation(conn, request, wsid)
        conn.execute("UPDATE templates SET active=0,updated_at=? WHERE id=?", (now_iso(), template_id))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@router.delete("/api/sequences/{sequence_id}")
def delete_sequence(sequence_id: int, request: Request):
    conn = connect()
    try:
        _enforce_content_mutation(conn, request, 1)
        conn.execute("UPDATE sequences SET active=0,updated_at=? WHERE id=?", (now_iso(), sequence_id))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@router.post("/api/sequences")
def save_sequence(payload: dict[str, Any], request: Request):
    name = payload.get("name")
    if not name:
        raise HTTPException(status_code=400, detail="Sequence name is required")
    steps = payload.get("steps") or []
    conn = connect()
    try:
        _enforce_content_mutation(conn, request, 1)
        ts = now_iso()
        seq_id = payload.get("id")
        positive_branch = payload.get("positive_sequence_id") or None
        negative_branch = payload.get("negative_sequence_id") or None
        if seq_id:
            conn.execute("UPDATE sequences SET name=?,description=?,active=?,positive_sequence_id=?,negative_sequence_id=?,updated_at=? WHERE id=?", (name, payload.get("description") or "", int(bool(payload.get("active", 1))), positive_branch, negative_branch, ts, seq_id))
            conn.execute("DELETE FROM sequence_steps WHERE sequence_id=?", (seq_id,))
        else:
            cur = conn.execute("INSERT INTO sequences(name,description,active,positive_sequence_id,negative_sequence_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?)", (name, payload.get("description") or "", int(bool(payload.get("active", 1))), positive_branch, negative_branch, ts, ts))
            seq_id = cur.lastrowid
        for idx, step in enumerate(steps, start=1):
            channel = step.get("channel") or "email"
            if channel not in {"email", "sms", "call"}:
                raise HTTPException(status_code=400, detail=f"Invalid step channel at step {idx}")
            conn.execute(
                "INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id,template_b_id,template_engaged_id,instructions) VALUES(?,?,?,?,?,?,?,?)",
                (seq_id, idx, int(step.get("delay_days") or 0), channel, step.get("template_id"), step.get("template_b_id") or None, step.get("template_engaged_id") or None, step.get("instructions") or ""),
            )
        conn.commit()
        return {"ok": True, "id": seq_id}
    finally:
        conn.close()


def first_name(officer: str | None) -> str:
    if not officer:
        return "there"
    cleaned = re.sub(r"[^A-Za-z .'-]", "", officer).strip()
    return (cleaned.split() or ["there"])[0].title()


def spintax(text: str) -> str:
    import random as _rnd

    def repl(match: re.Match) -> str:
        return _rnd.choice(match.group(1).split("|"))
    # groups may contain {{variable}} placeholders (double-braced) but not nested single braces
    inner = r"(?:[^{}]|\{\{[^{}]*\}\})"
    pattern = r"\{(" + inner + r"*\|" + inner + r"*)\}"
    previous = None
    while previous != text:
        previous = text
        text = re.sub(pattern, repl, text, count=1)
    return text


def smart_case(name: str) -> str:
    s = (name or "").strip()
    if not s:
        return s
    if s.isupper() or s.islower():
        small = {"and", "of", "the", "de", "la", "y", "e"}
        out = []
        for idx, w in enumerate(s.split()):
            wl = w.lower().strip(".,")
            if wl in ("llc", "inc", "usa", "us", "ii", "iii", "iv"):
                out.append(w.upper().strip(".,") + ("." if w.endswith(".") else ""))
            elif wl in small and idx > 0:
                # leading articles stay capitalized — the company name is a proper noun:
                # "THE BEST OF THE WEST" renders "The Best of the West", never lowercase-leading
                out.append(w.lower())
            else:
                out.append(w.capitalize())
        return " ".join(out)
    return s


def render_text(text: str, lead: dict[str, Any], extra: dict[str, Any] | None = None) -> str:
    values = dict(lead)
    values.update(
        {
            "company_name": smart_case(lead.get("legal_name") or "") or "your company",
            "officer_first_name": first_name(lead.get("company_officer")),
            "first_name": first_name(lead.get("company_officer")),
            "state": lead.get("phy_state") or "your state",
            "sender_name": (extra or {}).get("sender_name") or "Stan",
            "previous_subject": (extra or {}).get("previous_subject") or "Quick question",
            "sender_postal_address": (extra or {}).get("sender_postal_address") or "[Add your postal address]",
        }
    )

    values.update(extra or {})

    def repl(match):
        name = match.group(1).strip()
        if name in ("unsubscribe_url",):
            return match.group(0)  # resolved at send time, not render time
        return str(values.get(name) or "")

    return re.sub(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}", repl, text or "")


@router.get("/api/outreach/preview")
def preview_template(template_id: int, dot_number: str):
    if not FMCSA_DB_PATH.exists():
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    conn = connect()
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        template = conn.execute("SELECT * FROM templates WHERE id=?", (template_id,)).fetchone()
        lead = conn.execute("SELECT * FROM fmcsa.leads WHERE dot_number=?", (dot_number,)).fetchone()
        if not template or not lead:
            raise HTTPException(status_code=404, detail="Template or lead not found")
        ld = dict(lead)
        return {
            "template": dict(template),
            "lead": ld,
            "subject": spintax(render_text(template["subject"], ld)),
            "body": spintax(render_text(template["body"], ld)),
        }
    finally:
        conn.close()


@router.get("/api/outreach/events/{dot_number}")
def lead_events(dot_number: str):
    conn = connect()
    try:
        return {"rows": rows(conn, "SELECT * FROM outreach_events WHERE dot_number=? ORDER BY created_at DESC,id DESC LIMIT 100", (dot_number,))}
    finally:
        conn.close()


_inbound_rate: dict[str, list[float]] = {}



def _inbound_welcome_body(name):
    first = name.split()[0] if name.split() else name
    return f"""Hi {first},

Thanks for applying — your application just landed on my desk, and I mean that literally: I review every single one personally.

Here's what happens next: I'll look at your setup and authority situation today, and if it's a fit you'll hear from me directly within one business day — usually much faster. If you want to skip the wait, call or text me right now: (708) 607-2742.

In the meantime, the numbers worth knowing: you keep 88% of gross, every deduction is disclosed before you sign (trailer $275/wk, insurance $375/wk, no escrow), and our trucks target $12,000-$15,000 weekly gross.

Talk soon,
Stan
Truck Provider
Call/text: (708) 607-2742
https://truck-provider.com"""


@router.api_route("/api/lpv", methods=["GET", "POST"])
def landing_page_visit():
    """Landing-page visit beacon — anonymous daily counter for conversion measurement."""
    conn = connect()
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS landing_visits(day TEXT PRIMARY KEY, visits INTEGER NOT NULL DEFAULT 0)")
        conn.execute("INSERT INTO landing_visits(day,visits) VALUES(?,1) ON CONFLICT(day) DO UPDATE SET visits=visits+1", (date.today().isoformat(),))
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()
    from fastapi.responses import Response
    return Response(status_code=204)


@router.post("/api/inbound-leads")
async def create_inbound_lead(request: Request):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="invalid json")
    if (data.get("website") or "").strip():
        return {"ok": True}
    import time as _time
    ip = (request.client.host if request.client else "") or "unknown"
    now_ts = _time.time()
    hits = [t for t in _inbound_rate.get(ip, []) if now_ts - t < 3600]
    if len(hits) >= 5:
        raise HTTPException(status_code=429, detail="too many submissions — please call us instead")
    hits.append(now_ts)
    _inbound_rate[ip] = hits[-20:]
    def _clean(v, cap):
        v = re.sub(r"<[^>]*>", "", (v or ""))
        v = re.sub(r"[\x00-\x1f\x7f]", "", v)
        return v.strip()[:cap]
    name = _clean(data.get("name"), 120)
    phone = _clean(data.get("phone"), 60)
    email = _clean(data.get("email"), 200)
    equipment = _clean(data.get("equipment"), 60)
    authority = _clean(data.get("authority"), 60)
    message = _clean(data.get("message"), 2000)
    if not name or not phone:
        raise HTTPException(status_code=422, detail="name and phone required")
    if email and not re.match(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$", email):
        raise HTTPException(status_code=422, detail="invalid email address")
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id FROM inbound_leads WHERE ((lower(email)=lower(?) AND email != '') OR (phone=? AND phone != '')) AND created_at >= clockts('-30 days') LIMIT 1",
            (email, phone),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE inbound_leads SET name=?, email=COALESCE(NULLIF(?,''),email), equipment=COALESCE(NULLIF(?,''),equipment), authority=COALESCE(NULLIF(?,''),authority), message=COALESCE(NULLIF(?,''),message) WHERE id=?",
                (name, email, equipment, authority, message, existing["id"] if hasattr(existing, "keys") else existing[0]),
            )
            conn.commit()
            return {"ok": True, "id": existing["id"] if hasattr(existing, "keys") else existing[0], "duplicate": True}
        cur = conn.execute(
            "INSERT INTO inbound_leads (name, phone, email, equipment, authority, message, created_at) VALUES (?,?,?,?,?,?,?)",
            (name, phone, email, equipment, authority, message, now_iso()),
        )
        conn.commit()
        try:
            from app.ses import send_notification, ses_settings
            settings = ses_settings(conn)
            eq_label = {"flatbed": "Flatbed", "stepdeck": "Step-deck", "both": "Both", "none": "Needs trailer rental"}.get(equipment, equipment or "?")
            auth_label = {"own": "Has own MC/DOT", "new": "New authority (<1yr)", "leased": "Leased on elsewhere", "none": "No authority"}.get(authority, authority or "?")
            nbody = (
                f"New application on truck-provider.com — respond fast, this lead is warm.\n\n"
                f"Name: {name}\nPhone: {phone}\nEmail: {email or '(none)'}\n"
                f"Equipment: {eq_label}\nAuthority: {auth_label}\n"
                + (f"Message: {message}\n" if message else "")
                + "\nView in portal → Inbound leads tab: https://portal.truck-provider.com"
            )
            send_notification(conn, settings, f"New inbound application: {name}", nbody)
            try:
                from app.alerts import send_sms
                send_sms(conn, settings, f"INBOUND APPLICATION: {name} {phone} — filled the form on your site, warmest possible lead. Call now."[:300])
            except Exception:
                pass
            try:
                from app.ses import send_lead_sms, lead_sms_warm_text, normalize_us_phone
                e164 = normalize_us_phone(phone)
                if e164:
                    first = (name or "there").strip().split()[0].title() if (name or "").strip() else "there"
                    send_lead_sms(conn, settings, f"inbound-{cur.lastrowid}", e164, lead_sms_warm_text("inbound_application", first), "inbound_application")
            except Exception:
                pass
        except Exception:
            pass
        return {"ok": True, "id": cur.lastrowid}
    finally:
        conn.close()




@router.post("/api/sms/send")
def api_send_lead_sms(payload: dict = Body(...)):
    dot = (payload.get("dot_number") or "").strip()
    body = (payload.get("body") or "").strip()[:300]
    if not dot or not body:
        raise HTTPException(status_code=400, detail="dot_number and body required")
    conn = connect()
    try:
        from app.ses import ses_settings
        settings = ses_settings(conn)
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        lead = conn.execute("SELECT phone, cell_phone FROM fmcsa.leads WHERE dot_number=?", (dot,)).fetchone()
        if not lead:
            raise HTTPException(status_code=404, detail="lead not found")
        from app.ses import send_lead_sms, normalize_us_phone
        phone = normalize_us_phone(lead["cell_phone"] or "") or normalize_us_phone(lead["phone"] or "")
        if not phone:
            raise HTTPException(status_code=422, detail="no valid US phone on file")
        ok = send_lead_sms(conn, settings, dot, phone, body, "manual")
        return {"ok": ok, "phone": phone[-4:].rjust(10, "*") if ok else ""}
    finally:
        conn.close()


@router.get("/api/sms/thread/{dot_number}")
def api_lead_sms_thread(dot_number: str):
    conn = connect()
    try:
        from app.ses import ensure_sms_schema
        ensure_sms_schema(conn)
        rows = conn.execute("SELECT direction, body, status, created_at FROM lead_sms WHERE dot_number=? ORDER BY created_at LIMIT 100", (dot_number,)).fetchall()
        return {"messages": [dict(r) for r in rows]}
    finally:
        conn.close()

@router.get("/api/inbound-leads")
def list_inbound_leads(workspace: str = ""):
    conn = connect()
    try:
        if workspace.strip() and workspace.strip() not in ("all", "1"):
            return {"rows": []}
        return {"rows": rows(conn, "SELECT * FROM inbound_leads ORDER BY id DESC LIMIT 500")}
    finally:
        conn.close()


@router.post("/api/inbound-leads/{lead_id}/status")
def update_inbound_status(lead_id: int, payload: dict[str, Any]):
    status = (payload.get("status") or "").strip()
    if status not in ("new", "contacted", "in_progress", "signed", "dead"):
        raise HTTPException(status_code=422, detail="invalid status")
    notes = (payload.get("notes") or "").strip()[:2000]
    conn = connect()
    try:
        conn.execute(
            "UPDATE inbound_leads SET status=?, notes=COALESCE(NULLIF(?,''),notes) WHERE id=?",
            (status, notes, lead_id),
        )
        if status in ("contacted", "in_progress", "signed"):
            row = conn.execute("SELECT name, email, welcomed_at FROM inbound_leads WHERE id=?", (lead_id,)).fetchone()
            if row and row["email"] and not row["welcomed_at"]:
                try:
                    from app.ses import mail_client, send_email, ses_settings
                    settings2 = ses_settings(conn)
                    acct = conn.execute(
                        "SELECT * FROM sender_accounts WHERE enabled=1 AND provider='ses' AND sender_email LIKE '%@truck-provider.com' ORDER BY id LIMIT 1"
                    ).fetchone()
                    if not acct:
                        acct = conn.execute("SELECT * FROM sender_accounts WHERE enabled=1 AND provider='ses' ORDER BY id LIMIT 1").fetchone()
                    client = mail_client(settings2)
                    send_email(client, settings2, row["email"], "Your Truck Provider application — got it", _inbound_welcome_body(row["name"]), account=dict(acct) if acct else None)
                    conn.execute("UPDATE inbound_leads SET welcomed_at=? WHERE id=?", (now_iso(), lead_id))
                except Exception as exc:
                    print(f"inbound welcome failed for lead {lead_id}: {type(exc).__name__}: {exc}", flush=True)
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@router.get("/api/outreach/timeline/{dot_number}")
def lead_timeline(dot_number: str):
    conn = connect()
    try:
        items: list[dict[str, Any]] = []
        click_urls: dict[int, list[str]] = {}
        try:
            for cr in conn.execute(
                "SELECT sent_message_id, url, count(*) n, max(created_at) last_at FROM click_events WHERE dot_number=? AND coalesce(bot,0)=0 AND coalesce(url,'')!='' GROUP BY sent_message_id, url",
                (dot_number,),
            ):
                click_urls.setdefault(int(cr["sent_message_id"] or 0), []).append(cr["url"])
        except Exception:
            pass  # table may predate this feature — counts still surface without urls
        for r in conn.execute("SELECT id, subject, opened_at, open_count, clicked_at, click_count, replied_at, bounced_at, created_at, status FROM sent_messages WHERE dot_number=? ORDER BY created_at DESC LIMIT 100", (dot_number,)):
            _bits = []
            if r["opened_at"]:
                _bits.append(f"opened {int(r['open_count'] or 0)}x")
            if r["clicked_at"]:
                _bits.append(f"clicked {int(r['click_count'] or 1)}x")
            if r["bounced_at"]:
                _bits.append("bounced")
            urls = click_urls.get(int(r["id"]), [])
            if urls:
                _bits.append("links: " + ", ".join(urls[:5]))
            items.append({
                "kind": "email_sent",
                "message_id": r["id"],
                "ts": r["created_at"],
                "title": r["subject"] or "Email sent",
                "detail": " · ".join(_bits) if _bits else "sent",
                "opened": bool(r["opened_at"]),
                "clicked": bool(r["clicked_at"]),
                "replied": bool(r["replied_at"]),
                "bounced": bool(r["bounced_at"]),
                "clicked_urls": urls,
            })
        for r in conn.execute("SELECT subject, snippet, classification, created_at FROM replies WHERE dot_number=? ORDER BY created_at DESC LIMIT 50", (dot_number,)):
            items.append({
                "kind": "reply",
                "ts": r["created_at"],
                "title": "Reply: " + (r["subject"] or "")[:80],
                "detail": (r["snippet"] or "")[:200] + (f" — classified {r['classification']}" if r["classification"] else ""),
                "classification": r["classification"] or "",
            })
        for r in conn.execute("SELECT event_type, channel, notes, created_at FROM outreach_events WHERE dot_number=? ORDER BY created_at DESC LIMIT 100", (dot_number,)):
            items.append({
                "kind": "event",
                "ts": r["created_at"],
                "title": r["event_type"] or "event",
                "detail": ((r["channel"] or "") + (" · " if r["channel"] and r["notes"] else "") + (r["notes"] or ""))[:240],
            })
        items.sort(key=lambda x: x["ts"] or "", reverse=True)
        return {"rows": items[:150]}
    finally:
        conn.close()


@router.post("/api/outreach/leads/{dot_number}/tags")
def set_lead_tags(dot_number: str, payload: dict[str, Any] = Body(...)):
    tags = payload.get("tags") or []
    if not isinstance(tags, list):
        raise HTTPException(status_code=400, detail="tags must be a list")
    clean = sorted({str(t).strip().lower() for t in tags if str(t).strip()})[:20]
    conn = connect()
    try:
        conn.execute("UPDATE outreach_leads SET tags=?, updated_at=clockts() WHERE dot_number=?", (",".join(clean), dot_number))
        conn.commit()
        return {"ok": True, "tags": clean}
    finally:
        conn.close()


@router.get("/api/outreach/tags")
def list_tags():
    conn = connect()
    try:
        counts: dict[str, int] = {}
        for r in conn.execute("SELECT tags FROM outreach_leads WHERE tags IS NOT NULL AND tags != ''"):
            for t in (r["tags"] or "").split(","):
                t = t.strip()
                if t:
                    counts[t] = counts.get(t, 0) + 1
        return {"tags": [{"tag": k, "count": v} for k, v in sorted(counts.items(), key=lambda x: -x[1])]}
    finally:
        conn.close()


def ensure_tasks_workspace(conn) -> None:
    """Additive: tasks gain workspace ownership (legacy rows honestly default to
    workspace 1 — they were all created in the single-tenant era) + completion time."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()]
    if "workspace_id" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN workspace_id INTEGER NOT NULL DEFAULT 1")
    if "completed_at" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN completed_at TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_ws ON tasks(workspace_id, done, due_date)")
    conn.commit()


def _tasks_actor(request: Request | None) -> str:
    if request is None:
        return ""
    try:
        from app.google_auth import current_email
        em = current_email(request) or ""
    except Exception:
        em = ""
    return em.lower()


def _tasks_visible_workspace(conn, workspace_id: int, email: str) -> bool:
    """Workspace 1 is the legacy single-tenant surface — readable as before.
    Any other workspace requires verified membership (hard tenant boundary)."""
    if workspace_id == 1:
        return True
    if not email:
        return False
    try:
        from app.workspaces import user_role
        return user_role(conn, workspace_id, email) is not None
    except Exception:
        return False


@router.get("/api/outreach/tasks")
def list_tasks(request: Request, dot_number: str | None = None, open_only: bool = True, workspace: str = ""):
    conn = connect()
    try:
        ensure_tasks_workspace(conn)
        email = _tasks_actor(request)
        ws_filter = None
        wts = workspace.strip()
        if wts and wts != "all":
            try:
                ws_filter = int(wts)
            except ValueError:
                ws_filter = 1
            if not _tasks_visible_workspace(conn, ws_filter, email):
                raise HTTPException(status_code=403, detail="not authorized for this workspace")
        where = ["1=1"]
        params: list[Any] = []
        if ws_filter is not None:
            where.append("t.workspace_id=?")
            params.append(ws_filter)
        if dot_number:
            where.append("t.dot_number=?")
            params.append(dot_number)
        if open_only:
            where.append("t.done=0")
        sql_where = " AND ".join(where)
        if FMCSA_DB_PATH.exists():
            conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
            return {"rows": rows(conn, f"SELECT t.*, coalesce(l.legal_name, l.company_officer, '') company, l.legal_name, l.company_officer FROM tasks t LEFT JOIN fmcsa.leads l ON l.dot_number=t.dot_number WHERE {sql_where} ORDER BY t.done ASC, t.due_date ASC LIMIT 300", params)}
        return {"rows": rows(conn, f"SELECT t.*, '' legal_name, '' company_officer FROM tasks t WHERE {sql_where} ORDER BY t.done ASC, t.due_date ASC LIMIT 300", params)}
    finally:
        conn.close()




def ensure_idempotency(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS idempotency_keys (request_id TEXT PRIMARY KEY, endpoint TEXT NOT NULL, response TEXT, created_at TEXT)")


def idempotent_create(conn, endpoint: str, request_id: str, insert_fn):
    """If request_id was already processed for this endpoint, replay the stored response instead of inserting."""
    import json as _json
    ensure_idempotency(conn)
    if request_id:
        row = conn.execute("SELECT response FROM idempotency_keys WHERE request_id=? AND endpoint=?", (request_id, endpoint)).fetchone()
        if row:
            out = dict(_json.loads(row["response"] or "{}"))
            out["deduplicated"] = True
            return out
    result = insert_fn()
    if request_id:
        try:
            conn.execute("INSERT OR IGNORE INTO idempotency_keys(request_id,endpoint,response,created_at) VALUES(?,?,?,?)",
                         (request_id, endpoint, _json.dumps(result), now_iso()))
            conn.execute("DELETE FROM idempotency_keys WHERE created_at < clockts('-7 days')")
        except Exception:
            pass
    return result


@router.post("/api/outreach/tasks")
def create_task(request: Request, payload: dict[str, Any]):
    dot = str(payload.get("dot_number") or "").strip()
    due = str(payload.get("due_date") or "").strip()[:10]
    note = str(payload.get("note") or "").strip()[:500]
    if not note:
        raise HTTPException(status_code=422, detail="note required")
    request_id = str(payload.get("request_id") or "").strip()[:80]
    conn = connect()
    try:
        ensure_tasks_workspace(conn)
        ws_id = int(payload.get("workspace_id") or 1)
        email = _tasks_actor(request)
        if not _tasks_visible_workspace(conn, ws_id, email):
            raise HTTPException(status_code=403, detail="not authorized for this workspace")
        def _insert():
            cur = conn.execute("INSERT INTO tasks(dot_number,due_date,note,created_at,workspace_id) VALUES(?,?,?,?,?)", (dot, due, note, now_iso(), ws_id))
            return {"ok": True, "id": cur.lastrowid}
        result = idempotent_create(conn, "create_task", request_id, _insert)
        conn.commit()
        return result
    finally:
        conn.close()


@router.delete("/api/outreach/tasks/{task_id}")
def delete_task(task_id: int, request: Request):
    conn = connect()
    try:
        ensure_tasks_workspace(conn)
        row = conn.execute("SELECT workspace_id FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row and not _tasks_visible_workspace(conn, int(row[0]), _tasks_actor(request)):
            raise HTTPException(status_code=403, detail="not authorized for this workspace")
        conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@router.post("/api/outreach/tasks/{task_id}/done")
def complete_task(task_id: int, request: Request):
    conn = connect()
    try:
        ensure_tasks_workspace(conn)
        row = conn.execute("SELECT workspace_id FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row and not _tasks_visible_workspace(conn, int(row[0]), _tasks_actor(request)):
            raise HTTPException(status_code=403, detail="not authorized for this workspace")
        conn.execute("UPDATE tasks SET done=1, completed_at=? WHERE id=?", (now_iso(), task_id))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@router.patch("/api/outreach/tasks/{task_id}")
def reschedule_task(task_id: int, request: Request, payload: dict[str, Any]):
    conn = connect()
    try:
        ensure_tasks_workspace(conn)
        row = conn.execute("SELECT workspace_id FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="task not found")
        if not _tasks_visible_workspace(conn, int(row[0]), _tasks_actor(request)):
            raise HTTPException(status_code=403, detail="not authorized for this workspace")
        due = str(payload.get("due_date") or "").strip()[:10]
        note = str(payload.get("note") or "").strip()[:500]
        if due:
            conn.execute("UPDATE tasks SET due_date=? WHERE id=?", (due, task_id))
        if note:
            conn.execute("UPDATE tasks SET note=? WHERE id=?", (note, task_id))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def ensure_phone_dnc(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS phone_dnc (id INTEGER PRIMARY KEY AUTOINCREMENT, number TEXT NOT NULL UNIQUE, source TEXT NOT NULL DEFAULT 'manual', scrub_date TEXT, created_at TEXT)"
    )
    conn.commit()


def norm_phone(p: str) -> str:
    import re as _re
    p = _re.sub(r"\s*(ext\.?|extension|x)\s*\d+\s*$", "", (p or ""), flags=_re.I)
    p = _re.sub(r"\s*#\s*\d+\s*$", "", p)
    digits = "".join(c for c in p if c.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def is_phone_blocked(conn, phone: str) -> bool:
    digits = norm_phone(phone)
    if len(digits) < 10:
        return False
    try:
        ensure_phone_dnc(conn)
        row = conn.execute("SELECT id FROM phone_dnc WHERE number=?", (digits,)).fetchone()
        return row is not None
    except Exception:
        return False


US_STATE_TZ = {
    "AL":"CT","AK":"AKT","AZ":"MT","AR":"CT","CA":"PT","CO":"MT","CT":"ET","DE":"ET","FL":"ET","GA":"ET",
    "HI":"HT","ID":"MT","IL":"CT","IN":"ET","IA":"CT","KS":"CT","KY":"ET","LA":"CT","ME":"ET","MD":"ET",
    "MA":"ET","MI":"ET","MN":"CT","MS":"CT","MO":"CT","MT":"MT","NE":"CT","NV":"PT","NH":"ET","NJ":"ET",
    "NM":"MT","NY":"ET","NC":"ET","ND":"CT","OH":"ET","OK":"CT","OR":"PT","PA":"ET","RI":"ET","SC":"ET",
    "SD":"CT","TN":"CT","TX":"CT","UT":"MT","VT":"ET","VA":"ET","WA":"PT","WV":"ET","WI":"CT","WY":"MT","DC":"ET",
}
TZ_OFFSETS = {"ET": -5, "CT": -6, "MT": -7, "PT": -8, "AKT": -9, "HT": -10}


def carrier_local_time(state: str):
    """Approximate local time info for a US state (standard time, no DST nuance)."""
    from datetime import timezone
    tz = US_STATE_TZ.get((state or "").upper(), "CT")
    offset = TZ_OFFSETS[tz]
    now_local = datetime.utcnow() + timedelta(hours=offset)
    callable_now = 8 <= now_local.hour < 21
    return {"tz": tz, "local_time": now_local.strftime("%H:%M"), "callable_now": callable_now}


@router.post("/api/phone-dnc")
def add_phone_dnc(payload: dict):
    """Add numbers manually or bulk-paste/upload. Numbers normalize to 10 digits."""
    text = (payload.get("text") or "").strip()
    single = norm_phone(payload.get("number") or "")
    conn = connect()
    added = 0
    try:
        ensure_phone_dnc(conn)
        ts = now_iso()
        scrub = (payload.get("scrub_date") or ts[:10])
        source = (payload.get("source") or "manual")[:60]
        items = []
        if single:
            items.append(single)
        import re as _re
        for line in _re.split(r"[\n,;]+", text):
            d = norm_phone(line)
            if len(d) == 10:
                items.append(d)
        for d in set(items):
            try:
                conn.execute("INSERT INTO phone_dnc(number,source,scrub_date,created_at) VALUES(?,?,?,?)", (d, source, scrub, ts))
                added += 1
            except sqlite3.IntegrityError:
                pass
        conn.commit()
        return {"ok": True, "added": added}
    finally:
        conn.close()


@router.get("/api/phone-dnc")
def list_phone_dnc():
    conn = connect()
    try:
        ensure_phone_dnc(conn)
        rows_out = rows(conn, "SELECT * FROM phone_dnc ORDER BY id DESC LIMIT 500")
        total = conn.execute("SELECT count(*) FROM phone_dnc").fetchone()[0]
        stale = conn.execute("SELECT count(*) FROM phone_dnc WHERE scrub_date IS NOT NULL AND scrub_date <= substr(clockts('-31 days'),1,10)").fetchone()[0]
        return {"rows": rows_out, "total": total, "stale_count": stale}
    finally:
        conn.close()


@router.delete("/api/phone-dnc/{number}")
def remove_phone_dnc(number: str, request: Request):
    try:
        from app.ses import require_primary_admin
        require_primary_admin(request)
    except ImportError:
        pass
    conn = connect()
    try:
        ensure_phone_dnc(conn)
        conn.execute("DELETE FROM phone_dnc WHERE number=?", (norm_phone(number),))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@router.get("/api/outreach/call-list")
def call_list(workspace: str = ""):
    """Power-dial list: positive replies and warm openers who haven't replied, scored and sorted."""
    conn = connect()
    try:
        if workspace.strip() and workspace.strip() not in ("all", "1"):
            return {"rows": []}
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        rows_out = rows(
            conn,
            """
            WITH warm AS (
                SELECT sm.dot_number,
                       count(*) total_sends,
                       sum(case when sm.opened_at IS NOT NULL then 1 else 0 end) opens,
                       sum(coalesce(sm.click_count,0)) clicks,
                       max(sm.opened_at) last_open
                FROM sent_messages sm
                WHERE sm.status='sent'
                GROUP BY sm.dot_number
            )
            SELECT w.dot_number, w.opens, w.clicks, w.total_sends, w.last_open,
                   l.legal_name company_name, l.company_officer, l.phone, l.cell_phone, l.phy_state state,
                   l.power_units, l.authority_grant_date,
                   ol.status pipeline_status,
                   (SELECT classification FROM replies r WHERE r.dot_number=w.dot_number ORDER BY r.id DESC LIMIT 1) last_reply_cls,
                   (SELECT max(created_at) FROM replies r WHERE r.dot_number=w.dot_number) last_reply_at
            FROM warm w
            JOIN outreach_leads ol ON ol.dot_number=w.dot_number
            LEFT JOIN fmcsa.leads l ON l.dot_number=w.dot_number
            WHERE w.opens > 0
              AND ol.status NOT IN ('do_not_contact','not_interested','signed','active','nurture','bounced','unsubscribed')
              AND NOT EXISTS (SELECT 1 FROM replies r WHERE r.dot_number=w.dot_number AND r.classification IN ('negative','negative-auto','not_interested'))
            ORDER BY (case when EXISTS (SELECT 1 FROM replies r2 WHERE r2.dot_number=w.dot_number) then 100 else 0 end) + w.opens*2 + w.clicks*5 DESC
            LIMIT 200
            """,
        )
        ensure_phone_dnc(conn)
        filtered = []
        for r in rows_out:
            r["score"] = (100 if r.get("last_reply_at") else 0) + int(r.get("opens") or 0) * 2 + int(r.get("clicks") or 0) * 5
            phone_blocked = is_phone_blocked(conn, r.get("phone") or "") or is_phone_blocked(conn, r.get("cell_phone") or "")
            if phone_blocked:
                continue
            r["local"] = carrier_local_time(r.get("state") or "")
            filtered.append(r)
        return {"rows": filtered, "count": len(filtered)}
    finally:
        conn.close()


@router.post("/api/outreach/call-log")
def log_call(payload: dict):
    return _log_call_inner(payload)


def _log_call_inner(payload: dict):
    dot = str(payload.get("dot_number") or "").strip()
    outcome = (payload.get("outcome") or "").strip()
    notes = (payload.get("notes") or "").strip()
    if not dot or outcome not in ("no_answer", "left_voicemail", "talked_interested", "talked_not_interested", "talked_callback", "wrong_number"):
        raise HTTPException(status_code=422, detail="dot_number and valid outcome required")
    conn = connect()
    try:
        ensure_phone_dnc(conn)
        ts = now_iso()
        label = outcome.replace("_", " ")
        request_id = str(payload.get("request_id") or "").strip()[:80]
        if request_id:
            ensure_idempotency(conn)
            dup = conn.execute("SELECT response FROM idempotency_keys WHERE request_id=? AND endpoint='log_call'", (request_id,)).fetchone()
            if dup:
                import json as _json
                out = dict(_json.loads(dup["response"] or "{}"))
                out["deduplicated"] = True
                return out
        conn.execute(
            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
            (dot, "call_logged", "phone", f"Call outcome: {label}" + (f" — {notes}" if notes else ""), ts),
        )
        status_map = {
            "talked_interested": "positive",
            "talked_not_interested": "not_interested",
            "talked_callback": "negotiating",
        }
        new_status = status_map.get(outcome)
        if new_status:
            conn.execute("UPDATE outreach_leads SET status=?,updated_at=? WHERE dot_number=?", (new_status, ts, dot))
        if outcome == "wrong_number":
            conn.execute(
                "INSERT OR IGNORE INTO phone_dnc(number,source,scrub_date,created_at) VALUES(?,?,?,?)",
                (norm_phone(payload.get("phone") or ""), "wrong_number", ts[:10], ts),
            ) if payload.get("phone") else None
        if outcome in ("no_answer", "left_voicemail", "talked_callback"):
            custom_due = (payload.get("next_call_date") or "").strip()
            due = custom_due if custom_due and len(custom_due) == 10 else (datetime.utcnow() + timedelta(days=1 if outcome != "talked_callback" else 2)).strftime("%Y-%m-%d")
            conn.execute(
                "INSERT INTO tasks(dot_number,due_date,note,created_at) VALUES(?,?,?,?)",
                (dot, due, f"Call back — last attempt: {label}" + (f" — {notes}" if notes else ""), ts),
            )
        if outcome == "talked_not_interested":
            conn.execute("UPDATE send_queue SET status='cancelled',updated_at=? WHERE dot_number=? AND status='pending'", (ts, dot))
        conn.execute("UPDATE outreach_leads SET last_contacted_at=?,updated_at=? WHERE dot_number=?", (ts, ts, dot))
        conn.commit()
        return {"ok": True, "status_set": new_status or ""}
    finally:
        conn.close()

@router.post("/api/outreach/preview-raw")
def preview_raw(payload: dict):
    """Render unsaved template text (spintax resolved) against a random sample lead."""
    if not FMCSA_DB_PATH.exists():
        raise HTTPException(status_code=503, detail="FMCSA database not built")
    conn = connect()
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        lead = conn.execute(
            "SELECT * FROM fmcsa.leads WHERE email_address!='' AND company_officer!='' ORDER BY RANDOM() LIMIT 1"
        ).fetchone()
        if not lead:
            raise HTTPException(status_code=404, detail="no sample lead found")
        ld = dict(lead)
        extra = {"sender_name": "Stan", "sender_postal_address": "Truck Provider, 601 N East, Gardner, IL 60424", "previous_subject": "New authority — capacity question"}
        fl = conn.execute("SELECT ai_first_line FROM outreach_leads WHERE dot_number=?", (ld.get("dot_number") or "",)).fetchone()
        if fl and fl["ai_first_line"]:
            extra["ai_first_line"] = fl["ai_first_line"] + chr(10) + chr(10)
        subject = spintax(render_text((payload.get("subject") or ""), ld, extra))
        body = spintax(render_text((payload.get("body") or ""), ld, extra))
        leftover = len(re.findall(r"\{[^{}]*\|[^{}]*\}", body + " " + subject))
        return {
            "subject": subject,
            "body": body,
            "sample_lead": {"company_name": ld.get("legal_name"), "officer": ld.get("company_officer"), "state": ld.get("phy_state")},
            "unresolved_spintax": leftover,
        }
    finally:
        conn.close()



def _is_blocked(conn, email: str) -> bool:
    from app.ses import is_blocked
    return is_blocked(conn, email)


@router.post("/api/outreach/broadcast")
def create_broadcast(request: Request, payload: dict):
    """One-time send to an audience segment. Enqueues into the normal send queue (step_order 98)
    so warmup caps, rotation, blocklist, and validation all apply."""
    template_id = int(payload.get("template_id") or 0)
    audience = (payload.get("audience") or "").strip()
    if not template_id or audience not in ("warm_openers", "positive", "queued", "follow_up", "tag"):
        raise HTTPException(status_code=422, detail="template_id and valid audience required")
    conn = connect()
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS broadcasts(id INTEGER PRIMARY KEY AUTOINCREMENT, template_id INTEGER, audience TEXT, tag TEXT, recipients INTEGER, created_at TEXT)"
        )
        try:
            conn.execute("ALTER TABLE broadcasts ADD COLUMN campaign_id INTEGER")
        except Exception:
            pass
        # approved item 4b (Dec 29): broadcasts opt into campaign attribution via the picker.
        # absent/None stays honestly unattributed; an explicit id must reference an ACTIVE
        # campaign — attributing mail to a campaign that does not exist or is retired would
        # corrupt analytics silently.
        campaign_id = payload.get("campaign_id")
        if campaign_id in ("", 0, "0"):
            campaign_id = None
        if campaign_id is not None:
            crow = conn.execute("SELECT id FROM campaigns WHERE id=? AND active=1", (int(campaign_id),)).fetchone()
            if not crow:
                raise HTTPException(status_code=422, detail="campaign_id must reference an active campaign")
            campaign_id = int(campaign_id)
        template = conn.execute("SELECT * FROM templates WHERE id=? AND active=1", (int(template_id),)).fetchone()
        if not template:
            raise HTTPException(status_code=404, detail="template not found or inactive")
        tag_filter = (payload.get("tag") or "").strip()
        dots: list[str] = []
        if audience == "warm_openers":
            rows_found = conn.execute(
                """
                SELECT DISTINCT sm.dot_number FROM sent_messages sm
                JOIN outreach_leads ol ON ol.dot_number=sm.dot_number
                WHERE sm.opened_at IS NOT NULL AND coalesce(sm.bot_open,0)=0
                  AND ol.status IN ('queued','follow_up','contacted')
                  AND NOT EXISTS (SELECT 1 FROM replies r WHERE r.dot_number=sm.dot_number)
                """
            ).fetchall()
            dots = [r[0] for r in rows_found]
        elif audience in ("positive", "queued", "follow_up"):
            rows_found = conn.execute("SELECT dot_number FROM outreach_leads WHERE status=?", (audience,)).fetchall()
            dots = [r[0] for r in rows_found]
        elif audience == "tag" and tag_filter:
            rows_found = conn.execute(
                "SELECT dot_number FROM outreach_leads WHERE coalesce(tags,'') LIKE ? AND status NOT IN ('do_not_contact','not_interested','bounced','unsubscribed')",
                (f"%{tag_filter}%",),
            ).fetchall()
            dots = [r[0] for r in rows_found]
        ts = now_iso()
        queued = 0
        skipped = 0
        for dot in dots[:1000]:
            lead = conn.execute("SELECT email_address, legal_name, company_officer, phy_state FROM fmcsa.leads WHERE dot_number=?", (dot,)).fetchone()
            if not lead:
                skipped += 1
                continue
            em = (lead["email_address"] or "").strip()
            if not em or "@" not in em or _is_blocked(conn, em):
                skipped += 1
                continue
            try:
                from app.ses import is_filing_agent
                if is_filing_agent(conn, em):
                    skipped += 1
                    continue
            except Exception:
                pass
            from app.ses import logical_broadcast_id, _ensure_logical_id_columns
            _ensure_logical_id_columns(conn)
            _lb = logical_broadcast_id(dot, template_id)
            ld = {"legal_name": lead["legal_name"], "company_officer": lead["company_officer"], "phy_state": lead["phy_state"]}
            extra = {"sender_name": "Stan", "sender_postal_address": "Truck Provider, 601 N East, Gardner, IL 60424"}
            try:
                from app.ses import spintax
                subject = spintax(render_text(template["subject"] or "", ld, extra))
                body = spintax(render_text(template["body"] or "", ld, extra))
            except Exception:
                subject = render_text(template["subject"] or "", ld, extra)
                body = render_text(template["body"] or "", ld, extra)
            if "{{unsubscribe_url}}" not in body:
                body = body.rstrip() + "\n\nUnsubscribe: {{unsubscribe_url}}"
            # atomic identity-guarded insert — no separate prior-check race; a re-queued identical
            # broadcast dedupes, a genuinely different template passes as a legitimate later message
            cur = conn.execute(
                """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,scheduled_at,status,created_at,updated_at,logical_id,campaign_id)
                   SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?
                   WHERE NOT EXISTS (SELECT 1 FROM send_queue sq WHERE sq.logical_id=? AND sq.status IN ('pending','processing','uncertain'))
                     AND NOT EXISTS (SELECT 1 FROM send_attempts sa WHERE sa.logical_id=? AND (sa.outcome='accepted' OR sa.finished_at IS NULL))""",
                (dot, template_id, None, 98, em, subject, body, ts, "pending", ts, ts, _lb, campaign_id, _lb, _lb),
            )
            if cur.rowcount and cur.rowcount > 0:
                queued += 1
            else:
                skipped += 1
        conn.execute(
            "INSERT INTO broadcasts(template_id,audience,tag,recipients,created_at,campaign_id) VALUES(?,?,?,?,?,?)",
            (template_id, audience, tag_filter, queued, ts, campaign_id),
        )
        conn.execute(
            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
            ("", "broadcast_created", "email", f"Broadcast to {audience}: {queued} queued, {skipped} skipped (template {template_id})", ts),
        )
        conn.commit()
        _audit(request, conn, "broadcast_send", f"template {template_id}, audience {audience}, queued {queued}")
        return {"ok": True, "queued": queued, "skipped": skipped, "audience": audience}
    finally:
        conn.close()


@router.get("/api/outreach/broadcasts")
def list_broadcasts():
    conn = connect()
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS broadcasts(id INTEGER PRIMARY KEY AUTOINCREMENT, template_id INTEGER, audience TEXT, tag TEXT, recipients INTEGER, created_at TEXT)"
        )
        return {"rows": rows(conn, "SELECT b.*, t.name template_name FROM broadcasts b LEFT JOIN templates t ON t.id=b.template_id ORDER BY b.id DESC LIMIT 50")}
    finally:
        conn.close()


@router.post("/api/outreach/import-leads")
def import_leads(payload: dict):
    """Manual import: rows of {email, company, officer, phone, state}. Synthetic X-series DOT numbers;
    dedupes by email across registry+queue+sent history; blocklist-enforced; enrolls into main sequence."""
    rows_in = payload.get("rows") or []
    if not rows_in or len(rows_in) > 2000:
        raise HTTPException(status_code=422, detail="1-2000 rows required")
    conn = connect()
    try:
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
        seq = conn.execute("SELECT id FROM sequences WHERE active=1 ORDER BY id LIMIT 1").fetchone()
        if not seq:
            raise HTTPException(status_code=409, detail="no active sequence")
        seq_id = seq["id"]
        ts = now_iso()
        added = 0
        dupes = 0
        invalid = 0
        blocked = 0
        for item in rows_in:
            em = (item.get("email") or "").strip().lower()
            if not em or "@" not in em or "." not in em.split("@")[-1]:
                invalid += 1
                continue
            if _is_blocked(conn, em):
                blocked += 1
                continue
            prior = conn.execute("SELECT 1 FROM fmcsa.leads WHERE lower(email_address)=? LIMIT 1", (em,)).fetchone()
            if prior:
                dupes += 1
                continue
            prior2 = conn.execute("SELECT 1 FROM sent_messages WHERE lower(recipient)=? LIMIT 1", (em,)).fetchone()
            if prior2:
                dupes += 1
                continue
            seq_row = conn.execute("SELECT coalesce(max(cast(substr(dot_number,2) as integer)),0) m FROM fmcsa.leads WHERE dot_number LIKE 'X%'").fetchone()
            next_n = int(seq_row["m"] or 0) + 1
            dot = f"X{next_n:07d}"
            conn.execute(
                "INSERT INTO fmcsa.leads(dot_number,legal_name,company_officer,email_address,phone,phy_state,power_units,has_email,authority_status,qualifying_date,add_date) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (dot, (item.get("company") or "").strip(), (item.get("officer") or "").strip(), em, (item.get("phone") or "").strip(), (item.get("state") or "").strip().upper()[:2], 1, 1, "Manual", ts[:10], ts[:10]),
            )
            conn.execute(
                "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,sequence_id,current_step,notes,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (dot, "queued", "manual-import", seq_id, 0, "manual import", ts, ts),
            )
            conn.execute(
                "INSERT INTO outreach_events(dot_number,event_type,channel,sequence_id,notes,created_at) VALUES(?,?,?,?,?,?)",
                (dot, "manual_imported", "email", seq_id, em, ts),
            )
            added += 1
        conn.commit()
        return {"ok": True, "added": added, "duplicates": dupes, "invalid": invalid, "blocked": blocked}
    finally:
        conn.close()


# ---------- Opportunity pipeline (commercial deals — Option B) ----------
# Deals are created ONLY by explicit human conversion. No scanner, reply
# classifier, or enrollment logic ever writes here.

def _opp_actor(request: Request) -> str:
    try:
        from app.google_auth import current_email
        em = current_email(request) or ""
    except Exception:
        em = ""
    return em.lower()


def _opp_enforce(conn: sqlite3.Connection, workspace_id: int, email: str, minimum: str = "viewer") -> None:
    from app.workspaces import require_workspace_role
    try:
        require_workspace_role(conn, workspace_id, email, minimum)
    except PermissionError:
        raise HTTPException(status_code=403, detail="not authorized for this workspace")



def _opp_reply_id(raw) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="reply_id must be an integer")


def _opp_value_cents(raw) -> int | None:
    """Validated deal value: non-negative integer cents within a sane bound, or None.
    Anything else is a client error, never a 500."""
    if raw is None:
        return None
    try:
        v = int(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="value_cents must be an integer")
    if v < 0:
        raise HTTPException(status_code=400, detail="value_cents cannot be negative")
    if v > 10_000_000_00:  # $10M ceiling — beyond that is a typo, not a deal
        raise HTTPException(status_code=400, detail="value_cents exceeds sane ceiling")
    return v

@router.post("/api/opportunities")
def create_opportunity_endpoint(request: Request, payload: dict[str, Any]):
    """Explicit human conversion — one open deal per carrier per workspace."""
    from app.opportunities import create_opportunity, ensure_opportunities_schema
    email = _opp_actor(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    workspace_id = int(payload.get("workspace_id") or 1)
    dot_number = str(payload.get("dot_number") or "").strip()
    if not dot_number:
        raise HTTPException(status_code=400, detail="dot_number required")
    conn = connect()
    try:
        _opp_enforce(conn, workspace_id, email, "recruiter")
        ensure_opportunities_schema(conn)
        try:
            opp_id = create_opportunity(
                conn,
                workspace_id,
                dot_number,
                owner_email=email,
                reply_id=_opp_reply_id(payload.get("reply_id")),
                value_cents=_opp_value_cents(payload.get("value_cents")),
                notes=(payload.get("notes") or "").strip()[:2000] or None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        row = conn.execute("SELECT * FROM opportunities WHERE id=?", (opp_id,)).fetchone()
        return dict(row)
    finally:
        conn.close()


@router.get("/api/opportunities")
def list_opportunities_endpoint(request: Request, workspace: int = Query(default=1), stage: str | None = Query(default=None)):
    from app.opportunities import list_opportunities, pipeline_summary, STAGES
    email = _opp_actor(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    conn = connect()
    try:
        _opp_enforce(conn, workspace, email, "viewer")
        opps = list_opportunities(conn, workspace, stage)
        # enrich with carrier identity from the fmcsa registry (read-only join by dot_number)
        if opps:
            try:
                fconn = sqlite3.connect(fmcsa_db_path())
                fconn.row_factory = sqlite3.Row
                for o in opps:
                    row = fconn.execute(
                        "SELECT legal_name, phy_state, power_units FROM leads WHERE dot_number=?",
                        (str(o["dot_number"]),),
                    ).fetchone()
                    if row:
                        o["company_name"] = row["legal_name"]
                        o["state"] = row["phy_state"]
                        o["power_units"] = row["power_units"]
                fconn.close()
            except Exception:
                pass  # enrichment is best-effort — deals remain correct without it
        summary = pipeline_summary(opps, now_iso())
        return {"opportunities": opps, "summary": summary, "stages": STAGES}
    finally:
        conn.close()


@router.post("/api/opportunities/{opportunity_id}/transition")
def transition_opportunity_endpoint(opportunity_id: int, request: Request, payload: dict[str, Any]):
    from app.opportunities import transition_opportunity_db
    email = _opp_actor(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    to_stage = str(payload.get("to_stage") or "").strip()
    conn = connect()
    try:
        row = conn.execute("SELECT workspace_id FROM opportunities WHERE id=?", (opportunity_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="opportunity not found")
        _opp_enforce(conn, int(row[0]), email, "recruiter")
        try:
            updated = transition_opportunity_db(conn, opportunity_id, to_stage, close_reason=(payload.get("close_reason") or "").strip()[:500] or None, actor_email=email)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return updated
    finally:
        conn.close()


@router.get("/api/opportunities/{opportunity_id}")
def get_opportunity_endpoint(opportunity_id: int, request: Request):
    """Deal detail: the deal row, full transition history, carrier context."""
    from app.opportunities import get_opportunity_detail
    email = _opp_actor(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    conn = connect()
    try:
        row = conn.execute("SELECT workspace_id FROM opportunities WHERE id=?", (opportunity_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="opportunity not found")
        _opp_enforce(conn, int(row[0]), email, "viewer")
        detail = get_opportunity_detail(conn, opportunity_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="opportunity not found")
        try:
            fconn = sqlite3.connect(fmcsa_db_path())
            fconn.row_factory = sqlite3.Row
            carrier = fconn.execute(
                "SELECT legal_name, phy_state, power_units, email_address, phone, authority_status FROM leads WHERE dot_number=?",
                (str(detail["dot_number"]),),
            ).fetchone()
            if carrier:
                detail["company_name"] = carrier["legal_name"]
                detail["state"] = carrier["phy_state"]
                detail["power_units"] = carrier["power_units"]
                detail["carrier_email"] = carrier["email_address"]
                detail["carrier_phone"] = carrier["phone"]
                detail["authority_status"] = carrier["authority_status"]
            fconn.close()
        except Exception:
            pass
        return detail
    finally:
        conn.close()


@router.patch("/api/opportunities/{opportunity_id}")
def update_opportunity_endpoint(opportunity_id: int, request: Request, payload: dict[str, Any]):
    from app.opportunities import update_opportunity_fields
    email = _opp_actor(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    conn = connect()
    try:
        row = conn.execute("SELECT workspace_id FROM opportunities WHERE id=?", (opportunity_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="opportunity not found")
        _opp_enforce(conn, int(row[0]), email, "recruiter")
        try:
            return update_opportunity_fields(
                conn,
                opportunity_id,
                value_cents=_opp_value_cents(payload["value_cents"]) if "value_cents" in payload else None,
                notes=(payload.get("notes") or "").strip()[:2000] or None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
    finally:
        conn.close()
