# 第二版开发与交付

第二版使用 `release-v2` 作为集成分支。每个功能从最新 `origin/release-v2` 创建独立的 `codex/<功能名>` 分支，前置任务先合并。不要直接推送集成分支，也不要把第二版功能 PR 提交到 `main`。

## 开发与提交

先用 `git status` 确认工作区干净。下面以[任务清单](docs/v2/BACKLOG.md)中的 T01 为例。

```sh
git fetch origin release-v2
git switch --no-track -c codex/baseline-evals origin/release-v2
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend/requirements-ci.txt
make check
git diff --check
```

用 Node 22 和 Python 3.12 对齐 CI。`make build-web` 使用 npm ci 重建 frontend/node_modules。
`make test-core` 覆盖图结构、迭代反馈、停止规则和持久化队列。新增行为应增加对应离线测试并纳入检查。
运行完整后端之前另装 backend/requirements.txt。不要提交凭据、真实客户资料或本地数据库。

仅暂存本次修改，检查 `git diff --cached` 并提交后，推送同名远端分支，显式指定 PR 目标。

```sh
git push -u origin HEAD
gh pr create --base release-v2 --draft
```

PR 说明业务目标、验证结果、风险和回滚办法。界面变更附桌面和移动截图。最新提交检查通过后，标记为可评审并在评审通过后合并到 `release-v2`。

## 自动检查与交付

| 事件 | 自动执行 |
|---|---|
| 推送到 `codex/**`、向 `release-v2` 提交或更新 PR、手动运行 | 核心测试、前端构建、Demo 首屏检查，上传前端构建产物 |
| 合并后推送到 `release-v2` | 重新执行上述检查，通过后运行 `delivery` |

合并后按提交 SHA 找到 Actions 的 `delivery-<SHA>` 产物。解压下载的归档，在包含 frontend.tar.gz 和 SHA256SUMS 的目录执行 `sha256sum -c SHA256SUMS` 验证。交付包保留 30 天，不自动部署到生产环境。回退可使用上一份已验证产物，或通过面向 `release-v2` 的 PR 撤销变更。
