"""Verify-only probe of PDF report metrics recording and the operator metrics surface.

No production files are changed; all fixtures are synthetic.
"""
import os
import sqlite3
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.fleetscore.pdfreport.snapshots import load_snapshot, record_metric, store_snapshot

ROWS = [
    {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
    {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail"},
    {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No ID"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    import app.fleetscore.routes as routes
    monkeypatch.setattr(routes, "_RATE_GLOBAL", [])
    monkeypatch.setattr(routes, "_RATE_TOKEN", {})
    monkeypatch.setattr(routes, "_SAMPLE_CACHE", None)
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
    return TestClient(app), str(tmp_path / "score.db"), str(out)


def _metrics(dbpath):
    conn = sqlite3.connect(dbpath)
    try:
        rows = dict(conn.execute("SELECT metric, count FROM report_metrics").fetchall())
    except sqlite3.OperationalError:
        rows = {}
    conn.close()
    return rows


def test_sample_report_does_not_record_any_metrics(env):
    client, score_db, _ = env
    assert client.get("/score/api/sample-report").status_code == 200
    assert client.get("/score/api/sample-report").status_code == 200
    assert client.head("/score/api/sample-report").status_code == 200
    assert _metrics(score_db) == {}


def test_real_report_records_generated_and_downloads_once_each(env):
    client, score_db, _ = env
    token = store_snapshot("probe-carrier.example.com", ROWS, 40, "rcpt-n2")
    assert load_snapshot(token) is not None
    r = client.get("/score/api/report", params={"token": token})
    assert r.status_code == 200, r.text[:200]
    m = _metrics(score_db)
    assert m["report_requests"] == 1
    assert m["reports_generated"] == 1
    assert m["report_downloads"] == 1
    assert m["report_gen_ms_total"] >= 1
    assert "report_failures" not in m


def test_invalid_and_rate_limited_requests_still_inflate_report_requests(env, monkeypatch):
    client, score_db, _ = env
    import app.fleetscore.routes as routes
    assert client.get("/score/api/report", params={"token": "x" * 40}).status_code == 403
    monkeypatch.setattr(routes, "_RATE_GLOBAL", [time.time()] * 120)
    assert client.get("/score/api/report", params={"token": "x" * 40}).status_code == 429
    m = _metrics(score_db)
    assert m["report_requests"] == 2
    assert "reports_generated" not in m
    assert "report_failures" not in m


def test_cta_clicks_only_src_score_get_is_counted(env):
    client, score_db, _ = env
    assert client.get("/book").status_code == 200
    assert _metrics(score_db).get("cta_clicks", 0) == 0
    assert client.get("/book?src=other").status_code == 200
    assert _metrics(score_db).get("cta_clicks", 0) == 0
    assert client.get("/book?src=score").status_code == 200
    assert client.get("/book/?src=score").status_code == 200
    assert _metrics(score_db)["cta_clicks"] == 2


def test_day_bucket_uses_utc_not_business_tz(env, monkeypatch):
    client, score_db, _ = env
    ts = datetime(2026, 12, 29, 2, 30, tzinfo=timezone.utc).timestamp()
    local_day = datetime.fromtimestamp(ts, ZoneInfo("America/Chicago")).date().isoformat()
    utc_day = time.strftime("%Y-%m-%d", time.gmtime(ts))
    assert local_day == "2026-12-28" and utc_day == "2026-12-29"
    real_gmtime = time.gmtime
    with monkeypatch.context() as m:
        m.setattr("app.fleetscore.pdfreport.snapshots.time.gmtime", lambda *a, **k: real_gmtime(ts))
        record_metric("cta_clicks")
    assert _metrics(score_db)["cta_clicks"] == 1
    conn = sqlite3.connect(score_db)
    assert conn.execute("SELECT day FROM report_metrics").fetchone()[0] == utc_day
    conn.close()
    conn = sqlite3.connect(score_db)
    conn.execute("DELETE FROM report_metrics")
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 30 * 86400))
    older = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 31 * 86400))
    conn.execute("INSERT INTO report_metrics(day, metric, count) VALUES(?, 'cta_clicks', 1)", (cutoff,))
    conn.execute("INSERT INTO report_metrics(day, metric, count) VALUES(?, 'cta_clicks', 99)", (older,))
    conn.commit()
    conn.close()
    r = client.get("/api/cyber2027/pdf-report-metrics")
    assert r.status_code == 200
    days = r.json()["days"]
    assert cutoff in days and older not in days


def test_metrics_endpoint_auth_and_no_workspace_isolation(env, monkeypatch):
    client, score_db, outreach_db = env
    import app.google_auth as ga
    record_metric("assessments_completed", 3)
    monkeypatch.setattr(ga, "current_email", lambda req: "")
    assert client.get("/api/cyber2027/pdf-report-metrics").status_code == 401
    monkeypatch.setattr(ga, "current_email", lambda req: "outsider@example.com")
    assert client.get("/api/cyber2027/pdf-report-metrics").status_code == 403
    conn = sqlite3.connect(outreach_db)
    conn.execute("DELETE FROM workspace_memberships WHERE user_email='stan@truckprovider.com' AND workspace_id=2")
    conn.commit()
    conn.close()
    assert client.get("/api/cyber2027/pdf-report-metrics").status_code == 403
    conn = sqlite3.connect(outreach_db)
    conn.execute(
        "INSERT INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(2,'viewer@cyber.test','viewer','2026-12-27T00:00:00')"
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(ga, "current_email", lambda req: "viewer@cyber.test")
    r = client.get("/api/cyber2027/pdf-report-metrics")
    assert r.status_code == 200
    assert r.json()["totals"]["assessments_completed"] == 3
    conn = sqlite3.connect(score_db)
    cols = [row[1] for row in conn.execute("PRAGMA table_info(report_metrics)").fetchall()]
    conn.close()
    assert cols == ["day", "metric", "count"]


def test_avg_generation_ms_true_division_and_empty_guard(env):
    client, score_db, _ = env
    r = client.get("/api/cyber2027/pdf-report-metrics")
    assert r.json()["avg_generation_ms"] is None
    assert r.json()["cta_conversion"] is None
    record_metric("reports_generated", 3)
    record_metric("report_gen_ms_total", 2)
    record_metric("assessments_completed", 3)
    record_metric("cta_clicks", 1)
    d = client.get("/api/cyber2027/pdf-report-metrics").json()
    assert d["avg_generation_ms"] == 1
    assert d["cta_conversion"] == 0.333


def test_score_db_default_path_mismatch_when_env_unset(env, tmp_path, monkeypatch):
    client, _, _ = env
    monkeypatch.delenv("SCORE_DB")
    monkeypatch.chdir(tmp_path)
    record_metric("cta_clicks")
    assert (tmp_path / "data" / "score.db").exists()
    assert _metrics(str(tmp_path / "data" / "score.db"))["cta_clicks"] == 1
    d = client.get("/api/cyber2027/pdf-report-metrics").json()
    assert d["totals"] == {}
