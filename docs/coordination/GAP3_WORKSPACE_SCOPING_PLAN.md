# Gap-3 implementation plan — workspace scoping of the funnel machinery

Status: design verified against OC-18/OC-19/OC-20 read-only recon (Dec 28). Not yet implemented.
Every claim below carries the recon's file:line evidence in the worker reports; this is the distilled map.

## What the recon proved

**Templates**: `workspace_id` exists via late ALTER (`app/outreach.py:468`, default 1).
`template_list` filters but falls back to ws1 on parse failure and returns ALL rows when
workspace is empty/`all` (`:474-482`). Seed rows are all ws1.

**Sequences/sequence_steps**: NO workspace column at all (`app/outreach.py:114-130`).
`sequence_list(conn)` takes no workspace param (`:485`). `outreach_meta` returns `[]` for
non-legacy workspaces — ws2 sees no sequences, ws1 sees ALL sequences.

**outreach_leads**: no workspace/campaign dimension (`:82-93`). CRM state is per-carrier global.

**send_queue attribution**: only `enqueue_due_enrollment_steps` populates campaign_id
(`app/ses.py:5416`). Broadcasts, send_now, legacy funnel enqueue, cyber — all insert NULL.
No backfill exists. Immediate sends write sent_messages with no queue row at all.

**Dispatch chain**: the enrollment driver carries workspace_id through `prepare_campaign_submission`
but severs at `next_step`/`templates` lookup — sequence and template resolution use bare IDs,
never the enrollment's workspace (`app/ses.py:5305,5382`).

## Decision points for Stan (product questions, ordered)

1. **Suppression vs pipeline state split**: opt-out/bounce suppression should stay globally
   shared across workspaces (legal opt-out is business-spanning) — but pipeline status
   ("interested", "in sequence") is program-specific. outreach_leads currently conflates both
   in one per-carrier row. Options: (a) per-(dot,workspace) CRM rows with global suppression
   table — correct but a migration of 5k+ rows with double-drive risk; (b) keep shared rows,
   accept cross-workspace status bleed; (c) defer until a second legacy-style program exists.
   Recommendation: (c) — cyber uses its own machinery; the collision only matters when two
   legacy-funnel workspaces run simultaneously, which is not the operating reality today.

2. **Campaign-level analytics**: the dropdown's :cN campaign part is dropped everywhere —
   no fetch uses it. Even if plumbed, only enrollment-driver rows carry campaign_id today.
   Attribution fix first (populate campaign_id at the 5 NULL insert paths), filtering second.
   Broadcasts genuinely lack campaign context — needs a campaign picker in broadcast creation.

3. **Sequences workspace column**: mechanically simple (ALTER + filter threading), but
   pointless until decision 1 resolves what enrollment means cross-workspace.

## Recommended sequencing

Phase 1 (data quality, no behavior change): populate campaign_id at all insert paths where
the context genuinely exists; backfill where derivable. Approval-gated: touches enqueue paths.
Phase 2 (analytics): campaign filter threading in read endpoints once attribution exists.
Phase 3 (deferred): sequences/leads workspace dimension — pending decision 1's resolution.

## What shipped instead already (Dec 28)

- Settings tab workspace card + send-hours overrides (per-workspace operational settings)
- Cyber workspace carries its own complete machinery — the gap affects legacy-funnel reuse only
