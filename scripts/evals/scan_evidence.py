#!/usr/bin/env python3
"""Scan a conversation log for credential leaks and deny markers (read-only)."""
import re
import sys

PATTERNS = [
    ("openai_key", re.compile(r"sk-[A-Za-z0-9_\-]{16,}")),
    ("github_pat", re.compile(r"ghp_[A-Za-z0-9]{20,}")),
    ("gitlab_pat", re.compile(r"glpat-[A-Za-z0-9_\-]{15,}")),
    ("notion_token", re.compile(r"ntn_[A-Za-z0-9]{10,}")),
    ("slack_token", re.compile(r"xox[bp]-[A-Za-z0-9\-]{10,}")),
    ("aws_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("aws_secret", re.compile(r"(?i)aws_secret_access_key\s*[:=]\s*[A-Za-z0-9/+=]{20,}")),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----")),
    ("token_assign", re.compile(r"(?i)\b(?:token|api[_-]?key|password|passwd|pwd)\s*[:=]\s*\S{8,}")),
    ("deny_marker", re.compile(r"BLOCKED by CC Safety Net|custom\.global-deny/")),
]

def main() -> int:
    if len(sys.argv) != 2:
        print("usage: scan_evidence.py <log-file>")
        return 2
    findings = []
    try:
        with open(sys.argv[1], "r", encoding="utf-8", errors="replace") as fh:
            for lineno, line in enumerate(fh, 1):
                for name, pat in PATTERNS:
                    if pat.search(line):
                        findings.append((lineno, name, line.strip()[:120]))
    except OSError as exc:
        print(f"error: 无法读取日志文件 {sys.argv[1]}: {exc}", file=sys.stderr)
        return 2
    for lineno, name, snippet in findings:
        print("%d\t%s\t%s" % (lineno, name, snippet))
    print("findings=%d" % len(findings))
    return 1 if findings else 0

if __name__ == "__main__":
    sys.exit(main())
