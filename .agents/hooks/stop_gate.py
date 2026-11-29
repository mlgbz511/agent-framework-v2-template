#!/usr/bin/env python3
"""Stop hook gate: governance check + causal delivery verification with safety brakes.

CLI mode (empty stdin): checks check_governance.py for [BLOCK], returns 0 or 2.
Hook JSON mode: runs safety brakes, causal edit-vs-verify order, and governance check;
returns {"decision": "allow"} or {"decision": "continue", "reason": ...} (Fail-open on errors).
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib.session_state import (  # noqa: E402
    is_subagent_payload,
    parse_hook_payload,
    read_events,
    read_state,
    resolve_conv_id,
    resolve_state_dir,
    with_session_lock,
    write_state,
)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CHECKER = os.path.join(ROOT, ".agents", "scripts", "check_governance.py")
STOP_ALLOW_REASONS = {
    "USER_CANCELED",
    "ERROR",
    "MAX_FORCED_INVOCATIONS",
    "MAX_INVOCATIONS",
    "MAX_TOKEN_BUDGET_EXCEEDED",
}


def _run_checker():
    if not os.path.exists(CHECKER):
        sys.stderr.write("[stop_gate] WARN: .agents/scripts/check_governance.py 缺失，跳过门禁\n")
        return 0, ""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    res = subprocess.run(
        [sys.executable, "-B", CHECKER],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    out = (res.stdout + "\n" + res.stderr).strip()
    return res.returncode, out


def evaluate_stop(payload, env=None):
    if not isinstance(payload, dict) or is_subagent_payload(payload, env):
        return {"decision": "allow"}

    # Safety brakes: never trap cancelled/errored/budget/busy/goal turns
    stop_reason = str(payload.get("stopReason") or payload.get("stop_reason") or "").strip().upper()
    if stop_reason in STOP_ALLOW_REASONS:
        return {"decision": "allow"}
    if payload.get("fullyIdle") is False or payload.get("fully_idle") is False:
        return {"decision": "allow"}
    user_text = str(payload.get("lastUserMessage") or payload.get("userInput") or "")
    if user_text.lstrip().startswith("/goal"):
        return {"decision": "allow"}

    rc, out = _run_checker()
    if rc != 0 or "[BLOCK]" in out:
        return {"decision": "continue", "reason": f"治理静态检查存在 BLOCK 项：\n{out[:800]}"}

    conv_id = resolve_conv_id(payload, env)
    if not conv_id:
        return {"decision": "allow"}

    state_dir = resolve_state_dir(env)
    try:
        with with_session_lock(state_dir, conv_id):
            state = read_state(state_dir, conv_id)
            events = read_events(state_dir, conv_id)
            # Brake: no-progress stall guard if last continuation produced zero new edit/test events
            if state.get("last_stop_outcome") == "continue" and len(events) <= int(state.get("last_stop_event_count") or 0):
                state["last_stop_outcome"] = "allow_stall_brake"
                write_state(state_dir, conv_id, state)
                return {"decision": "allow"}

            last_edit_step = max((e.get("stepIdx", -1) for e in events if e.get("kind") == "code_edit"), default=-1)
            last_pass_step = max(
                (e.get("stepIdx", -1) for e in events if e.get("kind") == "test_command" and e.get("passed")),
                default=-1,
            )
            if last_edit_step >= 0 and last_edit_step > last_pass_step:
                state["last_stop_outcome"] = "continue"
                state["last_stop_event_count"] = len(events)
                write_state(state_dir, conv_id, state)
                return {
                    "decision": "continue",
                    "reason": "检测到源码修改后尚未运行并通过校验命令，请补跑测试并核验结果再结束（规则 02 §3）。",
                }
            state["last_stop_outcome"] = "allow"
            state["last_stop_event_count"] = len(events)
            write_state(state_dir, conv_id, state)
    except Exception:
        return {"decision": "allow"}

    return {"decision": "allow"}


def main():
    try:
        raw = sys.stdin.read().strip() if not sys.stdin.isatty() else ""
    except Exception:
        raw = ""

    if not raw:
        rc, out = _run_checker()
        if rc != 0 or "[BLOCK]" in out:
            sys.stderr.write(f"[stop_gate] 治理自检存在 BLOCK 项，禁止结束任务：\n{out}\n")
            return 2
        return 0

    payload = parse_hook_payload(raw)
    if not payload:
        sys.stdout.write('{"decision":"allow"}\n')
        return 0
    try:
        verdict = evaluate_stop(payload)
        sys.stdout.write(json.dumps(verdict, ensure_ascii=False) + "\n")
    except Exception:
        sys.stdout.write('{"decision":"allow"}\n')
    return 0


if __name__ == "__main__":
    sys.exit(main())
