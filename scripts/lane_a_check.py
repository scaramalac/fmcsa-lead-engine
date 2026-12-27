"""Lane-A auto-merge eligibility check. Usage: python3 scripts/lane_a_check.py <pr-number>
Exit 0 = eligible scope/scan-wise (CI + reviewer verdict checked separately)."""
import json, re, subprocess, sys

pr = sys.argv[1]
out = subprocess.run(["gh", "api", f"repos/scaramalac/fmcsa-lead-engine/pulls/{pr}/files", "--jq", ".[].filename"],
                     capture_output=True, text=True).stdout
files = [f for f in out.strip().splitlines() if f]

bad_scope = [f for f in files if not (f.startswith("tests/") or f.startswith("docs/"))]
diff = subprocess.run(["gh", "pr", "diff", pr], capture_output=True, text=True).stdout

removed_asserts = len(re.findall(r"^-[^-].*\bassert\b", diff, re.M)) - len(re.findall(r"^-[-\s]*#", diff, re.M))
added_asserts = len(re.findall(r"^\+[^+].*\bassert\b", diff, re.M))
weasels = []
for pat, label in [
    (r"^\+[ \t]*assert[ \t]+True[ \t]*$", "tautological assert True"),
    (r"^\+.*assert[ \t]+1[ \t]*==[ \t]*1", "constant comparison"),
    (r"^\+[ \t]*(print|pass)[ \t]*(#.*)?$", "print/pass-only line"),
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
