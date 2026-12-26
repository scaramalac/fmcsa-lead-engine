# Work Allocation — Devin vs Local DeepSeek/OpenCode

## Permanently retained by Devin (never delegate)

- system architecture and cross-module integration
- critical business logic: sending engine, submission paths, capacity/planner
- database migrations and schema changes
- authentication, authorization, workspace/tenant isolation, role enforcement
- production infrastructure, deploys, rollbacks, secrets
- security reviews and security-sensitive code paths
- final code review and merge decisions on every PR
- release validation against acceptance criteria

## Suitable for local delegation

- unit tests for pure/isolated functions
- regression tests reproducing a described defect (with a spec, not production access)
- integration tests using synthetic data only
- documentation (operator guides, module docs, docstrings)
- code cleanup: dead code removal, duplication extraction (small, scoped)
- UI improvements in `static/` that don't touch workspace scoping logic
- form validation and error-message quality (frontend)
- logging improvements in non-critical modules
- accessibility (ARIA, contrast, keyboard nav) in `static/`
- static-analysis-driven fixes (after Devin triages the report)
- test fixtures and factories
- developer tooling scripts

## Assignment sizing rules

- one task = one concern, completable in a single OpenCode session
- prefer tasks where correctness is mechanically verifiable (tests exist or are the deliverable)
- never assign two tasks touching the same file concurrently
- file-level ownership: the task card lists allowed files; everything else is prohibited

## Current allocation rationale

The local agent (DeepSeek V4.1 Flash free tier via OpenCode Desktop, no per-token cost) is well suited to well-specified,
mechanically-verifiable work. It is not suitable for judgment-heavy integration,
security-sensitive code, or anything requiring production context. Devin credit
savings come from offloading the volume work (tests, docs, cleanup); Devin keeps
the leverage work (architecture, review, release).
