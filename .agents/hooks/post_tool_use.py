#!/usr/bin/env python3
"""PostToolUse hook: record edit/verify events and test audit outcomes (Fail-open).

Always outputs `{}` with exit code 0 and never blocks tool execution.
"""
import os
import posixpath
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib.session_state import (  # noqa: E402
    append_events,
    is_subagent_payload,
    parse_hook_payload,
    read_state,
    resolve_conv_id,
    resolve_state_dir,
    with_session_lock,
    write_state,
)
from lib.test_audit import audit_tool_call  # noqa: E402

EDIT_TOOLS = {
    "Write", "writeFile", "write_file", "write_to_file",
    "Edit", "editFile", "edit_file", "replace_file_content", "multi_replace_file_content",
}
CMD_TOOLS = {"Bash", "PowerShell", "pwsh", "run_command", "ops_bash"}

_EDIT_NORM = {"write", "writefile", "writetofile", "edit", "editfile", "replacefilecontent", "multireplacefilecontent"}
_CMD_NORM = {"bash", "powershell", "pwsh", "runcommand", "opsbash"}

SOURCE_EXT_RE = re.compile(
    r"\.(?:[cm]?[jt]sx?|vue|svelte|py|go|rs|java|kt|cs|c(?:pp|xx)?|h(?:pp)?|rb|php|swift|dart|sh|ps1|json|ya?ml|toml)$",
    re.IGNORECASE,
)
SHELL_WRITE_FILE_RE = re.compile(
    r"(?:\b(?:set-content|out-file|add-content)\b[^\n]*?(?:-path\s+)?|>{1,2}\s*)['\"]?([^\s'\";|&]+)",
    re.IGNORECASE,
)
VERIFY_CMD_RE = re.compile(
    r"\b(?:pytest|unittest|vitest|jest|mocha|go\s+test|cargo\s+test|npm\s+(?:test|run\s+(?:test|lint|build|typecheck))|"
    r"pnpm\s+(?:test|run\s+test)|tsc\b|ruff\b|flake8\b|eslint\b|check_governance\.py|run_all\.py|run_sealed\.py|"
    r"report_context_budget\.py|approval_gate\.py|test_hooks\.py)\b",
    re.IGNORECASE,
)
GOV_TOUCH_RE = re.compile(
    r"(?:^|/)(?:AGENTS\.md|\.agents/|\.githooks/|docs/|scripts/|regression/)",
    re.IGNORECASE,
)


def _norm_tool(name):
    return re.sub(r"[-_]", "", str(name or "")).lower()


def _norm_rel_path(fp):
    p = posixpath.normpath(str(fp or "").replace("\\", "/").strip())
    while p.startswith("./"):
        p = p[2:]
    return p


def _is_tmp_segment(fp):
    parts = _norm_rel_path(fp).split("/")
    return ".tmp" in parts


def _extract_path(tool_input):
    if not isinstance(tool_input, dict):
        return ""
    for key in ("AbsolutePath", "file_path", "path", "Path", "TargetFile", "file"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_step_idx(payload):
    raw = payload.get("stepIdx", payload.get("step_idx"))
    if raw is None:
        return None
    try:
        val = int(raw)
        return val if val >= 0 else None
    except (TypeError, ValueError):
        return None


def _extract_exit_code(payload):
    for container in (payload, payload.get("toolResponse"), payload.get("tool_response"), payload.get("result")):
        if not isinstance(container, dict):
            continue
        for key in ("exitCode", "exit_code", "returncode", "code"):
            if key in container and container[key] is not None:
                try:
                    return int(container[key])
                except (TypeError, ValueError):
                    pass
        if container.get("error") or container.get("isError") is True:
            return 1
    return 0


def _is_plan_write_denied(payload):
    for container in (payload, payload.get("toolResponse"), payload.get("tool_response"), payload.get("result")):
        if isinstance(container, dict):
            text = str(container.get("error") or container.get("message") or "").lower()
            if "editing tools are refused" in text:
                return True
            if "plan" in text and ("denied" in text or "read-only" in text or "refused" in text or "只读" in text):
                return True
    return False


def _command_sig(cmd):
    tokens = str(cmd or "").strip().split()
    if len(tokens) >= 2 and tokens[0].lower() in ("python", "python3", "npm", "pnpm", "git"):
        return " ".join(tokens[:2])
    return tokens[0] if tokens else "cmd"


def run_post_tool_use(raw_input, env=None, now_ms=None):
    payload = parse_hook_payload(raw_input)
    if not payload or is_subagent_payload(payload, env):
        return {}

    state_dir = resolve_state_dir(env)
    conv_id = resolve_conv_id(payload, env)
    if not conv_id:
        return {}

    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(payload.get("tool_name") or tool_call.get("name") or "").strip()
    tool_norm = _norm_tool(tool_name)
    if isinstance(payload.get("tool_input"), dict):
        tool_input = payload["tool_input"]
    elif isinstance(tool_call.get("args"), dict):
        tool_input = tool_call["args"]
    elif isinstance(tool_call.get("input"), dict):
        tool_input = tool_call["input"]
    else:
        tool_input = {}
    step_idx = _extract_step_idx(payload)
    ts = int(now_ms if now_ms is not None else time.time() * 1000)
    user_text = str(
        payload.get("lastUserInput")
        or payload.get("lastUserMessage")
        or payload.get("userInput")
        or ""
    )

    events = []
    state_updates = {}
    audit_target = None

    if tool_name in EDIT_TOOLS or tool_norm in _EDIT_NORM:
        fp = _extract_path(tool_input)
        if _is_plan_write_denied(payload):
            events.append({"kind": "plan_write_denied", "stepIdx": step_idx, "ts": ts, "file": fp})
            state_updates["plan_write_denied"] = True
            state_updates["plan_approved"] = False
        elif fp and not _is_tmp_segment(fp):
            norm_fp = _norm_rel_path(fp)
            if GOV_TOUCH_RE.search(norm_fp):
                state_updates["touched_files"] = True
            if SOURCE_EXT_RE.search(fp):
                events.append({"kind": "code_edit", "stepIdx": step_idx, "ts": ts, "file": fp})
                audit_target = fp
                state_updates["touched_files"] = True

    elif tool_name in CMD_TOOLS or tool_norm in _CMD_NORM:
        cmd = str(tool_input.get("command") or tool_input.get("CommandLine") or "")
        rc = _extract_exit_code(payload)
        if VERIFY_CMD_RE.search(cmd):
            events.append({"kind": "test_command", "stepIdx": step_idx, "ts": ts, "passed": rc == 0, "cmd": cmd[:120]})
        if rc == 0:
            wm = SHELL_WRITE_FILE_RE.search(cmd)
            if wm:
                wfp = wm.group(1)
                if not _is_tmp_segment(wfp):
                    norm_wfp = _norm_rel_path(wfp)
                    if GOV_TOUCH_RE.search(norm_wfp):
                        state_updates["touched_files"] = True
                    if SOURCE_EXT_RE.search(wfp):
                        events.append({"kind": "code_edit", "stepIdx": step_idx, "ts": ts, "file": wfp})
                        state_updates["touched_files"] = True
        if rc != 0:
            sig = _command_sig(cmd)
            events.append({"kind": "command_fail", "stepIdx": step_idx, "ts": ts, "sig": sig})
            state_updates["_fail_sig"] = sig
        else:
            state_updates["_pass_sig"] = _command_sig(cmd)
            state_updates["_pass_is_verify"] = bool(VERIFY_CMD_RE.search(cmd))

    if not events and not state_updates:
        return {}

    try:
        with with_session_lock(state_dir, conv_id) as acquired:
            if not acquired:
                return {}
            state = read_state(state_dir, conv_id)
            if audit_target:
                norm_fp = posixpath.normpath(audit_target.replace("\\", "/").strip())
                baselines = state.get("test_baselines") if isinstance(state.get("test_baselines"), dict) else {}
                prev_cnt = baselines.pop(norm_fp, None)
                state["test_baselines"] = baselines
                audit = audit_tool_call(tool_input, audit_target, user_text=user_text, prev_assert_count=prev_cnt)
                if audit["weakened"]:
                    reason = "; ".join(audit["reasons"])
                    events.append({"kind": "test_weakened", "stepIdx": step_idx, "ts": ts, "file": audit_target, "reason": reason})
                    state_updates["test_weakened_pending"] = True
                    state_updates["test_weakened_reason"] = f"{audit_target}: {reason}"

            seq = int(state.get("event_seq") or 0)
            for ev in events:
                seq += 1
                ev["seq"] = seq
                if ev.get("kind") == "code_edit":
                    state["last_code_edit_seq"] = seq
                    if ev.get("stepIdx") is not None:
                        state["last_code_edit_step"] = max(int(state.get("last_code_edit_step", -1)), ev["stepIdx"])
                elif ev.get("kind") == "test_command" and ev.get("passed"):
                    state["last_pass_test_seq"] = seq
                    if ev.get("stepIdx") is not None:
                        state["last_pass_test_step"] = max(int(state.get("last_pass_test_step", -1)), ev["stepIdx"])
            state["event_seq"] = seq

            if events:
                append_events(state_dir, conv_id, events)
            if state_updates.get("_pass_is_verify") or (
                "_pass_sig" in state_updates and state.get("last_fail_sig") == state_updates["_pass_sig"]
            ):
                state["fail_streak"] = 0
                state["last_fail_sig"] = ""
            elif "_fail_sig" in state_updates:
                sig = state_updates["_fail_sig"]
                if state.get("last_fail_sig") == sig:
                    state["fail_streak"] = int(state.get("fail_streak") or 0) + 1
                else:
                    state["last_fail_sig"] = sig
                    state["fail_streak"] = 1
            for k, v in state_updates.items():
                if not k.startswith("_"):
                    state[k] = v
            write_state(state_dir, conv_id, state)
    except Exception:
        pass
    return {}


def main():
    try:
        raw = sys.stdin.read()
        run_post_tool_use(raw)
    except Exception:
        pass
    sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
