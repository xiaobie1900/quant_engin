# Quant Engine 专业术语速查表与策略参数手册

> 本文档统一维护本量化引擎（`quant_engine`）中的**专业术语速查表**与**全策略参数详解**。  
> 源码基准：`src/quant_engine/config.py`、`src/quant_engine/risk/portfolio_gate.py`、`src/quant_engine/strategy/`。

---

## 目录

- [第一部分：专业术语速查表](#第一部分专业术语速查表)
  - [1.1 Al Brooks 价格行为（Price Action）核心术语](#11-al-brooks-价格行为price-action核心术语)
  - [1.2 策略 Setup 与场景速查](#12-策略-setup-与场景速查)
  - [1.3 订单执行、仓位管理与风控术语](#13-订单执行仓位管理与风控术语)
  - [1.4 回测评估与进化系统术语](#14-回测评估与进化系统术语)
  - [1.5 加密货币事件合约（Event Contract）核心术语](#15-加密货币事件合约event-contract核心术语)
- [第二部分：策略参数详解（按策略分组）](#第二部分策略参数详解按策略分组)
  - [2.1 参数继承与覆盖优先级](#21-参数继承与覆盖优先级)
  - [2.2 公共风控参数（`RiskConfig` / `PortfolioRiskGate`）](#22-公共风控参数riskconfig--portfolioriskgate)
  - [2.3 策略一：`pa_v2.1`（纯单周期 Al Brooks 引擎，主力策略）](#23-策略一pa_v21纯单周期-al-brooks-引擎主力策略)
    - [2.3.1 L0：K 线解剖与信号 K 质量](#231-l0k-线解剖与信号-k-质量)
    - [2.3.2 L1：单周期上下文与波段结构](#232-l1单周期上下文与波段结构)
    - [2.3.3 L2：Always-In 与 5 态市场周期](#233-l2always-in-与-5-态市场周期)
    - [2.3.4 L4：十二大 Setup 开关与阈值参数](#234-l4十二大-setup-开关与阈值参数)
    - [2.3.5 L5：交易者方程与止损/目标规划](#235-l5交易者方程与止损目标规划)
    - [2.3.6 L6：PA 驱动持仓顾问（PositionAdvisor）](#236-l6pa-驱动持仓顾问positionadvisor)
    - [2.3.7 三档预设参数对比](#237-三档预设参数对比)
  - [2.4 策略二：`pa_v2`（多周期 5 层价格行为引擎）](#24-策略二pa_v2多周期-5-层价格行为引擎)
    - [2.4.1 Setup 开关参数](#241-setup-开关参数)
    - [2.4.2 信号 K 质量评分参数](#242-信号-k-质量评分参数)
    - [2.4.3 入场与止损参数](#243-入场与止损参数)
    - [2.4.4 止盈、保本、追踪与退出控制参数](#244-止盈保本追踪与退出控制参数)
  - [2.5 策略三：`pa_v1_mvp`（MVP 5m+1H 基线策略）](#25-策略三pa_v1_mvp-mvp-5m1h-基线策略)
  - [2.6 策略四：`ec_v1`（Gate.io `5m+15m` 双周期事件合约策略）](#26-策略四ec_v1gateio-5m15m-双周期事件合约策略)

---

# 第一部分：专业术语速查表

## 1.1 Al Brooks 价格行为（Price Action）核心术语

### K 线解剖与微观行为

| 术语 / 缩写 | 中文名 | 含义与计算方式 |
| :--- | :--- | :--- |
| **Trend Bar** | 趋势 K 线 | 实体占整根 K 线比例高（如 ≥50%）、收盘贴近极值（高 CLV）的强动能 K 线，代表单边力量主导。 |
| **Doji** | 十字星 | 实体极小（默认 `body_ratio <= 0.20`）的 K 线，代表多空犹豫、双向交易。 |
| **CLV** | 收盘位置值（Close Location Value） | `(Close - Low) / (High - Low)`，范围 `[0, 1]`。越接近 `1` 表示收在最高点附近（多头强）；越接近 `0` 表示收在最低点附近（空头强）。 |
| **Body Ratio** | 实体占比 | `abs(Close - Open) / (High - Low)`，衡量 K 线实体饱满程度。 |
| **Wick Ratio** | 影线占比 | 上影线或下影线长度占整根 K 线振幅的比例，长下影线代表下方买盘拒绝（Pin Bar 特征）。 |
| **Climax Bar** | 高潮 K 线 / 衰竭 K | 振幅异常巨大的 K 线（如 `> 2.4 × ATR`），常出现在趋势末端，追单极易被套，默认不作为信号 K。 |
| **Signal Bar** | 信号 K 线 | 触发交易计划的 K 线。突破单通常挂在信号 K 高点 + 1 tick（多）或低点 - 1 tick（空）。 |
| **Entry Bar** | 入场 K 线 | 实际成交触发入场单的那根 K 线。 |
| **Follow-Through (FT)** | 跟进 K 线 | 突破或入场之后紧随的 1~2 根 K 线。强跟进确认趋势延续；弱跟进（反向大实体）提示陷阱或衰竭。 |
| **EMA Gap Bar** | 均线缺口 K 线 | 整根 K 线完全位于 EMA20 一侧且不触碰均线（多头：`Low > EMA20`；空头：`High < EMA20`）。连续多根缺口 K（如 `缺口K=12`）表示极强单边动能。 |

### Always-In 方向与市场周期（Market Cycle）

| 术语 / 枚举值 | 中文名 | 含义 |
| :--- | :--- | :--- |
| **AIL** | 永远做多（Always-In Long） | 若此刻必须持仓，市场结构明确指向做多。由连续强多头趋势 K 突破波段高点触发。 |
| **AIS** | 永远做空（Always-In Short） | 市场结构明确指向做空。由连续强空头趋势 K 跌破波段低点触发。 |
| **NEUTRAL** | 中性 | 处于交易区间或铁丝网中，无明确单边方向。 |
| **BREAKOUT** | 突破期 | 强趋势 K 线刚突破关键波段极值，动能最强、回调极浅。 |
| **TIGHT_CHANNEL** | 窄通道 | 强趋势延续，回调幅度很小（如不超过 `1.3 × ATR`），几乎不碰 EMA20，只顺势做多/空。 |
| **BROAD_CHANNEL** | 宽通道 | 趋势仍在但回调较深、常回踩 EMA20，双向交易增多，适合 H2/L2 等二次回调入场。 |
| **TRADING_RANGE (TR)** | 交易区间 / 震荡箱体 | K 线重叠度高、EMA20 走平，价格在上下边界来回拉锯。纪律：**低 1/3 做多、高 1/3 做空、中间 1/3 禁入**。 |
| **BARBWIRE** | 铁丝网（禁入区） | 连续多根十字星密集高度重叠，多空毫无方向、双向扫损，属于**硬性禁开仓状态**。 |

### 波段结构与数 K（Bar Counting）

| 术语 / 缩写 | 中文名 | 含义 |
| :--- | :--- | :--- |
| **Minor Swing** | 小波段极值 | 左右各 `minor_swing_lr`（默认 2）根 K 线确认的局部高低点，用于追踪止损和微结构识别。 |
| **Major Swing** | 大波段极值 | 左右各 `major_swing_lr`（默认 5）根 K 线确认的主要高低点，用于界定趋势结构与 MTR。 |
| **HH / HL / LH / LL** | 高高/高低/低高/低低 | Higher High / Higher Low（多头结构）与 Lower High / Lower Low（空头结构）。 |
| **CHoCH** | 结构特征改变（Change of Character） | 趋势中首次打破前一大波段防守点（如多头跌破前 HL），标志趋势可能转入震荡或反转。 |
| **H1 / H2** | 首次/二次高点买点 | 多头回调中，第 1 次 / 第 2 次出现某根 K 线高点突破前一根 K 线高点（High 1 / High 2），代表空头回调尝试 1 次 / 2 次失败。 |
| **L1 / L2** | 首次/二次低点卖点 | 空头反弹中，第 1 次 / 第 2 次出现某根 K 线低点跌破前一根 K 线低点（Low 1 / Low 2），代表多头反弹尝试 1 次 / 2 次失败。 |
| **KeyZone / S&R Flip** | 关键位 / 支撑阻力互换 | 历史波段、日内高低点、周线高低点形成的价格带；支撑跌破后转为阻力（或反之）称为 Flip。 |

### 交易者方程（Trader's Equation）与交易风格

| 术语 / 公式 | 中文名 | 含义 |
| :--- | :--- | :--- |
| **1R** | 单位风险 | 入场价到初始止损价的绝对距离 `|entry_price - initial_stop_loss|`，所有盈亏与费损均归一化为 R 的倍数。 |
| **Trader's Equation** | 交易者方程 | 净数学期望公式：$$\text{EV}_R = P \times R - (1 - P) \times 1 - \text{Fee}_R$$ 要求 $\text{EV}_R > \text{min\_ev\_r}$ 才生成交易计划。 |
| **P (`prior_p`)** | 先验胜率 | 按「形态 × 市场周期」查表得到的理论胜率（如强趋势回调 58%，二次反转 42%）。 |
| **R (`reward_r`)** | 计划盈亏比 | `|tp_price - entry_price| / stop_dist`，受默认目标倍数与前方反向关键位共同约束。 |
| **Fee_R (`fee_r`)** | 费损（R 计价） | 往返手续费与滑点占 1R 止损距离的比例：`(entry_cost + exit_cost) / sl_pct`。止损越窄，费损占比越高。 |
| **SCALP** | 剥头皮风格 | 目标较近（如 1.5R~2.0R），采用 `FIXED_LIMIT_TP` 全仓 Maker 限价止盈，追求高胜率快进快出。 |
| **SWING** | 波段风格 | 目标较远（如 2.2R~2.6R），采用 `PARTIAL_THEN_TRAIL`（先限价分批止盈，余仓按小波段结构追踪止损）。 |

---

## 1.2 策略 Setup 与场景速查

### `pa_v2.1` 十二大 Brooks Setup

| Setup 枚举值 | 中文名 | 默认风格 | 典型适用周期 | 核心逻辑简述 |
| :--- | :--- | :--- | :--- | :--- |
| **`H2_L2_EMA`** | 均线二次回调 | SWING | 宽通道 / 窄通道 | 顺势回调至 EMA20 附近后的第 2 次尝试重启（H2/L2；开启 `enable_h3_l3_flag` 后亦支持三推旗形 H3/L3），最经典的顺势买/卖点。 |
| **`H1_L1_TIGHT`** | 窄通道首次浅回调 | SCALP | 突破初期 / 窄通道 | 强趋势且不碰 EMA20（缺口 K ≥ 2）的首次浅回调 H1/L1，仅限突破后早期（≤`h1_max_bars_since_bo` 根 K）。 |
| **`FIRST_EMA_GAP`** | 首次均线缺口回踩 | SWING | 窄通道 / 宽通道 | 连续 ≥20 根 K 线不碰 EMA20 后，首次回踩均线并给出顺势信号 K，博弈趋势二次测试极值。 |
| **`BREAKOUT_PULLBACK`** | 突破回踩 | SWING | 突破 / 窄通道 | 突破关键波段后小幅回踩突破口不破，顺势接力。 |
| **`FAILED_BREAKOUT`** | 假突破反做 | SCALP | 交易区间 / 宽通道 | 刺破区间或波段边界后迅速收回区间内，反向做回归。 |
| **`TR_FADE`** | 区间边缘高抛低吸 | SCALP | 交易区间 | 在明确 TR 的下 1/3 做多、上 1/3 做空，目标指向区间另一侧。 |
| **`WEDGE_REVERSAL`** | 楔形三推反转 | SWING | 宽通道 / 趋势末端 | 出现三推（3 pushes）动能递减结构后的逆势反转入场。 |
| **`DOUBLE_TOP_BOTTOM`** | 双顶/双底反转 | SWING | 宽通道 / 交易区间 | 两次测试同一大波段极值失败后的二次入场反转。 |
| **`MTR`** | 主要趋势反转（Major Trend Reversal） | SWING | 趋势转折 | 先跌破趋势线/EMA，再反抽测试前高形成 LH（或前低形成 HL）后的大级别反转。 |
| **`BO_FOLLOW_THROUGH`** | 突破跟进（Breakout Follow-Through） | SWING | 突破启动期 | 突破后 0~1 根 K 内出现强同向趋势 K（非高潮）收破小波段极值，顺势捕捉趋势启动段。 |
| **`TR_BREAKOUT`** | 成熟区间突破（Trading Range Breakout） | SWING | 区间突破 | 严格基于前一根 K 线的区间快照 `prev_tr`（零前视），强趋势 K 收破成熟 TR 边界 ≥ `tr_bo_min_close_beyond_atr`×ATR 时顺势突破。 |
| **`COMPRESSION_BREAKOUT`** | 窄幅压缩突破（Tight Flag / `ii` Coil BO） | SWING | 窄幅蓄势突破 | 严格基于突破前 `comp_lookback` 根已收盘 K 线计算的压缩箱体（零前视，含 `ii`/`ioi` 缩量蓄势），在强趋势 K 决定性收破箱体边界 ≥ `comp_min_break_atr`×ATR 且未远离均线时顺势入场。 |

### `pa_v2` 四大 Setup 与 `pa_v1_mvp` 三大场景

| 策略 | Setup / 场景名 | 核心逻辑简述 |
| :--- | :--- | :--- |
| `pa_v2` | **`H2_L2_PULLBACK`** | 顺 1H 结构趋势，执行周期回踩 EMA20 的 H2/L2（强趋势允许 H1）。 |
| `pa_v2` | **`BO_RETEST_FLIP`** | 突破 1H KeyZone 后回踩确认支撑阻力互换（Flip）。 |
| `pa_v2` | **`FAILED_BO_SWEEP`** | 假突破扫流动性（Sweep）后收回 KeyZone 内部反做。 |
| `pa_v2` | **`MTR_REVERSAL`** | 1H 出现 CHoCH 后在次高/次低点顺新方向反转入场。 |
| `pa_v1_mvp` | **`BREAKOUT_AIL`** | 1H 强突破状态 + 5m 连续 2 根同向 K 线市价追入。 |
| `pa_v1_mvp` | **`TREND_PULLBACK`** | 1H 趋势状态 + 5m 回踩 EMA20 出现吞没反转 K，挂突破单。 |
| `pa_v1_mvp` | **`RANGE_SWEEP`** | 1H 震荡状态 + 5m 假突破 1H KeyZone 后收回，挂突破单固定止盈。 |

---

## 1.3 订单执行、仓位管理与风控术语

### 订单类型与状态机

| 术语 / 枚举值 | 中文名 | 含义 |
| :--- | :--- | :--- |
| **`STOP_MARKET`** | 突破止损单（触发市价） | 价格突破信号 K 极值外 1 tick 时触发市价成交（按 Taker + 滑点计费），用于确认动能启动。 |
| **`LIMIT`** | 限价单 | 挂在指定价格等待成交（按 Maker 计费），常用于止盈或回撤挂单入场。 |
| **`MARKET`** | 市价单 | 立即按当前盘口成交（按 Taker + 滑点计费）。 |
| **TTL (`entry_ttl_bars`)** | 挂单有效期 | 突破/限价入场单最多等待几根 K 线，超时未成交则自动撤单。 |
| **`cancel_if_price_breaks`** | 挂单失效价 | 入场单尚未触发前，若价格先反向跌破信号 K 另一端极值，说明形态失效，立即撤单。 |
| **`FIXED_LIMIT_TP`** | 固定限价全仓止盈 | 达到目标位一次性 Maker 全平（`SCALP` 默认模式）。 |
| **`PARTIAL_THEN_TRAIL`** | 分批止盈 + 追踪余仓 | 达到分批目标先平掉 `partial_close_pct` 仓位，剩余仓位保本并按结构追踪（`SWING` 默认模式）。 |
| **`TARGET_THEN_TRAIL`** | 达标转追踪 | 浮盈达到 `trail_trigger_r` 后开启追踪止损（`pa_v1_mvp` 使用）。 |
| **`BAR_EXTREME`** | K 线极值追踪 | 按最近 N 根 K 线的最低/最高价移动止损。 |
| **`STRUCTURE_SWING`** | 波段结构追踪 | 仅在入场后确认新的小波段低/高点（Minor Swing）时，留 ATR 缓冲上/下移止损，避免过早被洗出。 |
| **BE (`Move to Breakeven`)** | 移至保本位 | 浮盈达标后，将止损移至「入场价 + 手续费缓冲（`be_fee_buffer_r`）」，锁定不亏本。 |
| **`ADVISOR_PROFIT_LOCK`** | 利润棘轮锁定 | 浮盈（MFE）达到 `profit_lock_trigger_r` 时，直接将止损锁定至 `+profit_lock_sl_r × R` 并启动单调追踪，防止大浮盈大幅回吐。 |
| **Kelly Sizing (`fractional_kelly` / `adaptive_kelly`)** | 分数凯利 / 自适应贝叶斯凯利仓位 | 按净费损赔率计算凯利最优下注比例 $f^* = \max(0,\, p - (1-p)/b_{\text{net}})$，乘以 `kelly_fraction` 并夹紧在 `[kelly_min_risk_pct, kelly_max_risk_pct]`；`adaptive_kelly` 使用经验贝叶斯将近期实际交易胜率/盈亏比向先验收缩，并叠加账户回撤阶梯降仓（回撤 ≥ 阈值缩至 `0.65×`，≥ 2 倍阈值缩至 `0.40×`）。 |
| **CloseReason** | 平仓原因 | `INITIAL_SL`（初始止损）、`LIMIT_TP`（限价止盈）、`TRAILING_SL`（追踪止损）、`PREMISE_INVALID`（前提失效/强反转离场）、`TIME_STOP`（时间止损）、`RISK_KILL`（风控强平）、`MANUAL`（手动）。 |

### 风控拒绝原因码速查（`PortfolioRiskGate`）

当信号状态显示 `REJECTED` 时，对应 [portfolio_gate.py](../src/quant_engine/risk/portfolio_gate.py) 的 6 道硬风控关卡：

| 拒绝原因码 | 所属关卡 | 触发条件与含义 |
| :--- | :--- | :--- |
| **`DUPLICATE_SIGNAL`** | 1. 去重 | `signal_id` 已处理过，防重复下单。 |
| **`STALE_WEBHOOK_SIGNAL`** | 1. 时效 | Webhook 信号延迟超过 `max_signal_staleness_ms`。 |
| **`UNKNOWN_SYMBOL`** | 1. 合约 | 交易对未在 `symbols` 合约规格表中注册。 |
| **`DAILY_HALT`** | 2. 日熔断 | 账户已触发当日熔断或净值 ≤ 0。 |
| **`DAILY_LOSS_LIMIT`** | 2. 日熔断 | 当日已实现亏损达到 `-equity × daily_loss_limit_pct`。 |
| **`MAX_CONSECUTIVE_LOSSES`** | 2. 日熔断 | 连续亏损笔数达到 `max_consecutive_losses`。 |
| **`INVALID_SL_DISTANCE`** | 3. 止损检查 | 入场价或止损距离 ≤ 0。 |
| **`SL_TOO_TIGHT`** | 3. 止损过窄 | 止损百分比 `stop_dist / entry_price < min_stop_loss_pct`（防噪音扫损与高费损）。 |
| **`SL_TOO_WIDE`** | L5 止损过宽 | `pa_v2.1` L5 计划器拒绝码：止损距离超过 `max_sl_atr × ATR`（当 `max_sl_atr > 0` 时启用）。 |
| **`FEE_TO_RISK_TOO_HIGH`** | 3b. 费损比 | 预估往返手续费+滑点占 1R 比例超过 `max_fee_to_risk_ratio`。 |
| **`BLOCKED_BY_HTF_ZONE`** | 4. 盈亏空间 | 前方反向关键位已经在入场价之内（剩余空间 ≤ 0）。 |
| **`INSUFFICIENT_RR_SPACE`** | 4. 盈亏空间 | 到达最近反向关键位或止盈目标的空间不足 `min_rr_ratio`。 |
| **`BELOW_MIN_NOTIONAL`** | 5. 仓位计算 | 按风险算出的下单数量舍入后为 0 或名义价值低于交易所 `min_notional`。 |
| **`MAX_POSITIONS_PER_SYMBOL`** | 6. 并发限制 | 该品种当前持仓/挂单数已达 `max_positions_per_symbol`。 |
| **`MAX_POSITIONS_PER_TF`** | 6. 周期并发限制 | 单品种多周期并行模式下，同一 `(symbol, timeframe_pair)` 的持仓/挂单数已达 `max_positions_per_tf`。 |
| **`HEDGE_NOT_ALLOWED`** | 6. 对冲限制 | `allow_hedge=false` 且该品种已有反向持仓。 |
| **`PORTFOLIO_RISK_CAP`** | 6. 组合风险 | 所有持仓潜在止损总和 + 新单风险超过 `max_portfolio_risk_pct`。 |
| **`CORRELATED_RISK_CAP`** | 6. 相关性风险 | 同相关性组（如 `CRYPTO_MAJOR` 的 BTC+ETH 或 `PRECIOUS_METAL` 的 XAU+XAG）同方向风险总和超过 `max_correlated_risk_pct`。 |

### 费用与滑点术语

| 术语 | 默认值 | 含义 |
| :--- | :--- | :--- |
| **Maker Fee (`maker_fee_rate`)** | `0.0002` (0.02%) | 限价挂单提供流动性时支付的手续费率。 |
| **Taker Fee (`taker_fee_rate`)** | `0.0005` (0.05%) | 市价/突破止损单吃单成交时支付的手续费率。 |
| **Slippage (`slippage_bps`)** | `2` (0.02%) | 吃单滑点，单位为基点（1 bp = 0.01% = 0.0001）。 |
| **Funding Rate (`funding_rate_8h`)** | `0` | 永续合约每 8 小时结算一次的资金费率。 |

---

## 1.4 回测评估与进化系统术语

| 术语 / 缩写 | 中文名 | 含义 |
| :--- | :--- | :--- |
| **Expectancy R** | 单笔 R 期望 | 所有已平仓交易的平均净盈亏 R 值，衡量策略核心盈利能力。 |
| **MFE / MAE** | 最大有利/不利偏移 | Maximum Favorable / Adverse Excursion（以 R 计），分别表示持仓期间曾达到的最大浮盈和最大浮亏。 |
| **MFE Capture** | 浮盈捕获率 | 最终平仓盈利 R 占持仓期间最大浮盈 MFE 的比例，用于诊断是否过早止盈或回吐过多。 |
| **Max Drawdown R** | 最大回撤（R 计） | 累计 R 曲线从最高点到随后最低点的最大回落幅度。 |
| **Calmar Ratio** | 卡玛比率 | 收益与最大回撤的比值，越高代表单位回撤换取的收益越优。 |
| **IS / OOS** | 样本内 / 样本外 | In-Sample（训练集，如前 70% 数据用于调参）与 Out-of-Sample（测试集，后 30% 数据用于检验过拟合）。 |
| **WFO** | 滚动前向优化 | Walk-Forward Optimization，将数据切分为多折滚动做 IS 优化 + OOS 验证，检验参数跨周期稳健性。 |
| **Drift Severity** | 策略漂移告警等级 | 监控实盘/近期表现相对基准是否退化：`GREEN`（正常）、`YELLOW`（预警）、`RED`（严重漂移）。 |
| **MC95 MaxDD** | 蒙特卡洛 95 分位最大回撤 | 对已结算交易收益率序列执行 1,000 次自助重采样（Bootstrap），取最差 5% 路径的最大回撤值，衡量尾部连亏风险。 |

---

## 1.5 加密货币事件合约（Event Contract）核心术语

| 术语 / 枚举值 | 中文名 | 含义与计算方式 |
| :--- | :--- | :--- |
| **Event Contract** | 二元事件合约 | 针对标的资产在固定时间窗口（如 Gate `5m` / `15m`）到期时的涨跌方向进行交易的无杠杆概率衍生品，获胜每份兑付 `1.00 USDT`，失败归 `0 USDT`。 |
| **CLOB Probability Pricing** | 订单簿概率定价 | Gate 事件合约无固定赔率，看涨（Up）/ 看跌（Down）份额在 `0.01~0.99 USDT` 间由真实订单簿撮合，价格即市场隐含概率。 |
| **Gate Event Fee Formula** | Gate 事件合约费率公式 | Maker 限价挂单费率 `0%`、到期结算费率 `0%`；Taker 吃单费率 `qty × 0.07 × p × (1 - p)`（`p=0.50` 时为 `0.0175 USDT/张`）。 |
| **`SPOT_INDEX` / `TWAP_60S`** | 双结算基准轨道 | Gate 提供 Chainlink Top-of-Book 现货中间价（`SPOT_INDEX`）与 Chainlink 60s 时间加权均价（`TWAP_60S`，平局判涨）两套结算基准。 |
| **Bare Equal-Stake EV** | 裸等额数学期望 | 剥离仓位放大/阶梯复利效应后，每投入 `1 USDT` 本金的平均净收益率；用于验证底层因子在零仓位技巧下具备真实正期望。 |
| **Brier Score / ECE** | 布莱尔分数 / 期望校准误差 | 衡量概率预测模型准确度与校准度的指标：$\text{Brier} = \frac{1}{N}\sum(\hat{p}_i - y_i)^2$（随机基线 `0.25`，越低越好）；ECE 为分箱预测概率与真实胜率的加权绝对偏差。 |
| **Purged WFO** | 隔离带滚动前进优化 | 训练集与验证/测试窗口之间强制插入 `purge_windows` 隔离带，杜绝相邻窗口重叠导致的序列信息泄露。 |
| **Dual-Horizon (`5m+15m`)** | 双周期事件合约组合 | 在同一账户与共享风控护栏下并行运行 `5m` 高频基差引擎与 `15m` 高胜率集成引擎，通过时间尺度分散大幅提高夏普比率并压低 MC95 回撤。 |

---

# 第二部分：策略参数详解（按策略分组）

## 2.1 参数继承与覆盖优先级

在 `StrategyProfileConfig`（[config.py](../src/quant_engine/config.py)）与 [settings.example.yaml](../config/settings.example.yaml) 中，采用 **策略中心化分块结构（风控 : 策略 : 个股 = 1 : 1 : N）**，所有核心配置聚合在 `strategy.strategies.<策略名>` 下按模块分块（`risk` / `params` / `profiles` / `symbols`）：

- **风控参数继承链（后者覆写前者）**：
  - 全局默认 `risk`（或 `--risk-level` 指定的 `risk_presets`） → **`strategy.strategies.<策略>.risk`（1:1 策略风控）** → **`strategy.strategies.<策略>.symbols.<个股>.risk`（1:N 个股风控微调，留空则直接继承策略风控）**。
- **策略参数继承链（后者覆写前者）**：
  - **Layer -1（1 × N）**：`strategy.base_params`（跨策略共享底层参数：`ema_period`、`atr_period`、`sl_buffer_atr`、`entry_ttl_bars`、`min_bars_between_signals`、`be_trigger_r`、`be_fee_buffer_r`、`partial_close_pct`、`time_stop_bars`）。
  - **Layer 0**：`strategy.strategies.<策略>.params`（各策略独有参数完整基线，与 `base_params` 合并 100% 覆盖 `PaV21Config` 全部参数）。
  - **Layer 1 & 2**：`asset_class_profiles` → `symbol_overrides`。
  - **Layer 3**：`profiles.<档位>`（显式指定 `--strategy-level` 时）或 `symbols.<个股>.params` + `symbols.<个股>.tf_params.<周期>`（支持为每个品种通过 `exec_tfs` 配置独立的多周期列表及周期级参数微调）。
  - **外部显式传入的 `active_snapshot` / CLI 参数** — 最高优先级。

---

## 2.2 公共风控参数（`RiskConfig` / `PortfolioRiskGate`）

所有策略生成的 `TradePlan` 均需经过 `PortfolioRiskGate` 统一风控审批（定义于 [config.py](../src/quant_engine/config.py#L134-L185)）。

| 参数名 | 类型 | 默认值 (Moderate) | 保守 / 激进预设 | 含义与调参影响 |
| :--- | :--- | :--- | :--- | :--- |
| `risk_per_trade_pct` | Decimal | `0.01` (1.0%) | `0.005` / `0.02` | `sizing_mode=fixed` 时的单笔净值风险比例（1R 对应的账户资金占比）。 |
| `sizing_mode` | str | `"fixed"` | `"fixed"` / `"fixed"` | 仓位管理模式：`fixed`（固定比例）、`fractional_kelly`（校准先验分数凯利）、`adaptive_kelly`（经验贝叶斯滚动凯利）。 |
| `kelly_fraction` | Decimal | `0.25` | — | 凯利分数折减系数（如 `0.10~0.25` 对应 1/10~1/4 凯利，压低高波动尾部回撤）。 |
| `kelly_min_risk_pct` / `kelly_max_risk_pct` | Decimal | `0.005` / `0.025` | — | 凯利模式下单笔风险的硬下限与硬上限，杜绝过度下注或归零停机。 |
| `kelly_default_win_rate` / `kelly_default_payoff_r` | Decimal | `0.48` / `2.00` | — | 策略校准后的先验胜率与平均盈亏比，用于冷启动及贝叶斯收缩锚点。 |
| `kelly_max_payoff_r` | Decimal | `3.00` | — | 凯利计算时的赔率上限封顶，防止极值暴涨单误导仓位放大。 |
| `kelly_prior_weight` / `kelly_lookback_trades` | int | `20` / `40` | — | `adaptive_kelly` 模式下先验虚拟样本权重与滚动回看已平仓交易窗口长度。 |
| `drawdown_reduce_threshold_pct` | Decimal | `0.08` (8.0%) | — | 回撤自适应降仓阈值（`0` = 关闭）：账户回撤 ≥ 阈值时风险缩至 `0.65×`，≥ 2 倍阈值时缩至 `0.40×`。 |
| `max_portfolio_risk_pct` | Decimal | `0.025` (2.5%) | `0.012` / `0.060` | 账户所有在途持仓/挂单的潜在止损风险总上限。 |
| `max_correlated_risk_pct` | Decimal | `0.018` (1.8%) | `0.008` / `0.040` | 同相关性组（如 `CRYPTO_MAJOR` 下的 BTC+ETH、`PRECIOUS_METAL` 下的 XAU+XAG）同方向的风险上限。 |
| `max_positions_per_symbol` | int | `0`（不限） | `0` / `0` | 单一交易对最多同时存在的持仓/挂单总数；`0` 表示**不限制单品种并发单数**（支持如 `5m+15m` 跨周期与同周期多单并发，由 `max_portfolio_risk_pct` 与 `max_correlated_risk_pct` 统一风控兜底）；设为正整数（如 `1` 或 `2`）则启用硬上限。 |
| `max_positions_per_tf` | int | `0`（不限） | `0` / `0` | 单一 `(symbol, timeframe_pair)` 周期轨道允许的最大同时持仓/挂单数；`0` 表示**不限制同周期并发单数**，V3 冠军默认设为 `2`（允许同周期最多 2 笔顺势加仓并保留跨周期独立额度）。 |
| `tf_risk_multipliers` | `dict[str, Decimal]` | `{}` | `{}` / `{}` | 按周期标签缩放单笔有效风险比例的跨周期凯利权重表（如 V3 冠军 `{"1h": "0.45", "4h": "1.10", "1d": "0.90"}`，防止短周期高频信号抢占长周期同向相关性风控预算）。 |
| `allow_hedge` | bool | `true` | `true` / `true` | 是否允许同一交易对多周期/多单并发时同时持有多空双向仓位（默认开启，避免大周期多单阻塞小周期反转空单）。 |
| `min_stop_loss_pct` | Decimal | `0.0025` (0.25%) | `0.0035` / `0.0025` | 最小止损距离百分比（`stop_dist / entry_price`）。低于此值直接触发 `SL_TOO_TIGHT` 拒绝。 |
| `max_fee_to_risk_ratio` | Decimal | `0.15` (15%) | `0.14` / `0.15` | 预估往返摩擦成本占 1R 的最大比例；设为 `0` 或 `>=1` 可关闭。超过则触发 `FEE_TO_RISK_TOO_HIGH`。 |
| `min_rr_ratio` | Decimal | `1.5` | `1.5` / `1.5` | 到达最近反向关键位或止盈目标所需的最小盈亏比空间，不足触发 `INSUFFICIENT_RR_SPACE`。 |
| `daily_loss_limit_pct` | Decimal | `0.03` (3.0%) | `0.015` / `0.04` | 当日已实现亏损熔断线，触及后当日禁止新开仓。 |
| `max_consecutive_losses` | int | `5` | `3` / `6` | 连续亏损次数熔断线，防止策略与当前行情持续失配。 |
| `max_leverage` | Decimal | `5` | `3` / `8` | 单笔下单的名义杠杆上限，防止极窄止损算出过大仓位。 |
| `max_signal_staleness_ms` | int | `10000` (10s) | `10000` / `10000` | 仅针对 `TV_WEBHOOK` 信号源的最大允许延迟毫秒数。 |

---

## 2.3 策略一：`pa_v2.1`（纯单周期 Al Brooks 引擎，支持单品种多周期独立并行 · 主力策略）

- **策略 ID**：`pa_v2.1`（架构：L0 解剖 → L1 上下文 → L2 周期 → L3 数 K → L4 十二大 Setup → L5 交易者方程 → L6 持仓顾问）
- **配置类**：`PaV21Config`（[src/quant_engine/strategy/pa_v2_1/config.py](../src/quant_engine/strategy/pa_v2_1/config.py)）
- **执行周期架构**：每个周期轨道仍严格保持纯单周期零 HTF 前视设计；同时支持按品种通过 `exec_tfs` 配置 1 至多个周期并行运行（支持 `BTCUSDT` / `ETHUSDT` / `XAUUSDT` / `XAGUSDT` 等标的差异化周期列表）。

### 2.3.1 L0：K 线解剖与信号 K 质量

| 参数名 | 类型 | 默认值 | 含义与调参影响 |
| :--- | :--- | :--- | :--- |
| `trend_bar_body_ratio` | Decimal | `0.50` | 判定为趋势 K（Trend Bar）的最小实体占比。调高则趋势 K 更稀缺、质量更纯。 |
| `trend_bar_clv_min` | Decimal | `0.66` | 多头趋势 K 的最小 CLV（空头对称要求 `<= 1 - trend_bar_clv_min`）。越大要求收盘越贴近极值。 |
| `doji_body_ratio` | Decimal | `0.20` | 判定为十字星（Doji）的最大实体占比，直接影响铁丝网（BARBWIRE）识别灵敏度。 |
| `climax_bar_atr` | Decimal | `2.40` | 高潮 K 线的 ATR 倍数阈值。单根振幅超过此值视为衰竭风险，拒绝作为信号 K。 |
| `min_bar_atr` | Decimal | `0.25` | 极小 K 线的 ATR 倍数下限。振幅过小的 K 线缺乏动能且易导致止损过窄，直接过滤。 |
| `signal_bar_clv_min` | Decimal | `0.60` | 信号 K 线的最小 CLV 门槛（`is_valid_signal_bar`）。调高可过滤弱信号 K，降低交易频次、提高胜率。 |

### 2.3.2 L1：单周期上下文与波段结构

| 参数名 | 类型 | 默认值 | 含义与调参影响 |
| :--- | :--- | :--- | :--- |
| `ema_period` | int | `20` | 核心均线周期，Al Brooks 体系标准为 EMA20。 |
| `slow_ema_period` | int | `0` | 可选同周期慢均线周期（`0` = 关闭；`>0` 时在单周期上构建慢 EMA 用于趋势过滤，零前视）。 |
| `slow_ema_filter_mode` | str | `"off"` | 慢均线过滤模式：`off`（关闭）、`all`（全部 Setup 需顺慢均线）、`trend_only`（仅顺势 Setup 过滤）。 |
| `require_slow_ema_warmup` | bool | `false` | 开启后，当 `slow_ema_period > 0` 且慢均线过滤生效时，慢均线尚未完成种子初始化前（`None`）不产生未过滤冷启动信号。 |
| `slow_ema_align_ema20` | bool | `false` | 开启后，顺慢均线过滤同时要求快慢均线栈同向排列（多头要求 `EMA20 >= SlowEMA`，空头要求 `EMA20 <= SlowEMA`），消除均线缠绕期双向拉锯。 |
| `min_ema_slope_atr` | Decimal | `0` | 顺势信号最小 `EMA20` 斜率门槛（以每根 K 线 ATR 归一化计，`0` = 关闭；如 `1h` 战术层设 `0.05` 过滤走平震荡）。 |
| `atr_period` | int | `14` | 波动率 ATR 计算周期，用于止损缓冲、追踪缓冲及 K 线大小归一化。 |
| `ema_slope_lookback` | int | `10` | 计算 EMA 斜率所回看的 K 线根数。 |
| `minor_swing_lr` | int | `2` | 小波段极值（Minor Swing）的左右确认 K 线数（各 2 根），用于结构追踪止损和微结构识别。 |
| `major_swing_lr` | int | `5` | 大波段极值（Major Swing）的左右确认 K 线数（各 5 根），用于识别趋势主结构、双顶底和 MTR。 |
| `tr_lookback` | int | `24` | 交易区间（Trading Range）检测的滚动窗口长度。 |
| `tr_overlap_threshold` | Decimal | `0.50` | 判定进入交易区间所需的 K 线平均重叠度下限。 |
| `tr_ema_slope_max_atr` | Decimal | `0.08` | 判定交易区间时允许的 EMA 最大斜率（以 ATR 计），斜率绝对值小于此值说明均线走平。 |
| `ema_gap_streak_min` | int | `20` | 触发 `FIRST_EMA_GAP` 形态前，要求连续不碰 EMA20 的最少缺口 K 线根数。 |

### 2.3.3 L2：Always-In 与 5 态市场周期

| 参数名 | 类型 | 默认值 | 含义与调参影响 |
| :--- | :--- | :--- | :--- |
| `ai_consec_trend_bars` | int | `2` | 触发 Always-In 方向翻转（AIL/AIS）与 `BREAKOUT` 所需连续强趋势 K 数量。 |
| `single_bar_bo_atr` | Decimal | `0` | 单根爆发翻转阈值（`0` = 关闭；`>0` 时单根强趋势 K 实体 ≥ 该 ATR 倍数且突破极值即可立即翻转 Always-In，消除滞后）。 |
| `preserve_ai_with_slow_ema` | bool | `false` | 开启后，当价格在同周期慢 EMA 顺势侧形成浅旗形整理时，不因短暂 `tr.active` 将 Always-In 清零为 `NEUTRAL`。 |
| `tight_channel_max_pb_atr` | Decimal | `1.30` | 窄通道（`TIGHT_CHANNEL`）允许的最大回调深度（以 ATR 计）；超过则降级为宽通道。 |
| `barbwire_lookback` | int | `5` | 铁丝网（`BARBWIRE`）检测窗口长度（最近 N 根 K 线）。 |
| `barbwire_doji_count` | int | `3` | 窗口内达到该数量的十字星且高重叠时，触发铁丝网禁入区。 |
| `barbwire_overlap_min` | Decimal | `0.62` | 判定铁丝网所需的最低 K 线重叠度。 |

### 2.3.4 L4：十二大 Setup 开关与阈值参数

| 参数名 | 类型 | 默认值 | 含义与调参影响 |
| :--- | :--- | :--- | :--- |
| `enable_h2_l2_ema` | bool | `true` | 是否启用 **H2/L2 均线二次回调**（核心顺势波段形态）。 |
| `enable_h3_l3_flag` | bool | `false` | 是否允许 `H2_L2_EMA` 捕获三推旗形回调买/卖点（H3/L3 Wedge Flag）。 |
| `enable_h1_l1_tight` | bool | `true` | 是否启用 **H1/L1 窄通道首次浅回调**（高胜率剥头皮形态）。 |
| `enable_first_ema_gap` | bool | `true` | 是否启用 **首次均线缺口回踩**（强单边后首踩 EMA20）。 |
| `enable_breakout_pullback` | bool | `true` | 是否启用 **突破回踩**。 |
| `enable_failed_breakout` | bool | `true` | 是否启用 **假突破反做**（区间/波段假破收回）。 |
| `enable_tr_fade` | bool | `false` | 是否启用 **交易区间高抛低吸**。 |
| `enable_wedge_reversal` | bool | `true` | 是否启用 **楔形三推反转**（末端逆势波段形态）。 |
| `enable_double_top_bottom` | bool | `true` | 是否启用 **双顶/双底反转**。 |
| `enable_mtr` | bool | `true` | 是否启用 **主要趋势反转（MTR）**。 |
| `enable_bo_follow_through` | bool | `false` | 是否启用 **突破跟进（`BO_FOLLOW_THROUGH`）**。 |
| `enable_tr_breakout` | bool | `false` | 是否启用 **成熟区间突破（`TR_BREAKOUT`）**。 |
| `enable_compression_breakout` | bool | `false` | 是否启用 **窄幅压缩突破（`COMPRESSION_BREAKOUT`）**，捕捉旗形/`ii` 缩量蓄势后的爆发起点。 |
| `min_bars_between_signals` | int | `2` | 两次发出信号之间的最小冷却 K 线数，防止连续信号扎堆。 |
| `entry_ttl_bars` | int | `3` | 突破单/限价单入场挂单的最大存活 K 线数，超时未触发则撤单。 |
| `h2_near_ema_atr` | Decimal | `0.85` | `H2_L2_EMA` 判定“回踩接近 EMA20”的最大 ATR 距离容差。 |
| `h1_max_bars_since_bo` | int | `8` | `H1_L1_TIGHT` 允许在突破后最多多少根 K 线内触发。 |
| `bo_pb_min_break_atr` | Decimal | `0.20` | `BREAKOUT_PULLBACK` 要求突破大波段极值的最小实体净超出幅度（ATR 倍数）。 |
| `fbo_min_range_atr` | Decimal | `0.35` | `FAILED_BREAKOUT` 反转信号 K 的最小振幅门槛（ATR 倍数）。 |
| `tr_discipline_mode` | str | `"strict"` | 交易区间位置纪律：`strict`（始终仅允许在区间外 1/3 入场）或 `relaxed`（处于活跃趋势周期且顺 AI 时不受残留 `tr.active` 拦截）。 |
| `tr_bo_min_bars_in_range` | int | `12` | `TR_BREAKOUT` 要求前一根快照区间 `prev_tr` 至少持续的 K 线根数。 |
| `tr_bo_min_close_beyond_atr` | Decimal | `0.20` | `TR_BREAKOUT` 要求收盘突破 `prev_tr` 上/下沿的最小净距离（ATR 倍数）。 |
| `comp_lookback` | int | `6` | `COMPRESSION_BREAKOUT` 统计突破前压缩箱体的历史 K 线根数（严格不含当前 K）。 |
| `comp_max_height_atr` | Decimal | `2.40` | `COMPRESSION_BREAKOUT` 判定为窄幅蓄势的最大箱体高度（ATR 倍数；若含 `ii`/`ioi` 允许放宽 1.35×）。 |
| `comp_min_break_atr` | Decimal | `0.15` | `COMPRESSION_BREAKOUT` 要求突破 K 收盘净超出箱体边界的最小 ATR 倍数。 |
| `max_ema_dist_atr` | Decimal | `0` | 过热追高保护（`0` = 关闭；`>0` 时拒绝收盘远离 EMA20 超过该 ATR 倍数的动量突破单）。 |

### 2.3.5 L5：交易者方程、止损几何、对向封顶与入场/出场模式

| 参数名 | 类型 | 默认值 | 含义与调参影响 |
| :--- | :--- | :--- | :--- |
| `sl_buffer_atr` | Decimal | `0.25` | 初始结构止损在信号 K / 结构极值之外额外加放的 ATR 缓冲倍数。 |
| `min_sl_atr` | Decimal | `0` | 最小止损距离下限（ATR 倍数，`0` = 关闭）。适当调大可防噪音扫损并降低费损占比。 |
| `max_sl_atr` | Decimal | `0` | 最大止损距离上限（ATR 倍数，`0` = 关闭）。超过则直接以 `SL_TOO_WIDE` 拒单。 |
| `opposing_cap_mode` | str | `"nearest"` | 前方反向关键位封顶策略：`nearest`（最近位封顶）、`skip_with_trend`（顺势趋势态忽略弱摆动）、`tr_only`（仅震荡区间态封顶，趋势态不截断）、`off`（不做对向封顶）。 |
| `opposing_min_touches` | int | `1` | `opposing_cap_mode=skip_with_trend` 下，顺势方向仅承认触碰次数 ≥ 该值的关键位。 |
| `use_measured_move_target` | bool | `false` | 突破类 Setup 是否使用突破腿/区间高度的测量目标（Measured Move）作为 `target_hint`。 |
| `entry_order_mode` | str | `"stop"` | 非限价 Setup 的入场执行方式：`stop`（信号 K 极值外 1 tick 挂 `STOP_MARKET`）、`market_close`（信号 K 收盘市价入场）、`limit_pullback`（信号 K 回撤位挂 Maker `LIMIT`，降低 70% 入场摩擦）。 |
| `limit_entry_retrace` | Decimal | `0.38` | `entry_order_mode=limit_pullback` 时的信号 K 回撤比例（0.05~0.85）。 |
| `swing_exit_mode` | str | `"partial_trail"` | 波段 Setup 出场模式：`partial_trail`（分批限价止盈+余仓追踪）或 `fixed_tp`（全仓固定 Maker 限价止盈）。 |
| `scalp_target_r` | Decimal | `1.50` | 剥头皮（`SCALP`）风格的默认全仓限价止盈倍数（R）。 |
| `swing_target_r` | Decimal | `2.20` | 波段（`SWING`）风格的默认参考目标倍数（R）。 |
| `partial_close_pct` | Decimal | `0.50` | 波段 `partial_trail` 模式触及分批止盈位时，先限价平掉的仓位比例。 |
| `partial_r_min` | Decimal | `1.20` | 分批止盈位的最小 R 下限。 |
| `partial_r_frac` | Decimal | `0.65` | 分批止盈位相对总目标 `reward_r` 的比例系数。 |
| `min_ev_r` | Decimal | `0.02` | 交易者方程净期望 `EV_R` 的最低放行门槛。 |
| `wr_tight_trend` | Decimal | `0.58` | 先验胜率：`H1_L1_TIGHT`、`FIRST_EMA_GAP`、以及窄通道下的 `H2_L2_EMA`。 |
| `wr_broad_pullback` | Decimal | `0.52` | 先验胜率：宽通道下的 `H2_L2_EMA`。 |
| `wr_breakout_pb` | Decimal | `0.55` | 先验胜率：`BREAKOUT_PULLBACK`。 |
| `wr_tr_fade` | Decimal | `0.56` | 先验胜率：`TR_FADE`。 |
| `wr_failed_bo` | Decimal | `0.58` | 先验胜率：`FAILED_BREAKOUT`。 |
| `wr_reversal_2nd` | Decimal | `0.42` | 先验胜率：逆势反转类（`MTR`、`WEDGE_REVERSAL`、`DOUBLE_TOP_BOTTOM`）。 |
| `wr_bo_follow` | Decimal | `0.50` | 先验胜率：`BO_FOLLOW_THROUGH`。 |
| `wr_tr_breakout` | Decimal | `0.48` | 先验胜率：`TR_BREAKOUT`。 |
| `wr_comp_breakout` | Decimal | `0.52` | 先验胜率：`COMPRESSION_BREAKOUT`。 |

### 2.3.6 L6：PA 驱动持仓顾问（PositionAdvisor）

| 参数名 | 类型 | 默认值 | 含义与调参影响 |
| :--- | :--- | :--- | :--- |
| `be_trigger_r` | Decimal | `1.20` | 浮盈（MFE）达到该 R 值且出现顺势 K 线时，将止损移至保本含费位（设为 `9.90` 等大值可禁用过早保本）。 |
| `be_fee_buffer_r` | Decimal | `0.08` | 移至保本位时，在入场价有利方向多加的 R 缓冲，用于覆盖双边手续费与滑点。 |
| `profit_lock_trigger_r` | Decimal | `0` | 利润棘轮触发门槛（`0` = 关闭；`>0` 时，一旦浮盈 MFE 达到该 R 值即自动将止损抬升至 `+profit_lock_sl_r × R` 并启动追踪）。 |
| `profit_lock_sl_r` | Decimal | `0.40` | 利润棘轮触发后锁定的最小浮盈 R 倍数。 |
| `trail_mode` | str | `"minor_swing"` | 追踪止损算法：`minor_swing`（入场后新小波段极值）、`atr`（基于持仓后已收盘极值的吊灯 ATR 追踪）、`ema`（沿 EMA20 追踪）。 |
| `trail_buffer_atr` | Decimal | `0.15` | `minor_swing` / `ema` 追踪模式下预留的 ATR 缓冲倍数。 |
| `trail_atr_mult` | Decimal | `2.50` | `trail_mode=atr` 吊灯追踪模式下的 ATR 距离倍数。 |
| `time_stop_bars` | int | `24` | 时间止损阈值：持仓达到该 K 线数且最大浮盈仍 `< time_stop_min_mfe_r` 时，主动平仓。 |
| `time_stop_min_mfe_r` | Decimal | `0.5` | 触发时间止损的最大浮盈门槛（R）。 |
| `enable_weak_ft_tighten` | bool | `false` | 衰竭弱跟进收紧开关：入场后 1~2 根 K 线内，若单笔风险 `> 1.8×ATR` 且出现强反向跟进 K，则主动收紧止损。 |
| `enable_strong_reversal_exit` | bool | `true` | 强反转提前离场总开关。 |
| `enable_ai_flip_exit` | bool | `true` | Always-In 反向翻转离场子开关（仅在 `enable_strong_reversal_exit=true` 时生效）。 |
| `reversal_exit_adverse_bars` | int | `2` | 触发强反向趋势 K 提前离场所需的连续不利趋势 K 根数。 |
| `reversal_exit_max_bars_held` | int | `8` | 强反向趋势 K 提前离场仅在持仓 ≤ 该根 K 线内生效。 |

### 2.3.7 三档预设参数对比

经 4 折 WFO + 联合组合寻优校准的三档官方策略预设（通过 `--strategy-level` 或界面选择）：

| 关键差异参数 | 保守 (`conservative`) | 中等 (`moderate`) | 激进 (`aggressive`) |
| :--- | :--- | :--- | :--- |
| 启用 Setup 数量 | 6（关 BO_PB / TR_FADE / DT_DB） | 6（同保守） | 8（开 TR_FADE / DT_DB） |
| `trend_bar_body_ratio` | `0.60` | `0.60` | `0.48` |
| `trend_bar_clv_min` / `signal_bar_clv_min` | `0.64` / `0.62` | `0.60` / `0.58` | `0.60` / `0.52` |
| `min_ev_r` | `0.05` | `0.02` | `0.00` |
| `sl_buffer_atr` | `0.15` | `0.15` | `0.20` |
| `scalp_target_r` / `swing_target_r` | `1.60` / `2.20` | `1.80` / `2.40` | `2.00` / `2.60` |
| `partial_close_pct` | `0.70` | `0.60` | `0.50` |
| `be_trigger_r` / `be_fee_buffer_r` | `1.40` / `0.10` | `1.60` / `0.10` | `1.60` / `0.08` |
| `trail_buffer_atr` | `0.15` | `0.12` | `0.15` |
| `time_stop_bars` | `16` | `20` | `28` |
| `entry_ttl_bars` / `min_bars_between_signals` | `2` / `3` | `2` / `2` | `3` / `1` |
| `enable_weak_ft_tighten` / `enable_strong_reversal_exit` | `true` / `false` | `true` / `false` | `false` / `false` |

---

## 2.4 策略二：`pa_v2`（多周期 5 层价格行为引擎）

- **策略 ID**：`pa_v2`（默认执行周期 `15m` + 上下文周期 `1h`）
- **配置类**：`PaV2Config`（[src/quant_engine/strategy/pa_v2/engine.py](../src/quant_engine/strategy/pa_v2/engine.py#L73-L135)）

### 2.4.1 Setup 开关参数

| 参数名 | 类型 | 默认值 | 含义 |
| :--- | :--- | :--- | :--- |
| `enable_h2_l2` | bool | `true` | 是否启用 `H2_L2_PULLBACK`（顺 1H 趋势的二次回调）。 |
| `enable_bo_retest` | bool | `true` | 是否启用 `BO_RETEST_FLIP`（1H 关键位突破回踩互换）。 |
| `enable_failed_bo_sweep` | bool | `true` | 是否启用 `FAILED_BO_SWEEP`（假突破扫流动性回归）。 |
| `enable_mtr_reversal` | bool | `false` | 是否启用 `MTR_REVERSAL`（1H CHoCH 后的主要趋势反转，默认关闭）。 |
| `allow_h1_in_strong_trend` | bool | `true` | 在 `STRONG_TREND` 状态下是否放宽 H2/L2，允许首次回调 H1/L1 入场。 |

### 2.4.2 信号 K 质量评分参数

| 参数名 | 类型 | 默认值 | 含义 |
| :--- | :--- | :--- | :--- |
| `min_clv` | Decimal | `0.60` | 信号 K 线收盘位置（CLV）最低要求。 |
| `min_body_ratio` | Decimal | `0.50` | 趋势实体型信号 K 的最低实体占比。 |
| `min_wick_ratio` | Decimal | `0.45` | 反转针形（Pin Bar）信号 K 的最低影线占比。 |
| `min_bar_atr` | Decimal | `0.35` | 信号 K 振幅下限（ATR 倍数），过滤过小噪音 K。 |
| `max_bar_atr` | Decimal | `2.40` | 信号 K 振幅上限（ATR 倍数），过滤高潮衰竭 K。 |

### 2.4.3 入场与止损参数

| 参数名 | 类型 | 默认值 | 含义 |
| :--- | :--- | :--- | :--- |
| `sl_buffer_atr` | Decimal | `0.15` | 初始结构止损在结构极值外附加的 ATR 缓冲倍数。 |
| `entry_mode` | str | `"STOP_CONFIRM"` | 入场方式：`STOP_CONFIRM`（信号 K 极值外挂突破单）或 `LIMIT_RETRACE`（回撤挂限价单）。 |
| `entry_ttl_bars` | int | `3` | 入场挂单最长等待 K 线数，超时撤单。 |

### 2.4.4 止盈、保本、追踪与退出控制参数

| 参数名 | 类型 | 默认值 | 含义 |
| :--- | :--- | :--- | :--- |
| `be_trigger_r` | Decimal | `1.2` | 浮盈达到该 R 值时触发移至保本位。 |
| `be_fee_buffer_r` | Decimal | `0.08` | 移保本位时附加的手续费覆盖缓冲（R）。 |
| `partial_close_pct` | Decimal | `0.5` | 分批止盈平仓比例。 |
| `partial_target_r` | Decimal | `1.5` | 分批止盈目标倍数（R）。 |
| `fixed_tp_r` | Decimal | `1.8` | 固定全仓止盈模式（如假突破回归）的默认止盈倍数（R）。 |
| `use_limit_partial_tp` | bool | `true` | 分批止盈是否使用 Maker 限价单挂单执行。 |
| `trail_mode` | TrailMode | `STRUCTURE_SWING` | 追踪止损算法：`STRUCTURE_SWING`（波段结构）或 `BAR_EXTREME`（近期 K 线极值）。 |
| `trail_lookback_bars` | int | `4` | `BAR_EXTREME` 追踪模式下回看的 K 线根数。 |
| `time_stop_bars` | int | `24` | 持仓超时止损 K 线数。 |
| `premise_invalid_bars` | int | `2` | 触发前提失效离场所需连续反向 K 线数。 |
| `enable_premise_invalidation` | bool | `true` | 是否开启「结构前提失效」主动离场逻辑。 |
| `min_bars_between_signals` | int | `2` | 相邻信号之间的最小冷却 K 线数。 |

---

## 2.5 策略三：`pa_v1_mvp`（MVP 5m+1H 基线策略）

- **策略 ID**：`pa_v1_mvp`（零回归保留的早期基线策略，定义于 [registry.py](../src/quant_engine/strategy/registry.py#L66-L145)）
- **可配置参数**：该策略无独立参数配置类，仅通过框架层 `exec_tf`（默认 `5m`）与 `ctx_tf`（默认 `1h`）控制周期，具体交易规则为内置固定阈值：

| 场景插件 | 入场方式 | 初始止损规则 | 止盈与管理规则 |
| :--- | :--- | :--- | :--- |
| **`BREAKOUT_AIL`** | `MARKET`（连续 2 根同向 5m K，TTL=1） | `min(近3根极值 ± 0.3×ATR5, 收盘 ± 1.5×ATR5)` | `TARGET_THEN_TRAIL`：参考目标 `2.0R`，`1.0R` 触发追踪，分批 `50%` |
| **`TREND_PULLBACK`** | `STOP_MARKET`（回踩 EMA20 ± `0.3×ATR5` 吞没反转 K 极值外 1 tick，TTL=3） | `min(近4根极值 ± 0.2×ATR5, 入场 ± 1.2×ATR5)` | `TARGET_THEN_TRAIL`：参考目标 `2.0R`，`1.0R` 触发追踪，分批 `50%` |
| **`RANGE_SWEEP`** | `STOP_MARKET`（假突破 1H KeyZone 后收回，信号 K 极值外 1 tick，TTL=3） | `min(信号K极值 ± 1 tick, 入场 ± 1.2×ATR5)` | `FIXED_LIMIT_TP`：全仓固定 `1.8R` 限价止盈 |

---

## 2.6 策略四：`ec_v1`（Gate.io `5m+15m` 双周期事件合约策略）

- **策略 ID**：`ec_v1`（配置类 `EventStrategyConfig`，定义于 [config.py](../src/quant_engine/strategy/event_contract/config.py)）
- **核心参数详解**：

| 参数名 | 类型 | 默认值 | 冠军快照（`5m` / `15m`） | 含义 |
| :--- | :--- | :--- | :--- | :--- |
| `window_minutes` | int | `15` | `5` / `15` | 固定时钟事件窗口时长（分钟，支持 Gate 原生 `5m` 与 `15m`）。 |
| `settlement_track` | EventSettlementTrack | `SPOT_INDEX` | `SPOT_INDEX` | 结算基准轨道：`SPOT_INDEX`（现货最优买卖中间价）或 `TWAP_60S`（Chainlink 60s TWAP）。 |
| `execution_mode` | EventExecutionMode | `anchor_5050_hold` | `anchor_5050_hold` | 4 套可热切换冗余执行模式：`anchor_5050_hold` / `dynamic_edge_hold` / `intra_window_swing` / `hybrid_ensemble`。 |
| `sizing_mode` | EventSizingMode | `controlled_ladder` | `fixed_pct` | 3 套可热切换仓位模式：`fixed_pct`（固定比例）/ `fractional_kelly`（分数凯利）/ `controlled_ladder`（硬封顶 ≤2 阶受控阶梯）。 |
| `use_maker_entry` | bool | `false` | `false` | `false` 按保守保证成交 Taker（含 `0.07*p*(1-p)` 费率与点差）模拟；`true` 按 0% Maker 限价单模拟（含逆向选择触价成交校验）。 |
| `taker_half_spread` / `taker_fee_coeff` | Decimal | `0.01` / `0.07` | `0.01` / `0.07` | Taker 吃单半点差缓冲与 Gate 官方动态 Taker 费率系数。 |
| `min_prob_win` | Decimal | `0.575` | `0.585` / `0.605` | 开仓所需的最低模型校准胜率门槛。 |
| `min_ev_per_share` | Decimal | `0.030` | `0.010` / `0.010` | 每份合约扣除费率后的最低净数学期望要求（USDT/张）。 |
| `min_model_agreement` | Decimal | `0.50` | `0.35` / `0.45` | 多模型子预测方向共识度最低门槛。 |
| `pool_symbols_for_training` | bool | `true` | `true` | 是否开启跨 6 币种池化因果训练（样本量扩大 6 倍，大幅降低尾部概率估计方差）。 |
| `train_lookback_windows` | int | `4320` | `12960` / `4320` | 每次滚动训练向前回看的单币种历史窗口数（45 天）。 |
| `retrain_interval_windows` | int | `96` | `2016` / `672` | 滚动重训间隔窗口数（V4 每 7 天按固定 UTC 槽位重训一次，实盘附磁盘模型缓存）。 |
| `purge_windows` | int | `2` | `2` | 训练集与评估/实盘间的隔离带窗口数，防序列泄露。 |
| `chronological_cal_split` | bool | `false` | `true` | 池化训练时先按时间戳排序再切分 80/20 样本外校准尾集（避免跨币种拼接导致仅用末位币种校准）。 |
| `train_half_life_days` | float | `0.0` | `0.0` | 训练样本指数时间衰减半衰期（天；`0` 为等权重）。 |
| `center_prior_bias` | bool | `false` | `true` | 强正则约束逻辑回归、GBDT（`base_logit=0`）与 Platt 截距趋近 `0`（强制 `50/50` 中性先验，V4 冠军默认开启）。 |
| `min_window_sigma_bps` | float | `0.0` | `0.0` (`5m`) / `0.0` (`15m`) | 窗口预期 1σ 波动率下限（bp）；低于阈值跳过开仓以抑制低波平局与手续费磨损（V3 全年验证后默认关闭）。 |
| `l2_reg` | float | `60.0` | `100.0` / `80.0` | L2 逻辑回归正则化强度。 |
| `weight_logistic` / `weight_gated` / `weight_gbdt` | float | `0.65` / `0.25` / `0.10` | `1.0/0/0` (`5m`) · `0.65/0.25/0.10` (`15m`) | 三类概率子模型在 log-odds 空间的融合权重。 |
| `calibration_method` | str | `"platt"` | `"platt"` | 样本外概率校准方式：`platt` / `isotonic` / `none`。 |
| `base_stake_pct` / `max_stake_pct` | Decimal | `0.025` / `0.065` | `0.011/0.013` (`5m`) · `0.020/0.023` (`15m`) | 单笔基础与最高本金投入占账户权益比例。 |
| `ladder_max_steps` / `ladder_min_prob_boost` | int / Decimal | `2` / `0.010` | `0`（冠军零倍投） | 受控阶梯恢复仓硬上限（代码级强制 ≤2，杜绝马丁）及恢复阶附加胜率门槛。 |
| `max_concurrent_correlated` | int | `1` | `1` (`5m`) / `2` (`15m`) | 同一时间窗口内允许同时开仓的高相关币种数量上限。 |
| `max_window_portfolio_risk_pct` | Decimal | `0.07` | `0.048` | 全局同窗口 / 在途总本金风险敞口上限。 |
| `daily_loss_limit_pct` / `drawdown_halve_threshold_pct` | Decimal | `0.09` / `0.14` | `0.05` / `0.09` | UTC 日内亏损硬熔断阈值与触发自动半仓保护的账户回撤阈值。 |
