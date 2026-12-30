import ipaddress
import socket

import httpx
import pytest

from app.fleetscore.hdrcollect import (
    CollectionError,
    collect_security_headers,
    resolve_and_validate,
)
from app.fleet_scoring import score_headers


def _resolver(mapping):
    def _res(host, port, proto=None):
        if host not in mapping:
            raise socket.gaierror("not found")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in mapping[host]]
    return _res


def _response(status=200, headers=None, body=b"<html>ok</html>", url="https://example.com/"):
    req = httpx.Request("GET", url)
    return httpx.Response(status, headers=headers or [], content=body, request=req)


class _FakeTransport(httpx.BaseTransport):
    def __init__(self, handler):
        self.handler = handler

    def handle_request(self, request):
        return self.handler(request)


def test_private_ip_rejected_v4_v6():
    bad = {
        "ten.example": ["10.0.0.1"],
        "loop.example": ["127.0.0.1"],
        "linklocal.example": ["169.254.1.2"],
        "v6loop.example": ["::1"],
        "ula.example": ["fc00::1"],
        "multi.example": ["224.0.0.1"],
        "reserved.example": ["240.0.0.1"],
        "unspec.example": ["0.0.0.0"],
    }
    for host, ips in bad.items():
        with pytest.raises(CollectionError):
            resolve_and_validate(host, 443, resolver=_resolver({host: ips}))


def test_rejects_if_any_resolved_ip_is_private():
    # one public, one private -> reject
    resolver = _resolver({"mixed.example": ["93.184.216.34", "10.0.0.5"]})
    with pytest.raises(CollectionError):
        resolve_and_validate("mixed.example", 443, resolver=resolver)


def test_ip_literal_rejected():
    resolver = _resolver({})
    with pytest.raises(CollectionError):
        resolve_and_validate("127.0.0.1", 443, resolver=resolver)
    out = collect_security_headers("127.0.0.1", enabled=True, resolver=resolver, transport_factory=lambda a, p: None)
    assert out["headers"] == []
    assert "IP-literal" in (out["error"] or "")


def test_redirect_to_private_rejected():
    resolver = _resolver({"good.example": ["93.184.216.34"], "bad.example": ["10.1.2.3"]})

    def handler(request):
        # transport pins to validated IP, so request URL host is the resolved IP
        if str(request.url) in ("https://93.184.216.34/", "https://good.example/"):
            return _response(302, headers=[("location", "https://bad.example/secret")], url=str(request.url))
        return _response(200, url=str(request.url))

    out = collect_security_headers(
        "good.example",
        enabled=True,
        resolver=resolver,
        transport_factory=lambda addrs, port: _FakeTransport(handler),
    )
    assert out["status"] is None
    assert out["headers"] == []
    assert "blocked destination IP" in (out["error"] or "")


def test_ip_literal_redirect_rejected():
    resolver = _resolver({"good.example": ["93.184.216.34"]})

    def handler(request):
        return _response(302, headers=[("location", "http://127.0.0.1:80/")], url=str(request.url))

    out = collect_security_headers(
        "good.example",
        enabled=True,
        resolver=resolver,
        transport_factory=lambda addrs, port: _FakeTransport(handler),
    )
    assert out["error"]
    assert "IP-literal" in out["error"]


def test_non_standard_port_redirect_rejected():
    resolver = _resolver({"good.example": ["93.184.216.34"], "other.example": ["93.184.216.35"]})

    def handler(request):
        return _response(302, headers=[("location", "https://other.example:8443/")], url=str(request.url))

    out = collect_security_headers(
        "good.example",
        enabled=True,
        resolver=resolver,
        transport_factory=lambda addrs, port: _FakeTransport(handler),
    )
    assert "non-standard port" in (out["error"] or "")


def test_too_many_redirects_rejected():
    resolver = _resolver({"a.example": ["93.184.216.34"]})

    def handler(request):
        # always redirect
        n = int(request.url.params.get("n", "0")) if "n" in str(request.url) else 0
        return _response(302, headers=[("location", f"https://a.example/{n+1}?n={n+1}")], url=str(request.url))

    out = collect_security_headers(
        "a.example",
        enabled=True,
        resolver=resolver,
        transport_factory=lambda addrs, port: _FakeTransport(handler),
    )
    assert "too many redirects" in (out["error"] or "")


def test_timeout_rejected():
    resolver = _resolver({"slow.example": ["93.184.216.34"]})

    def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    out = collect_security_headers(
        "slow.example",
        enabled=True,
        resolver=resolver,
        transport_factory=lambda addrs, port: _FakeTransport(handler),
    )
    assert out["headers"] == []
    assert out["error"]


def test_oversized_response_rejected():
    resolver = _resolver({"big.example": ["93.184.216.34"]})
    body = b"x" * (64 * 1024 + 1)

    def handler(request):
        return _response(200, headers=[("content-type", "text/html")], body=body, url=str(request.url))

    out = collect_security_headers(
        "big.example",
        enabled=True,
        resolver=resolver,
        transport_factory=lambda addrs, port: _FakeTransport(handler),
    )
    assert out["headers"] == []
    assert "size cap" in (out["error"] or "")


def test_happy_path_collects_headers_and_shape():
    resolver = _resolver({"good.example": ["93.184.216.34"]})
    hdrs = [
        ("content-type", "text/html; charset=utf-8"),
        ("strict-transport-security", "max-age=31536000; includeSubDomains"),
        ("content-security-policy", "default-src 'self'"),
        ("x-frame-options", "DENY"),
        ("x-content-type-options", "nosniff"),
        ("referrer-policy", "no-referrer"),
    ]

    def handler(request):
        return _response(200, headers=hdrs, body=b"<html>ok</html>", url=str(request.url))

    out = collect_security_headers(
        "good.example",
        enabled=True,
        resolver=resolver,
        transport_factory=lambda addrs, port: _FakeTransport(handler),
    )
    assert out["error"] is None
    assert out["status"] == 200
    assert out["final_url"] == "https://good.example/"
    assert isinstance(out["collected_at"], str) and out["collected_at"].endswith("Z")
    # header pairs preserved (names lowercased by httpx)
    names = [k.lower() for k, v in out["headers"]]
    assert "strict-transport-security" in names
    assert "content-security-policy" in names

    # exact snapshot shape consumable by fleet_scoring.score_headers
    report = score_headers(headers=out["headers"], complete_https_html=out["complete_https_html"])
    assert report["scope"] == "web_headers"
    assert report["coverage_pct"] == 100
    assert isinstance(report["score"], int)


def test_disabled_flag_skips_collection():
    def boom(*a, **k):
        raise AssertionError("should not be called")
    out = collect_security_headers("good.example", enabled=False, resolver=boom, transport_factory=boom)
    assert out["error"] == "collection disabled"
    assert out["headers"] == []
    assert out["status"] is None
