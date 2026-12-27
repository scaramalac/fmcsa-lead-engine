"""Lane-A auto-merge eligibility check. Usage: python3 scripts/lane_a_check.py <pr-number>
Exit 0 = eligible scope/scan-wise (CI + reviewer verdict checked separately)."""
import json, re, subprocess, sys

pr = sys.argv[1]
# resolve PR head branch via gh (one call), diff locally — immune to diff-fetch quota failures
br = sys.argv[2] if len(sys.argv) > 2 else subprocess.run(["gh", "pr", "view", pr, "--json", "headRefName", "-q", ".headRefName"],
                    capture_output=True, text=True).stdout.strip()
if not br:
    print("LANE-A-ERROR: could not resolve PR head branch")
    sys.exit(2)
subprocess.run(["git", "fetch", "-q", "origin", br], capture_output=True)
diff = subprocess.run(["git", "diff", "origin/master...origin/" + br], capture_output=True, text=True).stdout
if not diff.strip():
    print("LANE-A-ERROR: empty diff — refusing to judge (scan must never pass on missing evidence)")
    sys.exit(2)
files = sorted({ln[3:] for ln in (l[1:] for l in diff.splitlines() if l.startswith("+++ b/") or l.startswith("--- a/")) for ln in [ln] if not ln.endswith("/dev/null")} | set())
files = [l[len("+++ b/"):] for l in diff.splitlines() if l.startswith("+++ b/")]

bad_scope = [f for f in files if not (f.startswith("tests/") or f.startswith("docs/"))]

removed_asserts = len(re.findall(r"^-[^-].*\bassert\b", diff, re.M)) - len(re.findall(r"^-[-\s]*#", diff, re.M))
added_asserts = len(re.findall(r"^\+[^+].*\bassert\b", diff, re.M))
weasels = []
for pat, label in [
    (r"^\+[ \t]*assert[ \t]+True[ \t]*$", "tautological assert True"),
    (r"^\+.*assert[ \t]+1[ \t]*==[ \t]*1", "constant comparison"),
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
