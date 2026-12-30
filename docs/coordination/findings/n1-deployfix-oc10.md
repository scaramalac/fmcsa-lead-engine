# Deploy script dependency installation (n1-10 / OC-10)

## Scope
- Lane card: `git show origin/master:docs/coordination/lanes/n1-10.md` (read via FETCH_HEAD after fetch; local origin/master ref lock prevented ref update)
- Base: `df2ef4f1c3000b65e12a4cfc481407e1a6c0c71d`
- Branch: `oc/deployfix`

## Changes
- `scripts/deploy_production.sh`: added `venv/bin/pip install -r requirements.txt` after `git fetch/reset` and before `sudo systemctl restart fmcsa.service` so deploys install requirements idempotently; command is in `set -e` flow so pip failure fails the deploy loudly.
- `tests/test_deploy_script.py`: static inspection asserting git reset -> pip install requirements -> service restart ordering.

## Validation
- `python -m pytest tests/test_deploy_script.py -q` -> `1 passed, 6 warnings in 19.63s`
- `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/ --no-header -p no:warnings -x` (from lane card) -> `1 failed, 96 passed in 43.79s`, stopped at first failure.
  - Failure: `tests/test_adversarial.py::test_auth04_no_reset_tokens_exist` (`FileNotFoundError: [WinError 2] The system cannot find the file specified` from `subprocess.run(["grep", ...])` in that test; Windows env missing `grep`). Unrelated to deploy-script change; no files outside allowed scope touched.

## Notes / blockers
- Full-suite `-x` validation blocked by Windows-env-specific missing `grep` in pre-existing test; new test passes.
- Followed script's existing minimal convention and kept change minimal; did not alter service name, backup/rotation, or restart behavior.
- No files modified outside allowed scope (`scripts/deploy_production.sh`, `tests/test_deploy_script.py`, this findings file).
