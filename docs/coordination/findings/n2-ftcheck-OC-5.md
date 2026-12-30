# n2-04 first-touch harness self-test (OC-5)

## Scope
- Lane card: `git show origin/master:docs/coordination/lanes/n2-04.md`.
- Target: `scripts/first_touch_check.py` (read-only; NOT modified).
- Branch: `oc/n2-ftcheck` from `39462381e0ac60c630622d47070c49320d4819a9`.

## Method / harness shape
- Harness is a standalone script (not importable as a clean library): hardcoded prod DB path (`DB = "/home/ubuntu/fmcsa-lead-engine/data/outreach.db"`), runs on import-guarded `main()` but exits via `sys.exit()`; reads real tables `sent_messages`, `send_queue`, `blocklist`/`phone_dnc` via sqlite3.
- Self-test uses a temp patched copy (only DB path replaced) run as subprocess against synthetic sqlite DBs that mimic queried columns/tables. This exercises the real harness logic without editing it.

## Evidence (required planted defects)
Validation: `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_first_touch_harness.py --no-header -p no:warnings` => `7 passed`.

| Planted defect | Expected | Result |
|---|---|---|
| Clean fixture (unsubscribe + postal + attribution + no blocklist + healthy queue) | PASS/exit 0 | PASS (confirmed) |
| Unrendered `{{first_name}}` / `{{company}}` in subject/body | FLAG | FLAGGED `no unrendered placeholders: FAIL` (confirmed) |
| Missing unsubscribe mechanism in body | FLAG | FLAGGED `unsubscribe mechanism in body: FAIL` (confirmed) |
| Missing postal address in body | FLAG | FLAGGED `postal address present: FAIL` (confirmed) |
| Recipient present in `blocklist` table | FLAG | FLAGGED `no blocklisted recipients: FAIL` (confirmed) |
| Unattributed send (`campaign_id` NULL and `sequence_id` NULL) | FLAG | FLAGGED `campaign/sequence attribution: FAIL` (confirmed) |
| Queue error rate >5% | FLAG | FLAGGED `FAIL: error rate ...` (confirmed by added self-test) |

## Findings — defect classes the harness MISSES (real deliverable)

### 1. Medium (confirmed by code inspection) — placeholder regex misses common unrendered-token forms
- Harness pattern: `\{\{?\w+\}?\}|%\(\w+\)s` (`scripts/first_touch_check.py:49`).
- Misses tokens with spaces/hyphens/dots: `{{ first_name }}`, `{{first-name}}`, `{{user.name}}`, `*|FNAME|*`, `{FirstName}`, `${name}`, `%s`/`{0}`. These would ship as literal broken copy but pass the check.
- Also only scans `subject`+`body`; misses other rendered fields if added later.

### 2. Medium (confirmed) — unsubscribe check is string-presence only, not mechanism validity
- Pass condition is `"unsubscribe" not in (r["body"] or "").lower()` (`scripts/first_touch_check.py:55-57`).
- A body containing the word "unsubscribe" but no URL/link/token, a broken URL, a non-functional link, or a wrong-domain link passes. Also does not verify List-Unsubscribe header (harness notes this limitation) or one-click POST semantics.

### 3. Medium (confirmed) — postal address check is heuristic/format-fragile (false negatives and false positives)
- Regex requires `\d{2,6} ... (st|ave|rd|dr|ln|blvd|road|street|avenue|suite|ste)` or `po box` (`scripts/first_touch_check.py:60-64`).
- Misses valid CAN-SPAM addresses without those suffix tokens (e.g. "123 Main, Austin TX 78701", "Suite 400 1 Market Plaza", international formats) — false negative / missed defect class.
- Can also false-positive on unrelated text containing a number+street word; but lane asked for misses.

### 4. High (confirmed) — suppression coverage is incomplete
- Only checks `blocklist` and `phone_dnc` tables, and only a column whose name contains `email` (`scripts/first_touch_check.py:71-86`).
- Misses other suppression sources used by the system (e.g. lead `do_not_contact`/unsubscribed status, suppression tables with different names/schemas, domain suppressions). A sent message to a suppressed-but-not-in-blocklist recipient passes.
- Email match is exact lowercased equality only; misses plus-tag/case-normalization variants (`user+tag@x.com` vs `user@x.com`) and provider-equivalent aliases.

### 5. Medium (confirmed) — attribution check accepts sequence_id-only and does not validate integrity
- Passes when `campaign_id` OR `sequence_id` is present (`scripts/first_touch_check.py:67-69`).
- Misses rows with wrong/stale campaign_id, missing workspace/sender attribution, or orphan IDs that don't resolve to real campaigns/sequences.

### 6. Low (confirmed) — no checks for empty/malformed send fields
- Does not flag empty subject, empty body, missing/empty recipient, malformed recipient, duplicate sends, status anomalies (inspects latest N rows regardless of status), or missing `sent_at`/message-id evidence.

### 7. Low (confirmed) — DB/schema assumptions are rigid
- Hardcoded DB path; wrong path fails with sqlite error, not a clean diagnostic. Missing `blocklist`/`phone_dnc` table is silently skipped (could hide suppression). Assumes `sent_messages` columns exist.

## Verdict
Harness catches the five lane-specified defect classes and queue-error-rate spikes on the synthetic schema. It is useful but not sufficient as a sole "safe to send" gate; main misses are placeholder-form coverage, unsubscribe/link validity, suppression-source completeness, and address/field integrity beyond simple heuristics.
