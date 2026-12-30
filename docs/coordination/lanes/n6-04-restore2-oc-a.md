# Lane n6-04-restore2 — Backup restore drill round 2 (worker slot oc-a)

Base: current master HEAD. Branch: oc/n6-04-restore2-<your-worker-id>.

Probe restore path: corrupted gpg archives, wrong passphrase, truncated downloads, schema-version mismatch, key rotation scenarios, restore-into-nonempty-db. Verify fail-closed everywhere and no plaintext residue. tests/test_n6_restore.py + docs/coordination/findings/n6-04-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
