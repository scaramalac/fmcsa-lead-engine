# Task QWEN-001 — Unit tests for spintax() and smart_case()

Validation assignment: proves the local pipeline end to end with zero production risk.

| field | value |
|---|---|
| Task ID | QWEN-001 |
| Branch | `qwen/qwen-001-text-utils-tests` |
| Base commit SHA | `d0930bf93af88d33fe6d1dc638bcb62e2b607b03` |
| Files allowed to CREATE | `tests/test_text_utils.py` |
| Files allowed to MODIFY | none |
| Files prohibited | everything else — in particular `app/outreach.py` may NOT be modified, even if you find a bug in it (report it in the PR description instead) |
| Depends on | nothing |
| Estimated effort | 1–2 hours of agent time |

## Implementation instructions

Write pytest unit tests for two pure functions in `app/outreach.py`:

### 1. `spintax(text: str) -> str` (line ~1203 at the pinned base — verify, line numbers drift)

Spintax expands `{a|b|c}` groups by randomly choosing one alternative. Read the
implementation first. Cover at minimum:

- a string with no braces returns unchanged
- a single group `{one|two|three}` always produces exactly one of the three alternatives
- deterministic coverage of BOTH alternatives: control the choice — `spintax` uses
  `random.choice` internally, so monkeypatch `random.choice` (the module attribute, which
  the function's local `import random as _rnd` resolves to) to return the first alternative,
  assert that exact output; then to return the last alternative, assert that exact output.
  NO probabilistic assertions (they flake at rate 2^-199 and violate the deterministic
  acceptance bar). PLUS one uncontrolled invariant test: over 200 iterations of a
  2-alternative group with real randomness, EVERY output is one of the valid alternatives
  (membership invariant — deterministic pass, not a both-appear probabilistic one)
- multiple groups in one string each expand independently: `{a|b} x {c|d}` results match
  the pattern `^[ab] x [cd]$`
- nested groups like `{a|{b|c}}` eventually expand fully — result contains no `{` or `}`
  after expansion (test the outer-inner expansion behavior the while-loop implements)
- alternatives containing `{{variable}}` double-brace placeholders are NOT treated as
  nested spintax groups — e.g. `{hi {{name}}|hello {{name}}}` picks an alternative and
  keeps `{{name}}` intact in the output
- empty string input returns empty string
- a lone `{` with no closing brace returns unchanged (no exception)

### 2. `smart_case(name: str) -> str` (line ~1218 at the pinned base — verify, line numbers drift)

Normalizes ALL-CAPS or all-lower company names to title case with exceptions. Cover at minimum:

- `"ACME TRUCKING"` → `"Acme Trucking"`
- `"acme trucking"` → `"Acme Trucking"`
- `"SMITH AND SONS LLC"` → contains `"and"` lowercase and `"LLC"` uppercase
- `"ABC INC."` handling — `Inc.` stays uppercase per the acronym list
- already-mixed-case input like `"Acme Trucking"` returns unchanged (the isupper/islower
  guard means mixed case passes through — verify this actual behavior, don't assume)
- empty string and `None` input — check what the implementation actually does for each
  (read the code: `(name or "")`) and assert the real behavior
- `"TRUCKING OF AMERICA"` → `"of"` lowercase

### Rules for the tests

- import with `from app.outreach import spintax, smart_case` — verify this import works;
  if importing `app.outreach` has side effects that break under pytest, look at how
  existing tests in `tests/` import from the app and follow that exact pattern
- no database, no network, no fixtures needed — these are pure functions
- do NOT seed random or mock anything
- every test must assert real behavior of the existing implementation; if you believe
  the behavior is WRONG (e.g. a genuine bug), still assert the actual behavior and add
  a `# KNOWN-ISSUE:` comment explaining why, plus describe it in the PR — never change
  the implementation

## Acceptance criteria

1. `tests/test_text_utils.py` exists with at least 15 test functions total
2. validation command passes (below)
3. no other file modified or created
4. each test asserts meaningful behavior — no tautologies

## Validation commands

```powershell
# Windows PowerShell, repo root, venv activated:
$env:AWS_EC2_METADATA_DISABLED="true"
python -m pytest -q tests/test_text_utils.py --no-header -p no:warnings
python -m pytest -q tests/ --no-header -p no:warnings
```

Both must pass; the second proves nothing else broke. Paste the tail of both outputs
into the PR description.

## Handoff instructions

```
git checkout d0930bf93af88d33fe6d1dc638bcb62e2b607b03
git checkout -b qwen/qwen-001-text-utils-tests
# ... implement ...
git add tests/test_text_utils.py
git commit -m "[QWEN-001] unit tests for spintax and smart_case"
git push origin qwen/qwen-001-text-utils-tests
# open PR against master, title: "[QWEN-001] Add unit tests for spintax and smart_case"
```
