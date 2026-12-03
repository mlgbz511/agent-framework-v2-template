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
    "MAX_STEPS",
    "MAX_FORCED_INVOCATIONS",
    "MAX_INVOCATIONS",
    "MAX_TOKEN_BUDGET_EXCEEDED",
    "TERMINAL_STEP_TYPE",
    "TERMINAL_CUSTOM_HOOK",
    "INJECTED_RESPONSE",
}


def _run_checker(timeout_sec=8):
    if not os.path.exists(CHECKER):
        sys.stderr.write("[stop_gate] WARN: .agents/scripts/check_governance.py 缺失，跳过门禁\n")
        return 0, ""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        res = subprocess.run(
            [sys.executable, "-B", CHECKER],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
        out = (res.stdout + "\n" + res.stderr).strip()
        return res.returncode, out
    except subprocess.TimeoutExpired:
        sys.stderr.write("[stop_gate] WARN: check_governance.py 超时，按 fail-open 放行\n")
        return 0, ""


def _has_unverified_edit(state, events):
    last_edit_seq = int(state.get("last_code_edit_seq", -1))
    last_pass_seq = int(state.get("last_pass_test_seq", -1))
    if last_edit_seq < 0:
        # 兼容只写了 events 未写汇总字段的调用/测试构造
        edits = [(i, e) for i, e in enumerate(events) if e.get("kind") == "code_edit"]
        if not edits:
            return False
        passes = [(i, e) for i, e in enumerate(events) if e.get("kind") == "test_command" and e.get("passed")]
        if not passes:
            return True
        idx_edit, latest_edit = edits[-1]
        idx_pass, latest_pass = passes[-1]
        edit_step = latest_edit.get("stepIdx") if isinstance(latest_edit.get("stepIdx"), int) else None
        pass_step = latest_pass.get("stepIdx") if isinstance(latest_pass.get("stepIdx"), int) else None
        if edit_step is not None and edit_step >= 0 and pass_step is not None and pass_step >= 0:
            return edit_step > pass_step
        seq_edit = latest_edit.get("seq")
        seq_pass = latest_pass.get("seq")
        if isinstance(seq_edit, int) and isinstance(seq_pass, int):
            return seq_edit > seq_pass
        return idx_edit > idx_pass

    edits = [e for e in events if e.get("kind") == "code_edit"]
    passes = [e for e in events if e.get("kind") == "test_command" and e.get("passed")]
    latest_edit = edits[-1] if edits else {}
    latest_pass = passes[-1] if passes else {}
    edit_step = latest_edit.get("stepIdx") if isinstance(latest_edit.get("stepIdx"), int) else None
    pass_step = latest_pass.get("stepIdx") if isinstance(latest_pass.get("stepIdx"), int) else None
    if edit_step is not None and edit_step >= 0 and pass_step is not None and pass_step >= 0:
        # 两端均为显式合理步号时按步号判因果序（防旧步骤测试晚到回传清空）
        if last_edit_seq > last_pass_seq or edit_step > pass_step:
            return edit_step > pass_step
    # 若任一侧缺失 stepIdx（或关键事件已从窗口淘汰），按会话内单调逻辑 seq 判未验证状态
    return last_edit_seq > last_pass_seq


def evaluate_stop(payload, env=None):
    if not isinstance(payload, dict) or is_subagent_payload(payload, env):
        return {"decision": "allow"}

    # Safety brakes: never trap cancelled/errored/budget/busy/goal turns
    stop_reason = str(
        payload.get("terminationReason")
        or payload.get("termination_reason")
        or payload.get("stopReason")
        or payload.get("stop_reason")
        or ""
    ).strip().upper()
    if stop_reason in STOP_ALLOW_REASONS:
        return {"decision": "allow"}
    if payload.get("fullyIdle") is False or payload.get("fully_idle") is False:
        return {"decision": "allow"}
    user_text = str(
        payload.get("lastUserInput")
        or payload.get("lastUserMessage")
        or payload.get("userInput")
        or ""
    )
    if user_text.lstrip().startswith("/goal"):
        return {"decision": "allow"}

    conv_id = resolve_conv_id(payload, env)
    state_dir = resolve_state_dir(env)

    if not conv_id:
        rc, out = _run_checker()
        if rc != 0 or "[BLOCK]" in out:
            return {"decision": "continue", "reason": f"治理静态检查存在 BLOCK 项：\n{out[:800]}"}
        return {"decision": "allow"}

    has_touched = False
    try:
        with with_session_lock(state_dir, conv_id) as acquired:
            if not acquired:
                return {"decision": "allow"}
            state = read_state(state_dir, conv_id)
            events = read_events(state_dir, conv_id)
            cur_seq = int(state.get("event_seq") or len(events))

            # 锁存 stall brake：直到出现新事件之前持续 allow，防止 continue -> allow -> continue 振荡
            if int(state.get("stall_brake_until_seq", -1)) >= cur_seq:
                write_state(state_dir, conv_id, state)
                return {"decision": "allow"}
            if (
                payload.get("continuationActive") is True
                and cur_seq <= int(state.get("last_stop_event_count") or 0)
            ) or (
                state.get("last_stop_outcome") == "continue"
                and cur_seq <= int(state.get("last_stop_event_count") or 0)
            ):
                state["last_stop_outcome"] = "allow_stall_brake"
                state["stall_brake_until_seq"] = cur_seq
                write_state(state_dir, conv_id, state)
                return {"decision": "allow"}

            has_touched = (
                bool(state.get("touched_files"))
                or int(state.get("last_code_edit_seq", -1)) >= 0
                or any(e.get("kind") == "code_edit" for e in events)
            )
    except Exception:
        return {"decision": "allow"}

    rc, out = _run_checker() if has_touched else (0, "")

    try:
        with with_session_lock(state_dir, conv_id) as acquired:
            if not acquired:
                return {"decision": "allow"}
            state = read_state(state_dir, conv_id)
            events = read_events(state_dir, conv_id)
            cur_seq = int(state.get("event_seq") or len(events))

            if rc != 0 or "[BLOCK]" in out:
                streak = int(state.get("governance_block_streak") or 0) + 1
                state["governance_block_streak"] = streak
                write_state(state_dir, conv_id, state)
                if streak >= 3:
                    sys.stderr.write("[stop_gate] WARN: governance BLOCK 连续 3 次未消除，触发刹车放行\n")
                    return {"decision": "allow"}
                return {"decision": "continue", "reason": f"治理静态检查存在 BLOCK 项：\n{out[:800]}"}

            if state.get("governance_block_streak"):
                state["governance_block_streak"] = 0

            if _has_unverified_edit(state, events):
                state["last_stop_outcome"] = "continue"
                state["last_stop_event_count"] = cur_seq
                state["stall_brake_until_seq"] = -1
                write_state(state_dir, conv_id, state)
                return {
                    "decision": "continue",
                    "reason": "检测到源码修改后尚未运行并通过校验命令，请补跑测试并核验结果再结束（规则 02 §3）。",
                }
            state["last_stop_outcome"] = "allow"
            state["last_stop_event_count"] = cur_seq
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
