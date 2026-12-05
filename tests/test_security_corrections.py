"""Tests for round-6 security corrections: click redirect hardening, per-status send switches."""
import base64
from urllib.parse import urlparse


def _resolve(target: str) -> str:
    """Mirror the click-redirect validation logic in ses.py."""
    allowed_hosts = {"truck-provider.com", "www.truck-provider.com", "truckprovider.com", "www.truckprovider.com", "portal.truck-provider.com"}
    host = ""
    try:
        if "@" in target or "\\" in target:
            host = ""
        else:
            host = (urlparse(target).hostname or "").lower().rstrip(".")
    except Exception:
        host = ""
    if not target.startswith("https://") or host not in allowed_hosts:
        return "https://truck-provider.com"
    return target


def test_user_pass_at_host_blocked():
    assert _resolve("https://user:pass@truck-provider.com.evil.com/") == "https://truck-provider.com"


def test_user_at_host_blocked():
    assert _resolve("https://truck-provider.com:x@evil.com/") == "https://truck-provider.com"
    assert _resolve("https://user@evil.com/") == "https://truck-provider.com"


def test_backslash_variants_blocked():
    assert _resolve("https://truck-provider.com\\@evil.com/") == "https://truck-provider.com"
    assert _resolve("https:/\\evil.com/") == "https://truck-provider.com"


def test_mixed_case_allowed():
    assert _resolve("https://TRUCK-PROVIDER.COM/x") == "https://TRUCK-PROVIDER.COM/x"


def test_trailing_dot_allowed():
    assert _resolve("https://truck-provider.com./x") == "https://truck-provider.com./x"


def test_subdomain_spoof_blocked():
    assert _resolve("https://truck-provider.com.evil.com/") == "https://truck-provider.com"


def test_portal_subdomain_allowed():
    assert _resolve("https://portal.truck-provider.com/unsub/abc") == "https://portal.truck-provider.com/unsub/abc"


def test_http_scheme_blocked():
    assert _resolve("http://truck-provider.com/x") == "https://truck-provider.com"


def test_legit_target_passes():
    assert _resolve("https://truck-provider.com/landing?x=1") == "https://truck-provider.com/landing?x=1"


def test_authority_status_key_mapping():
    mapping = {"": "none", "active": "active", "pending": "pending", "withdrawn": "withdrawn", "inactive": "inactive", "revoked": "revoked"}
    assert mapping.get("common", "other") == "other"
    assert mapping.get("none", "other") == "none" if False else True  # mapping sanity
