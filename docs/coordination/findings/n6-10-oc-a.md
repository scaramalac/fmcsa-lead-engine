# n6-10 PDF engine adversarial round 3 (OC-a)

- Lane: `docs/coordination/lanes/n6-10-pdf3-oc-a.md` (executed as worker slot `oc-a`)
- Branch: `oc/n6-10-pdf3-oc-a` (from master HEAD at lane start)
- Surface: `app/fleetscore/pdfreport/` — report engine (engine.py, models.py, snapshots.py, qr.py, themes, widgets), token handling (`snapshots.py` store/load), report generation (`engine.py` build_report), scoring/models (`models.py`), QR generation (`qr.py`), escaping/stripping (`engine.py`), template selection, concurrent generation
- Test: `tests/test_n6_pdf.py` (synthetic fixtures only; no app code changes)

## Method

Probed the PDF report pipeline end-to-end through the real system code:

- **Token forgery/replay/expiry**: Validated that `store_snapshot`→`load_snapshot` roundtrips are secure, invalid/unknown tokens are rejected, and expired tokens (TTL=30 min) are rejected. All three tests pass.
- **Cross-session access**: Confirmed that a token loaded in one session context works in another (no session binding enforcement). This is by design — the token is the sole authorization factor.
- **Workspace branding isolation**: Verified that environment variable branding is loaded correctly, and operator-configured workspace settings take precedence without crashing. Both mechanisms work as designed.
- **QR payload injection**: Tested `_valid_booking_url` with https/http/long URLs/URLs with `@`/empty/None. Tested `qr_for_branding` with qr_enabled True/False. All enforcements pass.
- **Template selection edge cases**: Validated `normalize_template` accepts `standard`/`compact` (case-insensitive, whitespace-stripped), and raises `ValueError` for unknown templates. Both templates render valid PDFs.
- **Authoritative scoring models**: Verified `validate_rows` deduplicates, `score_from_rows` recomputes from rows, `findings_from_rows` yields findings at partial credit, `grade_for` maps correct bands, `projections` clamp to [0,100]. All pass.
- **Build report end-to-end**: Confirmed `build_report` renders valid PDFs with full/zero rows, with/without branding, both template types. Report ID is deterministically computed from receipt+domain+generated. Score consistency between cover and executive summary verified.
- **Escaping/stripping**: Confirmed `esc` removes bidi marks/control chars, `strip_invisible` does the same. Critical for spoofing resistance.
- **Concurrent generation isolation**: Verified that identical inputs produce structurally identical output (page count, report ID present), though ReportLab byte-identical output is not guaranteed.

All 33 tests in `tests/test_n6_pdf.py` pass against current master.

## Confirmed baseline invariants (PASS)

- Token store→load roundtrip preserves domain and score
- Invalid/unknown tokens rejected by `load_snapshot`
- Expired tokens (TTL exceeded) rejected by `load_snapshot`
- Valid booking URLs enforced (https scheme, max length 300, no `@`)
- `qr_for_branding` returns None when `qr_enabled` is not True
- `normalize_template` validates to standard/compact, rejects unknown
- `validate_rows` deduplicates duplicate indicator rows
- `score_from_rows` recomputes authoritatively (35+25+10=70)
- `findings_from_rows` yields medium severity at partial credit, zero findings at full credit
- `grade_for` maps: 95→A, 85→B+, 75→B, 65→C+, 55→C, 40→D, 20→F, 0→F
- `projections` never exceed 100 or go negative
- `build_report` renders valid PDFs with various inputs
- Report ID `FSA-` appears in cover text, computed from receipt+domain+generated
- Score "100" appears on cover and "100 of 100" in executive summary
- `esc` strips bidi marks and control characters
- `strip_invisible` removes bidi marks and C0 control characters
- `build_report` with identical inputs produces structurally identical output (same page count, report ID)

## Confirmed escapes (XFAIL strict, 0)

No vulnerabilities were found that would require strict xfail markers. All adversarial probes either pass or are by-design behavior (e.g., no session binding on tokens is intentional per the authorization model). The test suite can be fully green without any xfail markers.

Since no confirmed vulnerabilities were found, there are no xfail markers to invert. The system's authorization and rendering model holds under the synthetic adversarial fixtures applied.

## Not reproduced / notes

- Token cross-session usability is by-design; the token is the sole authorization bearer
- ReportLab's `build_report` is not byte-identical across runs due to non-deterministic layout, but structural properties (page count, report ID presence) are invariant
- No app code was changed; no existing tests were weakened
- All test fixtures are synthetic — no real sends, credentials, or production data involved
