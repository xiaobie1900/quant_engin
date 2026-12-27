"""PA_V2.1 Pure Single-Timeframe Al Brooks Price Action Engine (L0~L6)."""

from decimal import Decimal
from typing import Any

from quant_engine.domain.enums import ExitMode, OrderType, Side, SignalSource, Timeframe, TrailMode
from quant_engine.domain.models import (
    Bar,
    ContextSnapshot,
    DecisionRationale,
    EntrySpec,
    ExitPolicySpec,
    InstrumentSpec,
    PlanRationale,
    TradePlan,
    round_price_tick,
)
from quant_engine.strategy.htf_context import KeyZoneRegistry
from quant_engine.strategy.pa_v2_1.advisor import PaV21PositionAdvisor
from quant_engine.strategy.pa_v2_1.anatomy import BarFeatures
from quant_engine.strategy.pa_v2_1.bar_count import BarCounter, BarCountState
from quant_engine.strategy.pa_v2_1.config import PaV21Config
from quant_engine.strategy.pa_v2_1.context import ChartContext
from quant_engine.strategy.pa_v2_1.cycle import AlwaysInDirection, BrooksCycle, CycleState, MarketCycleEngine
from quant_engine.strategy.pa_v2_1.levels import SingleTfOpposingLevelProvider
from quant_engine.strategy.pa_v2_1.setups import (
    BoFollowThroughDetector,
    BreakoutPullbackDetector,
    BrooksEvalContext,
    BrooksSetupDetector,
    CompressionBreakoutDetector,
    DoubleTopBottomDetector,
    FailedBreakoutDetector,
    FirstEmaGapDetector,
    H1L1TightDetector,
    H2L2EmaDetector,
    MtrDetector,
    TrBreakoutDetector,
    TrFadeDetector,
    WedgeReversalDetector,
)
from quant_engine.strategy.pa_v2_1.traders_equation import (
    TradersEquationPlanner,
    cycle_to_legacy_regime,
)
from quant_engine.strategy.ports import (
    OpposingLevelProvider,
    PositionAdvisor,
    resolve_adopted_stop_loss,
)
from quant_engine.strategy.registry import default_strategy_registry

ZERO = Decimal("0")


class PaV21Engine:
    """Pure single-timeframe Al Brooks PA engine (zero HTF bars, zero HTF magnets)."""

    strategy_id: str = "pa_v2.1"
    strategy_version: str = "2.1"

    def __init__(
        self,
        symbol: str,
        exec_tf: Timeframe = Timeframe.M15,
        ctx_tf: Timeframe | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        # Pure single-TF lock: ignore any ctx_tf passed in
        self.symbol = symbol
        self.exec_tf = exec_tf
        self.ctx_tf: Timeframe | None = None
        self.cfg = PaV21Config.from_dict(params)

        # L0~L3
        self.ctx = ChartContext(symbol, self.cfg)
        self.cycle_engine = MarketCycleEngine(self.cfg)
        self.bar_counter = BarCounter()
        self._opposing_provider = SingleTfOpposingLevelProvider(
            self.ctx,
            cfg=self.cfg,
            cycle_getter=lambda: self._last_cycle_state,
        )

        # L4: 12 pluggable Brooks setup detectors
        self._detectors: list[BrooksSetupDetector] = []
        if self.cfg.enable_h2_l2_ema:
            self._detectors.append(H2L2EmaDetector())
        if self.cfg.enable_h1_l1_tight:
            self._detectors.append(H1L1TightDetector())
        if self.cfg.enable_first_ema_gap:
            self._detectors.append(FirstEmaGapDetector())
        if self.cfg.enable_breakout_pullback:
            self._detectors.append(BreakoutPullbackDetector())
        if self.cfg.enable_failed_breakout:
            self._detectors.append(FailedBreakoutDetector())
        if self.cfg.enable_tr_fade:
            self._detectors.append(TrFadeDetector())
        if self.cfg.enable_wedge_reversal:
            self._detectors.append(WedgeReversalDetector())
        if self.cfg.enable_double_top_bottom:
            self._detectors.append(DoubleTopBottomDetector())
        if self.cfg.enable_mtr:
            self._detectors.append(MtrDetector())
        if self.cfg.enable_bo_follow_through:
            self._detectors.append(BoFollowThroughDetector())
        if self.cfg.enable_tr_breakout:
            self._detectors.append(TrBreakoutDetector())
        if self.cfg.enable_compression_breakout:
            self._detectors.append(CompressionBreakoutDetector())

        # L5 & L6
        self.planner = TradersEquationPlanner(self.cfg)
        self._advisor = PaV21PositionAdvisor(
            cfg=self.cfg,
            ctx=self.ctx,
            ensure_analyzed_fn=self._ensure_analyzed_for_advisor,
        )

        # Cached L0~L3 output for idempotent bar analysis (shared between L6 advisor & L4/L5)
        self._last_analyzed_ts: int = -1
        self._last_feat: BarFeatures | None = None
        self._last_cycle_state: CycleState = CycleState(
            AlwaysInDirection.NEUTRAL, BrooksCycle.TRADING_RANGE, "初始状态", 0, 0
        )
        self._last_bar_count: BarCountState = BarCountState(0, 0, False, False, 0, 0, 0, 0)
        self._last_signal_bar_index: int = -100

    @property
    def timeframe_label(self) -> str:
        return self.exec_tf.value

    @property
    def timeframe_pair(self) -> str:
        return self.timeframe_label

    def required_timeframes(self) -> tuple[Timeframe, ...]:
        return (self.exec_tf,)

    @property
    def opposing_level_provider(self) -> OpposingLevelProvider:
        return self._opposing_provider

    @property
    def position_advisor(self) -> PositionAdvisor:
        return self._advisor

    @property
    def zone_registry(self) -> KeyZoneRegistry | None:
        return None

    @property
    def exec_bars(self) -> list[Bar]:
        return list(self.ctx.bars)

    def on_context_bar(self, bar: Bar) -> None:
        """Pure single-TF engine ignores any higher-timeframe context bars by design."""
        return None

    def _ensure_bar_analyzed(self, bar: Bar) -> tuple[BarFeatures, CycleState, BarCountState]:
        """Idempotently advance L0~L3 once per closed execution-TF bar."""
        if bar.ts_close == self._last_analyzed_ts and self._last_feat is not None:
            return self._last_feat, self._last_cycle_state, self._last_bar_count
        feat = self.ctx.on_bar(bar)
        cycle_state = self.cycle_engine.update(feat, self.ctx)
        bar_count = self.bar_counter.update(feat, self.ctx)
        self._last_analyzed_ts = bar.ts_close
        self._last_feat = feat
        self._last_cycle_state = cycle_state
        self._last_bar_count = bar_count
        return feat, cycle_state, bar_count

    def _ensure_analyzed_for_advisor(self, bar: Bar) -> tuple[BarFeatures, CycleState]:
        feat, cycle_state, _ = self._ensure_bar_analyzed(bar)
        return feat, cycle_state

    def on_exec_bar(
        self,
        bar: Bar,
        instrument: InstrumentSpec,
        snapshot_id: str,
    ) -> list[TradePlan]:
        """Process one closed execution-TF bar through L0~L5 and emit 0..1 TradePlan."""
        feat, cycle_state, bar_count = self._ensure_bar_analyzed(bar)

        # Warmup & Barbwire hard gate (including optional slow_ema warmup guard to prevent unfiltered cold-start trades)
        slow_ema_warmup_pending = (
            self.cfg.require_slow_ema_warmup
            and self.cfg.slow_ema_period > 0
            and self.cfg.slow_ema_filter_mode in ("all", "trend_only")
            and self.ctx.slow_ema_value is None
        )
        if (
            self.ctx.atr_value is None
            or self.ctx.ema_value is None
            or slow_ema_warmup_pending
            or cycle_state.cycle is BrooksCycle.BARBWIRE
        ):
            return []
        if (feat.bar_index - self._last_signal_bar_index) < self.cfg.min_bars_between_signals:
            return []

        ev = BrooksEvalContext(
            feat=feat,
            ctx=self.ctx,
            cycle_state=cycle_state,
            bar_count=bar_count,
            cfg=self.cfg,
        )

        best_plan: TradePlan | None = None
        best_priority = Decimal("-1")

        for detector in self._detectors:
            candidate = detector.detect(ev)
            if candidate is None:
                continue
            plan = self.planner.build_plan(
                candidate=candidate,
                ctx=self.ctx,
                cycle_state=cycle_state,
                opposing_provider=self._opposing_provider,
                instrument=instrument,
                snapshot_id=snapshot_id,
                timeframe_label=self.timeframe_label,
            )
            if plan is not None and candidate.priority > best_priority:
                best_priority = candidate.priority
                best_plan = plan

        if best_plan is not None:
            self._last_signal_bar_index = feat.bar_index
            return [best_plan]
        return []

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
        """Build a PA_V2.1-managed TradePlan to take over an existing exchange position."""
        tick = instrument.tick_size
        atr = self.ctx.atr_value
        min_sl_dist = (
            atr * self.cfg.min_sl_atr
            if (atr is not None and atr > ZERO and self.cfg.min_sl_atr > ZERO)
            else ZERO
        )
        sl_price, sl_source = resolve_adopted_stop_loss(
            entry_price=entry_price,
            side=side,
            tick_size=tick,
            fallback_sl_pct=fallback_sl_pct,
            existing_sl_price=existing_sl_price,
            min_sl_dist=min_sl_dist,
        )
        stop_dist = abs(entry_price - sl_price)
        target_r = self.cfg.swing_target_r
        tp_price = round_price_tick(
            entry_price + stop_dist * target_r if side is Side.LONG else entry_price - stop_dist * target_r,
            tick,
        )

        if self.cfg.swing_exit_mode == "fixed_tp":
            exit_policy = ExitPolicySpec(
                exit_mode=ExitMode.FIXED_LIMIT_TP,
                take_profit_price=tp_price,
                be_trigger_r=self.cfg.be_trigger_r,
                be_fee_buffer_r=self.cfg.be_fee_buffer_r,
                time_stop_bars=self.cfg.time_stop_bars,
                enable_premise_invalidation=False,
            )
            tp_summary = f"策略接管采用固定Maker止盈 {tp_price} ({target_r:.2f}R)"
        else:
            partial_r = min(target_r, max(self.cfg.partial_r_min, target_r * self.cfg.partial_r_frac))
            partial_tp = round_price_tick(
                entry_price + stop_dist * partial_r if side is Side.LONG else entry_price - stop_dist * partial_r,
                tick,
            )
            exit_policy = ExitPolicySpec(
                exit_mode=ExitMode.PARTIAL_THEN_TRAIL,
                take_profit_price=tp_price,
                partial_tp_price=partial_tp,
                partial_close_pct=self.cfg.partial_close_pct,
                use_limit_partial_tp=self.cfg.partial_close_pct > ZERO,
                be_trigger_r=self.cfg.be_trigger_r,
                be_fee_buffer_r=self.cfg.be_fee_buffer_r,
                move_to_breakeven_on_trigger=True,
                trail_mode=TrailMode.STRUCTURE_SWING,
                time_stop_bars=self.cfg.time_stop_bars,
                enable_premise_invalidation=False,
            )
            tp_summary = (
                f"策略接管采用分批止盈 {partial_tp}({partial_r:.2f}R) + 追踪止损（参考目标 {tp_price}/{target_r:.2f}R）"
            )

        rationale = PlanRationale(
            signal=DecisionRationale(
                code="ADOPTED_BY_PA_V2_1",
                summary=f"启动时由 {self.strategy_id} ({self.timeframe_label}) 接管交易所已有仓位，sl_source={sl_source}",
                tags=("ADOPTED_POSITION", self._last_cycle_state.cycle.value),
                evidence={
                    "entry_price": str(entry_price),
                    "sl_price": str(sl_price),
                    "sl_source": sl_source,
                    "atr14": str(atr) if atr is not None else "",
                    "swing_exit_mode": self.cfg.swing_exit_mode,
                },
            ),
            stop_loss=DecisionRationale(
                code=sl_source,
                summary=f"接管止损位 {sl_price}（来源：{sl_source}）",
                evidence={"sl_price": str(sl_price)},
            ),
            take_profit=DecisionRationale(
                code="ADOPTED_TP_POLICY",
                summary=tp_summary,
                evidence={"tp_price": str(tp_price), "reward_r": f"{target_r:.2f}"},
            ),
        )
        return TradePlan(
            signal_id=f"adopt_pa21_{symbol}_{now_ts_ms}",
            symbol=symbol,
            side=side,
            scenario_tag="ADOPTED_POSITION",
            source=SignalSource.PYTHON_PA,
            ts_event=now_ts_ms,
            entry_spec=EntrySpec(OrderType.MARKET, entry_price, cancel_if_price_breaks=None),
            initial_stop_loss=sl_price,
            exit_policy=exit_policy,
            regime=cycle_to_legacy_regime(self._last_cycle_state.cycle),
            notes=rationale.signal.summary,
            strategy_id=self.strategy_id,
            strategy_version=self.strategy_version,
            timeframe_pair=self.timeframe_label,
            rationale=rationale,
        )

    def build_snapshot(self, snapshot_id: str, ts_event: int) -> ContextSnapshot:
        """Persist single-TF EMA20, swings, TR boundaries, Always-In direction, and 5-state cycle."""
        levels_payload = [
            {
                "zone_id": lvl.level_id,
                "low": str(lvl.low),
                "high": str(lvl.high),
                "kind": lvl.source,
                "role": "RESISTANCE" if lvl.is_resistance else "SUPPORT",
                "strength": str(lvl.touch_count),
                "freshness": "1.0",
                "flipped": False,
            }
            for lvl in self.ctx.key_levels[-10:]
        ]
        indicators_payload = {
            "ema20": str(self.ctx.ema_value) if self.ctx.ema_value is not None else "",
            "atr14": str(self.ctx.atr_value) if self.ctx.atr_value is not None else "",
            "always_in": self._last_cycle_state.always_in.value,
            "brooks_cycle": self._last_cycle_state.cycle.value,
            "cycle_reason": self._last_cycle_state.transition_reason,
            "h_count": str(self._last_bar_count.h_count),
            "l_count": str(self._last_bar_count.l_count),
            "tr_active": "true" if self.ctx.tr.active else "false",
            "tr_high": str(self.ctx.tr.high) if self.ctx.tr.active else "",
            "tr_low": str(self.ctx.tr.low) if self.ctx.tr.active else "",
            "bull_gap_bars": str(self.ctx.bull_ema_gap_count),
            "bear_gap_bars": str(self.ctx.bear_ema_gap_count),
        }
        return ContextSnapshot(
            snapshot_id=snapshot_id,
            symbol=self.symbol,
            ts_event=ts_event,
            regime=cycle_to_legacy_regime(self._last_cycle_state.cycle),
            htf_zones=levels_payload,
            indicators=indicators_payload,
        )


def _create_pa_v2_1(
    *,
    symbol: str,
    exec_tf: Timeframe = Timeframe.M15,
    ctx_tf: Timeframe | None = None,
    params: dict[str, Any] | None = None,
) -> PaV21Engine:
    return PaV21Engine(symbol=symbol, exec_tf=exec_tf, ctx_tf=None, params=params)


default_strategy_registry.register("pa_v2.1", _create_pa_v2_1)
