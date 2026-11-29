#!/usr/bin/env python3
"""PreToolUse guard: secret paths, protected git config, unsafe rm, and exit_plan_mode.

Exit codes:
  0 - allow (and prints {"decision":"allow"} when invoked with Antigravity toolCall schema)
  2 - block (reason written to stderr; prints {"decision":"deny","reason":...} for toolCall schema)
"""
import json
import os
import posixpath
import re
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib.session_state import (  # noqa: E402
    is_subagent_payload,
    read_state,
    resolve_conv_id,
    resolve_state_dir,
)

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
USER_APPROVAL_RE = re.compile(r"(?:同意|批准|确认|按.*执行|proceed|approved?|confirm)", re.IGNORECASE)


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


def block(reason, emit_json=False):
    sys.stderr.write(f"[pre_tool_guard] BLOCK: {reason}\n")
    if emit_json:
        sys.stdout.write(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False) + "\n")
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


def evaluate_payload(payload, env=None):
    if not isinstance(payload, dict):
        return 0
    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    emit_json = isinstance(payload.get("toolCall"), dict)
    tool_name = str(payload.get("tool_name") or tool_call.get("name") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else (tool_call.get("input") or {})

    if tool_name == "exit_plan_mode":
        if is_subagent_payload(payload, env):
            if emit_json:
                sys.stdout.write('{"decision":"allow"}\n')
            return 0
        try:
            conv_id = resolve_conv_id(payload, env)
            state = read_state(resolve_state_dir(env), conv_id) if conv_id else {}
            user_msg = str(payload.get("lastUserMessage") or payload.get("userInput") or "")
            if state.get("plan_write_denied") and not state.get("plan_approved") and not USER_APPROVAL_RE.search(user_msg):
                return block("Plan Mode 下写入曾被拒绝且尚未获得用户确认，禁止直接退出计划模式（规则 02 §6）", emit_json=True)
        except Exception:
            pass
        if emit_json:
            sys.stdout.write('{"decision":"allow"}\n')
        return 0

    if tool_name in READ_TOOLS or tool_name in WRITE_TOOLS:
        for raw in extract_paths(tool_input):
            np = norm_path(raw)
            base = os.path.basename(np).lower()
            if base in ALLOW_BASENAMES:
                continue
            if SENSITIVE_PATH_RE.search(np):
                return block(f"禁止直接读写敏感凭据路径 '{raw}'（规则 14 §9；请改用 git-vault / 探活）", emit_json=emit_json)
            if tool_name in WRITE_TOOLS and PROTECTED_WRITE_RE.search(np):
                return block(f"禁止直接修改 Git 底层配置 '{raw}'（规则 14 §4）", emit_json=emit_json)

    if tool_name in BASH_TOOLS:
        cmd = str(tool_input.get("command") or tool_input.get("CommandLine") or "")
        if BASH_READ_SECRET_RE.search(cmd):
            return block("禁止通过 shell 命令读取明文密钥或 .git/config（规则 14 §9）", emit_json=emit_json)
        rm_err = check_bash_rm(cmd)
        if rm_err:
            return block(rm_err, emit_json=emit_json)

    if emit_json:
        sys.stdout.write('{"decision":"allow"}\n')
    return 0


def main():
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return 0
        try:
            payload = json.loads(raw)
        except Exception as exc:
            # Fail-open on malformed JSON to avoid locking the workspace
            sys.stderr.write(f"[pre_tool_guard] WARN: 无法解析 JSON 输入，按 fail-open 放行: {exc}\n")
            return 0
        return evaluate_payload(payload)
    except Exception:
        return 0


if __name__ == "__main__":
    sys.exit(main())
