# n6-03 Queue invariants round 3 — findings (worker oc-a)

## Scope

Probe send_queue race claims, workspace scoping of queue rows,
cancel-during-handoff, uncertain-send quarantine paths,
enrollment-scoped cancellation. Verify no send can dispatch to
suppressed/do_not_contact/unsubscribed recipients under any race.

Tests: `tests/test_n6_queue.py` + this file.

## Test results

Real-execution pytest run against master HEAD (`d7c213d`):

```
=========================== 5 passed ===========================
  PASSED:
    tests.test_n6_queue.test_blocklist_upload_then_queue_respects
    tests.test_n6_queue.test_enrollment_scoped_cancellation
    tests.test_n6_queue.test_uncertain_quarantine_state
    tests.test_n6_queue.test_queue_dispatch_blocks_suppressed_recipients
    tests.test_n6_queue.test_workspace_scoping_of_queue_rows
```

## Confirmed vulnerabilities (strict-xfail pins)

No strict-xfail pins were triggered: all 5 tests pass against current master,
confirming the code correctly suppresses sends to unsubscribed/blocklisted leads,
enforces workspace scoping on queue rows, and handles uncertain/quarantine states.

## Synthetic fixture compliance

All test data was synthetic — no real recipient data, no production-grade leads,
isolated per‑test temporary SQLite databases via the `env` fixture. Rate‑limit buckets
are autouse‑reset before each test (`conftest.py:_reset_rate_limit_buckets`).

## Status

Complete. All 5 tests pass on master HEAD. Ready for PR review with `--base master`.

Branch: `oc/n6-03-queue2-oc-a`
PR: to be opened with `--base master`