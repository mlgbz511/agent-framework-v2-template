#!/usr/bin/env python3
"""Pre-commit approval gate: high-risk staged changes require a receipt."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from receipt_validator import parse_receipt_text, validate_receipt_fields  # noqa: E402

PROTECTED = ("AGENTS.md", ".agents/rules/", ".agents/scripts/check_governance.py",
             ".agents/scripts/approval_gate.py", ".githooks/")
DEPENDENCY = (".agents/scripts/requirements.txt", "package.json", "package-lock.json",
              "pnpm-lock.yaml", "pyproject.toml", "poetry.lock")
GATE = (".githooks/", ".agents/scripts/check_governance.py", ".agents/scripts/approval_gate.py")
RECEIPT_DIR = ".agents/approvals/"


def git(*args):
    return subprocess.run(["git"] + list(args), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def have_head():
    return git("rev-parse", "--verify", "HEAD").returncode == 0


def staged_entries():
    res = git("diff", "--cached", "--name-status", "-M", "-C")
    if res.returncode != 0:
        return None
    entries = []
    for line in res.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            entries.append((parts[0], parts[1], parts[2] if len(parts) > 2 else ""))
    return entries


def read_staged_text(path):
    res = git("show", f":{path}")
    if res.returncode != 0:
        return None
    return res.stdout


def under(path, prefixes):
    return any(path == p or path.startswith(p) for p in prefixes)


def parse_receipts(staged):
    parsed = []
    for status, path, new_path in staged:
        if status.startswith("D"):
            continue
        target = new_path if status.startswith(("R", "C")) and new_path else path
        if not target.startswith(RECEIPT_DIR) or not target.endswith(".md"):
            continue
        if os.path.basename(target).lower() == "readme.md":
            continue
        text = read_staged_text(target)
        if text is None:
            continue
        fields = parse_receipt_text(text)
        cat = str(fields.get("category") or "").strip()
        if not cat:
            print("approval_gate: %s 缺 category 字段" % target)
            continue
        parsed.append((target, fields))
    return parsed


def main() -> int:
    if not have_head():
        print("approval_gate: 仓库尚无提交（初始导入），跳过收据门禁")
        return 0
    staged = staged_entries()
    if staged is None:
        print("approval_gate: 无法读取 staged diff（仓库异常），拒绝提交")
        return 1
    if not staged:
        return 0

    required = {}
    deleted = []
    for status, path, new_path in staged:
        code = status[0]
        if code == "D":
            deleted.append(path)
            if under(path, PROTECTED):
                required.setdefault("deletion", []).append(path)
        elif code == "R":
            deleted.append(path)
            if under(path, PROTECTED):
                required.setdefault("deletion", []).append(path)
            for p in (path, new_path):
                if not p:
                    continue
                if under(p, PROTECTED):
                    required.setdefault("protected-change", []).append(p)
                if under(p, DEPENDENCY):
                    required.setdefault("dependency", []).append(p)
                if under(p, GATE):
                    required.setdefault("gate-change", []).append(p)
        elif code in ("A", "M", "C", "T", "U"):
            target = new_path if code == "C" and new_path else path
            if under(target, PROTECTED):
                required.setdefault("protected-change", []).append(target)
            if under(target, DEPENDENCY):
                required.setdefault("dependency", []).append(target)
            if under(target, GATE):
                required.setdefault("gate-change", []).append(target)

    if len(deleted) >= 2:
        required.setdefault("deletion", []).extend(deleted)

    if not required:
        return 0

    staged_receipts = parse_receipts(staged)
    missing = []
    for cat, targets in required.items():
        uniq_targets = sorted(set(targets))
        matched = False
        reasons = []
        for rpath, fields in staged_receipts:
            if str(fields.get("category") or "").strip() != cat:
                continue
            ok, msg = validate_receipt_fields(fields, expected_category=cat, required_targets=uniq_targets)
            if ok:
                matched = True
                break
            reasons.append(f"{rpath}: {msg}")
        if not matched:
            detail = "; ".join(reasons) if reasons else "未暂存同类别有效收据"
            missing.append((cat, uniq_targets, detail))

    if not missing:
        return 0
    print("approval_gate: 本次提交命中高风险类别，缺少有效审批收据：")
    for cat, uniq_targets, detail in missing:
        print("  - %s: %s (%s)" % (cat, ", ".join(uniq_targets[:6]), detail))
    print("请按 .agents/approvals/README.md 写收据并一并暂存；收据只证明批准存在。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
