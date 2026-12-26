# QWEN-024 — regression tests: data integrity invariants

owner: OC-7
base_sha: 1a9f1fd1ac234664cb0a2ca011361cae299d5e0a
branch: qwen/qwen-024-data-integrity-tests
allowed files: tests/test_data_integrity.py (new file ONLY)

## Context
Your lane: backend data integrity. The reconcile module compares provider/local truth;
these invariants protect the funnel. Synthetic fixtures, disposable DBs.

## Implement
tests/test_data_integrity.py:
1. Orphaned queue rows: send_queue rows whose enrollment was hard-deleted must never
   dispatch (document actual behavior — if they DO dispatch, STOP and report as a finding).
2. Duplicate enrollment prevention: same dot+campaign+contact enrolled twice — document
   whether schema/logic prevents it; if prevented, prove second insert fails or is ignored.
3. Queue rows never reference nonexistent sender accounts at dispatch time — row with a
   disabled/deleted sender must defer or error explicitly, never send through a substitute
   identity (pinned-sender rule, PR #53).
4. cancelled rows are immutable: a cancelled queue row must never transition back to
   pending/sent by any enqueue cycle.
Pin permissive sending_policy. No network, no wall-clock.

## Validation
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_data_integrity.py --no-header -p no:warnings
then full suite. Paste real output.
