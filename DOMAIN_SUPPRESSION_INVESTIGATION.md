# Domain-wide suppression investigation (Dec 22 release-audit point 10)

## What the audit asked

> Investigate the existing domain-wide suppression behavior. Individual unsubscribe requests
> should ordinarily suppress the individual recipient. Preserve intentional organization-wide
> opt-outs and existing suppression records. Document any proposed historical corrections for
> my separate approval.

## Findings (code evidence)

**Before this branch:** `perform_unsubscribe` suppressed the recipient AND the recipient's
entire domain on every individual unsubscribe:

```python
suppress_email(conn, email, "unsubscribed")
...
if "@" in email:
    suppress_domain(conn, email.split("@")[-1], "unsubscribed")
```

Consequence: one carrier clicking unsubscribe at `smallco.com` suppressed *every other
carrier* sharing that domain — including distinct businesses on shared hosting domains.
For small-carrier custom domains this mostly affected one company, but for shared domains
(registrars, franchise arrangements) it silently destroyed reachable inventory.

**After this branch:** individual unsubscribes suppress the individual only
(`tests/test_unsubscribe_flow.py::test_individual_unsub_does_not_suppress_domain`).

## Round-3 revision: the implicit note-based inference (removed)

The original investigation covered the unsubscribe path. Round 3 surfaced a second, distinct
implicit restriction hiding in the send-time checks themselves: both `recipient_is_suppressed`
and `process_send_queue` treated a domain as globally restricted whenever ANY outreach lead at
that domain sat in `do_not_contact` with free-text notes merely *mentioning* "unsubscrib".
Free-text note matching is not evidence of organization-wide intent — notes say things like
"asked about unsubscribe pricing" or "not the unsubscribe contact". One carrier's individual
opt-out (or a staff note containing the word) silently suppressed every other independently
eligible contact at the domain.

**After this revision:** organization-wide restriction requires an EXPLICIT `kind='domain'`
blocklist row. Individual opt-outs suppress the individual only. New suppression events always
carry explicit scope — never inferred scope.

### Historical cases: held, not silently reactivated

Removing the inference does NOT reactivate contacts it historically restricted. The migration
helper `migrate_domain_suppression_scope(conn)` converts each domain previously held ONLY by the
inference into an explicit review-marked blocklist row
(`historical-inference-review: ...`) — they stay held for separate operator review, plainly
labeled, reversible one-by-one. The helper never runs implicitly; it executes at migration time
under operator control, and applying it to production data requires Stan's separate approval
like every other historical correction.

## What is preserved

- **Existing suppression records are untouched** — no migration removes or alters any
  blocklist row. Every historically suppressed domain stays suppressed.
- **Intentional organization-wide opt-outs remain possible** — a recipient can still ask
  "never contact anyone at this company" and an operator can add the domain manually through
  the blocklist UI. The blocklist kind='domain' mechanism itself is unchanged.
- Spam complaints still suppress at the level the operator configured — complaint handling
  is a separate path, not modified here.

## Proposed historical corrections — REQUIRES STAN'S SEPARATE APPROVAL, not applied

Production-only queries (cannot run from development per constraints; run at deploy review):

1. `SELECT value, created_at FROM blocklist WHERE kind='domain' AND reason='unsubscribed'`
   — these rows were created by the old individual-unsubscribe behavior. Proposed correction:
   review each; domains with exactly one carrier in the registry can stay suppressed
   (equivalent to individual); domains hosting multiple unrelated carriers should be
   reverted to individual-recipient suppressions only. **Nothing here is applied without
   explicit approval.**
2. Leads whose status became do_not_contact purely via domain cascade may be recovered
   one-by-one after review — but never automatically; re-contacting anyone requires the
   permission ledger to show a valid basis first.

## Scanner-activity note

Per the audit instruction, scanner activity is NOT assumed responsible for historical
unsubscribes. The new event tracking (`unsub_link_visit` vs `unsub_confirmed` vs
`unsub_mailbox_provider`) will produce real evidence going forward; only then can a
data-driven correction be proposed.
