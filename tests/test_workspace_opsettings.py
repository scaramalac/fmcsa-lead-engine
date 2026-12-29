"""Per-workspace operational settings proofs.

Pins: resolution order (workspace row wins even when empty, absent row falls back to
global), allowlist enforcement, admin-only writes, workspace isolation, and — the money
test — dispatch behavior actually differing per workspace when an override exists,
with zero behavior change when none does.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

import app.ses as ses


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    with TestClient(app):
        pass
    import app.workspaces as ws
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')")
    seed.commit()
    seed.close()
    return TestClient(app), str(out)


def _conn(dbp):
    conn = sqlite3.connect(dbp)
    conn.row_factory = sqlite3.Row
    return conn


def test_overlay_resolution_order(env):
    client, dbp = env
    conn = _conn(dbp)
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('send_window_start','08:00','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO workspace_settings(workspace_id,key,value,updated_at) VALUES(2,'send_window_start','06:30','2026-01-01')")
    conn.commit()
    # workspace 2 sees its override; workspace 1 and the global layer are untouched
    assert ses.ses_settings_ws(conn, 2)["send_window_start"] == "06:30"
    assert ses.ses_settings_ws(conn, 1)["send_window_start"] == "08:00"
    assert ses.ses_settings(conn)["send_window_start"] == "08:00"
    conn.close()


def test_empty_override_is_deliberate_not_fallback(env):
    """An empty workspace row IS the override — empty window end disables the window
    for that workspace only. This is documented behavior, not a bug."""
    client, dbp = env
    conn = _conn(dbp)
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('send_window_end','18:00','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO workspace_settings(workspace_id,key,value,updated_at) VALUES(2,'send_window_end','','2026-01-01')")
    conn.commit()
    assert ses.ses_settings_ws(conn, 2)["send_window_end"] == ""
    assert ses.ses_settings_ws(conn, 1)["send_window_end"] == "18:00"
    conn.close()


def test_non_allowlisted_keys_never_overlay(env):
    client, dbp = env
    conn = _conn(dbp)
    # a row written directly for a non-allowlisted key must be ignored by the reader —
    # identity/compliance settings never pass through this overlay
    conn.execute("INSERT OR REPLACE INTO workspace_settings(workspace_id,key,value,updated_at) VALUES(2,'postal_address','evil','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO workspace_settings(workspace_id,key,value,updated_at) VALUES(2,'sending_paused','1','2026-01-01')")
    conn.commit()
    eff = ses.ses_settings_ws(conn, 2)
    assert eff.get("postal_address") != "evil"
    assert eff.get("sending_paused") != "1"
    conn.close()


def test_write_endpoint_requires_admin(env, monkeypatch):
    client, dbp = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "intruder@example.com")
    r = client.post("/api/ses/workspace-settings/2", json={"send_window_start": "06:00"})
    assert r.status_code in (401, 403)


def test_write_endpoint_rejects_non_allowlisted(env):
    client, dbp = env
    r = client.post("/api/ses/workspace-settings/2", json={"postal_address": "evil"})
    assert r.status_code == 400
    r2 = client.post("/api/ses/workspace-settings/2", json={"sending_paused": "1"})
    assert r2.status_code == 400


def test_write_endpoint_roundtrip_and_isolation(env):
    client, dbp = env
    r = client.post("/api/ses/workspace-settings/2", json={"send_window_start": "06:00", "send_window_end": "10:00"})
    assert r.status_code == 200, r.text
    assert r.json()["effective"]["send_window_start"] == "06:00"
    # workspace 1 unaffected
    conn = _conn(dbp)
    assert ses.ses_settings_ws(conn, 1)["send_window_start"] != "06:00"
    # read endpoint reports the override explicitly
    r2 = client.get("/api/ses/workspace-settings/2")
    assert r2.status_code == 200
    body = r2.json()
    assert body["overrides"]["send_window_start"] == "06:00"
    assert body["effective"]["send_window_start"] == "06:00"
    conn.close()


def test_write_endpoint_clear_restores_global(env):
    client, dbp = env
    client.post("/api/ses/workspace-settings/2", json={"send_window_start": "06:00"})
    r = client.post("/api/ses/workspace-settings/2", json={"send_window_start": None})
    assert r.status_code == 200
    conn = _conn(dbp)
    assert ses.workspace_settings_map(conn, 2).get("send_window_start") is None
    conn.close()


def test_workspace_window_actually_gates_when_global_open(env):
    """The money test: recipient_window evaluated with workspace-2 overlaid settings is
    CLOSED at a hour where the global window is OPEN — same clock, same recipient. This is
    the mechanism the per-row gate in process_send_queue consumes: a queue row pinned to a
    workspace-2 sender defers while workspace-1 rows flow."""
    client, dbp = env
    conn = _conn(dbp)
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('send_window_start','00:00','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('send_window_end','23:59','2026-01-01')")
    # deliberately IMPOSSIBLE window (inverted: start after end — never open at any wall-clock
    # time) so this test is deterministic at whatever hour it runs: ws2 must always be closed
    conn.execute("INSERT OR REPLACE INTO workspace_settings(workspace_id,key,value,updated_at) VALUES(2,'send_window_start','23:58','2026-01-01')")
    conn.execute("INSERT OR REPLACE INTO workspace_settings(workspace_id,key,value,updated_at) VALUES(2,'send_window_end','23:57','2026-01-01')")
    conn.commit()
    g = ses.ses_settings(conn)
    w2 = ses.ses_settings_ws(conn, 2)
    conn.close()
    # same clock, same unknown-state recipient fallback — global open, workspace-2 closed
    open_global, _ = ses.recipient_window(g, "")
    open_ws2, _ = ses.recipient_window(w2, "")
    assert open_global is True
    assert open_ws2 is False


def test_zero_behavior_change_without_overrides(env):
    """No override rows anywhere: workspace-parameterized evaluation resolves byte-identical
    settings to the global path — the migration is inert until the first override exists."""
    client, dbp = env
    conn = _conn(dbp)
    g = ses.ses_settings(conn)
    w1 = ses.ses_settings_ws(conn, 1)
    w2 = ses.ses_settings_ws(conn, 2)
    conn.close()
    assert g == w1 == w2
