"""Publication checks; report locations only, never suspected values."""
from pathlib import Path
import re
import subprocess

def git(*args):
    return subprocess.check_output(["git", *args])

bad = []
for line in git("log", "--all", "--format=%ae%n%ce").decode().splitlines():
    if line and not line.endswith("@users.noreply.github.com") and line != "41898282+github-actions[bot]@users.noreply.github.com":
        bad.append("non-noreply commit identity")
patterns = {
    "private user directory": re.compile(rb"(?i)/Users/[a-z0-9._-]+"),
    "private network suffix": re.compile(rb"(?i)\.ts\.net\b"),
    "personal email": re.compile(rb"(?i)[a-z0-9._%+-]+@(?:gmail|outlook|icloud|yahoo)\.com\b"),
}
files = git("ls-files", "-z").decode().split("\0")
for path in filter(None, files):
    if path == "scripts/publication-check.py":
        continue
    data = Path(path).read_bytes()
    for rule, pattern in patterns.items():
        if pattern.search(data):
            bad.append(f"{path}: {rule}")
if bad:
    raise SystemExit("\n".join(sorted(set(bad))))
print("Publication checks passed: tracked paths, private path/email patterns, and commit identities.")
