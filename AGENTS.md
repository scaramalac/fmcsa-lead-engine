# AGENTS.md — Instructions for AI Coding Agents

This repository is developed by multiple AI agents coordinated through GitHub.
Read this file fully before writing any code.

## Agent roles

| agent | role |
|---|---|
| Devin (cloud) | lead architect, integration manager, final technical reviewer |
| DeepSeek via OpenCode Desktop (Stan's local Windows machine) | delegated implementation tasks — see docs/ai-development/TASK_QUEUE.md; pickup is automated through scripts/agent-bridge |

## Non-negotiable production protections

Local agents must NEVER:

- access production credentials, servers, or databases
- send real emails or SMS messages
- change live campaign configuration
- deploy anything anywhere
- merge their own pull requests
- disable, weaken, or skip existing tests or safeguards
- modify files outside their assigned scope (see your task card)

## Golden rules for every contribution

1. Branch from the exact commit SHA named in your task card — never from a moving HEAD.
2. Touch only the files your task card lists as allowed. If you believe you must touch
   anything else, STOP and note it in the PR description instead.
3. Never weaken tests, remove assertions, hardcode expected results, or mark incomplete
   work as finished. If a test cannot pass honestly, say so in the PR.
4. Never use real recipient data in tests — synthetic fixtures only.
5. Run the validation commands in your task card and paste their real output into the
   PR description.
6. Keep changes minimal and focused. Follow the surrounding code style.
7. No new dependencies unless the task card explicitly approves them.
8. Database migrations, authentication, sending logic, and workspace/permission code
   are permanently assigned to Devin — never modify them even if they look wrong;
   report instead.

## Repository facts

- Python 3.11+, FastAPI + sqlite, vanilla JS frontend in `static/`
- Tests: `AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/ --no-header -p no:warnings`
  (must pass in full before you open a PR — currently 600+ tests)
- Business timezone: America/Chicago; all time math must be IANA-aware (`zoneinfo`) —
  never use fixed UTC offsets or host-local time
- Multi-tenant: workspace separation is a hard security boundary. Every query touching
  sends, replies, templates, or analytics must respect workspace scoping. When in
  doubt, read `app/workspace_api.py` and `app/workspaces.py` for the established pattern.
- Sending paths all route through one shared authorized submission mechanism. There is
  no legitimate reason to add a second one — ever.

## How tasks reach you

See `docs/ai-development/TASK_QUEUE.md`. Your task card contains: task ID, branch name,
base commit SHA, allowed/prohibited files, implementation instructions, acceptance
criteria, validation commands, and handoff instructions. If anything is ambiguous,
implement the conservative interpretation and document the ambiguity in your PR.
