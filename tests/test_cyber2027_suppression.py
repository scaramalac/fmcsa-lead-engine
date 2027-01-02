"""Cyber 2027 suppression / opt-out interaction proofs.

Pins reconcile + opt_out_check behavior (synthetic, in-memory sqlite):
- blocklist suppression after enrollment stops series at next reconcile
- outreach_leads do_not_contact stops series
- positive human reply (classification positive-*) stops automation
- active (non-terminal) opportunity stops automation; terminal does not
- stop is permanent: reconcile never restarts a stopped series even if opt-out evidence disappears

Skips cleanly when cyber2027 modules are not present on this branch.
"""
import json
import sqlite3
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

c27 = pytest.importorskip("app.cyber2027")
c27api = pytest.importorskip("app.cyber2027_api")

UTC = ZoneInfo("UTC")


@pytest.fixture(autouse=True)
def _post_warmup_policy_mode(monkeypatch):
    """These modules pin behavior under the standard post-warmup fleet policy
    (15+ band) they were written for. The warmup band itself — 10-14 eligible,
    15+ held-deferred, recheck never size-gated — is pinned explicitly in
    tests/test_cyber2027_warmup_band.py (operator directive Dec 31)."""
    monkeypatch.setattr(c27, "warmup_is_active", lambda conn, on_date=None: False)


@pytest.fixture()
def conn():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE send_queue(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, template_id INTEGER, sequence_id INTEGER,
        step_order INTEGER, recipient TEXT, subject TEXT, body TEXT, status TEXT, scheduled_at TEXT,
        attempts INTEGER DEFAULT 0, error TEXT DEFAULT '', created_at TEXT, updated_at TEXT, logical_id TEXT,
        sender_account_id INTEGER, campaign_id INTEGER, enrollment_id INTEGER)""")
    db.execute("""CREATE TABLE send_attempts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, queue_id INTEGER NOT NULL, correlation_id TEXT NOT NULL DEFAULT '',
        attempt_n INTEGER NOT NULL DEFAULT 1, recipient TEXT NOT NULL DEFAULT '', started_at TEXT NOT NULL,
        finished_at TEXT, outcome TEXT NOT NULL DEFAULT '', provider_message_id TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '', logical_id TEXT)""")
    db.execute("""CREATE TABLE outreach_leads(
        dot_number TEXT PRIMARY KEY, email TEXT, status TEXT, updated_at TEXT)""")
    db.execute("""CREATE TABLE replies(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, classification TEXT, body TEXT, created_at TEXT)""")
    # schema mirrors production app/opportunities.py: workspace_id is NOT NULL there — the
    # workspace-scoped deal check is the isolation boundary the audit pins, so the fixture
    # must carry the column (legacy-null rows share workspace 0 and match each other).
    db.execute("""CREATE TABLE opportunities(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, stage TEXT, created_at TEXT, workspace_id INTEGER)""")
    db.execute("""CREATE TABLE suppression_list(
        id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT, reason TEXT, active INTEGER DEFAULT 1, created_at TEXT)""")
    db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '', updated_at TEXT)")
    db.execute("INSERT INTO settings(key,value) VALUES('postal_address','123 Test Ave, Dallas TX 75001')")
    db.execute("INSERT INTO settings(key,value) VALUES('public_base_url','https://portal.example.org')")
    db.execute("INSERT INTO settings(key,value) VALUES('cyber2027_content_approvals','{\"c2a_forecast_verified\":true,\"c3_pricing_confirmed\":true,\"c4_targets_confirmed\":true}')")
    c27.ensure_cyber2027_schema(db)
    yield db
    db.close()


def _lead(**kw):
    base = {
        "dot_number": "12345",
        "legal_name": "Acme Trucking Inc",
        "phy_street": "1 Main St",
        "phy_city": "Dallas",
        "phy_state": "TX",
        "phy_zip": "75001",
        "phy_country": "US",
        "telephone": "5550001111",
        "email_address": "owner@acmetrucking.com",
        "power_units": "120",
        "truck_units": "120",
        "usdot_status": "A",
        "docket_number": "MC123",
        "carrier_operation": "Interstate common carrier",
        "authority_status": "A",
        "classdef": "AUTHORIZED FOR HIRE - PROPERTY",
        "mcs150_date": "2025-01-15",
        "mcs150_mileage": "500000",
        "safety_rating": "Satisfactory",
        "recordable_crash_total": "0",
    }
    base.update(kw)
    return base


def _manifest():
    intros = []
    for step in (1, 2, 3, 4):
        for arm in ("A", "B"):
            cid = "C1A" if (step == 1 and arm == "A") else f"C{step}{arm}"
            intros.append({"id": cid, "arm": arm, "step": step,
                           "subjects": [f"S{step}{arm}{i}" for i in range(1, 5)],
                           "body": f"Body for {cid} " + ("x" * 40)})
    news = []
    for issue in range(1, 13):
        for arm in ("A", "B"):
            news.append({"id": f"M{issue:02d}{arm}", "arm": arm, "step": 0,
                         "subjects": [f"N{issue}{arm}"],
                         "body": f"Newsletter {issue}{arm} " + ("y" * 40)})
    alts = [
        {"id": "C1A_EVERGREEN", "arm": "A", "step": 1, "subjects": ["Evergreen"], "body": "Evergreen body " + ("z" * 40)},
        {"id": "C3A_PRICE", "arm": "A", "step": 3, "subjects": ["Price alt A"], "body": "Price alt A " + ("z" * 40)},
        {"id": "C3B_PRICE", "arm": "B", "step": 3, "subjects": ["Price alt B"], "body": "Price alt B " + ("z" * 40)},
    ]
    return {
        "program_key": c27.PROGRAM_KEY,
        "intro_days": [0, 5, 12, 21],
        "first_newsletter_days_after_fourth_acceptance": 14,
        "issue_count": 12,
        "introductions": intros,
        "newsletters": news,
        "alternates_and_reply": alts,
    }


def _import(conn):
    m = _manifest()
    res = c27.import_manifest(conn, workspace_id=2, manifest=m, manifest_text=json.dumps(m), actor="test", now_iso="2026-12-27T00:00:00Z")
    assert res["ok"], res
    return res


def _enqueue(conn, row):
    ts = datetime.now(UTC).isoformat()
    conn.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,logical_id,cyber2027_series_id)
           VALUES(?,?,?,?,'pending',?,?,?,?,?)""",
        (row["dot_number"], row["recipient"], row["subject"], row["body"], ts, ts, ts, row["logical_id"], row["series_id"]),
    )
    conn.commit()
    return True


def _lookup(lead):
    return lambda conn, dot: lead


def _enroll(conn, lead=None):
    lead = lead or _lead()
    _import(conn)
    res = c27.enroll_business(conn, 2, lead, "SES explicit request documented", "test",
                              "2026-12-27T00:00:00Z", on_date=date(2026, 12, 27))
    assert res["ok"], res
    return res["business_id"], lead


def _series(conn, bid):
    return conn.execute("SELECT * FROM cyber2027_series WHERE business_id=?", (bid,)).fetchone()


def _biz(conn, bid):
    return conn.execute("SELECT * FROM cyber2027_business WHERE id=?", (bid,)).fetchone()


def _run(conn, bid, when, lead=None):
    srow = conn.execute("SELECT * FROM cyber2027_series WHERE business_id=?", (bid,)).fetchone()
    brow = conn.execute("SELECT * FROM cyber2027_business WHERE id=?", (bid,)).fetchone()
    use_lead = lead or _lead(dot_number=brow["dot_number"], email_address=brow["email"], legal_name=brow["legal_name"],
                             phy_street="1 Main St", phy_city="Dallas", phy_state="TX")
    return c27.reconcile_series(conn, srow, brow, when, enqueue_fn=_enqueue,
                                eligibility_lookup=_lookup(use_lead), opt_out_check=c27api.opt_out_check)


def test_blocklist_after_enrollment_stops_at_next_reconcile(conn, monkeypatch):
    bid, lead = _enroll(conn)
    # enrolled, no suppression yet -> reconcile can act (enqueues step 1)
    # opt_out_check imports is_blocked from app.ses inside function; provide stub
    import types, sys
    if 'app.ses' not in sys.modules:
        sys.modules['app.ses'] = types.ModuleType('app.ses')
    monkeypatch.setattr(sys.modules['app.ses'], "is_blocked", lambda conn, email: False, raising=False)
    _run(conn, bid, datetime(2027, 1, 5, 15, tzinfo=UTC))
    assert conn.execute("SELECT count(*) c FROM send_queue WHERE cyber2027_series_id IS NOT NULL").fetchone()["c"] == 1

    # email lands on blocklist AFTER enrollment
    import types, sys
    if 'app.ses' not in sys.modules:
        sys.modules['app.ses'] = types.ModuleType('app.ses')
    monkeypatch.setattr(sys.modules['app.ses'], "is_blocked", lambda conn, email: email.lower() == (lead["email_address"].lower()), raising=False)

    out = _run(conn, bid, datetime(2027, 1, 6, 15, tzinfo=UTC))
    s = _series(conn, bid)
    b = _biz(conn, bid)
    assert s["phase"] == "stopped"
    assert "opt-out" in (s["stopped_reason"] or "").lower() or "suppression" in (s["stopped_reason"] or "").lower()
    assert b["status"] == "stopped"
    assert any("stopped" in str(a).lower() for a in out["actions"])


def test_do_not_contact_lead_stops_series(conn, monkeypatch):
    bid, lead = _enroll(conn)
    # opt_out_check imports is_blocked from app.ses inside function; provide stub
    import types, sys
    if 'app.ses' not in sys.modules:
        sys.modules['app.ses'] = types.ModuleType('app.ses')
    monkeypatch.setattr(sys.modules['app.ses'], "is_blocked", lambda conn, email: False, raising=False)
    conn.execute("INSERT OR REPLACE INTO outreach_leads(dot_number,email,status,updated_at) VALUES(?,?,?,?)",
                 (lead["dot_number"], lead["email_address"], "do_not_contact", "2027-01-06T00:00:00Z"))
    conn.commit()

    out = _run(conn, bid, datetime(2027, 1, 6, 15, tzinfo=UTC))
    s = _series(conn, bid)
    b = _biz(conn, bid)
    assert s["phase"] == "stopped"
    assert b["status"] == "stopped"
    # no queue rows should be created for a stopped-by-opt-out series
    assert conn.execute("SELECT count(*) c FROM send_queue").fetchone()["c"] == 0
    assert any("stopped" in str(a).lower() for a in out["actions"])


def test_positive_human_reply_stops_automation(conn, monkeypatch):
    bid, lead = _enroll(conn)
    # opt_out_check imports is_blocked from app.ses inside function; provide stub
    import types, sys
    if 'app.ses' not in sys.modules:
        sys.modules['app.ses'] = types.ModuleType('app.ses')
    monkeypatch.setattr(sys.modules['app.ses'], "is_blocked", lambda conn, email: False, raising=False)
    conn.execute("INSERT INTO replies(dot_number,classification,body,created_at) VALUES(?,?,?,?)",
                 (lead["dot_number"], "positive-interested", "Yes, tell me more", "2027-01-06T10:00:00Z"))
    conn.commit()

    out = _run(conn, bid, datetime(2027, 1, 6, 15, tzinfo=UTC))
    s = _series(conn, bid)
    b = _biz(conn, bid)
    assert s["phase"] == "stopped"
    assert b["status"] == "stopped"
    assert conn.execute("SELECT count(*) c FROM send_queue").fetchone()["c"] == 0
    assert any("stopped" in str(a).lower() for a in out["actions"])


def test_active_opportunity_stops_terminal_does_not(conn, monkeypatch):
    bid, lead = _enroll(conn)
    # opt_out_check imports is_blocked from app.ses inside function; provide stub
    import types, sys
    if 'app.ses' not in sys.modules:
        sys.modules['app.ses'] = types.ModuleType('app.ses')
    monkeypatch.setattr(sys.modules['app.ses'], "is_blocked", lambda conn, email: False, raising=False)

    # terminal opportunity should NOT stop
    conn.execute("INSERT INTO opportunities(dot_number,stage,created_at) VALUES(?,?,?)",
                 (lead["dot_number"], "won", "2027-01-06T00:00:00Z"))
    conn.commit()
    _run(conn, bid, datetime(2027, 1, 5, 15, tzinfo=UTC))
    s1 = _series(conn, bid)
    assert s1["phase"] != "stopped"
    # step 1 should have been enqueued (eligible + no active opt-out)
    assert conn.execute("SELECT count(*) c FROM send_queue").fetchone()["c"] == 1

    # now add an active (non-terminal) opportunity -> next reconcile stops
    # workspace_id=2: the cyber business's own workspace (import_manifest workspace_id=2) —
    # deals in the SAME workspace stop the series; deals in other workspaces must not (audit).
    conn.execute("INSERT INTO opportunities(dot_number,stage,created_at,workspace_id) VALUES(?,?,?,2)",
                 (lead["dot_number"], "negotiating", "2027-01-07T00:00:00Z"))
    conn.commit()
    out2 = _run(conn, bid, datetime(2027, 1, 7, 15, tzinfo=UTC))
    s2 = _series(conn, bid)
    b2 = _biz(conn, bid)
    assert s2["phase"] == "stopped"
    assert b2["status"] == "stopped"
    assert any("stopped" in str(a).lower() for a in out2["actions"])


def test_stop_is_permanent_even_if_opt_out_disappears(conn, monkeypatch):
    bid, lead = _enroll(conn)
    # opt_out_check imports is_blocked from app.ses inside function; provide stub
    import types, sys
    if 'app.ses' not in sys.modules:
        sys.modules['app.ses'] = types.ModuleType('app.ses')
    monkeypatch.setattr(sys.modules['app.ses'], "is_blocked", lambda conn, email: False, raising=False)

    # cause stop via do_not_contact
    conn.execute("INSERT OR REPLACE INTO outreach_leads(dot_number,email,status,updated_at) VALUES(?,?,?,?)",
                 (lead["dot_number"], lead["email_address"], "do_not_contact", "2027-01-06T00:00:00Z"))
    conn.commit()
    _run(conn, bid, datetime(2027, 1, 6, 15, tzinfo=UTC))
    assert _series(conn, bid)["phase"] == "stopped"
    assert _biz(conn, bid)["status"] == "stopped"
    queued_before = conn.execute("SELECT count(*) c FROM send_queue").fetchone()["c"]

    # remove opt-out evidence (simulate disappearance) - must NOT restart
    conn.execute("DELETE FROM outreach_leads WHERE dot_number=?", (lead["dot_number"],))
    conn.execute("DELETE FROM replies WHERE dot_number=?", (lead["dot_number"],))
    conn.execute("DELETE FROM opportunities WHERE dot_number=?", (lead["dot_number"],))
    conn.commit()
    # also ensure blocklist check would not block
    # opt_out_check imports is_blocked from app.ses inside function; provide stub
    import types, sys
    if 'app.ses' not in sys.modules:
        sys.modules['app.ses'] = types.ModuleType('app.ses')
    monkeypatch.setattr(sys.modules['app.ses'], "is_blocked", lambda conn, email: False, raising=False)

    out = _run(conn, bid, datetime(2027, 2, 1, 15, tzinfo=UTC))
    s = _series(conn, bid)
    b = _biz(conn, bid)
    assert s["phase"] == "stopped"
    assert b["status"] == "stopped"
    assert conn.execute("SELECT count(*) c FROM send_queue").fetchone()["c"] == queued_before
    assert any("stopped" in str(a).lower() for a in out["actions"])
