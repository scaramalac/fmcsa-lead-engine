"""Round n2-09 (OC-19) — workspace-isolation probe: cyber2027 API surface.

Surface under probe (app/cyber2027_api.py):
  GET/POST /api/cyber2027/pdf-report-settings   (viewer / campaign_manager)
  GET      /api/cyber2027/pdf-report-preview    (viewer; renders SAMPLE rows)
  GET      /api/cyber2027/pdf-report-metrics    (viewer)
  POST     /api/cyber2027/preview               (analyst; dry-run audience)
plus app/fleetscore/pdfreport/snapshots.load_operator_settings(), which the
card asks about explicitly (LIKE-merge across pdf_report_settings_w<id> keys).

Questions answered empirically:
  * Can a member of workspace A read/write workspace B (cyber) settings?  No (403).
  * Can a viewer (or analyst/recruiter) write settings?                   No (403).
  * Can unauthenticated requests reach anything?                          No (401).
  * workspace_id tricks in payload/query?                                 Ignored.
  * load_operator_settings cross-workspace merge?                         DEFECT —
    characterised below as current behaviour (findings doc B1); the API-layer
    isolation itself holds. Verify-only lane: nothing here fixes prod code.
Findings: docs/coordination/findings/n2-wsisolation-OC-19.md
Synthetic fixtures only. Identity is stubbed via ga.current_email reading an
x-test-email header (same pattern as test_pdf_settings_api.py), because this
lane probes authorization, not Google OAuth (prod current_email additionally
requires a valid @truckprovider.com cookie + allowlist, google_auth.py:77-95).
"""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

SETTINGS = "/api/cyber2027/pdf-report-settings"
PDF_PREVIEW = "/api/cyber2027/pdf-report-preview"
METRICS = "/api/cyber2027/pdf-report-metrics"
AUD_PREVIEW = "/api/cyber2027/preview"

CYBER_OWNER = "owner-cyber@truckprovider.com"
CYBER_MANAGER = "manager-cyber@truckprovider.com"
CYBER_RECRUITER = "recruiter-cyber@truckprovider.com"
CYBER_ANALYST = "analyst-cyber@truckprovider.com"
CYBER_VIEWER = "viewer-cyber@truckprovider.com"
WS1_OWNER = "owner-ws1@truckprovider.com"
WS1_VIEWER = "viewer-ws1@truckprovider.com"
NONMEMBER = "nobody@truckprovider.com"


def H(email):
    return {"x-test-email": email} if email else {}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    score = tmp_path / "score.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    monkeypatch.setenv("SCORE_DB", str(score))
    monkeypatch.setenv("APP_DB", str(out))  # snapshots.load_operator_settings reads APP_DB first
    monkeypatch.setenv("PDF_ENGINE", "reportlab")
    for k in ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: (req.headers.get("x-test-email") or ""))
    from app.main import app
    with TestClient(app):
        pass  # startup migrations on the tmp DBs
    import app.workspaces as ws
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ids = ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    truck, cyber = ids["truck-provider"], ids["cybersecurity"]

    def member(wsid, email, role):
        seed.execute(
            "INSERT OR REPLACE INTO workspace_memberships(workspace_id,user_email,role,created_at)"
            " VALUES(?,?,?,'2026-12-27T00:00:00')", (wsid, email, role))

    member(cyber, CYBER_OWNER, "owner")
    member(cyber, CYBER_MANAGER, "campaign_manager")
    member(cyber, CYBER_RECRUITER, "recruiter")
    member(cyber, CYBER_ANALYST, "analyst")
    member(cyber, CYBER_VIEWER, "viewer")
    member(truck, WS1_OWNER, "owner")
    member(truck, WS1_VIEWER, "viewer")
    seed.commit()
    seed.close()

    class NS:
        pass

    ns = NS()
    ns.app = app
    ns.client = TestClient(app, base_url="https://testserver")
    ns.db = str(out)
    ns.score_db = str(score)
    ns.truck = truck
    ns.cyber = cyber
    return ns


def settings_row(env, wsid):
    conn = sqlite3.connect(env.db)
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key=?", ("pdf_report_settings_w%d" % wsid,)
        ).fetchone()
        return json.loads(row[0]) if row else None
    finally:
        conn.close()


def set_settings_raw(env, key, value):
    conn = sqlite3.connect(env.db)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)",
            (key, value if isinstance(value, str) else json.dumps(value), "2026-12-29"))
        conn.commit()
    finally:
        conn.close()


# ---------------- unauthenticated + non-member: nothing reachable ----------------

def test_unauthenticated_reaches_nothing(env):
    c = env.client
    assert c.get(SETTINGS).status_code == 401
    assert c.post(SETTINGS, json={"advisor_name": "X"}).status_code == 401
    assert c.get(PDF_PREVIEW).status_code == 401
    assert c.get(METRICS).status_code == 401
    assert c.post(AUD_PREVIEW, json={"dot_numbers": ["1234567"]}).status_code == 401


@pytest.mark.parametrize("who", [NONMEMBER, WS1_OWNER, WS1_VIEWER])
def test_other_workspace_and_nonmember_denied_everywhere(env, who):
    """A member of workspace A (truck) — even its owner — and a fully
    authenticated non-member get 403 on every cyber surface endpoint."""
    c = env.client
    assert c.get(SETTINGS, headers=H(who)).status_code == 403, who
    assert c.post(SETTINGS, json={"advisor_name": "X"}, headers=H(who)).status_code == 403, who
    assert c.get(PDF_PREVIEW, headers=H(who)).status_code == 403, who
    assert c.get(METRICS, headers=H(who)).status_code == 403, who
    r = c.post(AUD_PREVIEW, json={"dot_numbers": ["1234567"]}, headers=H(who))
    assert r.status_code == 403, who


# ---------------- role ladder inside the cyber workspace ----------------

def test_cyber_viewer_reads_settings_preview_metrics_but_cannot_write(env):
    c = env.client
    assert c.get(SETTINGS, headers=H(CYBER_VIEWER)).status_code == 200
    assert c.post(SETTINGS, json={"advisor_name": "X"}, headers=H(CYBER_VIEWER)).status_code == 403
    assert c.get(PDF_PREVIEW, headers=H(CYBER_VIEWER)).status_code == 200
    assert c.get(METRICS, headers=H(CYBER_VIEWER)).status_code == 200
    # audience preview requires analyst (cyber2027_api.py:254)
    assert c.post(AUD_PREVIEW, json={"dot_numbers": ["1234567"]}, headers=H(CYBER_VIEWER)).status_code == 403


@pytest.mark.parametrize("who", [CYBER_ANALYST, CYBER_RECRUITER])
def test_cyber_analyst_and_recruiter_cannot_write_settings(env, who):
    """Settings POST requires campaign_manager (cyber2027_api.py:789;
    ROLE_RANK viewer<analyst<recruiter<campaign_manager, workspaces.py:120)."""
    c = env.client
    assert c.post(SETTINGS, json={"advisor_name": "X"}, headers=H(who)).status_code == 403
    assert c.get(SETTINGS, headers=H(who)).status_code == 200  # reads still fine


@pytest.mark.parametrize("who", [CYBER_MANAGER, CYBER_OWNER])
def test_cyber_manager_and_owner_can_write_settings(env, who):
    c = env.client
    r = c.post(SETTINGS, json={"advisor_name": "Writer %s" % who}, headers=H(who))
    assert r.status_code == 200, r.text
    got = c.get(SETTINGS, headers=H(CYBER_VIEWER)).json()
    assert got["settings"]["advisor_name"] == "Writer %s" % who


def test_audience_preview_requires_analyst(env):
    c = env.client
    for who in (CYBER_ANALYST, CYBER_RECRUITER, CYBER_MANAGER):
        r = c.post(AUD_PREVIEW, json={"dot_numbers": ["1234567"]}, headers=H(who))
        assert r.status_code == 200, who
        assert sum(r.json()["counts"].values()) == 1, who


# ---------------- workspace_id tricks: payload and query are ignored ----------------

def test_settings_post_workspace_id_payload_trick_ignored(env):
    """POST always writes the cyber key (cyber2027_api.py:788-790 resolves the
    workspace server-side; save_pdf_settings whitelists fields :717-718), so a
    workspace_id aimed at ws1 in the payload lands nowhere near ws1."""
    c = env.client
    r = c.post(SETTINGS, json={
        "workspace_id": env.truck, "workspace": env.truck, "wsid": env.truck,
        "advisor_name": "CyberOnlyAdvisor",
    }, headers=H(CYBER_MANAGER))
    assert r.status_code == 200, r.text
    assert "workspace_id" not in r.json()["settings"]
    assert settings_row(env, env.cyber)["advisor_name"] == "CyberOnlyAdvisor"
    assert settings_row(env, env.truck) is None  # ws1 key never created


def test_settings_get_workspace_query_trick_ignored(env):
    c = env.client
    assert c.post(SETTINGS, json={"advisor_name": "CyberOnlyAdvisor"},
                  headers=H(CYBER_MANAGER)).status_code == 200
    set_settings_raw(env, "pdf_report_settings_w%d" % env.truck, {"advisor_name": "WS1SECRET"})
    # cyber viewer asking for truck via query still gets cyber settings
    r = c.get("%s?workspace=%d&workspace_id=%d" % (SETTINGS, env.truck, env.truck),
              headers=H(CYBER_VIEWER))
    assert r.status_code == 200
    assert r.json()["settings"]["advisor_name"] == "CyberOnlyAdvisor"
    # ws1 owner asking for cyber via query still gets 403 (not 200-with-ws1)
    assert c.get("%s?workspace=%d" % (SETTINGS, env.cyber), headers=H(WS1_OWNER)).status_code == 403


def test_pdf_preview_uses_cyber_settings_not_query_workspace(env):
    """GET pdf-report-preview?workspace_id=<truck> still renders with CYBER
    settings (cyber2027_api.py:802-804), never the ws1-seeded row."""
    c = env.client
    set_settings_raw(env, "pdf_report_settings_w%d" % env.truck, {"advisor_name": "WS1SECRETADVISOR"})
    assert c.post(SETTINGS, json={"advisor_name": "CyberAdvisorMarker"},
                  headers=H(CYBER_MANAGER)).status_code == 200
    r = c.get("%s?workspace_id=%d&variant=high" % (PDF_PREVIEW, env.truck),
              headers=H(CYBER_VIEWER))
    assert r.status_code == 200, r.text[:200]
    assert r.content[:5] == b"%PDF-"
    assert b"CyberAdvisorMarker" in r.content
    assert b"WS1SECRETADVISOR" not in r.content


# ---------------- metrics: cyber-gated, but content is a global aggregate ----------------

def test_metrics_cyber_gated_global_aggregate_characterisation(env):
    """CHARACTERISATION (findings B2): report_metrics has no workspace column
    (snapshots.py:101-116) and the endpoint selects it unfiltered
    (cyber2027_api.py:839-841). Cyber viewers therefore see GLOBAL report
    counters (all FleetScore report generation), not a cyber-scoped slice.
    Mitigating: counters only — no domains/tokens/content (asserted below)."""
    from app.fleetscore.pdfreport.snapshots import record_metric
    record_metric("assessments_completed", 4)
    record_metric("reports_generated", 2)
    record_metric("report_gen_ms_total", 300)
    record_metric("cta_clicks", 1)
    r = env.client.get(METRICS, headers=H(CYBER_VIEWER))
    assert r.status_code == 200
    d = r.json()
    assert d["totals"]["assessments_completed"] == 4
    assert d["avg_generation_ms"] == 150
    assert d["cta_conversion"] == 0.25
    blob = json.dumps(d).lower()
    assert "domain" not in blob and "token" not in blob and "advisor" not in blob


# ---------------- load_operator_settings: the cross-workspace merge ----------------

def test_defect_load_operator_settings_merges_all_workspaces(env, monkeypatch):
    """DEFECT CHARACTERISATION (findings B1): snapshots.py:174 selects
    key LIKE 'pdf_report_settings_w%' with NO workspace filter and merges
    every row in DB order (:177-182). ws1-seeded branding bleeds into the
    merged operator settings that load_branding() stamps onto EVERY
    generated report (routes.py:377,463) — and a w999 row wins shared
    fields by insertion order. Seeded directly, exactly as a future
    non-cyber writer of per-workspace keys would (cyber2027_api._pdf_settings_key
    is already parameterised per-wsid, :698-710)."""
    monkeypatch.setenv("APP_DB", env.db)
    key = lambda w: "pdf_report_settings_w%d" % w
    set_settings_raw(env, key(env.cyber), {"advisor_name": "CyberAdvisor", "phone": "CyberPhone"})
    set_settings_raw(env, key(env.truck), {"advisor_name": "Ws1Advisor", "phone": "Ws1Phone",
                                           "brand_line": "Ws1Brand"})
    set_settings_raw(env, key(999), {"advisor_name": "W999Advisor", "website": "https://w999.example.com"})
    from app.fleetscore.pdfreport.snapshots import load_operator_settings, load_branding
    merged = load_operator_settings()
    # Cross-workspace bleed: fields that exist ONLY in the ws1 row are present.
    assert merged["brand_line"] == "Ws1Brand"
    assert merged["website"] == "https://w999.example.com"
    # Shared fields collide; winner is whichever row the unordered SELECT
    # visited last (insertion order here: w999), i.e. precedence is accidental.
    assert merged["advisor_name"] in ("CyberAdvisor", "Ws1Advisor", "W999Advisor")
    assert merged["advisor_name"] != "CyberAdvisor" or merged["phone"] == "Ws1Phone"
    assert merged["phone"] == "Ws1Phone"  # truck row inserted after cyber row
    # ...and the merged result is what gets stamped on generated reports.
    monkeypatch.setenv("PDF_PHONE", "EnvPhoneShouldLose")
    assert load_branding()["phone"] == "Ws1Phone"


def test_load_operator_settings_history_and_garbage_rows_skipped(env, monkeypatch):
    """Robustness that DOES hold: the _history key also matches the LIKE
    pattern but its JSON-list value fails dict-update and is skipped
    (snapshots.py:179-182); malformed JSON rows are skipped; fields outside
    the allowed set (navy/teal/sections) are dropped (:183-192)."""
    monkeypatch.setenv("APP_DB", env.db)
    key = lambda w: "pdf_report_settings_w%d" % w
    set_settings_raw(env, key(env.cyber), {"advisor_name": "CyberAdvisor", "navy": "#000000",
                                           "sections": ["x"], "phone": "CyberPhone"})
    set_settings_raw(env, key(env.cyber) + "_history",
                     [{"at": "2026-01-01", "actor": "a@b.example", "settings": {"advisor_name": "Hist"}}])
    set_settings_raw(env, key(555), "{not json")
    from app.fleetscore.pdfreport.snapshots import load_operator_settings
    merged = load_operator_settings()
    assert merged["advisor_name"] == "CyberAdvisor"
    assert merged["phone"] == "CyberPhone"
    assert "navy" not in merged and "sections" not in merged
    assert "actor" not in merged  # history content never bleeds in


def test_cyber_workspace_unresolvable_fails_closed_503(env):
    """cyber_workspace_id (cyber2027_api.py:39-46): slug miss + name-contains-
    cyber miss => 503 for everyone, including cyber owner. Fail-closed holds."""
    conn = sqlite3.connect(env.db)
    conn.execute("UPDATE workspaces SET slug='renamed-ws', name='Renamed WS' WHERE id=?", (env.cyber,))
    conn.commit()
    conn.close()
    c = env.client
    assert c.get(SETTINGS, headers=H(CYBER_OWNER)).status_code == 503
    assert c.get(METRICS, headers=H(CYBER_OWNER)).status_code == 503
    assert c.get(PDF_PREVIEW, headers=H(CYBER_OWNER)).status_code == 503


def test_settings_history_exposes_editor_emails_to_cyber_viewer(env):
    """CHARACTERISATION (findings B3, low): GET settings returns last-10 edit
    metadata incl. editor email (cyber2027_api.py:777-778) to ANY cyber
    viewer — intra-workspace only, but more than a viewer needs to render."""
    c = env.client
    assert c.post(SETTINGS, json={"advisor_name": "HistCheck"}, headers=H(CYBER_MANAGER)).status_code == 200
    got = c.get(SETTINGS, headers=H(CYBER_VIEWER)).json()
    actors = [h["actor"] for h in got["history"]]
    assert CYBER_MANAGER in actors
    assert got["version_count"] == 1
