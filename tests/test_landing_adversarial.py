import os, threading
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _mk_score_client(unconfigured=True, tmp_path=None):
    for k in ("SCORE_ORIGIN", "TURNSTILE_SITE_KEY", "TURNSTILE_SECRET", "SCORE_LIMIT_KEY", "SCORE_DB"):
        os.environ.pop(k, None)
    origin = "https://testserver"
    if not unconfigured:
        os.environ["SCORE_ORIGIN"] = origin
        os.environ["TURNSTILE_SITE_KEY"] = "site_" + "a" * 20
        os.environ["TURNSTILE_SECRET"] = "secret_" + "b" * 24
        os.environ["SCORE_LIMIT_KEY"] = "salt_" + "c" * 40
        os.environ["SCORE_DB"] = str(Path(tmp_path) / "score.db")
    import importlib, app.fleetscore.routes as routes
    importlib.reload(routes)
    app = FastAPI()
    app.include_router(routes.router)
    c = TestClient(app, base_url=origin)
    c.headers.update({"Origin": origin})
    return c


def _score_body(**over):
    body = {"domain": "fleet-score-fixture.co.uk", "consent": True, "consentVersion": "domain-policy-2.0"}
    body.update(over)
    return body


class TestScoreUnconfiguredDegrade:
    def test_prepare_unconfigured_honest_503_no_score(self):
        c = _mk_score_client(unconfigured=True)
        r = c.post("/score/api/prepare", json=_score_body())
        assert r.status_code == 503
        j = r.json()
        assert "not configured" in j["detail"].lower() or "unavailable" in j["detail"].lower()
        assert not any(k in j for k in ("all", "score", "receipt", "reportToken"))

    def test_check_unconfigured_honest_503_no_score(self):
        c = _mk_score_client(unconfigured=True)
        r = c.post("/score/api/check", json={**_score_body(), "ref": "A" * 32, "token": "tok_" + "x" * 20})
        assert r.status_code == 503
        j = r.json()
        assert not any(k in j for k in ("all", "score", "receipt", "reportToken"))

    def test_landing_still_serves_unconfigured(self):
        c = _mk_score_client(unconfigured=True)
        r = c.get("/score")
        assert r.status_code == 200
        assert "text/html" in r.headers["content-type"]


class TestScoreConsentServerSide:
    def test_missing_consent_rejected(self, tmp_path):
        c = _mk_score_client(unconfigured=False, tmp_path=tmp_path)
        b = _score_body(); b.pop("consent")
        r = c.post("/score/api/prepare", json=b)
        assert r.status_code == 400

    def test_consent_false_rejected(self, tmp_path):
        c = _mk_score_client(unconfigured=False, tmp_path=tmp_path)
        r = c.post("/score/api/prepare", json=_score_body(consent=False))
        assert r.status_code == 403
        assert "confirm" in r.json()["detail"].lower()

    def test_consent_string_true_rejected(self, tmp_path):
        c = _mk_score_client(unconfigured=False, tmp_path=tmp_path)
        r = c.post("/score/api/prepare", json=_score_body(consent="true"))
        assert r.status_code == 403

    def test_wrong_consent_version_rejected(self, tmp_path):
        c = _mk_score_client(unconfigured=False, tmp_path=tmp_path)
        r = c.post("/score/api/prepare", json=_score_body(consentVersion="v1"))
        assert r.status_code == 403

    def test_missing_consent_version_rejected(self, tmp_path):
        c = _mk_score_client(unconfigured=False, tmp_path=tmp_path)
        b = _score_body(); b.pop("consentVersion")
        r = c.post("/score/api/prepare", json=b)
        assert r.status_code == 400


class TestScoreDomainValidation:
    @pytest.mark.parametrize("domain", [
        "exämple.com",
        "a" * 300 + ".com",
        "bad\x00domain.com",
        "bad domain.com",
        "example.com/path",
        "https://example.com",
        "-bad.com",
        "example..com",
    ])
    def test_bad_domains_rejected(self, tmp_path, domain):
        c = _mk_score_client(unconfigured=False, tmp_path=tmp_path)
        r = c.post("/score/api/prepare", json=_score_body(domain=domain))
        assert r.status_code == 400

    def test_trailing_dot_and_uppercase_normalized(self, tmp_path):
        c = _mk_score_client(unconfigured=False, tmp_path=tmp_path)
        r = c.post("/score/api/prepare", json=_score_body(domain="FLEET-SCORE-FIXTURE.CO.UK."))
        assert r.status_code in (200, 403, 429)
        if r.status_code == 200:
            assert "ref" in r.json()

    def test_domain_not_a_string_rejected(self, tmp_path):
        c = _mk_score_client(unconfigured=False, tmp_path=tmp_path)
        r = c.post("/score/api/prepare", json=_score_body(domain=["example.com"]))
        assert r.status_code == 400

    def test_empty_domain_rejected(self, tmp_path):
        c = _mk_score_client(unconfigured=False, tmp_path=tmp_path)
        r = c.post("/score/api/prepare", json=_score_body(domain=""))
        assert r.status_code == 400


class TestScoreConcurrentSameDomain:
    def test_concurrent_prepare_same_domain_no_crash(self, tmp_path):
        c = _mk_score_client(unconfigured=False, tmp_path=tmp_path)
        results = []
        def one():
            try:
                r = c.post("/score/api/prepare", json=_score_body(domain="fleet-score-fixture.co.uk"))
                results.append(r.status_code)
            except Exception as e:
                results.append(str(e))
        threads = [threading.Thread(target=one) for _ in range(8)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert all(isinstance(x, int) for x in results)
        assert all(x in (200, 429, 403) for x in results)
        assert 200 in results
def _mk_book_client(tmp_path, version="v1", duration=30.0):
    for k in ("BOOK_VIDEO_VERSION", "BOOK_VIDEO_DURATION", "BOOK_VIDEO_FILE", "BOOK_MEDIA_DIR", "BOOK_CAPTIONS_FILE", "BOOK_TRANSCRIPT_FILE"):
        os.environ.pop(k, None)
    media = Path(tmp_path) / "media"
    media.mkdir(parents=True, exist_ok=True)
    (media / "v.mp4").write_bytes(b"fake")
    os.environ["BOOK_MEDIA_DIR"] = str(media)
    os.environ["BOOK_VIDEO_VERSION"] = version
    os.environ["BOOK_VIDEO_DURATION"] = str(duration)
    os.environ["BOOK_VIDEO_FILE"] = "v.mp4"
    import importlib, app.main as main, app.fleetscore.booking as booking
    importlib.reload(booking)
    importlib.reload(main)
    return TestClient(main.app, base_url="https://testserver")


def _backdate_book(sid, seconds=3600):
    """Integrator: simulate elapsed wall-clock playback (pacing hardening)."""
    import sqlite3 as _sq
    conn = _sq.connect(os.environ["SCORE_DB"], timeout=10)
    conn.execute("UPDATE book_session SET created = created - ? WHERE id=?", (seconds, sid))
    conn.commit()
    conn.close()


def _start_session(c):
    r = c.post("/book/api/session", json={})
    assert r.status_code == 200
    return r.json()


class TestBookCoverageTampering:
    def test_negative_range_rejected(self, tmp_path):
        c = _mk_book_client(tmp_path)
        s = _start_session(c)
        r = c.post("/book/api/progress", json={"session": s["session"], "ranges": [[-1, 5]], "ended": False})
        assert r.status_code == 400

    def test_over_100_percent_coverage_not_possible_via_overduration_range(self, tmp_path):
        c = _mk_book_client(tmp_path, duration=30.0)
        s = _start_session(c)
        r = c.post("/book/api/progress", json={"session": s["session"], "ranges": [[0, 100]], "ended": True})
        assert r.status_code == 400

    def test_range_exceeding_max_span_rejected(self, tmp_path):
        c = _mk_book_client(tmp_path, duration=120.0)
        s = _start_session(c)
        r = c.post("/book/api/progress", json={"session": s["session"], "ranges": [[0, 60]], "ended": False})
        assert r.status_code == 400

    def test_replayed_ranges_do_not_create_completion(self, tmp_path):
        c = _mk_book_client(tmp_path, duration=30.0)
        s = _start_session(c)
        for _ in range(10):
            r = c.post("/book/api/progress", json={"session": s["session"], "ranges": [[0, 5], [0, 5]], "ended": False})
            assert r.status_code == 200
        j = r.json()
        assert j["complete"] is False
        assert j["coverage"] <= 5.5

    def test_non_monotonic_fragmented_ranges_no_completion_without_full_coverage(self, tmp_path):
        c = _mk_book_client(tmp_path, duration=30.0)
        s = _start_session(c)
        r = c.post("/book/api/progress", json={"session": s["session"], "ranges": [[20, 25], [0, 5], [10, 15]], "ended": True})
        assert r.status_code == 200
        j = r.json()
        assert j["complete"] is False
        assert j["coverage"] < 30

    def test_full_contiguous_coverage_completes_and_issues_token(self, tmp_path):
        c = _mk_book_client(tmp_path, duration=20.0)
        s = _start_session(c)
        _backdate_book(s["session"])
        r = c.post("/book/api/progress", json={"session": s["session"], "ranges": [[0, 20]], "ended": True})
        assert r.status_code == 200
        j = r.json()
        assert j["complete"] is True
        assert "authorization" in j

    def test_completion_requires_ended_flag(self, tmp_path):
        c = _mk_book_client(tmp_path, duration=10.0)
        s = _start_session(c)
        r = c.post("/book/api/progress", json={"session": s["session"], "ranges": [[0, 10]], "ended": False})
        assert r.status_code == 200
        assert r.json()["complete"] is False
        assert "authorization" not in r.json()

    def test_malformed_ranges_rejected(self, tmp_path):
        c = _mk_book_client(tmp_path)
        s = _start_session(c)
        bads = [
            {"session": s["session"], "ranges": "nope", "ended": False},
            {"session": s["session"], "ranges": [[1]], "ended": False},
            {"session": s["session"], "ranges": [[1, 2, 3]], "ended": False},
            {"session": s["session"], "ranges": [["a", "b"]], "ended": False},
        ]
        for b in bads:
            r = c.post("/book/api/progress", json=b)
            assert r.status_code == 400

    def test_unknown_session_rejected(self, tmp_path):
        c = _mk_book_client(tmp_path)
        r = c.post("/book/api/progress", json={"session": "nope", "ranges": [[0, 1]], "ended": False})
        assert r.status_code in (400, 403)

    def test_session_binding_version_mismatch(self, tmp_path):
        c = _mk_book_client(tmp_path, version="v1", duration=20.0)
        s = _start_session(c)
        os.environ["BOOK_VIDEO_VERSION"] = "v2"
        r = c.post("/book/api/progress", json={"session": s["session"], "ranges": [[0, 20]], "ended": True})
        assert r.status_code == 409

    def test_book_endpoints_require_auth(self, tmp_path):
        c = _mk_book_client(tmp_path)
        r = c.post("/book/api/slots", json={"authorization": "fake", "timezone": "America/Chicago"})
        assert r.status_code == 403
        r = c.post("/book/api/phone", json={"authorization": "fake"})
        assert r.status_code == 403
        r = c.post("/book/api/book", json={"authorization": "fake", "slot": "x", "name": "n", "email": "e@e.com"})
        assert r.status_code == 403

    def test_auth_token_not_reusable_after_version_change(self, tmp_path):
        c = _mk_book_client(tmp_path, version="v1", duration=10.0)
        s = _start_session(c)
        _backdate_book(s["session"])
        r = c.post("/book/api/progress", json={"session": s["session"], "ranges": [[0, 10]], "ended": True})
        token = r.json()["authorization"]
        # token accepted by auth gate (phone returns 404 when number unconfigured, not 403)
        r2 = c.post("/book/api/phone", json={"authorization": token})
        assert r2.status_code in (200, 404)
        assert r2.status_code != 403
        os.environ["BOOK_VIDEO_VERSION"] = "v2"
        r3 = c.post("/book/api/phone", json={"authorization": token})
        assert r3.status_code == 403
