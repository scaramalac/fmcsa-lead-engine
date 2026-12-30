"""Shared test isolation fixtures.

Rate-limiter isolation: the middleware's per-IP minute buckets are process-global
in-memory state. The suite runs thousands of requests through one TestClient IP —
without per-test reset, aggregate POST volume across UNRELATED tests trips the 240/min
limiter and tests fail on ordering luck rather than behavior (master red dec 28 when the
suite crossed the threshold). No test in the suite depends on cross-test bucket
accumulation — the rate-limit tests assert the middleware exists in source, not cross-test 429 behavior.
Resetting before each test is isolation, not weakening: each test still faces the real
limiter for its own requests.
"""
import pytest


@pytest.fixture(autouse=True)
def _reset_rate_limit_buckets():
    try:
        from app.main import _rate_buckets
        _rate_buckets.clear()
    except Exception:
        pass
    try:
        from app.fleetscore import booking as _bk
        _bk._BOOK_RATE.clear()
    except Exception:
        pass
    try:
        from app.fleetscore import booking as _bk
        _bk._BOOK_RATE.clear()
    except Exception:
        pass
    yield
    try:
        from app.main import _rate_buckets
        _rate_buckets.clear()
    except Exception:
        pass
