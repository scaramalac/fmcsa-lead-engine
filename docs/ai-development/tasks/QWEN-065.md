# QWEN-065 — template personalization token coverage proofs
worker: OC-4 — branch qwen/qwen-065-personalization-token-tests — base d0e278b18005060d9c530f0c813ccf32915248d2
allowed: tests/test_personalization_tokens.py ONLY

Enumerate every personalization token the rendering layer supports (read app/outreach.py rendering code exactly), then prove: (1) each documented token renders correctly with synthetic lead data; (2) unknown tokens render honestly (whatever the implementation does — pass through, blank, or error — pin the actual behavior); (3) missing lead fields never produce raw {{...}} in output where the implementation claims to strip them; (4) spintax interaction — tokens inside spintax blocks render in all branches; (5) HTML-escaping of injected values (XSS-shaped synthetic input like <script> in company name must not survive unescaped where escaping is claimed). Pin ACTUAL behavior. Full suite green. Draft PR, actual output.
