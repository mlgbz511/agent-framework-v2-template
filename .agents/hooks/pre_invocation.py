#!/usr/bin/env python3
"""PreInvocation hook: zero steady-state overhead, inject systemMessage only on objective thresholds."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib.session_state import (  # noqa: E402
    is_subagent_payload,
    parse_hook_payload,
    read_state,
    resolve_conv_id,
    resolve_state_dir,
    with_session_lock,
    write_state,
)


def run_pre_invocation(raw_input, env=None):
    payload = parse_hook_payload(raw_input)
    if not payload or is_subagent_payload(payload, env):
        return {}

    state_dir = resolve_state_dir(env)
    conv_id = resolve_conv_id(payload, env)
    if not conv_id:
        return {}

    try:
        with with_session_lock(state_dir, conv_id) as acquired:
            if not acquired:
                return {}
            state = read_state(state_dir, conv_id)
            notices = []
            changed = False

            if int(state.get("fail_streak") or 0) >= 2:
                notices.append(
                    "同类命令已连续失败 %d 次（%s）：请停止盲目重试，改用只读排查定位根因并说明选项（规则 08 §4）。"
                    % (state["fail_streak"], state.get("last_fail_sig") or "cmd")
                )

            if state.get("test_weakened_pending"):
                notices.append(
                    "检测到测试变更疑似弱化断言或新增 skip（%s）：请核对规则 02 §4 防作弊底线，禁止用削弱测试换取通过。"
                    % (state.get("test_weakened_reason") or "test file")
                )
                state["test_weakened_pending"] = False
                state["test_weakened_reason"] = ""
                changed = True

            if state.get("plan_write_denied") and not state.get("plan_approved"):
                notices.append(
                    "当前处于只读 Plan Mode 且前置写入被拒：请先完成方案并等待用户确认，勿直接退出计划模式（规则 02 §6）。"
                )

            if changed:
                write_state(state_dir, conv_id, state)

            if not notices:
                return {}
            return {"injectSteps": [{"systemMessage": {"systemMessage": " ".join(notices)}}]}
    except Exception:
        return {}


def main():
    try:
        raw = sys.stdin.read()
        out = run_pre_invocation(raw)
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    except Exception:
        sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
