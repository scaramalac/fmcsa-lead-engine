# Lane n5-05-unsub2 — Unsubscribe/compliance round-2 probe (worker slot oc-a)

Base: current master HEAD. Branch: oc/n5-05-unsub2-<your-worker-id>.

Attack RFC 8058 one-click + suppression interplay: unsubscribed lead later replies positively — correct behavior? Re-enrollment attempts against suppressed leads. Token forgery/replay across tenants. Global blocklist vs workspace suppression precedence. Files: tests/test_n5_unsub.py + docs/coordination/findings/n5-05-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
