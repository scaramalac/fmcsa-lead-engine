"""n2-08 (OC-8): report analytics accuracy probe (verify-only, no fixes).

Probes: double-counting (sample vs real), CTA attribution (src=score only),
day-bucket UTC vs business tz, workspace isolation, avg_generation_ms math.
"""
import json
import os
import sqlite3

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
    seed.execute(
        "INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(3, 'Other', 'other', '2026-12-27T00:00:00')"
    )
    seed.execute(
        "INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(3, 'other@example.com', 'owner', '2026-12-27T00:00:00')"
    )
    seed.commit()
    seed.close()
    return TestClient(app), str(tmp_path / "score.db"), str(out)


def _metric_rows(dbpath):
    conn = sqlite3.connect(dbpath)
    try:
        rows = conn.execute("SELECT day, metric, count FROM report_metrics ORDER BY day, metric").fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        conn.close()
    return rows


def test_sample_report_does_not_increment_report_metrics(env):
    """Probe: sample endpoint must not double-count as real report request/download."""
    client, dbpath, _ = env
    r = client.get("/score/api/sample-report")
    assert r.status_code in (200, 500)
    rows = _metric_rows(dbpath)
    metrics = {m for _, m, _ in rows}
    assert "report_requests" not in metrics
    assert "report_downloads" not in metrics
    assert "reports_generated" not in metrics
    assert "report_gen_ms_total" not in metrics


def test_cta_attribution_only_src_score(env):
    """Probe: only src=score counts; other src values and bare /book do not."""
    client, dbpath, _ = env
    assert client.get("/book?src=score").status_code == 200
    assert client.get("/book").status_code == 200
    assert client.get("/book?src=email").status_code == 200
    assert client.get("/book?src=Score").status_code == 200
    assert client.get("/book?src=").status_code == 200
    conn = sqlite3.connect(dbpath)
    rows = dict(conn.execute("SELECT metric, count FROM report_metrics").fetchall())
    conn.close()
    assert rows.get("cta_clicks") == 1


def test_cta_attribution_double_counts_on_refresh(env):
    """Probe: each src=score page load counts (no dedupe) - documents double-count risk."""
    client, dbpath, _ = env
    client.get("/book?src=score")
    client.get("/book?src=score")
    client.get("/book?src=score")
    conn = sqlite3.connect(dbpath)
    rows = dict(conn.execute("SELECT metric, count FROM report_metrics").fetchall())
    conn.close()
    assert rows.get("cta_clicks") == 3


def test_day_bucket_uses_utc_not_business_tz(env, monkeypatch):
    """Probe: record_metric buckets by UTC gmtime, not America/Chicago business TZ."""
    client, dbpath, _ = env
    import time as _time
    import app.fleetscore.pdfreport.snapshots as snap
    fixed = 1798590600  # 2026-12-30T00:30:00Z (2026-12-29 18:30:00 CT)
    real_gmtime = _time.gmtime
    monkeypatch.setattr(snap.time, "gmtime", lambda t=None: real_gmtime(fixed) if t is None else real_gmtime(t))
    snap.record_metric("assessments_completed", 1)
    conn = sqlite3.connect(dbpath)
    rows = conn.execute("SELECT day, metric, count FROM report_metrics").fetchall()
    conn.close()
    # UTC bucket is 2026-12-30; Chicago business day would be 2026-12-29 at this instant.
    assert rows == [("2026-12-30", "assessments_completed", 1)]


def test_metrics_endpoint_requires_auth(env, monkeypatch):
    """Probe: unauthenticated gets 401."""
    client, _, _ = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: None)
    r = client.get("/api/cyber2027/pdf-report-metrics")
    assert r.status_code == 401


def test_metrics_endpoint_workspace_isolation_non_cyber_user(env, monkeypatch):
    """Probe: authenticated user who is NOT a cyber-workspace viewer cannot read metrics."""
    client, _, _ = env
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "other@example.com")
    r = client.get("/api/cyber2027/pdf-report-metrics")
    assert r.status_code == 403


def test_metrics_endpoint_returns_global_counters_no_workspace_scope(env):
    """Probe: metrics data is global (no workspace_id in schema/filter) - any cyber viewer sees totals."""
    client, dbpath, _ = env
    conn = sqlite3.connect(dbpath)
    conn.execute("CREATE TABLE IF NOT EXISTS report_metrics(day TEXT NOT NULL, metric TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, metric))")
    conn.execute("INSERT INTO report_metrics(day, metric, count) VALUES('2026-12-29','assessments_completed',7)")
    conn.commit()
    conn.close()
    r = client.get("/api/cyber2027/pdf-report-metrics")
    assert r.status_code == 200
    d = r.json()
    assert d["totals"]["assessments_completed"] == 7
    conn = sqlite3.connect(dbpath)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(report_metrics)").fetchall()]
    conn.close()
    assert "workspace_id" not in cols


def test_avg_generation_ms_math_zero_and_integer(env):
    """Probe: avg_generation_ms is round(ms/gen); None when no data; integer result."""
    client, dbpath, _ = env
    r = client.get("/api/cyber2027/pdf-report-metrics")
    d = r.json()
    assert d["avg_generation_ms"] is None
    assert d["cta_conversion"] is None

    conn = sqlite3.connect(dbpath)
    conn.execute("CREATE TABLE IF NOT EXISTS report_metrics(day TEXT NOT NULL, metric TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, metric))")
    conn.execute("INSERT INTO report_metrics(day, metric, count) VALUES('2026-12-29','reports_generated',2)")
    conn.execute("INSERT INTO report_metrics(day, metric, count) VALUES('2026-12-29','report_gen_ms_total',301)")
    conn.commit()
    conn.close()
    r = client.get("/api/cyber2027/pdf-report-metrics")
    d = r.json()
    assert d["avg_generation_ms"] == round(301 / 2)
    assert isinstance(d["avg_generation_ms"], int)


def test_avg_generation_ms_skew_when_components_out_of_sync(env):
    """Probe: ms recorded but gen missing -> avg None (hides data)."""
    client, dbpath, _ = env
    conn = sqlite3.connect(dbpath)
    conn.execute("CREATE TABLE IF NOT EXISTS report_metrics(day TEXT NOT NULL, metric TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, metric))")
    conn.execute("INSERT INTO report_metrics(day, metric, count) VALUES('2026-12-29','report_gen_ms_total',500)")
    conn.commit()
    conn.close()
    r = client.get("/api/cyber2027/pdf-report-metrics")
    d = r.json()
    assert d["totals"].get("report_gen_ms_total") == 500
    assert d["totals"].get("reports_generated", 0) == 0
    assert d["avg_generation_ms"] is None


def test_report_request_counted_before_rate_limit_or_snapshot_lookup():
    """Probe (code-level): report_requests is recorded before rate-limit/snapshot checks."""
    from pathlib import Path
    src = Path("app/fleetscore/routes.py").read_text(encoding="utf-8")
    fn_start = src.find("async def report_pdf")
    fn = src[fn_start:fn_start + 2000]
    req_idx = fn.find('record_metric("report_requests")')
    rate_idx = fn.find("if not _report_rate_ok():")
    token_rate_idx = fn.find("if not _token_rate_ok(token):")
    snap_idx = fn.find("load_snapshot(token)")
    gen_idx = fn.find('record_metric("reports_generated")')
    dl_idx = fn.find('record_metric("report_downloads")')
    assert req_idx != -1
    assert req_idx < rate_idx < snap_idx
    assert req_idx < token_rate_idx < snap_idx
    assert gen_idx > snap_idx
    assert dl_idx > gen_idx