#!/usr/bin/env python3
"""Stop hook gate: run strict governance checks before allowing the agent to stop.

Exit codes:
  0 - allow stop
  2 - block stop and pass stderr back to the agent
"""
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CHECKER = os.path.join(ROOT, ".agents", "scripts", "check_governance.py")


def main():
    if not os.path.exists(CHECKER):
        sys.stderr.write("[stop_gate] WARN: .agents/scripts/check_governance.py 缺失，跳过门禁\n")
        return 0
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    res = subprocess.run(
        [sys.executable, CHECKER],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    out = (res.stdout + "\n" + res.stderr).strip()
    if res.returncode != 0 or "[BLOCK]" in out:
        sys.stderr.write(f"[stop_gate] 治理自检存在 BLOCK 项，禁止结束任务：\n{out}\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
