# Task Queue — Local Agent Assignments

Pickup is AUTOMATED: assignments are GitHub issues labeled `agent-ready` carrying a
```taskcard block; the bridge on Stan's machine (scripts/agent-bridge) claims and
executes them. This queue is the planning view — the issue is the operative artifact.

Statuses: `ready` (can start) · `assigned` · `in-review` · `merged` · `blocked`

| ID | title | status | priority | effort | files allowed |
|---|---|---|---|---|---|
| QWEN-001 | unit tests: spintax + smart_case | ready | high (validation run) | S | tests/test_text_utils.py (new) |
| QWEN-002 | unit tests: clock helpers + parse_offset | ready | medium | S | tests/test_clock_utils.py (new) |
| QWEN-003 | unit tests: profitability pure calculations | ready | medium | M | tests/test_profitability_units.py (new) |
| QWEN-004 | accessibility sweep of static/index.html | ready | medium | M | static/index.html, static/styles.css |
| QWEN-005 | docstrings + module docs for app/alerts.py, app/reconcile.py | ready | low | S | app/alerts.py, app/reconcile.py (comments/docstrings only) |
| QWEN-006 | logging consistency in scripts/ | ready | low | S | scripts/*.py |

Each task card is in `docs/ai-development/tasks/<ID>.md`. Do not start a task
whose status isn't `ready`; do not start two tasks at once.

## Sequencing

QWEN-001 is the validation assignment — it exists to prove the local pipeline end
to end (clone → branch → implement → validate → PR → review → merge). Do not start
QWEN-002+ until QWEN-001 is merged.
