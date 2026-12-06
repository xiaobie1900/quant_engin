# Runbook 同步维护规范

- 每当在 `scripts/` 或 CLI 入口中新增、修改或删除命令行脚本、参数（flags/options）、环境变量（`.env.example`）或核心配置项（`config/settings.example.yaml`）时，必须同步更新 `docs/mvp/runbook.md`。
- `docs/mvp/runbook.md` 保持精简实用，聚焦**具体执行命令、参数说明与配置项参考**，不堆砌底层原理长文。
