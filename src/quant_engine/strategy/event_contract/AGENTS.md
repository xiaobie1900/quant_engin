# `event_contract` (`ec_v1`) 目录开发守则

修改本目录下任何文件时，必须遵守以下局部红线：

1. **严格因果（Zero Lookahead）**：
   - `EventFactorExtractor`（`factors.py`）提取的 20 个微观因子必须仅依赖 `<= t` 的已收盘 1m 双源 K 线；
   - 窗口入场特征必须严格切片 `window_start_indices - 1`，严禁访问窗口内任何未来分钟数据。
2. **回测/实盘训练同构与防泄露**：
   - `fit_pooled_event_ensemble()`（`engine.py`）由回测与实盘共享，严禁分叉出两套训练逻辑；
   - 滚动训练必须保留隔离带（`purge_windows >= 2`）与样本外概率校准（Platt/Isotonic），且始终以 `y_up_spot` 为训练标签（`TWAP_60S` 轨道由 BSM 叠加残差 logit，避免重复计入基差）。
3. **数值精度边界**：特征矩阵与概率集成（`factors.py`、`probability.py`）使用纯 NumPy（不引入重型外部 ML 依赖），但进入 `policies.py`、`GateEventFeeModel`、报价、仓位与账本结算时必须严格转回 `Decimal`。
4. **保守费率与反马丁红线**：默认保持全额 Taker 费率（`use_maker_entry=False`，`0.07 * p * (1 - p)`），禁止依赖乐观 Maker 假设虚增 EV；仓位配置禁止突破 `ladder_max_steps <= 2`。
5. **配置同步**：修改 `ALL_EVENT_FACTORS` 或 `EventStrategyConfig`（`config.py`）时，同步更新 `docs/strategy_catalog.md` 与 `docs/glossary_and_strategy_params.md`。
6. **改动后必跑测试**：
   ```bash
   pytest tests/test_event_contract.py tests/test_event_live_cache.py tests/test_event_ws_and_batch.py
   ```
   完整策略说明与冠军参数见 `docs/strategy_catalog.md`。
