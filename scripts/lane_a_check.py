"""Lane-A auto-merge eligibility check. Usage: python3 scripts/lane_a_check.py <pr-number>
Exit 0 = eligible scope/scan-wise (CI + reviewer verdict checked separately)."""
import json, re, subprocess, sys

pr = sys.argv[1]
files = json.loads(subprocess.run(
    ["gh", "pr", "view", pr, "--json", "files", "-q", ".files[].path"],
    capture_output=True, text=True).stdout or "[]")
if not files:
    out = subprocess.run(["gh", "api", f"repos/{{owner}}/{{repo}}/pulls/{pr}/files", "--jq", ".[].filename"],
                         capture_output=True, text=True).stdout
    files = out.strip().splitlines()

bad_scope = [f for f in files if not (f.startswith("tests/") or f.startswith("docs/"))]
diff = subprocess.run(["gh", "pr", "diff", pr], capture_output=True, text=True).stdout

removed_asserts = len(re.findall(r"^-[^-].*\bassert\b", diff, re.M)) - len(re.findall(r"^-[-\s]*#", diff, re.M))
added_asserts = len(re.findall(r"^\+[^+].*\bassert\b", diff, re.M))
weasels = []
for pat, label in [
    (r"^\+\s*assert\s+True\s*$", "tautological assert True"),
    (r"^\+.*assert\s+1\s*==\s*1", "constant comparison"),
    (r"^\+\s*(print|pass)\s*(#.*)?$", "print/pass-only line"),
]:
    hits = re.findall(pat, diff, re.M)
    if hits:
        weasels.append(f"{label} x{len(hits)}")

print(f"files: {len(files)} ({', '.join(files[:6])}{'...' if len(files) > 6 else ''})")
print(f"scope-clean: {not bad_scope}" + (f" — OUT OF SCOPE: {bad_scope}" if bad_scope else ""))
print(f"assertions: +{added_asserts} added, ~{max(removed_asserts, 0)} removed-lines-with-assert")
print(f"weasel-scan: {'clean' if not weasels else 'HITS: ' + '; '.join(weasels)}")
ok = not bad_scope and not weasels
print("LANE-A-SCOPE-OK" if ok else "LANE-A-BLOCKED")
sys.exit(0 if ok else 1)
