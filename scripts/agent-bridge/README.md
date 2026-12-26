# Agent Bridge — OpenCode Desktop ↔ GitHub coordination

Outbound-only polling design: the Windows machine reaches OUT to GitHub; nothing
reaches in. No open ports, no webhooks, no exposed services.

## How it works

```
Devin (cloud)                     Stan's Windows machine
─────────────                     ──────────────────────
creates issue with
label `agent-ready`    ──────►    poller sees it (gh issue list)
+ ```taskcard block               verifies trusted author
                                  claims atomically (`agent-claimed`)
                                  clones at pinned base SHA
                                  runs: opencode run --model … --auto
                                  enforces file scope against the diff
                                  runs allowlisted pytest validation
                                  pushes branch, opens DRAFT PR
◄────── review ◄──────            labels `agent-in-review`, comments evidence
```

Review corrections: Devin comments on the draft PR; when correction cycles are
needed Devin updates the issue or creates a follow-up assignment. The bridge never
executes anything from PR comments.

## One-time setup on the Windows machine (~10 minutes)

1. **Prerequisites** — verify in PowerShell:
   ```powershell
   git --version            # any recent git
   gh --version             # GitHub CLI — winget install GitHub.cli if missing
   python --version         # 3.11+ — needed to run the validation suite
   opencode --version       # OpenCode Desktop CLI
   ```
2. **Authenticate GitHub CLI** (one time, browser flow):
   ```powershell
   gh auth login
   ```
   Pick GitHub.com → HTTPS → login in browser. This is what lets the bridge read
   issues, push branches and open draft PRs. Credentials stay in the OS credential
   store — never in the repo.
3. **Python test environment** (one time):
   ```powershell
   cd C:\
   python -m venv agent-venv
   C:\agent-venv\Scripts\Activate.ps1
   pip install pytest fastapi httpx uvicorn
   ```
   If `python3` is not on PATH but `python` is, the allowlist already accepts both.
4. **Copy the config** and edit if needed:
   ```powershell
   cd <repo>\scripts\agent-bridge
   copy agent-bridge.config.example.json agent-bridge.config.json
   ```
   The `model` field must contain `deepseek-v4.1-flash-free` verbatim — the bridge
   refuses to start otherwise (never silently substitute a paid model).
5. **Dry-run first** — proves the wiring without executing anything:
   ```powershell
   powershell -File Invoke-AgentBridge.ps1 -Once -DryRun
   ```
   Expected: it finds the assignment issue, parses the taskcard, prints what it
   would run, and exits clean.
6. **Run for real**:
   ```powershell
   powershell -File Invoke-AgentBridge.ps1
   ```

## Controls

- **Emergency stop**: create an empty file named `STOP` in this directory —
  the bridge exits at the next poll boundary. Delete to resume.
- **Status display**: the console shows idle/claim/run/validate/PR states live.
- **Logs**: `logs/bridge-YYYYMMDD.log` plus per-task `TASK-out/err/validation.log`.
- **Timeouts**: 45 minutes hard kill per assignment (config).
- **Trusted authors**: only issues authored by accounts in `trusted_authors` are
  ever acted on.
- **File-scope enforcement**: any diff touching files outside the task card's
  allowed list is rejected wholesale — never partially merged.
- **Validation allowlist**: the only executable string from issue content is a
  pytest invocation matching a strict pattern. Nothing else can execute, ever.
- **Interruption recovery**: a crashed bridge leaves the `agent-claimed` label in
  place, so a half-done task is never double-executed; CTO triages and either
  un-labels for retry or closes the issue.

## Security model

- Nothing executes from PR comments, issue comments, or free-text prose — only the
  structured ```taskcard block of a trusted-author issue, and even then only the
  pytest validation string (allowlisted) plus the fixed `opencode run` invocation.
- No credentials in the repo: gh auth lives in the OS credential store.
- No inbound exposure: the design is poll-only.
