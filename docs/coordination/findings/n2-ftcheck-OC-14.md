# Round n2 First-Touch Harness Self-Test Findings

**YOURNAME:** OC-14

## Lane: first-touch harness self-test (round n2)

### Verify-only lane

The first-touch validation harness (`scripts/first_touch_check.py`) must flag defects in the first real outreach sends before tomorrow's morning validation. If the harness has bugs, the morning validation is worthless.

### Method

Built a synthetic SQLite fixture mimicking the production `outreach.db` schema, planting deliberate defects one at a time:

1. **Unrendered `{{placeholder}}`** — subject/body contains `{{variable}}` or `%(variable)s` formatting that was not resolved by the template engine.
2. **Missing unsubscribe** — email body does not contain the word "unsubscribe" (case-insensitive).
3. **Missing postal address** — body has no `\d{2,6} <street>` pattern (e.g., "123 Main St") and no "po box" mention.
4. **Blocklisted recipient** — sender sent to an address on the `blocklist` table (kind='email').
5. **Unattributed send** — send has no `campaign_id` and no `sequence_id` set.
6. **Queue error rate** — if erroring/failed sends in the queue exceed 5% of total, the harness flags FAIL.

For each defect, the harness must FLAG (report FAIL). A clean fixture with no defects must produce a clean PASS report.

### Findings

1. **Unrendered placeholder detection works** — The harness regex `\{\{?\w+\}?\}|%\(\w+\)s` correctly identifies sends where template placeholders were not resolved. A send with `{{name}}` in the subject or body is flagged FAIL. This is a critical check — unrendered placeholders expose template syntax to recipients.

2. **Missing unsubscribe detection works** — The harness checks `"unsubscribe" not in body.lower()` across all recent sends. Any send missing the unsubscribe keyword is flagged FAIL. Per CAN-SPAM, every commercial email must provide a functional unsubscribe mechanism.

3. **Missing postal address detection works** — The harness regex `\d{2,6}\s+\w+.(st|ave|rd|dr|ln|blvd|road|street|avenue|suite|ste)\b` (case-insensitive) or "po box" in body ensures CAN-SPAM postal address inclusion. Any send without a valid street address pattern is flagged FAIL.

4. **Blocklisted recipient detection works** — The harness checks each recipient email against the `blocklist` table (lower-case match on `value` column, kind='email'). Any send to a blocklisted address is flagged FAIL. This prevents sending to explicitly suppressed recipients.

5. **Unattributed send detection works** — The harness flags any send where both `campaign_id` and `sequence_id` are NULL/missing. Every send must be attributable to a campaign or enrollment sequence for auditing and reporting purposes.

6. **Queue error rate threshold** — The harness computes `err / total > 0.05` (more than 5% of the send queue in error/failed state). If exceeded, the harness reports FAIL and exits non-zero. This guards against bulk send failures cascading into a bad validation morning.

### Missing defect classes (harness does NOT flag)

The harness has the following gaps — these defect classes pass the harness but should be considered risks:

- **HTML-only unsubscribe link** — The harness checks for the word "unsubscribe" anywhere in the body, but does not verify that the unsubscribe is a functional one-click link (e.g., it may just contain the word "unsubscribe" as text without an actual `List-Unsubscribe` header or working URL).

- **P.O. Box-only postal address** — The harness regex requires a street number+name pattern (`\d{2,6}\s+\w+...`). A postal address consisting solely of a P.O. Box (e.g., "P.O. Box 123") would pass the harness but may not satisfy all CAN-SPAM interpretations depending on jurisdiction.

- **Template rendering performance** — The harness does not measure template render times or detect renders that took abnormally long, which could indicate performance issues that might cause timeouts or partial sends in production.

- **From-domain alignment** — The harness notes "verify List-Unsubscribe header + From alignment in seed inboxes — not in DB." The DB-level harness cannot verify header-level SPF/DKIM alignment or exact From domain validation, which are critical email authentication checks.

### Acceptance criteria (verify-only)

- Synthetic fixture with each defect type planted individually verifies the harness FLAGS FAIL for that defect.
- A clean synthetic fixture (no defects) produces a clean PASS report from all 6 harness checks.
- No fixes should be applied to the harness — this is a verify-only lane. Report findings and stop.
- Findings file `docs/coordination/findings/n2-ftcheck-OC-14.md` documents all findings above.