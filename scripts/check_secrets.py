"""Fail if a tracked file looks like it contains a live credential.

This exists because a real DeepSeek key sat in LLM_CONFIGURATION.md for hours on a
public repo, disguised as an example value. Documentation is exactly where a key
looks harmless, so the check covers every tracked file rather than only .env.

  python scripts/check_secrets.py            # scan tracked files
  python scripts/check_secrets.py --staged   # scan what git add staged
"""
from __future__ import annotations

import re
import subprocess
import sys

# A real key, not a placeholder: long random tail after a known prefix.
PATTERNS = [
    ("deepseek/openai-style key", re.compile(r"sk-[A-Za-z0-9]{24,}")),
    ("modelscope key", re.compile(r"ms-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}")),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("aws access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github token", re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}")),
]

# These are obviously fake and should not fail the build.
ALLOW = ("sk-your_", "your_", "xxxx", "example", "placeholder", "<your", "sk-test")


def tracked_files():
    out = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8", "ignore").split("\0") if p]


def staged_files():
    out = subprocess.run(["git", "diff", "--cached", "--name-only", "-z"],
                         capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8", "ignore").split("\0") if p]


def scan(paths):
    hits = []
    for p in paths:
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                for n, line in enumerate(f, 1):
                    low = line.lower()
                    if any(a in low for a in ALLOW):
                        continue
                    for label, rx in PATTERNS:
                        for m in rx.finditer(line):
                            hits.append((p, n, label, m.group(0)[:12] + "..."))
        except (OSError, UnicodeDecodeError):
            continue
    return hits


def main(argv):
    paths = staged_files() if "--staged" in argv else tracked_files()
    hits = scan(paths)
    for p, n, label, preview in hits:
        print("{}:{}: {} {}".format(p, n, label, preview))
    if hits:
        print("\n{} credential-looking string(s) found. Remove them before committing.".format(len(hits)))
        return 1
    print("no credentials found in {} file(s)".format(len(paths)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
