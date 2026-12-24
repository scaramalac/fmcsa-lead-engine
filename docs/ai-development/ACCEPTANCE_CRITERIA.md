# Acceptance Criteria — All Local Contributions

Every PR from the local agent is reviewed against this checklist, plus any
task-specific criteria in the task card.

## Mechanical gates (must all pass)

1. Full suite green: `AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/ --no-header -p no:warnings`
   — zero failures, no reduced test counts, no skipped tests added without justification.
2. Branch starts from the exact task-card SHA (`git merge-base` verifies).
3. Diff touches only allowed files — verified with `git diff --name-only <base>...HEAD`.
4. No new dependencies in requirements.txt unless pre-approved.
5. No secrets, credentials, hostnames, or real recipient data anywhere in the diff.
6. PR title starts with the task ID; validation output pasted in description.

## Quality gates (human/Devin judgment)

7. Tests actually assert behavior — no tautologies (`assert True`), no hardcoded
   expectations copied from implementation output, no exception-swallowing.
8. New tests fail when the code is broken (spot-checked by mutation: reviewer
   temporarily breaks the implementation and confirms red).
9. Deterministic: no dependence on wall-clock time, randomness without seeds,
   network, or host timezone. Timezone-sensitive expectations must hold in
   UTC, America/Los_Angeles, America/New_York, America/Chicago.
10. Minimal diff — no drive-by reformatting of untouched code.
11. Style matches surrounding code.

## Automatic rejection triggers

- any modification to `app/ses.py` sending paths, `app/google_auth.py`,
  `app/workspaces.py` permission logic, migrations, or CI workflow files
  (unless the task card explicitly names them)
- any test deleted or weakened
- `pytest.ini`/config changes that alter collection or strictness
- merge or force-push attempts
