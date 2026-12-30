# Lane n5-03-classifyrace — classify_reply race probe (worker slot oc-b)

Base: current master HEAD. Branch: oc/n5-03-classifyrace-<your-worker-id>.

OC-3 documented classify_reply as the remaining unprotected read-then-write path. Construct concurrent classify operations against the same reply and pin the observable failure mode (500s, lost updates, inconsistent state). Files: tests/test_n5_classifyrace.py + docs/coordination/findings/n5-03-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
