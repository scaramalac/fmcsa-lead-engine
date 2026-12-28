"""SLA badge integration: thread_sla_map scoping + /api/ses/replies sla attachment.
Synthetic fixtures only — no network, deterministic timestamps."""
import sqlite3
import pytest

T0 = "2026-12-20T10:00:00Z"
T2H = "2026-12-20T12:00:00Z"   # +2h — within the 4h target
T6H = "2026-12-20T16:00:00Z"   # +6h — breached
NOW = "2026-12-21T10:00:00Z"   # a full day later — anything unanswered is breached


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE replies(id INTEGER PRIMARY KEY, dot_number TEXT, sender TEXT, account_email TEXT, created_at TEXT)")
    c.execute("CREATE TABLE sent_messages(id INTEGER PRIMARY KEY, recipient TEXT, status TEXT, created_at TEXT, sender_account_id INTEGER)")
    c.execute("CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY, sender_email TEXT, workspace_id INTEGER)")
    # workspace 1 mailbox / workspace 2 mailbox
    c.execute("INSERT INTO sender_accounts VALUES(1,'ws1@example.com',1)")
    c.execute("INSERT INTO sender_accounts VALUES(2,'ws2@example.com',2)")
    yield c
    c.close()


def test_met_within_target(conn):
    from app.ses import thread_sla_map
    conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws1@example.com',?)", (T0,))
    conn.execute("INSERT INTO sent_messages VALUES(1,'lead@co.test','sent',?,1)", (T2H,))
    m = thread_sla_map(conn, "1", ["lead@co.test"], now=NOW)
    assert m["lead@co.test"]["state"] == "met"


def test_breached_when_slow(conn):
    from app.ses import thread_sla_map
    conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws1@example.com',?)", (T0,))
    conn.execute("INSERT INTO sent_messages VALUES(1,'lead@co.test','sent',?,1)", (T6H,))
    m = thread_sla_map(conn, "1", ["lead@co.test"], now=NOW)
    assert m["lead@co.test"]["state"] == "breached"


def test_pending_unanswered_is_breached_after_target(conn):
    from app.ses import thread_sla_map
    conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws1@example.com',?)", (T0,))
    m = thread_sla_map(conn, "1", ["lead@co.test"], now=NOW)
    assert m["lead@co.test"]["state"] == "breached"


def test_other_workspaces_reply_never_satisfies_this_workspace(conn):
    """Tenant isolation on the OUTBOUND side: workspace 2's response must not count for workspace 1."""
    from app.ses import thread_sla_map
    conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws1@example.com',?)", (T0,))
    # the reply went out through workspace 2's identity
    conn.execute("INSERT INTO sent_messages VALUES(1,'lead@co.test','sent',?,2)", (T2H,))
    m = thread_sla_map(conn, "1", ["lead@co.test"], now=NOW)
    assert m["lead@co.test"]["state"] == "breached", "cross-tenant outbound must not count as this workspace's response"
    # but for workspace 2 it does count
    conn.execute("INSERT INTO replies VALUES(2,'D1','lead@co.test','ws2@example.com',?)", (T0,))
    m2 = thread_sla_map(conn, "2", ["lead@co.test"], now=NOW)
    assert m2["lead@co.test"]["state"] == "met"


def test_outbound_before_inbound_does_not_count(conn):
    """Cold outreach predating the inbound is not a 'response' to it."""
    from app.ses import thread_sla_map
    conn.execute("INSERT INTO sent_messages VALUES(1,'lead@co.test','sent','2026-12-19T10:00:00Z',1)")
    conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws1@example.com',?)", (T0,))
    m = thread_sla_map(conn, "1", ["lead@co.test"], now=NOW)
    assert m["lead@co.test"]["state"] == "breached"


def test_inbound_scoped_to_workspace_mailbox(conn):
    """Workspace 1's SLA must be computed only from replies that arrived at ITS mailboxes."""
    from app.ses import thread_sla_map
    conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws2@example.com',?)", (T0,))
    m = thread_sla_map(conn, "1", ["lead@co.test"], now=NOW)
    assert "lead@co.test" not in m, "inbound at another tenant's mailbox must be invisible"


def test_empty_and_missing(conn):
    from app.ses import thread_sla_map
    assert thread_sla_map(conn, "1", []) == {}
    assert thread_sla_map(conn, "1", ["nobody@co.test"], now=NOW) == {}


def test_sla_multi_sender_batched_correctness(conn):
    """N+1-elimination regression: many senders, mixed states — each sender's SLA
    must reflect ITS OWN first inbound/outbound pair, never a neighbor's."""
    from app.ses import thread_sla_map
    rid = 0
    mid = 0
    for i in range(30):
        em = f"multi{i}@example.test"
        rid += 1
        conn.execute("INSERT INTO replies VALUES(?,?,?,?,?)",
                     (rid, f"D{i}", em, "ws1@example.com", f"2026-12-20T08:{i % 60:02d}:00Z"))
    for i in range(15):
        mid += 1
        conn.execute("INSERT INTO sent_messages VALUES(?,?,?,?,?)",
                     (mid, f"multi{i}@example.test", "sent", f"2026-12-20T09:{i % 60:02d}:00Z", 1))
    conn.commit()
    m = thread_sla_map(conn, "1", [f"multi{i}@example.test" for i in range(30)], now=NOW)
    assert len(m) == 30
    for i in range(15):
        assert m[f"multi{i}@example.test"]["state"] == "met", f"sender {i}: {m.get(f'multi{i}@example.test')}"
    for i in range(15, 30):
        assert m[f"multi{i}@example.test"]["state"] == "breached", f"sender {i}: {m.get(f'multi{i}@example.test')}"


def test_followup_reply_reopens_window(conn):
    """OC-5 finding 1: a later unanswered follow-up must reopen the SLA window even
    when the original reply was answered — repeat contacts never stay 'met' forever."""
    from app.ses import thread_sla_map
    conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws1@example.com',?)", (T0,))
    conn.execute("INSERT INTO sent_messages VALUES(1,'lead@co.test','sent',?,1)", (T2H,))
    # follow-up arrives AFTER our response — new window, unanswered, a day old => breached
    conn.execute("INSERT INTO replies VALUES(2,'D1','lead@co.test','ws1@example.com','2026-12-20T18:00:00Z')")
    conn.commit()
    m = thread_sla_map(conn, "1", ["lead@co.test"], now=NOW)
    assert m["lead@co.test"]["state"] == "breached", m["lead@co.test"]


def test_followup_answered_within_target_is_met(conn):
    from app.ses import thread_sla_map
    conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws1@example.com',?)", (T0,))
    conn.execute("INSERT INTO sent_messages VALUES(1,'lead@co.test','sent',?,1)", (T2H,))
    conn.execute("INSERT INTO replies VALUES(2,'D1','lead@co.test','ws1@example.com','2026-12-20T18:00:00Z')")
    # answer the follow-up 1h later — within target => met
    conn.execute("INSERT INTO sent_messages VALUES(2,'lead@co.test','sent','2026-12-20T19:00:00Z',1)")
    conn.commit()
    m = thread_sla_map(conn, "1", ["lead@co.test"], now=NOW)
    assert m["lead@co.test"]["state"] == "met", m["lead@co.test"]


def test_stale_historical_response_does_not_satisfy_newer_followup(conn):
    """A response to the ORIGINAL thread must not count as answering the newer follow-up."""
    from app.ses import thread_sla_map
    conn.execute("INSERT INTO replies VALUES(1,'D1','lead@co.test','ws1@example.com',?)", (T0,))
    # response only to the original; follow-up after it is unanswered
    conn.execute("INSERT INTO sent_messages VALUES(1,'lead@co.test','sent',?,1)", (T2H,))
    conn.execute("INSERT INTO replies VALUES(2,'D1','lead@co.test','ws1@example.com','2026-12-21T09:00:00Z')")
    conn.commit()
    m = thread_sla_map(conn, "1", ["lead@co.test"], now=NOW)
    assert m["lead@co.test"]["state"] != "met", m["lead@co.test"]
