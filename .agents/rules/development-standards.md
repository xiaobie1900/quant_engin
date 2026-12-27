---
trigger: always_on
description: Quant Engine 日常开发规范、文档同步规则、代码注释规范、相对路径约定与中文 Git 提交规范
---

# 项目开发规范

> 本文件汇总 `quant_engine` 日常开发、文档同步、代码风格、路径约定与 Git 提交的统一规范，所有会话与协作者均须遵守。

## 1. 架构与策略文档同步维护规范

- 每当对当前项目的**系统架构、模块边界、核心数据流或配置/存储结构**进行新增、修改、重构或下线时，必须同步更新 `.agents/rules/architecture-principles.md`，确保新会话始终能基于最新现状理解项目。
- 每当对任意**策略引擎或子策略（Scenario / Setup / 因子 / 执行模式）**进行新增、修改、重构或下线时，必须同步更新 `docs/strategy_catalog.md` 以及对应的按需规则文件（`.agents/rules/pa-v2-1.md` 或 `.agents/rules/ec-v1.md`；如涉及策略增删或定位变更，同步更新 `.agents/rules/architecture-principles.md`）。

## 2. Runbook 同步维护规范

- 每当在 `scripts/` 或 CLI 入口中新增、修改或删除命令行脚本、参数（flags/options）、环境变量（`.env.example`）或核心配置项（`config/settings.example.yaml`）时，必须同步更新 `docs/mvp/runbook.md`。
- `docs/mvp/runbook.md` 保持精简实用，聚焦**具体执行命令、参数说明与配置项参考**，不堆砌底层原理长文。

## 3. 专业术语速查表与策略参数手册同步维护规范

- 统一在 `docs/glossary_and_strategy_params.md` 中维护项目级**专业术语速查表**与**全策略参数详解**，并固定保持**专业术语速查表在前、策略参数详解按策略分组在后**的目录层级。
- 每当新增、修改或下线以下内容时，必须同步更新 `docs/glossary_and_strategy_params.md`：
  - 新增或调整策略引擎、子策略（Scenario / Setup）、市场周期/状态机枚举、风控拒绝原因码或评估指标术语；
  - 新增、重命名、删除或修改任意策略配置参数（如 `PaV21Config`、`PaV2Config`、`RiskConfig`、三档预设或新策略的 Config）的默认值与含义。

## 4. 工作台（Dashboard）同步适配规范

- 每当对项目内任意策略进行相关修改或变动——**无论涉及策略/子策略本身的新增、删除、重构，还是策略参数、冠军快照或风控默认值的增删改**——必须同步排查并适配工作台（`src/quant_engine/dashboard/` 后端接口、`schemas.py`、`tasks.py`、`event_tasks.py` 及 `dashboard_web/` 前端视图与文案）：
  - 同步更新默认值、一键冠军预设、参数校验边界、CLI 命令预览、风控/参数展示卡片与提示文案；
  - 严禁出现 YAML/策略代码已更新而工作台仍残留旧预设、旧默认值或旧冠军名称的漂移状态。
- **前端构建产物与 Termux 同步约定**：
  - `dashboard_web/dist/` 属于编译产物，**始终保持在 `.gitignore` 中，不提交入库**，避免哈希文件名污染 Git 历史；
  - 修改 `dashboard_web/` 前端源码后，必须在开发机执行 `python scripts/build_dashboard.py` 验证构建通过；如需部署到 Termux 手机端，使用 `scripts/deploy_dashboard_termux.py` 本机构建后 `scp` 同步 `dist/`（严禁在 Termux/proot 内执行 `npm ci`，且严禁在仓库脚本中硬编码个人 SSH 地址，统一经 CLI 参数或 `.env` 中的 `QE_TERMUX_*` 注入）。

## 5. 代码注释规范

- 编写或修改业务代码、核心算法、状态机及外部接口适配逻辑时，应适当添加简洁、清晰的注释。
- 注释重点说明**设计意图（Why）、关键边界条件、风控/防偷看约束及状态流转逻辑**，避免复述显而易见的语法本身。
- 新增的公开类、函数或方法应提供简明 docstring；关键业务分支可使用中文或英文注释保持可读性。

## 6. 路径使用规范

- 仓库内的代码、配置文件、脚本及 Markdown 文档（含链接）中，**所有路径必须使用相对于当前文件或项目根目录的相对路径**。
- 严禁在任何提交到仓库的文件中硬编码或暴露本地绝对路径（如 `file:///...`、`E:/...`、`C:\Users\...`、`/Users/...` 等）。
- 在代码中需要定位项目内资源时，应基于 `__file__`（如 `Path(__file__).resolve()`）或工作目录相对路径动态解析，不得写死本机路径。

## 7. Git 提交规范

- 每次修改完代码并验证通过后，主动执行 `git add` 与 `git commit` 提交本次修改，无需等待用户再次提醒。
- 本项目的所有 Git commit 信息必须使用**中文**编写。
- 推荐采用 Conventional Commits 风格：`<type>(<scope>): <中文简述>`，例如：
  - `feat(strategy): 新增 1H 关键区共振合并逻辑`
  - `fix(backtest): 修复跨日熔断状态未重置的问题`
  - `docs(mvp): 更新架构设计蓝图`
