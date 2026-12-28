# QWEN-018 — workspace campaign action rows responsive at mobile widths

owner: OC-6
base_sha: 5fd14643335189c17ecbba6670f726820761d67a
branch: qwen/qwen-018-campaign-rows-responsive
allowed files: static/styles.css ONLY

## Context
Browser-verified defect: inside the templates view at mobile widths the workspace campaign
rows (the flex rows carrying duplicate / fill pipeline / autofill / sending / pause /
archive buttons) overflow horizontally — inner content ~640-880px wide — so on phones those
action buttons are unreachable. The editor itself was fixed in QWEN-015; this is the
sibling component in the same panel.

## Implement
In static/styles.css ONLY, additive rules inside mobile media queries consistent with the
QWEN-015 pattern: campaign action rows wrap (flex-wrap) or stack so every button is
reachable at 390px without horizontal scrolling; buttons keep min-height >= 30px; no page
overflow (scrollWidth <= viewport). Desktop layout must be byte-identical in effect —
media queries only.

## Validation
Full suite green. In the PR describe which rows/selectors you targeted and how you
confirmed desktop is untouched (media query boundaries).
