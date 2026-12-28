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
whose status isn't `ready`.

## Worker model (four-session expansion, Dec 25)

Assignments are PRE-ALLOCATED by the CTO — never first-come-first-claimed. Every
taskcard carries `owner: OC-N`; a bridge instance configured as worker OC-N claims
only its own cards. One task per worker at a time, enforced by the sequential
bridge loop. After the pilot (QWEN-001) merges, at most THREE simultaneous writing
workers (OC-1..OC-3); OC-4+ are read-only/review lanes unless explicitly promoted.

Writer isolation requirements per assignment:
- separate clone at the pinned SHA in `C:\agent-work\<TASK-ID>` — never a shared checkout
- dedicated branch `qwen/<task-slug>` per card
- temp database/files per run; no `.env`, no production data, no real credentials
- non-overlapping file allowlists across simultaneous cards — the CTO enforces this
  at assignment time (QWEN-002/003 both write only their own new test file; QWEN-004
  owns static/index.html+styles.css exclusively while active, so it stays HELD if any
  other card touches those files)

## Sequencing

QWEN-001 is the validation assignment — it exists to prove the local pipeline end
to end (clone → branch → implement → validate → PR → review → merge). QWEN-002/003
are RELEASED to OC-2/OC-3 — pilot QWEN-001 merged Dec 26 (PR #70). The base SHA in both cards is green-master bc1fada604d6511f4d1aacc34af93e0c935eb084. Cards are released by adding
the `agent-ready` label to their issue — an unlabeled issue is invisible to every
bridge by design.
