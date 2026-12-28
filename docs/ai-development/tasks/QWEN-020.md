# QWEN-020 — call-list prioritization pure module

owner: OC-8
base_sha: 56e47a1bfd50ba8209e3bc1d2c527e2dbc950ba4
branch: qwen/qwen-020-calllist-priority
allowed files: app/calllist_priority.py (new), tests/test_calllist_priority.py (new)

## Context
P23's call list is live but ordering is crude. This is the pure ranking logic — no schema,
no API (CTO integrates). Input is per-contact engagement signals; output is a stable
priority ordering with explainable reasons.

## Implement
app/calllist_priority.py:
- score_contact(signals) — signals dict: opens (int), last_open_at (datetime|None),
  replied_positive (bool), replied_negative (bool), last_reply_at, sends (int),
  authority_active (bool). Returns (score, reasons:list[str]).
  Rules: negative reply → score 0, reason 'do not call: negative reply' (suppresses all).
  positive reply is the strongest signal. recent opens (<=48h) boost; each open counts
  with diminishing returns (e.g. first open full weight, later opens half). authority_active
  small boost. Deterministic — document the exact weights in the docstring.
- rank_call_list(contacts, now) — contacts: list of dicts with 'dot' + signals; returns
  sorted list of (dot, score, reasons), ties broken deterministically by dot ascending.
  Zero-score contacts excluded. naive datetimes as UTC; now injected never wall clock.
Tests: suppression by negative reply dominates everything, positive-beats-opens,
recency boundary exactly at 48h, diminishing returns ordering, tie determinism,
empty input, timezone mixing.

## Validation
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_calllist_priority.py --no-header -p no:warnings
then full suite. Paste real output.
