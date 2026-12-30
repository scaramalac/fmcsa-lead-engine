"""Offline Fleet header indicators and publication policy, Python 3.10+.

Adapted from Security-Header-Analyzer by Soumit Santra (MIT).
See third_party/Security-Header-Analyzer-LICENSE.txt and README.md.
This module accepts trusted evidence only. No network, files, or logging.
"""
from collections.abc import Mapping
import re

VERSION = "fleet-headers-1.0"
WEIGHTS = {
    "email_security": 30, "domain_dns": 20, "web_security": 20,
    "brand_protection": 15, "infrastructure": 10, "compliance_signals": 5,
}
# Title and maximum points. These are independent of the overall category weights.
INDICATORS = {
    "hsts": ("HTTPS policy duration", 25),
    "script": ("CSP script source baseline", 20),
    "object": ("CSP embedded objects disabled", 10),
    "framing": ("Framing limited to this site or disabled", 20),
    "mime": ("MIME type enforcement", 15),
    "referrer": ("Explicit referrer policy", 10),
}
CSP = "content-security-policy"
HSTS = "strict-transport-security"
FRAME = "x-frame-options"
MIME = "x-content-type-options"
REF = "referrer-policy"
SELECTED = {CSP, HSTS, FRAME, MIME, REF}
POLICIES = {"no-referrer", "same-origin", "strict-origin", "strict-origin-when-cross-origin"}
KNOWN_POLICIES = POLICIES | {"origin", "no-referrer-when-downgrade", "origin-when-cross-origin", "unsafe-url"}


# Adapted from upstream parse_csp, analyzer.py lines 1177-1183. Normalize directive
# names. The caller marks duplicates and multiple policies for review.
def parse_csp(value):
    directives = {}
    for part in value.split(";"):
        tokens = part.strip().split()
        if tokens:
            key = tokens[0].lower()
            if key in directives:
                return None
            directives[key] = [token.lower() for token in tokens[1:]]
    return directives


def _select(pairs):
    """Keep selected headers only. Represent repeats with None, absence by a missing key."""
    if isinstance(pairs, (bytes, str, bytearray)):
        raise ValueError('invalid evidence type')
    if isinstance(pairs, Mapping):
        pairs = pairs.items()
    chosen = {}
    for i, pair in enumerate(pairs):
        if i >= 256 or not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("invalid evidence")
        name, value = pair
        if (not isinstance(name, str) or len(name) > 128
                or not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", name)):
            raise ValueError("invalid header name")
        key = name.lower()
        if key not in SELECTED:
            continue
        if not isinstance(value, str) or len(value) > 16384 or not value.isascii():
            raise ValueError("invalid selected field")
        if any(ord(c) < 32 and c != "\t" or ord(c) == 127 for c in value):
            raise ValueError("control character")
        chosen[key] = None if key in chosen else value.strip()
    return chosen


def _hsts(value):
    # Upstream analyze_hsts uses 31,536,000 seconds. Treat a zero lifetime as disabled.
    if value is None or "," in value:
        return None, "Review multiple transport policies"
    if not value:
        return 0, "No transport policy observed"
    ages = []
    seen = set()
    for segment in value.lower().split(";"):
        segment = segment.strip()
        if not segment:
            continue
        key = segment.split("=", 1)[0].strip()
        if key in seen:
            return None, "Review repeated transport directive"
        seen.add(key)
        if key == "max-age":
            match = re.fullmatch(r'max-age\s*=\s*(?:"([0-9]{1,12})"|([0-9]{1,12}))', segment)
            if not match:
                return None, "Review transport policy duration"
            ages.append(int(match[1] or match[2]))
        elif segment not in {"includesubdomains", "preload"}:
            return None, "Review custom transport directive"
    if not ages or ages[0] == 0:
        return 0, "No positive duration observed"
    if ages[0] < 31536000:
        return 12, "Positive duration below one year"
    return 25, "At least one year"


def _csp_sources(policy, name):
    if policy is None:
        return None, "Review policy combination"
    tokens = policy.get(name, policy.get("default-src"))
    if tokens is None:
        return 0, "No enforced source rule observed"
    if name == "object-src":
        if tokens == ["'none'"]:
            return 10, "Object sources explicitly disabled"
        return 0, "Explicit deny-all marker absent"
    if "script-src-elem" in policy or "script-src-attr" in policy:
        return None, "Review script-specific overrides"
    if tokens in (["'none'"], ["'self'"]):
        return 20, "Simple same-origin or closed rule"
    if tokens in (["*"], ["https:"], ["http:"]):
        return 0, "Broad script source rule"
    return None, "Review custom script policy"


def _framing(policy, xfo):
    if policy is None:
        return None, "Review policy combination"
    if "frame-ancestors" in policy:
        tokens = policy["frame-ancestors"]
        if tokens in (["'none'"], ["'self'"]):
            return 20, "Enforced framing restriction"
        if tokens in (["*"], ["https:"], ["http:"]):
            return 0, "Broad framing rule"
        return None, "Review custom framing rule"
    if xfo is None or "," in xfo:
        return None, "Review multiple framing values"
    if xfo.lower() in {"deny", "sameorigin"}:
        return 20, "Explicit framing restriction"
    return 0, "No recognized framing restriction"


def _mime(value):
    if value is None or "," in value:
        return None, "Review multiple content type values"
    if value.lower() == "nosniff":
        return 15, "Explicit nosniff"
    return 0, "No nosniff marker observed"


def _referrer(value):
    # Extends upstream analyze_referrer_policy with two stricter policies and fallbacks.
    if value is None:
        return None, "Review repeated referrer headers"
    if not value:
        return 0, "No explicit policy observed"
    for token in reversed(value.lower().split(",")):
        token = token.strip()
        if token in KNOWN_POLICIES:
            if token in POLICIES:
                return 10, "Explicit restrictive policy"
            return 0, "Outside the selected baseline"
    return None, "Review unrecognized referrer policy"


def _report(readings, reason="Evidence unavailable"):
    rows = []
    for key, (title, maximum) in INDICATORS.items():
        value, status = readings.get(key, (None, reason))
        rows.append(dict(id=key, title=title, value=value, max=maximum, status=status))
    coverage = sum(row["max"] for row in rows if row["value"] is not None)
    return dict(method=VERSION, scope="web_headers", coverage_pct=coverage,
                score=sum(row["value"] for row in rows) if coverage == 100 else None,
                all=rows)


def score_headers(headers=None, *, complete_https_html=False):
    """Score one trusted, complete HTTPS HTML response header snapshot only.

    Prefer ordered, duplicate-preserving pairs. A mapping asserts unique field names.
    Do not set the keyword after an error, when headers were omitted, or from browser input.
    """
    if complete_https_html is not True or headers is None:
        return _report({})
    try:
        h = _select(headers)
    except (TypeError, ValueError):
        return _report({}, "Evidence rejected")
    raw = h.get(CSP, "")
    policy = None if raw is None or "," in raw else parse_csp(raw)
    return _report({
        "hsts": _hsts(h.get(HSTS, "")),
        "script": _csp_sources(policy, "script-src"),
        "object": _csp_sources(policy, "object-src"),
        "framing": _framing(policy, h.get(FRAME, "")),
        "mime": _mime(h.get(MIME, "")),
        "referrer": _referrer(h.get(REF, "")),
    })


def overall(categories):
    """Combine only six independently completed, operator-approved assessments.

    A raw header report and the v2 policy subtotal are not category assessments.
    The caller owns provenance and authorization. Never bind these arguments to a form.
    """
    if not isinstance(categories, Mapping) or set(categories) - set(WEIGHTS):
        raise ValueError("expected canonical category names")
    pending = []
    total = 0
    for key, weight in WEIGHTS.items():
        record = categories.get(key)
        if not isinstance(record, Mapping):
            pending.append(key)
            continue
        value = record.get("score")
        if (record.get("scope") != key or record.get("complete") is not True
                or record.get("coverage_pct") != 100 or type(value) is not int
                or not 0 <= value <= 100):
            pending.append(key)
            continue
        total += weight * value
    return dict(method="fleet-overall-draft-1.0", scope="overall", pending=pending,
                coverage_pct=100 - sum(WEIGHTS[key] for key in pending),
                score=None if pending else (total + 50) // 100)


def score_saved_results(rows, *, complete_https_html=False):
    """Read already-held analyzer 'results' rows offline, excluding any upstream grades.

    The operator must separately attest the complete HTML/HTTPS context, including
    absence of collapsed duplicate fields. Discard everything except header and value.
    """
    if complete_https_html is not True or not isinstance(rows, list) or len(rows) > 128:
        return _report({})
    fields = {}
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("header"), str):
            return _report({}, "Invalid report structure")
        name = row["header"].lower()
        if name not in SELECTED:
            continue
        value = row.get("value")
        if name in fields or not isinstance(value, str):
            return _report({}, "Review incomplete or repeated evidence")
        fields[name] = value
    if set(fields) != SELECTED:
        return _report({}, "Missing analyzer rows")
    return score_headers(fields, complete_https_html=True)
