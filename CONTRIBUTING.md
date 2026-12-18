# 开发与交付

一个功能一个分支。从最新 origin/main 开始，先确认 git status 没有未保存的工作。
并行开发用独立分支，依赖未合并分支时在 PR 中写清基线。不要直接推 main。

```sh
git fetch origin
git switch --no-track -c codex/example-feature origin/main
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend/requirements-ci.txt
make check
git diff --check
# 只暂存本功能文件，检查 git diff --cached 后提交
git push -u origin HEAD
```

用 Node 22 和 Python 3.12 对齐 CI。make build-web 会用 npm ci 重建 frontend/node_modules。
make test-core 覆盖图结构、迭代反馈、停止规则和持久化队列。新增行为应增加对应离线测试并将其纳入检查。
运行完整后端之前另装 backend/requirements.txt。不要提交凭据、真实客户资料或本地数据库。

开 PR 时说明业务目标、验证结果、风险和回滚办法。界面变更附桌面和移动截图。
通过检查后再评审合并。main 通过两项检查后会生成带 SHA256 的前端压缩包，
从 Actions 的 delivery 产物下载，使用 sha256sum -c SHA256SUMS 验证。
当前没有自动生产部署。回退使用上一份已验证产物或通过 PR revert 合并提交。
