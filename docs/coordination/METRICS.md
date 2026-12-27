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

## Dec 26 00:30 CT — direct REST coordination channel (bridge superseded)

### The direct channel
- `opencode serve` exposes a full REST API: POST /session, POST /session/:id/message
  (model pinned per-message), GET /session/:id/message. Validated end-to-end at 23:55:
  instruction posted, assistant reply received in 75s, ZERO human relay.
- driver at C:\agent-work\oc-direct\oc.py: per-worker session registry + pinned models
  (OC-1..6 deepseek, OC-7 hy4, OC-8 ollama/qwen27-16k).
- the POST blocks during generation — treat timeout as sent-async, verify via GET.
- tool-using messages carry no text parts — read tool-call parts to observe real progress
  (OC-7 verified mid-implementation via grep tool calls in its clone).
- hosted free-tier degradation is intermittent, not constant: 23:40 probes stalled,
  23:55+ generations completing normally.

### Pilot round trip COMPLETE
- PR #70 merged 23:33: issue → implementation → review → correction → merge.
  QWEN-001 in master. Correction cycle executed by the agent exactly as designed.

### OC-5 independent review integration
- finding 1 (processing-row false cancel): already fixed by PR #88 — reviewer tree predated it
- findings 2+3 (enrollment-scoped cancellation, resume step loss): VALID, fixed in PR #94
  (merged 00:25) — additive queue migration enrollment_id, scoped cancellation with legacy
  fallback, exactly-once step rewind. 745/1 green.

## 2026-12-26 morning — iceman era, direct channel at full production

- Server wedge root cause established: the `opencode serve` event loop wedges (suspected during machine network flaps) and ALL sessions stop generating — including local qwen. Hosted free-model "degradation" observed overnight was largely this wedge, not the providers. Fix: kill pid on port 4199, relaunch with GH_TOKEN in env; sessions persist.
- All workers repinned to `opencode/iceman-free` per Stan directive (OC-8 explicitly; others transparently after deepseek/hy4 proved independently stalled).
- PR cycle throughput 3:55-4:55am: 8 PRs merged in 60 min — #96 (QWEN-010 mobile preview component, OC-6), #97 (QWEN-011 SLA module, OC-8), #98 (QWEN-004 a11y sweep, OC-1), #99 (QWEN-008 audience isolation tests, OC-7), #89 (QWEN-007 DNS honesty correction, OC-4), #100 (P18 mobile preview integration + browser-verified fixes, CTO), #101 (QWEN-013 audience filter panel, OC-6), #102 (QWEN-005 docstrings, OC-1).
- Browser verification loop proven: independent testing agent verified #100 in real Chromium across two rounds, catching 5 defects total (resize listener, link-styled inert unsubscribe, dishonest width label, cache-bust, stale label) — all fixed before merge. Stan's "verify in a real browser" mandate is now structurally embedded for UI work.
- Review quality catches: PR #103 (OC-7) charset corruption (em-dash → U+FFFD mojibake in 4 spots) + deleted operator comments; PR #104 (OC-4) test-isolation violation (real AWS SES send attempt during tests — prohibited networked provider call) + wrong-fixture domain validation failure. Both bounced back through the direct channel with precise corrections.
- Worker environment caveat: Windows cp1252 + Py3.14 asyncio cause 8 pre-existing local test failures unrelated to product code — CI (Linux) is the green arbiter; workers correctly documented these as environmental.
- Suite: 782+ tests passing on master (CI green).

## 2026-12-26 mid-morning — factory at steady state

- 20 PRs merged in 10 hours (midnight-10am PST): 3 CTO integration PRs (mobile preview, SLA inbox, audience filter) + 17 worker PRs across all 8 lanes. Zero defective merges — 3 corrections bounced (charset corruption, test-isolation violation, wrong fixture), all fixed by workers and re-verified.
- Review bottleneck measurable: workers now deliver in 7-25 min per card; review+browser-verify is the constraint. Browser verification adds ~5 min per visual PR but has caught 8 pre-merge defects.
- Dispatch-error incident: re-assigned already-merged QWEN-019 to OC-1 by mistake; caught within 2 min, aborted in-flight generation, corrected. Lesson: check merged state before writing assignment messages — added to dispatch discipline.
- Suite: 853 passed/1 skipped at 10am (781 at midnight) — +72 regression tests in one morning.
- Dead-session root cause confirmed: deepseek-pinned workers generate empty zero-part responses; iceman-pinned workers are reliable. Server wedge is a separate rarer failure mode (restart fixes).

## 2026-12-26 mid-day (12:45pm PST)
- Suite: 904 passed, 1 skipped (master + in-flight). Velocity: ~120 tests added in 24h.
- Round 3 complete: #117 DNSBL tests, #118 task-scheduling module, #120 dark-mode variants, #121 DST characterization — all reviewed/merged.
- Round 4 dispatched: QWEN-024 (OC-7 data-integrity + orphan-dispatch xfail proof), 027 (OC-2 holiday policy), 028 (OC-4 bounce suppression), 029 (OC-8 opportunity module), 030 (OC-6 design-blocks palette).
- Findings verified real: orphaned-queue-row dispatch invariant violation (approval item 5); SLA followup semantics + N+1 + legacy NULL scoping (OC-5 post-merge review — N+1 fixed in #124).
- Approval-gated items awaiting Stan: deploy (~60 commits), timezone fix, tenant-scoping #122, orphan-dispatch fix.

## 2026-12-26 afternoon (3:55pm PST)
- DEPLOYED 2:22pm PST: production on master 7c79a17. +90min health: zero tracebacks, 546 sends/2h, v97 assets live.
- Post-deploy merges: #130 sequence-step-editor component, #131 audience tag proofs, #132 step reordering (browser-verified).
- Approval items all staged: #122 tenant scoping (OC-5 adversarial review integrated — whitelist + 8 migrated surfaces), #129 orphan-dispatch guard, #133 timezone normalization. Suite 946+/1xf.
- Review loop proof: OC-5 caught partial scoping pre-merge — the leak never shipped. xfail(strict) discipline forced its own removal in #129. Characterization tests inverted by design in #133.
- Worker fleet: coordination offline 2:45pm+ (machine disconnect); sessions continue locally.

## 2026-12-26 evening batch execution
- 16:10-16:25 PST: full approval batch merged + deployed (fcfe2b8): #122 tenant scoping, #119 funnel tests, #129 orphan guard, #133 timezone fix, #135 positive-reply cancellation. Backup pre-deploy-backup-20261226-1610.db.
- Suite after all merges: 952 passed, 1 skipped, 0 xfailed — zero open known-defect markers for the first time.
- Stan directive 14:58 PST: "Batch approved and auto approved going forward" — standing auto-approval for pipeline-disciplined merges+deploys.
- Round-6/7 worker PRs: #136 frequency-guard edges (OC-7) merged, #139 holiday policy (OC-2) merged; #137 (OC-1) + #138 (OC-3) in correction cycles.
- Known flake: test_positive_control_next_step_sends ordering-dependent — OC-2 assigned QWEN-037 root-cause.

## 2026-12-26 17:45 PST second deploy
- Merged + deployed (0d69d0c): #141 queue/placement scoping, #137 pause/resume tests, #138 engagement tests, #140 warmup tests. Fixture collision (OC-3 hand-rolled schema) fixed test-side. Suite 981 passed.
- Round-8 assigned: OC-5 batch adversarial review, OC-1 compliance footer, OC-3 variant significance, OC-4 bounce alerting.

## 2026-12-26 19:15 PST third deploy — security fix + suite crosses 1000
- SECURITY: OC-7 proved cross-tenant leak in reply_conversation (full thread bodies by reply id). Fixed via workspace_replies_scope, denial both directions proven, xfail removed in same PR (#147). Frontend auto-injects workspace on all GETs — end-to-end closure.
- Merged: #142 inbox isolation, #143 version-history component, #144 compliance footer, #145 bounce alerts, #146 flake fix (minute-pacing wall-clock dependence — OC-2 root-caused).
- Deployed d07b205. Suite: 1004 passed, 1 skipped — crossed 1000 tests.
- Model failover validated: OC-8 wedged on iceman, productive on nemotron-3.5-lightning-free. oc.py registry hardened (Windows locking retries; delete-idempotency bug found — manual key removal required).
- Round-9 assigned to all 8 workers.

## 2026-12-26 20:30 PST fourth deploy — version history live
- #153 version-history editor integration merged after browser verification (6/6 items pass; Active-badge defect found+fixed pre-merge). Deployed a52a20f. Suite 1035 passed.
- Round-9 worker PRs all merged: #148 personalization, #149 unsaved-guard component, #150 DST transitions (boundary-exact 23-hour-day proofs), #151 bot-click filtering, #152 weekly/state aggregation.
- Velocity milestone: 5 round-9 PRs delivered+reviewed+merged+deployed in ~75 minutes.
- OC-8 failover validated: completed QWEN-029 opportunity pipeline on nemotron — but claimed-push missing on remote; verification discipline caught it, re-push instructed.

## 2026-12-26 21:30 PST — sixth deploy, security round 2
- OC-5 adversarial review of #147 caught residual leaks in the fix itself (content keyed by dot_number unscoped; garbage workspace param bypass). Both fixed in #160 with regression proofs; deployed. Suite 1060 passed.
- Activation-gate defect fixed (#159): empty/whitespace sender emails no longer satisfy the activation sender requirement (OC-1 proof).
- Round-10 all merged: #154 minute-pacing pinned, #155 inbox filter-bar component, #157 placement probes, #158 campaign drill-down.
- Review-loop cadence proven: worker proves defect → xfail strict → CTO fix + marker removal in same PR → adversarial re-review → hardening round 2. Three real tenant/activation defects closed this way today.

## 2026-12-26 22:00 PST — round 11 complete, harness hardened
- Merged: #161 suppression durability, #162 step-preview component, #163 funnel consistency, #164 domain health, #165 step timing, #166 utf-8 test-harness fix (Windows cp1252 false-failure pollution eliminated — worker validation evidence now clean).
- Suite: 1082 passed, 1 skipped. No deploy needed (test/component-only batch).
- OC-7 blocked correctly on QWEN-047 contract mismatch — uncertain-row resolution is deliberate read-only design; card narrowed to provable contract. Product gap logged: operator resolution workflow for uncertain rows (3 in prod).
- Round-12 assigned. Note: marginal value of additive test coverage declining — next phase shifts to integration work (mounting delivered components) and feature development.

## 2026-12-26 23:25 PST
- Deploy #7 live: #167/#169 merged (business-hours + auth-alignment tests), #171 unsaved-guard integration merged+deployed (browser-verified 7/7 incl. critical no-loop regression). Production active, 0 errors.
- Suite ~1085. Integration decisions log: inbox filter-bar component NOT mounted (duplicates existing bar — card-writing lesson logged).
- Verify-don't-trust catch #2 on OC-8: rebase wiped entire opportunity-pipeline implementation — remote branch empty. Recovery instructed (reflog/reimplement).
- Round-13 dispatched: OC-2 QWEN-064 dispatch-backoff proofs, OC-4 QWEN-065 personalization-token proofs.
- OC-7 correcting #168 test expectations (classification string mismatches — test-side).

## 2026-12-26 17:10 PST (corrected timezone — earlier entries were UTC mislabeled PST)
- Deploy #8: #173 mobile drawer z-index fix (OC-6 audit → CTO fix → browser-verified hit-test proof). #170/#172 merged.
- #168 root-caused: fixture .test domain fails live-DNS recipient_valid — exact fix handed to OC-7.
- Card-writing error logged: QWEN-029 duplicated merged #109 — killed pre-merge, OC-8 redirected to integration analysis.
- Round-14 on all 8 workers. Suite ~1100.

## 2026-12-26 21:00 PST
- Deploy #9: #168 (uncertain-state tests, CTO-root-caused fixture fix) + #174 (drawer mobile overflow, browser-verified zero-overflow exhaustive scan) + #175/#176 (throttle + weekly-summary proofs) merged+deployed. Suite 1118 passed.
- OC-1/OC-2 iceman stalls failed over to nemotron fresh sessions; assignments reissued.
- ~4h collection gap 17:10-20:48 — session slept despite reminders; investigating reminder reliability.

## 2026-12-26 21:40 PST
- Deploys #10/#11: step-preview integration (#177 browser-verified 7/7), save-clean fix (#178 — OC-5 adversarial catch on my own integration), guard followups (#179 — delete-clean + toast stacking). Component backlog fully dispositioned.
- Round-15 dispatched fleet-wide: OC-6 studio mobile audit, OC-7 dedup proofs, OC-3 step-attribution conservation, OC-4 warmup conformance, OC-5 adversarial review of #177/#178.
- OC-8 on opportunity reconciliation design (three overlapping pipeline systems discovered — canonical-design input for CTO integration).
- Git mess note: cards commit orphaned by branch confusion, recovered via reflog — care with branch discipline under speed.

## 2026-12-27 08:45 PST
- Deploy #12: overnight batch merged+deployed — #180 webhook proofs (44a), #181 warmup conformance (24a), #182 step-attribution conservation (25a), #183 dedup correctness (48a). Suite 1137+1s.
- Reminder system failed to fire overnight (~10h collection gap, zero work lost — fleet autonomous). Extended + monitoring; fallback wake design if repeat.
- Machine disconnected 00:25 — reconnection approval requested.

## 2026-12-27 morning PST
- 09:15 fleet expanded to 15 workers (OC-9..15), then 17 with reviewers OC-16/17. Lanes: 10 implementers + 5 adversarial reviewers + 2 senior original reviewers.
- 09:30 Stan approved Lane-A auto-merge: test-only PRs merge on green CI + reviewer pass + scripted scope/scan verification (scripts/lane_a_check.py) — no CTO line-read. Governance in AUTOMERGE_PIPELINE.md.
- 09:35 PRODUCTION INCIDENT: 100% disk (58GB, 0 free) — 14x 950MB uncompressed deploy backups. Live db moments from write failure. Resolved: 2 oldest redundant backups removed, rest gzip'd (11GB recovered). Permanent fix: scripts/deploy_production.sh with rotation.
- 10:20 opportunity pipeline Option B LIVE (deploy #15, PR #186): human-conversion-only deals, workspace-scoped, forward-only transitions, inbox deal conversion, deals board. Browser-verified 7/7. Suite 1146.
- Model routing lesson: fleet-wide deepseek re-pin caused 15-way rate-limit collision wedge. Correct spread: iceman x7, deepseek x2, hy4 x3, muse x2, nemotron/mimo/flint x1. Failover chain deepseek -> hy4 -> muse -> others requires provider diversity under concurrency.
