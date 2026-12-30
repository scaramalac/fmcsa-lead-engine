"""n2 QR adversarial probe (OC-12). Verify-only: pins observed behavior."""
from io import BytesIO
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.fleetscore.pdfreport.engine import build_report
from app.fleetscore.pdfreport.qr import _valid_booking_url, make_qr_drawing, qr_for_branding


def _snap(rows=None, domain="qr-probe-synthetic.example.com", score=40):
    rows = rows or [
        {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
        {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail published"},
        {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
        {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
        {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
        {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
    ]
    return {"domain": domain, "rows": rows, "score": score, "receipt": "qrprobe", "generated_at": "2026-12-29T12:00:00+00:00"}


def _text(pdf_bytes):
    r = PdfReader(BytesIO(pdf_bytes))
    return "\n".join((p.extract_text() or "") for p in r.pages), r


# 1) qr_enabled type confusion

def test_qr_enabled_type_confusion_truthy_non_bool_rejected():
    url = "https://example.test/book"
    # actual behavior: qr_for_branding requires is True (identity), not truthy
    assert qr_for_branding({"qr_enabled": True, "booking_url": url}) is not None
    for bad in ("true", "1", 1, 1.0, "yes", [True]):
        assert qr_for_branding({"qr_enabled": bad, "booking_url": url}) is None, bad


def test_load_operator_settings_qr_enabled_type_confusion_observed(tmp_path, monkeypatch):
    # OBSERVED behavior (verify-only): load_operator_settings accepts qr_enabled when it is a
    # str and passes the generic "k in allowed and isinstance(v,str) and v.strip()" branch.
    # So truthy non-bool string "true" IS stored/returned (type confusion vs qr_for_branding's is True).
    db = tmp_path / "outreach.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.execute("CREATE TABLE workspaces(id INTEGER PRIMARY KEY, slug TEXT)")
    conn.execute("INSERT INTO workspaces VALUES(1, 'cybersecurity')")
    conn.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,?)",
                 ("pdf_report_settings_w1", json.dumps({"qr_enabled": "true", "advisor_name": "Stan"}), "2026-01-01"))
    conn.commit(); conn.close()
    monkeypatch.setenv("APP_DB", str(db))
    from app.fleetscore.pdfreport.snapshots import load_operator_settings
    out = load_operator_settings()
    assert out.get("qr_enabled") is None  # integrator inversion: F1 fixed — non-bool dropped
    assert out.get("advisor_name") == "Stan"

    # bool False is also accepted by the bool branch (and is a real bool)
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE settings SET value=? WHERE key=?",
                 (json.dumps({"qr_enabled": False, "advisor_name": "Stan"}), "pdf_report_settings_w1"))
    conn.commit(); conn.close()
    out2 = load_operator_settings()
    assert out2.get("qr_enabled") is False


# 2) booking_url edge cases

def test_booking_url_edge_cases_validation():
    base = "https://example.test/"  # 20 chars
    exact_300 = "https://example.test/" + ("a" * (300 - len(base)))
    over_300 = exact_300 + "x"
    assert len(exact_300) == 300
    assert len(over_300) == 301

    assert _valid_booking_url(exact_300) == exact_300
    assert _valid_booking_url(over_300) is None  # 301 rejected

    # unicode/IDN host - actual behavior: accepted by validator (only checks https/len/@)
    unicode_host = "https://b?cher.example.test/book"
    assert _valid_booking_url(unicode_host) == unicode_host

    # userinfo (@) rejected
    assert _valid_booking_url("https://user@example.test/book") is None
    assert _valid_booking_url("https://a@b") is None

    # query/fragment with javascript/control chars - actual behavior: accepted if no @ and len ok
    js_q = "https://example.test/book?next=javascript:alert(1)#frag"
    assert _valid_booking_url(js_q) == js_q
    # control chars: NOT rejected; python/validator behavior strips trailing DEL? actually observed:
    ctrl = "https://example.test/book?q=\x01\x00\x1f"
    observed = _valid_booking_url(ctrl)
    assert observed is not None
    assert observed.startswith("https://example.test/book?q=")
    assert "\x01" in observed  # control char survives
    # observed exact value pinned (trailing \x1f is stripped by .strip() in validator)
    assert observed == "https://example.test/book?q=\x01\x00"

    # whitespace padding stripped
    assert _valid_booking_url("  https://example.test/book  ") == "https://example.test/book"

    # non-https / bad types
    assert _valid_booking_url("http://example.test/book") is None
    assert _valid_booking_url(None) is None
    assert _valid_booking_url(123) is None


# 3) engine rendering: QR + buttons + contact block with ALL contact fields set

def test_engine_render_all_contact_fields_with_qr_no_crash_and_layout_probe():
    branding = {
        "qr_enabled": True,
        "booking_url": "https://example.test/book",
        "score_url": "https://example.test/score",
        "advisor_name": "Stan C",
        "advisor_title": "Cybersecurity Advisor",
        "phone": "+1-555-555-0100",
        "email": "advisor@example.test",
        "website": "https://example.test",
        "brand_line": "Fleet cybersecurity advisory",
        "report_title": "Cybersecurity Assessment Report",
    }
    pdf = build_report(_snap(), branding)
    assert pdf[:5] == b"%PDF-"
    text, reader = _text(pdf)
    # contact fields rendered
    for v in [branding["phone"], branding["email"], branding["website"], branding["advisor_name"], branding["advisor_title"]]:
        assert v in text
    # QR/CTA links present
    links = []
    for page in reader.pages:
        for annot in (page.get("/Annots") or []):
            obj = annot.get_object()
            if obj.get("/Subtype") == "/Link":
                links.append(str(obj.get("/A", {}).get("/URI", "")))
    assert branding["booking_url"] in links
    assert branding["score_url"] in links

    # layout probe with pymupdf (if available) - measure text blocks on last page for overlap
    try:
        import fitz
    except Exception:
        pytest.skip("pymupdf not installed; overlap measurement unavailable")
    doc = fitz.open(stream=pdf, filetype="pdf")
    page = doc[-1]
    blocks = [b for b in page.get_text("blocks") if b[4].strip()]
    # basic overlap check: no two text blocks should have substantial intersection
    overlaps = []
    for i, a in enumerate(blocks):
        ra = fitz.Rect(a[:4])
        for b in blocks[i+1:]:
            rb = fitz.Rect(b[:4])
            inter = ra & rb
            if inter.is_empty:
                continue
            # ignore tiny touching/kerning overlaps
            if inter.get_area() > 5 and inter.get_area() > 0.2 * min(ra.get_area(), rb.get_area()):
                overlaps.append((a[4][:30], b[4][:30], inter.get_area()))
    # observed behavior: report no overlaps (test will fail if real overlap found, surfacing defect)
    assert not overlaps, f"overlapping text blocks on final page: {overlaps[:5]}"


# 4) malformed segno input that could crash generation

def test_malformed_segno_input_degrades_to_no_qr_not_crash(monkeypatch):
    # make_qr_drawing should swallow segno/matrix errors and return None
    import segno

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(segno, "make", boom)
    assert make_qr_drawing("https://example.test/book") is None
    # qr_for_branding still returns None (no crash)
    assert qr_for_branding({"qr_enabled": True, "booking_url": "https://example.test/book"}) is None

    # engine must degrade to no-QR (no exception) even when make_qr_drawing would fail
    # simulate by forcing qr.make to fail during build
    pdf = build_report(_snap(), {"qr_enabled": True, "booking_url": "https://example.test/book", "phone": "555", "email": "a@b.test", "website": "https://example.test"})
    assert pdf[:5] == b"%PDF-"


def test_make_qr_drawing_rejects_bad_inputs_without_crash():
    assert make_qr_drawing("") is None
    assert make_qr_drawing("javascript:alert(1)") is None
    assert make_qr_drawing("http://example.test") is None
    assert qr_for_branding(None) is None
    assert qr_for_branding({}) is None
    assert qr_for_branding({"qr_enabled": True, "booking_url": None}) is None


# 5) settings propagation: qr_enabled saved via API survives load_branding round-trip

def test_qr_enabled_api_save_roundtrip_observed_behavior(tmp_path, monkeypatch):
    # This probes actual behavior (verify-only). It asserts what the code DOES today.
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))

    import app.google_auth as ga
    import app.workspaces as ws
    from app.main import app
    from app import cyber2027 as c27

    with TestClient(app):
        pass
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2,'Cybersecurity','cybersecurity','2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')")
    c27.ensure_cyber2027_schema(seed)
    seed.commit(); seed.close()

    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    client = TestClient(app)

    # save payload includes qr_enabled
    r = client.post("/api/cyber2027/pdf-report-settings", json={
        "qr_enabled": True,
        "booking_url": "https://example.test/book",
        "advisor_name": "Stan C",
    })
    assert r.status_code == 200, r.text[:300]
    body = r.json()["settings"]
    # ACTUAL behavior: save_pdf_settings iterates PDF_SETTING_FIELDS which does NOT include qr_enabled,
    # so qr_enabled is silently dropped from saved/returned settings.
    assert "qr_enabled" not in body
    assert body.get("advisor_name") == "Stan C"

    # load via API shows same (no qr_enabled persisted)
    g = client.get("/api/cyber2027/pdf-report-settings")
    assert g.status_code == 200
    settings = g.json()["settings"]
    assert "qr_enabled" not in settings

    # load_operator_settings reads from APP_DB/OUTREACH_DB-style settings rows; confirm no qr_enabled there
    # (it would only appear if stored). We simulate load_operator_settings against same DB.
    monkeypatch.setenv("APP_DB", str(out))
    from app.fleetscore.pdfreport.snapshots import load_operator_settings
    loaded = load_operator_settings()
    assert "qr_enabled" not in loaded
    # but other fields round-trip through save/load path
    assert loaded.get("advisor_name") == "Stan C"
    assert loaded.get("booking_url") == "https://example.test/book"


def test_qr_enabled_manual_store_survives_load_operator_settings(tmp_path, monkeypatch):
    # control: when qr_enabled IS stored as bool in the settings row, load_operator_settings returns it.
    db = tmp_path / "outreach.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.execute("CREATE TABLE workspaces(id INTEGER PRIMARY KEY, slug TEXT)")
    conn.execute("INSERT INTO workspaces VALUES(1, 'cybersecurity')")
    conn.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,?)",
                 ("pdf_report_settings_w1", json.dumps({"qr_enabled": True, "advisor_name": "Stan"}), "2026-01-01"))
    conn.commit(); conn.close()
    monkeypatch.setenv("APP_DB", str(db))
    from app.fleetscore.pdfreport.snapshots import load_operator_settings
    out = load_operator_settings()
    assert out.get("qr_enabled") is True
