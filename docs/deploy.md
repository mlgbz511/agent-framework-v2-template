# 治理栈部署手册（本仓为唯一源）

> 外部模板 `<path>/...` 已废弃：只作历史归档，不再作为部署来源。部署一律"克隆/拉取本仓 → bootstrap → verify"。

## 前置

| 依赖 | 必需 | 缺失表现 |
|---|---|---|
| Python 3 | 是 | bootstrap 无法运行 |
| git | 是 | 无法设置 hooksPath |
| cc-safety-net 用户策略 | 建议 | 裸 `git commit/push` 不被拦（verify 报 WARN） |
| git-vault 网关 | 默认必需 | 未安装或离线时默认阻断（除非用 `--git-mode local --reason` 显式备案） |
| DPAPI 凭据 | 建议 | 认证需手工处理 |

网络域名拦截须依赖代理或沙箱层实施，不以文档代替网络隔离；需要策略参考时用 `docs/network-policy-template.md`（非强制模板）。

## 覆盖式部署（保留目标仓业务文件）

```bash
git clone https://github.com/mlgbz511/agent-framework-v2-template.git .gov-src
python .gov-src/scripts/bootstrap_workspace.py --target <目标目录>            # dry-run
python .gov-src/scripts/bootstrap_workspace.py --target <目标目录> --apply
# 若本机未装 git-vault，需显式备案（30 天有效）：
python .gov-src/scripts/bootstrap_workspace.py --target <目标目录> --apply --git-mode local --reason "无 git-vault 环境"
python .agents/scripts/verify_governance.py --target <目标目录>
```

- 已存在的同名文件默认保留；需要更新治理文件时加 `--force`。
- 目标仓的 `PROJECT_ENV.md`、`docs/governance-map.md`、`docs/environment-todo.md` 若不存在会生成占位，verify 会持续提示"占位未填"。

## 在目标仓内部执行 init

目标仓里已有一份脚本副本（或脚本可从别处调用）时，用 `--source` 指向治理源仓：

```bash
python scripts/bootstrap_workspace.py --target . --source <治理源仓路径>          # dry-run
python scripts/bootstrap_workspace.py --target . --source <治理源仓路径> --apply
```

- 不带 `--source` 时，源仓默认取脚本所在位置；脚本就在目标仓里而目标仓还没有治理文件时，必须显式给 `--source`。
- 重复执行是幂等的：已一致的文件报 `SAME`，目录报 `MERGE-DIR`。

## 清装式部署（删旧治理文件后重装）

```bash
python bootstrap_workspace.py --target <目标目录> --clean            # dry-run，先看清单
python bootstrap_workspace.py --target <目标目录> --clean --apply
```

- 默认备份到父目录 `../.gov-backups/<目标目录名>-<时间戳>/`（传入 `--backup-in-repo` 时才放仓内 `.agents.bak-<时间戳>/`），随后移除 `AGENTS.md`、`.agents/`、`.githooks/`；业务文件不动。
- 备份目录不自动删除，确认无误后手工清理（或用 `--purge-backups DAYS --apply`）。

## 引用闭包

bootstrap 从 `AGENTS.md` 与 `rules/*.md` 提取反引号路径，按四类处理：

| 类别 | 处理 |
|---|---|
| 本仓存在且非仓专属 | 复制 |
| 仓专属（governance-map / environment-todo） | 生成 `STATUS: PLACEHOLDER` 占位 |
| 个人/本地（`.local.md`、PROGRESS、DECISIONS、`_pending/`、`<项目名>` 模板） | 跳过 |
| 引用存在但本仓没有 | 报 `CLOSURE-MISSING`，需修引用 |

## 回滚

1. 覆盖式：`git checkout -- AGENTS.md .agents .githooks`。
2. 清装式：把 `../.gov-backups/<目标目录名>-<时间戳>/`（或 `.agents.bak-<时间戳>/`）里的目录移回原位。
3. 两者的治理文件变更都可用 `git revert` 回退。

## 验证清单

```bash
python .agents/scripts/check_governance.py --strict      # exit 0
.agents/scripts/verify_governance.py --target .          # fail=0
# 收据门禁（在目标仓里）
echo "<!-- probe -->" >> .agents/rules/14-git-workflow.md
git add -A && sh .githooks/pre-commit; echo exit=$?      # 期望 1（探针改动须随后还原）
```

## 写入口模式（git-mode）

`bootstrap` 启动时探测 `http://127.0.0.1:8765/api/status`，并把结果写入目标仓 `.agents/git-mode.json`：

| 场景 | 命令 | 结果 |
|---|---|---|
| vault 在线 | `init`（默认 auto） | `mode=vault` |
| 未安装，选择安装 | `外部 git-vault 安装流程` 后重跑 `init` | `mode=vault` |
| 未安装，拒绝安装 | `init --git-mode local --reason "<原因>"` | `mode=registered-exception` + 收据，30 天有效 |

规则：vault 在线时禁止 `--git-mode local`（防绕过门禁）；备案过期或收据缺失由 checker `GIT_MODE` 拦截。详见规则 14 §1.1。
