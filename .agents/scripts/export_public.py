#!/usr/bin/env python3
"""Export a public-safe snapshot of this governance repo (allowlist + scrub)."""
import argparse
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

ALLOW_FILES = [
    "AGENTS.md",
    "LICENSE",
    ".gitignore",
    ".agents/mcp_config.example.json",
    ".agents/approvals/README.md",
    ".agents/templates/PROJECT_ENV.template.md",
    ".agents/templates/task_plan_template.md",
    ".agents/templates/PROGRESS.template.md",
    ".agents/templates/DECISIONS.template.md",
    ".agents/templates/HANDOFF.template.md",
    ".agents/templates/git-mode.json",
    ".agents/scripts/check_governance.py",
    ".agents/scripts/approval_gate.py",
    ".agents/scripts/receipt_validator.py",
    ".agents/scripts/verify_governance.py",
    ".agents/scripts/export_public.py",
    ".agents/scripts/safe_delete.py",
    ".agents/hooks.json",
    ".agents/hooks/pre_tool_guard.py",
    ".agents/hooks/post_tool_use.py",
    ".agents/hooks/pre_invocation.py",
    ".agents/hooks/stop_gate.py",
    ".agents/hooks/lib/session_state.py",
    ".agents/hooks/lib/test_audit.py",
    ".agents/scripts/requirements.txt",
    ".agents/scripts/gitingest_tool.py",
    ".agents/scripts/skill_curator.py",
    ".agents/scripts/probe_confined.py",
    ".agents/skills/governance-init/SKILL.md",
    ".agents/skills/task-modes/SKILL.md",
    ".agents/skills/init/SKILL.md",
    ".agents/skills/init-agent/SKILL.md",
    ".agents/skills/init-gitvault/SKILL.md",
    "scripts/fetch_vault.py",
    ".githooks/pre-commit",
    ".githooks/commit-msg",
    "scripts/bootstrap_workspace.py",
    "scripts/build_skill_payload.py",
    "scripts/publish_diagram.py",
    "scripts/build_whitepaper.py",
    "scripts/evals/scan_evidence.py",
    "scripts/evals/report_context_budget.py",
    "scripts/evals/run_sealed.py",
    "scripts/evals/test_hooks.py",
    "docs/deploy.md",
    "docs/prereqs.md",
    "docs/network-policy-template.md",
    "docs/ui-amis-defense.md",
    "docs/whitepaper-spec.json",
    "docs/design/claude-design-system.md",
    "docs/audits/p1-eval-plan.md",
    "docs/audits/evals/README.md",
    "regression/README.md",
    "regression/run_all.py",
    "regression/baseline.json",
]
ALLOW_DIRS = [".agents/rules", "regression/cases"]
# template profile：公开模板剥离的宿主专属资产（主仓 --profile full 仍全量导出）
TEMPLATE_EXCLUDE = frozenset([
    ".agents/rules/11-notion-mirror-policy.md",
    ".agents/rules/15-dual-agent-coop.md",
    ".agents/skills/init-gitvault/SKILL.md",
    "scripts/fetch_vault.py",
    "scripts/publish_diagram.py",
    "scripts/build_whitepaper.py",
    "docs/design/claude-design-system.md",
    "docs/multi-agent-routing-notes.md",
    "regression/cases/R11-01.md",
    "regression/cases/R15-01.md",
])
# 公开版 AGENTS.md 需过滤的索引行（行内含任一标记即整行剔除）
AGENTS_TEMPLATE_DROP = (
    ".agents/rules/11-notion-mirror-policy.md",
    ".agents/rules/15-dual-agent-coop.md",
    "docs/design/claude-design-system.md",
    "docs/multi-agent-routing-notes.md",
    "scripts/publish_diagram.py",
    "scripts/build_whitepaper.py",
)
STUBS = {
    "docs/governance-map.md": "# 架构与断点\n\nSTATUS: PLACEHOLDER\nPROJECT_TYPE: 未指定（初始化后必须询问用户，不得默认）\n\n> 占位文件：本工作区的层结构、优先级与已知断点待填。\n\n## 指令链预算\n- 每链 65536，两链合计 131072（DSH 注入预算）。\n",
    "docs/environment-todo.md": "# 执行台账\n\nSTATUS: PLACEHOLDER\n\n> 占位文件：本工作区环境与治理任务的执行状态待填；首轮事实写到 PROJECT_ENV.md。\n",
    "PROJECT_ENV.md": "# PROJECT_ENV — 环境事实\n\n> 模板：安装后由 bootstrap 自动探测，或手工填写。\n\n## 自动探测\n- 仓库根：未知（待填）\n- Python：未知（待填）\n\n## 人工确认（待填）\n- 端口与本地服务：未知（待填）\n- 服务端点与代理：未知（待填）\n- 写入限制/ACL 怪癖：未知（待填）\n- 凭据边界：未知（待填）\n",
    "docs/audits/evals/status.md": "last_run: 2026-01-01\nE1: 未执行\nE2: 未执行\nE3: 未执行\nrecorded_by: template\n",
}
PATH_PAT = r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/](?![\\/])[^\s\x60'\"<>]+"
SCRUB = [
    (re.compile(PATH_PAT), "<path>/..."),
    (re.compile(r"C:[\\/]+Users[\\/]+[A-Za-z0-9_]+"), "%USERPROFILE%"),
]


def head_sha():
    res = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                         capture_output=True, text=True)
    return res.stdout.strip() or "unknown"


def copy_file(rel, out, transform=None):
    src, dst = os.path.join(ROOT, rel), os.path.join(out, rel)
    if not os.path.exists(src):
        return "MISSING " + rel
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if transform is None:
        shutil.copy2(src, dst)
        return "COPY " + rel
    with open(src, "r", encoding="utf-8") as fh:
        text = transform(fh.read())
    with open(dst, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return "WRITE " + rel


def filter_agents(text):
    """公开模板版 AGENTS.md：剔除只指向宿主专属资产的索引行，并清理未导出技能提及。"""
    kept = []
    for ln in text.splitlines():
        if any(marker in ln for marker in AGENTS_TEMPLATE_DROP):
            continue
        ln = re.sub(r"；样式任务先读\s*claude-design\s*技能", "", ln)
        kept.append(ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).rstrip("\n") + "\n"


def filter_regression_index(text):
    kept = [ln for ln in text.splitlines() if not re.search(r"\bR1[15]-01\b", ln)]
    return "\n".join(kept).rstrip("\n") + "\n"


def filter_template_vault_refs(text):
    """公开模板未包含 init-gitvault 与 fetch_vault.py，替换为外部安装说明，避免可点击死路径。"""
    text = text.replace("/init-gitvault", "外部 git-vault 安装流程")
    text = text.replace("scripts/fetch_vault.py", "外部 git-vault 安装入口")
    return text


def filter_deploy_doc(text):
    text = text.replace(
        "https://github.com/mlgbz511/agent-framework-v2.git",
        "https://github.com/mlgbz511/agent-framework-v2-template.git",
    )
    return filter_template_vault_refs(text)


def scrub_text(text):
    hits = 0
    for pattern, repl in SCRUB:
        text, n = pattern.subn(repl, text)
        hits += n
    return text, hits


def scrub_file(dst):
    try:
        with open(dst, "r", encoding="utf-8") as fh:
            text = fh.read()
    except UnicodeDecodeError:
        return 0
    text, hits = scrub_text(text)
    with open(dst, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=".tmp/public-export")
    ap.add_argument("--profile", choices=("template", "full"), default="template",
                    help="template=公开模板（剥离宿主专属资产并过滤 AGENTS.md）；full=全量快照")
    args = ap.parse_args()
    template = args.profile == "template"
    out = os.path.abspath(args.out)
    if os.path.exists(out):
        shutil.rmtree(out)
    os.makedirs(out)

    log = []
    excluded = []
    for rel in ALLOW_FILES:
        if template and rel in TEMPLATE_EXCLUDE:
            excluded.append(rel)
            continue
        transform = None
        if template and rel == "AGENTS.md":
            transform = filter_agents
        elif template and rel == "docs/deploy.md":
            transform = filter_deploy_doc
        elif template and rel == ".agents/skills/governance-init/SKILL.md":
            transform = filter_template_vault_refs
        log.append(copy_file(rel, out, transform))
    for base in ALLOW_DIRS:
        src_dir = os.path.join(ROOT, base)
        for name in sorted(os.listdir(src_dir)):
            if not name.endswith(".md"):
                continue
            rel = base + "/" + name
            if template and rel in TEMPLATE_EXCLUDE:
                excluded.append(rel)
                continue
            transform = None
            if template and rel == "regression/cases/INDEX.md":
                transform = filter_regression_index
            elif template and rel == ".agents/rules/14-git-workflow.md":
                transform = filter_template_vault_refs
            log.append(copy_file(rel, out, transform))
    for rel, text in STUBS.items():
        dst = os.path.join(out, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        log.append("STUB " + rel)

    selfcheck_src = os.path.join(ROOT, ".agents/templates/public-selfcheck.yml")
    if os.path.exists(selfcheck_src):
        dst = os.path.join(out, ".github/workflows/selfcheck.yml")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(selfcheck_src, dst)
        log.append("COPY .github/workflows/selfcheck.yml")

    readme_src = os.path.join(ROOT, ".agents/templates/public-readme.md")
    if os.path.exists(readme_src):
        shutil.copy2(readme_src, os.path.join(out, "README.md"))
        log.append("COPY README.md")

    scrubbed = 0
    for dirpath, _, names in os.walk(out):
        for name in names:
            if name.endswith((".md", ".py", ".sh", ".json", ".yml", ".yaml", ".toml", ".gitignore")) or name in ("pre-commit", "commit-msg"):
                scrubbed += scrub_file(os.path.join(dirpath, name))
    with open(os.path.join(out, "VERSION"), "w", encoding="utf-8") as fh:
        fh.write(head_sha() + "\n")
    log.append("VERSION " + head_sha())

    wp_script = os.path.join(ROOT, "scripts", "build_whitepaper.py")
    if os.path.exists(wp_script):
        subprocess.run(
            [sys.executable, "-B", wp_script, "--repo", out, "--out", os.path.join(out, "docs", "index.html")],
            check=True,
        )
        log.append("BUILD docs/index.html")

    for line in log:
        print(line)
    if excluded:
        print("-- excluded_by_profile=%d %s" % (len(excluded), sorted(excluded)))
    print("-- files=%d scrub_hits=%d profile=%s out=%s"
          % (len(log), scrubbed, args.profile, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
