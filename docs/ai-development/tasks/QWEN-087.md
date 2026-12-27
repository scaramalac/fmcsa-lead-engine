# QWEN-087 — template editor mobile overflow audit-fix round 2
worker: OC-6 — branch qwen/qwen-087-editor-mobile-fixes — base e598ab283dd55c0b82c8a5e7534551ac03335401
allowed: static/styles.css ONLY
Your studio fixes merged clean (#193). Now apply the same rigorous audit+fix method to the TEMPLATE EDITOR surface specifically: sequence step rows, editor inputs, version-history panel at 320/390px. Measure first (paste scrollWidth evidence), fix only genuine overflow/clipping with conservative scoped CSS, no restructuring. Validate: full pytest green + before/after measurements. Draft PR.
