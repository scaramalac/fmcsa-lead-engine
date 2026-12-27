# QWEN-066 — lead drawer mobile overflow fixes (P0/P1 from your own QWEN-063 audit)
worker: OC-6 — branch qwen/qwen-066-drawer-mobile-fixes — base cfbd1b772da863bc36b43a86bf76160e67faf741
allowed: static/styles.css ONLY (media-query additions/overrides; do not restructure existing rules)

Fix the overflow defects YOUR audit found — implement exactly these, inside @media (max-width: 768px) blocks (or finer 480px tiers if needed):
1. Onboarding action row (#onboardBlock children: obSignedDate/obRevenue/obSaveBtn/obFileInput): add flex-wrap + min-width:0 on inputs so nothing clips at 320/390. The inline display:flex is in index.html — you may NOT edit index.html; override via CSS (#onboardBlock > div or appropriate selector with flex-wrap:wrap !important if needed — prefer specificity over !important).
2. .task-add rows (taskNote/taskDue/drawerAddTaskBtn, leadTagsInput/saveTagsBtn): flex-wrap:wrap + flex children min-width:0; date inputs may go full-width on wrap.
3. .kv grid: at <=480px collapse to single column (grid-template-columns: 1fr) with .k/.v full width, OR reduce label column to 110px at 481-768px — pick whichever keeps copy buttons reachable; justify briefly in PR.
4. .detail-content padding: reduce horizontal padding at <=480px (e.g. 0 14px) to reclaim width.
Validation: full pytest suite green (CSS-only but suite must pass); in your PR paste computed-width evidence if you can measure (jsdom or manual math), otherwise precise reasoning per defect. NO behavioral/JS changes. Draft PR with real output.
