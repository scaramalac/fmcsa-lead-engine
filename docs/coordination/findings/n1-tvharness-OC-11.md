# n1 Turnstile/DNS live-validation harness (OC-11)

- Lane card: `git show origin/master:docs/coordination/lanes/n1-11.md`
- Branch: `oc/tvharness` (cut from `df2ef4f1c3000b65e12a4cfc481407e1a6c0c71d`)
- Scope: diagnostics only; no application code modified.

## Delivered
- `scripts/validate_score_surface.py` — operator-run, read-only harness (stdlib only).
  - Checks (5): `GET /score` 200; `GET /score/api/sample-report` serves PDF (`application/pdf`, `%PDF` magic); `POST /score/api/check` with deliberately invalid/missing turnstile token (`token=""`, correct shape incl. domain/consent/consentVersion/ref) is rejected with correct error shape (`403`, `{"detail":"Verification expired or unavailable. Please verify again."}` per `app/fleetscore/routes.py` `DENIED`); `GET /book` 200; report endpoint cache headers (`Cache-Control` contains `no-store`, `X-Robots-Tag` contains `noindex`).
  - Prints `PASS/FAIL <name> | <evidence>` per check; exits non-zero if any FAIL.
  - Accepts base URL as argv; usage in docstring / `--help`.
- `tests/test_validate_surface.py` — mocked HTTP layer (monkeypatched `urllib.request.urlopen`), synthetic only. Covers all-pass, all-fail/exit-nonzero, argv/usage handling.

## Validation
- `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_validate_surface.py --no-header -p no:warnings` => `4 passed in 10.83s`
- Lane command: `AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/ --no-header -p no:warnings -x` => **1 failed, 96 passed in 194.19s (0:03:14)**, stopped at first failure (`-x`).
  - Failure (unrelated, env/subprocess on Windows; no app code changed): `tests/test_adversarial.py::test_auth04_no_reset_tokens_exist` — `FileNotFoundError: [WinError 2] The system cannot find the file specified` from `subprocess.Popen` (`C:\Python314\Lib\subprocess.py:1553`).
  - My new test file passes in isolation; failure is outside allowed/changed surface.

## Blocker / note
- Full-suite `-x` run did not reach green due to pre-existing/environmental `test_adversarial.py::test_auth04_no_reset_tokens_exist` FileNotFoundError on this Windows runner. No product-code changes made; harness + its tests are green.
