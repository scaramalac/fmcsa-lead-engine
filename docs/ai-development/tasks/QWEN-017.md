# QWEN-017 — opportunity pipeline pure module

owner: OC-8
base_sha: 91e63bc50f0f9173be825bd3f7e07abb294863dd
branch: qwen/qwen-017-opportunity-pipeline
allowed files: app/opportunities.py (new), tests/test_opportunities.py (new)

## Context
P23 CRM + scheduling: pipeline/tasks/call-list are live; opportunities are the missing
close-loop object. This card is the pure domain logic — no schema, no API (CTO integrates).

## Implement
app/opportunities.py:
- STAGES ordered: prospect, contacted, engaged, negotiating, won, lost (+ 'disqualified').
- valid_transition(from_stage, to_stage) -> bool: forward-only along the order; any stage
  may go to lost/disqualified; won/lost/disqualified are terminal (no exits). Same-stage
  is not a transition.
- stage_of(events) — events list of {stage, at} — returns current stage or 'prospect' when
  empty; ignores invalid transitions (an invalid event does not move state).
- pipeline_summary(opps) — opps: list of {id, stage, value, updated_at}; returns per-stage
  count+value totals, plus stale count (updated older than stale_days=14 relative to a now
  parameter — never wall clock). Naive datetimes as UTC.
Tests: every valid/invalid transition pair boundary, terminal-stage exits rejected,
invalid events ignored in stage_of, stale boundary exactly at 14 days, empty inputs,
timezone mixing. Deterministic.

## Validation
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_opportunities.py --no-header -p no:warnings
then full suite. Paste real output.
