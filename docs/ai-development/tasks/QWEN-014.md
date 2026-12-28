# QWEN-014 — regression tests: enrollment pause/resume rewind semantics

owner: OC-1
base_sha: fdf5769985a8826238f8114014acc08d4cc15df8
branch: qwen/qwen-014-enrollment-rewind-tests
allowed files: tests/test_enrollment_rewind.py (new file ONLY)

## Context
PR #94 (merged) made queue cancellation enrollment-scoped and added resume rewind:
pausing an enrollment cancels only ITS send_queue rows (stamped enrollment_id), and
resuming rewinds the enrollment step so the cancelled step is re-staged rather than
silently skipped. Read app/workspace_api.py (enrollment_status_api pause/resume/close),
app/ses.py (enqueue stamping + dispatch), and tests/test_enrollments_api.py for the
existing harness pattern.

## Implement
New file tests/test_enrollment_rewind.py with synthetic fixtures only:
1. Two enrollments same campaign different contacts: pausing enrollment A cancels only
   A's rows; B's rows stay pending.
2. Pause after step 1 staged → resume → the cancelled step is re-staged (not skipped):
   assert the enrollment step rewinds and a NEW queue row for the cancelled step appears
   on the next enqueue cycle, per the +rewound marker semantics in the implementation.
3. Close is terminal: closed enrollment rows cancel and resume on closed is a no-op or error.
4. Legacy unstamped rows (enrollment_id NULL) still cancel by dot+campaign fallback.
5. Cross-workspace isolation: same dot_number enrolled in another workspace's campaign —
   its rows are never touched.
Pin a permissive sending_policy via monkeypatch (see tests/test_enrollments_api.py for the pattern).
No wall-clock dependence, no network, synthetic dot numbers/emails only.

## Validation
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_enrollment_rewind.py --no-header -p no:warnings
then the full suite. Paste real output in the PR. If implementation behavior contradicts
a test you believe is correct, STOP and report — never weaken assertions.
