# MODULE PERF — Performance, load, resilience

| ID | Status | Evidence |
|---|---|---|
| PERF-01 load/spike/soak | NOT TESTED | sustained load test never run — needs agreed window + thresholds; recommend staging-only Locust run as a scheduled follow-up. Interim evidence: search path benchmarked (8.9s→0.24s after FTS5, 2.26M rows), portal serves sub-100ms on hot paths |
| PERF-02 database | PASS | FTS5 indexing (37x speedup) verified with production measurements; WAL+busy_timeout; indexes on status/dot/created columns verified in migrations |
| PERF-03 chaos/fault injection | PASS partial | round 3-5: worker-crash recovery, stale-claim requeue, SES-timeout handling, lock-contention tests executed on staging |
| PERF-04 observability | PASS | worker-stall alerting (false-positive fix Dec 6), health endpoint, audit log, alert scheduler verified |
