# n3 unsubscribe mechanism end-to-end verification (OC-12)

## Scope / branch
- Lane card: git show origin/master:docs/coordination/lanes/n3-02.md
- Branch: oc/n3-unsub-oc12 from 413ececb29bd963fab906671ba342c33e7a6b2be (card requested oc/n3-unsub, but that branch is already used by another local worktree; used -oc12 suffix to avoid collision).
- Verify-only, no fixes/PR. Files added: 	ests/test_n3_unsub.py, docs/coordination/findings/n3-unsub-OC-12.md.

## End-to-end trace (code)

### 1) Template rendering / unsubscribe URL
- pp/outreach.py templates include literal {{unsubscribe_url}} footer (and ensure_can_spam_footer appends Unsubscribe: {{unsubscribe_url}} if missing).
- pp/ses.py:apply_compliance_footer (506-523): if unsubscribe_url is provided, replaces {{unsubscribe_url}} or appends Unsubscribe: <url>. **If unsubscribe_url is empty/falsey, placeholder is left unrendered** (no replacement/append) ? observed/pinned by test.
- Real send paths build token+URL: unsubscribe_url(base, tracking_token) (ses.py:1992-1994), token secrets.token_urlsafe(18) stored on sent_messages.tracking_token; URL rendered into body via pply_compliance_footer before send (e.g. ses.py:1707-1710,1897-1901,4881-4885,4978...).

### 2) Unsubscribe endpoint behavior
- GET /api/unsub/{token} (ses.py:8163-8185): **never mutates subscription state**. If token exists in sent_messages, records link visit (
ecord_unsub_link_visit) and returns branded confirmation page with POST form; invalid token returns "invalid/already been used" page.
- POST /api/unsub/{token} (ses.py:8198-8217): only mutation path. Determines kind: mailbox_provider when form field List-Unsubscribe contains One-Click (RFC 8058), else confirmed. Calls perform_unsubscribe(token, kind).
- perform_unsubscribe (7995-8071) with lock-retry wrapper: looks up latest sent_messages row by 	racking_token; **unknown/forged token => returns "" (no mutation)**. For valid token: records idempotent unsubscribe_events row (UNIQUE on sent_message_id), calls suppress_email (blocklist insert), permission_withdraw, cancels pending queue rows (UPDATE send_queue SET status='cancelled',error='unsubscribed' WHERE lower(recipient)=lower(?) AND status='pending'), writes outreach event unsub_{kind}, commits.
- **No token expiry** logic observed: validity is simply presence of matching sent_messages.tracking_token row (no timestamp/TTL check). Deleting/missing message makes token invalid.
- **Replay/idempotency:** repeated POSTs return 200; suppression/blocklist and unsubscribe_event remain single (idempotent insert/unique key).

### 3) RFC 8058 one-click headers
- send_email (ses.py:1075-1077): when unsubscribe_url is non-empty sets List-Unsubscribe: <{url}> and List-Unsubscribe-Post: List-Unsubscribe=One-Click. Confirmed by captured raw SES message.
- POST endpoint accepts provider one-click form field and classifies as mailbox_provider (8199-8205).

### 4) Suppression propagation timing / in-flight queued send
- **On unsubscribe (synchronous, in same transaction before commit):** blocklist row inserted (suppress_email), permission withdrawn, and pending queue rows for same recipient cancelled with error unsubscribed (8061-8068).
- **Observed gap:** unsubscribe cancels only status='pending' rows; a row already processing is NOT cancelled by unsubscribe.
- **Exact send-path suppression check points (proven):**
  1. process_send_queue pre-send gate (ses.py:4522-4534): before dispatch computes suppressed_now = lead status in (do_not_contact,
ot_interested,unsubscribed) OR blocklist email row exists OR is_blocked(conn, rcpt). If true: marks queue row cancelled with error suppressed at send time, commits, skips send.
  2. send_email enforcement (ses.py:993-1005): when enforce_suppression=True (default) opens conn and checks complaint_rate_exceeded then 
ecipient_is_suppressed(conn, recipient); raises SuppressedRecipient if suppressed. 
ecipient_is_suppressed (868+) checks blocklist (email+domain), role/typo/dead domain/mailbox verification/complaints/lead status incl unsubscribed, fail-closed on DB errors.
  3. process_send_queue catches SuppressedRecipient (5004-5022): cancels row as suppressed at send time: ..., retires lead, cancels other pending rows for dot.
- **Proof (queued before unsub):** after POST unsubscribe, is_blocked() is true, 
ecipient_is_suppressed() returns blocklist reason, and 
ecipient_eligible() returns false/withdrawn. Therefore a row queued before unsubscribe is blocked by send-path checks even if it remained queued (and pending rows are also actively cancelled by unsubscribe). See 	est_queued_before_unsub_is_blocked_by_send_path_suppression_check.

### 5) Cross-workspace unsubscribe
- **Observed: global by recipient email, not workspace-scoped.** perform_unsubscribe suppresses by recipient email (suppress_email/blocklist) and cancels send_queue rows by lower(recipient)=lower(?) with no workspace/campaign filter; permission withdrawal is by recipient+channel. Test with two campaigns (101/202, same email, token from campaign A) shows both pending rows cancelled and recipient blocked globally.

## Tests / validation
- Added 	ests/test_n3_unsub.py (11 tests) covering: template render present/missing-placeholder behavior; RFC8058 headers; GET no-mutate; POST valid suppress+cancels pending; forged token no mutation; replay idempotent; one-click kind; pending-vs-processing cancel behavior; send-path suppression checks after queued-then-unsub; cross-workspace global suppression; missing/deleted token invalid.
- Command: python -m pytest tests/test_n3_unsub.py -q -> 11 passed, 74 warnings in 10.55s.

## Notable observed risks (report-only)
- Unsubscribe cancels only pending queue rows; processing rows are not cancelled by unsubscribe handler (reliance then on send-path suppression/race outcome).
- When no unsubscribe URL is passed to pply_compliance_footer, {{unsubscribe_url}} placeholder can remain unrendered (depends on caller always supplying URL).
- No unsubscribe token expiry/TTL; token validity is existence in sent_messages.
- Cross-workspace unsubscribe is global (may be intended for CAN-SPAM compliance, but it is not workspace-isolated).
