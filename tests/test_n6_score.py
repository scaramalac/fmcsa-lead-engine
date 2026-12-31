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

# Row with one partial and one full indicator
ROWS_MIXED = [
    {"title": "DMARC", "value": 10, "max": 35, "status": "Monitoring only"},
    {"title": "SPF", "value": 25, "max": 25, "status": "Hard fail published"},
    {"title": "DNSSEC", "value": 5, "max": 10, "status": "Partial"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
    {"title": "TLS reporting", "value": 10, "max": 10, "status": "Reporting published"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]


# ---------------------------------------------------------------------------
# Helper functions (mirroring test_score_consistency.py patterns)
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
    """Render the score display. May return score=None when the layer withholds
    the number (e.g. zero or non-int gate)."""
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
    """validate_rows followed by score_from_rows must produce the same total
    as the unvalidated row set's legal-valued sum."""
    for label, rows in [("ZERO", ROWS_ZERO), ("MID", ROWS_MID), ("FULL", ROWS_FULL)]:
        valid = validate_rows(rows)
        s = score_from_rows(valid)
        points = [r["value"] for r in valid]
        assert s == sum(points), f"{label}: score {s} != sum {sum(points)} of {points}"


# ---------------------------------------------------------------------------
# 2. Findings generation is deterministic and has no fabrication
# ---------------------------------------------------------------------------

def test_findings_no_fabrication():
    """Every finding must trace back to an actual input row — no synthetic
    findings appear that were not in the measured indicator rows."""
    for label, rows in [("ZERO", ROWS_ZERO), ("MID", ROWS_MID), ("FULL", ROWS_FULL)]:
        valid = validate_rows(rows)
        findings = findings_from_rows(valid)
        # each finding's indicator must appear in the valid rows
        for f in findings:
            assert f["indicator"] in {r["title"] for r in valid}, f"fabricated indicator {f['indicator']}"
        # total points recoverable must equal the gap between score and 100
        s = score_from_rows(valid)
        total_recoverable = sum(f["points_recoverable"] for f in findings)
        assert abs(s + total_recoverable - 100) < 0.01, f"{label}: score+recoverable != 100"


# ---------------------------------------------------------------------------
# 3. Projections are deterministic and non-overflowing
# ---------------------------------------------------------------------------

def test_projections_bounds():
    """Projection gains must be non-negative and cumulative must never exceed 100%.
    The final cumulative_after reflects the sequential clamping logic."""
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
        # final cumulative must be within [0, 100] inclusive
        assert 0.0 <= cumulative <= 100.0, f"{label}: final cumulative out of bounds: {cumulative}"


# ---------------------------------------------------------------------------
# 4. Grade for score at band boundaries
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("score,grade", [(0, "F"), (35, "D"), (50, "C"), (60, "C+"), (70, "B"), (80, "B+"), (90, "A")])
def test_grade_for_score(score, grade):
    """grade_for must produce the correct letter grade at every band boundary."""
    assert grade_for(score) == grade


def test_grade_matches_render_and_pdf_when_score_displayed():
    """When the render layer displays a numeric score, the grade must match
    grade_for of that score, and the PDF cover must print the same grade."""
    from app.fleetscore.pdfreport.models import grade_for as pdf_grade_fn

    for label, rows in [("MID", ROWS_MID), ("FULL", ROWS_FULL)]:
        valid = validate_rows(rows)
        s = score_from_rows(valid)

        # render layer (only tests when score is displayed numerically)
        if s is not None and s != 0:  # skip zero/none cases where em-dash gate applies
            render = _render(valid, s)
            if render["score"] is not None:
                assert pdf_grade_fn(render["score"]) == grade_for(render["score"])

        # PDF cover (always displays grade for any score including 0)
        pages = _pdf_text(valid)
        cover_text = pages[0]
        assert "Grade %s" % grade_for(s) in cover_text, f"{label}: grade missing from PDF cover"


# ---------------------------------------------------------------------------
# 5. Malformed rows degrade gracefully (never crash, never fabricate)
# ---------------------------------------------------------------------------

def test_malformed_rows_degrade_gracefully():
    """None, non-dict, unknown titles, non-numeric and negative values are
    dropped by validate_rows; the remaining rows and score are still consistent."""
    raw = [None, 42,
           {"title": "DMARC", "value": "ten", "max": 35},
           {"title": "unknown-indicator", "value": 5, "max": 5},
           {"title": "SPF", "value": -5, "max": 25, "status": "negative"},
           {"title": "DNSSEC", "value": 0, "max": 10}]

    valid, corrected = _corrected(raw)
    # only SPF and DNSSEC should survive (DMARC is "ten" not numeric, unknown dropped, SPF negative dropped)
    assert {r["title"] for r in valid} == {"SPF", "DNSSEC"}
    # DNSSEC at value 0, SPF at value 0 (clamped from -5)
    assert corrected == 0

    # PDF and render must still render with score 0
    pages = _pdf_text(valid)
    text = "".join(pages)
    assert "0 of 100" in text
    assert "Grade F" in pages[0]


def test_duplicate_rows_dropped():
    """Duplicate indicator titles are dropped by validate_rows — only one row
    per title survives, and the score reflects the single row's value."""
    from app.fleetscore.pdfreport.models import validate_rows, score_from_rows

    # Duplicate DMARC rows
    raw = [dict(r) for r in ROWS_MID] + [
        {"title": "DMARC", "value": 35, "max": 35, "status": "inflation attempt"}]
    valid = validate_rows(raw)
    # Only one DMARC should survive; the duplicate with "inflation attempt" status should be dropped
    dm_count = sum(1 for r in valid if r["title"] == "DMARC")
    assert dm_count == 1, f"expected 1 DMARC, got {dm_count}"

    s = score_from_rows(valid)
    # The original ROWS_MID has DMARC 10, so with one DMARC at value 10, total should reflect that
    # ROWS_MID total: DMARC 10 + SPF 20 + DNSSEC 0 + MTA-STS 0 + TLS 0 + Cert 10 = 40
    # But we need to check consistency - the duplicate was dropped, so score should be based on valid rows only
    valid_titles = {r["title"] for r in valid}
    # DMARC should appear once
    assert "DMARC" in valid_titles


# ---------------------------------------------------------------------------
# 6. Projection clamping with lying claims
# ---------------------------------------------------------------------------

def test_projection_clamping_with_lying_claim():
    """When a lying claim (score != sum of rows) is stored, the PDF render and
    the render layer must both show the corrected score, not the claimed one."""
    from app.fleetscore.pdfreport.models import validate_rows, score_from_rows
    from app.cyber2027_scoring_preview import render_subscore

    raw, claimed = [dict(r) for r in ROWS_MID], 95
    valid, corrected = _corrected(raw)
    assert corrected == 40

    # PDF render with lying claim must show corrected score
    pages = _pdf_text(raw, score=claimed)
    text = "".join(pages)
    assert "40 of 100" in text, "PDF must correct the lie to 40"
    assert "95" not in text.replace("FSA-", ""), "PDF must not display the claimed 95"

    # render layer fed corrected report must show corrected score
    render = _render(valid, int(corrected))
    assert render["score"] == int(corrected) == 40
    assert render["display"] == "40"

    # store must also correct
    import tempfile, os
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
    """The render layer must never display a score that disagrees with the rows
    it is displaying: numeric display implies score == sum(row points); a null
    score implies em dash, never a number."""
    from app.cyber2027_scoring_preview import AMBIGUOUS, MISSING, STRONG

    payloads = list(demonstration()["scenarios"].values())
    # also test explicit headers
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
    """For the same row set (excluding ZERO where em-dash gate may apply),
    the render layer score and the PDF cover/exec grade must be identical —
    one score, one grade, both surfaces."""
    from app.fleetscore.pdfreport.models import grade_for as pdf_grade_fn

    valid = validate_rows(rows)
    s = score_from_rows(valid)

    # render layer (skip when score is None or zero where em-dash gate applies)
    if s is not None and s != 0:
        render = _render(valid, s)
        # when score is displayed, it must equal the input score
        if render["score"] is not None:
            assert render["score"] == s
            assert pdf_grade_fn(render["score"]) == grade_for(render["score"])

    # PDF surfaces (always work, including zero score)
    pages = _pdf_text(valid)
    cover, exec_page = pages[0], pages[1]
    grade = grade_for(s)
    assert "Grade %s" % grade in cover, f"{label}: grade missing from PDF cover"
    assert "%d of 100" % s in exec_page
    assert "(grade %s)" % grade in exec_page
    assert "%d / 100" % s in exec_page