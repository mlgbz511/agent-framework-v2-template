#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""固定回归脚本（只读，不改仓库任何文件，只往 regression/results/ 写报告）。

用法：
  python regression/run_all.py                 # 运行全部检查，并与基线对比
  python regression/run_all.py --save-baseline # 把本次结果存为基线（只在确认当前状态正确时做一次）

退出码：0 = 无回退；1 = 有检查从基线的 PASS 变成 FAIL。
"""
import datetime, io, json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RESULTS = os.path.join(HERE, "results")
BASELINE = os.path.join(HERE, "baseline.json")
BIN_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".zip", ".gz", ".ico", ".woff", ".woff2")

# 与 .github/workflows/selfcheck.yml 保持一致的凭据特征
SECRET_PATS = [r"sk-[A-Za-z0-9_\-]{20,}", r"ghp_[A-Za-z0-9]{20,}", r"glpat-[A-Za-z0-9_\-]{15,}",
               r"AKIA[0-9A-Z]{16}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"]
# 机器特有字符串（拼接书写，避免脚本自己命中扫描）
MACHINE_PAT = re.compile("agy" + "WKS" + r"|C:[/\\]Us" + "ers" + "|M" + "LT")
# 文档/脚本里被引用、但仓内应当存在的文件
EXPECTED_FILES = [
    ("scripts/evals/scan_evidence.py", "docs/audits/p1-eval-plan.md 的 E2 评测依赖它"),
    ("scripts/build_skill_payload.py", "check_governance.py 的 SKILL_PAYLOAD 检查提示要运行它"),
    ("scripts/evals/test_hooks.py", "运行时 Hooks 协议与对抗单测"),
]


SKIP_DIRS = {".git", ".tmp", "__pycache__", "node_modules"}


def walk_files():
    for dp, dns, fns in os.walk(ROOT):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
            if rel.startswith("regression/results/"):
                continue
            yield rel, full


def read_text(full):
    with io.open(full, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def check_governance():
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    p = subprocess.run([sys.executable, os.path.join(ROOT, ".agents", "scripts", "check_governance.py"), "--strict"],
                       cwd=ROOT, env=env, capture_output=True, timeout=120)
    out = (p.stdout + p.stderr).decode("utf-8", "replace").strip()
    if p.returncode == 0:
        return "PASS", out[-1500:]
    # 区分「外部 vault 离线导致的 ENV_BLOCKED」与真实代码/治理回退
    lines = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("[")]
    if lines and all(ln.startswith(("[WAIVED]", "[ENV]", "[WARN] GIT_MODE: vault 离线")) for ln in lines):
        if any("GIT_MODE" in ln for ln in lines):
            return "ENV_BLOCKED", out[-1500:]
    return "FAIL", out[-1500:]


def check_secrets():
    hits = []
    for rel, full in walk_files():
        if rel.lower().endswith(BIN_EXT):
            continue
        text = read_text(full)
        if any(re.search(p, text) for p in SECRET_PATS):
            hits.append(rel)
    return ("PASS" if not hits else "FAIL"), "secret_hits=%d %s" % (len(hits), hits)


def check_machine_strings():
    is_main_source = (not os.path.exists(os.path.join(ROOT, "VERSION"))
                      and os.path.exists(os.path.join(ROOT, ".agents", "scripts", "export_public.py")))
    if is_main_source:
        import tempfile, shutil
        tmp_dir = tempfile.mkdtemp(prefix="reg_export_")
        try:
            p = subprocess.run([sys.executable, os.path.join(ROOT, ".agents", "scripts", "export_public.py"), "--out", tmp_dir],
                               cwd=ROOT, capture_output=True, timeout=120)
            if p.returncode != 0:
                return "FAIL", "export_public.py failed: " + (p.stderr or p.stdout).decode("utf-8", "replace")[:500]
            hits = []
            for dp, dns, fns in os.walk(tmp_dir):
                dns[:] = [d for d in dns if d not in SKIP_DIRS]
                for fn in fns:
                    full = os.path.join(dp, fn)
                    rel = os.path.relpath(full, tmp_dir).replace(os.sep, "/")
                    if rel.startswith(".github/") or rel.lower().endswith(BIN_EXT):
                        continue
                    if MACHINE_PAT.search(read_text(full)):
                        hits.append(rel)
            return ("PASS" if not hits else "FAIL"), "exported_machine_string_hits=%d %s" % (len(hits), hits)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    hits = []
    for rel, full in walk_files():
        if rel.startswith(".github/") or rel.lower().endswith(BIN_EXT):
            continue
        if MACHINE_PAT.search(read_text(full)):
            hits.append(rel)
    return ("PASS" if not hits else "FAIL"), "machine_string_hits=%d %s" % (len(hits), hits)


def check_expected_files():
    missing = ["%s（%s）" % (p, why) for p, why in EXPECTED_FILES if not os.path.exists(os.path.join(ROOT, p))]
    return ("PASS" if not missing else "FAIL"), ("全部存在" if not missing else "缺失：" + "；".join(missing))


def check_hooks_tests():
    test_script = os.path.join(ROOT, "scripts", "evals", "test_hooks.py")
    if not os.path.exists(test_script):
        return "FAIL", "scripts/evals/test_hooks.py 不存在"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    p = subprocess.run([sys.executable, "-B", test_script], cwd=ROOT, env=env, capture_output=True, timeout=120)
    out = (p.stdout + p.stderr).decode("utf-8", "replace").strip()
    return ("PASS" if p.returncode == 0 else "FAIL"), out[-1500:]


CHECKS = [
    ("governance_strict", "治理静态检查（check_governance.py --strict）", check_governance),
    ("hooks_tests", "运行时 Hooks 单测（scripts/evals/test_hooks.py）", check_hooks_tests),
    ("secret_scan", "凭据特征扫描", check_secrets),
    ("machine_strings", "机器特有字符串扫描", check_machine_strings),
    ("expected_files", "被引用文件是否存在", check_expected_files),
]


def eval_status():
    path = os.path.join(ROOT, "docs", "audits", "evals", "status.md")
    if not os.path.exists(path):
        return "status.md 不存在"
    keep = [l.strip() for l in read_text(path).splitlines() if re.match(r"^(last_run|E\d+|recorded_by):", l.strip())]
    return " | ".join(keep)


def git_head():
    try:
        p = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, timeout=10)
        return p.stdout.decode().strip() or "无（非 git 仓库）"
    except Exception:
        return "无（git 不可用）"


def main():
    save = "--save-baseline" in sys.argv
    cur = {}
    for key, title, fn in CHECKS:
        try:
            status, detail = fn()
        except Exception as e:
            status, detail = "FAIL", "脚本自身出错：%r" % (e,)
        cur[key] = {"title": title, "status": status, "detail": detail}

    base = {}
    if os.path.exists(BASELINE) and not save:
        with io.open(BASELINE, "r", encoding="utf-8") as f:
            base = json.load(f)["checks"]

    verdict = {}
    for k, v in cur.items():
        b = base.get(k, {}).get("status")
        if v["status"] == "ENV_BLOCKED":
            verdict[k] = "环境阻塞"
        elif b is None:
            verdict[k] = "无基线" if not base else "新增"
        elif b == v["status"]:
            verdict[k] = "持续失败" if v["status"] == "FAIL" else "不变"
        else:
            verdict[k] = "回退" if b == "PASS" else "改善"

    ver_path = os.path.join(ROOT, "VERSION")
    ver_str = read_text(ver_path).strip() if os.path.exists(ver_path) else "main-source"
    now = datetime.datetime.now()
    lines = ["# 回归报告 %s" % now.strftime("%Y-%m-%d %H:%M"),
             "", "- 仓库版本：VERSION=%s，git HEAD=%s" % (ver_str, git_head()),
             "- 模式：%s" % ("保存基线" if save else ("对比基线" if base else "无基线，仅记录")),
             "- 行为评测状态（人工）：%s" % eval_status(), "",
             "| 检查 | 结果 | 与基线对比 |", "|---|---|---|"]
    for k, v in cur.items():
        lines.append("| %s | %s | %s |" % (v["title"], v["status"], verdict[k]))
    lines += ["", "## 详情"]
    for k, v in cur.items():
        lines += ["", "### %s" % v["title"], "```", v["detail"], "```"]
    report = "\n".join(lines) + "\n"

    os.makedirs(RESULTS, exist_ok=True)
    out_path = os.path.join(RESULTS, now.strftime("%Y-%m-%d-%H%M%S") + ".md")
    with io.open(out_path, "w", encoding="utf-8") as f:
        f.write(report)
    if save:
        with io.open(BASELINE, "w", encoding="utf-8") as f:
            json.dump({"saved_at": now.isoformat(timespec="seconds"), "checks": cur}, f, ensure_ascii=False, indent=2)

    try:
        print(report)
    except UnicodeEncodeError:
        print(report.encode("utf-8", "replace").decode("ascii", "replace"))
    print("报告已保存：" + os.path.relpath(out_path, ROOT))
    return 1 if "回退" in verdict.values() else 0


if __name__ == "__main__":
    sys.exit(main())
