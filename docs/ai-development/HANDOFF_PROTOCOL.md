# Handoff Protocol — Devin ↔ Local Agent via GitHub

## The coordination loop

```
Devin writes task card (tasks/<ID>.md) → merges to master
    ↓
Stan copies the task card text into OpenCode
    ↓
OpenCode branches from exact SHA → implements → validates → opens PR
    ↓
CI runs full suite automatically
    ↓
Devin reviews (acceptance checklist) → requests changes OR merges
    ↓
Devin updates TASK_QUEUE.md status
```

GitHub is the only channel. No direct access to Stan's machine is assumed or needed;
the manual step (copying the task card into OpenCode) is the deliberate control point.

## PR requirements for local agents

- title: `[<TASK-ID>] <short description>`
- base: `master`
- description must contain:
  - task ID and card revision date
  - exact validation commands run and their REAL output (tail of pytest summary)
  - list of files changed with one-line justification each
  - anything ambiguous in the card and which interpretation was chosen
  - anything left incomplete and why

## Branch naming

`qwen/<task-id-lowercase>-<slug>` e.g. `qwen/qwen-001-text-utils-tests`

## Conflict avoidance

- file-level ownership declared in each task card; check TASK_QUEUE.md before starting
- if master moves forward while you work, rebase only if trivial; otherwise note it
  in the PR — Devin will handle the rebase during review
- never work on master directly, never reuse an old branch for a new task

## Escalation

If the local agent hits any of these, it stops and writes findings in a draft PR or
issue instead of improvising:
- instructions require touching prohibited files
- the full suite fails on the clean base SHA
- acceptance criteria contradict each other
- a security concern is discovered (report, don't fix)

## Automation roadmap (proposed, not yet active)

Phase 1 (now): manual copy-paste of task cards — the control point is intentional.
Phase 2: GitHub Issues as the queue — Devin opens one issue per task with the card in
  the body; OpenCode reads the issue; a `qwen-ready` label gates start. Removes the
  doc-merge step per task.
Phase 3: a small local PowerShell watcher script Stan runs that polls for issues
  labeled `qwen-ready` and prints them copy-paste-ready; PR events flow back through
  CI + Devin review automatically. No inbound connectivity to Stan's machine —
  outbound poll only, Ollama never exposed.
