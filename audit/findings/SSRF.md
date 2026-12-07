# MODULE SSRF — Server-side request forgery

| Sub-check | Status | Evidence |
|---|---|---|
| SNS cert fetch (only outbound-fetch surface) | PASS (fixed) | item-4 closeout: regex-valid host enforced before socket; redirects refused (no-redirect opener); userinfo/trailing-dot/non-https rejected pre-socket (`test_item4*`) |
| Link unfurl/preview fetchers | N/A | the app never fetches user-supplied URLs — click redirect is a redirector, not a fetcher; no screenshot/preview feature exists |
| Webhook/test-connection endpoints | N/A | no outbound webhooks, no user-configured HTTP endpoints exist |
| Cloud metadata exposure | PASS | no code path fetches 169.254.169.254 or arbitrary URLs — the only egress is AWS SDK endpoints + Google OAuth + Anthropic API, all hardcoded hosts |
| DNS rebinding | N/A | no URL-fetch features |
| Import/attachment fetching | N/A | attachments are never fetched outbound |
