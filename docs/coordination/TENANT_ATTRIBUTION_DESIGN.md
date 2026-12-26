# Tenant lead-attribution design — draft for approval-batch consideration

## Problem
`outreach_leads`, `inbound_leads`, `signed_carriers` carry no workspace attribution.
Analytics funnel, queue counts, and CRM surfaces therefore can't be workspace-scoped —
they're stripped from non-legacy analytics views (PR #122 whitelist) until this is decided.
This is the last major blocker for true multi-tenant SaaS operation.

## Facts constraining the design
- send_queue rows DO carry campaign_id + enrollment_id; campaigns are workspace-linked
  through campaign_workspace_link (many-to-many, lifecycle-gated).
- The same FMCSA dot_number can legitimately be prospected by multiple workspaces
  (trucking audience overlaps cybersecurity audience in principle — different pitches).
- The frequency guard is deliberately cross-workspace: one recipient must never be
  double-mailed by two tenants in a window. Attribution must not weaken that.
- Suppression (unsubscribe/blocklist) is global by design — CAN-SPAM compliance is
  per-recipient, not per-tenant.

## Proposed model: attribution by ownership + shared-guard separation
1. `outreach_leads.workspace_id INTEGER` — the workspace that first claimed the lead
   (ingestion-time attribution). NULL = legacy truck-provider book (ws1 legacy semantics,
   same as sender_accounts).
2. Claiming rule: first workspace to enroll/target a dot claims it; other workspaces
   see it as unavailable-for-first-touch (the frequency guard already prevents
   double-contact operationally; attribution makes it explicit).
3. `inbound_leads` and `signed_carriers`: same nullable workspace_id, backfilled NULL→legacy.
4. queue_stat scoping: send_queue.campaign_id → campaign_workspace_link → workspace.
   Rows without campaign attribution are legacy (ws1).
5. The shared guards (frequency, suppression, blocklist) remain workspace-agnostic —
   separated from attribution by design. Tenant isolation governs VISIBILITY and
   ownership, never safety invariants.

## Migration shape
- Three additive columns, no destructive change, backfill NULL.
- Rehearsable exactly like the enrollment_id migration.

## Decision needed
- Is single-ownership the right model, or do we need explicit multi-workspace lead
  sharing (a lead_workspace_link table)? Recommendation: single-ownership now —
  the overlap case doesn't exist in practice yet, and the link table can be added
  later without migration conflict.
