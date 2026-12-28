# Endpoint Auth Audit — 2026-12-27 (CTO)

Method: mechanical scan of every POST/PUT/PATCH/DELETE route in workspace_api.py,
ses.py, outreach.py, main.py for a `request` param plus endpoint-level auth evidence
(require_workspace_role / require_primary_admin / current_email / membership checks),
followed by manual verification of the highest-risk hits.

## Classification

### A. Intentionally public — correct as-is
- POST /api/unsub/{token} — token-authenticated unsubscribe (CAN-SPAM)
- POST /api/inbound-leads — landing-page lead capture
- POST /api/ses/events — SES webhook (own token verification)
- POST /api/lpv, tracking pixels/clicks — public by design

### B. Internal cron/ops triggers — rely on public_access_guard only (low risk, accepted)
- /api/ses/process-queue, /poll-inbox, /poll-events, /run, /auto-queue, /check-blacklists,
  /opportunities/scan — global jobs, no tenant data in payload, worst case an
  authenticated org user triggers an extra processing cycle. No data exposure.
  Hardening optional (shared-secret header); not urgent.

### C. CONFIRMED gaps — endpoint-level tenant scoping missing (fix in progress)
1. **POST /api/ses/reply** (reply_to_carrier) — sends real email through any workspace's
   mailbox by guessing reply ids. No workspace check at all. Same defect class OC-5
   caught in resolve/reopen, but on the SEND path.
2. **POST /api/templates** (save_template) — client-controlled `workspace_id` in payload,
   no caller verification. Any org user can write template content into ANY workspace.
   Templates feed the sending pipeline — cross-tenant content injection.
3. **DELETE /api/templates/{id}**, **POST /api/sequences**, **DELETE /api/sequences/{id}** —
   same pattern: no caller verification, workspace ownership unchecked.
4. **POST /api/ses/test**, **POST /api/ses/send-now** — send-path triggers, no
   endpoint-level auth beyond middleware.
5. **POST /api/sms/send** — SMS send path, no endpoint-level auth.
6. **POST /api/outreach/leads/{dot}**, bulk, events, call-log, import-leads — CRM data
   mutations; workspace scoping unverified at endpoint level.
7. **POST /api/ses/replies/draft** (draft_reply_ai) — AI draft generation on any reply id.

### D. Verified clean (endpoint-level enforcement present)
- All workspace_api.py mutation endpoints (campaigns, enrollments, wizards, senders,
  assignments, tags) — require_workspace_role or require_primary_admin present.
- opportunities create/transition/patch — enforced (recruiter role pending in #211).
- sender-accounts upsert/delete, domains, campaigns create/toggle — require_primary_admin.
- permission-import endpoints — enforced.

## Impact statement
Today: single active workspace, single operator — practical exposure is zero.
At first multi-user or multi-workspace expansion: every class-C item becomes a real
cross-tenant vulnerability. The middleware (public_access_guard) already gates
internet-anonymous access; these gaps are about authenticated users crossing
workspace boundaries.

## Remediation
CTO fix branch: apply the #221 mailbox-attribution/tenant-enforcement pattern to
class-C items 1-5 + 7 (the send/content cluster). Outreach CRM mutations (item 6)
need a workspace-ownership decision first — outreach leads predate workspace identity.
Requires Stan's approval (auth/tenant category) before merge.
