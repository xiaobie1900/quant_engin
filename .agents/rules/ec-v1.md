---
trigger: model_decision
description: 事件合约线（EC）唯一实盘主力策略 ec_v1 的核心红线、费率契约、防泄露 Purged WFO、风控与双周期冠军要点。在开发、调试、回测、演进或排查 ec_v1、EventRiskGate、Gate.io 5m/15m 或 1m 双源数据时加载。
---

# 事件合约线（EC）规则 — 主力策略 `ec_v1`

> 事件合约线的唯一实盘与演进主力为 **`ec_v1`**，面向 Gate.io USDT 订单簿二元事件合约（`5m+15m` 双周期，覆盖 `ETH/BTC/SOL/BNB/XRP/DOGE` 6 币种）。
> 完整 20 因子清单、4 套执行模式表与 30 天盲测明细见 `docs/strategy_catalog.md`；全量 `EventStrategyConfig` 参数见 `docs/glossary_and_strategy_params.md`。

## 一、核心防泄露与费率红线

1. **严格因果（Zero Lookahead）**：`EventFactorExtractor`（`factors.py`）基于 1m 现货 + 永续双源富数据提取 5 簇 20 因子，模型特征**必须严格切片 `window_start_indices - 1`**，严禁触碰窗口内任何未来 K 线。
2. **Purged WFO 与回测/实盘同构**：`EventBacktestRunner` 与 `run_event_live.py` 必须共用 `fit_pooled_event_ensemble()`（`engine.py`），6 币种池化滚动训练（默认 45 天窗、`purge_windows=2` 隔离带 + 样本外 Platt/Isotonic 校准）；始终以 `y_up_spot` 为标签，避免 `TWAP_60S` 轨道重复计算期现基差。
3. **费率与保守成交假设**：`GateEventFeeModel` 精确刻画 **Maker `0%`、结算 `0%`、Taker `qty * 0.07 * p * (1 - p)`**（`p=0.50` 时 `0.0175/张`）。默认及验收必须采用全额 Taker（`use_maker_entry=False`），严禁依赖乐观 Maker 成交虚增收益。
4. **Phase 1 / Phase 2 严格隔离**：`MultiHorizonEventRunner` 同步驱动 `5m+15m` 时，先完成所有窗口开盘入场审批（Phase 1），再按到期时间戳推进结算（Phase 2），防止同窗先知结果。
5. **严禁无限马丁**：`EventRiskGate` 的 `controlled_ladder` 硬封顶 `ladder_max_steps <= 2`，且实盘冠军采用纯固定仓位 + 熔断/半仓护栏。
6. **数据与数据库隔离**：`RichKlineFetcher` 遇 HTTP 418 必须立即全局熔断不重试；事件合约分库 `data/event_{backtest,demo,mainnet}.db`（回测按 `run_id` 隔离，模拟/实盘连续单调实录 + 自然键幂等去重）。

## 二、核心模块（`src/quant_engine/strategy/event_contract/`）

- `config.py`：`ALL_EVENT_FACTORS`（20 因果因子）与强类型 `EventStrategyConfig`。
- `factors.py`：`EventFactorExtractor`（簇 A 期现基差 `F01–F05`、簇 B 均值回归/挤压 `F06–F11`、簇 C 真实订单流/衰竭 `F12–F14`、簇 D 波动率体制/洛伦兹 k-NN `F15–F16`、簇 E 1m 基差跳变与跨品种/BTC 领先 `F17–F20`）。
- `probability.py`：`EventProbabilityEnsemble`（纯 NumPy L2 Logistic + 以 `F15` 门控的交互模型 + 浅层 GBDT + Platt/Isotonic 校准）。
- `policies.py`：4 套热切换执行模式（冠军 `anchor_5050_hold`、`dynamic_edge_hold`、`intra_window_swing`、`hybrid_ensemble`），盘中/TWAP 结合 BSM 数字期权公允价 $\Phi(d_2)$。

## 三、当前双周期实盘冠军要点（`DUAL_V3_CHR_C1_BAL_20261226_2158`）

- **`5m`**：`f17_btc_log_100`（17 因子纯 L2 Logistic `l2_reg=100` + Platt），`anchor_5050_hold`，`min_prob_win=0.585`，固定仓位 **`0.8%`**，同窗上限 **`1`**，`chronological_cal_split=true`，`min_window_sigma_bps=0.0`（移除误伤强牛慢涨月的 `VOL16`）。
- **`15m`**：`f16_ens_65_25_10`（16 因子 0.65/0.25/0.10 集成 + Platt），`anchor_5050_hold`，`min_prob_win=0.605`，固定仓位 **`2.2%`**，同窗上限 `2`，`chronological_cal_split=true`，`min_window_sigma_bps=0.0`。
- **关键修复**：`fit_pooled_event_ensemble()` 启用 `chronological_cal_split=true`，先按时间戳排序再切分 80/20 样本外 Platt 校准（修复此前按币种拼接导致仅用 `20% XRP + 100% DOGE` 校准的缺陷）。
- **共享护栏**：日熔断 `-5.0%`、回撤 `≥9.0%` 半仓、全局在途风险 `4.8%`（415 天/717 万根 1m 数据全额 Taker +1 tick 滑点验证：`BLIND 255d` `n=6,818` WR `59.0%` / EV `+12.99%` / DD `17.8%`；`FULL_YEAR 370d` `n=8,715` WR `58.7%` / EV `+12.27%` / DD `17.8%` / MC95 `31.3%` / **`13/13` 月全盈利**，最差月 `+29.4%`）。旧冠军 `DUAL_FIX_11_20_c3b` 与 `DUAL_V2_CHR_VOL16_C1` 均已归档至 `data/event_backtest.db` `event_param_versions`。
