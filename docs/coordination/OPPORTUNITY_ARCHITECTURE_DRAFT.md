# Opportunity architecture — CTO draft (pending OC-8 reconciliation input)

## The core distinction the three systems blurred

**Lead operational status** (live, production-proven): the outreach machinery's view —
queued/contacted/follow_up/replied/positive/nurture/not_interested/do_not_contact/suppressed.
This is a STATE OF CONTACT, owned by the sending pipeline, mutated by automated events
(send, reply, bounce, classify). Production data: follow_up 5762, nurture 1723, queued 715.

**Opportunity** (missing): a COMMERCIAL DEAL — opened when a human judges interest real,
carrying value, owner, close-date, stage, and a link back to the lead/thread. This is
owned by humans, mutated deliberately. A lead can nurture for months with zero
opportunities; one hot reply can open one in seconds.

**opportunity_events** (live scanner): FMCSA authority-change signals — sales TRIGGERS,
not deals. Correctly orthogonal already.

## Proposed target architecture

1. `opportunities` table: id, workspace_id, dot_number (lead link), reply_id (originating
   thread, nullable), stage, value_cents, owner_email, opened_at, closed_at, close_reason,
   notes. Stage vocabulary SMALL and commercial: open/qualified/proposal/won/lost —
   deliberately NOT the lead-status vocabulary.
2. The pure module (app/opportunities.py) contributes transition validation + aggregation
   math RE-PARAMETERIZED to this vocabulary, or is retired in favor of a 60-line
   domain module — its generic 7-stage machine solves nothing the operational pipeline has.
3. UI: pipeline view gains a Deals board (columns by stage), lead drawer gains
   "open opportunity" action pre-filled from context; inbox positive-reply surface offers
   one-click conversion.
4. Automation linkage (deliberate, minimal): classifying a reply positive does NOT
   auto-create (false positives cost trust); instead surfaces the one-click affordance.
   Won/lost never mutates lead status automatically — operators decide.
5. Tenant scoping: workspace_id mandatory, membership-enforced on every endpoint,
   no legacy-null carveout (opportunities are post-multitenant entities — no legacy rows exist).

## What gets deprecated

- Nothing in production use. The pure module's specific vocabulary never had production
  presence — module repurposed or removed honestly rather than kept as deadweight.

## Migration

- Additive table only. No backfill (no historical deals exist — the concept is new).
