"""Gap-3 phase 2: campaign-scoped analytics filtering (Stan's Dec 28 directive:
'all tabs in the dashboard must reflect the selected campaign from the dropdown').
_campaign_scope composes the campaign fragment; record_accepted_send persists
campaign_id onto sent_messages so the filter has data to bite on."""
import sqlite3

from app.ses import _campaign_scope, record_accepted_send


def test_scope_empty_and_all_mean_no_filter():
    assert _campaign_scope("") == ("", [])
    assert _campaign_scope("all") == ("", [])
    assert _campaign_scope(None) == ("", [])


def test_scope_invalid_input_never_filters():
    assert _campaign_scope("abc") == ("", [])
    assert _campaign_scope("0") == ("", [])
    assert _campaign_scope("-3") == ("", [])


def test_scope_valid_id_filters():
    sql, params = _campaign_scope("7")
    assert sql == " AND campaign_id=?"
    assert params == [7]


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE sent_messages(
            id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, template_id INTEGER,
            sequence_id INTEGER, step_order INTEGER, recipient TEXT, subject TEXT, body TEXT,
            provider_message_id TEXT, tracking_token TEXT, status TEXT, error TEXT,
            created_at TEXT, sender_account_id INTEGER, rfc_message_id TEXT, body_hash TEXT,
            campaign_id INTEGER)"""
    )
    return conn


def test_record_accepted_send_persists_campaign():
    conn = _conn()
    record_accepted_send(
        conn, dot_number="111", template_id=1, sequence_id=2, step_order=1,
        recipient="a@example.invalid", subject="s", body="b", provider_message_id="pm1",
        campaign_id=5, created_at="2026-12-29T10:00:00",
    )
    row = conn.execute("SELECT campaign_id FROM sent_messages WHERE provider_message_id='pm1'").fetchone()
    assert row["campaign_id"] == 5


def test_record_accepted_send_null_campaign_stays_null():
    conn = _conn()
    record_accepted_send(
        conn, dot_number="111", template_id=1, sequence_id=2, step_order=1,
        recipient="a@example.invalid", subject="s", body="b", provider_message_id="pm2",
        created_at="2026-12-29T10:00:00",
    )
    row = conn.execute("SELECT campaign_id FROM sent_messages WHERE provider_message_id='pm2'").fetchone()
    assert row["campaign_id"] is None


def test_campaign_filter_selects_only_own_rows():
    """End-to-end shape of the analytics composition: workspace fragment + campaign fragment
    concatenated, unqualified campaign_id resolving against the only bearing table."""
    conn = _conn()
    for cid, pm in ((5, "a"), (5, "b"), (6, "c"), (None, "legacy")):
        record_accepted_send(
            conn, dot_number="111", template_id=1, sequence_id=2, step_order=1,
            recipient="x@example.invalid", subject="s", body="b", provider_message_id=pm,
            campaign_id=cid, created_at="2026-12-29T10:00:00",
        )
    sql, params = _campaign_scope("5")
    n = conn.execute(
        "SELECT count(*) c FROM sent_messages WHERE status='sent'" + sql, params
    ).fetchone()["c"]
    assert n == 2
    # unfiltered sees all four
    n_all = conn.execute("SELECT count(*) c FROM sent_messages WHERE status='sent'").fetchone()["c"]
    assert n_all == 4
    # a different campaign sees only its own one — never campaign 5's or legacy null rows
    sql6, params6 = _campaign_scope("6")
    n6 = conn.execute(
        "SELECT count(*) c FROM sent_messages WHERE status='sent'" + sql6, params6
    ).fetchone()["c"]
    assert n6 == 1


def test_campaign1_includes_legacy_null_rows():
    """Campaign 1 IS the legacy operation: NULL-campaign rows predate attribution and
    belong to it — the dashboard truth fix (Dec 31). Other campaigns still exclude NULLs."""
    sql, params = _campaign_scope("1")
    assert "IS NULL" in sql
    conn = _conn()
    for cid, pm in ((1, "a"), (None, "legacy1"), (None, "legacy2"), (5, "other")):
        record_accepted_send(
            conn, dot_number="111", template_id=1, sequence_id=2, step_order=1,
            recipient="x@example.invalid", subject="s", body="b", provider_message_id=pm,
            campaign_id=cid, created_at="2026-12-29T10:00:00",
        )
    n = conn.execute(
        "SELECT count(*) c FROM sent_messages WHERE status='sent'" + sql, params
    ).fetchone()["c"]
    assert n == 3  # campaign-1 row + both legacy nulls, never campaign 5
