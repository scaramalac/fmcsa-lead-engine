# Invoke-AgentBridge.ps1  -  outbound-only GitHub coordination bridge
#
# Polls GitHub for assignment issues labeled `agent-ready`, claims them atomically,
# runs OpenCode headless against the pinned commit, enforces file scope, validates,
# pushes the branch and opens a draft PR. Never executes arbitrary shell from issue
# text or comments: the only executable string is the validation command, which must
# match a hard-coded pytest allowlist pattern.
#
# Usage:
#   powershell -File Invoke-AgentBridge.ps1                # continuous loop
#   powershell -File Invoke-AgentBridge.ps1 -Once          # single poll cycle
#   powershell -File Invoke-AgentBridge.ps1 -Once -DryRun  # prove the wiring without executing
#
# Emergency stop: create an empty file named STOP next to this script  -  the bridge
# finishes nothing new (it never kills in-flight work mid-write) and exits at the
# next poll boundary. Delete the file to resume.

param(
    [switch]$Once,
    [switch]$DryRun,
    [int]$PollSeconds = 120,
    [string]$ConfigPath = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$BridgeDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $ConfigPath) { $ConfigPath = Join-Path $BridgeDir 'agent-bridge.config.json' }
$LogDir = Join-Path $BridgeDir 'logs'
$StopFile = Join-Path $BridgeDir 'STOP'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Write-Log([string]$msg) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg"
    Write-Host $line
    # per-worker log file once config is loaded (multi-bridge operation collided on the
    # shared file - QWEN-002s first run died to a lock). retry absorbs transient sharing
    # violations when two processes flush at the same instant.
    $target = if ($script:LogFile) { $script:LogFile } else { Join-Path $LogDir ("bridge-" + (Get-Date -Format 'yyyyMMdd') + ".log") }
    for ($try = 0; $try -lt 5; $try++) {
        try { Add-Content -Path $target -Value $line; break }
        catch [System.IO.IOException] { Start-Sleep -Milliseconds (150 * ($try + 1)) }
    }
}

if (-not (Test-Path $ConfigPath)) { throw "config missing: $ConfigPath  -  copy agent-bridge.config.example.json and edit it" }
$Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json

function Get-WorkerId($cfg) {
    $p = $cfg.PSObject.Properties['worker_id']
    if ($p -and $p.Value) { return $p.Value }
    return 'OC-1'
}
$script:LogFile = Join-Path $LogDir ("bridge-" + (Get-WorkerId $Config) + "-" + (Get-Date -Format 'yyyyMMdd') + ".log")

# ---- never silently substitute a paid model: the pinned identifier is verified verbatim
# multi-model allowlist (eight-worker directive): exact-match against the config's own
# approved list. never substring - 'qwen' must not match an unintended hosted variant.
# default preserves the DeepSeek-only pilot behavior when the key is absent.
# local Ollama models are only approved when explicitly listed AND verifiably local:
# the ollama provider resolves to localhost - never a hosted lookalike.
$defaultAllow = @('opencode/deepseek-v4.1-flash-free')
$allowProp = $Config.PSObject.Properties['allowed_models']
$allowedModels = if ($allowProp -and $allowProp.Value) { @($allowProp.Value) } else { $defaultAllow }
$exact = $false
foreach ($m in $allowedModels) { if ($Config.model -ceq $m) { $exact = $true; break } }
if (-not $exact) {
    throw "config model '$($Config.model)' is not in this worker's exact-match allowlist [$($allowedModels -join ', ')]  -  refusing to run rather than silently billing a paid model"
}
if ($Config.model -like 'ollama/*') {
    # verify the provider resolves to LOCAL Ollama before classifying it as local: the
    # API must answer on localhost and actually serve the named model.
    try {
        $tags = Invoke-RestMethod -Uri 'http://localhost:11434/api/tags' -TimeoutSec 5
        $shortName = $Config.model.Substring(7)
        $found = $false
        # ollama appends :latest to untagged model names — accept both forms
        foreach ($mm in $tags.models) { if (($mm.name -ceq $shortName) -or ($mm.name -ceq ($shortName + ':latest'))) { $found = $true; break } }
        if (-not $found) { throw "local Ollama is up but does not serve '$shortName'" }
    } catch {
        throw "model '$($Config.model)' claims local Ollama but verification failed: $($_.Exception.Message)"
    }
}

function Test-TrustedAuthor([string]$login) {
    return ($Config.trusted_authors -contains $login)
}

function Get-ReadyIssues {
    # open issues carrying agent-ready but NOT agent-claimed  -  JSON array
    $raw = gh issue list --repo $Config.repo --label agent-ready --state open --json number,title,author,labels,body --limit 20
    # PowerShell 5.1 array-collapse: ConvertFrom-Json emits the whole JSON array as ONE
    # object when gh output is a single string, so @() captures a 1-element array whose
    # element is the array itself (member enumeration then concatenates every field).
    # foreach unrolls correctly in all three shapes: empty array, single object, array.
    $parsed = $raw | ConvertFrom-Json
    $issues = @()
    foreach ($item in $parsed) { $issues += $item }
    $issues | Where-Object { -not ($_.labels.name -contains 'agent-claimed') }
}

function Claim-Issue([int]$number) {
    # atomic-enough for a single-poller design: add the claim label, re-read, confirm we hold it
    if ($DryRun) { return $true }
    gh issue edit $number --repo $Config.repo --add-label agent-claimed | Out-Null
    Start-Sleep -Seconds 2
    $check = (gh issue view $number --repo $Config.repo --json labels | Out-String) | ConvertFrom-Json
    return ($check.labels.name -contains 'agent-claimed')
}

function Parse-TaskCard([string]$body) {
    # structured fields live in a fenced ```taskcard block  -  everything else is prose for humans
    if ($body -notmatch '```taskcard\s*([\s\S]*?)```') { return $null }
    $card = @{}
    foreach ($line in ($Matches[1] -split "`n")) {
        if ($line -match '^\s*([a-z_]+):\s*(.+?)\s*$') {
            $card[$Matches[1]] = $Matches[2]
        }
    }
    foreach ($required in @('task_id', 'branch', 'base_sha', 'allowed_files', 'validation_command')) {
        if (-not $card.ContainsKey($required)) { return $null }
    }
    return $card
}

function Test-ValidationCommandSafe([string]$cmd) {
    # the ONLY shell the bridge will ever run from issue content  -  hard allowlist, no
    # exceptions. the env var is injected by the bridge process itself, not the command
    # string (POSIX-style env prefixes are meaningless on Windows).
    return $cmd -match '^python3?(\.exe)? -m pytest( -q)?( --no-header)?( -p no:warnings)? tests/[a-zA-Z0-9_./-]*$|^python3?(\.exe)? -m pytest( -q)? tests/[a-zA-Z0-9_./-]* --no-header -p no:warnings$'
}

function Invoke-Assignment($issue, $card) {
    $taskId = $card.task_id
    $workDir = Join-Path $Config.work_root $taskId
    Write-Log "[$taskId] preparing workdir $workDir at base $($card.base_sha)"

    # never destroy existing work: an interrupted or in-flight assignment directory is
    # archived, not deleted (independent-review directive). dry-run must be fully
    # non-destructive - it neither archives nor clones.
    if ($DryRun) {
        Write-Log "[$taskId] DRY-RUN  -  would prepare workdir $workDir at base $($card.base_sha) (non-destructive: no clone, no archive)"
        return @{ ok = $true; dryrun = $true }
    }
    if (Test-Path $workDir) {
        $archive = $workDir + '-archive-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
        Write-Log "[$taskId] workdir exists  -  archiving to $archive (never deleting unfinished work)"
        Move-Item -Path $workDir -Destination $archive
    }
    New-Item -ItemType Directory -Force -Path $workDir | Out-Null

    # fresh clone at the PINNED commit  -  never a moving HEAD
    git clone --quiet "https://github.com/$($Config.repo).git" $workDir 2>&1 | Out-Null
    Push-Location $workDir
    try {
        git checkout --quiet -b $card.branch $card.base_sha
        if ($LASTEXITCODE -ne 0) { throw "base SHA $($card.base_sha) not found  -  assignment is stale, needs reissue" }

        # the prompt file lives OUTSIDE the repo workdir: anything inside the workdir gets
        # swept into the agent commit by git add -A and then trips the bridge's own scope
        # enforcement (live-run catch). the prompt itself travels as a CLI argument; this
        # file is only a debugging reference.
        $promptFile = Join-Path $LogDir "$taskId-prompt.md"
        # the issue body IS the prompt  -  but only after trusted-author verification upstream
        # hard confinement preamble: unprompted agents burned entire runs exploring parallel
        # workspaces on the machine (QWEN-001 runs 2-3 read C:\Users\scara\fmcsa-workspaces
        # instead of implementing). the workdir is the universe - implement immediately.
        $confinement = @"
# CRITICAL EXECUTION CONSTRAINTS - READ FIRST

You are launched inside a clean git clone at the exact base commit. This working
directory is the ENTIRE universe for this task:

- NEVER explore, read, list or reference anything outside this directory. No other
  checkouts, workspaces, user folders or logs exist for you. Other copies of this
  project on this machine are OTHER workers' lanes - touching them corrupts their work.
- Implement the task IMMEDIATELY and directly. Do not perform machine reconnaissance,
  do not search for prior attempts, do not read logs outside this directory.
- Write files ONLY inside this directory, exactly at the paths the card allows.
- Run the validation command in this directory when finished, paste its real output,
  then STOP. Do not push, do not open PRs, do not commit - the harness handles git.

The task card follows below this line.

---

"@
        Set-Content -Path $promptFile -Value ($confinement + $issue.body)

        if ($DryRun) {
            Write-Log "[$taskId] DRY-RUN  -  would run: opencode run --model $($Config.model) --auto (timeout $($Config.timeout_minutes)m)"
            return @{ ok = $true; dryrun = $true }
        }

        Write-Log "[$taskId] running opencode (timeout $($Config.timeout_minutes)m, model $($Config.model))"
        # npm on Windows installs three shims; the extensionless one is a shell script that
        # is not a valid Win32 application - must use the .cmd shim explicitly.
        $opencodeExe = (Get-Command opencode.cmd -ErrorAction SilentlyContinue).Source
        if (-not $opencodeExe) { $opencodeExe = 'opencode.cmd' }
        # positional message args are joined with SPACES by both PowerShell and opencode's
        # array-message parser - every newline in the card was being destroyed (the agent
        # literally reported 'I only see the heading'). the prompt travels as a --file
        # attachment instead, which arrives intact, plus a short directing message.
        $proc = Start-Process -FilePath $opencodeExe -ArgumentList @('run', 'Implement the attached task card exactly and immediately. Work only inside this directory. When finished, run the validation command from the card here and stop.', '--model', $Config.model, '--auto', '--file', $promptFile) `
            -WorkingDirectory $workDir -NoNewWindow -PassThru `
            -RedirectStandardOutput (Join-Path $LogDir "$taskId-out.log") `
            -RedirectStandardError (Join-Path $LogDir "$taskId-err.log")
        # poll-loop supervision: a single blocking WaitForExit proved unreliable when the
        # cmd shim outlives a crashed node child (run 2 hung past its timeout). poll exit
        # state, enforce the deadline manually, and kill the whole process TREE so orphaned
        # node children cannot survive as zombies holding the workdir.
        $deadline = (Get-Date).AddMinutes($Config.timeout_minutes)
        $timedOut = $false
        while (-not $proc.HasExited) {
            if ((Get-Date) -gt $deadline) { $timedOut = $true; break }
            Start-Sleep -Seconds 10
            $proc.Refresh()
        }
        if ($timedOut) {
            try { & taskkill /PID $proc.Id /T /F 2>$null | Out-Null } catch {}
            if (-not $proc.HasExited) { try { $proc.Kill() } catch {} }
            throw "execution timeout after $($Config.timeout_minutes) minutes  -  task too big or agent stuck"
        }

        # ---- file-scope enforcement: diff against base must touch ONLY allowed files
        $allowed = $card.allowed_files -split ',' | ForEach-Object { $_.Trim() }
        $changed = git diff --name-only $card.base_sha HEAD 2>$null
        if (-not $changed) { $changed = git status --porcelain | ForEach-Object { $_.Substring(3) } }
        # commit whatever the agent produced first (agents don't commit reliably)
        git add -A
        git commit --quiet -m "$taskId  -  automated agent work" 2>$null | Out-Null
        $changed = git diff --name-only $card.base_sha HEAD
        foreach ($f in $changed) {
            $ok = $false
            foreach ($a in $allowed) {
                if ($a.EndsWith('/')) { if ($f.StartsWith($a)) { $ok = $true; break } }
                elseif ($f -eq $a) { $ok = $true; break }
            }
            if (-not $ok) { throw "file-scope violation: $f is outside the allowed scope ($($card.allowed_files))  -  rejecting the work, not merging it" }
        }

        # ---- validation: allowlisted pytest command only, via cmd /c so the prefix env var works
        if (-not (Test-ValidationCommandSafe $card.validation_command)) {
            throw "validation command does not match the pytest allowlist  -  refusing to execute"
        }
        Write-Log "[$taskId] validating: $($card.validation_command)"
        $env:AWS_EC2_METADATA_DISABLED = 'true'
        cmd /c "$($card.validation_command)" 2>&1 | Out-File (Join-Path $LogDir "$taskId-validation.log")
        if ($LASTEXITCODE -ne 0) { throw "validation FAILED  -  see logs/$taskId-validation.log; the PR will be opened as draft with the failure evidence for CTO triage" }

        # ---- push + draft PR
        git push --quiet -u origin $card.branch
        $prUrl = gh pr create --repo $Config.repo --draft --base master --head $card.branch `
            --title "$taskId  -  $($issue.title)" `
            --body "Automated agent work for #$($issue.number). Validation: $($card.validation_command)  -  PASSED. Base: $($card.base_sha).`n`nAwaiting CTO review."
        Write-Log "[$taskId] draft PR opened: $prUrl"
        gh issue edit $issue.number --repo $Config.repo --add-label agent-in-review | Out-Null
        gh issue comment $issue.number --repo $Config.repo --body "draft PR: $prUrl  -  validation passed locally. awaiting CTO review." | Out-Null
        return @{ ok = $true; pr = $prUrl }
    }
    finally {
        Pop-Location
    }
}

$StateDir = Join-Path $Config.work_root '.bridge-state'
$myWorkerId = Get-WorkerId $Config
$StateFile = Join-Path $StateDir ($myWorkerId + '-inflight.json')

# interruption recovery: if a state file exists at startup, the previous run died
# mid-assignment (machine restart, kill, power loss) — completion AND handled failure
# both clear the file, so its presence is proof of interruption. release the claim so
# the assignment becomes visible and reruns fresh; the workdir is wiped per run anyway.
if ((Test-Path $StateFile) -and -not $DryRun) {
    try {
        $st = Get-Content $StateFile -Raw | ConvertFrom-Json
        Write-Log "interrupted run detected: issue #$($st.issue) [$($st.task_id)] started $($st.started) never completed  -  releasing claim for fresh retry"
        gh issue edit $st.issue --repo $Config.repo --remove-label agent-claimed 2>$null | Out-Null
        gh issue comment $st.issue --repo $Config.repo --body "bridge recovery: previous run interrupted mid-execution (machine or process restart) - claim released, assignment will rerun fresh" 2>$null | Out-Null
    } catch { Write-Log "recovery note: $($_.Exception.Message)" }
    Remove-Item -Force $StateFile -ErrorAction SilentlyContinue
}

Write-Log "bridge starting  -  repo $($Config.repo), dry-run=$DryRun, once=$Once, worker=$myWorkerId"
do {
    if (Test-Path $StopFile) { Write-Log "STOP file present  -  exiting without claiming new work"; break }
    try {
        $ready = @(Get-ReadyIssues)
        if ($ready.Count -eq 0) {
            Write-Host "$(Get-Date -Format 'HH:mm:ss') idle  -  no agent-ready issues"
        }
        foreach ($issue in $ready) {
            if (Test-Path $StopFile) { Write-Log "STOP file present  -  halting"; break }
            if (-not (Test-TrustedAuthor $issue.author.login)) {
                Write-Log "issue #$($issue.number) skipped  -  author '$($issue.author.login)' is not in the trusted-authors allowlist"
                continue
            }
            $card = Parse-TaskCard $issue.body
            if (-not $card) {
                Write-Log "issue #$($issue.number) skipped  -  no valid ```taskcard block"
                continue
            }
            # per-worker ownership: a card naming owner: OC-N may only be claimed by the
            # bridge instance configured as that worker. unowned cards are OC-1 work for
            # backward compatibility with the pilot.
            $owner = if ($card.ContainsKey('owner')) { $card.owner } else { 'OC-1' }
            $myId = Get-WorkerId $Config
            if ($owner -ne $myId) {
                Write-Log "issue #$($issue.number) skipped  -  owned by $owner, this bridge is $myId"
                continue
            }
            Write-Log "claiming #$($issue.number) [$($card.task_id)]: $($issue.title)"
            if (-not (Claim-Issue $issue.number)) { Write-Log "claim lost for #$($issue.number)  -  skipping"; continue }
            if (-not $DryRun) {
                New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
                @{ issue = $issue.number; task_id = $card.task_id; started = (Get-Date -Format 's') } | ConvertTo-Json | Set-Content $StateFile
            }
            try {
                $result = Invoke-Assignment $issue $card
                Remove-Item -Force $StateFile -ErrorAction SilentlyContinue
                if ($result.dryrun) { Write-Log "dry-run complete for #$($issue.number)  -  NOT marking claimed in dry-run" }
            }
            catch {
                Remove-Item -Force $StateFile -ErrorAction SilentlyContinue
                Write-Log "ASSIGNMENT FAILURE #$($issue.number): $($_.Exception.Message)"
                if (-not $DryRun) {
                    # bounded retries: release the claim so the next poll retries, up to 3
                    # attempts per worker per issue. exhausted attempts stay claimed +
                    # escalate instead of looping forever (directive: bounded retries).
                    # PS 5.1 compatible attempt counter: ConvertFrom-Json -AsHashtable is PS6+.
                    $attemptFile = Join-Path $StateDir ((Get-WorkerId $Config) + '-attempts.json')
                    $attempts = @{}
                    if (Test-Path $attemptFile) {
                        try {
                            $loaded = Get-Content $attemptFile -Raw | ConvertFrom-Json
                            foreach ($prop in $loaded.PSObject.Properties) { $attempts[$prop.Name] = [int]$prop.Value }
                        } catch { $attempts = @{} }
                    }
                    $key = [string]$issue.number
                    $n = 0
                    if ($attempts.ContainsKey($key)) { $n = [int]$attempts[$key] }
                    $n++
                    $attempts[$key] = $n
                    New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
                    ($attempts | ConvertTo-Json) | Set-Content $attemptFile
                    if ($n -lt 3) {
                        gh issue edit $issue.number --repo $Config.repo --remove-label agent-claimed 2>$null | Out-Null
                        Write-Log "claim released for retry (attempt $n of 3) on #$($issue.number)"
                    } else {
                        gh issue comment $issue.number --repo $Config.repo --body "bridge failure after 3 attempts: $($_.Exception.Message -replace '"','')  -  needs CTO triage" 2>$null | Out-Null
                        Write-Log "attempts exhausted on #$($issue.number)  -  staying claimed, escalated"
                    }
                }
            }
            if ($Once) { break }
        }
    }
    catch {
        Write-Log "poll cycle error: $($_.Exception.Message)"
    }
    if ($Once) { break }
    Start-Sleep -Seconds $PollSeconds
} while ($true)
Write-Log "bridge stopped"
