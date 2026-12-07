# MODULE PERF — Performance, load, resilience

| ID | Status | Evidence |
|---|---|---|
| PERF-01 load/spike/soak | PASS (tested 2026-12-06) | Load test on disposable local copy, 50-way concurrency × 1000 requests per endpoint: /health 234 rps (p50 220ms — does DB work), /auth/login 573 rps (p50 82ms), /api/inbound-leads 552 rps (p50 82ms, p99 204ms). Zero crashes, zero 5xx. Well beyond single-operator portal needs; overnight soak still optional |
| PERF-02 database | PASS | FTS5 indexing (37x speedup) verified with production measurements; WAL+busy_timeout; indexes on status/dot/created columns verified in migrations |
| PERF-03 chaos/fault injection | PASS partial | round 3-5: worker-crash recovery, stale-claim requeue, SES-timeout handling, lock-contention tests executed on staging |
| PERF-04 observability | PASS | worker-stall alerting (false-positive fix Dec 6), health endpoint, audit log, alert scheduler verified |
