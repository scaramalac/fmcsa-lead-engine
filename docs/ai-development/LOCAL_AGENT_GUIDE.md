# Local Agent Guide — DeepSeek/OpenCode on Windows

How Stan's local AI environment fits into development of this repository.

## Environment

- OpenCode Desktop (local inference, no per-token cost) serving DeepSeek3 27B
- OpenCode — autonomous coding agent driving the model
- Windows 11, PowerShell
- GitHub — the ONLY coordination channel between agents

## Setup (one-time, PowerShell)

```powershell
# 1. Clone the repository (once)
cd $env:USERPROFILE
mkdir dev -ErrorAction SilentlyContinue
cd dev
git clone https://github.com/scaramalac/fmcsa-lead-engine.git
cd fmcsa-lead-engine

# 2. Python 3.11+ required — check
python --version

# 3. Create virtualenv and install dev dependencies
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install pytest httpx

# 4. Verify the test harness works BEFORE any assignment
$env:AWS_EC2_METADATA_DISABLED="true"
python -m pytest -q tests/ --no-header -p no:warnings
# Expected: 600+ passed, 1 skipped. If this fails on a clean checkout,
# STOP and report — do not attempt to fix the suite yourself.
```

If execution policy blocks the venv activation:
```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

## Working on an assignment

1. Copy the full assignment text into OpenCode.
2. OpenCode must create the exact branch named in the task card, from the exact SHA.
3. Implement, run the validation commands, open a PR — never merge it.
4. PR title must start with the task ID, e.g. `[QWEN-001] Add unit tests for spintax`.
5. Paste real validation output into the PR description.
6. Devin reviews, requests changes or merges. Never merge yourself.

## Limits of the local environment

- No network access to production, no credentials — by design.
- sqlite tests run fully locally; anything needing AWS/SES must use the existing
  fake/stub patterns in the test suite (study tests/ for examples).
- If a task turns out to need prohibited files, STOP and write that in the PR as a
  partial result — partial honest work is valuable; silent scope violations are not.
