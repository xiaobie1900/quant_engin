# Quant Engine Studio（本地量化工作台）— 明暗双主题重构与全命令 Web 化架构规格书

> [!NOTE]
> 本文档为经评审定稿的执行蓝图，目标是：① 将原有单一暗色复盘看板重构为**主流专业金融终端风格（TradingView Pro × Linear 质感）且支持明/暗双主题无缝切换**；② 将 [runbook.md](file:///e:/Files/quant/quant_engine/docs/mvp/runbook.md) 中的实用量化与运维工作流完整集成到网页端，升级为一站式 **本地量化工作台（Quant Engine Studio）**。
> 新会话可直接读取本文档并按 **Step 1 → Step 2 → Step 3 → Step 4** 顺序分步落地。

---

## 0. 已确认核心架构决策（Locked Decisions）

| 决策项 | 定稿结论 |
| :--- | :--- |
| **前端技术栈** | **零构建模块化原生 ES Modules + CSS Design Tokens**（拆分为独立 `.css` / `.js` 模块静态托管于 FastAPI，无需 Node.js / npm 编译打包，纯 Python 一键秒开、100% 离线可用） |
| **站点命名与主题** | 正式命名为 **`Quant Engine Studio`（本地量化工作台）**；首次打开默认采用调校后的 **Obsidian Pro 深色主题**，右上角提供 **🌙 深色 / ☀️ 浅色 / 🖥️ 跟随系统** 一键切换（`localStorage` 记忆，并实时同步 `lightweight-charts` 画布配色） |
| **Web 集成功能边界** | 集成 **5 大实用模块**：① 历史回测与同场 A/B 对比、② 自动化策略演进与参数版本审批、③ 本地 Parquet 行情缓存同步、④ 模拟盘 API 5 步冒烟测试、⑤ 模拟盘实时引擎（含 `--dry-run`）网页启停与实时日志流（**不集成**开发期 `pytest` 单测按钮，第 4 张运维卡专注环境与风控配置脱敏检视） |
| **向后兼容性** | `create_app(db_paths, app_config=None)` 保持原有签名与既有只读 API 100% 兼容，确保现有测试套件零破坏通过 |

---

## 1. 主流明/暗双主题视觉设计系统（Design System）

告别原看板发灰发闷的早期 GitHub 配色与粗糙原生控件，参考 **TradingView Pro + Linear / Vercel Geist** 构建双主题 Token 体系：

### 1.1 双主题核心色板（`static/css/tokens.css`）

| 视觉层级 | CSS Token | 🌙 深色主题（Obsidian Pro Dark，默认） | ☀️ 浅色主题（Crisp Studio Light） | 用途说明 |
| :--- | :--- | :--- | :--- | :--- |
| **底层画布** | `--bg-canvas` | `#090b10`（深邃黑曜石蓝黑） | `#f8fafc`（清爽冷灰白 Slate-50） | 页面底色，拉开卡片层次 |
| **主面板/卡片** | `--bg-surface` | `#11151f` | `#ffffff` | 图表容器、表单卡片、表格主背景 |
| **悬浮/次级区** | `--bg-elevated` | `#171c29` | `#f1f5f9` | 表头、输入框底色、右侧理由卡片 |
| **交互悬停态** | `--bg-hover` | `#1e2536` | `#e2e8f080` | 表格行悬停、按钮次级悬停 |
| **微边框** | `--border-subtle` | `rgba(148, 163, 184, 0.12)` | `#e2e8f0` | 1px 弱对比细腻分割线，消除“格子感” |
| **主文字** | `--text-primary` | `#f1f5f9` | `#0f172a` | 标题、核心指标数值 |
| **次级文字** | `--text-secondary` | `#8b95a5` | `#64748b` | 字段标签、表头、辅助说明 |
| **品牌强调色** | `--accent` | `#3b82f6`（TradingView 电光蓝） | `#2563eb`（皇家蓝） | 激活态导航、主操作按钮、选中态 |
| **多头 / 盈利色** | `--bull-green` | `#089981`（TV 经典青翠绿） | `#089981` | 阳线、做多标签、正收益（耐看不刺眼） |
| **空头 / 亏损色** | `--bear-red` | `#f23645`（TV 经典珊瑚红） | `#e11d48` | 阴线、做空标签、负收益、阻力带 |
| **预警 / 模拟盘** | `--warn-amber` | `#f59e0b` | `#d97706` | 模拟盘状态、运行中呼吸灯、闸门提示 |

### 1.2 专业金融排版与图表联动规范
- **等宽对齐数字**：所有价格、盈亏、R 倍数、胜率、订单号与时间戳统一采用 `"JetBrains Mono", "Cascadia Mono", Consolas, monospace` 并强制开启 `font-variant-numeric: tabular-nums`，确保表格小数点严格垂直对齐。
- **K 线图无缝换肤**：切换主题时动态更新 `document.documentElement.dataset.theme`，并即时调用 `chart.applyOptions(...)` 与 `candleSeries.applyOptions(...)` 同步更新 K 线背景、网格线、坐标轴边框、十字准星与红绿蜡烛配色，无需刷新页面或重拉数据。

---

## 2. 整体信息架构与页面布局设计

采用现代桌面级工作台经典的 **「左侧窄导航栏 + 顶部全局状态栏 + 自适应主工作区 + 底部可折叠实时任务终端」** 布局：

```mermaid
flowchart TB
    TopBar["顶部全局栏: Brand (Quant Engine Studio) | 后台任务状态胶囊 | 模拟盘在线呼吸灯 | 等效 CLI 复制 | 🌙/☀️/🖥️ 主题切换"]

    subgraph MainViewport["主视口 (100vh 自适应布局)"]
        Sidebar["左侧导航栏 (可折叠)<br/>1. 📈 图表复盘<br/>2. 🧪 回测实验台<br/>3. 🧬 自动演进<br/>4. ⚡ 模拟盘与运维"]
        Workspace["主工作区 (4 大功能视图无刷新切换)"]
    end

    BottomDrawer["底部可折叠任务与实时日志抽屉 (SSE 实时进度与输出流 | 历史任务记录 | 终止任务)"]

    TopBar --> MainViewport
    Sidebar --- Workspace
    MainViewport --> BottomDrawer
```

### 2.1 四大核心视图交互规格

#### 视图 1：📈 图表复盘（Chart & Audit）
- **紧凑控制栏**：环境分段胶囊（全部 / 回测 / 模拟盘 / 实盘）+ 运行记录下拉选择 + 币种切换 + 周期胶囊（`5m` / `15m` / `1H` / `4H`）+ 图层开关（1H KeyZones 价格带、入场/止损/止盈线、被拒信号）+ 图表一键全屏。
- **KPI 概览卡片带**：净盈亏（USDT & 收益率%）、闭环交易笔数、胜率、实现 R 均值、MFE / MAE 均值、信号审批通过率。
- **可拖拽比例主分栏（Resizable Split Pane）**：
  - 左侧自适应高度 K 线主图（彻底移除旧版死板的 `500px` 固定高度）；
  - 右侧 **结构化决策检查器（Inspector）**：以语义化卡片清晰展示策略与周期、信号评分、`DecisionRationale` 中文开仓理由、止损/止盈规划依据、平仓原因与 1H KeyZones 快照列表；
  - 底部多标签审计表（已平仓交易 / 信号审计 / 委托单 / 演进实验记录，支持列排序与关键字快速过滤）。

#### 视图 2：🧪 回测实验台（Backtest Lab）— 可视化封装 `run_backtest.py`
- **左栏参数表单**：
  - **运行模式**：`单策略回测` vs `同场 A/B 对比 (--compare)`；
  - **策略选择**：`pa_v2`（默认）、`pa_v1_mvp`（A/B 模式下多选）；
  - **交易对多选**：从配置动态加载（默认勾选 `BTCUSDT`、`ETHUSDT`）；
  - **周期对配置**：`exec_tf`（`5m`/`15m`/`30m`/`1h`）× `ctx_tf`（`1h`/`4h`/`1d`），提供 `15m+1h`、`15m+4h`、`5m+1h` 一键快捷预设；
  - **行情数据策略**：`使用本地缓存（离线秒跑）` / `增量补齐最新 K 线 (--update)` / `全量重拉最近 N 天 (--refresh --days)`；
  - **落盘开关**：是否写入 `backtest.db`（默认开启）；
  - **等效命令透明预览**：底部实时生成对应的 `python scripts/run_backtest.py ...` 命令支持一键复制，点击 **「开始运行回测」** 提交后台异步执行。
- **右栏回测报告面板**：
  - **IS (70%) vs OOS (30%) 双栏对比指标大卡**（期末权益、收益率%、交易笔数、胜率、`Exp(R)`、`MaxDD(R)`、`MFE 捕获率`）；
  - A/B 对比模式下置顶渲染 **多策略同场对比汇总表**（高亮占优项）；
  - **分场景（Scenario）绩效明细表** + **平仓原因（`close_reason`）归因表** + **风控拒单原因分布条**；
  - 每个生成的 `run_id` 旁附带 **「📈 打开图表深度复盘」** 按钮，点击一键切换到视图 1 并自动加载对应 K 线与买卖点。

#### 视图 3：🧬 自动演进中心（Evolution Studio）— 可视化封装 `run_evolution.py`
- **左栏参数表单**：交易对、目标策略（`pa_v2`）、市场背景切片模式（`RECENT_ADAPTIVE` 近期自适应 / `REGIME_BALANCED` 跨行情均衡 / `CUSTOM_SLICE`）、回溯天数 `days`、Stage 1 消融周期池多选（`5m+1h`、`15m+1h`、`15m+4h`）、Stage 2 Optuna `n_trials`、WFO `n_folds`、多进程数 `workers`、晋升闸门最小交易笔数 `min_oos_trades`、落盘 `top_k`。
- **右栏演进结果与版本审批面板**：
  - **市场背景分布条**（可视化展示 `TREND_UP` / `TREND_DOWN` / `HIGH_VOL_RANGE` / `LOW_VOL_CHOP` 权重占比）；
  - **Stage 1 周期与模块消融排行榜**；
  - **Stage 2 Optuna WFO 候选榜单 + 4 道防过拟合晋升闸门逐项体检卡**（展示每道检查 `OK` / `FAIL` 明细，以及一键跳转查看已落盘 Top-K `run_id` 的 K 线图）；
  - **参数版本库（`param_versions`）人工审批台**：查看 `SHADOW` 候选参数快照，支持网页端一键 **「批准晋升为 ACTIVE」** 或 **「归档」**。

#### 视图 4：⚡ 模拟盘与运维（Live & Ops Center）— 2×2 实用运维矩阵
1. **📦 本地 Parquet 行情缓存管理**：展示各币种本地缓存状态（K 线总根数、起止 UTC 时间、距今滞后时长），提供单币种或全量一键 **「增量同步 (`--update`)」** 与 **「强制重拉 (`--refresh`)」**。
2. **🩺 模拟盘 API 冒烟测试（`smoke_demo_order`）**：一键执行 5 步真实模拟盘连通性验证（① 鉴权与权益查询 → ② 持仓/挂单查询 → ③ 挂 90% 现价安全限价单 → ④ `openOrders` 核验 → ⑤ 自动撤单），分步高亮展示耗时、账户余额与回执单号。
3. **📡 模拟盘实时引擎控制台（`run_live_demo`）**：选择模式（`Dry-Run 仅监听主网行情不发单` vs `正式连接模拟盘发单`）、预热 K 线根数 `warmup_bars`、策略与周期对；网页一键 **启动 / 停止** 后台实时引擎守护进程，内嵌实时滚动日志窗口，并支持一键跳转到当前活跃 `DEMO` 会话查看实时 K 线与委托记录。
4. **🛡️ 环境与风控配置检视（只读安全面板）**：展示当前生效的代理开关与地址、币安模拟盘/主网模式、API Key 与通知渠道就绪状态（**严格脱敏，仅显示 `已配置 (尾号 ****xxxx)` 或 `未配置`，绝不下发任何明文密钥**），以及当前 6 道组合风控核心参数表。

---

## 3. 后端异步任务与 API 架构规格

### 3.1 安全与并发设计准则
1. **强类型参数校验（零命令注入风险）**：所有写操作/任务接口均通过 Pydantic Schema 校验枚举、数值边界与交易对白名单，绝不接收或执行前端传入的原始命令行字符串。
2. **后台非阻塞执行 + SSE 实时流**：耗时任务（回测拉取数据、Optuna 多进程演进、冒烟测试）统一交由 `WorkbenchTaskManager` 在后台工作线程/进程执行，接口立即返回 `job_id`，前端通过 **Server-Sent Events (`GET /api/jobs/{job_id}/stream`)** 实时订阅进度与日志输出。
3. **SQLite WAL 连接隔离**：每个后台任务在运行期独立创建并关闭自身的 `SQLiteStore` 实例（WAL 模式），不复用 FastAPI Web 读线程连接，彻底避免跨线程 SQLite 游标冲突与锁竞争。
4. **守护子进程生命周期托管**：模拟盘实时引擎通过 `LiveDaemonController` 以受控子进程（`subprocess.Popen([sys.executable, "scripts/run_live_demo.py", ...])`）启动，捕获 stdout/stderr 至内存环形缓冲区供前端流式读取，并在 FastAPI `lifespan` 关闭时自动优雅终止子进程，防止残留僵尸进程。

### 3.2 模块与文件改造清单

#### 后端层（`src/quant_engine/dashboard/`、`storage/`、`scripts/`）
- `[NEW]` `src/quant_engine/dashboard/schemas.py`：定义 `BacktestJobRequest`、`EvolutionJobRequest`、`DataSyncRequest`、`SmokeTestRequest`、`LiveDaemonStartRequest`、`ParamVersionStatusRequest`、`JobSnapshot`。
- `[NEW]` `src/quant_engine/dashboard/tasks.py`：实现 `WorkbenchTaskManager`（一次性后台任务管理、Parquet 写入互斥锁、SSE 事件分发器、结构化结果序列化）与 `LiveDaemonController`（模拟盘守护进程启停与环形日志流）。
- `[MODIFY]` `src/quant_engine/storage/sqlite_store.py`：新增 `update_param_version_status(version_id: str, status: str, notes: str | None = None) -> bool`。
- `[MODIFY]` `src/quant_engine/dashboard/app.py`：
  - 扩展 `create_app(db_paths, app_config: AppConfig | None = None)`（`app_config` 默认为 `AppConfig()` 以保持旧单测 100% 兼容）；
  - 保留 `/api/runs`、`/api/runs/{run_id}/detail`、`/api/experiments`、`/api/param-versions`；
  - 新增工作台路由：
    - `GET /api/workbench/meta`（可用策略、标的、周期、Parquet 缓存摘要、脱敏环境与风控配置）
    - `POST /api/jobs/backtest`
    - `POST /api/jobs/evolution`
    - `POST /api/jobs/data-sync`
    - `POST /api/jobs/smoke-test`
    - `GET /api/jobs`、`GET /api/jobs/{job_id}`、`GET /api/jobs/{job_id}/stream`（SSE）
    - `POST /api/param-versions/{version_id}/status`
    - `GET /api/live/status`、`POST /api/live/start`、`POST /api/live/stop`、`GET /api/live/logs/stream`（SSE）
- `[MODIFY]` `scripts/run_dashboard.py`：将 `cfg` 传入 `create_app(db_paths, app_config=cfg)`。
- `[MODIFY]` `scripts/run_live_demo.py`：扩展支持 `--strategy`、`--exec-tf`、`--ctx-tf` CLI 参数，使模拟盘也能在网页端灵活选用 `pa_v2` 与 `15m+1h` 等周期。

#### 前端层（`src/quant_engine/dashboard/static/` — 零构建原生 ES Modules）
- `[MODIFY]` `src/quant_engine/dashboard/static/index.html`：重构为 `Quant Engine Studio` 现代化骨架（TopBar + Sidebar + 4 视图容器 + 底部日志抽屉）。
- `[NEW]` `src/quant_engine/dashboard/static/css/tokens.css`：Obsidian Pro Dark 与 Crisp Studio Light 双主题 CSS 变量。
- `[NEW]` `src/quant_engine/dashboard/static/css/workbench.css`：整体布局、卡片、分段胶囊、表单控件、金融表格、可拖拽分栏条、日志抽屉与微动效样式。
- `[NEW]` `src/quant_engine/dashboard/static/js/theme.js`：主题状态管理、`localStorage` 持久化、系统主题监听与 K 线图配色配置生成器。
- `[NEW]` `src/quant_engine/dashboard/static/js/jobs.js`：API 客户端封装、SSE 实时任务流订阅、顶部任务状态胶囊、底部终端抽屉与 Toast 提示。
- `[NEW]` `src/quant_engine/dashboard/static/js/view_chart.js`：图表复盘视图（动态换肤、可拖拽尺寸、1H KeyZone 渲染、中文理由卡片、排序与搜索表格）。
- `[NEW]` `src/quant_engine/dashboard/static/js/view_backtest.js`：回测实验台视图（参数表单、CLI 命令预览复制、IS/OOS 指标卡、A/B 对比表、场景与 `close_reason` 归因表、一键跳看图）。
- `[NEW]` `src/quant_engine/dashboard/static/js/view_evolution.js`：自动演进中心视图（演进配置、背景分布条、Stage 1/2 榜单、4 道闸门体检卡、参数版本审批操作）。
- `[NEW]` `src/quant_engine/dashboard/static/js/view_ops.js`：模拟盘与运维视图（Parquet 缓存管理、5 步冒烟测试流水灯、模拟盘守护进程控制台、脱敏环境与风控配置卡片）。
- `[NEW]` `src/quant_engine/dashboard/static/js/main.js`：视图路由切换与跨视图上下文跳转联动。

#### 文档同步
- `[MODIFY]` `docs/mvp/runbook.md`：更新本地量化工作台功能说明及 `run_live_demo.py` 新增参数文档。

---

## 4. 分步实施里程碑与验收标准

1. **Step 1 — 后端工作台 API 与异步任务引擎**：完成 `schemas.py`、`tasks.py`、`sqlite_store.py` 版本状态更新、`app.py` 新路由与 `run_live_demo.py` 参数扩展，编写并通过 `tests/test_workbench_api.py`。
2. **Step 2 — 双主题设计系统与工作台外壳 + 图表复盘升级**：落地 `tokens.css`、`workbench.css`、`theme.js`、`jobs.js`、`index.html` 与 `view_chart.js`，实现 Obsidian Dark / Crisp Light 一键丝滑切换与 K 线图联动重绘。
3. **Step 3 — 回测实验台、自动演进中心与模拟盘运维视图**：完成 `view_backtest.js`、`view_evolution.js`、`view_ops.js`、`main.js`，打通表单提交 → SSE 实时进度 → 结构化报表展示 → 一键跳入图表复盘全闭环。
4. **Step 4 — 全量回归测试、真实服务联调与 `runbook.md` 更新**：
   - 执行 `.\.venv\Scripts\pytest.exe -v` 确保新老单测 100% 通过；
   - 启动 `run_dashboard.py` 实测接口响应、明暗主题、回测/演进任务与静态资源加载；
   - 同步更新 [runbook.md](file:///e:/Files/quant/quant_engine/docs/mvp/runbook.md)。

### 新会话一键启动话术
> 请先阅读 `docs/mvp/runbook.md` 和 `docs/phase2/quant_workbench_architecture.md`，然后按规格书的 **Step 1 → Step 2 → Step 3 → Step 4** 顺序完整落地「Quant Engine Studio（本地量化工作台）」的双主题视觉重构与全命令 Web 化集成，并完成测试验证与文档同步。
