"""QWEN round-21: deliverability math conservation proofs.

Pins ACTUAL implementation in app/ses.py (synthetic only, no network):
- complaint_rate_exceeded: trailing-7d window, denominator is total sent in window,
  numerator is complained_at IS NOT NULL; threshold triggers only when total>=100 and
  comp/total >= 0.003 (0.3%). Boundary: below threshold / exact threshold / above.
- Bounce/complaint rate math & reconciliation: ses_analytics per_identity/per_domain/per_template
  rates use bounced-or-complained counts over sent denominator (same sent rows). Per-domain
  bounce sums reconcile to aggregate (sum of bounced across identities in domain == domain bounced).
- Domain health status transitions (per_identity health score): exact boundaries from actual formula
  score=100; if total>=20: score -= min(60, br*20); if orate<2 score-=20 elif orate<5 score-=10;
  health = good if score>=80 else (watch if score>=55 else risk). Pin at/one-above/one-below key thresholds.
- domain_health API rate math: bounce_rate = round(100*bounced/sent,2) when sent else None;
  complaint_rate = round(100*compl/sent,3) when sent else None; remediation flags bounce >= 3% boundary.

No network; synthetic sqlite fixtures.
"""
import sqlite3
from datetime import datetime, timedelta

from app import ses


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ses._reg_clock(conn)
    return conn


def _seed_send_schema(conn):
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
        CREATE TABLE sender_accounts(
            id INTEGER PRIMARY KEY,
            sender_email TEXT,
            enabled INTEGER DEFAULT 1,
            provider TEXT,
            workspace_id INTEGER,
            daily_limit INTEGER DEFAULT 40,
            warmup_enabled INTEGER DEFAULT 0,
            ramp_start TEXT,
            created_at TEXT
        );
        CREATE TABLE send_queue(id INTEGER PRIMARY KEY, status TEXT, scheduled_at TEXT, sender_account_id INTEGER, recipient TEXT, error TEXT, updated_at TEXT);
        CREATE TABLE suppressed_recipients(email TEXT PRIMARY KEY, reason TEXT, created_at TEXT);
        CREATE TABLE replies(id INTEGER PRIMARY KEY, dot_number TEXT, classification TEXT, body TEXT, created_at TEXT, account_email TEXT);
        CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT);
        CREATE TABLE inbound_leads(id INTEGER PRIMARY KEY, status TEXT, created_at TEXT);
        CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE blacklist_checks(id INTEGER PRIMARY KEY, domain TEXT, list_name TEXT, listed INTEGER DEFAULT 0);
        CREATE TABLE signed_carriers(id INTEGER PRIMARY KEY, weekly_gross REAL DEFAULT 0);
        CREATE TABLE placement_probes(id INTEGER PRIMARY KEY);
        CREATE TABLE domain_auth_checks(id INTEGER PRIMARY KEY AUTOINCREMENT, domain TEXT, spf TEXT, dkim TEXT, dmarc TEXT, checked_at TEXT);
        CREATE TABLE unsubscribe_events(id INTEGER PRIMARY KEY AUTOINCREMENT, sender_account_id INTEGER, sender_domain TEXT, created_at TEXT);
        CREATE TABLE ses_events(id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT, payload TEXT, created_at TEXT);
        """
    )


def _ins(conn, *, sender_account_id=1, template_id=1, status="sent", created_at, bounced_at=None, complained_at=None, opened_at=None, bot_open=0, dot="D1", recipient="r@x.com"):
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,bounced_at,complained_at,bot_open,bot_click,step_order,body,body_hash)
           VALUES(?,?,?,?,?,?,?,?,1,?,?,?,0,1,'b','h')""",
        (dot, template_id, sender_account_id, recipient, "subj", status, created_at, opened_at, bounced_at, complained_at, bot_open),
    )


def test_complaint_rate_exceeded_exact_thresholds():
    conn = _db()
    _seed_send_schema(conn)
    now = datetime.utcnow()
    recent = (now - timedelta(days=1)).isoformat()
    old = (now - timedelta(days=10)).isoformat()  # outside trailing 7d window

    # 99 sent, 1 complaint (1%) but total < 100 => must NOT trigger
    for i in range(98):
        _ins(conn, dot=f"A{i}", created_at=recent)
    _ins(conn, dot="A98", created_at=recent, complained_at=recent)
    conn.commit()
    assert ses.complaint_rate_exceeded(conn) is False

    # add 1 more non-complaint => total 100, comp 1 => 1/100 = 0.01 >= 0.003 => triggers
    _ins(conn, dot="A99", created_at=recent)
    conn.commit()
    assert ses.complaint_rate_exceeded(conn) is True

    # boundary exact: rebuild to exactly 0.3% (3/1000)
    conn2 = _db()
    _seed_send_schema(conn2)
    for i in range(997):
        _ins(conn2, dot=f"B{i}", created_at=recent)
    for i in range(3):
        _ins(conn2, dot=f"C{i}", created_at=recent, complained_at=recent)
    conn2.commit()
    # 1000 total, 3 complaints => 0.003 exactly => triggers (>= 0.003)
    assert ses.complaint_rate_exceeded(conn2) is True

    # just below: 2/1000 = 0.002 < 0.003
    conn3 = _db()
    _seed_send_schema(conn3)
    for i in range(998):
        _ins(conn3, dot=f"D{i}", created_at=recent)
    for i in range(2):
        _ins(conn3, dot=f"E{i}", created_at=recent, complained_at=recent)
    conn3.commit()
    assert ses.complaint_rate_exceeded(conn3) is False

    # old complaints outside 7d window do not count
    conn4 = _db()
    _seed_send_schema(conn4)
    for i in range(200):
        _ins(conn4, dot=f"F{i}", created_at=recent)
    for i in range(10):
        _ins(conn4, dot=f"G{i}", created_at=old, complained_at=old)  # outside window (and also old sends)
    conn4.commit()
    # window has 200 sent, 0 complaints
    assert ses.complaint_rate_exceeded(conn4) is False


def _connect_ro(db):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    ses._reg_clock(conn)
    return conn


def test_bounce_rows_counted_include_soft_and_hard_marked(monkeypatch):
    """mark_bounce sets bounced_at for BOTH hard and soft bounces (actual code); soft is not suppressed/cancelled but IS counted in bounce numerator."""
    db = _db()
    _seed_send_schema(db)
    now = datetime.utcnow().isoformat()
    db.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ex.com',1,'ses',1)")
    # two sent messages + pending queue rows
    _ins(db, dot="H1", sender_account_id=1, created_at=now, recipient="hard@lead.com")
    _ins(db, dot="S1", sender_account_id=1, created_at=now, recipient="soft@lead.com")
    db.execute("INSERT INTO send_queue(status,scheduled_at,sender_account_id,recipient,error,updated_at) VALUES('pending',?,1,'hard@lead.com','',?)", (now, now))
    db.execute("INSERT INTO send_queue(status,scheduled_at,sender_account_id,recipient,error,updated_at) VALUES('pending',?,1,'soft@lead.com','',?)", (now, now))
    db.commit()
    suppressed = []
    monkeypatch.setattr(ses, "suppress_email", lambda conn, email, reason: suppressed.append((email, reason)) or 1)
    # hard bounce
    assert ses.mark_bounce(db, "hard@lead.com", "550 5.1.1 User unknown") is True
    # soft bounce (transient)
    assert ses.mark_bounce(db, "soft@lead.com", "452 4.2.2 mailbox full, try again later") is True
    rows = db.execute("SELECT recipient, bounced_at FROM sent_messages ORDER BY id").fetchall()
    assert rows[0]["bounced_at"] is not None  # hard counted
    assert rows[1]["bounced_at"] is not None  # soft still marked bounced_at (counted in numerator)
    # hard bounce suppresses + cancels pending queue
    assert ("hard@lead.com", "bounced") in suppressed
    q = db.execute("SELECT recipient,status,error FROM send_queue ORDER BY id").fetchall()
    assert q[0]["status"] == "cancelled"
    assert q[0]["error"] == "recipient bounced"
    # soft bounce: NOT suppressed, NOT cancelled
    assert not any(e == "soft@lead.com" for e, _ in suppressed)
    assert q[1]["status"] == "pending"


def test_bounce_complaint_rate_math_and_per_domain_reconcile(tmp_path, monkeypatch):
    """ses_analytics: per-identity rates use bounced/sent, complaint counted in totals; per-domain reconciles."""
    db = tmp_path / "outreach.db"
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", tmp_path / "fmcsa.db", raising=False)
    monkeypatch.setattr(ses, "_FMCSA_ATTACHED", False, raising=False)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    _seed_send_schema(conn)
    # two identities same domain, one different domain
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ex.com',1,'ses',1)")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(2,'b@ex.com',1,'ses',1)")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(3,'c@other.com',1,'ses',1)")
    conn.execute("INSERT INTO templates(id,name) VALUES(1,'T')")
    now = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    # a@ex.com: 10 sent, 2 bounced, 1 complained
    for i in range(8):
        _ins(conn, dot=f"A{i}", sender_account_id=1, created_at=now, recipient=f"a{i}@lead.com")
    for i in range(2):
        _ins(conn, dot=f"AB{i}", sender_account_id=1, created_at=now, bounced_at=now, recipient=f"ab{i}@lead.com")
    _ins(conn, dot="AC0", sender_account_id=1, created_at=now, complained_at=now, recipient="ac0@lead.com")
    # b@ex.com: 5 sent, 1 bounced
    for i in range(4):
        _ins(conn, dot=f"B{i}", sender_account_id=2, created_at=now, recipient=f"b{i}@lead.com")
    _ins(conn, dot="BB0", sender_account_id=2, created_at=now, bounced_at=now, recipient="bb0@lead.com")
    # c@other.com: 4 sent, 0 bounced
    for i in range(4):
        _ins(conn, dot=f"C{i}", sender_account_id=3, created_at=now, recipient=f"c{i}@lead.com")
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "connect", lambda: _connect_ro(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "legacy_workspace_view", lambda ws: True)
    res = ses.ses_analytics(period="all", workspace="")

    by_id = {r["sender_email"]: r for r in res["per_identity"]}
    assert int(by_id["a@ex.com"]["sent"]) == 11
    assert int(by_id["a@ex.com"]["bounced"]) == 2
    assert float(by_id["a@ex.com"]["bounce_rate"]) == round(100.0 * 2 / 11, 1)
    assert int(by_id["b@ex.com"]["sent"]) == 5
    assert int(by_id["b@ex.com"]["bounced"]) == 1
    assert float(by_id["b@ex.com"]["bounce_rate"]) == round(100.0 * 1 / 5, 1)

    # per-domain reconcile: ex.com aggregates both identities
    by_dom = {r["domain"]: r for r in res["per_domain"]}
    assert int(by_dom["ex.com"]["sent"]) == 16  # 11+5
    assert int(by_dom["ex.com"]["bounced"]) == 3  # 2+1
    assert float(by_dom["ex.com"]["bounce_rate"]) == round(100.0 * 3 / 16, 1)
    assert int(by_dom["other.com"]["sent"]) == 4
    assert int(by_dom["other.com"]["bounced"]) == 0
    assert float(by_dom["other.com"]["bounce_rate"]) == 0.0

    # totals reconcile to sum of per-identity sends/bounces/complained
    totals = res["totals"]
    assert int(totals["sent"]) == sum(int(r["sent"]) for r in res["per_identity"])
    assert int(totals["bounced"]) == sum(int(r["bounced"]) for r in res["per_identity"])
    assert int(totals["complained"]) == 1


def test_identity_health_score_exact_boundaries(tmp_path, monkeypatch):
    """Pin actual health-score transition formula (per_identity in ses_analytics)."""
    db = tmp_path / "outreach.db"
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", tmp_path / "fmcsa.db", raising=False)
    monkeypatch.setattr(ses, "_FMCSA_ATTACHED", False, raising=False)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    _seed_send_schema(conn)
    conn.execute("INSERT INTO templates(id,name) VALUES(1,'T')")
    now = datetime.utcnow().isoformat(timespec="seconds") + "Z"

    # helper to add account + N sends with given bounce/open counts
    def add_account(acct_id, email, total, bounced, human_opens):
        conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(?,?,?,?,1)", (acct_id, email, 1, 'ses'))
        for i in range(total):
            b = now if i < bounced else None
            o = now if i < human_opens else None
            _ins(conn, dot=f"D{acct_id}_{i}", sender_account_id=acct_id, created_at=now, bounced_at=b, opened_at=o, bot_open=0, recipient=f"d{acct_id}_{i}@lead.com")

    # 1) total < 20: no penalty applied (score stays 100) even with bad rates
    add_account(1, "small@ex.com", 10, 5, 0)  # 50% bounce, 0% open but <20 sends
    # 2) boundary: total>=20, bounce 0%, open >=5% => score 100 good
    add_account(2, "good@ex.com", 20, 0, 2)   # 10% open, 0% bounce
    # 3) boundary 80 good: 1% open, 0 bounce, >=20 => -20 => 80 => good
    add_account(3, "edge80@ex.com", 100, 0, 1)
    # 4) risk: 2% bounce + 1% open => -40 -20 = -60 => 40
    add_account(4, "risk@ex.com", 100, 2, 1)
    # 5) watch: 1% bounce + 1% open => -20 -20 = -40 => 60
    add_account(5, "watch@ex.com", 100, 1, 1)
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "connect", lambda: _connect_ro(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "legacy_workspace_view", lambda ws: True)
    res = ses.ses_analytics(period="all", workspace="")
    by = {r["sender_email"]: r for r in res["per_identity"]}

    # <20 sends: no scoring penalty applied
    assert int(by["small@ex.com"]["sent"]) == 10
    assert int(by["small@ex.com"]["health_score"]) == 100
    assert by["small@ex.com"]["health"] == "good"

    # >=20, clean
    assert int(by["good@ex.com"]["health_score"]) == 100
    assert by["good@ex.com"]["health"] == "good"

    # 1% open, 0 bounce, >=20 => -20 => 80 => good (boundary)
    assert int(by["edge80@ex.com"]["health_score"]) == 80
    assert by["edge80@ex.com"]["health"] == "good"

    # 2% bounce + 1% open => -40 -20 = -60 => 40 => risk
    assert int(by["risk@ex.com"]["health_score"]) == 40
    assert by["risk@ex.com"]["health"] == "risk"

    # 1% bounce + 1% open => -20 -20 = -40 => 60 => watch
    assert int(by["watch@ex.com"]["health_score"]) == 60
    assert by["watch@ex.com"]["health"] == "watch"


def test_domain_health_rates_and_bounce_remediation_boundary(tmp_path, monkeypatch):
    """domain_health: bounce_rate = round(100*bounced/sent,2) else None; complaint_rate 3dp; remediation at >=3%."""
    db = tmp_path / "outreach.db"
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", tmp_path / "fmcsa.db", raising=False)
    monkeypatch.setattr(ses, "_FMCSA_ATTACHED", False, raising=False)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    _seed_send_schema(conn)
    # two domains
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ok.com',1,'ses',1)")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(2,'b@bad.com',1,'ses',1)")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(3,'c@edge.com',1,'ses',1)")
    now = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    # ok.com: 100 sent, 2 bounced (2.0%), 1 complaint (1.0%) => no bounce remediation
    for i in range(97):
        _ins(conn, dot=f"OK{i}", sender_account_id=1, created_at=now)
    for i in range(2):
        _ins(conn, dot=f"OKB{i}", sender_account_id=1, created_at=now, bounced_at=now)
    _ins(conn, dot="OKC0", sender_account_id=1, created_at=now, complained_at=now)
    # bad.com: 100 sent, 4 bounced (4.0%) => remediation
    for i in range(96):
        _ins(conn, dot=f"BAD{i}", sender_account_id=2, created_at=now)
    for i in range(4):
        _ins(conn, dot=f"BADB{i}", sender_account_id=2, created_at=now, bounced_at=now)
    # edge.com: 100 sent, 3 bounced (3.0%) => boundary (>=3 triggers remediation per actual code `br >= 3`)
    for i in range(97):
        _ins(conn, dot=f"ED{i}", sender_account_id=3, created_at=now)
    for i in range(3):
        _ins(conn, dot=f"EDB{i}", sender_account_id=3, created_at=now, bounced_at=now)
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "connect", lambda: _connect_ro(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    res = ses.domain_health(workspace="")
    by = {d["domain"]: d for d in res["domains"]}

    ok = by["ok.com"]
    assert ok["sent_30d"] == 100
    assert ok["hard_bounces"] == 2
    assert ok["complaints"] == 1
    assert ok["bounce_rate"] == 2.0
    assert ok["complaint_rate"] == 1.0
    assert not any("bounce rate" in r and "above 3%" in r for r in ok["remediation"])

    bad = by["bad.com"]
    assert bad["sent_30d"] == 100
    assert bad["hard_bounces"] == 4
    assert bad["bounce_rate"] == 4.0
    assert any("bounce rate 4.0% above 3%" in r for r in bad["remediation"])

    edge = by["edge.com"]
    assert edge["sent_30d"] == 100
    assert edge["hard_bounces"] == 3
    assert edge["bounce_rate"] == 3.0
    # exact boundary: >= 3 triggers
    assert any("bounce rate 3.0% above 3%" in r for r in edge["remediation"])


def test_domain_health_zero_denominator_returns_none(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", tmp_path / "fmcsa.db", raising=False)
    monkeypatch.setattr(ses, "_FMCSA_ATTACHED", False, raising=False)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    _seed_send_schema(conn)
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@empty.com',1,'ses',1)")
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "connect", lambda: _connect_ro(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    res = ses.domain_health(workspace="")
    by = {d["domain"]: d for d in res["domains"]}
    d = by["empty.com"]
    assert d["sent_30d"] == 0
    assert d["bounce_rate"] is None
    assert d["complaint_rate"] is None
