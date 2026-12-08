# Git 提交规范

- 每次修改完代码并验证通过后，主动执行 `git add` 与 `git commit` 提交本次修改，无需等待用户再次提醒。
- 本项目的所有 Git commit 信息必须使用**中文**编写。
- 推荐采用 Conventional Commits 风格：`<type>(<scope>): <中文简述>`，例如：
  - `feat(strategy): 新增 1H 关键区共振合并逻辑`
  - `fix(backtest): 修复跨日熔断状态未重置的问题`
  - `docs(mvp): 更新架构设计蓝图`
