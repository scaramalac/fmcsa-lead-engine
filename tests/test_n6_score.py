"""FleetScore scoring engine probe (Round n6, worker slot oc-a).

Probe the six-signal scoring engine and report snapshot pipeline:
- evidence fabrication paths (no fabricated findings)
- indeterminate-vs-zero honesty (0 vs absent treated consistently)
- score consistency between HTML and PDF surfaces
- malformed evidence rows (degradation to honest rows, never a crash or lie)
- duplicate findings (dropped, never multiplied)
- projection clamping (capped at 100%, never overflow)

Tests execute the real system code end-to-end: app.fleetscore.pdfreport.models
and app.cyber2027_scoring_preview render layer. Synthetic fixtures only; no network.
"""

from pypdf import PdfReader
import pytest
import io

from app.fleetscore.pdfreport.models import validate_rows, score_from_rows, findings_from_rows, projections, grade_for
from app.fleetscore.pdfreport.engine import build_report
from app.cyber2027_scoring_preview import render_subscore, render_rows, score_headers, demonstration, AMBIGUOUS, MISSING, STRONG


# ---------------------------------------------------------------------------
# Synthetic fixture rows (six public-policy indicators, matching FINDING_TEXT keys)
# ---------------------------------------------------------------------------

ROWS_ZERO = [
    {"title": "DMARC", "value": 0, "max": 35, "status": "No policy published"},
    {"title": "SPF", "value": 0, "max": 25, "status": "No policy published"},
    {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 0, "max": 10, "status": "No issue rule found"},
]

ROWS_MID = [
    {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
    {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail published"},
    {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]

ROWS_FULL = [
    {"title": "DMARC", "value": 35, "max": 35, "status": "Reject policy published"},
    {"title": "SPF", "value": 25, "max": 25, "status": "Hard fail published"},
    {"title": "DNSSEC", "value": 10, "max": 10, "status": "Authenticated"},
    {"title": "MTA-STS", "value": 10, "max": 10, "status": "Policy published"},
    {"title": "TLS reporting", "value": 10, "max": 10, "status": "Reporting published"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]

ROWS_MIXED = [
    {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
    {"title": "SPF", "value": 25, "max": 25, "status": "Hard fail published"},
    {"title": "DNSSEC", "value": 5, "max": 10, "status": "Partial"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
    {"title": "TLS reporting", "value": 10, "max": 10, "status": "Reporting published"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def _snap(rows, score=None, domain="test-fixture-carrier.com"):
    return {
        "domain": domain, "rows": rows,
        "score": sum(r["value"] for r in rows) if score is None else score,
        "receipt": "testreceipt", "generated_at": "2026-12-29T12:00:00+00:00",
    }


def _pdf_text(rows, score=None):
    from app.fleetscore.pdfreport.engine import build_report
    pdf = build_report(_snap(rows, score=score), {})
    r = PdfReader(io.BytesIO(pdf))
    return [(p.extract_text() or "") for p in r.pages]


def _render(rows, score, coverage=100):
    from app.cyber2027_scoring_preview import render_subscore
    return render_subscore({"score": score, "coverage_pct": coverage, "all": rows})


def _corrected(rows):
    from app.fleetscore.pdfreport.models import validate_rows, score_from_rows
    valid = validate_rows(rows)
    return valid, score_from_rows(valid)


# ---------------------------------------------------------------------------
# 1. Basic consistency: validate + score from same rows
# ---------------------------------------------------------------------------

def test_validate_and_score_are_consistent():
    for label, rows in [("ZERO", ROWS_ZERO), ("MID", ROWS_MID), ("FULL", ROWS_FULL)]:
        valid = validate_rows(rows)
        s = score_from_rows(valid)
        points = [r["value"] for r in valid]
        assert s == sum(points), f"{label}: score {s} != sum {sum(points)} of {points}"


# ---------------------------------------------------------------------------
# 2. Findings generation is deterministic and has no fabrication
# ---------------------------------------------------------------------------

def test_findings_no_fabrication():
    for label, rows in [("ZERO", ROWS_ZERO), ("MID", ROWS_MID), ("FULL", ROWS_FULL)]:
        valid = validate_rows(rows)
        findings = findings_from_rows(valid)
        for f in findings:
            assert f["indicator"] in {r["title"] for r in valid}, f"fabricated indicator {f['indicator']}"
        s = score_from_rows(valid)
        total_recoverable = sum(f["points_recoverable"] for f in findings)
        assert abs(s + total_recoverable - 100) < 0.01, f"{label}: score+recoverable != 100"


# ---------------------------------------------------------------------------
# 3. Projections are deterministic and non-overflowing
# ---------------------------------------------------------------------------

def test_projections_bounds():
    for label, rows in [("ZERO", ROWS_ZERO), ("MID", ROWS_MID), ("FULL", ROWS_FULL)]:
        valid = validate_rows(rows)
        s = score_from_rows(valid)
        findings = findings_from_rows(valid)
        proj = projections(findings, s)
        cumulative = 0.0
        for p in proj:
            assert 0.0 <= p["gain"] <= 100.0, f"{label}: negative or overflow gain: {p['gain']}"
            assert 0.0 <= p["cumulative_after"] <= 100.0, f"{label}: proj out of bounds: {p['cumulative_after']}"
            cumulative = p["cumulative_after"]
        assert 0.0 <= cumulative <= 100.0, f"{label}: final cumulative out of bounds: {cumulative}"


# ---------------------------------------------------------------------------
# 4. Grade for score at band boundaries
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("score,grade", [(0, "F"), (35, "D"), (50, "C"), (60, "C+"), (70, "B"), (80, "B+"), (90, "A")])
def test_grade_for_score(score, grade):
    assert grade_for(score) == grade


def test_grade_matches_render_and_pdf_when_score_displayed():
    from app.fleetscore.pdfreport.models import grade_for as pdf_grade_fn

    for label, rows in [("MID", ROWS_MID), ("FULL", ROWS_FULL)]:
        valid = validate_rows(rows)
        s = score_from_rows(valid)

        if s is not None and s != 0:
            render = _render(valid, s)
            if render["score"] is not None:
                assert pdf_grade_fn(render["score"]) == grade_for(render["score"])

        pages = _pdf_text(valid)
        cover_text = pages[0]
        assert "Grade %s" % grade_for(s) in cover_text, f"{label}: grade missing from PDF cover"


# ---------------------------------------------------------------------------
# 5. Malformed rows degrade gracefully
# ---------------------------------------------------------------------------

def test_malformed_rows_degrade_gracefully():
    raw = [None, 42,
           {"title": "DMARC", "value": "ten", "max": 35},
           {"title": "unknown-indicator", "value": 5, "max": 5},
           {"title": "SPF", "value": -5, "max": 25, "status": "negative"},
           {"title": "DNSSEC", "value": 0, "max": 10}]

    valid, corrected = _corrected(raw)
    assert {r["title"] for r in valid} == {"SPF", "DNSSEC"}
    assert corrected == 0

    pages = _pdf_text(valid)
    text = "".join(pages)
    assert "0 of 100" in text
    assert "Grade F" in pages[0]


def test_duplicate_rows_dropped():
    from app.fleetscore.pdfreport.models import validate_rows, score_from_rows

    raw = [dict(r) for r in ROWS_MID] + [
        {"title": "DMARC", "value": 35, "max": 35, "status": "inflation attempt"}]
    valid = validate_rows(raw)
    dm_count = sum(1 for r in valid if r["title"] == "DMARC")
    assert dm_count == 1, f"expected 1 DMARC, got {dm_count}"


# ---------------------------------------------------------------------------
# 6. Projection clamping with lying claims
# ---------------------------------------------------------------------------

def test_projection_clamping_with_lying_claim():
    from app.fleetscore.pdfreport.models import validate_rows, score_from_rows
    from app.cyber2027_scoring_preview import render_subscore
    import tempfile, os

    raw, claimed = [dict(r) for r in ROWS_MID], 95
    valid, corrected = _corrected(raw)
    assert corrected == 40

    pages = _pdf_text(raw, score=claimed)
    text = "".join(pages)
    assert "40 of 100" in text, "PDF must correct the lie to 40"
    assert "95" not in text.replace("FSA-", ""), "PDF must not display the claimed 95"

    render = _render(valid, int(corrected))
    assert render["score"] == int(corrected) == 40
    assert render["display"] == "40"

    tmp = tempfile.mkdtemp()
    env_var = os.environ.get("SCORE_DB")
    os.environ["SCORE_DB"] = os.path.join(tmp, "score.db")
    try:
        from app.fleetscore.pdfreport.snapshots import store_snapshot, load_snapshot
        token = store_snapshot("test-fixture-carrier.com", raw, claimed, "testreceipt")
        loaded = load_snapshot(token)
        assert loaded is not None
        assert loaded["score"] == corrected, f"store must correct 95 -> {corrected}, got {loaded['score']}"
    finally:
        if env_var is not None:
            os.environ["SCORE_DB"] = env_var
        else:
            del os.environ["SCORE_DB"]


# ---------------------------------------------------------------------------
# 7. Render layer: score always equals sum of its own rows
# ---------------------------------------------------------------------------

def test_render_score_equals_sum_of_rows():
    from app.cyber2027_scoring_preview import AMBIGUOUS, MISSING, STRONG

    payloads = list(demonstration()["scenarios"].values())
    payloads.append(render_subscore(score_headers(STRONG, complete_https_html=True)))
    payloads.append(render_subscore(score_headers(MISSING, complete_https_html=True)))
    payloads.append(render_subscore(score_headers(AMBIGUOUS, complete_https_html=True)))
    payloads.append(render_subscore(score_headers(None)))

    for p in payloads:
        points = [r["points"] for r in p["rows"] if r["points"] is not None]
        if p["score"] is not None:
            assert p["display"] == str(p["score"])
            assert p["score"] == sum(points), p["label"]
        else:
            assert p["display"] == "\u2014" and p["score"] is None


# ---------------------------------------------------------------------------
# 8. HTML/PDF surface consistency (six-indicator score)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rows", [ROWS_MID, ROWS_FULL])
def test_html_pdf_score_consistency(rows):
    from app.fleetscore.pdfreport.models import grade_for as pdf_grade_fn

    valid = validate_rows(rows)
    s = score_from_rows(valid)

    if s is not None and s != 0:
        render = _render(valid, s)
        if render["score"] is not None:
            assert render["score"] == s
            assert pdf_grade_fn(render["score"]) == grade_for(render["score"])

    pages = _pdf_text(valid)
    cover, exec_page = pages[0], pages[1]
    grade = grade_for(s)
    assert "Grade %s" % grade in cover
    assert "%d of 100" % s in exec_page
    assert "(grade %s)" % grade in exec_page
    assert "%d / 100" % s in exec_page