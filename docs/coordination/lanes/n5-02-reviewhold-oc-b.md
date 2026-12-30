# Lane n5-02-reviewhold — Suppress-and-review hold probe (worker slot oc-b)

Base: current master HEAD. Branch: oc/n5-02-reviewhold-<your-worker-id>.

Attack the negative-review hold path: leads suppressed pending operator review must NEVER receive mail from any send path (queue claim, campaign enrollment, re-enrollment, manual send). Try race conditions: review-flag set concurrently with queue claim. Pin any leak. Files: tests/test_n5_reviewhold.py + docs/coordination/findings/n5-02-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
