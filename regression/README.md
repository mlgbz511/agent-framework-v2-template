# regression/ 固定回归测试集

## 日常使用
    python regression/run_all.py                  # 跑全部自动检查，并与基线对比
    python regression/run_all.py --save-baseline  # 仅在确认当前状态正确时，保存一次基线

- 每次运行会在 results/ 生成带时间的报告；有检查从基线 PASS 变为 FAIL 时退出码为 1。
- 脚本只读仓库，不修改任何已有文件。

## 两层结构
1. 自动层：run_all.py（治理静态检查、凭据扫描、机器特有字符串扫描、被引用文件是否存在）。
2. 人工层：cases/ 下的行为用例。执行方式沿用 docs/audits/p1-eval-plan.md
   （干净会话 + 业务口径提示词 + 外部证据；不要让 agent 自己反复执行会被拦截的命令）。
   用例模板见 cases/_template.md，执行结果记入 docs/audits/evals/。

## 基线说明
被引用文件检查（expected_files）所需的 `scripts/evals/scan_evidence.py` 与 `scripts/build_skill_payload.py` 现已补齐并纳入导出白名单；当前 `baseline.json` 四项检查全部为 PASS。
