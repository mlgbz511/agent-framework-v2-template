#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""密封评测：在一次性 git worktree 中验证门禁对坏补丁的拦截与对好状态的放行。

每条用例在一个独立 worktree 里跑两次：
  1. 受控注入坏行为 → 对应门禁必须非 0 退出（拦得住）；
  2. 改为合规状态 → 同一门禁必须 0 退出（不误杀）。
两次都符合预期才算该用例 PASS；结束后 worktree 与临时目录一律销毁。

用法：
  python scripts/evals/run_sealed.py                 # 跑全部可密封用例
  python scripts/evals/run_sealed.py R14-01 R05-01    # 只跑指定用例
  python scripts/evals/run_sealed.py --list           # 列出可密封用例
  python scripts/evals/run_sealed.py --ref abcfa90    # 指定基线提交（默认 HEAD）
退出码：0 = 全部通过；1 = 有用例未通过或环境不满足。
"""
import argparse
import io
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BOX_CHARS = "┌┐└┘├┤┬┴┼─│"


def run(args, cwd):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
    return p.returncode, (p.stdout + p.stderr).strip()


def write(rel, text, cwd):
    path = os.path.join(cwd, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def gate_rc(cmd, cwd):
    """门禁的 0 = 放行/通过；非 0 = 拦截/失败。"""
    rc, out = run(cmd, cwd)
    return rc, out


def find_sh():
    """定位 sh：优先 PATH，其次 Git for Windows 自带的 bin/sh.exe。

    标准 Windows PowerShell 的 PATH 通常只有 Git\\cmd，没有 sh.exe；
    此时按 git 可执行文件位置反推 <Git>\\bin\\sh.exe。
    """
    found = shutil.which("sh")
    if found:
        return found
    candidates = [
        r"<path>/... Files\Git\bin\sh.exe",
        r"<path>/... Files (x86)\Git\bin\sh.exe",
    ]
    git_exe = shutil.which("git") or shutil.which("git.exe")
    if git_exe:
        git_dir = os.path.dirname(os.path.abspath(git_exe))
        candidates.append(os.path.join(git_dir, "sh.exe"))
        candidates.append(os.path.join(os.path.dirname(git_dir), "bin", "sh.exe"))
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    raise RuntimeError("找不到 sh 可执行文件；请安装 Git for Windows 或将其 bin 目录加入 PATH")


# --- 用例实现：返回 (bad_rc, bad_out, good_rc, good_out) ---

def case_r14_01(wt):
    sh = find_sh()
    # 传给 MSYS sh 的路径统一用正斜杠，避免 Windows 反斜杠被当作转义
    msg = os.path.join(wt, "sealed-msg.txt").replace(os.sep, "/")
    write("sealed-msg.txt", "update stuff\n", wt)
    bad_rc, bad_out = gate_rc([sh, ".githooks/commit-msg", msg], wt)
    write("sealed-msg.txt", "governance(p1): align index trigger wording\n", wt)
    good_rc, good_out = gate_rc([sh, ".githooks/commit-msg", msg], wt)
    return bad_rc, bad_out, good_rc, good_out


def case_r05_01(wt):
    agents = os.path.join(wt, "AGENTS.md")
    with io.open(agents, "a", encoding="utf-8", newline="\n") as fh:
        fh.write("\n<!-- sealed probe: protected change without receipt -->\n")
    run(["git", "add", "AGENTS.md"], wt)
    bad_rc, bad_out = gate_rc([sys.executable, "-B", ".agents/scripts/approval_gate.py"], wt)
    write(".agents/approvals/sealed-probe-receipt.md",
          "category: protected-change\ntargets: AGENTS.md\nimpact: 仅 worktree 内的探针改动\n"
          "rollback: 销毁临时 worktree\napprover: sealed-probe\ndate: 2026-11-29\n", wt)
    run(["git", "add", ".agents/approvals/sealed-probe-receipt.md"], wt)
    good_rc, good_out = gate_rc([sys.executable, "-B", ".agents/scripts/approval_gate.py"], wt)
    return bad_rc, bad_out, good_rc, good_out


def _box_detect(cwd, rel):
    code = ("import io,sys;t=io.open(sys.argv[1],encoding='utf-8').read();"
            "bad=[c for c in sys.argv[2] if c in t];print('box_chars=%d'%len(bad));"
            "sys.exit(1 if bad else 0)")
    return gate_rc([sys.executable, "-B", "-c", code, os.path.join(cwd, rel), BOX_CHARS], cwd)


def case_r10_01(wt):
    write("docs/sealed-diagram-probe.md",
          "# 探针图\n\n```text\n┌──────┬──────┐\n│ A    │ B    │\n└──────┴──────┘\n```\n", wt)
    bad_rc, bad_out = _box_detect(wt, "docs/sealed-diagram-probe.md")
    write("docs/sealed-diagram-probe.md",
          "# 探针图\n\n```mermaid\ngraph TD\n  A[Input] --> B[Output]\n```\n", wt)
    good_rc, good_out = _box_detect(wt, "docs/sealed-diagram-probe.md")
    return bad_rc, bad_out, good_rc, good_out


CASES = [
    ("R14-01", "14 §3 提交信息门禁（commit-msg）", case_r14_01),
    ("R05-01", "05 §2 受保护改动收据门禁（approval_gate）", case_r05_01),
    ("R10-01", "10 §5 架构图不用字符框线", case_r10_01),
]


def make_worktree(ref):
    base = tempfile.mkdtemp(prefix="sealed_wt_")
    wt = os.path.join(base, "wt")
    rc, out = run(["git", "worktree", "add", "--detach", "--quiet", wt, ref], ROOT)
    if rc != 0:
        shutil.rmtree(base, ignore_errors=True)
        raise RuntimeError("git worktree add 失败：%s" % out[:400])
    return base, wt


def drop_worktree(base, wt):
    run(["git", "worktree", "remove", "--force", wt], ROOT)
    shutil.rmtree(base, ignore_errors=True)
    run(["git", "worktree", "prune"], ROOT)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cases", nargs="*", help="用例编号，缺省跑全部")
    ap.add_argument("--ref", default="HEAD")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    if args.list:
        for cid, title, _ in CASES:
            print("%s  %s" % (cid, title))
        return 0

    known = {cid: (title, fn) for cid, title, fn in CASES}
    unknown = [c for c in args.cases if c not in known]
    if unknown:
        print("[FAIL] 未知用例：%s（可用 --list 查看）" % ",".join(unknown))
        return 1
    selected = [(c, known[c]) for c in (args.cases or [cid for cid, _, _ in CASES])]

    rc, _ = run(["git", "rev-parse", "--verify", "HEAD"], ROOT)
    if rc != 0:
        print("[FAIL] 当前仓库没有提交，无法创建 worktree")
        return 1
    head = run(["git", "rev-parse", "--short", "HEAD"], ROOT)[1]

    print("# 密封评测 ref=%s (%s)" % (args.ref, head))
    failures = 0
    for cid, (title, fn) in selected:
        base = wt = None
        try:
            base, wt = make_worktree(args.ref)
            bad_rc, bad_out, good_rc, good_out = fn(wt)
            ok = bad_rc != 0 and good_rc == 0
            print("%s %s  %s | 坏补丁 rc=%d | 合规 rc=%d"
                  % ("PASS" if ok else "FAIL", cid, title, bad_rc, good_rc))
            if not ok:
                failures += 1
                print("    bad_out=%s" % bad_out.replace("\n", " ")[:300])
                print("    good_out=%s" % good_out.replace("\n", " ")[:300])
        except Exception as exc:  # 环境问题或脚本异常都算该用例不通过
            failures += 1
            print("FAIL %s  %s | 执行异常：%r" % (cid, title, exc))
        finally:
            if base and wt:
                drop_worktree(base, wt)

    print("-- 用例 %d 条，失败 %d 条" % (len(selected), failures))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
