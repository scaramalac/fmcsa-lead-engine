import io
import json
import runpy
import sys
import urllib.error
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "validate_score_surface.py"


def _load():
    # load as a module dict so tests don't depend on package layout
    ns = runpy.run_path(str(SCRIPT))
    return ns


class _Resp:
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self.headers = headers or {}
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _http_error(code, headers=None, body=b""):
    return urllib.error.HTTPError(url="http://x", code=code, msg="err", hdrs=headers or {}, fp=io.BytesIO(body))


def test_run_checks_all_pass(monkeypatch, capsys):
    mod = _load()
    sample_pdf = b"%PDF-1.4 fake\n%%EOF"

    def fake_urlopen(req, timeout=15.0):
        url = req.full_url
        method = req.get_method()
        if url.endswith("/score") and method == "GET":
            return _Resp(200, {"Content-Type": "text/html; charset=utf-8"}, b"<html>score</html>")
        if url.endswith("/book") and method == "GET":
            return _Resp(200, {"Content-Type": "text/html; charset=utf-8"}, b"<html>book</html>")
        if url.endswith("/score/api/sample-report") and method == "GET":
            return _Resp(
                200,
                {"Content-Type": "application/pdf", "Cache-Control": "no-store, private", "X-Robots-Tag": "noindex, nofollow"},
                sample_pdf,
            )
        if url.endswith("/score/api/check") and method == "POST":
            body = json.loads(req.data.decode())
            # harness must send the deliberately invalid/missing token shape
            assert body["token"] == ""
            assert body["consent"] is True
            assert body["domain"] == "example.com"
            assert body["ref"] == "A" * 32
            return _Resp(403, {"Content-Type": "application/json"}, json.dumps({"detail": mod["DENIED_DETAIL"]}).encode())
        raise AssertionError(f"unexpected request {method} {url}")

    monkeypatch.setattr(mod["urllib"].request, "urlopen", fake_urlopen)
    rc = mod["run_checks"]("https://example.test")
    out = capsys.readouterr().out
    assert rc == 0
    assert out.count("PASS ") == 5
    assert "FAIL " not in out
    assert "5/5 passed, 0 failed" in out
    # evidence lines present
    assert "landing page 200 | status=200" in out
    assert "sample report serves PDF | status=200" in out
    assert "missing turnstile token" in out
    assert "book page serves | status=200" in out
    assert "report endpoint cache headers" in out


def test_run_checks_failures_and_exit_nonzero(monkeypatch, capsys):
    mod = _load()

    def fake_urlopen(req, timeout=15.0):
        url = req.full_url
        method = req.get_method()
        if url.endswith("/score"):
            return _Resp(500, {"Content-Type": "text/plain"}, b"oops")
        if url.endswith("/book"):
            return _Resp(404, {"Content-Type": "text/html"}, b"nope")
        if url.endswith("/score/api/sample-report"):
            # wrong content type / not pdf
            return _Resp(200, {"Content-Type": "text/plain", "Cache-Control": "public", "X-Robots-Tag": "all"}, b"not pdf")
        if url.endswith("/score/api/check"):
            # wrong error shape
            raise _http_error(400, {"Content-Type": "application/json"}, b'{"error":"bad"}')
        raise AssertionError(f"unexpected request {method} {url}")

    monkeypatch.setattr(mod["urllib"].request, "urlopen", fake_urlopen)
    rc = mod["run_checks"]("https://example.test")
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAIL landing page 200" in out
    assert "FAIL sample report serves PDF" in out
    assert "FAIL score API rejects missing turnstile token with correct error shape" in out
    assert "FAIL book page serves" in out
    assert "FAIL report endpoint cache headers" in out
    assert "0/5 passed, 5 failed" in out


def test_main_requires_base_url(monkeypatch, capsys):
    mod = _load()
    rc = mod["main"]([])
    out = capsys.readouterr().out
    assert rc == 2
    assert "Usage:" in out
    assert "https://<host>" in out


def test_main_returns_check_result(monkeypatch):
    mod = _load()
    g = mod["main"].__globals__
    g["run_checks"] = lambda base: 0
    assert mod["main"](["https://example.test"]) == 0
    g["run_checks"] = lambda base: 1
    assert mod["main"](["https://example.test"]) == 1
