"""PDF report analytics (spec section 8): aggregate counters, endpoint auth, conversion math."""
import os
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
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
    seed.execute(
        "INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')"
    )
    seed.execute(
        "INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')"
    )
    seed.commit()
    seed.close()
    return TestClient(app), str(tmp_path / "score.db")


def test_record_metric_amounts(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    from app.fleetscore.pdfreport.snapshots import record_metric
    record_metric("assessments_completed")
    record_metric("assessments_completed")
    record_metric("report_gen_ms_total", 250)
    record_metric("report_gen_ms_total", 150)
    conn = sqlite3.connect(str(tmp_path / "score.db"))
    rows = dict(conn.execute("SELECT metric, count FROM report_metrics").fetchall())
    conn.close()
    assert rows["assessments_completed"] == 2
    assert rows["report_gen_ms_total"] == 400


def test_metrics_endpoint_auth(env, monkeypatch):
    client, _ = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: None)
    assert client.get("/api/cyber2027/pdf-report-metrics").status_code == 401


def test_metrics_endpoint_shape_and_math(env):
    client, dbpath = env
    from app.fleetscore.pdfreport.snapshots import record_metric as _record
    # seed through the real writer — record_metric(amount) is the production path
    for metric, n in (("assessments_completed", 4), ("reports_generated", 2),
                      ("report_gen_ms_total", 300), ("cta_clicks", 1)):
        _record(metric, n)
    r = client.get("/api/cyber2027/pdf-report-metrics")
    assert r.status_code == 200
    d = r.json()
    assert d["totals"]["assessments_completed"] == 4
    assert d["avg_generation_ms"] == 150
    assert d["cta_conversion"] == 0.25
    # privacy: no domains/tokens anywhere in the payload
    import json as j
    assert "domain" not in j.dumps(d) and "token" not in j.dumps(d)


def test_metrics_empty_is_honest(env):
    client, _ = env
    r = client.get("/api/cyber2027/pdf-report-metrics")
    assert r.status_code == 200
    d = r.json()
    assert d["totals"] == {}
    assert d["avg_generation_ms"] is None
    assert d["cta_conversion"] is None


def test_book_cta_attribution_counts(env, tmp_path, monkeypatch):
    client, dbpath = env
    r = client.get("/book?src=score")
    assert r.status_code == 200
    conn = sqlite3.connect(dbpath)
    rows = dict(conn.execute("SELECT metric, count FROM report_metrics").fetchall())
    conn.close()
    assert rows.get("cta_clicks") == 1
    # unattributed visit does not count
    client.get("/book")
    conn = sqlite3.connect(dbpath)
    rows = dict(conn.execute("SELECT metric, count FROM report_metrics").fetchall())
    conn.close()
    assert rows.get("cta_clicks") == 1
