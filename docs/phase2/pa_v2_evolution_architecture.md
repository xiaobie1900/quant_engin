# Quant Engine Phase 2 — PA v2 策略体系重构与自动化演进架构规格书

> [!NOTE]
> 本文档为经架构评审定稿的 Phase 2 执行蓝图，严格延续 [architecture_handoff.md](file:///e:/Files/quant/quant_engine/docs/mvp/architecture_handoff.md) 中的 **ADR-01 ~ ADR-06**（六边形分层、零系统时钟、增量滑窗、`Decimal` 定点精度、三库物理隔离、NautilusTrader 平滑迁移）。
> 新会话可直接读取本文档并按 **Phase A → Phase B → Phase C → Phase D** 顺序分步落地。

---

## 0. 已确认核心架构决策（Locked Decisions）

| 决策项 | 定稿结论 |
| :--- | :--- |
| **演进上线权限** | **半自动灰度闭环**：退化告警 → 自动执行 WFO 演进并通过防过拟合晋升闸门 → 推送飞书/TG 对比报告 → 自动进入模拟盘 Shadow 验证 → **实盘必须经人工一键审批切换** |
| **首期周期池** | 首期聚焦 `BTCUSDT` / `ETHUSDT`，重点消融与演进 **`5m+1h`**、**`15m+1h`**、**`15m+4h`** 三组周期对（暂不纳入 `1h+4h`）；底层合成器仍支持任意合法周期扩展 |
| **自动化寻优依赖** | 引入轻量级 **`optuna`**（TPE 贝叶斯采样 + 剪枝，纯 Python 零集群依赖，适配本地 Windows 开发机与未来海外轻量 VPS） |
| **策略并存策略** | 完整保留现有 MVP 策略并注册为 **`pa_v1_mvp`**（零破坏、保留现有 20 项单测与基线对比），全新实现模块化 **`pa_v2`**，回测/模拟盘可通过 `--strategy` 自由切换或 `--compare` 同场 A/B 对比 |

---

## 1. 现有 MVP PA 策略（`pa_v1_mvp`）根因诊断

结合代码审查与此前 90 天真实回测结果（`TREND_PULLBACK` OOS `AvgMFE` 达 `+1.39R ~ +1.46R`，但净期望为负），`pa_v1_mvp` 存在 **5 处核心短板**：

| 维度 | 现有代码位置 | 现状问题 | 对实盘/回测期望的影响 |
| :--- | :--- | :--- | :--- |
| **1. PA 理论建模过浅** | `htf_context.py`<br>`trend_pullback.py`<br>`breakout_ail.py` | 趋势仅凭 `abs(close - ema20_1h) >= 0.35 * ATR` 判定，无 **HH/HL 结构（BOS/CHoCH）**；回调仅看 2 根 K 线吞没，无 **H2/L2 二次入场** 与 **信号 K 质量过滤**；`BREAKOUT_AIL` 在两根大实体后直接市价追单 | 频繁在震荡中段开单、在衰竭高潮（Climax）处追高被套，胜率偏低 |
| **2. 出场机制严重磨损利润** | `oms/position_sm.py` L235-360 | ① `trail_trigger_r=1.0` 时用 **`MARKET` 单**平半仓（哪怕盘中冲到 1R 收盘回落到 0.3R 也会市价平掉且吃 Taker 费率）；② `PremiseInvalidation` 前 4 根只要单根实体 `> 70%` 收在成本下就市价强平；③ `trail_lookback_bars=3` 过紧追踪 | 真实浮盈 `+1.4R` 被提前砍死在 `+0.2R ~ +0.5R`，盈亏比严重塌陷 |
| **3. 5m 摩擦成本吞噬过大** | `paper_executor.py`<br>`config.py` | 固定 `5m + 1H`；全链路 `STOP_MARKET` + `MARKET`（双边 Taker `0.10%` + 滑点 `0.04%` = `0.14%`），而 5m 止损常仅 `0.30%~0.45%` | 仅交易摩擦就吞掉 **30%~45% 的 1R**，策略极难维持正期望 |
| **4. 周期与标的硬编码** | `enums.py`、`resampler.py`、`htf_context.py`、`position_sm.py` | `Timeframe` 仅有 `5m/1h`；方法名硬编码 `on_5m_bar`/`on_1h_bar`；缺少资产类别分层与策略注册表 | 无法灵活切换 `15m+1h`/`15m+4h` 等周期，无法并存多套策略与跨资产参数 |
| **5. 缺少决策理由与演进闭环** | `models.py`、`sqlite_store.py`、`runner.py` | `TradePlan.notes` 为空，订单无理由标注；无市场背景筛选、无自动寻优与防过拟合 WFO、无策略退化预警 | 复盘看不清“为什么开/止损/止盈”，调参依赖手动盲试 |

---

## 2. `PA_V2` 价格行为策略核心架构

`PA_V2` 融合 **Al Brooks（市场周期 + H2/L2 二次入场 + 信号 K 质量）**、**Bob Volman（蓄势突破回踩 Build-up & PB）** 与 **结构派 PA（Market Structure BOS/CHoCH + 流动性扫荡 Sweep + S/R Flip）**，拆解为 **5 层可量化、可独立开关消融的纯领域引擎**：

```mermaid
flowchart TB
    BASE["单源基础 K 线流 (1m / 5m)"] --> RES["通用多周期合成器 MultiTimeframeResampler<br/>(严格闭合合成任意 ExecTF + ContextTF)"]
    RES --> L1["L1 市场结构与周期引擎 (ContextEngine)<br/>HH/HL/LH/LL + BOS/CHoCH + 4态市场周期 + KeyZone(含新鲜度/Flip)"]
    RES --> L2["L2 可插拔 PA Setup 检测器<br/>A: H2/L2 二次回调 | B: 突破回踩 | C: 假突破扫荡 | D: MTR 趋势反转"]
    L1 --> L2
    L2 --> L3["L3 信号 K 质量评分器 (SignalBarScorer)<br/>CLV收盘位置 / 实体比 / 影线拒绝比 / ATR区间(防噪音&防Climax)"]
    L3 --> L4["L4 开仓/止损/止盈规划器 (PlanBuilder)<br/>结构止损 + 摩擦占比门控 + AB=CD/KeyZone目标 + 挂单模式选择"]
    L4 --> RAT["L5 决策理由标注器 (DecisionRationale)<br/>信号理由 + 止损/止盈理由 + 订单级因果标签 -> 全链路落盘"]
    RAT --> GATE["PortfolioRiskGate (6道风控+摩擦占比) -> PositionManager (结构追踪/真实LIMIT分批)"]
```

### 2.1 L1：大周期市场结构与 4 态周期分类（`ContextEngine`）
1. **客观波段结构追踪（`StructureTracker`）**：在 `ContextTF`（如 `1H` / `4H`）上用无未来函数滞后分形识别 Swing High / Swing Low，输出结构状态：
   - `BULL_STRUCTURE`（连续 `HH + HL` 或向上 `BOS`）；
   - `BEAR_STRUCTURE`（连续 `LH + LL` 或向下 `BOS`）；
   - `TRANSITION_CHOCH`（跌破前 `HL` 或突破前 `LH`，结构反转初期）；
   - `RANGE_BOUND`（高低点交错，无明显方向推动）。
2. **4 态市场周期（Al Brooks Market Cycle）**：
   - `STRONG_TREND`（窄通道/强突破：结构明确 + EMA20 斜率陡峭 + K 线重叠度低）；
   - `BROAD_CHANNEL`（宽通道趋势：结构明确 + 有规律深度回调，最适合 **H2/L2**）；
   - `TRADING_RANGE`（震荡区间：边界清晰，适合 **假突破扫荡**，严禁区间中轴开单）；
   - `CHOP_BARBWIRE`（铁丝网/极低波无序重叠：高比例十字星 + 极窄振幅 → **强制空仓**）。
3. **增强版 `KeyZoneRegistry`**：
   - 新增 **`freshness`（新鲜度/触碰衰减）**：关键带首次与二次回测最有效，触碰次数过多（如 `>= 4` 次）权重衰减；
   - 保留 `SwingZoneProvider`（含 **S/R Flip**）、`SessionLevelProvider`（PDH/PDL + 可选 PWH/PWL）、预留 `ManualZoneProvider`。

### 2.2 L2：4 大经典 PA Setup（均支持配置化独立开关与消融）

| Setup 代号 | PA 理论原型 | 适用市场周期 | 核心触发逻辑 |
| :--- | :--- | :--- | :--- |
| **`H2_L2_PULLBACK`** | Al Brooks **二次入场（High 2 / Low 2）** | `STRONG_TREND` / `BROAD_CHANNEL` | 顺 `ContextTF` 结构方向，在 `ExecTF` 上回调形成 **2 段推动（ABC）** 回踩至 `EMA20` 或 `S/R Flip` 支撑/阻力带；第二次尝试恢复趋势时出现合格反转信号 K（在 `STRONG_TREND` 下允许配置开启 `H1/L1` 首次回调） |
| **`BO_RETEST_FLIP`** | Bob Volman **蓄势突破 + 顶底转换回踩** | `STRONG_TREND` / `TRADING_RANGE` 边缘 | 价格有效实体突破 `ContextTF` KeyZone（非极端 Climax），**不追第一波**，等待回踩被突破的 KeyZone（已 Flip）且不跌回区间内，出现企稳信号 K |
| **`FAILED_BO_SWEEP`** | 区间边缘 **流动性扫荡 / 假突破收回** | `TRADING_RANGE` | 价格刺破区间边缘 KeyZone（或 PDH/PDL）扫荡止损后，在 1~2 根 K 线内迅速强势收回带内，形成长影线 Pin Bar 或强反向实体吞没；目标直指区间中轴或对侧边缘 |
| **`MTR_REVERSAL`** *(默认关闭，供消融验证)* | Al Brooks **主要趋势反转（MTR）** | `TRANSITION_CHOCH` | 趋势末端出现 3 推楔形/动能背离 + 首次有效破位（CHoCH）+ 二次测试前极值失败（形成 Lower High / Higher Low）后入场 |

### 2.3 L3：信号 K 质量评分器（`SignalBarScorer`）
每根触发开仓的 `ExecTF` 信号 K 必须通过硬门槛并输出 `0.0 ~ 1.0` 质量分（落盘供复盘统计）：
- **收盘位置（CLV）**：多头 `(close - low) / range >= min_clv`（如 `0.65`），空头 `(high - close) / range >= min_clv`；
- **强实体或强拒绝**：满足 `body / range >= 0.55`（强趋势 K）或 `reject_wick / range >= 0.50`（Pin Bar）；
- **防噪音与防 Climax**：`min_bar_atr <= bar.range / atr <= max_bar_atr`（如 `0.4 ~ 2.2`）。

### 2.4 L4：PA 开仓、止损与止盈机制
1. **开仓（Entry）**：
   - `STOP_CONFIRM`（`STOP_MARKET`）：信号 K 极值外 1 tick 挂突破单，带 `ttl_bars` 与 `cancel_if_price_breaks`；
   - `LIMIT_RETRACE`（`LIMIT`）：信号 K 实体 `50%` 回撤位或 KeyZone 边缘挂 **Maker 限价单**（费率 `0.02%` + 零滑点）；
   - 严禁在普通突破或震荡中盲目 `MARKET` 追单。
2. **结构止损（Stop Loss）**：
   - 置于信号 K 极值与最近回调 Swing 极值的更外侧 + `sl_buffer_atr * ATR` 缓冲；
   - `PortfolioRiskGate` 新增 **`max_fee_to_risk_ratio` 摩擦占比门控**（预估双边手续费+滑点占 1R 超过阈值如 `15%` 直接拒单并标注 `FEE_TO_RISK_TOO_HIGH`）。
3. **止盈与仓位管理（Take Profit & Management）**：
   - **结构目标位**：综合 **Measured Move（`AB=CD` 等距）**、**反向 `ContextTF` KeyZone 前置缓冲** 与 **最小盈亏比目标**；
   - **真实服务器端 `LIMIT` 分批止盈**：`PARTIAL_THEN_TRAIL` 模式下，入场成交后立刻在交易所挂出 `partial_qty` 的 **`LIMIT_TP` 单**（Maker 费率 + 零滑点），彻底替代 MVP 的收盘市价平仓；
   - **结构追踪止损（`STRUCTURE_TRAIL`）**：盈利达 `be_trigger_r`（如 `1.2R`）移至 `entry + fee_buffer` 保本；后续仅在形成**新的已确认 Swing Low/High** 时才上移服务器端止损单；
   - **升级版 `PremiseInvalidation`**：仅当出现**连续反向结构破坏**（有效跌破信号 K 起点或形成反向强突破结构）时才主动平仓，不再被单根正常回踩误杀。

---

## 3. 多周期解耦与信号/订单理由全链路落盘

### 3.1 通用多周期合成器（`MultiTimeframeResampler`）
- 扩展 `Timeframe` 枚举：`M1`, `M3`, `M5`, `M15`, `M30`, `H1`, `H4`, `D1`。
- 从单一基础 K 线源（`5m` 或 `1m`）按 UTC 整点严格闭合合成任意目标周期对（首期验证 `5m+1h`、`15m+1h`、`15m+4h`），保持 100% 防未来函数。
- 策略上下文与 OMS 去除 `5m`/`1h` 命名硬编码，统一为 `on_context_bar()` / `on_exec_bar()` / `on_bar()`。

### 3.2 决策理由全链路标注与落盘（`DecisionRationale`）

```python
@dataclass(frozen=True, slots=True)
class DecisionRationale:
    code: str                     # 机器可聚合编码，如 "H2_EMA_FLIP_LONG", "SL_SWING_BUFFER", "TRAIL_NEW_SWING_HL"
    summary: str                  # 人类可读中文说明，如 "1H多头宽通道，15m二次回调触及S/R Flip带，强阳PinBar CLV=0.82"
    tags: tuple[str, ...] = ()    # 规则标签，如 ("HTF_BULL_BOS", "H2_PULLBACK", "SR_FLIP_CONFLUENCE")
    evidence: dict[str, str] = field(default_factory=dict)  # 数值证据快照，如 {"clv": "0.82", "rr": "2.35", "fee_r": "0.08"}
```

- **`signals` 表**：新增 `strategy_id`, `strategy_version`, `timeframe_pair`, `signal_rationale_json`（含信号理由、入场/止损/止盈理由与信号评分）；
- **`orders` 表**：新增 `reason_code`, `reason_detail`（精确标注每笔开仓、初始止损、分批限价止盈、保本/结构移损、前提失效平仓、TTL 撤单的触发原因）；
- **`trades` 表**：新增 `strategy_id`, `strategy_version`, `timeframe_pair`, `entry_rationale_json`, `exit_rationale_json`, `fee_r_cost`；
- **`experiments` & `param_versions` 表**：记录每代演进实验的基因参数、训练背景窗口、IS/OOS 指标与晋升状态；
- **无损迁移**：`SQLiteStore._init_schema()` 通过 `PRAGMA table_info` 自动 `ALTER TABLE ADD COLUMN`，兼容现有 `backtest.db` / `demo.db`。

---

## 4. 多策略注册表与跨资产类别 3 层参数继承

### 4.1 策略注册表（`StrategyRegistry`）
- 统一 `StrategyEngineProtocol` 接口；
- 注册 `pa_v1_mvp`（原样封装保留）与 `pa_v2`（全新模块化引擎）；
- `scripts/run_backtest.py` 支持 `--strategy pa_v1_mvp | pa_v2`、`--exec-tf`、`--ctx-tf` 及 `--compare pa_v1_mvp pa_v2`（同数据集一键 A/B 对比 + `close_reason` 归因表）。

### 4.2 跨资产类别 3 层参数继承（Crypto → 美股 / 黄金 / 白银 / 石油）

```mermaid
flowchart LR
    G["Layer 0: Strategy Global Defaults<br/>(PA_V2 通用默认参数)"] --> AC["Layer 1: AssetClassProfile<br/>CRYPTO_PERP / US_EQUITY / PRECIOUS_METAL / ENERGY_FUTURES"]
    AC --> SYM["Layer 2: SymbolOverride<br/>BTCUSDT / ETHUSDT / NVDA / XAUUSD / CL"]
    SYM --> ACT["Layer 3: ActiveParamSnapshot<br/>(演进系统产出的带版本号参数包)"]
```

- 扩展 `InstrumentSpec`：`asset_class`、`session_calendar`（`CRYPTO_24X7` / `US_RTH` / `COMEX_GLOBEX` / `CN_A_SHARE`）、`fee_profile`（Maker/Taker + 资金费率 Funding，或按股/按手佣金 + 点差）、`overnight_gap_policy`（为 Phase 3 NautilusTrader + IBKR / 复星做好端口冗余）。
- 首期落盘完整 `CRYPTO_PERP` + `BTCUSDT` / `ETHUSDT` 配置，其余资产类别保留标准接口与配置模板。

---

## 5. 市场背景筛选、自动化演进与退化监控闭环

```mermaid
flowchart TB
    DATA["Parquet 历史库 (--update 增量同步)"] --> CUR["1. 市场背景筛选器 (DatasetCurator)<br/>滚动窗口打标: 趋势/震荡/高波/低波 + 近期加权切片"]
    CUR --> EVO["2. 自动化演进引擎 (EvolutionEngine)<br/>Stage1 周期与模块消融 -> Stage2 Optuna(TPE) + 多进程WFO"]
    EVO --> GATE["3. 防过拟合晋升闸门 (PromotionGate)<br/>OOS期望 / OOS-IS衰减比 / 参数高原稳定性 / MonteCarlo回撤"]
    GATE -- "达标候选" --> SHADOW["4. 影子模拟盘验证 (Shadow Paper / Demo)<br/>与当前线上版本并行记录，验证实盘一致性"]
    SHADOW -- "人工一键审批晋升" --> PROD["5. 生产/模拟盘运行 (ActiveParamSnapshot)"]
    PROD --> MON["6. 策略健康与退化监控 (DriftMonitor)<br/>滚动期望R / CUSUM漂移 / MFE捕获率 / Regime偏移"]
    MON -- "YELLOW/RED 退化告警" --> NOTIFY["飞书/TG 诊断告警 + 自动触发新一轮 EvolutionJob"]
    NOTIFY -.-> CUR
```

### 5.1 回测 K 线背景筛选（`DatasetCurator`）
- 按滚动窗口（7 天 / 14 天）自动计算趋势度、波动率与 K 线重叠度，打标为 `TREND_UP` / `TREND_DOWN` / `HIGH_VOL_RANGE` / `LOW_VOL_CHOP`；
- 支持 3 种模式：
  1. `RECENT_ADAPTIVE`（默认）：贴近近期市场（如近 60~120 天），目标函数对近期折赋予更高时间衰减权重；
  2. `REGIME_BALANCED`：近期主背景（60%）+ 历史代表性反向/极端行情（40%）压力组合；
  3. `CUSTOM_SLICE`：指定起止日期或特定行情标签。

### 5.2 自动化演进引擎（`EvolutionEngine` — Optuna + WFO + 多进程）
- **高速内存评估（`fast_eval=True`）**：搜索期间跳过 SQLite 逐条写入，基于只读内存 `Bar` 列表 + `ProcessPoolExecutor` 多核并行；仅对 Top-K 优胜候选全量落盘至 `backtest.db` 供看板复盘。
- **两阶段演进**：
  - **Stage 1（消融筛选）**：在 `5m+1h`、`15m+1h`、`15m+4h` 与 4 个 Setup 开关组合上做结构消融，淘汰负期望组合；
  - **Stage 2（Optuna TPE + Rolling WFO）**：仅对 **6~10 个高杠杆核心参数** 做滚动前进验证（如 45 天 IS + 15 天 OOS，滚动 3~5 折），严防维度灾难。
- **4 道防过拟合晋升闸门（`PromotionGate`）**：
  1. OOS 有效闭环交易 `>= min_trades`（如 `>= 25` 笔）；
  2. OOS 净期望 `> 0` 且 **OOS / IS 衰减比 `>= 0.60`**；
  3. **参数高原检验（Plateau Stability）**：各参数 `±10%` 微扰后期望降幅不得超过 `30%`（淘汰过拟合尖峰）；
  4. **Monte Carlo 回撤检验**：1000 次交易序列重排后 95% 分位最大回撤不超红线。

### 5.3 策略退化监控（`DriftMonitor`）
- 基于滚动最近 `N=20~30` 笔闭环交易与近期行情 Regime 分布，监控：
  - 期望漂移（CUSUM / Page-Hinkley 检验）；
  - MFE 捕获率退化（`avg(realized_r / mfe_r)` 异常下降）；
  - 回撤逼近历史上限（`>= 75%`）与 Regime Shift；
- 分级响应：`GREEN`（正常）→ `YELLOW`（飞书/TG 推送按 Setup & `close_reason` 的诊断报告）→ `RED`（高优告警 + 自动触发后台 `EvolutionJob` 生成新候选参数包与对比报告，推送审批并先入模拟盘 Shadow 验证）。
- **依赖提示**：实盘/模拟盘退化监控依赖前序 Handoff 议题 #1 的「成交回报闭环（Execution Fill Loop）」，需确保 `LiveTradingEngine` 完整落盘 `fills` 与 `trades`。

---

## 6. 分阶段实施清单（Phase A → D）

### Phase A — 底座泛化：多周期 + 策略注册表 + 理由落盘 + 资产分层
- `[MODIFY]` `pyproject.toml`：新增 `optuna` 依赖。
- `[MODIFY]` `src/quant_engine/domain/enums.py`：扩展 `Timeframe`（`1m`~`1d`）、新增 `AssetClass`、`MarketCycle`、`SetupType`。
- `[MODIFY]` `src/quant_engine/domain/models.py`：新增 `DecisionRationale`、`PlanRationale`；扩展 `InstrumentSpec`、`TradePlan`、`OrderSpec`、`TradeRecord`。
- `[NEW]` `src/quant_engine/strategy/multi_resampler.py`：`MultiTimeframeResampler`（保留 `SingleSourceResampler` 兼容旧测试）。
- `[NEW]` `src/quant_engine/strategy/registry.py`：`StrategyEngineProtocol`、`StrategyRegistry`；封装保留 `pa_v1_mvp`。
- `[MODIFY]` `src/quant_engine/config.py`：3 层参数继承配置（`AssetClassProfile` + `SymbolOverride` + `StrategyProfileConfig`）。
- `[MODIFY]` `src/quant_engine/storage/sqlite_store.py`：无损扩展理由与策略版本列，新增 `experiments` / `param_versions` 表。

### Phase B — `PA_V2` 价格行为策略与 OMS 出场升级
- `[NEW]` `src/quant_engine/strategy/pa_v2/`：`structure.py`、`zones.py`、`signal_bar.py`、`setups/`（`h2_l2_pullback.py`、`bo_retest_flip.py`、`failed_bo_sweep.py`、`mtr_reversal.py`）、`engine.py`。
- `[MODIFY]` `src/quant_engine/oms/position_sm.py`：真实服务器端 `LIMIT` 分批止盈、`STRUCTURE_TRAIL` 结构追踪、升级 `PremiseInvalidation`、全订单写入 `reason_code` / `reason_detail`。
- `[MODIFY]` `src/quant_engine/risk/portfolio_gate.py`：新增 `max_fee_to_risk_ratio` 摩擦占比门控与结构化风控计算明细。
- `[MODIFY]` `src/quant_engine/adapters/paper_executor.py`：支持可选资金费率（Funding Rate）与多资产摩擦模型扩展。
- `[MODIFY]` `scripts/run_backtest.py`：支持 `--strategy`、`--exec-tf`、`--ctx-tf`、`--compare` 及按 `close_reason` 归因输出。

### Phase C — 市场背景筛选与自动化演进引擎
- `[NEW]` `src/quant_engine/evolution/curator.py`：行情窗口打标与 `RECENT_ADAPTIVE` / `REGIME_BALANCED` / `CUSTOM_SLICE` 切片。
- `[NEW]` `src/quant_engine/evolution/optimizer.py`：Stage 1 周期/模块消融 + Stage 2 Optuna TPE 多进程 Rolling WFO（`fast_eval=True`）。
- `[NEW]` `src/quant_engine/evolution/gates.py`：4 道防过拟合晋升闸门与版本化参数快照导出。
- `[NEW]` `scripts/run_evolution.py`：一键自动化演进入口（Top-K 全量落盘供复盘看板审查）。

### Phase D — 退化监控与复盘看板联动
- `[NEW]` `src/quant_engine/evolution/drift_monitor.py`：滚动期望 R、CUSUM 漂移、MFE 捕获率与 Regime Shift 监控 + 飞书/TG 告警与再演进触发。
- `[MODIFY]` `src/quant_engine/dashboard/`：支持在买卖点/订单明细展示 `DecisionRationale` 中文理由，支持策略/参数版本对比。

---

## 7. 验收标准与新会话启动指引

### 验收标准
1. **零回归**：`.\.venv\Scripts\pytest.exe -v` 原有 20 项单测 100% 通过，`pa_v1_mvp` 行为完全兼容。
2. **新增单测覆盖**：多周期合成防未来函数、BOS/CHoCH 与 H2/L2 识别、SignalBarScorer、真实 `LIMIT` 分批止盈与结构追踪、理由落盘与 SQLite 无损迁移、3 层参数继承、WFO 无泄漏、参数高原与 `DriftMonitor` 退化告警。
3. **实证对比**：在 `BTCUSDT` / `ETHUSDT` 90~180 天数据上运行 `pa_v1_mvp` vs `pa_v2`（`5m+1h`、`15m+1h`、`15m+4h`），输出完整 OOS 期望、胜率、MaxDD、MFE 捕获率与 `close_reason` 归因，并在本地复盘看板验证中文理由展示。
4. **文档同步**：所有新增/变更 CLI 命令与配置同步更新至 [runbook.md](file:///e:/Files/quant/quant_engine/docs/mvp/runbook.md)。

### 新会话一键启动话术
> 请先阅读 `docs/mvp/architecture_handoff.md`、`docs/mvp/runbook.md` 和 `docs/phase2/pa_v2_evolution_architecture.md`，然后按规格书的 **Phase A → Phase B → Phase C → Phase D** 顺序分步实施与测试验证（每完成一个 Phase 运行 pytest 并汇报结果）。
