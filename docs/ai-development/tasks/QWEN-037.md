# QWEN-037 — round-7 assignment

owner: OC-2
base_sha: 8af320bfc85d0ad399fa8dd8f912ca6a313d4681
status: assigned

flaky-test root cause: test_positive_control_next_step_sends ordering dependency. Read-only analysis first; test-side fix only.

Standard rules apply: AGENTS.md in full, exact base SHA, only the files listed,
synthetic fixtures, never weaken tests, full suite before draft PR, paste real validation output.
