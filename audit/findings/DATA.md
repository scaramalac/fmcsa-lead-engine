# MODULE DATA — Integrity, storage, backup, retention

| Sub-check | Status | Evidence |
|---|---|---|
| SQLite WAL + busy_timeout both DBs | PASS | round 6-followup: outreach.db WAL+15000ms; leads-db busy_timeout added (fix deployed) |
| Migration idempotency | PASS | all migrations guarded column-exists checks; welcomed_at ordering bug found+fixed in closeout (create-table path) |
| Backup/restore | PASS | round 3: restore-to-scratch verified, RTO/RPO documented |
| FTS index integrity | PASS | rebuilt nightly in ingest; contentless-delete design; 2.26M rows indexed live |
| GDPR delete coverage | DOCUMENTED GAP | delete-lead does not erase lead from fmcsa registry re-ingest — surfaced to operator as business decision (suppression-on-delete proposal); suppression rows survive correctly (item 2b) |
| Audit log integrity | PASS | append-only audit_log with actor+IP (round 4 pagination fix) |
| Data corruption on concurrent access | PASS | single-writer SQLite + busy_timeout; BEGIN IMMEDIATE in multi-write paths |
