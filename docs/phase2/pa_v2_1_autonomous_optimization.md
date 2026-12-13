# PA_V2.1 深度病灶修复与「AI 全自动闭环优化直出最终版」执行规格书

> [!NOTE]
> 本文档基于 [pa_v2_1_compare_report.md](./pa_v2_1_compare_report.md) 的实测归因数据与 `feat/pa-v2-brooks-single-tf` 分支源码逐行审计定稿。
> 新会话请直接配合 **`/goal`** 命令加载本文档，由 AI **全程自主完成「源码级病灶修复 → 单模块原子消融 → 分币种防过拟合 WFO 寻优 → 参数高原验真 → 分币种固化默认配置 → 跨分支权威终验」闭环，直接交付最终定型版 `pa_v2.1`**。

---

## 0. 已锁定核心决策（Locked Decisions）

| 决策项 | 定稿结论 |
| :--- | :--- |
| **策略架构边界** | 坚持 [pa_v2_1_brooks_rebuild.md](./pa_v2_1_brooks_rebuild.md) 的 **纯单周期 Al Brooks 6 层架构**（不引入任何大周期 K 线流与大周期磁吸）；仍在 `feat/pa-v2-brooks-single-tf` 分支上迭代交付 |
| **参数固化方式** | **通用基准 + 分币种专属固化（Per-Symbol Scoped Solidification）**：<br>1. `PaV21Config` 固化修复后的稳健通用默认参数；<br>2. 为 `BTCUSDT` 与 `ETHUSDT` **分别寻优并固化各自的专属参数快照与最优单周期**（作用域严格限定在 `pa_v2.1:BTCUSDT` 与 `pa_v2.1:ETHUSDT`，**严禁污染** `pa_v2` 的 `CTRL_PARITY` 逐笔一致性回归校验） |
| **执行模式** | **AI 全自动闭环直出最终版**：新会话无需中途停下询问人工调参，按第 3 节的「70% 内环 Dev-WFO 自治迭代 + 30% 密封盲测终验」状态机自主收敛并交付最终代码、配置、单测与更新后的对比报告 |
| **防过拟合铁律** | 冻结的 360 天快照切分为 **前 70% 内环研发区（Dev-WFO）** 与 **后 30% 密封盲测保险箱（Sealed Holdout）**；所有代码修复、Setup 裁剪与分币种 Optuna 寻优**只准读取前 70% 的 Dev-WFO 指标**，全流程最多解锁后 30% 终验不超过 2 次 |

---

## 1. 报告数据 × 源码交叉归因：5 大致命病灶定位

实测报告显示 `PA_V2.1` **并非缺乏 Alpha**：
- `MTR`（主要趋势反转二次入场）在 OOS 合并 55 笔交易中已录得 **胜率 `45.5%`、`Exp(R) = +0.208R`、`PF = 1.87`、最大回撤仅 `3.04R`、净盈利 `+$1,114.50`**；
- `BTCUSDT` 在 `1h` / `30m` 默认配置下已实现 OOS 正期望（`+0.079R` / `+0.030R`）。

整体未达标的真正原因是利润被以下 **5 个精确的代码级机制缺陷** 严重吞噬：

### 病灶 1：L6 弱跟进过早收紧止损“勒死”正常单（占全部 OOS 交易的 68%）
- **代码位置**：`src/quant_engine/strategy/pa_v2_1/advisor.py`（第 77~94 行）
- **机制缺陷**：入场后第 `1~2` 根 K 线，只要遇到任何十字星（`is_doji`）或哪怕微跌 1 tick 的阴线（多单遇 `feat.is_bear`），立即触发 `TIGHTEN_STOP`，把原本带 ATR 缓冲的结构止损直接拉近到 **`bar.low - 1 tick`**（落盘记为 `TRAILING_SL`）。
- **后果**：突破入场后的第 1~2 根 K 线极常出现小幅回踩确认，零缓冲贴身止损导致 `237` 笔交易被正常毛刺提前扫损（胜率仅 `24.5%`，净亏 `-$3,418.42`）。

### 病灶 2：趋势回调被误判为“交易区间”，同时造成 `H2` 哑火与 `TR_FADE` 逆势接飞刀
- **代码位置**：`src/quant_engine/strategy/pa_v2_1/context.py`（第 134~141、291~303 行）→ `cycle.py`（第 79~95 行）
- **机制缺陷**：
  1. `ema_slope_atr` 仅看最近 **5 根 K 线** 的 EMA20 斜率；当多头趋势出现正常的 5~8 根两段回调回踩 EMA20 时，5 根均线斜率自然短暂低于 `0.08 ATR`，`ctx.tr.active` 瞬间翻为 `True`；
  2. `cycle.py` 一见 `ctx.tr.active == True` 就立即执行 `self.always_in = NEUTRAL` 并切入 `TRADING_RANGE`！
- **连锁后果**：
  - 趋势正好回调到 EMA20 黄金买点时，系统把 `AIL` 抹成 `NEUTRAL + TRADING_RANGE`，直接把依赖通道状态的 `H2_L2_EMA` 拒之门外；
  - 误入 `TRADING_RANGE` 后反而激活 `setups/tr_fade.py`，在趋势中继旗形的上下 1/3 处盲挂 `LIMIT` 逆势单接飞刀（OOS 触发 `111` 笔，胜率仅 `18.9%`，手续费占 `14.9%R`，净亏 `-$3,241.02`）。

### 病灶 3：`BarCounter` 在 H2/L2 突破 K 收盘后才追高挂单（入场晚了整整 1 根 K 线）
- **代码位置**：`src/quant_engine/strategy/pa_v2_1/bar_count.py`（第 69~76 行）+ `setups/h2_l2_ema.py`（第 31~33 行）
- **机制缺陷**：正统 Brooks H2 的入场时序是——完成 `H1` 后走出第二腿回调（`h_count == 1` 且 `_bull_pb_ready == True`），在 EMA20 附近收出多头反转信号 K 时，**在该信号 K 的高点 `+ 1 tick` 挂 `BUY STOP`**，下一根突破其高点即成交。现有代码却等到下一根**已经突破前高并收盘后**才令 `h_count = 2`，再往更高处挂单，既错过最佳成本、拉大止损，又常因已脱离 EMA 容差而被过滤（全年 OOS 仅触发 `2` 笔）。

### 病灶 4：双重 `PremiseInvalidation` 重复砍仓 + `BREAKOUT_PULLBACK` 无去重泛滥
- **代码位置**：
  - `traders_equation.py`（第 180、204 行）与 `advisor.py`（第 43~65 行）：同时开启了 OMS 底层通用 `enable_premise_invalidation=True` 和 L6 顾问的“单根反向趋势 K 跌破均价即市价平仓”，双重敏感离场导致 `50` 笔 `PREMISE_INVALID`（`-0.206R`）；
  - `setups/breakout_pullback.py`（第 34~42 行）：未校验突破脉冲强度，也未对已被消费过的 `major_high / major_low` 去重，导致价格在旧波段点附近拉锯时反复追单（`90` 笔 `-0.161R`）。

### 病灶 5：单币种演进器样本下限过低且未拦截 `gate_passed=False` 候选
- **代码位置**：`src/quant_engine/evolution/optimizer.py`（第 341~386 行）
- **机制缺陷**：Stage 1 消融直接在全量样本内（IS）按 `trades >= 5` 排序；Stage 2 低笔数惩罚阈值仅 `< 10` 笔，导致在 `1h` 周期挑出仅 16~19 笔交易的极端稀疏参数（IS `+0.595R` → OOS `-0.558R`）；且即使 `PromotionGate` 判定 `FAIL`，旧流程仍将其选入 `D_EVOLVED`。

---

## 2. 第一阶段：确定性源码修复规格（5 大模块改造）

### 2.1 重构 L6 持仓顾问（`pa_v2_1/advisor.py` & `traders_equation.py`）
1. **默认关闭早周期微弱跟进贴身移损**：将 `PaV21Config.enable_weak_ft_tighten` 默认设为 `False`。即便参数开启，也仅当“信号/入场 K 振幅 `> 1.8 * ATR`（疑似衰竭）且入场后第 1~2 根收出强反向趋势 K 并跌破信号 K 中点”时才允许收紧，且止损必须保留 `0.15 * ATR` 缓冲。
2. **消除 OMS 双重前提失效**：`pa_v2.1` 生成的 `ExitPolicySpec` 统一设 `enable_premise_invalidation=False`，离场决策统一收口至 `PaV21PositionAdvisor`，避免两套机制叠加误杀。
3. **提高主动反转离场门槛**：`ADVISOR_STRONG_REVERSAL_EXIT` 改为需满足 **连续 2 根反向强趋势 K 收破信号 K 极值** 或 **确认反向突破导致 Always-In 翻转** 才触发。
4. **规范小波段结构追踪**：`ADVISOR_MINOR_SWING_TRAIL` 必须同时满足：① 持仓已达 `be_trigger_r`（或已完成分批止盈）；② 确认的小波段点是在**入场之后新形成的**（`sp.bar_index > entry_bar_index`）；③ 追踪位预留 `trail_buffer_atr * ATR`（默认 `0.10 * ATR`）防毛刺缓冲，而非 `1 tick`。

### 2.2 修复 L1/L2 趋势回调与交易区间状态边界（`pa_v2_1/context.py` & `cycle.py`）
1. **拉长斜率评估窗口并引入大波段结构保护**：
   - `ema_slope_atr` 评估跨度调整为 `10~12` 根 K 线（可配置）；
   - **结构优先规则**：在 `AIL` 状态下，只要当前价格未有效收破最近一个确认的上升大波段低点（`major_lows[-1]`，且 `major_lows` 呈 HL 抬升），正常的 2 段回踩 EMA20 一律维持 **`AIL + BROAD_CHANNEL`**，**严禁**被 `ctx.tr.active` 重置为 `NEUTRAL + TRADING_RANGE`（空头 `AIS` 完全对称）。
2. **收紧 `TRADING_RANGE` 激活条件**：仅当价格破坏了前大波段 HL/LH 结构，或连续 `>= tr_lookback` 根 K 线在走平 EMA 上下两侧交替穿越（真双边震荡市场）时，才切入 `TRADING_RANGE`。

### 2.3 修正 L3 数腿与 `H2_L2_EMA` 入场时序（`pa_v2_1/bar_count.py` & `setups/h2_l2_ema.py`）
1. 在 `BarCountState` 中新增 **`h2_setup_armed: bool`** 与 **`l2_setup_armed: bool`**：
   - 多头当 `h_count == 1` 且已进入第二段回调（`_bull_pb_ready == True`，即 `H1` 之后再次出现低点下移或阴线回撤），此时任意一根在 EMA20 支撑带附近收出高 CLV 反转特征的 K 线即处于 **`h2_setup_armed = True`** 状态（其高点 `+ 1 tick` 的 `STOP_MARKET` 突破单正是标准 Brooks H2 挂单位！）；
   - 空头 `l_count == 1` 且 `_bear_pb_ready == True` 时对称标记 `l2_setup_armed = True`。
2. `H2L2EmaDetector` 优先在 `h2_setup_armed` / `l2_setup_armed` 的信号 K 上挂单（同时兼容 `h_count == 2 and h_triggered_now` 且尚未远离 EMA 的确认 K），彻底激活顺势二次入场核心引擎。

### 2.4 整顿 L4 九大 Setup 质量与去重（`pa_v2_1/setups/*`）
1. **`TR_FADE`**：默认设为 `enable_tr_fade = False`（切断最大逆势失血源）；同时优化其代码逻辑：仅当开启且价格先刺破近期局部极值/区间边界并收回、且预估 `fee_r <= 0.09` 时才允许挂单。
2. **`BREAKOUT_PULLBACK`**：
   - 增加已消费突破位记录（同一 `major_high / major_low` 仅允许触发**首次**回踩）；
   - 要求近 `8` 根 K 线内存在真实强趋势突破 K（收盘越过该大波段位 `>= 0.20 * ATR`），且回踩 K 线缩量/未收破突破位并形成高 CLV 顺势信号 K。
3. **`H1_L1_TIGHT`**：严格限制在突破初期（距最近一次突破 `<= 8` 根 K 线且 `bull_ema_gap_count / bear_ema_gap_count` 活跃），禁止在窄通道走了十几根后的衰竭末端追 H1/L1。
4. **`MTR`（强化既有盈利核心）**：
   - 保留严格的“趋势线破坏 + 回测极值 + 二次入场（`l2_setup_armed / l_count >= 2` 或多头对称）”逻辑；
   - 止损锚点取 `max(signal_bar.high, retest_peak)`（多头取 `min`）防止单根小信号 K 被针刺扫损；
   - 回测极值容差支持 `major_extreme ± 0.20 * ATR`（兼容 Brooks 经典微幅刺破前高的 Double-Top / Slightly-Higher-High MTR）。
5. **`FAILED_BREAKOUT` / `DOUBLE_TOP_BOTTOM` / `WEDGE_REVERSAL`**：补充最小止损空间与信号 K 强收盘（`CLV >= 0.65`）校验，交由第二阶段原子消融决定各币种最终保留开关。

### 2.5 分币种作用域隔离固化机制（`config.py` & `settings.example.yaml`）
- **关键防回归细节**：`StrategyProfileConfig.resolve_params()` 中，`symbol_overrides` 若不区分 `strategy_id`，会把 `pa_v2.1` 的参数混入 `pa_v2` 从而影响 `CTRL_PARITY` 测试。
- **改造要求**：
  1. 在 `SymbolOverride`（或 `StrategyProfileConfig`）中支持按策略隔离的周期与参数映射（如 `strategy_exec_tfs: dict[str, Timeframe]` + `active_snapshots["pa_v2.1:BTCUSDT"]` / `active_snapshots["pa_v2.1:ETHUSDT"]`，以及 `resolve_exec_tf(strategy_id, symbol, explicit_tf)` 辅助方法）；
  2. 确保 `pa_v2` 与 `pa_v1_mvp` 解析到的参数与此前 **100% 分毫不差**，而 `pa_v2.1` 在未显式硬塞覆盖参数时，能自动按 `BTCUSDT` / `ETHUSDT` 加载各自固化好的最优单周期与专属参数包！

---

## 3. 第二阶段：AI 自治闭环演进与分币种固化协议

新增自治总控脚本 `scripts/auto_optimize_pa_v2_1.py`，按以下 **5 步自动化状态机** 对 `BTCUSDT` 与 `ETHUSDT` 独立寻优、独立过闸门、合并终验：

```mermaid
flowchart TB
    S0["加载冻结快照 data/compare/parquet_snapshot/<br/>严格切分: 前 70% Dev 区 (约252天) | 后 30% 密封盲测区 (约108天)"] --> S1["Step 1 (前70% Dev区): 单周期 × 9大Setup 原子消融<br/>分别测算每个 Setup 在 15m / 30m / 1h 的 4折 Dev-WFO 样本外净贡献"]
    S1 --> S2["Step 2: 为 BTCUSDT 与 ETHUSDT 分别优选正期望 Setup 组合<br/>(自动剔除持续负贡献 Setup，兼顾期望 R 与交易笔数 N)"]
    S2 --> S3["Step 3: 分币种 Optuna TPE 4折 Dev-WFO 寻优 (60~100 Trials/币种)<br/>目标函数: 类 t-stat (OOS_ExpR * sqrt(N) / std_R) - 回撤与低笔数重罚"]
    S3 --> GATE{"Step 4: 分币种内环准入闸门?<br/>1. 单币种 Dev-WFO OOS 笔数 >= 25~30 笔<br/>2. 单币种 Dev-WFO OOS Exp(R) > +0.10R<br/>3. Dev-WFO 正向折数 >= 3/4<br/>4. PromotionGate (±10%高原 + MC回撤) PASS"}
    GATE -- "某币种未通过 (最多自主回溯诊断 4 轮)" --> DIAG["自动打印该币种 Setup × CloseReason × Cycle 失血明细<br/>AI 定向微调特征边界 / 开关子集 / 搜索区间后重跑 Step 1~3"]
    DIAG --> S1
    GATE -- "BTC 与 ETH 双双通过!" --> BAKE["Step 5A: 固化最终默认配置<br/>1. 通用稳健基线写入 PaV21Config<br/>2. BTCUSDT 与 ETHUSDT 专属最优周期与参数包写入 config.py & settings.example.yaml"]
    BAKE --> VAULT["Step 5B: 解锁后 30% 密封盲测区 + 全年 4折 WFO<br/>生成 branch.db & m5_experiment_meta.json，调用 compare_branches.py"]
    VAULT --> VERDICT{"跨分支权威判定通过?<br/>1. BTC+ETH 合并 OOS 95% CI 下限 > Master (+0.038R)<br/>2. 4折 WFO 正向折数 >= 3/4"}
    VERDICT -- "✅ 通过" --> DONE["运行全量 pytest + 更新文档 + Git 提交 -> 交付最终版"]
    VERDICT -- "未通过 (仅允许最多 1 次退回内环结构诊断)" --> DIAG
```

### 3.1 分币种防过拟合硬约束（杜绝重蹈旧版 `D_EVOLVED` 12 笔交易覆辙）
因为 `BTCUSDT` 与 `ETHUSDT` 分别固化参数，为彻底防止单币种在小样本上“碰巧蒙对几单”：
1. **单币种样本量硬地板**：在 70% Dev-WFO 的合并样本外折中，单币种有效交易数低于 `25` 笔的候选直接重罚淘汰（保证映射到后 30% OOS 时，双币种合并交易数充足达到 `60~140` 笔，从而大幅收窄 Bootstrap 95% 置信区间宽度 `1.96 * σ / sqrt(N)`）。
2. **类 t-Statistic 风险调整目标函数**：
   $$\text{Objective} = \text{OOS\_Exp}(R) \times \min\left(1.0, \sqrt{\frac{N_{\text{oos}}}{40}}\right) + 0.15 \times \min(\text{PF} - 1.0, 1.5) - 0.04 \times \max(0, \text{MaxDD}_R - 5.0) - \text{NegativeFoldPenalty}$$
   同时奖励“高期望 R、充足交易笔数、低方差、各折表现均匀”，惩罚单折暴赚其余折亏损的尖峰参数。
3. **强制参数高原中心选择**：所有候选必须通过 `PromotionGate` 的 `±10%` 邻域微扰测试（微扰后期望衰减不超过 30%）与 1000 次 Monte Carlo 乱序回撤检验；绝不允许把 `gate_passed = False` 的候选写入最终固化配置。

### 3.2 `compare_branches.py` 报告增强（保持判定标准 100% 不变）
- **严禁弱化或修改** `scripts/compare_branches.py` 第 399~401 行的两条权威判定公式（`ci_low_r > master_best_m.expectancy_r` 且 `best_wfo_pos >= 3`）；
- 在报告末尾新增一节 **「优胜最终版配置独立归因（BTCUSDT + ETHUSDT 分币种固化版）」**，单独展示最终固化版本的 Setup、平仓原因与市场周期归因（避免与测试矩阵中未启用的其他周期混合后看不清最终版的真实表现），并附上固化的 BTC / ETH 最终参数表。

---

## 4. 最终版交付验收清单（Definition of Done）

执行会话完成任务时，必须逐条核验以下 **5 项交付物**：
1. **开箱即用最终版**：`PaV21Config`、`StrategyProfileConfig`（`pa_v2.1:BTCUSDT` 与 `pa_v2.1:ETHUSDT` 专属参数及默认周期）与 `config/settings.example.yaml` 已全部更新为最优固化版本。
2. **回归零污染**：`pa_v2 (15m+1h)` 在 `BTCUSDT`（46 笔）与 `ETHUSDT`（56 笔）上与 `master` 依然 **逐笔 100% 完全一致（EXACT MATCH）**。
3. **跨分支权威终验达标**：刷新后的 `docs/phase2/pa_v2_1_compare_report.md` 满足：
   - 条件 1：`PA_V2.1` 最佳组（合并 BTC+ETH OOS ≥ 30 笔）的 **95% Bootstrap CI 下限 > Master 最佳点估计（`+0.038R`）**；
   - 条件 2：**全年 4 折 WFO 正向折数 ≥ `3/4`**。
   - *(科研诚信底线：严禁偷看后 30% OOS 硬凑阈值或篡改对比脚本判定逻辑；若穷尽 4 轮内环结构优化与最多 2 次盲测配额后某项统计指标存在客观边界，须如实输出达到的最优实证结果与完整置信区间报告。)*
4. **测试与文档完备**：新增/更新 L1~L6 修复单测与分币种配置隔离单测，`.\.venv\Scripts\pytest.exe -v` 100% 通过；新增命令或配置同步更新至 `docs/mvp/runbook.md`。
5. **Git 提交整洁**：在 `feat/pa-v2-brooks-single-tf` 分支上按模块提交清晰的中文 Commit（确保临时对比快照大文件不误提交入库）。

---

## 5. 新会话一键启动话术（推荐搭配 `/goal`）

> `/goal` 请先完整阅读 `docs/phase2/pa_v2_1_brooks_rebuild.md`、`docs/phase2/pa_v2_1_compare_report.md` 和 `docs/phase2/pa_v2_1_autonomous_optimization.md`。当前已在 `feat/pa-v2-brooks-single-tf` 分支，请严格按照 `pa_v2_1_autonomous_optimization.md` 的方案执行：先落地 5 大源码级病灶修复与分币种配置隔离，再编写并运行自动化闭环优化脚本（严格隔离前 70% Dev-WFO 与后 30% 盲测区），自主完成消融、分币种 WFO 寻优、参数高原验真，将 BTCUSDT 与 ETHUSDT 各自最优周期与参数直接固化进默认配置，最后运行 `compare_branches.py` 刷新 `docs/phase2/pa_v2_1_compare_report.md` 并通过全部 `pytest` 单元测试，直接交付最终版 `pa_v2.1`。
