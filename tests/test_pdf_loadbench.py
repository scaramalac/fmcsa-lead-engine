"""PDF generation load/event-loop benchmark (lane n1-09, integrator-run).

Spec targets: generation < 3s, file < 3MB, concurrency must not block the event loop.
Kept CI-fast: threads, capped iterations.
"""
import statistics
import threading
import time

from app.fleetscore.pdfreport.engine import build_report

ROWS = [
    {"title": "DMARC", "value": 30, "max": 35, "status": "Quarantine policy published"},
    {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail published"},
    {"title": "DNSSEC", "value": 10, "max": 10, "status": "Authenticated"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]


def _snap(rows=None):
    return {
        "domain": "loadbench-example.test",
        "rows": rows if rows is not None else ROWS,
        "generated": "2026-12-30T00:00:00+00:00",
        "report_id": "bench",
    }


def test_single_generation_latency_and_size():
    times = []
    size = 0
    for _ in range(10):
        t = time.time()
        pdf = build_report(_snap(), {})
        times.append(time.time() - t)
        size = len(pdf)
    p50 = statistics.median(times)
    p95 = sorted(times)[int(len(times) * 0.95) - 1]
    assert p50 < 3.0, "p50 %.3fs exceeds 3s target" % p50
    assert p95 < 3.0, "p95 %.3fs exceeds 3s target" % p95
    assert size < 3 * 1024 * 1024, "size %d exceeds 3MB target" % size


def test_ten_concurrent_generations_walltime():
    errors = []

    def worker():
        try:
            build_report(_snap(), {})
        except Exception as exc:  # noqa
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    t = time.time()
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    wall = time.time() - t
    assert not errors
    assert wall < 10.0, "10 concurrent generations took %.2fs" % wall


def test_largest_realistic_report_within_targets():
    # the finding model caps at six findings; the largest realistic report is the
    # full six-finding zero-score input
    rows = [dict(r, value=0, status="No control published") for r in ROWS]
    t = time.time()
    pdf = build_report(_snap(rows), {})
    elapsed = time.time() - t
    assert elapsed < 3.0
    assert len(pdf) < 3 * 1024 * 1024


def test_memory_stable_across_20_generations():
    import resource
    for _ in range(3):
        build_report(_snap(), {})
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    for _ in range(20):
        build_report(_snap(), {})
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    growth_mb = (after - before) / 1024.0
    assert growth_mb < 100, "memory grew %.1fMB across 20 generations" % growth_mb


def test_generation_offloaded_from_event_loop():
    """Structural check: the report route must not run reportlab synchronously
    inside the async handler — generation must go through run_in_executor."""
    import inspect
    import app.fleetscore.routes as routes
    src = inspect.getsource(routes.report_pdf)
    assert "run_in_executor" in src, "report_pdf does not offload generation off the event loop"
