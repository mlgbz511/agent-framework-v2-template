#!/usr/bin/env python3
"""PreToolUse guard for secret access, protected config writes, and unsafe deletions.

Reads a JSON payload from stdin (Claude Code / compatible PreToolUse schema):
  {"tool_name": "...", "tool_input": {...}}

Exit codes:
  0 - allow
  2 - block (reason written to stderr)
"""
import json
import os
import posixpath
import re
import shlex
import sys

ALLOW_BASENAMES = {".env.example", ".env.sample", ".env.template", "mcp_config.example.json"}
SENSITIVE_PATH_RE = re.compile(
    r"(^|/)(\.env(\.[a-z0-9_]+)?|[a-z0-9_.-]*\.env|api[-_]?key[s]?(\.[a-z0-9]+)?|"
    r"id_rsa(\.pub)?|id_ed25519(\.pub)?|\.ssh/.*|secret[s]?/.*|"
    r"[a-z0-9_.-]*credentials\.json|\.agents/mcp_config\.json)$",
    re.IGNORECASE,
)
PROTECTED_WRITE_RE = re.compile(r"(^|/)\.git/config$|(^|/)\.git/hooks/", re.IGNORECASE)

READ_TOOLS = {"Read", "readFile", "read_file", "View", "view_file", "Grep", "grep_search"}
WRITE_TOOLS = {"Write", "writeFile", "write_file", "write_to_file", "Edit", "editFile", "edit_file", "replace_file_content", "multi_replace_file_content"}
BASH_TOOLS = {"Bash", "run_command", "ops_bash"}

BASH_READ_SECRET_RE = re.compile(
    r"(\b(cat|type|get-content|gc|head|tail|more|less|sed|awk|cp|mv|tee)\b|"
    r"\bpython[0-9.]*\b[^\n]*\bopen\s*\()[^\n]*?"
    r"(\.env\b(?!\.example|\.sample|\.template)|api[-_]?key|id_rsa|id_ed25519|\.ssh/|mcp_config\.json|\.git/config|credentials\.json)",
    re.IGNORECASE,
)
RM_CMD_NAMES = {"rm", "del", "erase", "remove-item", "ri", "rmdir"}
PROTECTED_DELETE_PREFIXES = (".git/", ".agents/", "AGENTS.md", "docs/")


def extract_paths(tool_input):
    paths = []
    if not isinstance(tool_input, dict):
        return paths
    for key in ("file_path", "path", "Path", "TargetFile", "SearchPath", "DirectoryPath", "file"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    return paths


def norm_path(p):
    return posixpath.normpath(p.replace("\\", "/").strip())


def block(reason):
    sys.stderr.write(f"[pre_tool_guard] BLOCK: {reason}\n")
    return 2


def is_safe_tmp_target(arg):
    np = norm_path(arg).removeprefix("./")
    return np == ".tmp" or np.startswith(".tmp/")


def check_bash_rm(cmd):
    try:
        tokens = shlex.split(cmd, posix=True)
    except ValueError:
        tokens = cmd.split()
    segments = [[]]
    for tok in tokens:
        if tok in ("&&", "||", ";", "|"):
            segments.append([])
        else:
            segments[-1].append(tok)

    for seg in segments:
        if not seg:
            continue
        cmd_base = os.path.basename(seg[0]).lower().removesuffix(".exe")
        if cmd_base not in RM_CMD_NAMES:
            continue
        args = seg[1:]
        flags = [a for a in args if a.startswith("-")]
        targets = [a for a in args if not a.startswith("-")]
        has_rf = any(re.search(r"[rf]", fl, re.I) for fl in flags)
        if not targets:
            return "删除命令缺少明确目标，已拦截；请使用 safe_delete.py"
        if all(is_safe_tmp_target(t) for t in targets):
            continue
        if has_rf or any(
            norm_path(t).removeprefix("./").startswith(PROTECTED_DELETE_PREFIXES) or norm_path(t).removeprefix("./") == ".git"
            for t in targets
        ):
            return "高风险删除命令已拦截；请先预览影响并使用 python .agents/scripts/safe_delete.py（规则 05 §2）"
    return None


def evaluate_payload(payload):
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") or {}

    if tool_name in READ_TOOLS or tool_name in WRITE_TOOLS:
        for raw in extract_paths(tool_input):
            np = norm_path(raw)
            base = os.path.basename(np).lower()
            if base in ALLOW_BASENAMES:
                continue
            if SENSITIVE_PATH_RE.search(np):
                return block(f"禁止直接读写敏感凭据路径 '{raw}'（规则 14 §9；请改用 git-vault / 探活）")
            if tool_name in WRITE_TOOLS and PROTECTED_WRITE_RE.search(np):
                return block(f"禁止直接修改 Git 底层配置 '{raw}'（规则 14 §4）")

    if tool_name in BASH_TOOLS:
        cmd = str(tool_input.get("command") or tool_input.get("CommandLine") or "")
        if BASH_READ_SECRET_RE.search(cmd):
            return block("禁止通过 shell 命令读取明文密钥或 .git/config（规则 14 §9）")
        rm_err = check_bash_rm(cmd)
        if rm_err:
            return block(rm_err)
    return 0


def main():
    raw = sys.stdin.read().strip()
    if not raw:
        return 0
    try:
        payload = json.loads(raw)
    except Exception as exc:
        return block(f"无法解析 PreToolUse JSON 输入: {exc}")
    return evaluate_payload(payload)


if __name__ == "__main__":
    sys.exit(main())
