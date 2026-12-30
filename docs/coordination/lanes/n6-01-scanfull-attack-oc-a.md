# Lane n6-01-scanfull-attack — Scan-full ingest adversarial probe (worker slot oc-a)

Base: current master HEAD. Branch: oc/n6-01-scanfull-attack-<your-worker-id>.

Attack the batch-3 ingest hardening (PR #325): squashed-regex matching, HTML fallback extraction, lying-CTE handling, scan-full on huge bodies. Hunt for remaining opt-out escapes, false-positive suppression of legitimate replies, extraction crashes, scan performance pathology. tests/test_n6_scanfull.py + docs/coordination/findings/n6-01-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
