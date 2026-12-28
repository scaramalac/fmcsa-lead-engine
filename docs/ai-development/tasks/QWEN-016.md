# QWEN-016 — response-time analytics pure module

owner: OC-8
base_sha: fdf5769985a8826238f8114014acc08d4cc15df8
branch: qwen/qwen-016-response-time-module
allowed files: app/response_time.py (new), tests/test_response_time.py (new)

## Context
P22 SLA tracking ships in pieces: app/sla.py (merged, PR #97) computes SLA state for one
thread. This card is the analytics counterpart: given rows of inbound/outbound messages,
compute per-thread FIRST-RESPONSE times in minutes — the distribution the SLA badge and
inbox analytics will consume. Pure logic, no schema, no API.

## Implement
app/response_time.py:
- first_response_minutes(thread_events, business_hours_only=False) — thread_events is a
  list of dicts {direction: 'in'|'out', at: datetime}; returns minutes from first inbound
  to first subsequent outbound reply, or None if unanswered. naive datetimes treated as UTC.
  Outbound BEFORE the first inbound does not count. Multiple cycles: use FIRST inbound only.
- summarize_threads(mapping thread_id -> events, target_minutes=240) -> dict with counts:
  answered/unanswered, within_target count, median/ p90 minutes of answered, and per-thread
  state keyed by thread_id using app.sla.sla_state for consistency.
Tests: boundary exactly at target, unanswered, reply-before-inbound corruption, multi-cycle
threads, empty input, timezone-naive vs aware mixing, business_hours flag pass-through.
Deterministic — no wall clock, no randomness.

## Validation
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_response_time.py --no-header -p no:warnings
then full suite. Paste real output.
