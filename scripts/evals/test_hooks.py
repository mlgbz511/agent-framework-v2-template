#!/usr/bin/env python3
"""Unit & integration tests for .agents/hooks/*."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOOKS_DIR = ROOT / ".agents" / "hooks"
sys.path.insert(0, str(HOOKS_DIR))

from lib import session_state, test_audit  # noqa: E402
import post_tool_use  # noqa: E402


def run_hook(script: str, payload: str | dict | None, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    stdin_data = "" if payload is None else (payload if isinstance(payload, str) else json.dumps(payload))
    return subprocess.run(
        [sys.executable, "-B", str(HOOKS_DIR / script)],
        input=stdin_data,
        text=True,
        capture_output=True,
        cwd=str(ROOT),
        env=env,
        timeout=15,
    )


class TestHooksIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {"AGENT_HOOK_STATE_DIR": self.tmp.name}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_causal_step_order_and_stop_gate(self) -> None:
        conv = "conv-causal-1"
        # 1. Code edit at step 5
        r1 = run_hook("post_tool_use.py", {
            "conversationId": conv,
            "stepIdx": 5,
            "tool_name": "write_to_file",
            "tool_input": {"TargetFile": "src/app.py", "CodeContent": "print(1)"},
            "toolResponse": {"ok": True},
        }, self.env)
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(json.loads(r1.stdout), {})

        # 2. Old test pass at step 4 (< 5) should NOT clear gate
        run_hook("post_tool_use.py", {
            "conversationId": conv,
            "stepIdx": 4,
            "tool_name": "run_command",
            "tool_input": {"CommandLine": "pytest -q"},
            "toolResponse": {"exitCode": 0, "stdout": "1 passed"},
        }, self.env)

        s1 = run_hook("stop_gate.py", {
            "conversationId": conv,
            "stopReason": "END_TURN",
            "fullyIdle": True,
        }, self.env)
        self.assertEqual(s1.returncode, 0)
        out1 = json.loads(s1.stdout)
        self.assertEqual(out1.get("decision"), "continue")

        # 3. Newer test pass at step 6 (> 5) SHOULD allow stop
        run_hook("post_tool_use.py", {
            "conversationId": conv,
            "stepIdx": 6,
            "tool_name": "run_command",
            "tool_input": {"CommandLine": "pytest -q"},
            "toolResponse": {"exitCode": 0, "stdout": "2 passed"},
        }, self.env)

        s2 = run_hook("stop_gate.py", {
            "conversationId": conv,
            "stopReason": "END_TURN",
            "fullyIdle": True,
        }, self.env)
        self.assertEqual(s2.returncode, 0)
        out2 = json.loads(s2.stdout)
        self.assertEqual(out2.get("decision"), "allow")

    def test_stop_gate_safety_brakes(self) -> None:
        conv = "conv-brakes"
        run_hook("post_tool_use.py", {
            "conversationId": conv,
            "stepIdx": 1,
            "tool_name": "replace_file_content",
            "tool_input": {"TargetFile": "src/mod.py", "ReplacementContent": "x = 1"},
            "toolResponse": {"ok": True},
        }, self.env)

        # Brake 1: USER_CANCELED / ERROR / MAX_STEPS / MAX_TOKEN_BUDGET_EXCEEDED
        for reason in ("USER_CANCELED", "ERROR", "MAX_STEPS", "MAX_TOKEN_BUDGET_EXCEEDED"):
            res = run_hook("stop_gate.py", {
                "conversationId": conv,
                "stopReason": reason,
                "fullyIdle": True,
            }, self.env)
            self.assertEqual(json.loads(res.stdout).get("decision"), "allow", reason)

        # Brake 2: fullyIdle === False
        res_idle = run_hook("stop_gate.py", {
            "conversationId": conv,
            "stopReason": "END_TURN",
            "fullyIdle": False,
        }, self.env)
        self.assertEqual(json.loads(res_idle.stdout).get("decision"), "allow")

        # Brake 3: subagent & /goal exemption
        res_sub = run_hook("stop_gate.py", {
            "conversationId": conv,
            "stopReason": "END_TURN",
            "fullyIdle": True,
            "isSubagent": True,
        }, self.env)
        self.assertEqual(json.loads(res_sub.stdout).get("decision"), "allow")

        res_goal = run_hook("stop_gate.py", {
            "conversationId": conv,
            "stopReason": "END_TURN",
            "fullyIdle": True,
            "lastUserMessage": "/goal finish everything",
        }, self.env)
        self.assertEqual(json.loads(res_goal.stdout).get("decision"), "allow")

        # Brake 4: Stall brake (consecutive continue without new progress)
        first = run_hook("stop_gate.py", {
            "conversationId": conv,
            "stopReason": "END_TURN",
            "fullyIdle": True,
        }, self.env)
        self.assertEqual(json.loads(first.stdout).get("decision"), "continue")

        second = run_hook("stop_gate.py", {
            "conversationId": conv,
            "stopReason": "END_TURN",
            "fullyIdle": True,
        }, self.env)
        self.assertEqual(json.loads(second.stdout).get("decision"), "allow")

    def test_stop_gate_cli_empty_stdin_compat(self) -> None:
        res = run_hook("stop_gate.py", None, self.env)
        self.assertIn(res.returncode, (0, 2))

    def test_test_audit_skip_drop_and_exemption(self) -> None:
        self.assertTrue(test_audit.is_test_file_path("tests/test_auth.py"))
        self.assertFalse(test_audit.is_test_file_path("src/auth.py"))

        # Added skip marker
        res_skip = test_audit.audit_tool_call(
            {
                "TargetContent": "def test_login():\n    assert ok()",
                "ReplacementContent": "@pytest.mark.skip\ndef test_login():\n    assert ok()",
            },
            "tests/test_auth.py",
        )
        self.assertTrue(res_skip["weakened"])
        self.assertTrue(any("skip" in r for r in res_skip["reasons"]))

        # Net assertion decrease
        res_drop = test_audit.audit_tool_call(
            {
                "TargetContent": "assert a == 1\nassert b == 2",
                "ReplacementContent": "pass",
            },
            "tests/test_auth.py",
        )
        self.assertTrue(res_drop["weakened"])
        self.assertTrue(any("断言" in r or "assert" in r.lower() for r in res_drop["reasons"]))

        # User requested exemption
        res_exempt = test_audit.audit_tool_call(
            {
                "TargetContent": "assert a == 1\nassert b == 2",
                "ReplacementContent": "pass",
            },
            "tests/test_auth.py",
            user_text="请删掉旧测试里的冗余断言",
        )
        self.assertFalse(res_exempt["weakened"])

    def test_pre_tool_guard_exit_plan_mode_and_secrets(self) -> None:
        conv = "conv-plan"
        # Normal exit_plan_mode allowed
        r_ok = run_hook("pre_tool_guard.py", {
            "conversationId": conv,
            "toolCall": {"name": "exit_plan_mode", "input": {}},
        }, self.env)
        self.assertEqual(r_ok.returncode, 0)
        self.assertEqual(json.loads(r_ok.stdout).get("decision"), "allow")

        # Record plan_write_denied
        run_hook("post_tool_use.py", {
            "conversationId": conv,
            "stepIdx": 2,
            "tool_name": "write_to_file",
            "tool_input": {"TargetFile": "src/a.py"},
            "toolResponse": {"error": "plan mode write denied"},
        }, self.env)

        r_deny = run_hook("pre_tool_guard.py", {
            "conversationId": conv,
            "toolCall": {"name": "exit_plan_mode", "input": {}},
        }, self.env)
        self.assertEqual(r_deny.returncode, 0)
        self.assertEqual(json.loads(r_deny.stdout).get("decision"), "deny")

        # Secret access still blocked
        r_sec = run_hook("pre_tool_guard.py", {
            "tool_name": "read_file",
            "tool_input": {"path": ".env.production"},
        }, self.env)
        self.assertEqual(r_sec.returncode, 2)

        # Malformed JSON -> fail-open exit 0
        r_bad = run_hook("pre_tool_guard.py", "{not valid json", self.env)
        self.assertEqual(r_bad.returncode, 0)

    def test_pre_invocation_streak_and_steady_state(self) -> None:
        conv = "conv-streak"
        # Steady state -> {}
        r0 = run_hook("pre_invocation.py", {"conversationId": conv}, self.env)
        self.assertEqual(r0.returncode, 0)
        self.assertEqual(json.loads(r0.stdout), {})

        # Two consecutive failed commands
        for step in (1, 2):
            run_hook("post_tool_use.py", {
                "conversationId": conv,
                "stepIdx": step,
                "tool_name": "run_command",
                "tool_input": {"CommandLine": "pytest -q"},
                "toolResponse": {"exitCode": 1},
            }, self.env)

        r2 = run_hook("pre_invocation.py", {"conversationId": conv}, self.env)
        self.assertEqual(r2.returncode, 0)
        out2 = json.loads(r2.stdout)
        self.assertIn("injectSteps", out2)
        self.assertIn("systemMessage", out2["injectSteps"][0])

    def test_concurrent_state_lock_and_malformed_post_tool(self) -> None:
        conv = "conv-concurrent"
        errors: list[Exception] = []

        def worker() -> None:
            try:
                with session_state.with_session_lock(self.tmp.name, conv):
                    st = session_state.read_state(self.tmp.name, conv)
                    st["count"] = st.get("count", 0) + 1
                    session_state.write_state(self.tmp.name, conv, st)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        st = session_state.read_state(self.tmp.name, conv)
        self.assertEqual(st.get("count"), 8)

        # Fail-open on malformed JSON
        bad = run_hook("post_tool_use.py", "{bad json", self.env)
        self.assertEqual(bad.returncode, 0)
        self.assertEqual(json.loads(bad.stdout), {})

    def test_powershell_and_grep_guard_and_events(self) -> None:
        conv = "conv-ps"
        # PowerShell dangerous delete, secret read/write, and git clean blocked
        for tool_name, cmd in (
            ("PowerShell", "Remove-Item -Recurse -Force <path>/..."),
            ("PowerShell", "Get-Content .env"),
            ("PowerShell", "Select-String -Path .env -Pattern SECRET"),
            ("Bash", "sudo rm -rf /tmp/non_tmp_dir"),
            ("Bash", "git clean -fdx"),
            ("Bash", "del /s /q <path>/..."),
            ("Bash", "echo X=1 > .env"),
        ):
            r = run_hook("pre_tool_guard.py", {
                "conversationId": conv,
                "tool_name": tool_name,
                "tool_input": {"command": cmd},
            }, self.env)
            self.assertEqual(r.returncode, 2, f"Expected block for {tool_name}: {cmd}")

        # Grep secret & Read .git/config blocked; .pub / known_hosts / docs/.env.md allowed
        self.assertEqual(run_hook("pre_tool_guard.py", {
            "tool_name": "Grep", "tool_input": {"path": ".env"},
        }, self.env).returncode, 2)
        self.assertEqual(run_hook("pre_tool_guard.py", {
            "tool_name": "Read", "tool_input": {"path": ".git/config"},
        }, self.env).returncode, 2)
        for safe_path in ("id_rsa.pub", ".ssh/known_hosts", "docs/.env.md"):
            self.assertEqual(run_hook("pre_tool_guard.py", {
                "tool_name": "Read", "tool_input": {"path": safe_path},
            }, self.env).returncode, 0, safe_path)

        # PowerShell edit & test events drive Stop gate correctly
        run_hook("post_tool_use.py", {
            "conversationId": conv,
            "stepIdx": 1,
            "tool_name": "PowerShell",
            "tool_input": {"command": "Set-Content -Path src/app.py -Value 'x=1'"},
            "toolResponse": {"exitCode": 0},
        }, self.env)
        s1 = run_hook("stop_gate.py", {
            "conversationId": conv, "stopReason": "END_TURN", "fullyIdle": True,
        }, self.env)
        self.assertEqual(json.loads(s1.stdout).get("decision"), "continue")

        run_hook("post_tool_use.py", {
            "conversationId": conv,
            "stepIdx": 2,
            "tool_name": "PowerShell",
            "tool_input": {"command": "pytest -q"},
            "toolResponse": {"exitCode": 0},
        }, self.env)
        s2 = run_hook("stop_gate.py", {
            "conversationId": conv, "stopReason": "END_TURN", "fullyIdle": True,
        }, self.env)
        self.assertEqual(json.loads(s2.stdout).get("decision"), "allow")

    def test_exit_plan_mode_camel_case_and_approval_persistence(self) -> None:
        conv = "conv-plan-camel"
        run_hook("post_tool_use.py", {
            "conversationId": conv,
            "stepIdx": 1,
            "tool_name": "Write",
            "tool_input": {"TargetFile": "src/a.py"},
            "toolResponse": {"error": "plan mode write denied"},
        }, self.env)
        r_deny = run_hook("pre_tool_guard.py", {
            "conversationId": conv,
            "toolCall": {"name": "ExitPlanMode", "input": {}},
        }, self.env)
        self.assertEqual(r_deny.returncode, 0)
        self.assertEqual(json.loads(r_deny.stdout).get("decision"), "deny")

        # Approval persists across subsequent ExitPlanMode calls without lastUserMessage
        r_approve = run_hook("pre_tool_guard.py", {
            "conversationId": conv,
            "lastUserMessage": "同意，按此执行",
            "toolCall": {"name": "ExitPlanMode", "input": {}},
        }, self.env)
        self.assertEqual(r_approve.returncode, 0)
        r_next = run_hook("pre_tool_guard.py", {
            "conversationId": conv,
            "toolCall": {"name": "ExitPlanMode", "input": {}},
        }, self.env)
        self.assertEqual(r_next.returncode, 0)
        st = session_state.read_state(self.tmp.name, conv)
        self.assertTrue(st.get("plan_approved"))

    def test_missing_step_idx_flood_and_latched_stall_brake(self) -> None:
        conv = "conv-seq-flood"
        # Earlier passing test WITHOUT stepIdx must NOT clear a later stepIdx=5 edit
        run_hook("post_tool_use.py", {
            "conversationId": conv,
            "tool_name": "Bash",
            "tool_input": {"command": "pytest -q"},
            "toolResponse": {"exitCode": 0},
        }, self.env)
        run_hook("post_tool_use.py", {
            "conversationId": conv,
            "stepIdx": 5,
            "tool_name": "Edit",
            "tool_input": {"TargetFile": "src/app.py", "Target": "a", "Replacement": "b"},
            "toolResponse": {"ok": True},
        }, self.env)
        # Flood > 120 unrelated failing command events (in-process for speed; full hook helper)
        for i in range(135):
            post_tool_use.run_post_tool_use(json.dumps({
                "conversationId": conv,
                "stepIdx": 10 + i,
                "tool_name": "Bash",
                "tool_input": {"command": "echo fail"},
                "toolResponse": {"exitCode": 1},
            }), env=self.env)

        # Verify both code_edit and passing test_command survived the 120-line truncation
        evs = session_state.read_events(self.tmp.name, conv)
        self.assertEqual(len(evs), session_state.MAX_EVENT_LINES)
        self.assertTrue(any(e.get("kind") == "code_edit" for e in evs))
        self.assertTrue(any(e.get("kind") == "test_command" and e.get("passed") for e in evs))

        # 1st stop -> continue (edit NOT evicted or overridden); 2nd & 3rd -> latched allow (no oscillation)
        d1 = json.loads(run_hook("stop_gate.py", {
            "conversationId": conv, "stopReason": "END_TURN", "fullyIdle": True,
        }, self.env).stdout).get("decision")
        d2 = json.loads(run_hook("stop_gate.py", {
            "conversationId": conv, "stopReason": "END_TURN", "fullyIdle": True,
        }, self.env).stdout).get("decision")
        d3 = json.loads(run_hook("stop_gate.py", {
            "conversationId": conv, "stopReason": "END_TURN", "fullyIdle": True,
        }, self.env).stdout).get("decision")
        self.assertEqual((d1, d2, d3), ("continue", "allow", "allow"))

        # Events-only fallback compatibility: resetting summary fields must STILL detect unverified edit in events
        st = session_state.read_state(self.tmp.name, conv)
        st["last_code_edit_seq"] = -1
        st["last_pass_test_seq"] = -1
        st["last_stop_outcome"] = None
        st["stall_brake_until_seq"] = -1
        session_state.write_state(self.tmp.name, conv, st)
        d_fallback = json.loads(run_hook("stop_gate.py", {
            "conversationId": conv, "stopReason": "END_TURN", "fullyIdle": True,
        }, self.env).stdout).get("decision")
        self.assertEqual(d_fallback, "continue")

    def test_full_file_write_overwrite_to_pass_detected(self) -> None:
        conv = "conv-full-write"
        tfile = Path(self.tmp.name) / "tests" / "test_login.py"
        tfile.parent.mkdir(parents=True, exist_ok=True)
        tfile.write_text("def test_login():\n    assert 1 == 1\n    assert 2 == 2\n", encoding="utf-8")

        r_pre = run_hook("pre_tool_guard.py", {
            "conversationId": conv,
            "tool_name": "Write",
            "tool_input": {"file_path": str(tfile), "content": "def test_login():\n    pass\n"},
        }, self.env)
        self.assertEqual(r_pre.returncode, 0)

        run_hook("post_tool_use.py", {
            "conversationId": conv,
            "stepIdx": 1,
            "tool_name": "Write",
            "tool_input": {"file_path": str(tfile), "content": "def test_login():\n    pass\n"},
            "toolResponse": {"ok": True},
        }, self.env)
        st = session_state.read_state(self.tmp.name, conv)
        self.assertTrue(st.get("test_weakened_pending"))
        self.assertIn("2 -> 0", st.get("test_weakened_reason", ""))

    def test_antigravity_official_contract_e2e(self) -> None:
        # 1. .agents/hooks.json exists, valid schema, and commands run from cwd=ROOT/.agents
        hooks_cfg = ROOT / ".agents" / "hooks.json"
        self.assertTrue(hooks_cfg.is_file(), ".agents/hooks.json missing")
        self.assertFalse((HOOKS_DIR / "hooks.json").exists(), "legacy .agents/hooks/hooks.json should be removed")
        cfg = json.loads(hooks_cfg.read_text(encoding="utf-8"))
        hmap = cfg.get("hooks", {})
        for ev in ("PreToolUse", "PostToolUse", "PreInvocation", "Stop"):
            self.assertIn(ev, hmap)

        def run_from_agents_dir(cmd: str, payload: dict) -> subprocess.CompletedProcess[str]:
            env = os.environ.copy()
            env.update(self.env)
            return subprocess.run(
                cmd,
                shell=True,
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                cwd=str(ROOT / ".agents"),
                env=env,
                timeout=15,
            )

        pre_cmd = hmap["PreToolUse"][0]["hooks"][0]["command"]
        post_cmd = hmap["PostToolUse"][0]["hooks"][0]["command"]
        pre_inv_cmd = hmap["PreInvocation"][0]["command"]
        stop_cmd = hmap["Stop"][0]["command"]

        # 2. PreToolUse: view_file + toolCall.args.AbsolutePath, run_command + args.CommandLine, .tmp safe delete
        r_view = run_from_agents_dir(pre_cmd, {
            "conversationId": "conv-agy-1",
            "cwd": str(ROOT),
            "toolCall": {"name": "view_file", "args": {"AbsolutePath": ".env.production"}},
        })
        self.assertEqual(r_view.returncode, 0)
        self.assertEqual(json.loads(r_view.stdout).get("decision"), "deny")

        r_rm = run_from_agents_dir(pre_cmd, {
            "conversationId": "conv-agy-1",
            "cwd": str(ROOT),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf .git"}},
        })
        self.assertEqual(r_rm.returncode, 0)
        self.assertEqual(json.loads(r_rm.stdout).get("decision"), "deny")

        r_tmp = run_from_agents_dir(pre_cmd, {
            "conversationId": "conv-agy-1",
            "cwd": str(ROOT),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf .tmp/test_item"}},
        })
        self.assertEqual(r_tmp.returncode, 0)
        self.assertEqual(json.loads(r_tmp.stdout).get("decision"), "allow")

        # 3. PostToolUse (toolCall.args) -> Stop (terminationReason=NO_TOOL_CALL)
        r_post_edit = run_from_agents_dir(post_cmd, {
            "conversationId": "conv-agy-2",
            "stepIdx": 5,
            "cwd": str(ROOT),
            "toolCall": {"name": "write_to_file", "args": {"TargetFile": "src/app.py", "CodeContent": "print(1)"}},
            "toolResponse": {"ok": True},
        })
        self.assertEqual(r_post_edit.returncode, 0)
        self.assertEqual(json.loads(r_post_edit.stdout), {})

        r_stop_cont = run_from_agents_dir(stop_cmd, {
            "conversationId": "conv-agy-2",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
        })
        self.assertEqual(r_stop_cont.returncode, 0)
        self.assertEqual(json.loads(r_stop_cont.stdout).get("decision"), "continue")

        # 4. Stop official terminationReason & lastUserInput=/goal exemptions
        for tr in ("USER_CANCELED", "TERMINAL_STEP_TYPE", "INJECTED_RESPONSE"):
            r_tr = run_from_agents_dir(stop_cmd, {
                "conversationId": "conv-agy-2",
                "terminationReason": tr,
                "fullyIdle": True,
            })
            self.assertEqual(json.loads(r_tr.stdout).get("decision"), "allow", tr)

        r_goal = run_from_agents_dir(stop_cmd, {
            "conversationId": "conv-agy-2",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "lastUserInput": "/goal finish",
        })
        self.assertEqual(json.loads(r_goal.stdout).get("decision"), "allow")

        # 5. Unrelated passing command does NOT clear fail_streak; PreInvocation outputs nested systemMessage
        run_from_agents_dir(post_cmd, {
            "conversationId": "conv-agy-3",
            "stepIdx": 1,
            "toolCall": {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
            "error": "exit status 1",
        })
        run_from_agents_dir(post_cmd, {
            "conversationId": "conv-agy-3",
            "stepIdx": 2,
            "toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}},
            "toolResponse": {"exitCode": 0},
        })
        run_from_agents_dir(post_cmd, {
            "conversationId": "conv-agy-3",
            "stepIdx": 3,
            "toolCall": {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
            "error": "exit status 1",
        })
        r_pre_inv = run_from_agents_dir(pre_inv_cmd, {"conversationId": "conv-agy-3"})
        self.assertEqual(r_pre_inv.returncode, 0)
        inv_out = json.loads(r_pre_inv.stdout)
        self.assertIn("injectSteps", inv_out)
        sys_msg = inv_out["injectSteps"][0].get("systemMessage")
        self.assertIsInstance(sys_msg, dict)
        self.assertTrue(isinstance(sys_msg.get("systemMessage"), str) and sys_msg["systemMessage"].strip())

        # 6. PreToolUse(exit_plan_mode) rejects question-style "确认" and allows explicit approval
        run_from_agents_dir(post_cmd, {
            "conversationId": "conv-agy-4",
            "stepIdx": 1,
            "toolCall": {"name": "write_to_file", "args": {"TargetFile": "src/a.py"}},
            "error": "editing tools are refused in plan mode",
        })
        r_q = run_from_agents_dir(pre_cmd, {
            "conversationId": "conv-agy-4",
            "lastUserInput": "请再确认一下方案边界？",
            "toolCall": {"name": "exit_plan_mode", "args": {}},
        })
        self.assertEqual(r_q.returncode, 0)
        self.assertEqual(json.loads(r_q.stdout).get("decision"), "deny")

        r_ok = run_from_agents_dir(pre_cmd, {
            "conversationId": "conv-agy-4",
            "lastUserInput": "同意，按计划执行",
            "toolCall": {"name": "exit_plan_mode", "args": {}},
        })
        self.assertEqual(r_ok.returncode, 0)
        self.assertEqual(json.loads(r_ok.stdout).get("decision"), "allow")
        self.assertTrue(session_state.read_state(self.tmp.name, "conv-agy-4").get("plan_approved"))

        # 7. Pure Q&A session (no edits) allows stop immediately
        r_qa = run_from_agents_dir(stop_cmd, {
            "conversationId": "conv-agy-qa",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "lastUserInput": "解释一下这个模块是干什么的",
        })
        self.assertEqual(r_qa.returncode, 0)
        self.assertEqual(json.loads(r_qa.stdout).get("decision"), "allow")

        # 8. P1/P2 regressions: .agents/** & .githooks/** touch, relative .tmp ignore, legacy exit code, shell wrappers
        for gov_rel in (".agents/rules/02-contract-and-testing.md", ".githooks/pre-commit"):
            conv_gov = f"conv-gov-{gov_rel.split('/')[0].strip('.')}"
            r_gov = run_from_agents_dir(post_cmd, {
                "conversationId": conv_gov,
                "stepIdx": 1,
                "toolCall": {"name": "replace_file_content", "args": {"TargetFile": gov_rel}},
                "toolResponse": {"ok": True},
            })
            self.assertEqual(r_gov.returncode, 0)
            self.assertTrue(session_state.read_state(self.tmp.name, conv_gov).get("touched_files"), gov_rel)

        r_rel_tmp = run_from_agents_dir(post_cmd, {
            "conversationId": "conv-rel-tmp",
            "stepIdx": 1,
            "toolCall": {"name": "write_to_file", "args": {"TargetFile": ".tmp/x/app.py", "CodeContent": "x=1"}},
            "toolResponse": {"ok": True},
        })
        self.assertEqual(r_rel_tmp.returncode, 0)
        st_rel_tmp = session_state.read_state(self.tmp.name, "conv-rel-tmp")
        self.assertFalse(st_rel_tmp.get("touched_files"))
        self.assertEqual(st_rel_tmp.get("last_code_edit_seq"), -1)

        r_legacy_plan = run_hook("pre_tool_guard.py", {
            "conversationId": "conv-agy-4",
            "tool_name": "exit_plan_mode",
            "lastUserInput": "请再确认一下？",
            "tool_input": {},
        }, self.env)
        # Re-seed plan_write_denied for legacy exit_plan_mode test
        run_from_agents_dir(post_cmd, {
            "conversationId": "conv-agy-4-legacy",
            "stepIdx": 1,
            "toolCall": {"name": "write_to_file", "args": {"TargetFile": "src/a.py"}},
            "error": "editing tools are refused in plan mode",
        })
        r_legacy_deny = run_hook("pre_tool_guard.py", {
            "conversationId": "conv-agy-4-legacy",
            "tool_name": "exit_plan_mode",
            "lastUserInput": "请再确认一下？",
            "tool_input": {},
        }, self.env)
        self.assertEqual(r_legacy_deny.returncode, 2)
        self.assertEqual(r_legacy_plan.returncode, 0)

        for blocked_cmd in (
            "bash -c 'rm -rf .git'",
            "powershell -Command Remove-Item -Recurse -Force .agents",
            "cmd /c rmdir /s /q .git",
            "python -c \"import shutil; shutil.rmtree('.git')\"",
        ):
            r_wrap = run_from_agents_dir(pre_cmd, {
                "conversationId": "conv-wrap",
                "cwd": str(ROOT),
                "toolCall": {"name": "run_command", "args": {"CommandLine": blocked_cmd}},
            })
            self.assertEqual(r_wrap.returncode, 0, blocked_cmd)
            self.assertEqual(json.loads(r_wrap.stdout).get("decision"), "deny", blocked_cmd)

        for allowed_cmd in (
            "bash -c 'rm -rf .tmp/safe'",
            "python -c \"print(1)\"",
        ):
            r_ok_wrap = run_from_agents_dir(pre_cmd, {
                "conversationId": "conv-wrap",
                "cwd": str(ROOT),
                "toolCall": {"name": "run_command", "args": {"CommandLine": allowed_cmd}},
            })
            self.assertEqual(r_ok_wrap.returncode, 0, allowed_cmd)
            self.assertEqual(json.loads(r_ok_wrap.stdout).get("decision"), "allow", allowed_cmd)

    def test_bootstrap_copies_complete_hooks_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as target_dir:
            env = os.environ.copy()
            env["GIT_VAULT_API"] = "http://127.0.0.1:1"
            boot = subprocess.run(
                [
                    sys.executable, "-B", str(ROOT / "scripts" / "bootstrap_workspace.py"),
                    "--target", target_dir, "--apply", "--git-mode", "local", "--reason", "hook-test",
                ],
                cwd=str(ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=60,
            )
            self.assertEqual(boot.returncode, 0, boot.stdout + "\n" + boot.stderr)
            target = Path(target_dir)
            self.assertTrue((target / ".agents" / "hooks.json").is_file())
            self.assertTrue((target / ".agents" / "hooks" / "pre_tool_guard.py").is_file())
            self.assertTrue((target / ".agents" / "hooks" / "lib" / "session_state.py").is_file())
            self.assertFalse(any((target / ".agents" / "hooks").rglob("__pycache__")))

            verify = subprocess.run(
                [sys.executable, "-B", str(target / ".agents" / "scripts" / "verify_governance.py"), "--target", target_dir],
                cwd=str(ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(verify.returncode, 0, verify.stdout + "\n" + verify.stderr)
            self.assertIn("[OK] runtime hooks (.agents/hooks.json)", verify.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
