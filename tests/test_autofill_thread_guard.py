"""Round-25 adversarial finding: duplicate plan/commit requests spawned duplicate worker
threads on the same job. The guard must serialize execution per job id."""
import threading
import time

from app.cyber2027_api import _spawn_job_thread, _active_job_ids


def test_duplicate_spawn_is_prevented():
    started = []
    release = threading.Event()

    def slow_job(job_id):
        started.append(job_id)
        release.wait(5)

    assert _spawn_job_thread(99001, slow_job) is True
    time.sleep(0.1)  # let the first thread actually start
    assert _spawn_job_thread(99001, slow_job) is False  # duplicate refused
    release.set()
    time.sleep(0.3)
    assert started == [99001]  # exactly one execution happened


def test_guard_releases_after_thread_completion():
    def fast_job(job_id):
        pass

    assert _spawn_job_thread(99002, fast_job) is True
    for _ in range(50):
        if 99002 not in _active_job_ids:
            break
        time.sleep(0.05)
    assert 99002 not in _active_job_ids
    # after completion a fresh spawn is allowed again (resume-after-crash semantics)
    assert _spawn_job_thread(99002, fast_job) is True


def test_distinct_jobs_run_concurrently():
    started = []
    release = threading.Event()

    def slow_job(job_id):
        started.append(job_id)
        release.wait(5)

    assert _spawn_job_thread(99003, slow_job) is True
    assert _spawn_job_thread(99004, slow_job) is True  # different job — not blocked
    time.sleep(0.2)
    release.set()
    assert sorted(started) == [99003, 99004]


def test_thread_crash_still_releases_guard():
    def crashing_job(job_id):
        raise RuntimeError("boom")

    assert _spawn_job_thread(99005, crashing_job) is True
    for _ in range(50):
        if 99005 not in _active_job_ids:
            break
        time.sleep(0.05)
    assert 99005 not in _active_job_ids  # no permanent leak after a crash
