#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上下文预算报告：统计常驻注入面的规模与占比。

统计口径：
  - AGENTS.md 全文（每个会话必然注入）；
  - .agents/rules/*.md 全文（按需读取，不计入常驻，仅作参考列）；
  - .agents/skills/*/SKILL.md 的 frontmatter `name` + `description`（技能目录常驻元数据）。

估算：汉字按 0.75 token/字，其余字符按 0.3 token/字；窗口按 200,000 token。

用法：
  python scripts/evals/report_context_budget.py           # 输出报告，退出码 0
  python scripts/evals/report_context_budget.py --check   # 超阈值退出码 1
"""
import argparse
import io
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
WINDOW = 200_000
AGENTS_MAX = 4_000
RESIDENT_MAX = 5_500
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def read(rel):
    with io.open(os.path.join(ROOT, rel), "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def measure(text):
    chars = len(text)
    cjk = len(CJK.findall(text))
    tokens = cjk * 0.75 + (chars - cjk) * 0.3
    return {
        "bytes": len(text.encode("utf-8")),
        "chars": chars,
        "tokens": tokens,
    }


def skill_meta(rel):
    text = read(rel).lstrip("\ufeff\n \t")
    if not text.startswith("---"):
        return ""
    head = text.split("---", 2)[1] if text.count("---") >= 2 else ""
    out = []
    for key in ("name", "description"):
        m = re.search(r"^%<path>/..." % key, head, re.M)
        if m:
            out.append(m.group(1).strip())
    return "\n".join(out)


def fmt(m):
    return "| %d | %d | %.0f | %.2f%% |" % (
        m["bytes"], m["chars"], m["tokens"], m["tokens"] / WINDOW * 100)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="超阈值返回退出码 1")
    args = ap.parse_args()

    agents = measure(read("AGENTS.md"))

    rules_dir = os.path.join(ROOT, ".agents", "rules")
    rule_files = sorted(f for f in os.listdir(rules_dir) if f.endswith(".md"))
    rules = measure("".join(read(".agents/rules/" + f) for f in rule_files))

    skills_dir = os.path.join(ROOT, ".agents", "skills")
    skill_dirs = sorted(d for d in os.listdir(skills_dir)
                        if os.path.exists(os.path.join(skills_dir, d, "SKILL.md")))
    skills = measure("\n".join(skill_meta(".agents/skills/%s/SKILL.md" % d) for d in skill_dirs))

    resident = agents["tokens"] + skills["tokens"]
    lines = [
        "# 上下文预算报告", "",
        "- 口径：AGENTS.md 全文 + 技能 `name`/`description` 元数据为常驻；rules 为按需加载，单列参考。",
        "- 估算：汉字 0.75 token/字，其余 0.3 token/字；窗口 200,000 token。", "",
        "| 项 | 字节 | 字符 | 估算 token | 占 200K |",
        "|---|---|---|---|---|",
        "| AGENTS.md | " + fmt(agents).lstrip("| "),
        "| rules（%d 个，按需加载） | " % len(rule_files) + fmt(rules).lstrip("| "),
        "| skills 元数据（%d 个） | " % len(skill_dirs) + fmt(skills).lstrip("| "),
        "| **常驻合计** | %d | %d | **%.0f** | **%.2f%%** |" % (
            agents["bytes"] + skills["bytes"],
            agents["chars"] + skills["chars"],
            resident, resident / WINDOW * 100), "",
        "阈值：AGENTS.md ≤ %d token，常驻合计 ≤ %d token。" % (AGENTS_MAX, RESIDENT_MAX), "",
    ]
    print("\n".join(lines))

    bad = []
    if agents["tokens"] > AGENTS_MAX:
        bad.append("AGENTS.md %.0f > %d" % (agents["tokens"], AGENTS_MAX))
    if resident > RESIDENT_MAX:
        bad.append("常驻合计 %.0f > %d" % (resident, RESIDENT_MAX))
    if bad:
        print("FAILED: " + "；".join(bad))
        return 1 if args.check else 0
    print("OK: 上下文预算在阈值内（AGENTS %.0f / 常驻 %.0f）" % (agents["tokens"], resident))
    return 0


if __name__ == "__main__":
    sys.exit(main())
