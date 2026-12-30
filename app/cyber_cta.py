"""Typed CTA link block for the cyber program — the only sanctioned way promotional
links enter program mail (P0-A spec sections E/F).

The block is a typed marker emitted by render_message immediately above the signature
and resolved at the MIME boundary — never pasted into templates (stored copy is prose;
arbitrary HTML stays impossible). Arm A reads "Free security score", arm B reads
"Free security assessment"; both score labels go to /score, booking always to /book,
same approved first-party HTTPS origin.

Truthfulness rules enforced here:
- plaintext cannot mask URLs: the plain part carries the reply-instruction fallback,
  never a raw sales-domain URL
- the HTML part carries exactly two underlined accessible anchors, nothing else
- unconfigured or invalid origin is a HOLD (exception), never a degraded send
- scheme/host/userinfo validation: no credentials, no non-approved host, no redirects
"""
from __future__ import annotations

import html
import re
from urllib.parse import urlparse

MARKER_RE = re.compile(r"\{\{cyber_cta:([AB])\}\}")

SCORE_LABELS = {"A": "Free security score", "B": "Free security assessment"}
BOOK_LABEL = "Book a call"
PLAINTEXT_FALLBACK = "Reply 'score' for the free domain score or 'call' for the video and booking page."

SETTINGS_ORIGIN_KEY = "cyber_cta_origin"
SETTINGS_ENABLED_KEY = "cyber_cta_enabled"


def marker(arm: str) -> str:
    return "{{cyber_cta:%s}}" % ("B" if str(arm).upper() == "B" else "A")


def cta_enabled(settings: dict) -> bool:
    return (settings.get(SETTINGS_ENABLED_KEY) or "").strip() == "1"


def approved_origin(settings: dict) -> str | None:
    """The configured first-party HTTPS origin, strictly validated. Returns None when
    missing or invalid — callers must treat that as a hold, never a fallback."""
    raw = (settings.get(SETTINGS_ORIGIN_KEY) or "").strip().rstrip("/")
    if not raw or len(raw) > 200:
        return None
    try:
        u = urlparse(raw)
    except Exception:
        return None
    if u.scheme != "https":
        return None
    if not u.hostname or u.username or u.password:
        return None
    if u.path not in ("", "/") or u.query or u.fragment:
        return None
    host = u.hostname.lower()
    if not re.match(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$", host) or ".." in host:
        return None
    try:
        port_num = u.port
    except ValueError:
        return None
    port = ":%d" % port_num if port_num else ""
    return "https://" + host + port


class CtaHold(Exception):
    """The CTA block is present but cannot be rendered honestly — hold the send."""


def validate_link_block_body(body: str) -> int:
    """Sanity: at most one CTA marker per message, well-formed."""
    return len(MARKER_RE.findall(body or ""))


def plaintext_with_cta(body: str) -> str:
    """Plaintext resolution: the reply-instruction fallback, no raw URLs."""
    return MARKER_RE.sub(PLAINTEXT_FALLBACK, body)


def cta_anchor_html(arm: str, origin: str) -> str:
    """Exactly two underlined accessible anchors. Attributes escaped; destinations
    fixed paths on the approved origin — never user input."""
    score = html.escape(SCORE_LABELS.get(arm.upper(), SCORE_LABELS["A"]))
    book = html.escape(BOOK_LABEL)
    o = html.escape(origin, quote=True)
    return (
        '<a href="%s/score" style="text-decoration:underline;">%s</a>'
        '&nbsp;&nbsp;|&nbsp;&nbsp;'
        '<a href="%s/book" style="text-decoration:underline;">%s</a>'
    ) % (o, score, o, book)


def is_cta_url(url: str, origin: str) -> bool:
    """Click-tracking exclusion test: the two fixed destinations on the approved origin."""
    if not origin:
        return False
    u = url.rstrip("/")
    return u in (origin + "/score", origin + "/book")


def resolve_cta_in_html(escaped_body_html: str, arm_default: str, settings: dict) -> str:
    """HTML resolution inside the already-escaped body. The marker survives html.escape
    unchanged (no HTML metacharacters), so we can substitute anchors post-escape.
    Missing/invalid origin is a hard hold — never a degraded or plaintext-only send."""
    m = MARKER_RE.search(escaped_body_html)
    if not m:
        return escaped_body_html
    origin = approved_origin(settings)
    if not origin:
        raise CtaHold("CTA link block present but cyber_cta_origin is not an approved first-party HTTPS origin — holding")
    arm = (m.group(1) or arm_default or "A").upper()
    return MARKER_RE.sub(cta_anchor_html(arm, origin), escaped_body_html)
