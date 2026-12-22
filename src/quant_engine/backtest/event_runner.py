"""Synchronized multi-symbol 15m Event Contract Backtest Runner with exact Gate fee & fill simulation.

Enforces institutional anti-illusion standards:
  1. Strictly rolling causal retraining (Purged Walk-Forward: zero future bars in training/calibration).
  2. Fair-value-aware synthetic orderbook quoting via BSM digital option Φ(d2) + spread.
  3. Exact Gate Event Contract fees: 0% Maker, 0% Settlement, 0.07 * p * (1 - p) Taker.
  4. Conservative adverse-selection-aware Maker fill model (or guaranteed Taker fill).
  5. Reports BOTH actual compound metrics AND bare equal-stake EV/win-rate + 1,000-run Monte Carlo MC95 DD.
"""

from dataclasses import dataclass, field
from decimal import Decimal
import math
from typing import Any

import numpy as np

from quant_engine.domain.event_models import (
    CENT,
    EventCloseReason,
    EventExecutionMode,
    EventOrderBookQuote,
    EventOutcome,
    EventSettlementTrack,
    EventTradeRecord,
    GateEventFeeModel,
    ONE,
    ZERO,
)
from quant_engine.risk.event_gate import EventRiskAccountState, EventRiskGate
from quant_engine.strategy.event_contract.config import ALL_EVENT_FACTORS, EventStrategyConfig
from quant_engine.strategy.event_contract.factors import EventFactorDataset, EventFactorExtractor
from quant_engine.strategy.event_contract.policies import create_execution_policy
from quant_engine.strategy.event_contract.probability import EventProbabilityEnsemble


def _logit_scalar(p: float) -> float:
    pc = min(max(p, 1e-4), 1.0 - 1e-4)
    return math.log(pc / (1.0 - pc))


def _sigmoid_scalar(z: float) -> float:
    zc = min(max(z, -20.0), 20.0)
    return 1.0 / (1.0 + math.exp(-zc))


@dataclass(frozen=True, slots=True)
class EventBacktestReport:
    """Comprehensive backtest audit metrics including bare-stake EV and Monte Carlo tail risk."""

    config_summary: dict[str, Any]
    start_ts: int
    end_ts: int
    span_days: float
    initial_equity: Decimal
    ending_equity: Decimal
    total_return_pct: float
    return_30d_equiv_pct: float
    max_drawdown_pct: float
    mc95_max_drawdown_pct: float
    total_trades: int
    wins: int
    losses: int
    ties: int
    win_rate: float
    # Bare equal-stake metrics (proves underlying alpha independent of ladder sizing!)
    bare_ev_per_dollar: float
    bare_total_roi_pct: float
    avg_entry_price: float
    avg_predicted_prob: float
    brier_score: float
    ece_calibration: float
    total_fees_usdt: Decimal
    maker_fill_rate: float
    trades_by_symbol: dict[str, int] = field(default_factory=dict)
    win_rate_by_symbol: dict[str, float] = field(default_factory=dict)
    reject_reasons: dict[str, int] = field(default_factory=dict)
    trades: list[EventTradeRecord] = field(default_factory=list)


class EventBacktestRunner:
    """Replays 1..N aligned symbol datasets across synchronized 15m quarter-hour windows."""

    def __init__(
        self,
        config: EventStrategyConfig,
        initial_equity: Decimal = Decimal("1000"),
    ) -> None:
        self.config = config
        self.initial_equity = initial_equity
        self.fee_model = GateEventFeeModel(taker_fee_coeff=config.taker_fee_coeff)
        self.policy = create_execution_policy(config.execution_mode)
        self.risk_gate = EventRiskGate(config, self.fee_model)

    def _quote_at_minute(
        self,
        ds: EventFactorDataset,
        w_idx: int,
        minute: int,
    ) -> EventOrderBookQuote:
        """Build fair-value-aware synthetic Gate orderbook quote strictly from closed bar `idx_m0 + m - 1`."""
        idx_m0 = int(ds.window_start_indices[w_idx])
        ref_idx = idx_m0 + minute - 1
        current_spot = float(ds.spot_close[ref_idx])
        sigma_1m = float(ds.sigma_1m[ref_idx])
        rem_min = float(ds.window_minutes - minute)

        if self.config.settlement_track is EventSettlementTrack.TWAP_60S:
            strike = float(ds.strike_twap[w_idx])
        else:
            strike = float(ds.strike_spot[w_idx])

        # Fair market-maker midpoint probability via BSM digital option
        fair_up = EventFactorExtractor.bsm_fair_prob_up(current_spot, strike, sigma_1m, rem_min)
        mid_up = self.fee_model.round_price(Decimal(f"{fair_up:.4f}"))

        half_sp_maker = self.config.maker_half_spread
        half_sp_taker = self.config.taker_half_spread

        up_bid = self.fee_model.round_price(mid_up - half_sp_maker)
        up_ask = self.fee_model.round_price(mid_up + half_sp_taker)
        dn_mid = ONE - mid_up
        dn_bid = self.fee_model.round_price(dn_mid - half_sp_maker)
        dn_ask = self.fee_model.round_price(dn_mid + half_sp_taker)

        return EventOrderBookQuote(
            window_start_ts=int(ds.window_start_ts[w_idx]),
            window_end_ts=int(ds.window_end_ts[w_idx]),
            ts_event=int(ds.ts_open[idx_m0] + minute * 60_000),
            up_bid=up_bid,
            up_ask=up_ask,
            down_bid=dn_bid,
            down_ask=dn_ask,
            mid_prob_up=mid_up,
            is_synthetic=True,
        )

    def _check_maker_fill(
        self,
        ds: EventFactorDataset,
        w_idx: int,
        minute: int,
        outcome: EventOutcome,
        limit_price: Decimal,
    ) -> bool:
        """Conservative adverse-selection-aware Maker limit fill check.

        If `maker_fill_require_touch` is True, a Maker buy placed at `limit_price` at minute `m`
        fills only if during bar `m` (or `m+1`) the underlying price dips/rises across the
        price corresponding to `limit_price` (meaning a counterparty actually hits our resting bid!).
        """
        if not self.config.maker_fill_require_touch:
            return True
        idx_m0 = int(ds.window_start_indices[w_idx])
        bar_idx = idx_m0 + minute
        ref_spot = float(ds.spot_close[bar_idx - 1])
        sigma_1m = float(ds.sigma_1m[bar_idx - 1])
        # Strict adverse-selection-aware Maker fill check:
        # Resting bid only fills if underlying moves strictly AGAINST our bet by >= maker_adverse_sigma * sigma_1m
        # during the entry minute so an aggressive seller actually crosses our passive Maker bid.
        adverse_move = max(self.config.maker_adverse_sigma * sigma_1m, 0.0002)
        if outcome is EventOutcome.UP:
            return float(ds.spot_low[bar_idx]) <= ref_spot * (1.0 - adverse_move)
        return float(ds.spot_high[bar_idx]) >= ref_spot * (1.0 + adverse_move)

    def _precompute_pooled_causal_predictions(
        self,
        datasets: dict[str, EventFactorDataset],
        active_syms: list[str],
        eval_start_ts: int,
        eval_end_ts: int,
    ) -> dict[str, tuple[dict[int, float], dict[int, float]]]:
        """Train a shared cross-crypto ensemble strictly causally across all symbols per daily WFO step.

        Pooling 6 standardized symbols increases per-fold binary training samples by 6x (~25k windows),
        dramatically sharpening tail probability calibration while enforcing strict timestamp purging.
        """
        name_to_idx = {name: i for i, name in enumerate(ALL_EVENT_FACTORS)}
        active_cols = [name_to_idx[n] for n in self.config.enabled_factors if n in name_to_idx]
        if not active_cols:
            active_cols = list(range(len(ALL_EVENT_FACTORS)))
        regime_names = ("F15_har_rv_and_vr_regime",)
        regime_sub_idx = tuple(
            pos for pos, col_i in enumerate(active_cols) if ALL_EVENT_FACTORS[col_i] in regime_names
        )

        # Pre-extract per-symbol arrays
        # IMPORTANT: Always train the directional alpha model on `y_up_spot` (future 15m drift from S_T0)
        # so that on TWAP_60S the model outputs pure residual alpha over BSM fair value rather than
        # double-counting the already-priced-in (S_T0 - Start_TWAP) basis!
        sym_X: dict[str, np.ndarray] = {}
        sym_y: dict[str, np.ndarray] = {}
        sym_ts: dict[str, np.ndarray] = {}
        all_eval_ts_set: set[int] = set()
        for s in active_syms:
            ds = datasets[s]
            sym_X[s] = ds.bar_factors[ds.window_start_indices - 1]
            sym_y[s] = ds.y_up_spot
            sym_ts[s] = ds.window_start_ts
            mask = (ds.window_start_ts >= eval_start_ts) & (ds.window_start_ts <= eval_end_ts)
            for t in ds.window_start_ts[mask]:
                all_eval_ts_set.add(int(t))

        sorted_eval_ts = sorted(all_eval_ts_set)
        preds_out: dict[str, tuple[dict[int, float], dict[int, float]]] = {s: ({}, {}) for s in active_syms}
        if not sorted_eval_ts:
            return preds_out

        w_ms = self.config.window_minutes * 60_000
        retrain_ms = max(1, self.config.retrain_interval_windows) * w_ms
        lookback_ms = self.config.train_lookback_windows * w_ms
        purge_ms = max(1, self.config.purge_windows) * w_ms

        cursor_ts = sorted_eval_ts[0]
        last_ts = sorted_eval_ts[-1]
        while cursor_ts <= last_ts:
            chunk_end_ts = min(cursor_ts + retrain_ms - w_ms, last_ts)
            # Strictly causal timestamp bounds: training windows MUST have started <= cursor_ts - purge_ms
            tr_end_ts = cursor_ts - purge_ms
            tr_start_ts = tr_end_ts - lookback_ms

            X_parts = []
            y_parts = []
            for s in active_syms:
                ts_arr = sym_ts[s]
                m = (ts_arr >= tr_start_ts) & (ts_arr <= tr_end_ts)
                if np.any(m):
                    X_parts.append(sym_X[s][m])
                    y_parts.append(sym_y[s][m])

            if X_parts:
                X_tr = np.vstack(X_parts)
                y_tr = np.concatenate(y_parts)
            else:
                X_tr = np.empty((0, len(ALL_EVENT_FACTORS)))
                y_tr = np.empty((0,))

            model: EventProbabilityEnsemble | None = None
            if len(y_tr) >= 200:
                model = EventProbabilityEnsemble(
                    l2_reg=self.config.l2_reg,
                    gbdt_n_estimators=self.config.gbdt_n_estimators,
                    gbdt_learning_rate=self.config.gbdt_learning_rate,
                    gbdt_max_depth=self.config.gbdt_max_depth,
                    gbdt_min_leaf=self.config.gbdt_min_leaf,
                    weight_logistic=self.config.weight_logistic,
                    weight_gated=self.config.weight_gated,
                    weight_gbdt=self.config.weight_gbdt,
                    calibration_method=self.config.calibration_method,
                    regime_col_indices=regime_sub_idx,
                    active_col_indices=active_cols,
                )
                model.fit(X_tr, y_tr)

            for s in active_syms:
                ts_arr = sym_ts[s]
                em = (ts_arr >= cursor_ts) & (ts_arr <= chunk_end_ts)
                e_idx = np.nonzero(em)[0]
                if len(e_idx) == 0:
                    continue
                if model is not None:
                    probs, aggs = model.predict_batch(sym_X[s][e_idx])
                    for wi, pr, ag in zip(e_idx, probs, aggs):
                        preds_out[s][0][int(wi)] = float(pr)
                        preds_out[s][1][int(wi)] = float(ag)
                else:
                    for wi in e_idx:
                        preds_out[s][0][int(wi)] = 0.5
                        preds_out[s][1][int(wi)] = 0.5

            cursor_ts = chunk_end_ts + w_ms

        return preds_out

    def _precompute_causal_predictions(
        self,
        ds: EventFactorDataset,
        eval_start_ts: int,
        eval_end_ts: int,
    ) -> tuple[dict[int, float], dict[int, float]]:
        """Run strictly causal rolling Purged WFO model fits for one symbol.

        Returns maps: window_index -> (prob_up_at_m0, agreement_at_m0).
        """
        w_arr = ds.window_start_indices
        n_w = len(w_arr)
        X_all = ds.bar_factors[w_arr - 1]
        y_all = (
            ds.y_up_twap
            if self.config.settlement_track is EventSettlementTrack.TWAP_60S
            else ds.y_up_spot
        )

        # Resolve active factor column indices
        name_to_idx = {name: i for i, name in enumerate(ALL_EVENT_FACTORS)}
        active_cols = [name_to_idx[n] for n in self.config.enabled_factors if n in name_to_idx]
        if not active_cols:
            active_cols = list(range(len(ALL_EVENT_FACTORS)))

        # Locate volatility/VR regime column inside active_cols for regime gating
        regime_names = ("F15_har_rv_and_vr_regime",)
        regime_sub_idx = tuple(
            pos for pos, col_i in enumerate(active_cols) if ALL_EVENT_FACTORS[col_i] in regime_names
        )

        # Find evaluation window index bounds
        eval_mask = (ds.window_start_ts >= eval_start_ts) & (ds.window_start_ts <= eval_end_ts)
        eval_indices = np.nonzero(eval_mask)[0]
        if len(eval_indices) == 0:
            return {}, {}

        first_eval = int(eval_indices[0])
        last_eval = int(eval_indices[-1])
        retrain_step = max(1, self.config.retrain_interval_windows)
        lookback = self.config.train_lookback_windows
        purge = max(1, self.config.purge_windows)

        prob_map: dict[int, float] = {}
        agg_map: dict[int, float] = {}

        cursor = first_eval
        while cursor <= last_eval:
            chunk_end = min(cursor + retrain_step - 1, last_eval)
            # Strictly causal training window: ends at cursor - purge (never touches cursor or future!)
            train_end = cursor - purge
            train_start = max(0, train_end - lookback)

            if train_end - train_start >= 120:
                model = EventProbabilityEnsemble(
                    l2_reg=self.config.l2_reg,
                    gbdt_n_estimators=self.config.gbdt_n_estimators,
                    gbdt_learning_rate=self.config.gbdt_learning_rate,
                    gbdt_max_depth=self.config.gbdt_max_depth,
                    gbdt_min_leaf=self.config.gbdt_min_leaf,
                    weight_logistic=self.config.weight_logistic,
                    weight_gated=self.config.weight_gated,
                    weight_gbdt=self.config.weight_gbdt,
                    calibration_method=self.config.calibration_method,
                    regime_col_indices=regime_sub_idx,
                    active_col_indices=active_cols,
                )
                model.fit(X_all[train_start:train_end], y_all[train_start:train_end])
                probs, aggs = model.predict_batch(X_all[cursor : chunk_end + 1])
                for offset, wi in enumerate(range(cursor, chunk_end + 1)):
                    prob_map[wi] = float(probs[offset])
                    agg_map[wi] = float(aggs[offset])
            else:
                for wi in range(cursor, chunk_end + 1):
                    prob_map[wi] = 0.5
                    agg_map[wi] = 0.5

            cursor = chunk_end + 1

        return prob_map, agg_map

    def run(
        self,
        datasets: dict[str, EventFactorDataset],
        *,
        eval_start_ts: int | None = None,
        eval_end_ts: int | None = None,
        precomputed_preds: dict[str, tuple[dict[int, float], dict[int, float]]] | None = None,
        mc_simulations: int = 1000,
        mc_seed: int = 42,
    ) -> EventBacktestReport:
        """Execute full multi-symbol synchronized event contract backtest."""
        active_syms = [s for s in self.config.symbols if s in datasets]
        if not active_syms:
            active_syms = sorted(datasets.keys())

        # Determine global timestamp bounds
        all_min_ts = min(int(datasets[s].window_start_ts[0]) for s in active_syms)
        all_max_ts = max(int(datasets[s].window_start_ts[-1]) for s in active_syms)
        start_ts = eval_start_ts if eval_start_ts is not None else all_min_ts
        end_ts = eval_end_ts if eval_end_ts is not None else all_max_ts

        # Build causal predictions (cross-symbol pooled or per-symbol) unless precomputed cache supplied
        preds_by_sym: dict[str, tuple[dict[int, float], dict[int, float]]] = {}
        ts_to_widx: dict[str, dict[int, int]] = {}
        all_window_ts_set: set[int] = set()

        if precomputed_preds is not None:
            preds_by_sym = precomputed_preds
        elif self.config.pool_symbols_for_training and len(active_syms) > 1:
            preds_by_sym = self._precompute_pooled_causal_predictions(datasets, active_syms, start_ts, end_ts)
        else:
            for sym in active_syms:
                preds_by_sym[sym] = self._precompute_causal_predictions(datasets[sym], start_ts, end_ts)

        for sym in active_syms:
            ds = datasets[sym]
            mapping: dict[int, int] = {}
            for wi, t in enumerate(ds.window_start_ts):
                ti = int(t)
                if start_ts <= ti <= end_ts:
                    mapping[ti] = wi
                    all_window_ts_set.add(ti)
            ts_to_widx[sym] = mapping

        sorted_windows = sorted(all_window_ts_set)
        account = EventRiskAccountState(
            equity=self.initial_equity,
            peak_equity=self.initial_equity,
        )
        trades: list[EventTradeRecord] = []
        reject_reasons: dict[str, int] = {}
        maker_attempts = 0
        maker_fills = 0
        total_fees = ZERO

        for w_ts in sorted_windows:
            self.risk_gate.on_new_window(account, w_ts)

            # Evaluate candidate signals across all symbols in this 15m window; rank by highest net_ev
            window_candidates: list[tuple[Decimal, str, int, Any]] = []
            for sym in active_syms:
                w_idx = ts_to_widx[sym].get(w_ts)
                if w_idx is None:
                    continue
                ds = datasets[sym]
                prob_m0 = preds_by_sym[sym][0].get(w_idx, 0.5)
                agg_m0 = preds_by_sym[sym][1].get(w_idx, 0.5)

                # Evaluate allowed entry minutes chronologically; stop at first qualifying entry per symbol/window
                for minute in self.config.allowed_entry_minutes:
                    quote = self._quote_at_minute(ds, w_idx, minute)
                    if minute == 0 and self.config.settlement_track is EventSettlementTrack.SPOT_INDEX:
                        prob_up = prob_m0
                    else:
                        # Fuse BSM fair-value logit with remaining-horizon directional alpha shift
                        # Works seamlessly for both TWAP_60S m=0 (non-0.50 strike) and intra-window m>0!
                        w_m = float(ds.window_minutes)
                        alpha_shift = _logit_scalar(prob_m0) * math.sqrt(max(w_m - minute, 0.5) / w_m)
                        prob_up = _sigmoid_scalar(_logit_scalar(float(quote.mid_prob_up)) + alpha_shift)

                    plan = self.policy.evaluate_entry(
                        symbol=sym,
                        minute_in_window=minute,
                        quote=quote,
                        prob_up=prob_up,
                        agreement=agg_m0,
                        config=self.config,
                        fee_model=self.fee_model,
                    )
                    if plan is not None:
                        window_candidates.append((plan.net_ev_per_share, sym, w_idx, plan))
                        break

            # Highest net-EV opportunities get first claim on correlated concurrency & window risk budget
            window_candidates.sort(key=lambda item: item[0], reverse=True)

            # PHASE 1 (ENTRY): Approve & open all qualifying positions for this window BEFORE any settlement!
            # Guarantees zero intra-window outcome leakage into risk_gate / ladder_step / daily_halted.
            opened_this_window: list[tuple[str, int, Any, Any, Decimal, Decimal, Decimal]] = []
            for _, sym, w_idx, plan in window_candidates:
                ds = datasets[sym]
                if plan.is_maker_entry:
                    maker_attempts += 1
                    if not self._check_maker_fill(ds, w_idx, plan.minute_in_window, plan.outcome, plan.limit_price):
                        reject_reasons["MAKER_UNFILLED"] = reject_reasons.get("MAKER_UNFILLED", 0) + 1
                        continue
                    maker_fills += 1

                approval = self.risk_gate.evaluate(plan, account)
                if not approval.approved:
                    reject_reasons[approval.reject_reason] = reject_reasons.get(approval.reject_reason, 0) + 1
                    continue

                entry_price = plan.limit_price
                shares = approval.shares
                entry_fee = self.fee_model.order_fee(entry_price, shares, is_maker=plan.is_maker_entry)
                stake_usdt = (entry_price * shares + entry_fee).quantize(CENT)
                opened_this_window.append((sym, w_idx, plan, approval, entry_price, entry_fee, stake_usdt))

            # PHASE 2 (SETTLEMENT): Settle all positions opened in this window AFTER entries are locked.
            for sym, w_idx, plan, approval, entry_price, entry_fee, stake_usdt in opened_this_window:
                ds = datasets[sym]
                shares = approval.shares

                exit_price: Decimal | None = None
                exit_fee = ZERO
                exit_ts = int(ds.window_end_ts[w_idx])
                close_reason: EventCloseReason | None = None

                if plan.early_tp_price is not None or plan.early_sl_price is not None:
                    start_m = max(plan.minute_in_window + 1, self.config.early_exit_min_minute)
                    end_m = min(14, self.config.early_exit_max_minute)
                    for m in range(start_m, end_m + 1):
                        q_m = self._quote_at_minute(ds, w_idx, m)
                        bid_m = q_m.bid_for(plan.outcome)
                        if plan.early_sl_price is not None and bid_m <= plan.early_sl_price:
                            exit_price = bid_m
                            exit_fee = self.fee_model.order_fee(
                                exit_price, shares, is_maker=not self.config.early_exit_use_taker
                            )
                            exit_ts = q_m.ts_event
                            close_reason = EventCloseReason.EARLY_SL
                            break
                        if plan.early_tp_price is not None and bid_m >= plan.early_tp_price:
                            exit_price = plan.early_tp_price
                            exit_fee = self.fee_model.order_fee(exit_price, shares, is_maker=True)
                            exit_ts = q_m.ts_event
                            close_reason = EventCloseReason.EARLY_TP
                            break

                if exit_price is None:
                    y_val = float(
                        ds.y_up_twap[w_idx]
                        if self.config.settlement_track is EventSettlementTrack.TWAP_60S
                        else ds.y_up_spot[w_idx]
                    )
                    if y_val == 0.5:
                        exit_price = Decimal("0.50")
                        close_reason = EventCloseReason.EXPIRY_TIE_HALF
                    else:
                        won = (plan.outcome is EventOutcome.UP and y_val == 1.0) or (
                            plan.outcome is EventOutcome.DOWN and y_val == 0.0
                        )
                        exit_price = ONE if won else ZERO
                        close_reason = EventCloseReason.EXPIRY_WIN if won else EventCloseReason.EXPIRY_LOSS

                assert close_reason is not None
                gross_pnl = ((exit_price - entry_price) * shares).quantize(CENT)
                net_pnl = (gross_pnl - entry_fee - exit_fee).quantize(CENT)
                roi = (net_pnl / stake_usdt) if stake_usdt > ZERO else ZERO
                total_fees += entry_fee + exit_fee

                self.risk_gate.on_trade_settled(account, net_pnl, approval.ladder_step)

                rec = EventTradeRecord(
                    trade_id=plan.signal_id,
                    symbol=sym,
                    window_start_ts=plan.window_start_ts,
                    window_end_ts=plan.window_end_ts,
                    entry_ts=plan.ts_event,
                    exit_ts=exit_ts,
                    minute_in_window=plan.minute_in_window,
                    outcome=plan.outcome,
                    execution_mode=plan.execution_mode,
                    settlement_track=plan.settlement_track,
                    is_maker_entry=plan.is_maker_entry,
                    entry_price=entry_price,
                    exit_price=exit_price,
                    shares=shares,
                    stake_usdt=stake_usdt,
                    entry_fee_usdt=entry_fee,
                    exit_fee_usdt=exit_fee,
                    gross_pnl_usdt=gross_pnl,
                    net_pnl_usdt=net_pnl,
                    roi_on_stake=roi,
                    model_prob_win=plan.model_prob_win,
                    net_ev_predicted=plan.net_ev_per_share,
                    ladder_step=approval.ladder_step,
                    close_reason=close_reason,
                    equity_after=account.equity,
                    regime_tag=plan.regime_tag,
                )
                trades.append(rec)

        return self._build_report(
            start_ts=start_ts,
            end_ts=end_ts,
            trades=trades,
            ending_equity=account.equity,
            total_fees=total_fees,
            maker_attempts=maker_attempts,
            maker_fills=maker_fills,
            reject_reasons=reject_reasons,
            mc_simulations=mc_simulations,
            mc_seed=mc_seed,
        )

    def _build_report(
        self,
        *,
        start_ts: int,
        end_ts: int,
        trades: list[EventTradeRecord],
        ending_equity: Decimal,
        total_fees: Decimal,
        maker_attempts: int,
        maker_fills: int,
        reject_reasons: dict[str, int],
        mc_simulations: int,
        mc_seed: int,
    ) -> EventBacktestReport:
        span_days = max((end_ts - start_ts) / 86_400_000.0, 1.0)
        init_f = float(self.initial_equity)
        end_f = float(ending_equity)
        total_ret = (end_f / init_f - 1.0) * 100.0 if init_f > 0 else 0.0
        # Geometric 30-day equivalent return
        if end_f > 0 and init_f > 0:
            ret_30d = ((end_f / init_f) ** (30.0 / span_days) - 1.0) * 100.0
        else:
            ret_30d = -100.0

        # Compute exact realized max drawdown on equity curve
        peak = init_f
        max_dd = 0.0
        for t in trades:
            eq = float(t.equity_after)
            if eq > peak:
                peak = eq
            dd = (peak - eq) / peak if peak > 0 else 0.0
            if dd > max_dd:
                max_dd = dd

        n_trades = len(trades)
        wins = sum(1 for t in trades if t.net_pnl_usdt > ZERO)
        losses = sum(1 for t in trades if t.net_pnl_usdt < ZERO)
        ties = n_trades - wins - losses
        win_rate = (wins / (wins + losses)) if (wins + losses) > 0 else 0.0

        # Bare equal-stake metrics (1.00 USDT stake per trade, independent of sizing/ladder!)
        bare_rois = [float(t.roi_on_stake) for t in trades]
        bare_ev = float(np.mean(bare_rois)) if bare_rois else 0.0
        bare_total_roi_pct = float(np.sum(bare_rois) * 100.0) if bare_rois else 0.0

        avg_entry = float(np.mean([float(t.entry_price) for t in trades])) if trades else 0.5
        avg_pred = float(np.mean([float(t.model_prob_win) for t in trades])) if trades else 0.5

        # Calibration audit (Brier score & 5-bin ECE on settled trades)
        if trades:
            p_arr = np.array([float(t.model_prob_win) for t in trades], dtype=np.float64)
            y_arr = np.array([1.0 if t.net_pnl_usdt > ZERO else 0.0 for t in trades], dtype=np.float64)
            brier = float(np.mean((p_arr - y_arr) ** 2))
            ece = 0.0
            bins = np.linspace(0.50, 0.90, 6)
            for b0, b1 in zip(bins[:-1], bins[1:]):
                m = (p_arr >= b0) & (p_arr < b1)
                if np.any(m):
                    ece += (np.sum(m) / len(p_arr)) * abs(float(np.mean(p_arr[m])) - float(np.mean(y_arr[m])))
        else:
            brier = 0.25
            ece = 0.0

        # 1,000-trial Monte Carlo bootstrap of trade equity returns (measuring 95th-percentile MaxDD)
        mc95_dd = max_dd * 100.0
        if n_trades >= 20 and mc_simulations > 0:
            eq_returns: list[float] = []
            prev_eq = init_f
            for t in trades:
                cur_eq = float(t.equity_after)
                eq_returns.append((cur_eq - prev_eq) / max(prev_eq, 1e-6))
                prev_eq = cur_eq
            r_arr = np.array(eq_returns, dtype=np.float64)
            rng = np.random.default_rng(mc_seed)
            dds = np.empty(mc_simulations, dtype=np.float64)
            for s in range(mc_simulations):
                sample = rng.choice(r_arr, size=n_trades, replace=True)
                curve = np.cumprod(1.0 + np.clip(sample, -0.95, 5.0))
                run_peak = np.maximum.accumulate(np.concatenate([[1.0], curve]))[1:]
                dds[s] = float(np.max((run_peak - curve) / np.maximum(run_peak, 1e-9)))
            mc95_dd = float(np.percentile(dds, 95)) * 100.0

        by_sym_cnt: dict[str, int] = {}
        by_sym_win: dict[str, int] = {}
        for t in trades:
            by_sym_cnt[t.symbol] = by_sym_cnt.get(t.symbol, 0) + 1
            if t.net_pnl_usdt > ZERO:
                by_sym_win[t.symbol] = by_sym_win.get(t.symbol, 0) + 1
        by_sym_wr = {s: by_sym_win.get(s, 0) / cnt for s, cnt in by_sym_cnt.items()}

        return EventBacktestReport(
            config_summary=self.config.to_summary_dict(),
            start_ts=start_ts,
            end_ts=end_ts,
            span_days=span_days,
            initial_equity=self.initial_equity,
            ending_equity=ending_equity,
            total_return_pct=total_ret,
            return_30d_equiv_pct=ret_30d,
            max_drawdown_pct=max_dd * 100.0,
            mc95_max_drawdown_pct=mc95_dd,
            total_trades=n_trades,
            wins=wins,
            losses=losses,
            ties=ties,
            win_rate=win_rate,
            bare_ev_per_dollar=bare_ev,
            bare_total_roi_pct=bare_total_roi_pct,
            avg_entry_price=avg_entry,
            avg_predicted_prob=avg_pred,
            brier_score=brier,
            ece_calibration=ece,
            total_fees_usdt=total_fees,
            maker_fill_rate=(maker_fills / maker_attempts) if maker_attempts > 0 else 1.0,
            trades_by_symbol=by_sym_cnt,
            win_rate_by_symbol=by_sym_wr,
            reject_reasons=reject_reasons,
            trades=trades,
        )


class MultiHorizonEventRunner:
    """Chronologically replays multiple Event Contract horizons (e.g. 5m + 15m) on one shared account.

    Enforces strict event-time causality:
      - Positions are ONLY settled when `window_end_ts <= current_ts`.
      - All entries opening at timestamp `t` share the exact pre-entry account watermark (zero leakage).
      - Global daily loss circuit breaker & drawdown half-sizing govern all horizons jointly.
    """

    def __init__(
        self,
        horizon_configs: list[EventStrategyConfig],
        initial_equity: Decimal = Decimal("1000"),
        global_daily_loss_limit_pct: Decimal = Decimal("0.06"),
        global_drawdown_halve_pct: Decimal = Decimal("0.10"),
        global_max_open_risk_pct: Decimal = Decimal("0.06"),
    ) -> None:
        if not horizon_configs:
            raise ValueError("At least one horizon config is required.")
        self.horizon_configs = horizon_configs
        self.initial_equity = initial_equity
        self.global_daily_loss_limit_pct = global_daily_loss_limit_pct
        self.global_drawdown_halve_pct = global_drawdown_halve_pct
        self.global_max_open_risk_pct = global_max_open_risk_pct
        self.runners = [EventBacktestRunner(cfg, initial_equity=initial_equity) for cfg in horizon_configs]

    def run(
        self,
        datasets_by_horizon: list[dict[str, EventFactorDataset]],
        *,
        eval_start_ts: int,
        eval_end_ts: int,
        precomputed_preds_by_horizon: list[dict[str, tuple[dict[int, float], dict[int, float]]]] | None = None,
        mc_simulations: int = 1000,
        mc_seed: int = 2026,
    ) -> EventBacktestReport:
        """Simulate all horizons jointly on a single chronological event clock."""
        # Step 1: Precompute strictly causal predictions & index maps per horizon
        preds_list: list[dict[str, tuple[dict[int, float], dict[int, float]]]] = []
        ts_maps: list[dict[str, dict[int, int]]] = []
        all_entry_ts: set[int] = set()

        for h_i, (runner, dsets) in enumerate(zip(self.runners, datasets_by_horizon)):
            active_syms = [s for s in runner.config.symbols if s in dsets] or sorted(dsets.keys())
            if precomputed_preds_by_horizon is not None:
                preds = precomputed_preds_by_horizon[h_i]
            elif runner.config.pool_symbols_for_training and len(active_syms) > 1:
                preds = runner._precompute_pooled_causal_predictions(dsets, active_syms, eval_start_ts, eval_end_ts)
            else:
                preds = {s: runner._precompute_causal_predictions(dsets[s], eval_start_ts, eval_end_ts) for s in active_syms}
            preds_list.append(preds)

            h_map: dict[str, dict[int, int]] = {}
            for s in active_syms:
                ds = dsets[s]
                m: dict[int, int] = {}
                for wi, t in enumerate(ds.window_start_ts):
                    ti = int(t)
                    if eval_start_ts <= ti <= eval_end_ts:
                        m[ti] = wi
                        all_entry_ts.add(ti)
                h_map[s] = m
            ts_maps.append(h_map)

        sorted_ts = sorted(all_entry_ts)
        shared_account = EventRiskAccountState(
            equity=self.initial_equity,
            peak_equity=self.initial_equity,
        )
        # Isolate recovery ladder & cooldown per horizon so e.g. a 5m loss never escalates 15m sizing
        horizon_ladder_states: list[dict[str, int]] = [
            {"ladder_step": 0, "cooldown_remaining_windows": 0, "consecutive_losses": 0}
            for _ in self.runners
        ]
        # Active open positions awaiting expiry: list of dicts
        open_positions: list[dict[str, Any]] = []
        trades: list[EventTradeRecord] = []
        reject_reasons: dict[str, int] = {}
        total_fees = ZERO
        maker_attempts = 0
        maker_fills = 0

        def _settle_due(now_ts: int) -> None:
            nonlocal total_fees, open_positions
            still_open: list[dict[str, Any]] = []
            due: list[dict[str, Any]] = []
            for pos in open_positions:
                if pos["exit_ts"] <= now_ts:
                    due.append(pos)
                else:
                    still_open.append(pos)
            open_positions = still_open
            due.sort(key=lambda p: (p["exit_ts"], p["symbol"]))
            for pos in due:
                runner = self.runners[pos["h_i"]]
                h_state = horizon_ladder_states[pos["h_i"]]
                net_pnl: Decimal = pos["net_pnl"]
                total_fees += pos["entry_fee"] + pos["exit_fee"]
                shared_account.ladder_step = h_state["ladder_step"]
                shared_account.cooldown_remaining_windows = h_state["cooldown_remaining_windows"]
                shared_account.consecutive_losses = h_state["consecutive_losses"]
                runner.risk_gate.on_trade_settled(shared_account, net_pnl, pos["ladder_step"])
                h_state["ladder_step"] = shared_account.ladder_step
                h_state["cooldown_remaining_windows"] = shared_account.cooldown_remaining_windows
                h_state["consecutive_losses"] = shared_account.consecutive_losses
                # Enforce global daily circuit breaker
                if shared_account.day_start_equity > ZERO:
                    dloss = (shared_account.day_start_equity - shared_account.equity) / shared_account.day_start_equity
                    if dloss >= self.global_daily_loss_limit_pct:
                        shared_account.daily_halted = True
                rec = EventTradeRecord(
                    trade_id=pos["plan"].signal_id,
                    symbol=pos["symbol"],
                    window_start_ts=pos["plan"].window_start_ts,
                    window_end_ts=pos["plan"].window_end_ts,
                    entry_ts=pos["plan"].ts_event,
                    exit_ts=pos["exit_ts"],
                    minute_in_window=pos["plan"].minute_in_window,
                    outcome=pos["plan"].outcome,
                    execution_mode=pos["plan"].execution_mode,
                    settlement_track=pos["plan"].settlement_track,
                    is_maker_entry=pos["plan"].is_maker_entry,
                    entry_price=pos["entry_price"],
                    exit_price=pos["exit_price"],
                    shares=pos["shares"],
                    stake_usdt=pos["stake_usdt"],
                    entry_fee_usdt=pos["entry_fee"],
                    exit_fee_usdt=pos["exit_fee"],
                    gross_pnl_usdt=pos["gross_pnl"],
                    net_pnl_usdt=net_pnl,
                    roi_on_stake=pos["roi"],
                    model_prob_win=pos["plan"].model_prob_win,
                    net_ev_predicted=pos["plan"].net_ev_per_share,
                    ladder_step=pos["ladder_step"],
                    close_reason=pos["close_reason"],
                    equity_after=shared_account.equity,
                    regime_tag=f"{runner.config.window_minutes}m",
                )
                trades.append(rec)

        for cur_ts in sorted_ts:
            # 1. Settle all positions whose expiry <= cur_ts BEFORE evaluating new entries at cur_ts
            _settle_due(cur_ts)

            # Sync UTC day reset across shared account; decrement each horizon's cooldown only on its own boundary
            shared_account.cooldown_remaining_windows = 0
            self.runners[0].risk_gate.on_new_window(shared_account, cur_ts)
            for h_idx, h_runner in enumerate(self.runners):
                w_ms_h = h_runner.config.window_minutes * 60_000
                if cur_ts % w_ms_h == 0 and horizon_ladder_states[h_idx]["cooldown_remaining_windows"] > 0:
                    horizon_ladder_states[h_idx]["cooldown_remaining_windows"] -= 1
            if shared_account.daily_halted:
                continue

            current_open_risk = sum((p["stake_usdt"] for p in open_positions), ZERO)
            max_open_risk = shared_account.equity * self.global_max_open_risk_pct

            # 2. Collect candidates across all horizons starting at cur_ts
            for h_i, (runner, dsets, preds, h_map) in enumerate(
                zip(self.runners, datasets_by_horizon, preds_list, ts_maps)
            ):
                active_syms = list(h_map.keys())
                cands: list[tuple[Decimal, str, int, Any]] = []
                for sym in active_syms:
                    w_idx = h_map[sym].get(cur_ts)
                    if w_idx is None:
                        continue
                    ds = dsets[sym]
                    prob_m0 = preds[sym][0].get(w_idx, 0.5)
                    agg_m0 = preds[sym][1].get(w_idx, 0.5)
                    quote = runner._quote_at_minute(ds, w_idx, 0)
                    if runner.config.settlement_track is EventSettlementTrack.SPOT_INDEX:
                        prob_up = prob_m0
                    else:
                        alpha_shift = _logit_scalar(prob_m0)
                        prob_up = _sigmoid_scalar(_logit_scalar(float(quote.mid_prob_up)) + alpha_shift)
                    plan = runner.policy.evaluate_entry(
                        symbol=sym,
                        minute_in_window=0,
                        quote=quote,
                        prob_up=prob_up,
                        agreement=agg_m0,
                        config=runner.config,
                        fee_model=runner.fee_model,
                    )
                    if plan is not None:
                        cands.append((plan.net_ev_per_share, sym, w_idx, plan))

                cands.sort(key=lambda x: x[0], reverse=True)
                # Reset per-horizon slot tracker for this timestamp without overwriting global open risk
                shared_account.window_active_risk_usdt = ZERO
                shared_account.window_active_symbols.pop(cur_ts, None)

                for _, sym, w_idx, plan in cands:
                    if current_open_risk >= max_open_risk:
                        reject_reasons["GLOBAL_OPEN_RISK_CAP"] = reject_reasons.get("GLOBAL_OPEN_RISK_CAP", 0) + 1
                        break
                    ds = dsets[sym]
                    if plan.is_maker_entry:
                        maker_attempts += 1
                        if not runner._check_maker_fill(ds, w_idx, 0, plan.outcome, plan.limit_price):
                            reject_reasons["MAKER_UNFILLED"] = reject_reasons.get("MAKER_UNFILLED", 0) + 1
                            continue
                        maker_fills += 1

                    h_state = horizon_ladder_states[h_i]
                    shared_account.ladder_step = h_state["ladder_step"]
                    shared_account.cooldown_remaining_windows = h_state["cooldown_remaining_windows"]
                    shared_account.consecutive_losses = h_state["consecutive_losses"]
                    approval = runner.risk_gate.evaluate(plan, shared_account)
                    if not approval.approved:
                        reject_reasons[approval.reject_reason] = reject_reasons.get(approval.reject_reason, 0) + 1
                        continue

                    entry_price = plan.limit_price
                    shares = approval.shares
                    entry_fee = runner.fee_model.order_fee(entry_price, shares, is_maker=plan.is_maker_entry)
                    stake_usdt = (entry_price * shares + entry_fee).quantize(CENT)
                    if current_open_risk + stake_usdt > max_open_risk:
                        reject_reasons["GLOBAL_OPEN_RISK_CAP"] = reject_reasons.get("GLOBAL_OPEN_RISK_CAP", 0) + 1
                        continue
                    current_open_risk += stake_usdt

                    # Pre-compute outcome payload (ONLY applied to account in _settle_due when cur_ts >= window_end_ts!)
                    y_val = float(
                        ds.y_up_twap[w_idx]
                        if runner.config.settlement_track is EventSettlementTrack.TWAP_60S
                        else ds.y_up_spot[w_idx]
                    )
                    if y_val == 0.5:
                        exit_price = Decimal("0.50")
                        close_reason = EventCloseReason.EXPIRY_TIE_HALF
                    else:
                        won = (plan.outcome is EventOutcome.UP and y_val == 1.0) or (
                            plan.outcome is EventOutcome.DOWN and y_val == 0.0
                        )
                        exit_price = ONE if won else ZERO
                        close_reason = EventCloseReason.EXPIRY_WIN if won else EventCloseReason.EXPIRY_LOSS

                    gross_pnl = ((exit_price - entry_price) * shares).quantize(CENT)
                    net_pnl = (gross_pnl - entry_fee).quantize(CENT)
                    roi = (net_pnl / stake_usdt) if stake_usdt > ZERO else ZERO
                    open_positions.append(
                        {
                            "h_i": h_i,
                            "symbol": sym,
                            "plan": plan,
                            "entry_price": entry_price,
                            "exit_price": exit_price,
                            "shares": shares,
                            "stake_usdt": stake_usdt,
                            "entry_fee": entry_fee,
                            "exit_fee": ZERO,
                            "gross_pnl": gross_pnl,
                            "net_pnl": net_pnl,
                            "roi": roi,
                            "ladder_step": approval.ladder_step,
                            "close_reason": close_reason,
                            "exit_ts": int(ds.window_end_ts[w_idx]),
                        }
                    )

        # Final settlement flush after last window expires
        _settle_due(eval_end_ts + 3_600_000)

        return self.runners[0]._build_report(
            start_ts=eval_start_ts,
            end_ts=eval_end_ts,
            trades=trades,
            ending_equity=shared_account.equity,
            total_fees=total_fees,
            maker_attempts=maker_attempts,
            maker_fills=maker_fills,
            reject_reasons=reject_reasons,
            mc_simulations=mc_simulations,
            mc_seed=mc_seed,
        )
