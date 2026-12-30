# n3-02 Unsubscribe mechanism end-to-end verification (OC-17)

- Lane: `docs/coordination/lanes/n3-02.md` (origin/master)
- Branch: `oc/n3-unsub` @ `413ececb29bd963fab906671ba342c33e7a6b2be` (verify-only, no product changes)
- Deliverable: `tests/test_n3_unsub.py` (17 passed)

## Code trace (end-to-end)

### 1) URL rendering / template substitution
- URL builder: `app/ses.py:1992-1993` `unsubscribe_url(base_url, token)` -> `"{base}/api/unsub/{token}"`.
- Queue/send path builds per-message URL: `app/ses.py:4884` (`unsubscribe_url(base_url, tracking_token)`), substitutes `{{unsubscribe_url}}` in body (`4895-4896`), then applies compliance footer (`4898`), then passes `unsub_url` into `execute_authorized_submission`/`send_email` (`4979`).
- Footer rendering/idempotency: `app/ses.py:506-523` `apply_compliance_footer` replaces `{{unsubscribe_url}}` when present; if URL missing from body it appends `Unsubscribe: <url>`; idempotent when URL already present.
- HTML rendering: `app/ses.py:1041-1058` converts body to HTML; rewrites embedded unsubscribe URL occurrences to an `<a ...>unsubscribe</a>` link (single-pass) before appending footer link (`1056-1058`), preventing nested broken markup.
- RFC 8058 headers: `app/ses.py:1075-1077` sets `List-Unsubscribe: <{unsubscribe_url}>` and `List-Unsubscribe-Post: List-Unsubscribe=One-Click` when URL present.
- Template seed/defaults include `{{unsubscribe_url}}` in email bodies (`app/outreach.py:436-452` etc.); `update_offer_templates` also appends `{{unsubscribe_url}}` when missing (`~2122-2123`).
- Risk/observation: `{{unsubscribe_url}}` is left as a literal placeholder only if no URL is supplied; `send_email` receives `unsubscribe_url` arg and footer/header logic is conditional on it. The queue worker passes `unsub_url` (empty only when base_url missing). No runtime guard was found that hard-fails a marketing send when base_url is empty except downstream config realities; `apply_compliance_footer` would append nothing when `unsubscribe_url` is empty.

### 2) Endpoint behavior (GET/POST/HEAD, token handling)
- Routes: `app/ses.py:8163-8217`.
- `GET /api/unsub/{token}` (`8163`): looks up `sent_messages.tracking_token`; **never mutates subscription state**. For valid token it records a link visit (`record_unsub_link_visit`, `8074-8088`, writes `unsub_link_visit` event with no token) and returns confirmation HTML with POST form. For invalid token returns generic "invalid/already used" page (no oracle/mutation). 
- `POST /api/unsub/{token}` (`8198`): only mutation path. Parses RFC8058 one-click form (`List-Unsubscribe=One-Click`) -> kind `mailbox_provider`, else `confirmed` (`_unsub_kind_from_body`/`8204`). Calls `perform_unsubscribe(token, kind)`. Returns branded "unsubscribed" page on success, generic invalid/used page on unknown token.
- `HEAD`: no explicit handler; test observed `405 Method Not Allowed` and no mutation.
- Forged/unknown token: lookup `SELECT * FROM sent_messages WHERE tracking_token=?` (`8025`) returns none -> returns empty string; no blocklist/queue/permission mutation.
- Replay: `perform_unsubscribe`/`_perform_unsubscribe_once` uses idempotent writes (`INSERT OR IGNORE` into `blocklist`, `INSERT OR IGNORE` into `unsubscribe_events` with `UNIQUE(sent_message_id)`, permission insert is append-only but suppression is already effective; queue cancel is idempotent). Repeated POSTs safe (test: 3 POSTs -> 1 blocklist row, 1 unsubscribe_event).
- Expired token: **no expiry field/TTL check found** in unsubscribe lookup/handler path; token remains resolvable as long as `sent_messages` row exists. (Test confirms valid token works; replay idempotent.)
- Auth/rate: endpoint is in `open_paths` allowlist (`app/main.py:172`) so it is reachable without session auth (required for email links / RFC8058).
- Retry on lock: `perform_unsubscribe` retries transient `sqlite3.OperationalError` "database is locked" (`7995-8013`); existing tests cover this.

### 3) Suppression propagation / exact send-path check points
- Mutation on unsubscribe (`_perform_unsubscribe_once`, `8015-8071`): records `unsubscribe_events` (idempotent, attributed), calls `suppress_email(conn,email,'unsubscribed')` (`8061`), calls `permission_withdraw(...)` (`8062`), cancels pending queue rows `UPDATE send_queue SET status='cancelled',error='unsubscribed' WHERE lower(recipient)=lower(?) AND status='pending'` (`8063`), records outreach event, commits.
- `suppress_email` (`8992-9013`): inserts global blocklist email row (`INSERT OR IGNORE`), marks matching outreach leads DNC, records events.
- `permission_withdraw` (`4124-4135`): inserts withdrawn permission ledger row (terminal).

**Exact suppression-check points in send path (evidence):**
1. `process_send_queue` post-claim guard (`app/ses.py:4522-4534`): after atomically claiming row to `processing`, computes `suppressed_now` = lead status in (`do_not_contact`,`not_interested`,`unsubscribed`) OR blocklist email hit OR `is_blocked(conn, rcpt)`; if true cancels row as `suppressed at send time` and skips. (This is the key "already queued before unsubscribe" guard.)
2. `dispatch_decision` (`4182+`, called before handoff at ~4780): checks global pause/campaign/workspace, then recipient suppression via `is_blocked` (`4232-4237`) => `recipient_suppressed`; then `recipient_eligible`/permission (`4238-4245`) => `permission_ineligible`; also weekly/holds/policy.
3. `execute_authorized_submission` (`3735-3895+`): rechecks `dispatch_decision` (`3750`) and refuses (`DispatchRefused`) before reservation/handoff; also duplicate/logical-id guards.
4. `send_email` (`993-1005`): when `enforce_suppression=True` (default) checks `recipient_is_suppressed(conn, recipient)` and raises `SuppressedRecipient` before building/sending message.

**In-flight/queued timing answer (proved):**
- Pending queued rows: **cancelled by unsubscribe** (SQL targets `status='pending'`). Proved by test.
- Row already claimed to `processing` when unsubscribe happens: **not status-updated by unsubscribe SQL** (it only cancels `pending`) — timing gap. Proved by `test_processing_row_not_cancelled_by_unsubscribe_sql_but_blocked_by_suppression`.
- But that in-flight processing row is **blocked before provider handoff** by suppression state written by unsubscribe: `is_blocked`/blocklist true, `recipient_is_suppressed` returns blocklist reason, `dispatch_decision` denies (`recipient_suppressed`/`permission_ineligible`), and the worker's own post-claim `suppressed_now` guard (ses.py 4522-4534) would cancel/skip it. `send_email` also enforces suppression. 
- Residual timing window (not disproved by static trace): if a row passed the post-claim suppression guard and dispatch checks and was already inside provider/network handoff at the exact moment unsubscribe was recorded, unsubscribe cannot retract the network submission; however suppression/permission/blocklist are already committed so retries/future sends are blocked. No code evidence of a post-handoff "unsend".

### 4) Cross-workspace unsubscribe
- **Observed: global (not workspace-scoped).** `suppress_email` writes blocklist row with only `(value,kind,reason,created_at)` and no workspace_id (`8992-8997`) and marks outreach leads by email/DOT globally. `permission_withdraw` keys by contact/channel/purpose (`4124-4133`) with no workspace. Queue cancellation matches by recipient email globally (`8063`). `dispatch_decision`/`is_blocked`/`recipient_is_suppressed` consult global blocklist/permission.
- Token/brand resolution is workspace-aware for display (`workspace_brand_for_token` uses sender_account workspace), but the suppression effect is global.
- Test `test_unsubscribe_is_global_not_scoped_to_workspace` proves: unsub from workspace-A-sent token suppresses recipient globally, cancels pending queue row for workspace B sender account, and `dispatch_decision` blocks.
- "Should it?" Lane asked to report; code currently makes it global. This means a recipient opting out of Workspace A is also suppressed for Workspace B (cross-brand/global). That is stricter than workspace-local suppression (safe for CAN-SPAM recipient opt-out) but may conflict with a product expectation of per-workspace lists; reported as observed behavior/risk, no fix.

## Validation

```powershell
cd C:\agent-work\oc17-reply-deep
$env:AWS_EC2_METADATA_DISABLED='true'
python -m pytest -q tests/test_n3_unsub.py
# 17 passed, 98 warnings in 10.33s
```

## Findings / risks (report only)

1. **No token expiry/TTL** for unsubscribe tokens (`sent_messages.tracking_token` lookup only). Functional but means links never expire; replay is idempotent/safe.
2. **Processing-claim timing gap (mitigated):** unsubscribe SQL cancels only `pending` queue rows; an already-`processing` row is not status-cancelled by unsubscribe, but suppression state is committed and all observed send guards (worker post-claim `suppressed_now`, `dispatch_decision`, `execute_authorized_submission`, `send_email`) block before provider handoff.
3. **Possible in-flight network window (inherent):** if provider handoff was already in progress before unsubscribe commit, code cannot retract it (no post-handoff unsend observed); future sends remain blocked.
4. **Cross-workspace suppression is global** (blocklist/permission keyed by recipient, not workspace). Opt-out from workspace A blocks workspace B same-recipient sends.
5. **Unsubscribe depends on base_url for rendered link** in worker (`base_url` empty => `unsub_url` empty); footer/header become conditional. Templates contain `{{unsubscribe_url}}` placeholders; missing base_url would risk unrendered/absent unsubscribe link. (No hard block observed at render time.)
6. **HEAD /api/unsub/{token} returns 405** (not 200/confirm) but does not mutate.

No product changes made. No PR created.
