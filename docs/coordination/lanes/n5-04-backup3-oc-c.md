# Lane n5-04-backup3 — Backup hardening round-3 probe (worker slot oc-c)

Base: current master HEAD. Branch: oc/n5-04-backup3-<your-worker-id>.

Attack scripts/backup_outreach.py post-#314: whitespace-only passphrase handling, gpg-present-but-failing paths, partial-write rotation races, symlink attacks on backup dir, disk-full mid-encrypt. Verify fail-closed never leaves plaintext at rest in ANY failure path. Files: tests/test_n5_backup.py + docs/coordination/findings/n5-04-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
