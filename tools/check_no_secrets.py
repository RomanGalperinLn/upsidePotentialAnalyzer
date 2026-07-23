#!/usr/bin/env python3
"""Fail if a file (or the staged diff) contains a secret-shaped string (T1).

Self-contained (no gitleaks binary needed), so it runs as a pre-commit hook on
any dev machine. gitleaks in CI (.github/workflows/security.yml) is the
authoritative, entropy-aware gate; this is the fast local safety net.

Usage:
  python tools/check_no_secrets.py [FILE ...]     # scan given files
  python tools/check_no_secrets.py --staged       # scan the staged git diff
Exit 1 (with the offending lines) if anything secret-shaped is found.
"""

from __future__ import annotations

import re
import subprocess
import sys

# apikey=<value>, api_key: <token>, or a bare FMP-style 32+ hex/alnum token that
# is NOT an obvious placeholder/hash. Kept deliberately tight to avoid noise.
PATTERNS = [
    re.compile(r"(?i)apikey=[A-Za-z0-9]{12,}"),
    re.compile(r"(?i)(fmp_?api_?key|api[_-]?key|secret|token)['\"\s:=]+[A-Za-z0-9]{16,}"),
    re.compile(r"\b[A-Fa-f0-9]{32}\b"),   # 32-hex (FMP key shape)
]
# Substrings that mark a match as an obvious non-secret (placeholders, test keys,
# hashes-in-context). Keep small and explicit.
ALLOW = ("YOUR_FMP_API_KEY", "SECRET-TEST-KEY", "ENVKEY", "***", "example",
         "placeholder", "xxxx", "changeme", "<", "sha256", "md5", "hexdigest")


def _is_allowed(line: str) -> bool:
    low = line.lower()
    return any(a.lower() in low for a in ALLOW)


def scan_text(text: str, label: str) -> list[str]:
    hits = []
    for i, line in enumerate(text.splitlines(), 1):
        if _is_allowed(line):
            continue
        for pat in PATTERNS:
            if pat.search(line):
                hits.append(f"{label}:{i}: {line.strip()[:120]}")
                break
    return hits


def main(argv: list[str]) -> int:
    hits: list[str] = []
    if "--staged" in argv:
        diff = subprocess.run(["git", "diff", "--cached", "-U0"],
                              capture_output=True, text=True).stdout
        added = "\n".join(l[1:] for l in diff.splitlines()
                          if l.startswith("+") and not l.startswith("+++"))
        hits += scan_text(added, "<staged diff>")
    else:
        for path in [a for a in argv if not a.startswith("-")]:
            try:
                hits += scan_text(open(path, encoding="utf-8", errors="ignore").read(), path)
            except OSError:
                pass
    if hits:
        print("POTENTIAL SECRET(S) DETECTED — commit blocked (T1):", file=sys.stderr)
        for h in hits:
            print("  " + h, file=sys.stderr)
        print("\nIf this is a false positive, use an env var / placeholder, or "
              "add a narrow ALLOW token in tools/check_no_secrets.py.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
