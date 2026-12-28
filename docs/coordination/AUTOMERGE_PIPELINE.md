# Auto-merge pipeline (Stan-approved 2026-12-27)

## Lane A — auto-merge WITHOUT CTO line-read
Applies when ALL hold:
1. Diff touches ONLY tests/** and/or docs/** (mechanical check, scripted)
2. CI green on the head commit
3. One adversarial reviewer pass with verdict CLEAN (no unaddressed findings)
4. Assertion-genuineness scan clean (no hardcoded/tautological/weakened patterns — scripted heuristics + reviewer)
5. No removals of existing test assertions

Process: reviewer posts verdict → scripted scope+scan verification → merge directly. CTO reviews merged-batch summaries asynchronously; anything suspicious gets post-merge review.

## Lane B — full pipeline (unchanged)
Production code (app/**, static/**, scripts/**, ingest.py), migrations-adjacent, anything mixed:
CTO diff read + verification (browser for visual) + independent review for anything touching tenant/consent/sending semantics. Existing standing authorization categories apply.

## Hard exclusions (never auto-merge, Stan approval required)
Sending logic/limits, auth/permissions/tenant isolation, consent/unsubscribe/suppression, migrations/destructive, infrastructure/credentials, live campaigns, privilege expansion.

## Failure response
If a Lane-A merge is later found defective: the responsible reviewer's verdicts are weighted down, the defect class is added to the scripted scan, and the fix ships with a regression test.


## Amendment 2026-12-27 (Stan-approved)

Lane-A reviewer-verdict requirement DROPPED for test-only PRs. Evidence: 2+ hours, zero verdicts from 4 free-model reviewers despite failover/time-boxing — orientation overhead and wedge-prone long chains. Merge gate is now: mechanical scope check (tests/docs only) + weasel scan + assertion count + green CI. Risk accepted: occasional worthless test file, zero production impact, reversible.
