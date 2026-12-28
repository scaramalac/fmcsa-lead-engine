"""QWEN-045: per-week and per-state aggregation correctness tests.

Covers:
- ISO week bucketing correctness (boundaries, year-crossing) as implemented (strftime %Y-W%W)
- per-state breakdown attribution from fmcsa.leads.phy_state; unknown/empty bucketed honestly
- denominators consistent with totals
- workspace scoping respected
Synthetic fixtures, no network.
"""
import sqlite3

from app import ses


def _db(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    fmcsa = tmp_path / "fmcsa.db"
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fmcsa, raising=False)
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
        CREATE TABLE templates(id INTEGER PRIMARY KEY, name TEXT);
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

    fconn = sqlite3.connect(fmcsa)
    fconn.executescript(
        """
        CREATE TABLE leads(
            dot_number TEXT PRIMARY KEY,
            phy_state TEXT,
            legal_name TEXT
        );
        """
    )
    fconn.commit()
    fconn.close()
    return db, fmcsa


def _connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ses._reg_clock(conn)
    return conn


def _seed_fmcsa(fmcsa_path, rows):
    c = sqlite3.connect(fmcsa_path)
    for dot, state in rows:
        c.execute("INSERT OR REPLACE INTO leads(dot_number, phy_state, legal_name) VALUES(?,?,?)", (dot, state, f"Lead {dot}"))
    c.commit()
    c.close()


def _insert_msg(conn, *, dot, created_at, sender_account_id=1, status="sent", opened_at=None, replied_at=None, bounced_at=None, bot_open=0):
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,replied_at,bounced_at,bot_open,bot_click,step_order)
           VALUES(?,1,?,?,'S',?,?,?,?,?,?,?,0,1)""",
        (dot, sender_account_id, f"{dot.lower()}@x.com", status, created_at, opened_at, 1 if opened_at else 0, replied_at, bounced_at, bot_open),
    )


def _run(db, monkeypatch, workspace=""):
    monkeypatch.setattr(ses, "connect", lambda: _connect(db))
    monkeypatch.setattr(ses, "legacy_workspace_view", lambda ws: True)
    return ses.ses_analytics(period="all", workspace=workspace)


def test_per_week_bucketing_boundaries_and_year_crossing(tmp_path, monkeypatch):
    """Week buckets follow strftime('%Y-W%W', created_at) as implemented.
    Independent expected values (SQLite/strftime %W: week 00-53, Monday as first day of week 01):
      2025-12-29 (Mon) -> 2025-W52  (still 2025 week 52)
      2025-12-31 (Wed) -> 2025-W52
      2026-01-01 (Thu) -> 2026-W00  (year rolls, before first Monday)
      2026-01-04 (Sun) -> 2026-W00
      2026-01-05 (Mon) -> 2026-W01
    Also verifies per-week open/reply/bounce rates denominators are that week's sent count.
    """
    db, fmcsa = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ws1.com',1,'ses',1)")

    # 2025-W52: 2 sent, 1 human open, 1 reply, 0 bounce
    _insert_msg(conn, dot="D1", created_at="2025-12-29T10:00:00Z", opened_at="2025-12-29T11:00:00Z", replied_at="2025-12-29T12:00:00Z")
    _insert_msg(conn, dot="D2", created_at="2025-12-31T10:00:00Z")

    # 2026-W00: 3 sent, 1 bot-open (excluded), 1 bounce
    _insert_msg(conn, dot="D3", created_at="2026-01-01T10:00:00Z", opened_at="2026-01-01T11:00:00Z", bot_open=1)
    _insert_msg(conn, dot="D4", created_at="2026-01-02T10:00:00Z", bounced_at="2026-01-02T11:00:00Z")
    _insert_msg(conn, dot="D5", created_at="2026-01-04T10:00:00Z")

    # 2026-W01: 1 sent
    _insert_msg(conn, dot="D6", created_at="2026-01-05T10:00:00Z", opened_at="2026-01-05T11:00:00Z")

    conn.commit()
    conn.close()
    _seed_fmcsa(fmcsa, [(f"D{i}", "CA") for i in range(1, 7)])

    res = _run(db, monkeypatch)
    by_week = {r["week"]: r for r in res["per_week"]}

    # Independent expectations
    assert "2025-W52" in by_week
    assert "2026-W00" in by_week
    assert "2026-W01" in by_week

    w52 = by_week["2025-W52"]
    assert w52["sent"] == 2
    assert w52["opened"] == 1   # only D1 human open
    assert w52["replied"] == 1
    assert w52["bounced"] == 0
    assert w52["open_rate"] == 50.0  # 1/2
    assert w52["reply_rate"] == 50.0 # 1/2

    w00 = by_week["2026-W00"]
    assert w00["sent"] == 3
    assert w00["opened"] == 0   # bot open excluded
    assert w00["replied"] == 0
    assert w00["bounced"] == 1
    assert w00["open_rate"] == 0.0
    assert w00["reply_rate"] == 0.0

    w01 = by_week["2026-W01"]
    assert w01["sent"] == 1
    assert w01["opened"] == 1
    assert w01["open_rate"] == 100.0
    assert w01["reply_rate"] == 0.0

    # Denominators consistent: sum of per-week sent == total sent
    assert sum(int(r["sent"]) for r in res["per_week"]) == int(res["totals"]["sent"])


def test_per_state_attribution_and_unknown_bucket(tmp_path, monkeypatch):
    """State comes from fmcsa.leads.phy_state joined on dot_number.
    Empty/NULL phy_state must bucket as '(unknown)'. Rates use per-state sent denominators.
    """
    db, fmcsa = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ws1.com',1,'ses',1)")

    # TX: 2 sent, 1 human open, 1 reply
    _insert_msg(conn, dot="TX1", created_at="2026-12-01T10:00:00Z", opened_at="2026-12-01T11:00:00Z", replied_at="2026-12-01T12:00:00Z")
    _insert_msg(conn, dot="TX2", created_at="2026-12-01T10:00:00Z")
    # CA: 1 sent, bot open only
    _insert_msg(conn, dot="CA1", created_at="2026-12-01T10:00:00Z", opened_at="2026-12-01T11:00:00Z", bot_open=1)
    # Empty state -> (unknown)
    _insert_msg(conn, dot="U1", created_at="2026-12-01T10:00:00Z")
    # NULL state -> (unknown)
    _insert_msg(conn, dot="U2", created_at="2026-12-01T10:00:00Z", opened_at="2026-12-01T11:00:00Z")

    conn.commit()
    conn.close()
    _seed_fmcsa(fmcsa, [
        ("TX1", "TX"),
        ("TX2", "TX"),
        ("CA1", "CA"),
        ("U1", ""),      # empty => (unknown)
        ("U2", None),    # null => (unknown)
    ])

    res = _run(db, monkeypatch)
    by_state = {r["state"]: r for r in res["per_state"]}

    assert by_state["TX"]["sent"] == 2
    assert by_state["TX"]["opened"] == 1
    assert by_state["TX"]["replied"] == 1
    assert by_state["TX"]["open_rate"] == 50.0
    assert by_state["TX"]["reply_rate"] == 50.0

    assert by_state["CA"]["sent"] == 1
    assert by_state["CA"]["opened"] == 0  # bot-open excluded
    assert by_state["CA"]["open_rate"] == 0.0

    assert by_state["(unknown)"]["sent"] == 2
    assert by_state["(unknown)"]["opened"] == 1  # U2 human open
    assert by_state["(unknown)"]["open_rate"] == 50.0

    # No raw empty/null state keys leaked
    assert "" not in by_state
    assert None not in by_state

    # Denominators consistent with totals
    assert sum(int(r["sent"]) for r in res["per_state"]) == int(res["totals"]["sent"])


def test_workspace_scoping_respected_for_week_and_state(tmp_path, monkeypatch):
    """Workspace filter must scope per_week and per_state (no cross-counting)."""
    db, fmcsa = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ws1.com',1,'ses',1)")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(2,'b@ws2.com',1,'ses',2)")

    # Workspace 1: 2 sent in 2026-W01, TX
    _insert_msg(conn, dot="W1A", created_at="2026-01-06T10:00:00Z", sender_account_id=1, opened_at="2026-01-06T11:00:00Z")
    _insert_msg(conn, dot="W1B", created_at="2026-01-07T10:00:00Z", sender_account_id=1)
    # Workspace 2: 5 sent in 2026-W01, CA (must NOT leak into ws1)
    for i in range(5):
        _insert_msg(conn, dot=f"W2{i}", created_at="2026-01-08T10:00:00Z", sender_account_id=2, opened_at="2026-01-08T11:00:00Z")

    conn.commit()
    conn.close()
    _seed_fmcsa(fmcsa, [("W1A", "TX"), ("W1B", "TX")] + [(f"W2{i}", "CA") for i in range(5)])

    res = _run(db, monkeypatch, workspace="1")
    by_week = {r["week"]: r for r in res["per_week"]}
    by_state = {r["state"]: r for r in res["per_state"]}

    # Week scoped to ws1 only
    assert by_week["2026-W01"]["sent"] == 2
    assert by_week["2026-W01"]["opened"] == 1
    assert by_week["2026-W01"]["open_rate"] == 50.0

    # State scoped to ws1 only
    assert set(by_state.keys()) == {"TX"}
    assert by_state["TX"]["sent"] == 2
    assert "CA" not in by_state

    # Totals consistent
    assert int(res["totals"]["sent"]) == 2
    assert sum(int(r["sent"]) for r in res["per_week"]) == 2
    assert sum(int(r["sent"]) for r in res["per_state"]) == 2
