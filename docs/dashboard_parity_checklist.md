# Quant Engine Studio 工作台功能对齐总清单

> 本文档记录新版响应式工作台（`dashboard_web/`：Vite + React + TypeScript + Tailwind CSS + PWA）与旧版原生 JS 工作台（`src/quant_engine/dashboard/static/`，保留于 `/legacy`）的 100% 功能对齐验收状态与旧版缺陷修复记录。

## 1. 全局 App Shell、鉴权与基础设施

| 模块 / 能力 | 旧版位置 | 新版位置 | 状态 |
|---|---|---|---|
| 双产品线切换（PA / EC）与最近视图记忆 | `index.html` + `main.js` | `dashboard_web/src/components/Topbar.tsx` + `src/lib/stores.ts` | [x] |
| 桌面侧栏折叠 / 平板窄侧栏 / 手机底部 Tab +「更多」 | `index.html` + `workbench.css` | `src/components/Nav.tsx` + `src/styles/mobile.css` | [x] |
| 四枚状态胶囊（任务 / PA 实盘 / EC 实盘 / 网络）+ 10s 心跳 | `main.js` + `jobs.js` + `view_ops.js` + `view_event_ops.js` | `src/components/Topbar.tsx` + `src/lib/queries.ts`（手机端收口至 `StatusSheet`） | [x] |
| 深色 / 浅色 / 跟随系统主题 + K 线调色板联动 | `theme.js` + `tokens.css` | `src/lib/theme.ts` + `src/styles/tokens.css` | [x] |
| 复制当前视图等效 CLI（支持非 HTTPS 内网回退） | `jobs.js` | `src/lib/stores.ts` + `src/lib/format.ts` | [x] |
| 后台任务抽屉与 SSE 日志流（`GET /api/jobs`、`/stream`、`/cancel`） | `jobs.js` | `src/lib/jobs.ts` + `src/components/JobsDrawer.tsx`（手机端全屏 Sheet） | [x] |
| 全链路网络体检弹窗（`POST /api/network/check`）与启动前体检横幅 | `network_check.js` | `src/components/Network.tsx`（手机端底部 Sheet） | [x] |
| 视图保活（切换不丢表单与图表）与激活钩子 | `main.js` | `src/App.tsx` + `src/components/viewActive.ts` | [x] |
| 响应式表格（桌面可排序表格 ↔ 手机卡片自动切换） | 无（纯横向滚动） | `src/components/DataTable.tsx` | [x] |
| 内网访问令牌守卫（`--host` 非回环强校验、`QE_DASHBOARD_TOKEN`、Cookie/Bearer 登录页） | 无 | `src/quant_engine/dashboard/auth.py` + `scripts/run_dashboard.py` + `src/components/Auth.tsx` | [x] |
| SPA 托管、深链接回退与旧版 `/legacy` 并存回退 | `app.py` | `src/quant_engine/dashboard/app.py` + `scripts/build_dashboard.py` | [x] |
| PWA 应用壳（API/SSE 强制走网络不缓存） | 无 | `dashboard_web/vite.config.ts` | [x] |

## 2. 8 大业务视图对齐子清单

| 产品线 | 视图 | 路由 | 详细核对清单（含旧版缺陷修复记录） | 状态 |
|---|---|---|---|---|
| **PA 永续** | 图表复盘 | `/pa/chart` | [chart.md](dashboard_parity/chart.md) | [x] |
| **PA 永续** | 回测实验台 | `/pa/backtest` | [backtest.md](dashboard_parity/backtest.md) | [x] |
| **PA 永续** | 自动演进 | `/pa/evolution` | [evolution.md](dashboard_parity/evolution.md) | [x] |
| **PA 永续** | 模拟盘与运维 | `/pa/ops` | [ops.md](dashboard_parity/ops.md) | [x] |
| **EC 事件** | 事件复盘 | `/ec/review` | [ec-review.md](dashboard_parity/ec-review.md) | [x] |
| **EC 事件** | 双周期回测 | `/ec/backtest` | [ec-backtest.md](dashboard_parity/ec-backtest.md) | [x] |
| **EC 事件** | WFO 演进 | `/ec/evolution` | [ec-evolution.md](dashboard_parity/ec-evolution.md) | [x] |
| **EC 事件** | Gate 运维与实盘 | `/ec/ops` | [ec-ops.md](dashboard_parity/ec-ops.md) | [x] |

## 3. 后端 API 与 SSE 全覆盖验证

- PA 读接口：`/api/runs`、`/api/runs/{id}/detail`、`/api/env/{mode}/detail`、`/api/experiments`、`/api/param-versions`、`/api/workbench/meta` —— 均已接入。
- PA 写与流接口：`/api/jobs/{backtest,evolution,data-sync,smoke-test}`、`/api/jobs`、`/api/jobs/{id}`、`/api/jobs/{id}/cancel`、`/api/jobs/{id}/stream`、`/api/param-versions/{id}/status`、`/api/network/check`、`/api/live/{status,start,stop}`、`/api/live/logs/stream` —— 均已接入。
- EC 读接口：`/api/event/meta`、`/api/event/runs`、`/api/event/runs/{id}/detail`、`/api/event/env/{mode}/detail`、`/api/event/bars`、`/api/event/experiments`（**旧版遗漏，新版补齐**）、`/api/event/param-versions` —— 均已接入。
- EC 写与流接口：`/api/event/jobs/{backtest,data-sync,evolution,connectivity}`、`/api/event/param-versions/{id}/status`、`/api/event/live/{status,start,stop}`、`/api/event/live/logs/stream` —— 均已接入。
- 新增鉴权接口：`/api/auth/{status,login,logout}` —— 已接入并覆写 pytest 回归测试。
