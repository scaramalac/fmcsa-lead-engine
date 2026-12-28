# Task QWEN-006 — Logging consistency in scripts/

| field | value |
|---|---|
| Task ID | QWEN-006 |
| Branch | `qwen/qwen-006-scripts-logging` |
| Base commit SHA | `34ea622e0c956c606abbcfbee4bbe2da66d3d2eb` |
| Files allowed to CREATE | none |
| Files allowed to MODIFY | `scripts/*.py` only — NOT scripts/agent-bridge/ |
| Files prohibited | everything else, in particular anything under `app/`, `tests/`, `scripts/agent-bridge/` |

## Implementation instructions

Standardize logging in the operational scripts:

- replace bare `print()` calls that report operational status/errors with the `logging`
  module at appropriate levels (INFO for progress, WARNING for degraded, ERROR for failure)
- keep print() where the output IS the script's product (e.g. a report printed to stdout
  for piping) — use judgment and explain choices in the PR
- one consistent format: `logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")` at entrypoints, module loggers via `logging.getLogger(__name__)`
- never log secrets, tokens, or full connection strings — audit each touched line
- zero behavior changes to control flow, arguments, or exit codes

## Acceptance criteria

- pytest suite passes unchanged
- each modified script still runs its `--help` (or no-arg usage) without error — paste evidence

## Validation command

```
python -m pytest -q tests/ --no-header -p no:warnings
```
