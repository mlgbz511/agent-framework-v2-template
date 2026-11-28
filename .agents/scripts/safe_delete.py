#!/usr/bin/env python3
"""Controlled workspace file deletion tool with approval receipt enforcement.

Default mode is --dry-run. Actual deletion requires --confirm and (when deleting
protected paths or >=2 tracked files) a valid deletion receipt under .agents/approvals/.
"""
import argparse
import os
import re
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PROTECTED = ("AGENTS.md", ".agents/rules/", ".agents/scripts/check_governance.py",
             ".agents/scripts/approval_gate.py", ".githooks/")
REQUIRED_FIELDS = ("category", "targets", "impact", "rollback", "approver", "date")


def norm_rel(path):
    abs_p = os.path.abspath(os.path.join(ROOT, path)) if not os.path.isabs(path) else os.path.abspath(path)
    if os.path.commonpath([ROOT, abs_p]) != ROOT:
        raise ValueError(f"拒绝工作区外路径: {path}")
    rel = os.path.relpath(abs_p, ROOT).replace(os.sep, "/")
    if rel == ".git" or rel.startswith(".git/"):
        raise ValueError(f"禁止删除 .git 内部路径: {rel}")
    return rel, abs_p


def is_tracked(rel):
    res = subprocess.run(["git", "ls-files", "--error-unmatch", rel], cwd=ROOT,
                         capture_output=True, text=True)
    return res.returncode == 0


def under_protected(rel):
    return any(rel == p or rel.startswith(p) for p in PROTECTED)


def validate_receipt(receipt_rel, required_targets):
    path = os.path.join(ROOT, receipt_rel)
    if not os.path.exists(path):
        return False, f"收据文件不存在: {receipt_rel}"
    fields = {}
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = re.match(r"^\s*([a-z_]+)\s*:\s*(.+?)\s*$", line)
            if m:
                fields[m.group(1)] = m.group(2)
    miss = [k for k in REQUIRED_FIELDS if not fields.get(k)]
    if miss:
        return False, f"收据缺少字段: {','.join(miss)}"
    if fields.get("category") != "deletion":
        return False, f"收据 category 必须为 deletion，当前: {fields.get('category')}"
    if fields.get("approver", "").lower() in ("agent", "ai", "self", ""):
        return False, "收据 approver 必须为人类用户或工单号"
    targets_text = fields.get("targets", "").replace("\\", "/")
    uncovered = [r for r in required_targets if r not in targets_text and os.path.basename(r) not in targets_text]
    if uncovered:
        return False, f"收据 targets 未覆盖待删文件: {','.join(uncovered)}"
    return True, "ok"


def main():
    ap = argparse.ArgumentParser(description="Safe deletion with approval_gate parity.")
    ap.add_argument("targets", nargs="+", help="Relative or workspace file paths to delete")
    ap.add_argument("--confirm", action="store_true", help="Actually perform deletion")
    ap.add_argument("--reason", default="", help="Reason for deletion")
    ap.add_argument("--receipt", default="", help="Approval receipt path (required for protected or >=2 tracked)")
    args = ap.parse_args()

    resolved = []
    for t in args.targets:
        try:
            rel, abs_p = norm_rel(t)
        except ValueError as exc:
            print(f"[BLOCK] {exc}", file=sys.stderr)
            return 2
        if not os.path.exists(abs_p):
            print(f"[SKIP] 不存在: {rel}")
            continue
        if os.path.isdir(abs_p):
            print(f"[BLOCK] 拒绝递归删除目录: {rel}", file=sys.stderr)
            return 2
        resolved.append((rel, abs_p, is_tracked(rel), under_protected(rel)))

    if not resolved:
        print("无可删除目标。")
        return 0

    tracked_cnt = sum(1 for _, _, tr, _ in resolved if tr)
    has_protected = any(pr for _, _, _, pr in resolved)
    need_receipt = has_protected or tracked_cnt >= 2

    print("=== 删除影响预览 ===")
    for rel, _, tr, pr in resolved:
        tag = (" [PROTECTED]" if pr else "") + (" [tracked]" if tr else " [untracked]")
        print(f"  - {rel}{tag}")
    print(f"合计={len(resolved)} | tracked={tracked_cnt} | protected={has_protected} | 需收据={need_receipt}")
    if tracked_cnt:
        print("回滚方式: git checkout HEAD -- " + " ".join(r for r, _, tr, _ in resolved if tr))

    if not args.confirm:
        if need_receipt:
            if not args.receipt:
                print("[PREVIEW/NEEDS-RECEIPT] 命中受保护路径或删除 ≥2 个已跟踪文件，正式删除须提供 deletion 收据")
            else:
                ok, msg = validate_receipt(args.receipt, [r for r, _, _, _ in resolved])
                print(f"[PREVIEW/RECEIPT] {msg}")
        print("[DRY-RUN] 未传 --confirm，未删除任何文件。")
        return 0
    if need_receipt:
        if not args.receipt:
            print("[BLOCK] 命中受保护路径或删除 ≥2 个已跟踪文件，必须通过 --receipt 提供 deletion 收据", file=sys.stderr)
            return 2
        ok, msg = validate_receipt(args.receipt, [r for r, _, _, _ in resolved])
        if not ok:
            print(f"[BLOCK] 收据校验失败: {msg}", file=sys.stderr)
            return 2
    if not args.reason.strip():
        print("[BLOCK] 使用 --confirm 时必须提供 --reason", file=sys.stderr)
        return 2

    for rel, abs_p, _, _ in resolved:
        os.remove(abs_p)
        print(f"[DELETED] {rel} (reason={args.reason})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
