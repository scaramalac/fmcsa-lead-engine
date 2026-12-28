# QWEN-019 — regression tests: cross-workspace frequency guard at dispatch

owner: OC-1
base_sha: 56e47a1bfd50ba8209e3bc1d2c527e2dbc950ba4
branch: qwen/qwen-019-frequency-guard-tests
allowed files: tests/test_frequency_guard.py (new file ONLY)

## Context
PR #55 (merged) enforces a cross-workspace frequency guard at dispatch time: a contact
emailed recently through ANY workspace must not be hit again inside the cooldown window,
no matter which tenant's campaign is dispatching. Read the dispatch path in app/ses.py
(process_send_queue + enqueue), searching for the frequency/cooldown logic, and existing
dispatch tests for harness patterns.

## Implement
tests/test_frequency_guard.py, synthetic fixtures only:
1. Contact emailed 1h ago via workspace A's sender: workspace B's queued row to the same
   email defers (stays pending, not sent) when cooldown is active.
2. Same contact, last send older than the cooldown window: row sends normally.
3. Different contact same domain: unaffected (guard is per-recipient, not per-domain) —
   if implementation says otherwise, STOP and report, do not weaken the test.
4. First-touch vs followup: document actual behavior differences if the guard treats
   them differently.
Pin permissive sending_policy (pattern in tests/test_authority_control.py line ~51).
No wall-clock dependence beyond pinned policy, no network, synthetic emails only.

## Validation
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_frequency_guard.py --no-header -p no:warnings
then full suite. Paste real output.
