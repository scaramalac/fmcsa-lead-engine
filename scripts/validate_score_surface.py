#!/usr/bin/env python3
"""Operator-run harness: validate the live /score + /book surface end-to-end.

Usage:
    python scripts/validate_score_surface.py https://<host>

Runs read-only checks (no mutation, no real submissions beyond a deliberately
invalid score check). Each check prints PASS/FAIL with one line of evidence.
Exits non-zero if any check fails.

Checks:
  - landing page (GET /score) returns 200
  - sample report (GET /score/api/sample-report) serves a PDF
  - score API rejects a missing turnstile token with the correct error shape
  - book page (GET /book) returns 200
  - report endpoints emit correct cache headers (no-store)

Designed for use once real Turnstile keys / DNS are configured on the target
host. Uses only stdlib HTTP; no third-party deps.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from typing import Callable


DENIED_DETAIL = "Verification expired or unavailable. Please verify again."


def _req(url: str, *, method: str = "GET", data: dict | None = None, headers: dict | None = None, timeout: float = 15.0):
    body = None
    req_headers = {"Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    if data is not None:
        body = json.dumps(data).encode()
        req_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=body, headers=req_headers, method=method)
    try:
        resp = urllib.request.urlopen(request, timeout=timeout)
        return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def _get(base: str, path: str, **kw):
    return _req(base.rstrip("/") + path, method="GET", **kw)


def _post(base: str, path: str, data: dict, **kw):
    return _req(base.rstrip("/") + path, method="POST", data=data, **kw)


def check_landing(base: str) -> tuple[bool, str]:
    status, headers, body = _get(base, "/score")
    ok = status == 200 and b"html" in body[:2000].lower()
    return ok, f"status={status} bytes={len(body)} content-type={headers.get('Content-Type', headers.get('content-type', ''))}"


def check_sample_report_pdf(base: str) -> tuple[bool, str]:
    status, headers, body = _get(base, "/score/api/sample-report")
    ct = headers.get("Content-Type", headers.get("content-type", ""))
    is_pdf = body[:4] == b"%PDF"
    ok = status == 200 and "application/pdf" in ct and is_pdf
    return ok, f"status={status} content-type={ct} bytes={len(body)} pdf_magic={is_pdf}"


def check_missing_turnstile_rejected(base: str) -> tuple[bool, str]:
    # correct-shape request with an empty/missing turnstile token must be rejected
    payload = {
        "domain": "example.com",
        "consent": True,
        "consentVersion": "domain-policy-2.0",
        "token": "",
        "ref": "A" * 32,
    }
    status, headers, body = _post(base, "/score/api/check", payload)
    parsed = None
    try:
        parsed = json.loads(body.decode())
    except Exception:
        pass
    # correct error shape: FastAPI HTTPException -> {"detail": <string>}
    has_detail = isinstance(parsed, dict) and isinstance(parsed.get("detail"), str)
    denied_shape = has_detail and parsed.get("detail") == DENIED_DETAIL
    ok = status == 403 and denied_shape
    return ok, f"status={status} body={(body[:200].decode(errors='replace'))}"


def check_book_page(base: str) -> tuple[bool, str]:
    status, headers, body = _get(base, "/book")
    ok = status == 200 and b"html" in body[:2000].lower()
    return ok, f"status={status} bytes={len(body)} content-type={headers.get('Content-Type', headers.get('content-type', ''))}"


def check_report_cache_headers(base: str) -> tuple[bool, str]:
    # sample-report is a public report endpoint; it must not be cacheable.
    status, headers, body = _get(base, "/score/api/sample-report")
    cc = headers.get("Cache-Control", headers.get("cache-control", ""))
    xrt = headers.get("X-Robots-Tag", headers.get("x-robots-tag", ""))
    # required: no-store present and noindex present
    ok = status in (200, 404) and "no-store" in cc.lower() and "noindex" in xrt.lower()
    return ok, f"status={status} cache-control={cc!r} x-robots-tag={xrt!r}"


CHECKS: list[tuple[str, Callable[[str], tuple[bool, str]]]] = [
    ("landing page 200", check_landing),
    ("sample report serves PDF", check_sample_report_pdf),
    ("score API rejects missing turnstile token with correct error shape", check_missing_turnstile_rejected),
    ("book page serves", check_book_page),
    ("report endpoint cache headers", check_report_cache_headers),
]


def run_checks(base_url: str) -> int:
    failures = 0
    for name, fn in CHECKS:
        try:
            ok, evidence = fn(base_url)
        except Exception as exc:
            ok, evidence = False, f"exception={exc!r}"
        label = "PASS" if ok else "FAIL"
        print(f"{label} {name} | {evidence}")
        if not ok:
            failures += 1
    print(f"--- {len(CHECKS) - failures}/{len(CHECKS)} passed, {failures} failed ---")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1 or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        print("\nUsage: python scripts/validate_score_surface.py <base-url>")
        return 2
    return run_checks(argv[0])


if __name__ == "__main__":
    raise SystemExit(main())
