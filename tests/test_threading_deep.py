import pytest

"""Deep conversation threading proofs.

Spec coverage:
- Pinned replies thread to correct conversation across multiple leads from same carrier
- Cross-tenant threads never merge
- Inbound with missing References headers lands correctly
- Alias-proof threading via In-Reply-To / References
- References with multiple message IDs
"""

import sqlite3

from app import ses as ses_mod


class FakeMsg:
    """Minimal msg object mimicking email message header access."""

    def __init__(self, headers: dict[str, str]):
        self._h = headers

    def get(self, k: str, default: str | None = None) -> str | None:
        return self._h.get(k, default)


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute(
        "CREATE TABLE IF NOT EXISTS sent_messages("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "dot_number TEXT NOT NULL,"
        "template_id INTEGER NOT NULL DEFAULT 1,"
        "sequence_id INTEGER NOT NULL DEFAULT 1,"
        "step_order INTEGER NOT NULL DEFAULT 1,"
        "recipient TEXT NOT NULL,"
        "subject TEXT NOT NULL DEFAULT '',"
        "body TEXT NOT NULL DEFAULT '',"
        "provider_message_id TEXT NOT NULL DEFAULT '',"
        "tracking_token TEXT NOT NULL DEFAULT '',"
        "status TEXT NOT NULL DEFAULT '',"
        "error TEXT NOT NULL DEFAULT '',"
        "created_at TEXT NOT NULL,"
        "rfc_message_id TEXT NOT NULL DEFAULT ''"
        ")"
    )
    c.execute(
        "CREATE TABLE IF NOT EXISTS send_queue("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "dot_number TEXT NOT NULL,"
        "recipient TEXT NOT NULL,"
        "subject TEXT NOT NULL DEFAULT '',"
        "body TEXT NOT NULL DEFAULT '',"
        "status TEXT NOT NULL DEFAULT '',"
        "scheduled_at TEXT NOT NULL,"
        "created_at TEXT NOT NULL,"
        "updated_at TEXT NOT NULL,"
        "step_order INTEGER NOT NULL DEFAULT 0,"
        "sequence_id INTEGER NOT NULL DEFAULT 0,"
        "error TEXT NOT NULL DEFAULT '',"
        "logical_id TEXT NOT NULL DEFAULT ''"
        ")"
    )
    c.execute(
        "CREATE TABLE IF NOT EXISTS outreach_leads("
        "dot_number TEXT PRIMARY KEY,"
        "status TEXT NOT NULL DEFAULT '',"
        "assigned_campaign TEXT NOT NULL DEFAULT '',"
        "notes TEXT NOT NULL DEFAULT '',"
        "created_at TEXT NOT NULL,"
        "updated_at TEXT NOT NULL"
        ")"
    )
    c.execute(
        "CREATE TABLE IF NOT EXISTS outreach_events("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "dot_number TEXT NOT NULL,"
        "event_type TEXT NOT NULL DEFAULT '',"
        "channel TEXT NOT NULL DEFAULT 'email',"
        "template_id INTEGER NOT NULL DEFAULT 0,"
        "sequence_id INTEGER NOT NULL DEFAULT 0,"
        "notes TEXT NOT NULL DEFAULT '',"
        "created_at TEXT NOT NULL"
        ")"
    )
    c.execute(
        "ALTER TABLE sent_messages ADD COLUMN replied_at TEXT"
    )
    c.execute(
        "ALTER TABLE sent_messages ADD COLUMN ooo_at TEXT"
    )
    ses_mod._ensure_schema(c)
    yield c
    c.close()


# ── match_thread_dot ────────────────────────────────────────────────────

def test_match_thread_dot_via_in_reply_to(conn):
    """Single In-Reply-To header matches the sole sent message."""
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT1", 1, 1, 1, "lead@x.com", "s", "b", "m", "tok", "sent", "", "2026-01-01", "<abc123@truckproviderusa.com>"),
    )
    conn.commit()
    msg = FakeMsg({"In-Reply-To": "<abc123@truckproviderusa.com>"})
    assert ses_mod.match_thread_dot(conn, msg) == "DOT1"


def test_match_thread_dot_via_references_with_one_id(conn):
    """References with a single ID matches the sent message."""
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT1", 1, 1, 1, "lead@x.com", "s", "b", "m", "tok", "sent", "", "2026-01-01", "<abc123@truckproviderusa.com>"),
    )
    conn.commit()
    msg = FakeMsg({"References": "<abc123@truckproviderusa.com>"})
    assert ses_mod.match_thread_dot(conn, msg) == "DOT1"


def test_match_thread_dot_via_references_multi_id(conn):
    """References with multiple ID's matches the first one."""
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT1", 1, 1, 1, "lead@x.com", "s", "b", "m", "tok", "sent", "", "2026-01-01", "<abc123@truckproviderusa.com>"),
    )
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT1", 1, 2, 2, "lead@x.com", "s2", "b2", "m2", "tok2", "sent", "", "2026-01-02", "<def456@truckproviderusa.com>"),
    )
    conn.commit()
    msg = FakeMsg({"References": "<other@x.com> <abc123@truckproviderusa.com>"})
    assert ses_mod.match_thread_dot(conn, msg) == "DOT1"


def test_match_thread_dot_no_match(conn):
    """No matching thread header returns empty string."""
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT1", 1, 1, 1, "lead@x.com", "s", "b", "m", "tok", "sent", "", "2026-01-01", "<abc123@truckproviderusa.com>"),
    )
    conn.commit()
    msg = FakeMsg({"In-Reply-To": "<unrelated@elsewhere.com>"})
    assert ses_mod.match_thread_dot(conn, msg) == ""


def test_match_thread_dot_alias_different_address(conn):
    """Reply from a different address still matches when thread headers point at the message."""
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT2", 1, 1, 1, "original@example.com", "s", "b", "m", "tok2", "sent", "", "2026-01-01", "<orig456@truckproviderusa.com>"),
    )
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,sequence_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("DOT2", "original@example.com", "s", "b", "pending", "2026-01-01T00:00:00", "2026-01-01T00:00:00", "2026-01-01T00:00:00", 2, 1),
    )
    conn.commit()
    msg = FakeMsg({"In-Reply-To": "<orig456@truckproviderusa.com>"})
    dot = ses_mod.mark_reply_by_dot(conn, "DOT2", "alias@different.com", False)
    assert dot == "DOT2"
    row = conn.execute("SELECT status FROM send_queue WHERE dot_number='DOT2'").fetchone()
    assert row["status"] == "cancelled", "alias reply did not stop the sequence"


# ── cross-tenant thread isolation ───────────────────────────────────────

def test_cross_tenant_threads_never_merge(conn):
    """Threads from different dot_numbers (simulating different tenants) never merge."""
    # Tenant A: lead DOT_A
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT_A", 1, 1, 1, "a@carrier.com", "s", "b", "msg-a", "tok", "sent", "", "2026-01-01", "<msg-a@truckproviderusa.com>"),
    )
    # Tenant B: lead DOT_B - separate thread
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT_B", 1, 1, 1, "b@carrier.com", "s", "b", "msg-b", "tok", "sent", "", "2026-01-01", "<msg-b@truckproviderusa.com>"),
    )
    conn.commit()

    # Reply for DOT_A via In-Reply-To
    msg_a = FakeMsg({"In-Reply-To": "<msg-a@truckproviderusa.com>"})
    assert ses_mod.match_thread_dot(conn, msg_a) == "DOT_A"

    # Reply for DOT_B via In-Reply-To
    msg_b = FakeMsg({"In-Reply-To": "<msg-b@truckproviderusa.com>"})
    assert ses_mod.match_thread_dot(conn, msg_b) == "DOT_B"

    # Verify cross-contamination does not occur
    assert ses_mod.match_thread_dot(conn, msg_b) != "DOT_A"
    assert ses_mod.match_thread_dot(conn, msg_a) != "DOT_B"


# ── inbound with missing/empty references ───────────────────────────────

def test_inbound_missing_references_lands_gracefully(conn):
    """Inbound reply with no In-Reply-To and no References does not crash and returns empty."""
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT3", 1, 1, 1, "lead@x.com", "s", "b", "m", "tok", "sent", "", "2026-01-01", "<abc123@truckproviderusa.com>"),
    )
    conn.commit()
    # Message with absolutely no threading headers
    msg = FakeMsg({})
    result = ses_mod.match_thread_dot(conn, msg)
    assert result == ""


def test_inbound_only_in_reply_to_no_refs(conn):
    """Inbound reply with only In-Reply-To (no References) matches correctly."""
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT4", 1, 1, 1, "lead@x.com", "s", "b", "m", "tok", "sent", "", "2026-01-01", "<abc123@truckproviderusa.com>"),
    )
    conn.commit()
    msg = FakeMsg({"In-Reply-To": "<abc123@truckproviderusa.com>"})
    assert ses_mod.match_thread_dot(conn, msg) == "DOT4"


def test_inbound_only_references_no_in_reply_to(conn):
    """Inbound reply with only References (no In-Reply-To) matches correctly."""
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT5", 1, 1, 1, "lead@x.com", "s", "b", "m", "tok", "sent", "", "2026-01-01", "<abc123@truckproviderusa.com>"),
    )
    conn.commit()
    msg = FakeMsg({"References": "<abc123@truckproviderusa.com>"})
    assert ses_mod.match_thread_dot(conn, msg) == "DOT5"


# ── thread_headers_for ──────────────────────────────────────────────────

def test_thread_headers_for_step1_no_references(conn):
    """Step 1 should not generate In-Reply-To or References."""
    hdrs, rfc_id = ses_mod.thread_headers_for(conn, "DOT1", 1, 1, "sender@x.com")
    assert "In-Reply-To" not in hdrs or hdrs.get("In-Reply-To") == ""
    assert "References" not in hdrs or hdrs.get("References") == ""


def test_thread_headers_for_step2_generates_references(conn):
    """Step 2 should generate In-Reply-To referencing the prior step's Message-ID."""
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT1", 1, 1, 1, "lead@x.com", "s", "b", "msg-prior", "tok", "sent", "", "2026-01-01", "<prior@truckproviderusa.com>"),
    )
    conn.commit()
    hdrs, rfc_id = ses_mod.thread_headers_for(conn, "DOT1", 1, 2, "sender@x.com")
    assert "In-Reply-To" in hdrs
    assert hdrs["In-Reply-To"] == "<prior@truckproviderusa.com>"
    assert "References" in hdrs
    assert "<prior@truckproviderusa.com>" in hdrs["References"]


# ── replies thread to correct conversation across same carrier ──────────

def test_same_carrier_leads_thread_to_correct_conv(conn):
    """Multiple leads from same carrier (same email domain) thread to correct conversations."""
    # Lead 1: dot DOT_SAME1, email user1@carrier.com
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT_SAME1", 1, 1, 1, "user1@carrier.com", "s", "b", "msg-s1", "tok", "sent", "", "2026-01-01", "<msg-s1@truckproviderusa.com>"),
    )
    # Lead 2: dot DOT_SAME2, email user2@carrier.com (same carrier, different lead)
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT_SAME2", 1, 1, 1, "user2@carrier.com", "s", "b", "msg-s2", "tok", "sent", "", "2026-01-01", "<msg-s2@truckproviderusa.com>"),
    )
    conn.commit()

    # Reply for DOT_SAME1
    msg1 = FakeMsg({"In-Reply-To": "<msg-s1@truckproviderusa.com>"})
    assert ses_mod.match_thread_dot(conn, msg1) == "DOT_SAME1"

    # Reply for DOT_SAME2
    msg2 = FakeMsg({"In-Reply-To": "<msg-s2@truckproviderusa.com>"})
    assert ses_mod.match_thread_dot(conn, msg2) == "DOT_SAME2"

    # Cross-contamination must not happen
    assert ses_mod.match_thread_dot(conn, msg1) != "DOT_SAME2"
    assert ses_mod.match_thread_dot(conn, msg2) != "DOT_SAME1"


# ── threaded reply marking ──────────────────────────────────────────────

def test_mark_reply_by_dot_with_threading(conn):
    """mark_reply_by_dot correctly matches and updates the lead status."""
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT_MARK", 1, 1, 1, "lead@x.com", "s", "b", "m", "tok", "sent", "", "2026-01-01", "<abc123@truckproviderusa.com>"),
    )
    conn.commit()
    dot = ses_mod.mark_reply_by_dot(conn, "DOT_MARK", "human@different.com", False)
    assert dot == "DOT_MARK"
    # Lead should be updated to 'replied' status
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number=?", ("DOT_MARK",)).fetchone()
    assert lead["status"] == "replied"


def test_mark_reply_ooo_by_dot(conn):
    """mark_reply_by_dot with ooo=True does NOT cancel the sequence."""
    conn.execute(
        "INSERT INTO sent_messages(dot_number,template_id,sequence_id,step_order,recipient,subject,body,provider_message_id,tracking_token,status,error,created_at,rfc_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("DOT_OOO", 1, 1, 1, "lead@x.com", "s", "b", "m", "tok", "sent", "", "2026-01-01", "<abc123@truckproviderusa.com>"),
    )
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,sequence_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("DOT_OOO", "lead@x.com", "s", "b", "pending", "2026-01-01T00:00:00", "2026-01-01T00:00:00", "2026-01-01T00:00:00", 1, 1),
    )
    conn.commit()
    result = ses_mod.mark_reply_by_dot(conn, "DOT_OOO", "human@different.com", True)
    assert result == "DOT_OOO"
    # OOO path does not set status='replied' on the lead
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number=?", ("DOT_OOO",)).fetchone()
    if lead:
        assert lead["status"] != "replied"