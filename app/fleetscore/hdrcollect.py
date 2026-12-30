"""Server-side HTTP security-header collection for an assessed domain.

Produces the header snapshot shape consumed by app.fleet_scoring.score_headers:
  - headers: list[[name, value], ...] preserving received order/duplicates
  - collection metadata: final_url, status, collected_at

SSRF defenses (mandatory): DNS resolve then reject private/loopback/link-local/
reserved/multicast; re-validate on every redirect target; max 3 redirects; 5s
total timeout; 64KB response cap; GET only to http(s) ports 80/443; no auth,
no cookies, no body parsing; never follow redirects to IP-literal hosts or
non-standard ports.
"""
from __future__ import annotations

import ipaddress
import socket
import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import httpx

MAX_REDIRECTS = 3
MAX_BYTES = 64 * 1024
TIMEOUT_SECONDS = 5.0
ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_PORTS = {80, 443}


class CollectionError(ValueError):
    """Rejected/failed collection (SSRF guard, policy, or network)."""


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _validate_ip(addr: str) -> ipaddress._BaseAddress:
    ip = ipaddress.ip_address(addr)
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        raise CollectionError(f"blocked destination IP: {addr}")
    return ip


def resolve_and_validate(host: str, port: int, *, resolver: Callable | None = None) -> list[str]:
    """Resolve host and ensure every answer is a globally routable unicast IP."""
    if not host or _is_ip_literal(host):
        raise CollectionError("IP-literal hosts are not allowed")
    host = host.lower().rstrip(".")
    try:
        # IDNA validation / normalization; rejects malformed labels.
        host.encode("idna").decode("ascii")
    except Exception as exc:
        raise CollectionError("invalid host") from exc
    resolve = resolver or socket.getaddrinfo
    try:
        infos = resolve(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise CollectionError(f"dns resolution failed: {host}") from exc
    if not infos:
        raise CollectionError("dns resolution returned no addresses")
    addrs: list[str] = []
    seen: set[str] = set()
    for info in infos:
        sockaddr = info[4]
        addr = str(sockaddr[0])
        _validate_ip(addr)
        if addr not in seen:
            seen.add(addr)
            addrs.append(addr)
    return addrs


def _validated_target(url: str, *, resolver: Callable | None = None) -> tuple[str, str, int, list[str]]:
    parts = urlsplit(url)
    scheme = (parts.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise CollectionError("only http/https URLs are allowed")
    if not parts.hostname:
        raise CollectionError("missing host")
    if parts.username or parts.password:
        raise CollectionError("URL userinfo is not allowed")
    host = parts.hostname.lower().rstrip(".")
    if _is_ip_literal(host):
        raise CollectionError("IP-literal hosts are not allowed")
    port = parts.port or (443 if scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise CollectionError("non-standard port not allowed")
    addrs = resolve_and_validate(host, port, resolver=resolver)
    # Normalize: drop default port, keep path/query, no fragment.
    path = parts.path or "/"
    if not path.startswith("/"):
        path = "/" + path
    netloc = host if ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)) else f"{host}:{port}"
    query = f"?{parts.query}" if parts.query else ""
    normalized = f"{scheme}://{netloc}{path}{query}"
    return normalized, host, port, addrs


def _pinned_transport(addrs: list[str], port: int) -> httpx.MockTransport | httpx.HTTPTransport:
    """Connect only to the already-validated resolved IPs (no DNS rebinding)."""
    # httpx connects by URL host; to avoid a second DNS lookup we rewrite via a
    # transport that maps the host to a verified IP. Use a custom transport.
    # We keep it simple: try validated IPs in order using a plain HTTPTransport
    # but force the destination via the request URL's netloc replacement at send
    # time is unsafe for SNI. Instead, use an Async-compatible sync transport that
    # connects to the pinned IP by setting extensions['sni_hostname']/pool key.
    # Simplest safe approach: use httpx and verify by pinning with a custom
    # transport wrapper.
    return _PinnedTransport(addrs, port)


class _PinnedTransport(httpx.BaseTransport):
    def __init__(self, addrs: list[str], port: int):
        self._addrs = list(addrs)
        self._port = port
        self._transport = httpx.HTTPTransport()

    def close(self) -> None:
        self._transport.close()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        # Force-connect to validated IP while preserving Host/SNI.
        host = request.url.host
        last_exc: Exception | None = None
        for addr in self._addrs:
            pinned = request.url.copy_with(host=addr)
            headers = httpx.Headers(request.headers)
            headers.setdefault("host", host)
            new_req = httpx.Request(
                method=request.method,
                url=pinned,
                headers=headers,
                content=request.stream,
                extensions={**request.extensions, "sni_hostname": host},
            )
            try:
                return self._transport.handle_request(new_req)
            except Exception as exc:  # try next validated address
                last_exc = exc
        assert last_exc is not None
        raise last_exc


def _collect_once(
    url: str,
    *,
    timeout_remaining: float,
    resolver: Callable | None = None,
    transport_factory: Callable | None = None,
) -> tuple[int, list[list[str]], str | None, bytes]:
    normalized, host, port, addrs = _validated_target(url, resolver=resolver)
    if timeout_remaining <= 0:
        raise CollectionError("timeout")
    transport = (transport_factory or _pinned_transport)(addrs, port)
    try:
        with httpx.Client(
            transport=transport,
            follow_redirects=False,
            timeout=httpx.Timeout(timeout_remaining),
            headers={"user-agent": "FleetScore-HeaderCollect/1.0", "accept": "*/*"},
        ) as client:
            with client.stream("GET", normalized, headers={"host": host}) as resp:
                status = int(resp.status_code)
                headers = [[str(k), str(v)] for k, v in resp.headers.raw]
                # normalize raw bytes tuples -> str
                norm_headers: list[list[str]] = []
                for k, v in resp.headers.raw:
                    kk = k.decode("latin-1") if isinstance(k, (bytes, bytearray)) else str(k)
                    vv = v.decode("latin-1") if isinstance(v, (bytes, bytearray)) else str(v)
                    norm_headers.append([kk, vv])
                location = resp.headers.get("location")
                # Enforce response cap while draining (do not trust content-length alone).
                total = 0
                for chunk in resp.iter_bytes():
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise CollectionError("response exceeded size cap")
                return status, norm_headers, location, b""
    finally:
        close = getattr(transport, "close", None)
        if close:
            close()


def collect_security_headers(
    domain: str,
    *,
    enabled: bool = True,
    resolver: Callable | None = None,
    transport_factory: Callable | None = None,
    clock: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Collect HTTP security headers for `domain` and return a fleet_scoring snapshot.

    `enabled` is a feature-flag guard: when False, returns an unavailable snapshot
    without performing any network/DNS activity.
    """
    collected_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    base: dict[str, Any] = {
        "headers": [],
        "final_url": None,
        "status": None,
        "collected_at": collected_at,
        "complete_https_html": False,
        "error": None,
    }
    if not enabled:
        base["error"] = "collection disabled"
        return base

    if not isinstance(domain, str) or not domain.strip():
        base["error"] = "invalid domain"
        return base
    domain = domain.strip().lower().rstrip(".")
    if _is_ip_literal(domain):
        base["error"] = "IP-literal hosts are not allowed"
        return base

    now = clock or time.monotonic
    deadline = now() + TIMEOUT_SECONDS
    current = f"https://{domain}/"
    redirects = 0
    try:
        while True:
            remaining = deadline - now()
            if remaining <= 0:
                raise CollectionError("timeout")
            status, headers, location, _ = _collect_once(
                current,
                timeout_remaining=min(remaining, TIMEOUT_SECONDS),
                resolver=resolver,
                transport_factory=transport_factory,
            )
            is_redirect = status in {301, 302, 303, 307, 308} and bool(location)
            if is_redirect:
                redirects += 1
                if redirects > MAX_REDIRECTS:
                    raise CollectionError("too many redirects")
                target = urljoin(current, location)
                # Validate redirect target BEFORE following (scheme/port/ip-literal/private).
                _validated_target(target, resolver=resolver)
                current = target
                continue

            final_url, _, _, _ = _validated_target(current, resolver=resolver)
            return {
                "headers": headers,
                "final_url": final_url,
                "status": status,
                "collected_at": collected_at,
                "complete_https_html": final_url.startswith("https://") and 200 <= status < 400,
                "error": None,
            }
    except CollectionError as exc:
        base["error"] = str(exc)
        base["final_url"] = current
        return base
    except (httpx.HTTPError, OSError, ValueError) as exc:
        base["error"] = f"collection failed: {exc.__class__.__name__}"
        base["final_url"] = current
        return base
