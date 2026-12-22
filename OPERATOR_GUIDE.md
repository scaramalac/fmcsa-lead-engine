# Operator Guide — FMCSA Lead Engine

For daily use procedures see RUNBOOK.md. This guide explains what the system does and how to
read its surfaces. Nothing in this guide requires engineering access.

## What the system is

An internal cold-outreach CRM for recruiting 1-truck carriers: it ingests the daily FMCSA
census, qualifies carriers, enrolls them into email sequences, sends through your domain
fleet inside warmup limits, captures replies, classifies them, and tracks each carrier
through the recruiting pipeline (applied → documents → approved → first load).

## The tabs

- **Dashboard** — sends today vs capacity, pace projection, errors, positive replies waiting,
  enrollment run states, holds. The ops banner on every tab condenses this.
- **Pipeline** — carriers by recruiting stage. Positive replies land here automatically;
  speed-to-lead is the single biggest conversion lever.
- **Inbox** — all replies with AI classification. Unworked positives are pinned red at top.
- **Analytics** — funnel by authority status, conversion evidence, bounce reasons,
  domain health (SPF/DKIM/DMARC per domain), unit economics.
- **Settings** — sending controls, authority control center, allocation simulator, templates.

## Reading the authority control center (Settings)

One row per FMCSA authority status. Columns: untouched inventory, days-remaining at current
intake, enrolled in pipeline, positive-rate. A row marked HOLD is restricted by the automated
reputation monitor — clearing it is your decision alone. Checkboxes govern **new intake
only**; they never stop a running sequence.

## Reading the allocation simulator

Requested vs effective share per status, projected enrollment for the next run, unspent
budget. It is the exact same planner production uses — what you see is what will happen.
Use the what-if inputs before changing real shares.

## Reading reconciliation (API: /api/reconciliation)

Exceptions the system cannot resolve itself, each with evidence and a proposed correction.
Steady-state goal: zero. Uncertain handoffs are the important kind — a send whose outcome is
unknown. They are never retried automatically; resolve them per RUNBOOK §6.

## Opportunity intelligence (API: /api/opportunities)

Daily registry-diff events: authority granted/revoked/reinstated/lost, fleet reduced to one
truck, new single-truck carriers. These are *intelligence*, never auto-enrollment — working
one means contacting the carrier yourself or deliberately enrolling them.

## Recruiting profitability (API: /api/profitability)

Import recruiter CSV exports (applications, activations, costs) through the import endpoint —
preview first, commit second. The report computes cost per activated truck, median activation
time, ROI, contribution per 1,000 eligible carriers. Immature cohorts are labeled, never
silently averaged. Missing data shows as honest nulls, never zero.

## The invariant list (what the system will never do)

- Send while globally paused, or past a hold, or to a suppressed/unsubscribed recipient.
- Retry an uncertain send automatically.
- Enroll someone because an FMCSA listing exists — listing is not permission.
- Restart anything automation stopped — restart is always a human decision.
- Rewrite send history — reconciliation proposes, the operator applies.

## Recording affirmative permission (release-audit round 3)

Strict fail-closed marketing intake requires an affirmative permission record per contact.
Nothing is ever inferred — not from an FMCSA listing, a working mailbox, or a prior send.

**The controlled import workflow:**
1. Settings → authority control center → **permission import** (primary admin only).
2. Paste a JSON array. Every record REQUIRES: `contact`, `source` (where consent was obtained),
   `proof_ref` (verifiable reference — call log id, signed form id, reply message id),
   `effective_ts`. Optional: `expiry_ts`, `channel` (default email), `purpose` (default recruiting).
3. **Preview** first — shows validation rejections, dedupe classification, exactly what a commit
   would insert. Nothing writes on preview.
4. **Commit** — inserts only rows classed NEW. Withdrawn contacts are NEVER re-granted through
   import (withdrawal precedence); they require manual review. Every insert is audit-trailed
   with batch id, operator, source and proof reference.
5. Equivalent API: `POST /api/permission-import-preview` and `/api/permission-import-commit`.

Before deploying the strict build, run `GET /api/permission-impact-preview` — it quantifies how
much qualified inventory currently lacks affirmative records (i.e. what would stop sending).
