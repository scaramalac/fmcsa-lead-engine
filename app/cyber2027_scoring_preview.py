"""Feature-flagged private preview of the web-security header subscore (fleet scoring).

Pure rendering layer over app.fleet_scoring: converts a report into display-ready
values with one rule applied everywhere — a null is never a zero, never a pass;
unavailable or review-needing evidence renders as an em dash plus the reason.
The same row-building logic feeds HTML, plaintext and any future PDF renderer so
values can never diverge across formats. Synthetic demonstration fixtures only —
no evidence collection exists yet and nothing here accepts input data.
"""
from app.fleet_scoring import overall, score_headers

EMDASH = "\u2014"
SUBSCORE_LABEL = "Web security · HTTP headers"
SUBSCORE_CAVEAT = "narrow indicator — selected response markers only, not a complete web security assessment"

# synthetic demonstration fixtures (item 5): strong, missing, ambiguous, unavailable
STRONG = [
    ("Strict-Transport-Security", "max-age=63072000; includeSubDomains; preload"),
    ("Content-Security-Policy", "default-src 'none'; script-src 'self'; object-src 'none'; frame-ancestors 'self'"),
    ("X-Frame-Options", "DENY"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
]
MISSING = [
    ("X-Content-Type-Options", "nosniff"),
]
AMBIGUOUS = [
    ("Strict-Transport-Security", "max-age=31536000"),
    ("Content-Security-Policy", "script-src 'self' https://cdn.example.invalid 'nonce-abc123'"),
    ("X-Frame-Options", "SAMEORIGIN"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
]


def render_rows(report):
    """Display-ready indicator rows: value-or-emdash plus the machine reason.
    Shared across every output format — HTML, text, PDF — so values cannot diverge."""
    rows = []
    for row in report.get("all", []):
        value = row.get("value")
        rows.append({
            "id": row.get("id", ""),
            "title": row.get("title", ""),
            "display": str(value) if isinstance(value, int) else EMDASH,
            "points": value if isinstance(value, int) else None,
            "max": row.get("max", 0),
            "reason": row.get("status", ""),
            "decided": isinstance(value, int),
        })
    return rows


def render_subscore(report):
    """The subscore card payload. A null score renders as an em dash with the
    coverage explanation — never zero, never a pass, never a complete-score claim."""
    score = report.get("score")
    coverage = report.get("coverage_pct", 0)
    if isinstance(score, int):
        display = str(score)
        reason = "all indicators decided"
    elif coverage == 0:
        display = EMDASH
        reason = "evidence unavailable or rejected — no decidable indicators"
    else:
        display = EMDASH
        reason = "coverage %d/100 — indicators needing review withhold the subscore" % coverage
    return {
        "label": SUBSCORE_LABEL,
        "caveat": SUBSCORE_CAVEAT,
        "display": display,
        "score": score if isinstance(score, int) else None,
        "coverage_pct": coverage,
        "reason": reason,
        "rows": render_rows(report),
    }


def demonstration():
    """The synthetic preview payload: four evidence scenarios plus a blocked overall.
    Everything is computed through the real module — what you see is what real
    evidence would render, with synthetic inputs."""
    scenarios = {
        "strong": render_subscore(score_headers(STRONG, complete_https_html=True)),
        "missing": render_subscore(score_headers(MISSING, complete_https_html=True)),
        "ambiguous": render_subscore(score_headers(AMBIGUOUS, complete_https_html=True)),
        "unavailable": render_subscore(score_headers(None)),
    }
    blocked = overall({"web_security": scenarios["strong"] and {"score": scenarios["strong"]["score"], "scope": "web_headers", "complete": True, "coverage_pct": 100} if scenarios["strong"]["score"] is not None else {}})
    return {
        "preview": True,
        "synthetic": True,
        "scenarios": scenarios,
        "overall_demo": {
            "display": EMDASH if blocked["score"] is None else str(blocked["score"]),
            "score": blocked["score"],
            "pending": blocked["pending"],
            "coverage_pct": blocked["coverage_pct"],
            "reason": "overall withheld — %d of 6 categories pending (only completed, separately supported assessments count)" % len(blocked["pending"]),
        },
    }
