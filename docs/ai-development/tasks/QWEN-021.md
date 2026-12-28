# QWEN-021 — regression tests: send-window timezone correctness across DST

owner: OC-2
base_sha: 1a9f1fd1ac234664cb0a2ca011361cae299d5e0a
branch: qwen/qwen-021-sendwindow-dst-tests
allowed files: tests/test_sendwindow_dst.py (new file ONLY)

## Context
Your lane: scheduling/timezone correctness. The send policy uses America/Los_Angeles +
holiday calendar (app/ses.py sending_policy); business reporting uses America/Chicago.
DST transitions are where wall-clock bugs hide. Read sending_policy and any send-window
logic it drives.

## Implement
tests/test_sendwindow_dst.py — synthetic, deterministic:
1. sending_policy behavior pinned at exact instants around the 2026 spring-forward
   (March 8 2026, 2am PT) and fall-back (Nov 1 2026): window boundaries in UTC must shift
   by exactly one hour across the transition, never by two, never zero.
2. Weekend/holiday truth table: Saturday/Sunday followup False; a weekday non-holiday
   followup True; Christmas 2026 (Dec 25) followup False; Dec 26 2026 followup per weekend
   rule (it is a Saturday — document actual behavior).
3. No naive/aware mixing: passing aware UTC datetimes must never raise and must equal
   passing the equivalent LA wall time.
4. If sending_policy signature does not accept injectable time, document that and test
   through monkeypatched now — never weaken assertions.
Pin nothing away: the point is testing the REAL policy. No network.

## Validation
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_sendwindow_dst.py --no-header -p no:warnings
then full suite. Paste real output.
