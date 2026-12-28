# Task QWEN-003 — Unit tests for profitability pure calculations

| field | value |
|---|---|
| Task ID | QWEN-003 |
| Branch | `qwen/qwen-003-profitability-tests` |
| Base commit SHA | `bc1fada604d6511f4d1aacc34af93e0c935eb084` |
| Files allowed to CREATE | `tests/test_profitability_units.py` |
| Files allowed to MODIFY | none |
| Files prohibited | everything else — `app/profitability.py` may NOT be modified even if you find a bug (report it in the PR description instead) |

## Implementation instructions

Read `app/profitability.py` in full first. Write pytest unit tests for its pure
calculation logic — the parts that transform rows into totals, margins and rates —
using in-memory sqlite fixtures (the established pattern in tests/ uses
`sqlite3.connect(":memory:")` plus manual schema; follow the fixture style of the
existing test files you read, but create ONLY your own file). Cover at minimum:

- empty input produces zeroed totals, not exceptions
- a single synthetic send+revenue combination produces the exact expected margin
  arithmetic (compute the expectation by hand in the test comments)
- aggregation across multiple rows sums correctly — no double counting when the same
  logical entity appears in two rows
- date-window filtering: rows outside since/until are excluded; boundary rows on the
  exact window edge follow the documented inclusivity of the implementation
- division-by-zero edges: zero sends with nonzero revenue (or vice versa) produce a
  defined result, never an exception

If any behavior above is genuinely ambiguous in the implementation, implement the
conservative reading and document the ambiguity in the PR description.

## Acceptance criteria

- validation output pasted in PR, all pass
- expectations computed by hand, never copied from function output (no golden-copy tests)

## Validation command

```
python -m pytest -q tests/test_profitability_units.py --no-header -p no:warnings
```
