# TradingView Pine Script v6 — `pa_v2.1` 1:1 策略回测使用指南

本目录提供与 Quant Engine 永续主力策略 **`pa_v2.1`**（`src/quant_engine/strategy/pa_v2_1/`）及其风控门控（`PortfolioRiskGate`）、持仓状态机（`PositionManager`）**1:1 逻辑复刻**的 TradingView Pine Script v6 回测源码。

---

## 一、文件说明

| 文件 | 说明 |
|---|---|
| [`pa_v2_1_strategy.pine`](pa_v2_1_strategy.pine) | 完整 `pa_v2.1` L0–L6 + `PortfolioRiskGate` + `PositionManager` Pine Script v6 策略源码 |
| `../tests/test_tradingview_pa_v2_1_parity.py` | 静态 Pine v6 规范校验、全量预设参数对照及 3 年真实行情逐笔信号 1:1 一致性验证测试 |

---

## 二、在 TradingView 上导入与回测步骤

1. 打开 TradingView 任意标的图表（例如 `BINANCE:BTCUSDT.P`、`BINANCE:ETHUSDT.P`、`OANDA:XAUUSD` / `BINANCE:XAUUSDT.P`、`BINANCE:XAGUSDT.P` 等）。
2. **自由切换任意图表周期**：本策略严格遵循 `pa_v2.1` **纯单周期（`ctx_tf=None`）** 设计，**未写死任何执行周期**，直接在 TradingView 顶部切换到你想回测的周期（如 `15m`、`30m`、`1h`、`4h`、`1D` 等）即可。
3. 打开底部 **Pine 编辑器（Pine Editor）** → 清空默认模板 → 完整复制粘贴 [`pa_v2_1_strategy.pine`](pa_v2_1_strategy.pine) 的全部内容 → 点击 **添加到图表（Add to chart）**。
4. 打开底部 **策略测试器（Strategy Tester）** 查看净值曲线、胜率、盈亏比（PF）、最大回撤与交易明细。

---

## 三、动态周期预设与参数配置说明

在策略设置（**Inputs / 输入**）的 `0. Preset & Timeframe` 分组中：

| `Strategy Preset` 模式 | 行为说明 |
|---|---|
| **`Auto by Chart TF (V3 Champion)`**（默认） | 自动读取当前图表周期 `timeframe.in_seconds(timeframe.period)`：<br>• 当图表为 `1h`（3600s）时，自动加载 **V3 1h 战术机动层** 参数（`slow_ema=200`、斜率过滤 `0.05 ATR`、冷却 `5` 根、精选 `H2_L2_EMA` / `H1_L1_TIGHT` / `COMPRESSION_BREAKOUT` 三大形态）；<br>• 当图表为 `4h` / `1D` 或其他周期（如 `15m` / `30m`）时，自动加载 **V3 4h/1d 战略核心层** 参数（`slow_ema=100`、6 大核心 Setup、浅回撤 `limit_pullback=0.18`、`3.20R` 止盈与 `1.40R -> +0.75R` 利润棘轮）。 |
| **`V3 Core (4h/1d)`** | 强制在任意周期上使用 V3 核心层参数。 |
| **`V3 Tactical (1h)`** | 强制在任意周期上使用 V3 1h 战术层参数。 |
| **`Profile: Conservative` / `Moderate` / `Aggressive`** | 对应 `PaV21Config` 的三档官方WFO参数预设。 |
| **`PaV21 Base Defaults`** | 对应 `PaV21Config()` 源码基础默认值（`stop` 突破挂单、`partial_trail` 分批追踪等）。 |
| **`Custom (Manual Inputs)`** | 完全使用你在 TradingView 设置面板中手动调整的所有 L0–L6 参数。 |

### 跨周期风险乘数开关（`Apply V3 TF Risk Multiplier`）

- 勾选时（默认）：同步 V3 YAML 中的 `tf_risk_multipliers`（`1h = 0.45x`、`4h = 1.10x`、`1d = 0.90x`，其他周期 `1.00x`）。
- 如果你在 `1h` 上做独立单周期研究、不希望按 `0.45x` 缩仓，可取消勾选并调整 `Custom TF Risk Multiplier = 1.0`。

---

## 四、1:1 核心模块对照与 TradingView 模拟器差异说明

| Quant Engine 模块 | Pine Script 对应实现 | 说明 |
|---|---|---|
| `RollingEMA` / `RollingATR` | `RollingEmaState` / `RollingAtrState` | 与 Python 相同的 SMA 种子初始化与递推公式 |
| L0 `BarAnatomy` | `f_analyze_bar` + `BarFeat` | CLV、实体比、影线比、前 K 重叠度、`ii`/`ioi`、EMA 缺口 K、高潮/极小 K |
| L1 `ChartContext` + `levels.py` | `f_ctx_on_bar` + `f_nearest_opposing_level` | 严格无前视 Minor(`lr=2`)/Major(`lr=5`) 摆动、趋势线/通道线、`prevTr` 快照、S/R 合并 |
| L2 `MarketCycleEngine` | `f_update_cycle` | Always-In (`AIL`/`AIS`/`NEUTRAL`) + 5 态周期（含 `BARBWIRE` 硬禁入、单根爆发翻转） |
| L3 `BarCounter` | `f_update_bar_counter` | 12K 局部极值重置的 H1–H3 / L1–L3（含 `h2SetupArmed` / `l2SetupArmed`）与三推计数 |
| L4 12 大 Brooks Setups | `f_detect_*`（全部 12 个） | 与 Python 相同的竞争优先级、纪律门控、`max_ema_dist_atr` 过热过滤与冷却间隔 |
| L5 `TradersEquationPlanner` | `f_build_plan` | 3 种入场模式、`min/max_sl_atr`、对向封顶、净 EV 校验、固定止盈/分批止盈计划 |
| L6 `PaV21PositionAdvisor` | `f_advise_position` | 强反转/AI 翻转提前离场、MFE 时间止损、弱跟进收紧、利润棘轮锁定、保本与 3 模式追踪 |
| `PortfolioRiskGate` | `f_evaluate_risk_gate` | UTC 跨日熔断重置、费损比门控、Fractional/Adaptive Kelly、回撤降仓、组合/同向风险上限 |

> [!NOTE]
> **关于 TradingView 策略测试器的 3 点固有机制说明**：
> 1. **双向持仓（`allow_hedge`）**：TradingView 单个 `strategy()` 默认采用净持仓账户模型，无法在策略测试器中同时持有一笔多单与一笔空单（调用反向 `strategy.entry` 会自动平掉/反手原持仓）。因此脚本提供 `TV Opposing Position Mode`：默认 **`Block Opposing (Preserve Active)`**（保护已有活跃单不被误平），也可切换为 `TV Native Auto-Reverse`。
> 2. **手续费与滑点（Properties 面板）**：TradingView 仅支持统一比例手续费，脚本默认设为 `0.02%`（对齐 V3 的 Maker 限价入场与 Maker 固定止盈）；如切换为 `stop`/`market_close` 模式，可在属性面板适当上调手续费（如 `0.05%`）与滑点。交易者方程与风控阶段 3b 内部仍严格按输入的 `Maker/Taker/Slippage` 分别精确核算。
> 3. **K 线内成交路径**：TradingView 标准历史回测仅使用图表当前周期 OHLC；若拥有 TradingView Premium/Ultimate 账号，建议在 **Properties → Bar Magnifier（K 线放大器）** 中勾选启用，以获得接近 Quant Engine 5m 底座的盘中精确成交顺序。
