# QWEN-011 — P22 SLA computation module (OC-8, small-context card)

| field | value |
|---|---|
| Task ID | QWEN-011 |
| Owner | OC-8 |
| Base commit SHA | `master` HEAD at assignment time — verify with `git rev-parse origin/master` after fetch |
| Branch | `qwen/qwen-011-sla-computation` |
| Allowed files | `app/sla.py` (new), `tests/test_sla.py` (new) |
| Prohibited | everything else — no schema changes, no inbox code, no UI |

## Deliverable 1 — `app/sla.py` (pure logic, under 120 lines)

First-response SLA computation for inbox threads. Pure functions, no database, no imports
beyond stdlib + zoneinfo:

- `sla_state(first_inbound_at, first_outbound_reply_at, now, business_hours_only=False, target_minutes=240) -> dict`
- returns `{"state": "pending"|"met"|"breached", "due_at": <iso str or None>, "minutes_elapsed": int, "minutes_remaining": int}`
- semantics: due = first_inbound_at + target_minutes. "met" if a reply went out before due;
  "breached" if now > due with no reply; "pending" otherwise.
- timestamps: ISO strings, timezone-aware; naive input treated as UTC. Use zoneinfo,
  never fixed offsets. business_hours_only=False for MVP (parameter reserved).
- edge cases: missing first_inbound_at -> state "pending", due_at None; reply before
  inbound (data corruption) -> treat as met.

## Deliverable 2 — `tests/test_sla.py` (minimum 10 tests)

cover: met exactly at boundary, breached by one minute, pending before due, missing
inbound, reply-before-inbound corruption case, naive-vs-aware timestamp mixing,
cross-timezone correctness (America/Chicago input vs UTC now), zero/negative target.

## Validation

```
python -m pytest -q tests/test_sla.py --no-header -p no:warnings
AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/ --no-header -p no:warnings
```

Both green. If the full suite shows failures in files you did not touch, merge origin/master
first — do not report them as yours.

## Handoff

commit `[QWEN-011] SLA computation module`, push -u origin qwen/qwen-011-sla-computation,
gh pr create --draft --base master with validation output. Reply with head SHA + PR URL.
