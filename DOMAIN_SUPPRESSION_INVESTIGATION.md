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
