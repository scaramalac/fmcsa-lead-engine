# Lane n5-06-ingestrobust — Ingest robustness probe (worker slot oc-c)

Base: current master HEAD. Branch: oc/n5-06-ingestrobust-<your-worker-id>.

Fuzz the reply ingest paths (IMAP + S3) with malformed MIME, missing headers, huge bodies, null bytes, encoding declarations that lie, multipart boundary violations. Nothing should crash ingest or corrupt classification. Files: tests/test_n5_ingest.py + docs/coordination/findings/n5-06-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
