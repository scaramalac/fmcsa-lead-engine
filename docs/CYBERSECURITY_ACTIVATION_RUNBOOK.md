# Cybersecurity Workspace Activation Runbook

Audience: Stan. Purpose: exact steps to take the Cybersecurity workspace from
draft to sending. Estimated total time: 2-4 weeks (mostly domain warmup, which
cannot be rushed without destroying deliverability).

## What you need to buy/provision (you, ~30 minutes + cost)

1. **A domain** — e.g. a security-services brand domain, NOT a subdomain of
   truck-provider.com (domain separation protects the recruiting operation's
   reputation). Cost: ~$12/year.
2. **Google Workspace** on that domain, 2-4 mailboxes (e.g. ops@, info@, your
   name@). Cost: ~$6/mailbox/month. Each mailbox: enable 2FA, then create an
   **app password** (Google Account → Security → App passwords).

## What to tell me (or do yourself in the portal)

Once mailboxes exist, everything else is self-service in the portal:

1. **Add senders**: Cybersecurity workspace panel → **senders** button → add each
   mailbox with its app password. They are created DISABLED — that is deliberate.
2. **Set the brand identity**: **brand** button → the legal postal address for
   this business (CAN-SPAM requires the sending business's own address — the
   workspace override means cybersecurity mail never carries Truck Provider's
   identity), plus a signature block.
3. **DNS records** — I will give you exact SPF/DKIM/DMARC records for the domain
   once you tell me the domain name. They go in at your registrar/DNS provider.
4. **Create templates** in the cybersecurity context (they save into whichever
   workspace is selected in the header).
5. **Fill the pipeline**: the campaign panel's fill control enrolls the biggest
   real carriers first (50+ trucks, quality-filtered), sized to configured
   sender capacity. 12,610 qualifying carriers are already in the registry.
6. **Warmup**: enable senders at LOW daily limits first (10-20/day), increase
   gradually over 2-4 weeks. New domains that blast immediately land in spam
   and burn permanently. The readiness line in the panel shows what remains
   at each step.

## Safety invariants (already enforced server-side)

- Nothing can ever send from a workspace with no enabled senders — zero
  capacity means zero provider calls, no fallbacks.
- New campaigns are drafts; activation requires explicit revision confirmation.
- Workspace data is separated end-to-end: sends, replies, analytics, templates.
- Every administrative action lands in the audit log (activity button).

## What I still owe before/around activation

- DNS verification automation (readiness check that SPF/DKIM actually validate)
- Placement probe coverage for the new domain once sending begins

## Send-path machinery (added Dec 25, evening)

The full dispatch path for enrollments is live as of PR #53/#54/#55 — enrollment is no
longer a dead end. Once the campaign is active and sending is enabled, due enrollments
flow automatically: decision layer (authorization, suppression, frequency, sender
ownership) → pinned workspace-sender queue rows → shared worker dispatch. Template
choices in the wizard materialize into a real sequence (first touch immediate,
follow-ups 3 days apart). Two things still gate actual sends:

1. **Workspace senders must exist and be enabled** — decision layer refuses otherwise
   (enrollments defer harmlessly and retry).
2. **The authorization regime** for "security services" currently requires affirmative
   consent per the original multi-campaign spec. Cold B2B outreach (the actual business
   model, same as recruiting) needs the operator-approved opt-out regime — confirm with
   Stan before activation; this is a deliberate policy gate, not a bug.

## Pipeline autofill (added Dec 25)

Once the cybersecurity campaign exists and is active, turn on **autofill** from the
campaign row in the workspace panel ("autofill off" → "autofill on"). The worker then
keeps the pipeline topped up automatically — biggest fleets first, sized to
warmup-effective sending capacity (30 pipeline days), enrollment only, never sends.
No manual button pressing needed as the ramp grows.
