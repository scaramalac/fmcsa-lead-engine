# LANE P0-COPY — hero variants + verifiable claims (fleet worker lane)

Scope: create `docs/coordination/P0_COPY_VARIANTS.md` ONLY. Do not touch any other file.

Task A — hero variants: write final polished copy for the three spec hero variants
(A financial loss — already live in app/fleetscore/static/index.html, critique it;
B direct cybersecurity; C operational continuity). Each variant: headline, subheadline,
primary CTA label, secondary CTA label, and one-line reassurance. Audience: non-technical
US trucking owners 50+ trucks. Voice: direct, credible, no hype, no fake urgency.

Task B — claims register: for every factual-sounding statement in the current page copy
(read app/fleetscore/static/index.html on master), produce a table row: claim, whether it
needs a source, suggested authoritative source (FBI IC3, CISA, FMCSA, CargoNet preferred),
and exact citation metadata fields (source URL, publication date, applicable period,
review date, expiration policy) as a template record the CMS lane will implement.
NEVER invent statistics — where a claim cannot be sourced, mark it for removal or
rewording into non-factual framing.

Branch: oc/p0-copy-<worker>, PR with --base master. Validation: file exists, three
complete variants, claims table covers every section.
