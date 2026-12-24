"""PA_V2 5-layer pure-domain strategy engine (L1 Structure -> L2 Setups -> L3 Scorer -> L4 PlanBuilder -> L5 Rationale)."""

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from quant_engine.domain.enums import (
    ExitMode,
    MarketCycle,
    MarketRegime,
    OrderType,
    SetupType,
    Side,
    SignalSource,
    Timeframe,
    TrailMode,
)
from quant_engine.domain.models import (
    Bar,
    ContextSnapshot,
    DecisionRationale,
    EntrySpec,
    ExitPolicySpec,
    InstrumentSpec,
    PlanRationale,
    PriceZone,
    TradePlan,
    round_price_tick,
)
from quant_engine.strategy.indicators import RollingATR, RollingEMA
from quant_engine.strategy.ports import (
    KeyZoneOpposingAdapter,
    OpposingLevelProvider,
    PositionAdvisor,
    resolve_adopted_stop_loss,
)
from quant_engine.strategy.pa_v2.setups import (
    BreakoutRetestFlipDetector,
    FailedBreakoutSweepDetector,
    H2L2PullbackDetector,
    MajorTrendReversalDetector,
    SetupCandidate,
    SetupContext,
    SetupDetector,
)
from quant_engine.strategy.pa_v2.signal_bar import SignalBarScore, SignalBarScorer
from quant_engine.strategy.pa_v2.structure import MarketCycleClassifier, StructureTracker
from quant_engine.strategy.pa_v2.zones import (
    EnhancedKeyZoneRegistry,
    SessionLevelProvider,
    SwingZoneProvider,
    WeeklyLevelProvider,
)
from quant_engine.strategy.registry import default_strategy_registry

ZERO = Decimal("0")


def _dec(val: Any, default: str) -> Decimal:
    if val is None:
        return Decimal(default)
    return Decimal(str(val))


def _bool(val: Any, default: bool) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True, slots=True)
class PaV2Config:
    """Typed parameter bundle for PA_V2 (supports YAML, CLI, and Optuna overrides)."""

    enable_h2_l2: bool = True
    enable_bo_retest: bool = True
    enable_failed_bo_sweep: bool = True
    enable_mtr_reversal: bool = False
    allow_h1_in_strong_trend: bool = True
    min_clv: Decimal = Decimal("0.60")
    min_body_ratio: Decimal = Decimal("0.50")
    min_wick_ratio: Decimal = Decimal("0.45")
    min_bar_atr: Decimal = Decimal("0.35")
    max_bar_atr: Decimal = Decimal("2.40")
    sl_buffer_atr: Decimal = Decimal("0.15")
    entry_mode: str = "STOP_CONFIRM"  # STOP_CONFIRM | LIMIT_RETRACE
    entry_ttl_bars: int = 3
    be_trigger_r: Decimal = Decimal("1.2")
    be_fee_buffer_r: Decimal = Decimal("0.08")
    partial_close_pct: Decimal = Decimal("0.5")
    partial_target_r: Decimal = Decimal("1.5")
    fixed_tp_r: Decimal = Decimal("1.8")
    use_limit_partial_tp: bool = True
    trail_mode: TrailMode = TrailMode.STRUCTURE_SWING
    trail_lookback_bars: int = 4
    time_stop_bars: int = 24
    premise_invalid_bars: int = 2
    enable_premise_invalidation: bool = True
    min_bars_between_signals: int = 2

    @classmethod
    def from_dict(cls, params: dict[str, Any] | None) -> "PaV2Config":
        p = params or {}
        trail_raw = str(p.get("trail_mode", TrailMode.STRUCTURE_SWING.value))
        trail_mode = TrailMode(trail_raw) if trail_raw in TrailMode._value2member_map_ else TrailMode.STRUCTURE_SWING
        return cls(
            enable_h2_l2=_bool(p.get("enable_h2_l2"), True),
            enable_bo_retest=_bool(p.get("enable_bo_retest"), True),
            enable_failed_bo_sweep=_bool(p.get("enable_failed_bo_sweep"), True),
            enable_mtr_reversal=_bool(p.get("enable_mtr_reversal"), False),
            allow_h1_in_strong_trend=_bool(p.get("allow_h1_in_strong_trend"), True),
            min_clv=_dec(p.get("min_clv"), "0.60"),
            min_body_ratio=_dec(p.get("min_body_ratio"), "0.50"),
            min_wick_ratio=_dec(p.get("min_wick_ratio"), "0.45"),
            min_bar_atr=_dec(p.get("min_bar_atr"), "0.35"),
            max_bar_atr=_dec(p.get("max_bar_atr"), "2.40"),
            sl_buffer_atr=_dec(p.get("sl_buffer_atr"), "0.15"),
            entry_mode=str(p.get("entry_mode", "STOP_CONFIRM")).upper(),
            entry_ttl_bars=int(p.get("entry_ttl_bars", 3)),
            be_trigger_r=_dec(p.get("be_trigger_r"), "1.2"),
            be_fee_buffer_r=_dec(p.get("be_fee_buffer_r"), "0.08"),
            partial_close_pct=_dec(p.get("partial_close_pct"), "0.5"),
            partial_target_r=_dec(p.get("partial_target_r"), "1.5"),
            fixed_tp_r=_dec(p.get("fixed_tp_r"), "1.8"),
            use_limit_partial_tp=_bool(p.get("use_limit_partial_tp"), True),
            trail_mode=trail_mode,
            trail_lookback_bars=int(p.get("trail_lookback_bars", 4)),
            time_stop_bars=int(p.get("time_stop_bars", 24)),
            premise_invalid_bars=int(p.get("premise_invalid_bars", 2)),
            enable_premise_invalidation=_bool(p.get("enable_premise_invalidation"), True),
            min_bars_between_signals=int(p.get("min_bars_between_signals", 2)),
        )


def _cycle_to_regime(cycle: MarketCycle) -> MarketRegime:
    """Map MarketCycle to legacy MarketRegime enum for unified snapshot storage."""
    if cycle is MarketCycle.CHOP_BARBWIRE:
        return MarketRegime.BARBWIRE_NO_TRADE
    if cycle is MarketCycle.STRONG_TREND:
        return MarketRegime.BREAKOUT_AIL
    if cycle is MarketCycle.BROAD_CHANNEL:
        return MarketRegime.TREND_PULLBACK
    return MarketRegime.RANGE_SWEEP


class PaV2Engine:
    """Modular 5-layer PA_V2 strategy engine implementing StrategyEngineProtocol."""

    strategy_id: str = "pa_v2"
    strategy_version: str = "2.0"

    def __init__(
        self,
        symbol: str,
        exec_tf: Timeframe = Timeframe.M15,
        ctx_tf: Timeframe = Timeframe.H1,
        params: dict[str, Any] | None = None,
    ) -> None:
        self.symbol = symbol
        self.exec_tf = exec_tf
        self.ctx_tf = ctx_tf
        self.cfg = PaV2Config.from_dict(params)

        # L1 Context state
        self.structure = StructureTracker(left_right=2)
        self.cycle_classifier = MarketCycleClassifier()
        self.registry = EnhancedKeyZoneRegistry()
        self._opposing_adapter = KeyZoneOpposingAdapter(self.registry)
        self.swing_provider = SwingZoneProvider(left_right=2, band_atr_mult=Decimal("0.28"))
        self.session_provider = SessionLevelProvider(band_atr_mult=Decimal("0.25"))
        self.weekly_provider = WeeklyLevelProvider(band_atr_mult=Decimal("0.25"))

        self.atr_ctx = RollingATR(14)
        self.ema20_ctx = RollingEMA(20)
        self._prev_ema_ctx: Decimal | None = None
        self.atr_exec = RollingATR(14)
        self.ema20_exec = RollingEMA(20)

        self._ctx_bars: deque[Bar] = deque(maxlen=80)
        self._exec_bars: deque[Bar] = deque(maxlen=80)
        self.cycle: MarketCycle = MarketCycle.TRADING_RANGE
        self._exec_bar_index: int = 0
        self._last_signal_bar_index: int = -100

        # L2 Pluggable detectors
        self._detectors: list[SetupDetector] = []
        if self.cfg.enable_h2_l2:
            self._detectors.append(
                H2L2PullbackDetector(allow_h1_in_strong_trend=self.cfg.allow_h1_in_strong_trend)
            )
        if self.cfg.enable_bo_retest:
            self._detectors.append(BreakoutRetestFlipDetector())
        if self.cfg.enable_failed_bo_sweep:
            self._detectors.append(FailedBreakoutSweepDetector())
        if self.cfg.enable_mtr_reversal:
            self._detectors.append(MajorTrendReversalDetector())

        # L3 Signal Bar Quality Scorer
        self.scorer = SignalBarScorer(
            min_clv=self.cfg.min_clv,
            min_body_ratio=self.cfg.min_body_ratio,
            min_wick_ratio=self.cfg.min_wick_ratio,
            min_bar_atr=self.cfg.min_bar_atr,
            max_bar_atr=self.cfg.max_bar_atr,
        )

    @property
    def timeframe_label(self) -> str:
        return f"{self.exec_tf.value}+{self.ctx_tf.value}"

    @property
    def timeframe_pair(self) -> str:
        return self.timeframe_label

    def required_timeframes(self) -> tuple[Timeframe, ...]:
        return (self.exec_tf, self.ctx_tf)

    @property
    def opposing_level_provider(self) -> OpposingLevelProvider:
        return self._opposing_adapter

    @property
    def position_advisor(self) -> PositionAdvisor | None:
        return None

    @property
    def zone_registry(self) -> EnhancedKeyZoneRegistry:
        return self.registry

    @property
    def exec_bars(self) -> list[Bar]:
        return list(self._exec_bars)

    def add_manual_zone(self, zone: PriceZone) -> None:
        self.registry.add_or_merge(zone)

    def on_context_bar(self, bar: Bar) -> None:
        """Update L1 structure, indicators, and KeyZones on a closed ContextTF bar."""
        self._ctx_bars.append(bar)
        self._prev_ema_ctx = self.ema20_ctx.value
        atr = self.atr_ctx.update(bar)
        self.ema20_ctx.update(bar.close)
        self.structure.on_bar(bar)
        self.registry.on_context_bar(bar)

        for z in self.swing_provider.on_1h_bar(bar, atr):
            self.registry.add_or_merge(z)
        for z in self.session_provider.on_1h_bar(bar, atr):
            self.registry.add_or_merge(z)
        for z in self.weekly_provider.on_bar(bar, atr):
            self.registry.add_or_merge(z)

    def on_exec_bar(
        self,
        bar: Bar,
        instrument: InstrumentSpec,
        snapshot_id: str,
    ) -> list[TradePlan]:
        """Process a closed ExecTF bar through L1 -> L2 -> L3 -> L4 -> L5."""
        self._exec_bars.append(bar)
        self._exec_bar_index += 1
        atr_exec = self.atr_exec.update(bar)
        self.ema20_exec.update(bar.close)

        self.cycle = self.cycle_classifier.classify(
            ctx_bars=list(self._ctx_bars),
            exec_bars=list(self._exec_bars),
            structure=self.structure,
            ema_ctx=self.ema20_ctx.value,
            prev_ema_ctx=self._prev_ema_ctx,
            atr_ctx=self.atr_ctx.value,
            atr_exec=atr_exec,
        )

        # Hard no-trade gate on barbwire/chop or warmup
        if self.cycle is MarketCycle.CHOP_BARBWIRE or atr_exec is None or atr_exec <= ZERO:
            return []
        if (self._exec_bar_index - self._last_signal_bar_index) < self.cfg.min_bars_between_signals:
            return []

        setup_ctx = SetupContext(
            symbol=self.symbol,
            exec_tf=self.exec_tf,
            ctx_tf=self.ctx_tf,
            cycle=self.cycle,
            structure_state=self.structure.state,
            trend_bias=self.structure.trend_bias,
            structure=self.structure,
            registry=self.registry,
            ctx_bars=list(self._ctx_bars),
            exec_bars=list(self._exec_bars),
            ema_ctx=self.ema20_ctx.value,
            atr_ctx=self.atr_ctx.value,
            ema_exec=self.ema20_exec.value,
            atr_exec=atr_exec,
        )

        # Evaluate enabled L2 setups, score with L3, pick highest-scoring valid plan
        best_plan: TradePlan | None = None
        best_score = Decimal("-1")

        for detector in self._detectors:
            candidate = detector.detect(bar, setup_ctx)
            if candidate is None:
                continue
            sb_score = self.scorer.score(bar, candidate.side, atr_exec)
            if not sb_score.passed:
                continue
            plan = self._build_plan(candidate, sb_score, atr_exec, instrument, snapshot_id)
            if plan is not None and sb_score.score > best_score:
                best_score = sb_score.score
                best_plan = plan

        if best_plan is not None:
            self._last_signal_bar_index = self._exec_bar_index
            return [best_plan]
        return []

    def _build_plan(
        self,
        candidate: SetupCandidate,
        sb_score: SignalBarScore,
        atr_exec: Decimal,
        instrument: InstrumentSpec,
        snapshot_id: str,
    ) -> TradePlan | None:
        bar = candidate.signal_bar
        side = candidate.side
        tick = instrument.tick_size

        # 1. Entry specification (STOP_CONFIRM or LIMIT_RETRACE; never blind MARKET)
        if self.cfg.entry_mode == "LIMIT_RETRACE":
            mid_body = (bar.open + bar.close) / Decimal("2")
            entry_price = round_price_tick(mid_body, tick)
            order_type = OrderType.LIMIT
            entry_code = "LIMIT_RETRACE_50"
            entry_summary = f"信号K实体50%回撤位({entry_price})挂Maker限价单入场"
        else:
            raw_entry = (bar.high + tick) if side is Side.LONG else (bar.low - tick)
            entry_price = round_price_tick(raw_entry, tick)
            order_type = OrderType.STOP_MARKET
            entry_code = "STOP_CONFIRM_BREAK"
            entry_summary = f"信号K极值外1 tick({entry_price})挂突破确认单入场"

        cancel_px = round_price_tick(bar.low if side is Side.LONG else bar.high, tick)
        entry_spec = EntrySpec(
            order_type=order_type,
            entry_price=entry_price,
            ttl_bars=self.cfg.entry_ttl_bars,
            cancel_if_price_breaks=cancel_px,
        )

        # 2. Structural Stop Loss
        sl_buffer = atr_exec * self.cfg.sl_buffer_atr
        if side is Side.LONG:
            raw_sl = min(bar.low, candidate.structural_sl_anchor) - sl_buffer
            sl_price = round_price_tick(raw_sl, tick)
            if sl_price >= entry_price:
                return None
        else:
            raw_sl = max(bar.high, candidate.structural_sl_anchor) + sl_buffer
            sl_price = round_price_tick(raw_sl, tick)
            if sl_price <= entry_price:
                return None

        stop_dist = abs(entry_price - sl_price)
        if stop_dist <= ZERO:
            return None

        # 3. Take Profit & Exit Policy
        opposing = self.registry.nearest_opposing_zone(side, entry_price)
        if candidate.preferred_fixed_tp:
            # Range / Sweep setup -> fixed LIMIT TP
            default_tp = (
                entry_price + stop_dist * self.cfg.fixed_tp_r
                if side is Side.LONG
                else entry_price - stop_dist * self.cfg.fixed_tp_r
            )
            tp_candidate = candidate.target_hint if candidate.target_hint is not None else default_tp
            if opposing is not None:
                zone_front = (opposing.low - tick) if side is Side.LONG else (opposing.high + tick)
                if side is Side.LONG and zone_front > entry_price:
                    tp_candidate = min(tp_candidate, zone_front)
                elif side is Side.SHORT and zone_front < entry_price:
                    tp_candidate = max(tp_candidate, zone_front)
            tp_price = round_price_tick(tp_candidate, tick)
            # Guard minimum positive reward
            if (side is Side.LONG and tp_price <= entry_price) or (side is Side.SHORT and tp_price >= entry_price):
                tp_price = round_price_tick(default_tp, tick)

            exit_policy = ExitPolicySpec(
                exit_mode=ExitMode.FIXED_LIMIT_TP,
                take_profit_price=tp_price,
                time_stop_bars=self.cfg.time_stop_bars,
                enable_premise_invalidation=self.cfg.enable_premise_invalidation,
                premise_invalid_bars=self.cfg.premise_invalid_bars,
            )
            tp_rationale = DecisionRationale(
                code="FIXED_LIMIT_TP_ZONE",
                summary=f"震荡回归策略在{tp_price}挂全仓Maker限价止盈",
                evidence={"tp_price": str(tp_price), "rr": f"{abs(tp_price - entry_price) / stop_dist:.2f}"},
            )
        else:
            # Trend / Breakout Retest -> Real server-side partial LIMIT TP + Structure Swing Trail
            partial_target = (
                entry_price + stop_dist * self.cfg.partial_target_r
                if side is Side.LONG
                else entry_price - stop_dist * self.cfg.partial_target_r
            )
            if opposing is not None:
                zone_front = (opposing.low - tick) if side is Side.LONG else (opposing.high + tick)
                room_r = (
                    (zone_front - entry_price) / stop_dist
                    if side is Side.LONG
                    else (entry_price - zone_front) / stop_dist
                )
                if Decimal("1.1") <= room_r < self.cfg.partial_target_r:
                    partial_target = zone_front
            partial_tp_price = round_price_tick(partial_target, tick)

            use_partial = self.cfg.use_limit_partial_tp and self.cfg.partial_close_pct > ZERO
            exit_mode = ExitMode.PARTIAL_THEN_TRAIL if use_partial else ExitMode.STRUCTURE_TRAIL
            exit_policy = ExitPolicySpec(
                exit_mode=exit_mode,
                trail_trigger_r=self.cfg.be_trigger_r,
                partial_close_pct=self.cfg.partial_close_pct if use_partial else ZERO,
                move_to_breakeven_on_trigger=True,
                trail_lookback_bars=self.cfg.trail_lookback_bars,
                time_stop_bars=self.cfg.time_stop_bars,
                enable_premise_invalidation=self.cfg.enable_premise_invalidation,
                be_trigger_r=self.cfg.be_trigger_r,
                be_fee_buffer_r=self.cfg.be_fee_buffer_r,
                partial_tp_price=partial_tp_price if use_partial else None,
                use_limit_partial_tp=use_partial,
                trail_mode=self.cfg.trail_mode,
                premise_invalid_bars=self.cfg.premise_invalid_bars,
            )
            tp_rationale = DecisionRationale(
                code="PARTIAL_LIMIT_AND_SWING_TRAIL" if use_partial else "STRUCTURE_SWING_TRAIL",
                summary=(
                    f"入场后在{partial_tp_price}({self.cfg.partial_target_r}R)挂{int(self.cfg.partial_close_pct * 100)}%限价分批止盈，"
                    f"余仓{self.cfg.be_trigger_r}R移保本并按确认波段结构追踪"
                    if use_partial
                    else f"达{self.cfg.be_trigger_r}R移保本并按确认波段结构追踪止损"
                ),
                evidence={
                    "partial_tp_price": str(partial_tp_price),
                    "be_trigger_r": str(self.cfg.be_trigger_r),
                    "trail_mode": self.cfg.trail_mode.value,
                },
            )

        # 4. L5 Structured Chinese DecisionRationale
        sb_kind = "强趋势K" if sb_score.is_trend_bar else "长影PinBar"
        sig_evidence = dict(candidate.evidence)
        sig_evidence.update(
            {
                "clv": f"{sb_score.clv:.2f}",
                "body_ratio": f"{sb_score.body_ratio:.2f}",
                "atr_ratio": f"{sb_score.atr_ratio:.2f}",
                "sb_score": f"{sb_score.score:.2f}",
            }
        )
        signal_rationale = DecisionRationale(
            code=candidate.rationale_code,
            summary=f"{candidate.rationale_summary}（{sb_kind} CLV={sb_score.clv:.2f}, 评分={sb_score.score:.2f}）",
            tags=candidate.tags,
            evidence=sig_evidence,
        )
        entry_rationale = DecisionRationale(
            code=entry_code,
            summary=entry_summary,
            evidence={"order_type": order_type.value, "entry_price": str(entry_price)},
        )
        sl_rationale = DecisionRationale(
            code="SL_STRUCTURAL_ATR_BUFFER",
            summary=f"结构极值({candidate.structural_sl_anchor:.2f})外加{self.cfg.sl_buffer_atr}xATR缓冲设初始止损{sl_price}",
            evidence={"sl_price": str(sl_price), "stop_dist": f"{stop_dist:.4f}"},
        )
        plan_rationale = PlanRationale(
            signal=signal_rationale,
            entry=entry_rationale,
            stop_loss=sl_rationale,
            take_profit=tp_rationale,
            signal_bar_score=sb_score.score,
        )

        return TradePlan(
            signal_id=f"pa2_{candidate.setup_type.value.lower()}_{bar.symbol}_{bar.ts_close}",
            symbol=bar.symbol,
            side=side,
            scenario_tag=candidate.setup_type.value,
            source=SignalSource.PYTHON_PA,
            ts_event=bar.ts_close,
            entry_spec=entry_spec,
            initial_stop_loss=sl_price,
            exit_policy=exit_policy,
            regime=_cycle_to_regime(self.cycle),
            snapshot_id=snapshot_id,
            notes=signal_rationale.summary,
            strategy_id=self.strategy_id,
            strategy_version=self.strategy_version,
            timeframe_pair=self.timeframe_pair,
            rationale=plan_rationale,
        )

    def build_adopted_plan(
        self,
        symbol: str,
        side: Side,
        entry_price: Decimal,
        instrument: InstrumentSpec,
        now_ts_ms: int,
        fallback_sl_pct: Decimal = Decimal("0.015"),
        existing_sl_price: Decimal | None = None,
    ) -> TradePlan:
        """Build a PA_V2-managed TradePlan to take over an existing exchange position."""
        tick = instrument.tick_size
        sl_price, sl_source = resolve_adopted_stop_loss(
            entry_price=entry_price,
            side=side,
            tick_size=tick,
            fallback_sl_pct=fallback_sl_pct,
            existing_sl_price=existing_sl_price,
        )
        stop_dist = abs(entry_price - sl_price)
        tp_price = round_price_tick(
            entry_price + stop_dist * self.cfg.fixed_tp_r
            if side is Side.LONG
            else entry_price - stop_dist * self.cfg.fixed_tp_r,
            tick,
        )
        partial_tp = round_price_tick(
            entry_price + stop_dist * self.cfg.partial_target_r
            if side is Side.LONG
            else entry_price - stop_dist * self.cfg.partial_target_r,
            tick,
        )
        exit_policy = ExitPolicySpec(
            exit_mode=ExitMode.PARTIAL_THEN_TRAIL,
            take_profit_price=tp_price,
            partial_tp_price=partial_tp,
            partial_close_pct=self.cfg.partial_close_pct,
            use_limit_partial_tp=self.cfg.use_limit_partial_tp,
            be_trigger_r=self.cfg.be_trigger_r,
            be_fee_buffer_r=self.cfg.be_fee_buffer_r,
            move_to_breakeven_on_trigger=True,
            trail_mode=self.cfg.trail_mode,
            trail_lookback_bars=self.cfg.trail_lookback_bars,
            time_stop_bars=self.cfg.time_stop_bars,
            premise_invalid_bars=self.cfg.premise_invalid_bars,
            enable_premise_invalidation=self.cfg.enable_premise_invalidation,
        )
        rationale = PlanRationale(
            signal=DecisionRationale(
                code="ADOPTED_BY_PA_V2",
                summary=f"启动时由 {self.strategy_id} ({self.timeframe_label}) 接管交易所已有仓位，sl_source={sl_source}",
                tags=("ADOPTED_POSITION", self.cycle.value),
                evidence={
                    "entry_price": str(entry_price),
                    "sl_price": str(sl_price),
                    "sl_source": sl_source,
                },
            ),
            stop_loss=DecisionRationale(
                code=sl_source,
                summary=f"接管止损位 {sl_price}（来源：{sl_source}）",
                evidence={"sl_price": str(sl_price)},
            ),
            take_profit=DecisionRationale(
                code="ADOPTED_TP_POLICY",
                summary=f"策略接管采用分批止盈 {partial_tp} + 结构追踪（参考目标 {tp_price}）",
                evidence={"tp_price": str(tp_price), "partial_tp": str(partial_tp)},
            ),
        )
        return TradePlan(
            signal_id=f"adopt_pa2_{symbol}_{now_ts_ms}",
            symbol=symbol,
            side=side,
            scenario_tag="ADOPTED_POSITION",
            source=SignalSource.PYTHON_PA,
            ts_event=now_ts_ms,
            entry_spec=EntrySpec(OrderType.MARKET, entry_price),
            initial_stop_loss=sl_price,
            exit_policy=exit_policy,
            regime=_cycle_to_regime(self.cycle),
            notes=rationale.signal.summary,
            strategy_id=self.strategy_id,
            strategy_version=self.strategy_version,
            timeframe_pair=self.timeframe_label,
            rationale=rationale,
        )

    def build_snapshot(self, snapshot_id: str, ts_event: int) -> ContextSnapshot:
        zones_payload = [
            {
                "zone_id": z.zone_id,
                "low": str(z.low),
                "high": str(z.high),
                "kind": z.kind.value,
                "role": z.role.value,
                "strength": str(z.strength),
                "freshness": str(z.freshness),
                "flipped": z.flipped,
            }
            for z in self.registry.zones
        ]
        indicators_payload = {
            "atr_ctx": str(self.atr_ctx.value) if self.atr_ctx.value is not None else "",
            "ema20_ctx": str(self.ema20_ctx.value) if self.ema20_ctx.value is not None else "",
            "atr_exec": str(self.atr_exec.value) if self.atr_exec.value is not None else "",
            "ema20_exec": str(self.ema20_exec.value) if self.ema20_exec.value is not None else "",
            "market_cycle": self.cycle.value,
            "structure_state": self.structure.state.value,
            "structure_event": self.structure.last_event,
        }
        return ContextSnapshot(
            snapshot_id=snapshot_id,
            symbol=self.symbol,
            ts_event=ts_event,
            regime=_cycle_to_regime(self.cycle),
            htf_zones=zones_payload,
            indicators=indicators_payload,
        )


def _create_pa_v2(
    *,
    symbol: str,
    exec_tf: Timeframe = Timeframe.M15,
    ctx_tf: Timeframe | None = Timeframe.H1,
    params: dict[str, Any] | None = None,
) -> PaV2Engine:
    return PaV2Engine(symbol=symbol, exec_tf=exec_tf, ctx_tf=ctx_tf or Timeframe.H1, params=params)


default_strategy_registry.register("pa_v2", _create_pa_v2)
