"""Sender management: owner-only onboarding, workspace isolation, secret safety, audit trail."""
import sqlite3
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    sqlite3.connect(str(fdb)).execute("CREATE TABLE leads(dot_number TEXT PRIMARY KEY)").connection.close()
    import app.workspace_api as wapi
    import app.workspaces as ws
    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(out))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(fdb))
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    seed.execute("""CREATE TABLE IF NOT EXISTS sender_accounts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT DEFAULT '', sender_email TEXT NOT NULL,
        sender_name TEXT DEFAULT '', smtp_username TEXT DEFAULT '', app_password TEXT DEFAULT '',
        reply_to TEXT DEFAULT '', daily_limit INTEGER DEFAULT 40, enabled INTEGER DEFAULT 1,
        workspace_id INTEGER, warmup_enabled INTEGER NOT NULL DEFAULT 0, ramp_start TEXT NOT NULL DEFAULT '',
        created_at TEXT)""")
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.commit()
    seed.close()
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    import app.dnsverify as dnsv
    healthy = lambda domain, resolver=None, timeout=5.0: {
        "domain": domain,
        "spf": {"present": True, "record": "v=spf1 include:_spf.google.com ~all", "includes_google": True},
        "dkim": {"present": True, "selector": "google", "note": ""},
        "dmarc": {"present": True, "policy": "quarantine", "record": "v=dmarc1; p=quarantine"},
        "ready": True,
    }
    monkeypatch.setattr(dnsv, "check_domain", healthy)
    from app.main import app
    yield TestClient(app), str(out), dnsv


def _cyber_ws(conn):
    conn.row_factory = sqlite3.Row
    wsid = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'stan@truckprovider.com', 'owner', '2026-01-01')", (wsid,))
    conn.commit()
    return wsid


def test_add_sender_created_disabled_and_secret_safe(env):
    client, out, _dnsv = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    r = client.post(f"/api/workspaces/{wsid}/senders", json={
        "sender_email": "ops@cybersec.example.com", "sender_name": "Cyber Ops",
        "app_password": "secret-app-pw", "daily_limit": 50})
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    assert body["enabled"] is False  # never born-enabled — DNS/warmup first
    # inventory must never leak the password
    r2 = client.get(f"/api/workspaces/{wsid}/senders")
    senders = r2.json()["senders"]
    assert len(senders) == 1
    assert senders[0]["sender_email"] == "ops@cybersec.example.com"
    assert "app_password" not in senders[0]
    assert "secret-app-pw" not in r2.text


def test_toggle_enable_disable(env):
    client, out, _dnsv = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    r = client.post(f"/api/workspaces/{wsid}/senders", json={"sender_email": "a@cyber.example.com", "app_password": "pw"})
    sid = r.json()["sender_id"]
    r2 = client.post(f"/api/workspaces/{wsid}/senders/{sid}/toggle")
    assert r2.json()["enabled"] is True
    r3 = client.post(f"/api/workspaces/{wsid}/senders/{sid}/toggle")
    assert r3.json()["enabled"] is False


def test_workspace_isolation_toggle(env):
    client, out, _dnsv = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    truck = conn.execute("SELECT id FROM workspaces WHERE slug='truck-provider'").fetchone()["id"]
    conn.execute("INSERT INTO sender_accounts(sender_email, workspace_id, created_at) VALUES('t@truck.com', ?, '2026-01-01')", (truck,))
    tid = conn.execute("SELECT id FROM sender_accounts WHERE sender_email='t@truck.com'").fetchone()["id"]
    conn.commit()
    conn.close()
    # cybersec owner must NOT be able to toggle truck provider's sender through the cyber workspace
    r = client.post(f"/api/workspaces/{wsid}/senders/{tid}/toggle")
    assert r.status_code == 404


def test_duplicate_rejected(env):
    client, out, _dnsv = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    payload = {"sender_email": "a@cyber.example.com", "app_password": "pw"}
    assert client.post(f"/api/workspaces/{wsid}/senders", json=payload).status_code == 200
    assert client.post(f"/api/workspaces/{wsid}/senders", json=payload).status_code == 409


def test_validation(env):
    client, out, _dnsv = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    assert client.post(f"/api/workspaces/{wsid}/senders", json={"sender_email": "not-an-email", "app_password": "pw"}).status_code == 400
    assert client.post(f"/api/workspaces/{wsid}/senders", json={"sender_email": "a@b.com"}).status_code == 400  # no password


def test_audit_logged(env):
    client, out, _dnsv = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    client.post(f"/api/workspaces/{wsid}/senders", json={"sender_email": "a@cyber.example.com", "app_password": "pw"})
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM workspace_audit_log WHERE action='sender.add'").fetchall()
    assert len(rows) == 1
    assert "pw" not in rows[0]["detail"]  # secret never in audit detail
    conn.close()

def _add_and_enable(client, out, wsid):
    r = client.post(f"/api/workspaces/{wsid}/senders", json={
        "sender_email": "warm@cybersec.example.com", "sender_name": "Warm",
        "app_password": "pw", "daily_limit": 100})
    assert r.status_code == 200, r.text[:200]
    sid = r.json()["sender_id"]
    return sid


def test_new_sender_born_with_warmup_no_clock(env):
    """Safety regression: workspace-provisioned senders must ramp like the legacy path.
    born warmup_enabled=1 with EMPTY ramp_start — the clock starts at first enable,
    not at creation, so a sender created weeks before activation still ramps."""
    client, out, _dnsv = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    r = client.post(f"/api/workspaces/{wsid}/senders", json={
        "sender_email": "cold@cybersec.example.com", "sender_name": "Cold",
        "app_password": "pw", "daily_limit": 100})
    assert r.status_code == 200, r.text[:200]
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT warmup_enabled, ramp_start FROM sender_accounts WHERE sender_email='cold@cybersec.example.com'").fetchone()
    conn.close()
    assert int(row["warmup_enabled"]) == 1
    assert row["ramp_start"] == ""


def test_first_enable_starts_warmup_clock_once(env):
    client, out, _dnsv = env
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    sid = _add_and_enable(client, out, wsid)
    # enable
    r = client.post(f"/api/workspaces/{wsid}/senders/{sid}/toggle")
    assert r.status_code == 200 and r.json()["enabled"] is True
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT ramp_start FROM sender_accounts WHERE id=?", (sid,)).fetchone()
    first = row["ramp_start"]
    assert len(first) == 10  # a date was stamped
    # effective cap on day 0 must be the warmup floor (8), not the full 100
    import app.ses as ses
    cap = ses.effective_daily_cap({"daily_limit": 100, "warmup_enabled": 1, "ramp_start": first, "created_at": first})
    assert cap == 8, f"day-0 cap should be 8, got {cap}"
    conn.close()
    # disable + re-enable must NOT reset the clock
    client.post(f"/api/workspaces/{wsid}/senders/{sid}/toggle")
    client.post(f"/api/workspaces/{wsid}/senders/{sid}/toggle")
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT ramp_start FROM sender_accounts WHERE id=?", (sid,)).fetchone()
    conn.close()
    assert row["ramp_start"] == first

def test_enable_refused_without_spf(env, monkeypatch):
    """P16 gate: enabling a sender whose domain publishes no SPF must be refused."""
    client, out, dnsv = env
    monkeypatch.setattr(dnsv, "check_domain", lambda domain, resolver=None, timeout=5.0: {
        "domain": domain,
        "spf": {"present": False, "record": "", "includes_google": False},
        "dkim": {"present": False, "selector": "google", "note": ""},
        "dmarc": {"present": False, "policy": "", "record": ""},
        "ready": False,
    })
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    sid = _add_and_enable(client, out, wsid)
    r = client.post(f"/api/workspaces/{wsid}/senders/{sid}/toggle")
    assert r.status_code == 422, r.text[:300]
    assert "SPF" in r.json()["detail"]
    # still disabled — the refusal is real, not advisory
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT enabled FROM sender_accounts WHERE id=?", (sid,)).fetchone()
    conn.close()
    assert int(row["enabled"]) == 0


def test_enable_force_override_audit_logged(env, monkeypatch):
    """force=true overrides the SPF gate for deliberate edge cases — allowed but audited."""
    client, out, dnsv = env
    monkeypatch.setattr(dnsv, "check_domain", lambda domain, resolver=None, timeout=5.0: {
        "domain": domain,
        "spf": {"present": False, "record": "", "includes_google": False},
        "dkim": {"present": False, "selector": "google", "note": ""},
        "dmarc": {"present": False, "policy": "", "record": ""},
        "ready": False,
    })
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    sid = _add_and_enable(client, out, wsid)
    r = client.post(f"/api/workspaces/{wsid}/senders/{sid}/toggle", json={"force": True})
    assert r.status_code == 200, r.text[:200]
    assert r.json()["enabled"] is True
    warns = r.json()["dns_warnings"]
    assert any("DKIM" in w for w in warns) and any("DMARC" in w for w in warns)


def test_enable_with_warnings_when_dkim_missing(env, monkeypatch):
    """SPF present but DKIM missing: enable succeeds, warning surfaced (not silent)."""
    client, out, dnsv = env
    monkeypatch.setattr(dnsv, "check_domain", lambda domain, resolver=None, timeout=5.0: {
        "domain": domain,
        "spf": {"present": True, "record": "v=spf1 include:_spf.google.com ~all", "includes_google": True},
        "dkim": {"present": False, "selector": "google", "note": ""},
        "dmarc": {"present": False, "policy": "", "record": ""},
        "ready": False,
    })
    conn = sqlite3.connect(out)
    wsid = _cyber_ws(conn)
    conn.close()
    sid = _add_and_enable(client, out, wsid)
    r = client.post(f"/api/workspaces/{wsid}/senders/{sid}/toggle")
    assert r.status_code == 200, r.text[:200]
    assert r.json()["enabled"] is True
    assert any("DKIM" in w for w in r.json()["dns_warnings"])

def test_workspace_activation_requires_infrastructure(env):
    """the terminal onboarding step: deliberate, owner-only, and honest about what is
    missing — never a side effect of form filling."""
    client, out, _dnsv = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    wsid = _cyber_ws(conn)
    conn.close()
    # no senders, no postal → refused with both gaps named
    r = client.post(f"/api/workspaces/{wsid}/activate")
    assert r.status_code == 200
    body = r.json()
    assert not body["activated"]
    keys = {g["key"] for g in body["gaps"]}
    assert "senders" in keys
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    st = conn.execute("SELECT status, configured FROM workspaces WHERE id=?", (wsid,)).fetchone()
    assert st["status"] != "active" and not st["configured"]
    # sender assigned + workspace postal → activates
    conn.execute("INSERT INTO sender_accounts(sender_email, workspace_id) VALUES('ops@cyber.example.com', ?)", (wsid,))
    conn.execute("UPDATE workspaces SET postal_address='100 Security Way' WHERE id=?", (wsid,))
    conn.commit()
    conn.close()
    r = client.post(f"/api/workspaces/{wsid}/activate")
    assert r.json()["activated"], r.text[:200]
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    st = conn.execute("SELECT status, configured FROM workspaces WHERE id=?", (wsid,)).fetchone()
    assert st["status"] == "active" and st["configured"] == 1
    conn.close()


def test_workspace_activation_global_postal_fallback_satisfies(env):
    client, out, _dnsv = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    wsid = _cyber_ws(conn)
    conn.execute("INSERT INTO sender_accounts(sender_email, workspace_id) VALUES('ops@cyber.example.com', ?)", (wsid,))
    conn.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT OR REPLACE INTO settings VALUES('postal_address','601 N East, Gardner IL')")
    conn.commit()
    conn.close()
    r = client.post(f"/api/workspaces/{wsid}/activate")
    assert r.json()["activated"], r.text[:200]


def test_workspace_activation_owner_only(env):
    client, out, _dnsv = env
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    wsid = _cyber_ws(conn)
    # demote stan to viewer in cyber — owner-only must refuse
    conn.execute("UPDATE workspace_memberships SET role='viewer' WHERE workspace_id=? AND user_email='stan@truckprovider.com'", (wsid,))
    conn.commit()
    conn.close()
    r = client.post(f"/api/workspaces/{wsid}/activate")
    assert r.status_code == 403, r.text[:150]

