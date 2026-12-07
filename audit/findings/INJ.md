# MODULE INJ — Injection (SQL, template, header, SMTP, command)

| Sub-check | Status | Evidence |
|---|---|---|
| SQL injection — all inputs | PASS | round 2: all endpoints parameterized; UNION/error-based probes on search/filter params returned clean; FTS5 query builder tokenizes input (round 6: `fts_query_text` strips to `[A-Za-z0-9]+` tokens) |
| Template injection / double evaluation | PASS | merge data never re-evaluated as template code; `{{7*7}}`-style and nested-tag payloads render literally; lead-controlled fields escaped (`test_item3`, merge-tag suite) |
| HTML/script injection in outbound | PASS | item 3 closeout — MIME body escaping proven on wire copy |
| Header injection (CR/LF in subject/name/addresses) | PASS | round 5: `\r\n` payloads in subject/display-name rejected/encoded by email.headerregistry; no Bcc/Reply-To injection possible |
| SMTP smuggling | N/A | no embedded MTA — submission is AWS SES API over HTTPS, not SMTP DATA phase |
| Command injection | PASS | no `os.system`/`subprocess` with user input anywhere in app/ (grep-verified round 2) |
| Spintax malformed braces | PASS | round 4: unmatched-brace input falls through literally, no crash |
| NoSQL/LDAP/XML/XXE | N/A | no such parsers in the stack (no XML ingestion anywhere; SNS payload is JSON) |
| CSV formula injection on export | PASS | round 6: `=`/`+`/`-`/`@`/tab-prefixed cells quote-escaped in every export |
