# QWEN-025 — business-hours task scheduling pure module

owner: OC-8
base_sha: 1a9f1fd1ac234664cb0a2ca011361cae299d5e0a
branch: qwen/qwen-025-task-scheduler
allowed files: app/task_scheduling.py (new), tests/test_task_scheduling.py (new)

## Context
P23 calendar/scheduling is the remaining open piece. This is the pure logic core —
no schema, no API (CTO integrates).

## Implement
app/task_scheduling.py using zoneinfo (never fixed offsets):
- next_business_slot(after, duration_minutes, tz_name, start_hour=8, end_hour=18,
  weekdays=(0..4), skip_days=set of date objects) -> datetime: earliest slot starting at
  or after `after` that fits ENTIRELY within business hours on a business day not in
  skip_days. Aware in, aware out.
- schedule_tasks(tasks, tz_name, now, horizon_days=14) — tasks: list of {id,
  duration_minutes, earliest, priority} — greedy priority-ordered packing into sequential
  business slots, returns {id: slot_start}; unschedulable within horizon omitted.
  Deterministic tie-break by id.
Tests: weekend jump, DST spring-forward day (23h) correctness, skip_days honored,
duration crossing end_hour rolls to next day, exact boundary at start/end hour,
priority ordering, tie determinism, empty input, naive input treated as UTC or rejected
explicitly — document choice.

## Validation
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_task_scheduling.py --no-header -p no:warnings
then full suite. Paste real output.
