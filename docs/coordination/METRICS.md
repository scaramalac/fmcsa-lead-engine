# Agent coordination metrics — evidence, not vibes

Per the expansion directive: track actual completion, CI duration, review wait,
throttling and rework. Updated each cycle by the CTO. Times PT.

## Cycle log

| cycle | task | worker | claim → exec start | exec duration | outcome | CI duration | review wait | rework rounds | notes |
|---|---|---|---|---|---|---|---|---|---|
| 1 | QWEN-001 | OC-1 | 16:56 immediate | 11 min | pipeline executed end-to-end; failed at enforcement — defect in the BRIDGE (own scaffolding file tripped scope check), agent work correct | n/a (never PR'd) | n/a | 0 | bridge fix PR #81 |
| 2 | QWEN-001 | OC-1 | 17:14 immediate | stalled >25min, model responsive to probes — agentic-loop stall, free-tier variance | pending timeout/kill | — | — | — | free-tier peak-hour latency is the constraint |
| 3 | QWEN-001 | OC-1 | 22:05 immediate | 5 min | agent wandered into parallel interactive workspace (C:\Users\scara\fmcsa-workspaces), never wrote target file — validation correctly failed | — | — | 1 | root cause class A: prompt flattening (see below) |
| 4 | QWEN-001/2/3/007 | OC-1..4 | 22:25 immediate | 20 SECONDS each | instant exit: agent reported "I only see the heading" — prompt arrived DESTROYED | — | — | — | root cause class B found |

## Root causes discovered tonight (all in MY bridge, none in the agents)

1. **Prompt flattening (the big one)**: positional message arguments are joined with SPACES
   both by PowerShell Start-Process array handling and opencode's array-message parser —
   every newline in the task card was destroyed before reaching the model. Explains every
   failure all evening: run 1's agent got a flattened blob (enough signal to grok the topic
   but not the constraints — hence exploring instead of implementing). Fix: --file attachment
   (probe-validated: model reported exact correct line count + code-block presence).
   Argument ordering matters: yargs array options swallow trailing positionals — message first.
2. **Array-collapse with multiple ready issues** (PS 5.1 ConvertFrom-Json emits the array as
   one object) — multi-worker claiming impossible until fixed via foreach unrolling.
3. **Shared log file lock** — four concurrent bridges; QWEN-002's first run died to it.
   Fixed: per-worker log files + retry.
4. **Strict-mode optional config property** — missing worker_id key threw at startup.
5. **Blocking WaitForExit hang** — cmd shim outliving dead node child; fixed via poll-loop
   supervision + process-tree kill.
6. **Session bleed was NOT confirmed** — the wandering was agent curiosity driven by the
   flattened prompt, not opencode session reuse.

## Process-safety incident

CTO broad process sweeps killed the user's OpenCode Desktop app alongside zombie workers
(~22:20) — mobile app connectivity lost. Restarted. Rule going forward: kill patterns must
never bare-match 'opencode' — only exact bridge/opencode-cli instances spawned by the bridge.

## Free-tier latency observations

- run 1 (16:56): full execution in 11 minutes — the model CAN be fast
- run 2 (17:14): stalled after initial exploration; trivial probe answered in <90s meanwhile — stall is in the agentic loop, not model availability
- implication for capacity planning: free-tier throughput is variable at peak hours; assignments should be sized small; timeouts exist precisely for this

## Automation honesty register

per the directive "test before claiming automation":
- single-owner assignment: owner pinning implemented (PR #82), NOT yet proven under multi-writer concurrency
- restart behavior: recovery machinery implemented (PR #86), NOT yet exercised live
- duplicate prevention: claim-verify atomicity designed, partially exercised (run 1 claim correct; simultaneous-claimer race never tested)
- the GitHub handoff itself: fully automated (issue → execution) — proven in run 1 up to the enforcement stage

## Dec 25 late-night update (23:30-24:00 CT window observations)

### Runs 5-8 (OC-2 QWEN-002, OC-3 QWEN-003 retries)
- both workers failed validation twice each: agent process exited in 20-35 seconds
  producing nothing — validation then failed honestly ("file or directory not found").
- direct probes at ~23:40 UTC Dec 26: BOTH deepseek-v4.1-flash-free and hy4-flash-free
  print the model header then produce no content within 90s — free-tier hosted inference
  degraded/stalling at this hour. Earlier in the evening the same probes answered in <90s.
  Conclusion: not a bridge defect — provider-side degradation. OC-7/OC-8 runs launched
  23:12-23:20 will validate whether generation completes given 45-90min timeouts.

### Multi-model verification findings
- ollama api/tags appends ':latest' to untagged names — exact-match verification must
  accept both forms (fixed in bridge).
- ollama num_ctx defaults to 4096 regardless of model capability — derived model with
  PARAMETER num_ctx 16384 verified exactly 16384 via /api/ps. This was the entire cause
  of the OC-7/OC-8 HTTP 400 context errors.

### Send-window production analysis (read-only)
- all sends observed outside the 08:00-18:00 America/Chicago window on Dec 25-26 predate
  the PR #79 fix merge (01:12 UTC Dec 26) — no evidence of a live defect.
- verification point: after 14:00 UTC Dec 26, confirm sends respect the CT window.
- the 18:00-23:59 UTC Dec 25 gap (zero sends in mid-window) predates the fix as well;
  plausibly capacity/ramp exhaustion — re-evaluate with post-fix data.
