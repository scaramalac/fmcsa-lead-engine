# QWEN-075 — accessibility quick wins implementation
worker: OC-11 — branch qwen/qwen-075-a11y-fixes — base 97cf7a90c9ffdcc66c7459b9ea264a693a386447
allowed: static/index.html + static/styles.css ONLY
Implement: (1) every input/select/textarea in index.html has an associated label or aria-label (audit — fix only genuine gaps); (2) focus-visible outline consistent across buttons/rows (one rule, no per-element noise); (3) contrast: any text using --muted on white below 4.5:1 gets a darker variant class (measure honestly); (4) skip-to-content link as first focusable element. Conservative, no restructuring. Validate: full pytest green + paste computed-style reasoning. Draft PR.
