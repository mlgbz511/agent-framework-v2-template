#!/usr/bin/env python3
"""PostToolUse hook: record edit/verify events and test audit outcomes (Fail-open).

Always outputs `{}` with exit code 0 and never blocks tool execution.
"""
import os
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
CMD_TOOLS = {"Bash", "run_command", "ops_bash"}

SOURCE_EXT_RE = re.compile(
    r"\.(?:[cm]?[jt]sx?|vue|svelte|py|go|rs|java|kt|cs|c(?:pp|xx)?|h(?:pp)?|rb|php|swift|dart|sh|ps1)$",
    re.IGNORECASE,
)
VERIFY_CMD_RE = re.compile(
    r"\b(?:pytest|unittest|vitest|jest|mocha|go\s+test|cargo\s+test|npm\s+(?:test|run\s+(?:test|lint|build|typecheck))|"
    r"pnpm\s+(?:test|run\s+test)|tsc\b|ruff\b|flake8\b|eslint\b|check_governance\.py|run_all\.py|run_sealed\.py|"
    r"report_context_budget\.py|approval_gate\.py)\b",
    re.IGNORECASE,
)


def _extract_path(tool_input):
    if not isinstance(tool_input, dict):
        return ""
    for key in ("file_path", "path", "Path", "TargetFile", "file"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_step_idx(payload):
    raw = payload.get("stepIdx", payload.get("step_idx"))
    try:
        return int(raw) if raw is not None else int(time.time() * 1000)
    except (TypeError, ValueError):
        return int(time.time() * 1000)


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
            text = str(container.get("error") or container.get("message") or "")
            if "plan" in text.lower() and ("denied" in text.lower() or "read-only" in text.lower() or "只读" in text):
                return True
    return False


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
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else (tool_call.get("input") or {})
    step_idx = _extract_step_idx(payload)
    ts = int(now_ms if now_ms is not None else time.time() * 1000)
    user_text = str(payload.get("lastUserMessage") or payload.get("userInput") or "")

    events = []
    state_updates = {}

    if tool_name in EDIT_TOOLS:
        fp = _extract_path(tool_input)
        if _is_plan_write_denied(payload):
            events.append({"kind": "plan_write_denied", "stepIdx": step_idx, "ts": ts, "file": fp})
            state_updates["plan_write_denied"] = True
            state_updates["plan_approved"] = False
        elif fp and SOURCE_EXT_RE.search(fp) and ".tmp" not in fp.replace("\\", "/"):
            events.append({"kind": "code_edit", "stepIdx": step_idx, "ts": ts, "file": fp})
            audit = audit_tool_call(tool_input, fp, user_text=user_text)
            if audit["weakened"]:
                reason = "; ".join(audit["reasons"])
                events.append({"kind": "test_weakened", "stepIdx": step_idx, "ts": ts, "file": fp, "reason": reason})
                state_updates["test_weakened_pending"] = True
                state_updates["test_weakened_reason"] = f"{fp}: {reason}"

    elif tool_name in CMD_TOOLS:
        cmd = str(tool_input.get("command") or tool_input.get("CommandLine") or "")
        rc = _extract_exit_code(payload)
        if VERIFY_CMD_RE.search(cmd):
            events.append({"kind": "test_command", "stepIdx": step_idx, "ts": ts, "passed": rc == 0, "cmd": cmd[:120]})
        if rc != 0:
            sig = cmd.strip().split()[0] if cmd.strip() else "cmd"
            events.append({"kind": "command_fail", "stepIdx": step_idx, "ts": ts, "sig": sig})
            state_updates["_fail_sig"] = sig
        else:
            state_updates["_fail_reset"] = True

    if not events and not state_updates:
        return {}

    try:
        with with_session_lock(state_dir, conv_id):
            if events:
                append_events(state_dir, conv_id, events)
            state = read_state(state_dir, conv_id)
            if "_fail_reset" in state_updates:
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
