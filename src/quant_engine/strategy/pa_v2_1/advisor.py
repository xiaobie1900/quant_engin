"""L6: PaV21PositionAdvisor — Brooks PA-driven active trade management hook for OMS."""

from decimal import Decimal
from typing import Callable

from quant_engine.domain.enums import PositionState, Side
from quant_engine.domain.models import Bar, InstrumentSpec, PositionContext
from quant_engine.strategy.pa_v2_1.anatomy import BarFeatures
from quant_engine.strategy.pa_v2_1.config import PaV21Config
from quant_engine.strategy.pa_v2_1.context import ChartContext
from quant_engine.strategy.pa_v2_1.cycle import AlwaysInDirection, CycleState
from quant_engine.strategy.ports import AdvisorActionKind, PositionAdvice

ZERO = Decimal("0")


class PaV21PositionAdvisor:
    """Implements PositionAdvisor using single-TF Brooks trade management (no premature tightening)."""

    def __init__(
        self,
        cfg: PaV21Config,
        ctx: ChartContext,
        ensure_analyzed_fn: Callable[[Bar], tuple[BarFeatures, CycleState]],
    ) -> None:
        self._cfg = cfg
        self._ctx = ctx
        self._ensure_analyzed = ensure_analyzed_fn

    def advise(
        self,
        ctx: PositionContext,
        bar: Bar,
        instrument: InstrumentSpec,
    ) -> PositionAdvice | None:
        feat, cycle_state = self._ensure_analyzed(bar)
        side = ctx.plan.side
        risk_per_unit = abs(ctx.avg_entry_price - ctx.plan.initial_stop_loss)
        if risk_per_unit <= ZERO:
            return None
        atr = self._ctx.atr_value or ZERO

        # 1. Strong opposing reversal (configurable adverse bars past cancel/signal extreme) or Always-In flip
        if self._cfg.enable_strong_reversal_exit and ctx.bars_held >= 2:
            if self._cfg.enable_ai_flip_exit:
                ai_flipped_against = (
                    (side is Side.LONG and cycle_state.always_in is AlwaysInDirection.AIS)
                    or (side is Side.SHORT and cycle_state.always_in is AlwaysInDirection.AIL)
                )
                if ai_flipped_against:
                    return PositionAdvice(
                        action=AdvisorActionKind.EXIT_NOW,
                        reason_code="ADVISOR_AI_FLIP_EXIT",
                        reason_detail=f"单周期Always-In方向确认翻转为{cycle_state.always_in.value}，主动离场",
                        evidence={"always_in": cycle_state.always_in.value, "bars_held": str(ctx.bars_held)},
                    )

            sig_extreme = ctx.plan.entry_spec.cancel_if_price_breaks or ctx.avg_entry_price
            strong_opp_bar = (
                (side is Side.LONG and feat.is_bear_trend_bar and bar.close < sig_extreme)
                or (side is Side.SHORT and feat.is_bull_trend_bar and bar.close > sig_extreme)
            )
            if strong_opp_bar:
                ctx.consecutive_adverse_bars += 1
            else:
                ctx.consecutive_adverse_bars = 0

            if (
                ctx.consecutive_adverse_bars >= self._cfg.reversal_exit_adverse_bars
                and not ctx.partial_tp_filled
                and ctx.bars_held <= self._cfg.reversal_exit_max_bars_held
            ):
                return PositionAdvice(
                    action=AdvisorActionKind.EXIT_NOW,
                    reason_code="ADVISOR_STRONG_REVERSAL_EXIT",
                    reason_detail=(
                        f"入场后连续{ctx.consecutive_adverse_bars}根强反向趋势K线收破信号极值，结构前提失效离场"
                    ),
                    evidence={
                        "adverse_bars": str(ctx.consecutive_adverse_bars),
                        "clv": f"{feat.clv:.2f}",
                    },
                )

        # 2. Time stop: held >= time_stop_bars without reaching time_stop_min_mfe_r MFE
        if ctx.bars_held >= self._cfg.time_stop_bars and ctx.mfe_r < self._cfg.time_stop_min_mfe_r:
            return PositionAdvice(
                action=AdvisorActionKind.EXIT_NOW,
                reason_code="ADVISOR_TIME_STOP",
                reason_detail=(
                    f"持仓达{ctx.bars_held}根单周期K线且最大浮盈({ctx.mfe_r:.2f}R)<{self._cfg.time_stop_min_mfe_r}R，时间止损离场"
                ),
                evidence={"bars_held": str(ctx.bars_held), "mfe_r": f"{ctx.mfe_r:.2f}"},
            )

        # 3. Optional exhaustion weak-FT tighten (default OFF; requires large >1.8 ATR bar + strong opposing FT + 0.15 ATR buffer)
        if self._cfg.enable_weak_ft_tighten and ctx.bars_held in (1, 2) and not ctx.breakeven_moved and atr > ZERO:
            sig_extreme = ctx.plan.entry_spec.cancel_if_price_breaks
            mid_px = ((ctx.avg_entry_price + sig_extreme) / Decimal("2")) if sig_extreme is not None else ctx.avg_entry_price
            is_exhaustion_risk = risk_per_unit > (atr * Decimal("1.80"))
            strong_opp_ft = (
                (side is Side.LONG and feat.is_bear_trend_bar and bar.close < mid_px)
                or (side is Side.SHORT and feat.is_bull_trend_bar and bar.close > mid_px)
            )
            if is_exhaustion_risk and strong_opp_ft:
                buf = atr * Decimal("0.15")
                tight_px = (bar.low - buf) if side is Side.LONG else (bar.high + buf)
                if (side is Side.LONG and tight_px > ctx.current_stop_loss and tight_px < bar.close) or (
                    side is Side.SHORT and tight_px < ctx.current_stop_loss and tight_px > bar.close
                ):
                    return PositionAdvice(
                        action=AdvisorActionKind.TIGHTEN_STOP,
                        target_price=tight_px,
                        reason_code="ADVISOR_WEAK_FT_TIGHTEN",
                        reason_detail=f"大振幅衰竭风险下出现强反向跟进，保留0.15ATR缓冲收紧止损至{tight_px:.2f}",
                        evidence={"bars_held": str(ctx.bars_held), "tight_sl": f"{tight_px:.2f}"},
                    )

        # 4a. Profit-Lock Ratchet: once MFE reaches profit_lock_trigger_r, lock SL at +profit_lock_sl_r*R and enable trailing
        if self._cfg.profit_lock_trigger_r > ZERO and ctx.mfe_r >= self._cfg.profit_lock_trigger_r:
            lock_dist = risk_per_unit * self._cfg.profit_lock_sl_r
            lock_px = (
                ctx.avg_entry_price + lock_dist if side is Side.LONG else ctx.avg_entry_price - lock_dist
            )
            if (side is Side.LONG and lock_px > ctx.current_stop_loss and lock_px < bar.close) or (
                side is Side.SHORT and lock_px < ctx.current_stop_loss and lock_px > bar.close
            ):
                return PositionAdvice(
                    action=AdvisorActionKind.TRAIL_TO,
                    target_price=lock_px,
                    reason_code="ADVISOR_PROFIT_LOCK",
                    reason_detail=(
                        f"浮盈达{ctx.mfe_r:.2f}R(≥{self._cfg.profit_lock_trigger_r}R)，锁定+{self._cfg.profit_lock_sl_r}R利润({lock_px:.2f})并启动追踪"
                    ),
                    evidence={"mfe_r": f"{ctx.mfe_r:.2f}", "lock_sl": f"{lock_px:.2f}"},
                )

        # 4b. Breakeven move when MFE reaches be_trigger_r with favorable bar
        if not ctx.breakeven_moved and ctx.mfe_r >= self._cfg.be_trigger_r:
            favorable = (side is Side.LONG and feat.is_bull) or (side is Side.SHORT and feat.is_bear)
            if favorable:
                fee_buf = risk_per_unit * self._cfg.be_fee_buffer_r
                be_px = (
                    ctx.avg_entry_price + fee_buf if side is Side.LONG else ctx.avg_entry_price - fee_buf
                )
                return PositionAdvice(
                    action=AdvisorActionKind.MOVE_TO_BE,
                    target_price=be_px,
                    reason_code="ADVISOR_MOVE_TO_BE",
                    reason_detail=f"浮盈达{ctx.mfe_r:.2f}R且出现顺势跟进，移损至保本含费位({be_px:.2f})",
                    evidence={"mfe_r": f"{ctx.mfe_r:.2f}", "be_price": f"{be_px:.2f}"},
                )

        # 5. Trailing stop: ONLY after BE/partial TP, strictly monotonic & anti-lookahead
        if ctx.breakeven_moved or ctx.partial_tp_filled or ctx.state is PositionState.OPEN_TRAILING:
            trail_mode = self._cfg.trail_mode
            trail_buf = atr * self._cfg.trail_buffer_atr if atr > ZERO else instrument.tick_size

            if trail_mode == "atr" and atr > ZERO:
                # Chandelier trailing based purely on closed bars since entry (zero lookahead)
                held_bars = [b for b in self._ctx.bars if b.ts_close > ctx.open_ts]
                if held_bars:
                    if side is Side.LONG:
                        max_close = max(b.close for b in held_bars)
                        trail_px = max_close - atr * self._cfg.trail_atr_mult
                        if trail_px > ctx.current_stop_loss and trail_px < bar.close:
                            return PositionAdvice(
                                action=AdvisorActionKind.TRAIL_TO,
                                target_price=trail_px,
                                reason_code="ADVISOR_ATR_TRAIL",
                                reason_detail=f"吊灯ATR追踪上移止损至{trail_px:.2f}（最高收盘{max_close:.2f}-{self._cfg.trail_atr_mult}ATR）",
                                evidence={"max_close": f"{max_close:.2f}", "trail_sl": f"{trail_px:.2f}"},
                            )
                    else:
                        min_close = min(b.close for b in held_bars)
                        trail_px = min_close + atr * self._cfg.trail_atr_mult
                        if trail_px < ctx.current_stop_loss and trail_px > bar.close:
                            return PositionAdvice(
                                action=AdvisorActionKind.TRAIL_TO,
                                target_price=trail_px,
                                reason_code="ADVISOR_ATR_TRAIL",
                                reason_detail=f"吊灯ATR追踪下移止损至{trail_px:.2f}（最低收盘{min_close:.2f}+{self._cfg.trail_atr_mult}ATR）",
                                evidence={"min_close": f"{min_close:.2f}", "trail_sl": f"{trail_px:.2f}"},
                            )
                return None

            if trail_mode == "ema" and self._ctx.ema_value is not None:
                ema_val = self._ctx.ema_value
                if side is Side.LONG:
                    trail_px = ema_val - trail_buf
                    if trail_px > ctx.current_stop_loss and trail_px < bar.close:
                        return PositionAdvice(
                            action=AdvisorActionKind.TRAIL_TO,
                            target_price=trail_px,
                            reason_code="ADVISOR_EMA_TRAIL",
                            reason_detail=f"沿EMA20({ema_val:.2f})留{self._cfg.trail_buffer_atr}ATR缓冲上移止损至{trail_px:.2f}",
                            evidence={"ema20": f"{ema_val:.2f}", "trail_sl": f"{trail_px:.2f}"},
                        )
                else:
                    trail_px = ema_val + trail_buf
                    if trail_px < ctx.current_stop_loss and trail_px > bar.close:
                        return PositionAdvice(
                            action=AdvisorActionKind.TRAIL_TO,
                            target_price=trail_px,
                            reason_code="ADVISOR_EMA_TRAIL",
                            reason_detail=f"沿EMA20({ema_val:.2f})留{self._cfg.trail_buffer_atr}ATR缓冲下移止损至{trail_px:.2f}",
                            evidence={"ema20": f"{ema_val:.2f}", "trail_sl": f"{trail_px:.2f}"},
                        )
                return None

            # Default "minor_swing" trailing: ONLY on lag-confirmed swings formed after entry
            if side is Side.LONG and self._ctx.new_minor_low is not None:
                sp = self._ctx.new_minor_low
                if sp.ts_close > ctx.open_ts:
                    trail_px = sp.price - trail_buf
                    if trail_px > ctx.current_stop_loss and trail_px < bar.close:
                        return PositionAdvice(
                            action=AdvisorActionKind.TRAIL_TO,
                            target_price=trail_px,
                            reason_code="ADVISOR_MINOR_SWING_TRAIL",
                            reason_detail=f"入场后确认新小波段低点({sp.price:.2f})，留{self._cfg.trail_buffer_atr}ATR缓冲上移追踪止损",
                            evidence={"minor_low": f"{sp.price:.2f}", "trail_sl": f"{trail_px:.2f}"},
                        )
            if side is Side.SHORT and self._ctx.new_minor_high is not None:
                sp = self._ctx.new_minor_high
                if sp.ts_close > ctx.open_ts:
                    trail_px = sp.price + trail_buf
                    if trail_px < ctx.current_stop_loss and trail_px > bar.close:
                        return PositionAdvice(
                            action=AdvisorActionKind.TRAIL_TO,
                            target_price=trail_px,
                            reason_code="ADVISOR_MINOR_SWING_TRAIL",
                            reason_detail=f"入场后确认新小波段高点({sp.price:.2f})，留{self._cfg.trail_buffer_atr}ATR缓冲下移追踪止损",
                            evidence={"minor_high": f"{sp.price:.2f}", "trail_sl": f"{trail_px:.2f}"},
                        )

        return None
