# `pa_v2.1` 目录开发守则（Pure Single-TF Al Brooks Engine）

修改本目录下任何文件时，必须遵守以下局部红线：

1. **纯单周期铁律**：禁止在本目录引入 HTF K 线、HTF 上下文或外部跨周期阻力；`PaV21Engine.ctx_tf` 必须保持 `None`，`SingleTfOpposingLevelProvider` 仅基于当前轨道摆动/区间计算阻力。
2. **零前视偏差（No Lookahead）**：
   - 摆动点（`minor_swing_lr` / `major_swing_lr`）必须等待右侧 `lr` 根 K 线收盘后再确认写入；
   - `tr_breakout.py` 必须读取上一根 K 线快照 `prev_tr`；`compression_breakout.py` 必须仅用前 `comp_lookback` 根已收盘 K 线统计箱体，严禁混入当前 K 线。
3. **纯领域与定点精度**：严禁引用 `adapters/`、`storage/`、`backtest/`、`live/` 或系统时钟；所有价格、ATR、比例与交易者方程计算一律使用 `Decimal`。
4. **配置强类型同步**：新增或修改 `PaV21Config`（`config.py`）字段时，必须同步更新 `PaV21Config.from_dict()`、`docs/glossary_and_strategy_params.md`，以及必要的 `config/settings.example.yaml`。
5. **多周期并发隔离**：`TradersEquationPlanner` 生成的 `TradePlan.signal_id` 必须包含周期标签，避免同品种多周期轨道在 `PortfolioRiskGate` 触发误去重；L6 `PaV21PositionAdvisor` 仅通过 `PositionAdvisor` 端口返回指令，不直接操作 OMS 状态。
6. **改动后必跑测试**：
   ```bash
   pytest tests/test_pa_v2_1_*.py tests/test_m1_single_tf_ports.py
   ```
   完整策略说明与冠军参数见 `docs/strategy_catalog.md`。
