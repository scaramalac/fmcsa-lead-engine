"""HTML/PDF score consistency proof — lane n1-13 (verify-only, OC-13).

Proves the render layer (app.cyber2027_scoring_preview) and the PDF engine
(app.fleetscore.pdfreport) cannot diverge on scores/grades for the same inputs,
and that inconsistent snapshots (score != sum of rows) are corrected to the
identical value at the store and at both render surfaces.

Probes the edge cases the lane names: fractional rows, duplicate rows,
zero-max rows.

Report-only lane: divergences discovered while probing are documented in
docs/coordination/findings/n1-consistency-OC13.md — nothing is fixed here.
Synthetic fixtures only.
"""
import io

import pytest
from pypdf import PdfReader

# ---------------- synthetic fixtures (six public-policy indicators) ----------------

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
    """The render layer's payload for a report carrying these rows/score."""
    from app.cyber2027_scoring_preview import render_subscore
    return render_subscore({"score": score, "coverage_pct": coverage, "all": rows})


def _corrected(rows):
    """The authoritative correction applied at store AND at PDF render."""
    from app.fleetscore.pdfreport.models import validate_rows, score_from_rows
    valid = validate_rows(rows)
    return valid, score_from_rows(valid)


def _store_score(rows, claimed, tmp_path, monkeypatch):
    """store_snapshot recomputes the score; return what actually lands in the DB."""
    monkeypatch.setenv("SCORE_DB", str(tmp_path / "score.db"))
    from app.fleetscore.pdfreport.snapshots import store_snapshot, load_snapshot
    token = store_snapshot("test-fixture-carrier.com", rows, claimed, "testreceipt")
    loaded = load_snapshot(token)
    assert loaded is not None
    return loaded["score"]


# ---------------- 1. same inputs -> identical scores/grades across surfaces ----------------

@pytest.mark.parametrize("rows", [ROWS_ZERO, ROWS_MID, ROWS_FULL])
def test_render_layer_and_pdf_show_identical_score_and_grade(rows):
    """Same rows in: the render layer's score display and the PDF's cover/exec
    grade must be the same numbers — one score, one grade, both surfaces."""
    from app.fleetscore.pdfreport.models import grade_for
    score = sum(r["value"] for r in rows)
    render = _render(rows, score)
    assert render["score"] == score and render["display"] == str(score)

    pages = _pdf_text(rows)
    cover, exec_page = pages[0], pages[1]
    # the grade printed by the PDF is grade_for of the exact score the render layer shows
    grade = grade_for(render["score"])
    assert "Grade %s" % grade in cover
    assert "%d of 100" % score in exec_page
    assert "%d / 100" % score in exec_page          # hero gauge number
    assert "(grade %s)" % grade in exec_page


def test_render_layer_and_pdf_show_identical_row_points():
    """Per-row points displayed by the render layer are exactly the numbers the
    PDF scorecard prints — no row can carry different points on the two surfaces."""
    report = {"score": 40, "coverage_pct": 100, "all": ROWS_MID}
    from app.cyber2027_scoring_preview import render_rows
    render_points = [r["points"] for r in render_rows(report)]
    assert render_points == [r["value"] for r in ROWS_MID]

    pages = _pdf_text(ROWS_MID)
    scorecard = pages[2]
    for row in ROWS_MID:
        assert "%d / %d" % (row["value"], row["max"]) in scorecard, row["title"]


# ---------------- 2. inconsistent snapshots corrected identically everywhere ----------------

def test_lying_score_corrected_identically_at_store_and_both_surfaces(tmp_path, monkeypatch):
    """score 95 claimed, rows sum to 40: the store, the PDF engine and the render
    layer (fed the corrected report) must all carry 40 and grade D — the lie
    never reaches any surface."""
    from app.fleetscore.pdfreport.models import grade_for
    raw, claimed = [dict(r) for r in ROWS_MID], 95
    valid, corrected = _corrected(raw)
    assert corrected == 40

    stored = _store_score(raw, claimed, tmp_path, monkeypatch)
    assert stored == corrected

    pages = _pdf_text(raw, score=claimed)          # engine receives the lie
    cover, exec_page = pages[0], pages[1]
    assert "40 of 100" in exec_page and "40 / 100" in exec_page
    assert "Grade %s" % grade_for(corrected) in cover
    assert "95" not in "".join(pages).replace("FSA-", "")

    # render layer fed the corrected report carries the same number (as int —
    # the source pipeline's type; the float gate is characterized in the
    # fractional probe below and documented in the findings file)
    render = _render(valid, int(corrected))
    assert render["score"] == int(corrected) == int(stored)
    assert render["display"] == "40"
    # characterization: the store's exact float type (40.0, even for whole
    # numbers) is withheld by the render layer's int-only gate — divergence
    # documented in docs/coordination/findings/n1-consistency-OC13.md
    assert _render(valid, stored)["score"] is None


def test_duplicate_rows_corrected_identically_at_store_and_both_surfaces(tmp_path, monkeypatch):
    """A duplicate row attempting to inflate the score is deduped to the same
    corrected value at the store and at the PDF engine; the render layer fed the
    corrected rows shows that same value."""
    from app.fleetscore.pdfreport.models import grade_for
    raw = [dict(r) for r in ROWS_MID] + [
        {"title": "DMARC", "value": 35, "max": 35, "status": "inflation attempt"}]
    claimed = sum(r["value"] for r in raw)        # 75 with the duplicate counted
    valid, corrected = _corrected(raw)
    assert corrected == 40 and len(valid) == 6

    stored = _store_score(raw, claimed, tmp_path, monkeypatch)
    assert stored == corrected == 40

    pages = _pdf_text(raw, score=claimed)
    text = "".join(pages)
    assert "40 of 100" in text
    # the lie would render as "75 of 100" / grade B; projections legitimately
    # print "75 / 100" as a cumulative value, so check the score/grade phrasing
    assert "75 of 100" not in text
    assert "Grade B" not in pages[0]
    assert "Grade %s" % grade_for(corrected) in pages[0]

    assert _render(valid, int(corrected))["score"] == int(stored)


def test_zero_max_rows_corrected_identically_both_row_orders(tmp_path, monkeypatch):
    """A max=0 row is dropped by the same correction at store and engine, in both
    row orders — the two surfaces never disagree with each other."""
    zero = {"title": "SPF", "value": 5, "max": 0, "status": "malformed"}
    valid_row_first = [dict(r) for r in ROWS_MID] + [dict(zero)]
    zero_first = [dict(zero)] + [dict(r) for r in ROWS_MID]

    for raw, expected in ((valid_row_first, 40), (zero_first, 20)):
        valid, corrected = _corrected(raw)
        assert corrected == expected
        stored = _store_score(raw, sum(r["value"] for r in raw), tmp_path, monkeypatch)
        assert stored == corrected
        pages = _pdf_text(raw, score=999)          # even a lying claim cannot drift
        assert "%d of 100" % expected in "".join(pages)
        assert "999" not in "".join(pages).replace("FSA-", "")


def test_malformed_rows_corrected_identically_at_store_and_engine(tmp_path, monkeypatch):
    """Non-dict rows, unknown titles, non-numeric and negative values: both the
    store and the engine degrade to the same honest row set and score."""
    raw = [None, 42,
           {"title": "DMARC", "value": "ten", "max": 35},
           {"title": "unknown-indicator", "value": 5, "max": 5},
           {"title": "SPF", "value": -5, "max": 25, "status": "negative"},
           {"title": "DNSSEC", "value": 0, "max": 10}]
    valid, corrected = _corrected(raw)
    assert corrected == 0 and {r["title"] for r in valid} == {"SPF", "DNSSEC"}

    stored = _store_score(raw, 95, tmp_path, monkeypatch)
    assert stored == corrected == 0

    pages = _pdf_text(raw, score=95)
    text = "".join(pages)
    assert "0 of 100" in text
    assert "Grade F" in pages[0] and "95" not in text.replace("FSA-", "")


# ---------------- 3. edge-case probes (behavior recorded, divergences in findings) ----------------

def test_fractional_rows_probe_store_and_pdf(tmp_path, monkeypatch):
    """Fractional rows: store and engine agree on the exact float; the PDF renders
    a deterministic int display and the correct grade. The render layer's
    non-int gate (em dash) for the same float is characterized here and
    documented as a cross-surface divergence in the findings file — report-only."""
    from app.fleetscore.pdfreport.models import grade_for
    rows = [dict(r) for r in ROWS_MID]
    rows[0]["value"] = 10.5                      # DMARC 10.5 -> total 40.5
    corrected = sum(r["value"] for r in rows)
    assert corrected == 40.5

    stored = _store_score(rows, 95, tmp_path, monkeypatch)
    assert stored == 40.5                       # store keeps the exact float

    pages = _pdf_text(rows, score=95)
    text = "".join(pages)
    assert "40 of 100" in text and "40 / 100" in text   # int(round)/int display
    assert "Grade %s" % grade_for(40.5) in pages[0]     # grade from the exact float
    assert "95" not in text.replace("FSA-", "")

    render = _render(rows, corrected)
    # current render-layer behavior for a non-int score: withheld em dash, not a number
    assert render["score"] is None and render["display"] == "\u2014"


def test_render_layer_score_always_equals_sum_of_its_own_rows():
    """The render layer never displays a score that disagrees with the rows it is
    displaying: a numeric display implies score == sum(row points); a null score
    implies an em dash, never a number."""
    from app.cyber2027_scoring_preview import (
        AMBIGUOUS, MISSING, STRONG, demonstration, render_subscore)
    from app.fleet_scoring import score_headers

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


@pytest.mark.parametrize("score,grade", [(34, "F"), (35, "D"), (89, "B+"), (90, "A")])
def test_grade_always_matches_corrected_score_on_both_surfaces(score, grade):
    """Grade bands: the grade the PDF prints is grade_for of exactly the score
    the render layer displays, at every band boundary — grade can never drift
    away from the score on either surface."""
    from app.fleetscore.pdfreport.models import grade_for
    assert grade_for(score) == grade
    rows = [
        {"title": "DMARC", "value": min(35, score), "max": 35, "status": "x"},
        {"title": "SPF", "value": min(25, max(0, score - 35)), "max": 25, "status": "x"},
        {"title": "DNSSEC", "value": min(10, max(0, score - 60)), "max": 10, "status": "x"},
        {"title": "MTA-STS", "value": min(10, max(0, score - 70)), "max": 10, "status": "x"},
        {"title": "TLS reporting", "value": min(10, max(0, score - 80)), "max": 10, "status": "x"},
        {"title": "Certificate policy", "value": min(10, max(0, score - 90)), "max": 10, "status": "x"},
    ]
    assert sum(r["value"] for r in rows) == score

    render = _render(rows, score)
    assert render["score"] == score and grade_for(render["score"]) == grade

    pages = _pdf_text(rows)
    assert "Grade %s" % grade in pages[0]
    assert "%d of 100" % score in pages[1]
    assert "(grade %s)" % grade in pages[1]
