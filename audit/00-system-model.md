# System Model — FMCSA Lead Engine (single-tenant outbound email + CRM)

## Architecture
- FastAPI app (`app/main.py`, `app/outreach.py`, `app/ses.py`) served by uvicorn (127.0.0.1:8000, `--proxy-headers`) behind Caddy (portal.truck-provider.com, :80/:443). Single process, single worker.
- SQLite: `data/outreach.db` (WAL, busy_timeout) + `data/fmcsa_leads.db` (2.26M carrier rows, FTS5 index `leads_fts`).
- AWS SES (26 sender accounts across 5 domains), SNS event webhook (bounce/complaint), IMAP reply polling, AWS SNS SMS alerts, Anthropic reply classifier, Google Postmaster OAuth.
- In-process send loop (send worker), nightly FMCSA ingest (4am), alert scheduler. No external queue/broker.

## Tenancy model
SINGLE-TENANT. One operator (cookie session auth). No tenant_id anywhere — cross-tenant tests are N/A by construction; the equivalent risk surface is unauthenticated/external-attacker access, verified in rounds 2-6.

## Trust boundaries
1. Internet → Caddy → uvicorn (public: /health, /api/ses/events, track/unsub/click, POST /api/inbound-leads; everything else cookie-gated by `public_access_guard`).
2. SNS webhook (signature-verified, topic-ARN pinned, no-redirect cert fetch).
3. IMAP inbox (untrusted reply content → classifier → lead state).
4. FMCSA data ingest (public registry data → leads DB → outreach).
5. Inbound form (anonymous → DB + operator-only enrollment).
6. AWS SES/SNS/SMS + Anthropic + Google Postmaster (third-party credentials).

## Assets
PII (2.26M carrier leads, replies), SMTP/SES credentials (Fernet-encrypted), Postmaster OAuth refresh token (Fernet), SENDER_SECRET_KEY, session signing, DKIM (managed by SES), domain reputation.

## Data flow
FMCSA ingest → leads DB → queue build (warmup pacing) → send worker → SES → tracking pixel/click redirect → analytics/scoring → IMAP replies → classifier → CRM state; bounces/complaints via SNS → suppression (blocklist + lead status + complaint markers).

## Entry points (route inventory summary)
~108 authenticated API endpoints (outreach CRUD, sequences, analytics, settings, exports), 6 public endpoints (above), SNS webhook, static SPA, IMAP poller, send worker, ingest cron, alert scheduler. Full route×auth matrix: all non-public routes require the session cookie — verified live in round 6 (7 sensitive endpoints probed unauthenticated → all 401).

## Out-of-scope components (do not exist)
Multi-tenancy, billing/credits, SSO/SAML, API keys, roles, white-label, GraphQL, WebSockets, file uploads (beyond inbound attachments), AI agents with tool use. Their module tests are N/A unless an external-attacker analogue exists.
