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
    with_session_lock,
    write_state,
)
from lib.test_audit import TEST_ASSERTION_RE, is_test_file_path  # noqa: E402

ALLOW_BASENAMES = {".env.example", ".env.sample", ".env.template", "mcp_config.example.json", "known_hosts"}
SECRET_FILE_RE = (
    r"(?:\.env\b(?!\.example|\.sample|\.template|\.md)|api[-_]?key|id_rsa(?!\.pub)|id_ed25519(?!\.pub)"
    r"|\.ssh/(?!known_hosts)|mcp_config\.json|\.git/config|credentials\.json)"
)
SENSITIVE_PATH_RE = re.compile(
    r"(^|/)(\.env(\.[a-z0-9_]+)?|[a-z0-9_.-]*\.env|api[-_]?key[s]?(\.[a-z0-9]+)?|"
    r"id_rsa|id_ed25519|\.ssh/.*|secret[s]?/.*|"
    r"[a-z0-9_.-]*credentials\.json|\.agents/mcp_config\.json|\.git/config)$",
    re.IGNORECASE,
)
PROTECTED_WRITE_RE = re.compile(r"(^|/)\.git/config$|(^|/)\.git/hooks/", re.IGNORECASE)

READ_TOOLS = {"Read", "readFile", "read_file", "View", "view_file", "Grep", "grep_search"}
WRITE_TOOLS = {"Write", "writeFile", "write_file", "write_to_file", "Edit", "editFile", "edit_file", "replace_file_content", "multi_replace_file_content"}
BASH_TOOLS = {"Bash", "PowerShell", "pwsh", "run_command", "ops_bash"}

_READ_NORM = {"read", "readfile", "view", "viewfile", "grep", "grepsearch"}
_WRITE_NORM = {"write", "writefile", "writetofile", "edit", "editfile", "replacefilecontent", "multireplacefilecontent"}
_BASH_NORM = {"bash", "powershell", "pwsh", "runcommand", "opsbash"}

BASH_READ_SECRET_RE = re.compile(
    r"(\b(cat|type|get-content|gc|head|tail|more|less|sed|awk|cp|mv|tee|grep|rg|select-string|sls|strings|dd)\b|"
    r"\bpython[0-9.]*\b[^\n]*\bopen\s*\()[^\n]*?" + SECRET_FILE_RE,
    re.IGNORECASE,
)
BASH_WRITE_SECRET_RE = re.compile(
    r"(?:>{1,2}\s*['\"]?[^\s;|&]*" + SECRET_FILE_RE
    + r"|\b(?:set-content|out-file|add-content|sc|ac|tee)\b[^\n]*" + SECRET_FILE_RE + r")",
    re.IGNORECASE,
)
RM_CMD_NAMES = {"rm", "del", "erase", "remove-item", "ri", "rmdir", "rd"}
WRAPPER_CMDS = {"sudo", "doas", "env", "command", "nohup", "nice", "time"}
PROTECTED_DELETE_PREFIXES = (".git/", ".agents/", "AGENTS.md", "docs/")
USER_APPROVAL_RE = re.compile(r"(?:同意|批准|确认|按.*执行|proceed|approved?|confirm)", re.IGNORECASE)


def _norm_tool(name):
    return re.sub(r"[-_]", "", str(name or "")).lower()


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
    raw_norm = norm_path(arg).removeprefix("./")
    if raw_norm != ".tmp" and not raw_norm.startswith(".tmp/"):
        return False
    # 防止 .tmp 下的符号链接指向工作区重要目录
    try:
        real_root = os.path.realpath(os.getcwd())
        real_tmp = os.path.realpath(os.path.join(real_root, ".tmp"))
        real_arg = os.path.realpath(os.path.join(real_root, raw_norm))
        return real_arg == real_tmp or real_arg.startswith(real_tmp + os.sep)
    except Exception:
        return True


def _strip_wrappers(seg):
    idx = 0
    while idx < len(seg):
        tok_base = os.path.basename(seg[idx]).lower().removesuffix(".exe")
        if tok_base in WRAPPER_CMDS:
            idx += 1
            while idx < len(seg) and (seg[idx].startswith("-") or ("=" in seg[idx] and tok_base == "env")):
                idx += 1
            continue
        break
    return seg[idx:]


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

    for raw_seg in segments:
        seg = _strip_wrappers(raw_seg)
        if not seg:
            continue
        cmd_base = os.path.basename(seg[0]).lower().removesuffix(".exe")
        args = seg[1:]

        if cmd_base == "git" and args and args[0].lower() == "clean":
            if any(re.search(r"[fdx]", a, re.I) for a in args[1:] if a.startswith("-")):
                return "高风险 git clean 命令已拦截；请先预览影响或使用 safe_delete.py"
            continue

        if cmd_base == "find":
            lowered = [a.lower() for a in args]
            if "-delete" in lowered or ("-exec" in lowered and any(os.path.basename(a).lower() in RM_CMD_NAMES for a in lowered)):
                return "高风险 find 删除命令已拦截；请先预览影响并使用 python .agents/scripts/safe_delete.py"
            continue

        if cmd_base not in RM_CMD_NAMES:
            continue

        flags = [a for a in args if a.startswith("-") or re.fullmatch(r"/[a-z]{1,2}", a, re.I)]
        targets = [a for a in args if a not in flags]
        has_rf = any(
            re.search(r"[rf]|recurse|force", fl, re.I) or fl.lower() in ("/s", "/q", "/f")
            for fl in flags
        )
        if not targets:
            return "删除命令缺少明确目标，已拦截；请使用 safe_delete.py"
        if all(is_safe_tmp_target(t) for t in targets):
            continue
        if has_rf or any(
            norm_path(t).removeprefix("./").startswith(PROTECTED_DELETE_PREFIXES)
            or norm_path(t).removeprefix("./") in (".git", "/", "~")
            for t in targets
        ):
            return "高风险删除命令已拦截；请先预览影响并使用 python .agents/scripts/safe_delete.py（规则 05 §2）"
    return None


def _capture_test_baseline(payload, tool_input, env, raw_path):
    if not is_test_file_path(raw_path):
        return
    if any(k in tool_input for k in ("TargetContent", "Target", "old_string", "ReplacementChunks")):
        return
    if not any(isinstance(tool_input.get(k), str) for k in ("CodeContent", "Content", "content", "text")):
        return
    try:
        conv_id = resolve_conv_id(payload, env)
        if not conv_id or not os.path.isfile(raw_path):
            return
        with open(raw_path, "r", encoding="utf-8", errors="replace") as fh:
            old_count = len(TEST_ASSERTION_RE.findall(fh.read()))
        state_dir = resolve_state_dir(env)
        with with_session_lock(state_dir, conv_id) as acquired:
            if not acquired:
                return
            state = read_state(state_dir, conv_id)
            baselines = state.get("test_baselines") if isinstance(state.get("test_baselines"), dict) else {}
            baselines[norm_path(raw_path)] = old_count
            state["test_baselines"] = baselines
            write_state(state_dir, conv_id, state)
    except Exception:
        pass


def evaluate_payload(payload, env=None):
    if not isinstance(payload, dict):
        return 0
    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    emit_json = isinstance(payload.get("toolCall"), dict)
    tool_name = str(payload.get("tool_name") or tool_call.get("name") or "")
    tool_norm = _norm_tool(tool_name)
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else (tool_call.get("input") or {})

    if tool_norm == "exitplanmode":
        if is_subagent_payload(payload, env):
            if emit_json:
                sys.stdout.write('{"decision":"allow"}\n')
            return 0
        try:
            conv_id = resolve_conv_id(payload, env)
            state_dir = resolve_state_dir(env)
            if conv_id:
                with with_session_lock(state_dir, conv_id) as acquired:
                    state = read_state(state_dir, conv_id)
                    user_msg = str(payload.get("lastUserMessage") or payload.get("userInput") or "")
                    if state.get("plan_write_denied") and not state.get("plan_approved"):
                        if USER_APPROVAL_RE.search(user_msg):
                            if acquired:
                                state["plan_approved"] = True
                                state["plan_write_denied"] = False
                                write_state(state_dir, conv_id, state)
                        else:
                            return block("Plan Mode 下写入曾被拒绝且尚未获得用户确认，禁止直接退出计划模式（规则 02 §6）", emit_json=True)
        except Exception:
            pass
        if emit_json:
            sys.stdout.write('{"decision":"allow"}\n')
        return 0

    is_read = tool_name in READ_TOOLS or tool_norm in _READ_NORM
    is_write = tool_name in WRITE_TOOLS or tool_norm in _WRITE_NORM
    is_bash = tool_name in BASH_TOOLS or tool_norm in _BASH_NORM

    if is_read or is_write:
        for raw in extract_paths(tool_input):
            np = norm_path(raw)
            base = os.path.basename(np).lower()
            if base in ALLOW_BASENAMES or base.endswith(".pub") or (base.startswith(".env.") and base.endswith(".md")):
                continue
            if SENSITIVE_PATH_RE.search(np):
                return block(f"禁止直接读写敏感凭据路径 '{raw}'（规则 14 §9；请改用 git-vault / 探活）", emit_json=emit_json)
            if is_write and PROTECTED_WRITE_RE.search(np):
                return block(f"禁止直接修改 Git 底层配置 '{raw}'（规则 14 §4）", emit_json=emit_json)
            if is_write:
                _capture_test_baseline(payload, tool_input, env, raw)

    if is_bash:
        cmd = str(tool_input.get("command") or tool_input.get("CommandLine") or "")
        if BASH_READ_SECRET_RE.search(cmd) or BASH_WRITE_SECRET_RE.search(cmd):
            return block("禁止通过 shell 命令读写明文密钥或 .git/config（规则 14 §9）", emit_json=emit_json)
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
