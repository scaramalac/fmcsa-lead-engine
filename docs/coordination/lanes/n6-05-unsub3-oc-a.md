# Lane n6-05-unsub3 — Unsubscribe compliance round 3 (worker slot oc-a)

Base: current master HEAD. Branch: oc/n6-05-unsub3-<your-worker-id>.

RFC8058 one-click edge cases, plus-addressed recipients, domain-wide vs per-email opt-out interactions, global blocklist upload interactions, re-enrollment of suppressed leads through every path. tests/test_n6_unsub.py + docs/coordination/findings/n6-05-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
