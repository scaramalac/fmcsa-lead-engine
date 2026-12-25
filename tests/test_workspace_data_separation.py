"""Workspace data separation: selecting a business must show ONLY its own
mailbox, statistics, analytics, templates and senders — never the other's."""
import sqlite3
import pytest
from app import ses as ses_mod
from app.outreach import template_list, ensure_template_workspace


@pytest.fixture()
def two_ws(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(db))
    monkeypatch.setenv("FMCSA_DB_PATH", str(tmp_path / "fmcsa.db"))
    import importlib
    importlib.reload(ses_mod)
    # disposable database: build the schema through the exact production migration
    # chain (same as run_startup_migrations) — no reliance on import side effects or
    # shared repo-path databases.
    from app.outreach import init_outreach_db
    init_outreach_db()
    conn = ses_mod.connect()
    ses_mod._ensure_schema(conn)
    from app.workspaces import ensure_workspace_schema
    ensure_workspace_schema(conn)
    conn.commit()
    for t in ("sent_messages", "replies", "templates", "sender_accounts"):
        try:
            conn.execute(f"DELETE FROM {t}")
        except Exception:
            pass
    conn.commit()
    ts = "2026-12-24T00:00:00Z"
    conn.execute("INSERT INTO sender_accounts(id, sender_email, workspace_id, daily_limit, created_at) VALUES (1,'a@truck-provider.com',1,40,?),(2,'b@truck-provider.com',1,40,?),(3,'sec@carrier-security.example',2,40,?)", (ts, ts, ts))
    # workspace 1 evidence
    conn.execute("INSERT INTO sent_messages(dot_number,status,created_at,sender_account_id,recipient,subject,body) VALUES ('D1','sent','2026-12-24T15:00:00Z',1,'r1@x.com','s','b')")
    conn.execute("INSERT INTO replies(dot_number,sender,account_email,created_at,classification) VALUES ('D1','x@y.com','a@truck-provider.com','2026-12-24T15:30:00Z','positive')")
    conn.execute("INSERT INTO templates(channel,name,body,active,created_at,updated_at) VALUES ('email','tp-first','b1',1,'2026-12-24T00:00:00Z','2026-12-24T00:00:00Z')")
    # workspace 2 evidence
    conn.execute("INSERT INTO sent_messages(dot_number,status,created_at,sender_account_id,recipient,subject,body) VALUES ('D2','sent','2026-12-24T15:00:00Z',3,'r2@x.com','s','b')")
    conn.execute("INSERT INTO replies(dot_number,sender,account_email,created_at,classification) VALUES ('D2','z@y.com','sec@carrier-security.example','2026-12-24T15:30:00Z','positive')")
    conn.commit()
    ensure_template_workspace(conn)
    conn.execute("INSERT INTO templates(channel,name,body,active,created_at,updated_at,workspace_id) VALUES ('email','sec-first','b2',1,'2026-12-24T00:00:00Z','2026-12-24T00:00:00Z',2)")
    conn.commit()
    yield conn
    conn.close()


def test_sender_scope_isolates_workspaces(two_ws):
    conn = two_ws
    sql1, p1 = ses_mod.workspace_scope(conn, "1")
    sql2, p2 = ses_mod.workspace_scope(conn, "2")
    n1 = conn.execute("SELECT count(*) FROM sent_messages WHERE 1=1" + sql1, p1).fetchone()[0]
    n2 = conn.execute("SELECT count(*) FROM sent_messages WHERE 1=1" + sql2, p2).fetchone()[0]
    assert n1 == 1 and n2 == 1


def test_workspace_with_no_senders_sees_nothing(two_ws):
    conn = two_ws
    sql, p = ses_mod.workspace_scope(conn, "99")
    assert conn.execute("SELECT count(*) FROM sent_messages WHERE 1=1" + sql, p).fetchone()[0] == 0
    rsql, rp = ses_mod.workspace_replies_scope(conn, "99")
    assert conn.execute("SELECT count(*) FROM replies WHERE 1=1" + rsql, rp).fetchone()[0] == 0


def test_replies_scope_isolates_mailboxes(two_ws):
    conn = two_ws
    rsql, rp = ses_mod.workspace_replies_scope(conn, "2")
    rows = conn.execute("SELECT dot_number FROM replies WHERE 1=1" + rsql, rp).fetchall()
    assert [r[0] for r in rows] == ["D2"]
    rsql1, rp1 = ses_mod.workspace_replies_scope(conn, "1")
    rows1 = conn.execute("SELECT dot_number FROM replies WHERE 1=1" + rsql1, rp1).fetchall()
    assert [r[0] for r in rows1] == ["D1"]


def test_templates_isolated_per_workspace(two_ws):
    conn = two_ws
    tp = [t["name"] for t in template_list(conn, "1")]
    sec = [t["name"] for t in template_list(conn, "2")]
    assert "tp-first" in tp and "sec-first" not in tp
    assert "sec-first" in sec and "tp-first" not in sec
    # aggregate view still shows both (back-compat, no param)
    assert len(template_list(conn)) == 2


def test_null_attribution_belongs_only_to_legacy_workspace(two_ws):
    conn = two_ws
    conn.execute("INSERT INTO sent_messages(dot_number,status,created_at,sender_account_id,recipient,subject,body) VALUES ('D9','sent','2026-12-24T15:00:00Z',NULL,'r9@x.com','s','b')")
    conn.commit()
    sql1, p1 = ses_mod.workspace_scope(conn, "1")
    sql2, p2 = ses_mod.workspace_scope(conn, "2")
    assert conn.execute("SELECT count(*) FROM sent_messages WHERE dot_number='D9' AND 1=1" + sql1, p1).fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM sent_messages WHERE dot_number='D9' AND 1=1" + sql2, p2).fetchone()[0] == 0
