"""L5: TradersEquationPlanner — P * Reward > (1 - P) * Risk (net of fees/slippage) & TradePlan builder."""

from collections import Counter
from decimal import Decimal

from quant_engine.domain.enums import (
    ExitMode,
    MarketRegime,
    OrderType,
    Side,
    SignalSource,
    TrailMode,
)
from quant_engine.domain.models import (
    DecisionRationale,
    EntrySpec,
    ExitPolicySpec,
    FeeProfile,
    InstrumentSpec,
    PlanRationale,
    TradePlan,
    round_price_tick,
)
from quant_engine.strategy.pa_v2_1.config import PaV21Config
from quant_engine.strategy.pa_v2_1.context import ChartContext
from quant_engine.strategy.pa_v2_1.cycle import BrooksCycle, CycleState
from quant_engine.strategy.pa_v2_1.levels import SingleTfOpposingLevelProvider
from quant_engine.strategy.pa_v2_1.setups.base import (
    BrooksSetupCandidate,
    BrooksSetupType,
    TradeStyle,
)

ZERO = Decimal("0")
ONE = Decimal("1")


def cycle_to_legacy_regime(cycle: BrooksCycle) -> MarketRegime:
    """Map Brooks 5-state cycle to legacy MarketRegime for unified storage/dashboard compatibility."""
    if cycle is BrooksCycle.BARBWIRE:
        return MarketRegime.BARBWIRE_NO_TRADE
    if cycle in (BrooksCycle.BREAKOUT, BrooksCycle.TIGHT_CHANNEL):
        return MarketRegime.BREAKOUT_AIL
    if cycle is BrooksCycle.BROAD_CHANNEL:
        return MarketRegime.TREND_PULLBACK
    return MarketRegime.RANGE_SWEEP


class TradersEquationPlanner:
    """Evaluates Al Brooks Trader's Equation net of fees/slippage and builds TradePlan + Chinese rationale."""

    def __init__(self, cfg: PaV21Config) -> None:
        self._cfg = cfg
        self.rejected_reasons: Counter[str] = Counter()

    def prior_win_rate(self, setup_type: BrooksSetupType, cycle: BrooksCycle) -> Decimal:
        """Return prior win-rate tier P for a (Setup x Cycle) pair."""
        if setup_type is BrooksSetupType.H1_L1_TIGHT:
            return self._cfg.wr_tight_trend
        if setup_type is BrooksSetupType.FIRST_EMA_GAP:
            return self._cfg.wr_tight_trend
        if setup_type is BrooksSetupType.BREAKOUT_PULLBACK:
            return self._cfg.wr_breakout_pb
        if setup_type is BrooksSetupType.H2_L2_EMA:
            return self._cfg.wr_tight_trend if cycle is BrooksCycle.TIGHT_CHANNEL else self._cfg.wr_broad_pullback
        if setup_type is BrooksSetupType.FAILED_BREAKOUT:
            return self._cfg.wr_failed_bo
        if setup_type is BrooksSetupType.TR_FADE:
            return self._cfg.wr_tr_fade
        if setup_type is BrooksSetupType.BO_FOLLOW_THROUGH:
            return self._cfg.wr_bo_follow
        if setup_type is BrooksSetupType.TR_BREAKOUT:
            return self._cfg.wr_tr_breakout
        if setup_type is BrooksSetupType.COMPRESSION_BREAKOUT:
            return self._cfg.wr_comp_breakout
        # Reversals (MTR, Wedge, Double Top/Bottom): lower prior win rate (~40-42%), require >= 2R swing reward
        return self._cfg.wr_reversal_2nd

    def build_plan(
        self,
        candidate: BrooksSetupCandidate,
        ctx: ChartContext,
        cycle_state: CycleState,
        opposing_provider: SingleTfOpposingLevelProvider,
        instrument: InstrumentSpec,
        snapshot_id: str,
        timeframe_label: str,
    ) -> TradePlan | None:
        """Compute entry, SL, single-TF target, net Trader's Equation EV, and construct TradePlan."""
        bar = candidate.signal_feat.bar
        side = candidate.side
        tick = instrument.tick_size
        atr = ctx.atr_value
        if atr is None or atr <= ZERO:
            self.rejected_reasons["NO_ATR"] += 1
            return None

        # 1. Entry price & order type (supports stop / market_close / limit_pullback via config)
        if candidate.entry_order_type is OrderType.LIMIT and candidate.entry_price_hint is not None:
            entry_price = round_price_tick(candidate.entry_price_hint, tick)
            order_type = OrderType.LIMIT
            entry_code = "BROOKS_LIMIT_ENTRY"
            entry_summary = f"在{entry_price}挂Maker限价单入场"
        elif self._cfg.entry_order_mode == "market_close":
            entry_price = round_price_tick(bar.close, tick)
            order_type = OrderType.MARKET
            entry_code = "BROOKS_MARKET_CLOSE"
            entry_summary = f"信号K收盘({entry_price})市价立即入场"
        elif self._cfg.entry_order_mode == "limit_pullback":
            retrace = max(Decimal("0.05"), min(Decimal("0.85"), self._cfg.limit_entry_retrace))
            if side is Side.LONG:
                raw_limit = bar.close - (bar.close - bar.low) * retrace
            else:
                raw_limit = bar.close + (bar.high - bar.close) * retrace
            entry_price = round_price_tick(raw_limit, tick)
            order_type = OrderType.LIMIT
            entry_code = "BROOKS_LIMIT_PULLBACK"
            entry_summary = f"在信号K回撤{int(retrace * 100)}%位({entry_price})挂Maker限价单入场"
        else:
            raw_entry = (bar.high + tick) if side is Side.LONG else (bar.low - tick)
            entry_price = round_price_tick(raw_entry, tick)
            order_type = OrderType.STOP_MARKET
            entry_code = "BROOKS_STOP_BREAK"
            entry_summary = f"信号K极值外1 tick({entry_price})挂突破单入场"

        cancel_px = round_price_tick(bar.low if side is Side.LONG else bar.high, tick)

        # 2. Structural stop loss + ATR buffer + optional ATR floor/ceiling geometry
        sl_buf = atr * self._cfg.sl_buffer_atr
        if side is Side.LONG:
            raw_sl = min(bar.low, candidate.sl_anchor) - sl_buf
            sl_price = round_price_tick(raw_sl, tick)
            if self._cfg.min_sl_atr > ZERO:
                sl_floor = round_price_tick(entry_price - atr * self._cfg.min_sl_atr, tick)
                sl_price = min(sl_price, sl_floor)
            if sl_price >= entry_price:
                self.rejected_reasons["INVALID_SL"] += 1
                return None
        else:
            raw_sl = max(bar.high, candidate.sl_anchor) + sl_buf
            sl_price = round_price_tick(raw_sl, tick)
            if self._cfg.min_sl_atr > ZERO:
                sl_ceil = round_price_tick(entry_price + atr * self._cfg.min_sl_atr, tick)
                sl_price = max(sl_price, sl_ceil)
            if sl_price <= entry_price:
                self.rejected_reasons["INVALID_SL"] += 1
                return None

        stop_dist = abs(entry_price - sl_price)
        if stop_dist <= ZERO:
            self.rejected_reasons["INVALID_SL"] += 1
            return None
        if self._cfg.max_sl_atr > ZERO and stop_dist > (atr * self._cfg.max_sl_atr):
            self.rejected_reasons["SL_TOO_WIDE"] += 1
            return None

        # 3. Single-TF Target (strictly from execution-TF TR edge / major swing / measured move)
        default_r = self._cfg.scalp_target_r if candidate.trade_style is TradeStyle.SCALP else self._cfg.swing_target_r
        default_tp = (
            entry_price + stop_dist * default_r
            if side is Side.LONG
            else entry_price - stop_dist * default_r
        )
        tp_candidate = candidate.target_hint if candidate.target_hint is not None else default_tp

        # Respect single-TF opposing level according to opposing_cap_mode
        if self._cfg.opposing_cap_mode != "off":
            opposing = opposing_provider.nearest_opposing_level(side, entry_price)
            if opposing is not None:
                front = (opposing.low - tick) if side is Side.LONG else (opposing.high + tick)
                if side is Side.LONG and front > entry_price:
                    tp_candidate = min(tp_candidate, front)
                elif side is Side.SHORT and front < entry_price:
                    tp_candidate = max(tp_candidate, front)

        tp_price = round_price_tick(tp_candidate, tick)
        if (side is Side.LONG and tp_price <= entry_price) or (side is Side.SHORT and tp_price >= entry_price):
            tp_price = round_price_tick(default_tp, tick)

        reward_r = abs(tp_price - entry_price) / stop_dist

        # 4. Net Trader's Equation EV check: P * Reward - (1 - P) * 1 - Fee_R > min_ev_r
        p_win = self.prior_win_rate(candidate.setup_type, cycle_state.cycle)
        if self._cfg.min_prior_win_rate > ZERO and p_win < self._cfg.min_prior_win_rate:
            self.rejected_reasons[f"LOW_WIN_RATE_{candidate.setup_type.value}"] += 1
            return None

        fee_profile = instrument.fee_profile or FeeProfile()
        slip_rate = fee_profile.slippage_bps / Decimal("10000")
        entry_cost = (
            fee_profile.maker_fee_rate
            if order_type is OrderType.LIMIT
            else (fee_profile.taker_fee_rate + slip_rate)
        )
        # Fixed limit TP uses maker exit; partial+trail blends maker partial + taker trailing average
        use_fixed_tp = (
            candidate.trade_style is TradeStyle.SCALP or self._cfg.swing_exit_mode == "fixed_tp"
        )
        exit_cost = (
            fee_profile.maker_fee_rate
            if use_fixed_tp
            else (fee_profile.maker_fee_rate + fee_profile.taker_fee_rate + slip_rate) / Decimal("2")
        )
        sl_pct = stop_dist / entry_price
        fee_r = (entry_cost + exit_cost) / sl_pct if sl_pct > ZERO else Decimal("99")

        if self._cfg.max_fee_r > ZERO and fee_r > self._cfg.max_fee_r:
            self.rejected_reasons[f"HIGH_FEE_R_{candidate.setup_type.value}"] += 1
            return None

        ev_r = p_win * reward_r - (ONE - p_win) - fee_r
        if ev_r <= self._cfg.min_ev_r:
            self.rejected_reasons[f"NEG_EV_{candidate.setup_type.value}"] += 1
            return None

        # 5. Exit policy (Scalp or swing_exit_mode=fixed_tp -> FIXED_LIMIT_TP; else PARTIAL_THEN_TRAIL)
        if use_fixed_tp:
            exit_policy = ExitPolicySpec(
                exit_mode=ExitMode.FIXED_LIMIT_TP,
                take_profit_price=tp_price,
                be_trigger_r=self._cfg.be_trigger_r,
                be_fee_buffer_r=self._cfg.be_fee_buffer_r,
                time_stop_bars=self._cfg.time_stop_bars,
                enable_premise_invalidation=False,
            )
            mode_name = "剥头皮" if candidate.trade_style is TradeStyle.SCALP else "波段固定止盈"
            tp_rationale = DecisionRationale(
                code="SCALP_FIXED_LIMIT_TP" if candidate.trade_style is TradeStyle.SCALP else "SWING_FIXED_LIMIT_TP",
                summary=f"{mode_name}模式在单周期目标{tp_price}({reward_r:.2f}R)挂全仓Maker限价止盈",
                evidence={"tp_price": str(tp_price), "reward_r": f"{reward_r:.2f}"},
            )
        else:
            partial_r = min(reward_r, max(self._cfg.partial_r_min, reward_r * self._cfg.partial_r_frac))
            partial_tp = round_price_tick(
                entry_price + stop_dist * partial_r if side is Side.LONG else entry_price - stop_dist * partial_r,
                tick,
            )
            exit_policy = ExitPolicySpec(
                exit_mode=ExitMode.PARTIAL_THEN_TRAIL,
                take_profit_price=tp_price,
                partial_tp_price=partial_tp,
                partial_close_pct=self._cfg.partial_close_pct,
                use_limit_partial_tp=self._cfg.partial_close_pct > ZERO,
                be_trigger_r=self._cfg.be_trigger_r,
                be_fee_buffer_r=self._cfg.be_fee_buffer_r,
                move_to_breakeven_on_trigger=True,
                trail_mode=TrailMode.STRUCTURE_SWING,
                time_stop_bars=self._cfg.time_stop_bars,
                enable_premise_invalidation=False,
            )
            tp_rationale = DecisionRationale(
                code="SWING_PARTIAL_AND_MINOR_TRAIL",
                summary=(
                    f"波段模式在{partial_tp}({partial_r:.2f}R)挂{int(self._cfg.partial_close_pct * 100)}%限价分批止盈，"
                    f"余仓按单周期结构追踪（目标参考{tp_price}/{reward_r:.2f}R）"
                ),
                evidence={
                    "partial_tp": str(partial_tp),
                    "target_ref": str(tp_price),
                    "reward_r": f"{reward_r:.2f}",
                },
            )

        # 6. Full single-TF Chinese PlanRationale (including Trader's Equation audit trail)
        eq_evidence = dict(candidate.evidence)
        eq_evidence.update(
            {
                "style": candidate.trade_style.value,
                "prior_p": f"{p_win:.2f}",
                "reward_r": f"{reward_r:.2f}",
                "fee_r": f"{fee_r:.3f}",
                "ev_r": f"{ev_r:+.3f}",
                "cycle": cycle_state.cycle.value,
                "always_in": cycle_state.always_in.value,
            }
        )
        signal_rationale = DecisionRationale(
            code=candidate.rationale_code,
            summary=(
                f"{candidate.rationale_summary}｜交易者方程: P={p_win:.0%}, R={reward_r:.2f}, "
                f"费损={fee_r:.2f}R, 净期望={ev_r:+.2f}R"
            ),
            tags=(candidate.setup_type.value, cycle_state.cycle.value, cycle_state.always_in.value),
            evidence=eq_evidence,
        )
        entry_rationale = DecisionRationale(
            code=entry_code,
            summary=entry_summary,
            evidence={"order_type": order_type.value, "entry_price": str(entry_price)},
        )
        sl_rationale = DecisionRationale(
            code="BROOKS_STRUCTURAL_SL",
            summary=f"单周期结构极值({candidate.sl_anchor:.2f})外加{self._cfg.sl_buffer_atr}xATR缓冲设止损{sl_price}",
            evidence={"sl_price": str(sl_price), "stop_dist": f"{stop_dist:.4f}"},
        )
        rationale = PlanRationale(
            signal=signal_rationale,
            entry=entry_rationale,
            stop_loss=sl_rationale,
            take_profit=tp_rationale,
            signal_bar_score=candidate.priority,
        )

        return TradePlan(
            signal_id=f"pa21_{candidate.setup_type.value.lower()}_{bar.symbol}_{timeframe_label}_{bar.ts_close}",
            symbol=bar.symbol,
            side=side,
            scenario_tag=candidate.setup_type.value,
            source=SignalSource.PYTHON_PA,
            ts_event=bar.ts_close,
            entry_spec=EntrySpec(
                order_type=order_type,
                entry_price=entry_price,
                ttl_bars=self._cfg.entry_ttl_bars,
                cancel_if_price_breaks=cancel_px,
            ),
            initial_stop_loss=sl_price,
            exit_policy=exit_policy,
            regime=cycle_to_legacy_regime(cycle_state.cycle),
            snapshot_id=snapshot_id,
            notes=signal_rationale.summary,
            strategy_id="pa_v2.1",
            strategy_version="2.1",
            timeframe_pair=timeframe_label,
            rationale=rationale,
        )
