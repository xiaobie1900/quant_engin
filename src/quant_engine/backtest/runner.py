"""Event-driven multi-strategy, multi-timeframe backtest runner with close_reason attribution."""

import json
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

from quant_engine.adapters.paper_executor import FeeSlippageModel, PaperExecutor
from quant_engine.config import RiskConfig
from quant_engine.domain.enums import EnvMode, RiskDecision, Timeframe
from quant_engine.domain.models import (
    AccountState,
    Bar,
    InstrumentSpec,
    OrderSpec,
    RunRecord,
    SignalRecord,
    TradePlan,
    TradeRecord,
)
from quant_engine.oms.position_sm import PositionManager
from quant_engine.risk.portfolio_gate import PortfolioRiskGate
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.multi_resampler import MultiTimeframeResampler
from quant_engine.strategy.registry import (
    PaV1MvpEngine,
    StrategyEngineProtocol,
    default_strategy_registry,
)
from quant_engine.strategy.scenarios.base import ScenarioPlugin

ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class ScenarioStats:
    scenario: str
    trades: int
    win_rate: Decimal
    expectancy_r: Decimal
    net_pnl: Decimal
    max_drawdown_r: Decimal
    avg_mfe_r: Decimal
    avg_mae_r: Decimal


@dataclass(frozen=True, slots=True)
class BacktestReport:
    run_id: str
    total_bars: int
    total_signals: int
    approved_signals: int
    rejected_signals: int
    ending_equity: Decimal
    trades: list[TradeRecord]
    by_scenario: dict[str, ScenarioStats]
    reject_reasons: dict[str, int]
    strategy_id: str = "pa_v1_mvp"
    timeframe_pair: str = "5m+1h"
    by_close_reason: dict[str, ScenarioStats] = field(default_factory=dict)
    same_bar_ambiguity_count: int = 0
    total_funding_cost: Decimal = ZERO

    @property
    def timeframe_label(self) -> str:
        return self.timeframe_pair

    @property
    def total_trades(self) -> int:
        return len(self.trades)

    @property
    def win_rate(self) -> Decimal:
        if not self.trades:
            return ZERO
        wins = Decimal(sum(1 for t in self.trades if t.net_pnl > ZERO))
        return wins / Decimal(len(self.trades))

    @property
    def expectancy_r(self) -> Decimal:
        if not self.trades:
            return ZERO
        return sum((t.realized_r for t in self.trades), ZERO) / Decimal(len(self.trades))

    @property
    def max_drawdown_r(self) -> Decimal:
        cum = ZERO
        peak = ZERO
        max_dd = ZERO
        for t in self.trades:
            cum += t.realized_r
            peak = max(peak, cum)
            max_dd = max(max_dd, peak - cum)
        return max_dd

    @property
    def mfe_capture_ratio(self) -> Decimal:
        """Average realized_r / mfe_r across trades with positive MFE (> 0.2R)."""
        valid = [t for t in self.trades if t.mfe_r > Decimal("0.2")]
        if not valid:
            return ZERO
        return sum((t.realized_r / t.mfe_r for t in valid), ZERO) / Decimal(len(valid))

    @property
    def profit_factor(self) -> Decimal:
        """Gross winning PnL divided by absolute gross losing PnL."""
        gross_win = sum((t.net_pnl for t in self.trades if t.net_pnl > ZERO), ZERO)
        gross_loss = abs(sum((t.net_pnl for t in self.trades if t.net_pnl < ZERO), ZERO))
        if gross_loss <= ZERO:
            return Decimal("9.99") if gross_win > ZERO else ZERO
        return gross_win / gross_loss

    @property
    def payoff_ratio(self) -> Decimal:
        """Average winning trade R divided by average losing trade |R| (盈亏比)."""
        wins = [t.realized_r for t in self.trades if t.net_pnl > ZERO]
        losses = [abs(t.realized_r) for t in self.trades if t.net_pnl < ZERO]
        if not wins or not losses:
            return ZERO
        avg_w = sum(wins, ZERO) / Decimal(len(wins))
        avg_l = sum(losses, ZERO) / Decimal(len(losses))
        return (avg_w / avg_l) if avg_l > ZERO else ZERO


class BacktestRunner:
    """Replays base bars through MultiTimeframeResampler -> StrategyEngine(s) -> RiskGate -> OMS -> PaperExecutor."""

    def __init__(
        self,
        instrument: InstrumentSpec,
        scenarios: list[ScenarioPlugin] | None = None,
        risk_config: RiskConfig | None = None,
        fee_model: FeeSlippageModel | None = None,
        initial_equity: Decimal = Decimal("10000"),
        store: SQLiteStore | None = None,
        strategy_id: str = "pa_v1_mvp",
        exec_tf: Timeframe = Timeframe.M5,
        ctx_tf: Timeframe | None = Timeframe.H1,
        strategy_params: dict[str, Any] | None = None,
        fast_eval: bool = False,
        check_same_bar_sl: bool = False,
        conservative_same_bar: bool = False,
        risk_level: str | None = None,
        strategy_level: str | None = None,
        exec_tfs: list[Timeframe] | None = None,
        tf_strategy_params: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._instrument = instrument
        self._scenarios = scenarios
        self._risk_cfg = risk_config or RiskConfig()
        self._fee_model = fee_model or FeeSlippageModel.from_instrument(instrument)
        self._initial_equity = initial_equity
        self._store = None if fast_eval else store
        self._strategy_id = strategy_id
        if exec_tfs:
            deduped = list(dict.fromkeys(exec_tfs))
            self._exec_tfs = sorted(deduped, key=lambda tf: tf.interval_ms)
            self._exec_tf = self._exec_tfs[0]
        else:
            self._exec_tf = exec_tf
            self._exec_tfs = [exec_tf]
        self._ctx_tf = ctx_tf
        self._strategy_params = dict(strategy_params or {})
        self._tf_strategy_params: dict[str, dict[str, Any]] = {
            k: dict(v) for k, v in (tf_strategy_params or {}).items()
        }
        self._fast_eval = fast_eval
        self._check_same_bar_sl = check_same_bar_sl
        self._conservative_same_bar = conservative_same_bar
        self._risk_level = risk_level
        self._strategy_level = strategy_level

    def _build_engine(
        self,
        exec_tf: Timeframe | None = None,
        params: dict[str, Any] | None = None,
    ) -> StrategyEngineProtocol:
        tf = exec_tf or self._exec_tf
        eff_params = params if params is not None else self._strategy_params
        if self._strategy_id == "pa_v1_mvp" and self._scenarios is not None:
            return PaV1MvpEngine(
                symbol=self._instrument.symbol,
                exec_tf=tf,
                ctx_tf=self._ctx_tf or Timeframe.H1,
                scenarios=self._scenarios,
                params=eff_params,
            )
        return default_strategy_registry.create(
            self._strategy_id,
            symbol=self._instrument.symbol,
            exec_tf=tf,
            ctx_tf=self._ctx_tf,
            params=eff_params,
        )

    def _build_engines(self) -> list[StrategyEngineProtocol]:
        engines: list[StrategyEngineProtocol] = []
        for tf in self._exec_tfs:
            p = dict(self._strategy_params)
            if tf.value in self._tf_strategy_params:
                p.update(self._tf_strategy_params[tf.value])
            engines.append(self._build_engine(exec_tf=tf, params=p))
        return engines

    def run(
        self,
        bars_5m: list[Bar],
        run_id: str | None = None,
        run_name: str | None = None,
        created_at: int | None = None,
        batch_tag: str | None = None,
        split_role: str | None = None,
    ) -> BacktestReport:
        engines = self._build_engines()
        primary_engine = engines[0]
        is_multi_tf = len(engines) > 1
        tf_label = (
            ",".join(eng.timeframe_label for eng in engines)
            if is_multi_tf
            else primary_engine.timeframe_label
        )
        effective_run_id = run_id or f"bt_{self._strategy_id}_{self._instrument.symbol}_{uuid4().hex[:8]}"
        effective_name = (
            run_name or f"回测 {self._strategy_id} {self._instrument.symbol} [{tf_label}] ({len(bars_5m)} bars)"
        )
        started_at = bars_5m[0].ts_open if bars_5m else 0
        finished_at = bars_5m[-1].ts_close if bars_5m else 0
        executed_at = created_at if created_at is not None else int(time.time() * 1000)
        base_tf = bars_5m[0].timeframe if bars_5m else Timeframe.M5

        required_tfs: list[Timeframe] = []
        for eng in engines:
            for rtf in eng.required_timeframes():
                if rtf not in required_tfs:
                    required_tfs.append(rtf)
        resampler = MultiTimeframeResampler(
            symbol=self._instrument.symbol,
            base_tf=base_tf,
            target_tfs=tuple(required_tfs),
        )
        instruments = {self._instrument.symbol: self._instrument}
        gate = PortfolioRiskGate(self._risk_cfg, instruments)
        oms = PositionManager(instruments, advisor=(None if is_multi_tf else primary_engine.position_advisor))
        executor = PaperExecutor(self._fee_model)
        account = AccountState(equity=self._initial_equity)

        params_meta: dict[str, Any] = {
            "strategy_id": primary_engine.strategy_id,
            "strategy_version": primary_engine.strategy_version,
            "timeframe_pair": tf_label,
            "timeframe_label": tf_label,
            "exec_tfs": [tf.value for tf in self._exec_tfs],
            "initial_equity": str(self._initial_equity),
            "risk_level": self._risk_level,
            "strategy_level": self._strategy_level,
            "sizing_mode": self._risk_cfg.sizing_mode,
            "risk_per_trade_pct": str(self._risk_cfg.risk_per_trade_pct),
            "max_portfolio_risk_pct": str(self._risk_cfg.max_portfolio_risk_pct),
            "max_correlated_risk_pct": str(self._risk_cfg.max_correlated_risk_pct),
            "min_stop_loss_pct": str(self._risk_cfg.min_stop_loss_pct),
            "min_rr_ratio": str(self._risk_cfg.min_rr_ratio),
            "daily_loss_limit_pct": str(self._risk_cfg.daily_loss_limit_pct),
            "max_consecutive_losses": self._risk_cfg.max_consecutive_losses,
            "max_fee_to_risk_ratio": str(self._risk_cfg.max_fee_to_risk_ratio),
            "max_leverage": str(self._risk_cfg.max_leverage),
            "strategy_params": self._strategy_params,
        }
        if self._scenarios is not None:
            params_meta["scenarios"] = [s.name for s in self._scenarios]
        if batch_tag:
            params_meta["batch_tag"] = batch_tag
        if split_role:
            params_meta["split_role"] = split_role

        if self._store is not None:
            self._store.upsert_run(
                RunRecord(
                    run_id=effective_run_id,
                    env_mode=EnvMode.BACKTEST,
                    name=effective_name,
                    symbol=self._instrument.symbol,
                    started_at=started_at,
                    finished_at=finished_at,
                    params_json=json.dumps(params_meta, ensure_ascii=False, default=str),
                    created_at=executed_at,
                )
            )
            self._store.save_bars_bulk(bars_5m, run_id=effective_run_id)

        total_signals = 0
        approved_signals = 0
        rejected_signals = 0
        reject_counter: Counter[str] = Counter()
        closed_trades: list[TradeRecord] = []
        extra_bars_to_store: list[Bar] = []
        snapshots_to_store: list[Any] = []
        same_bar_ambiguity_count = 0
        total_funding_cost = ZERO
        eight_hours_ms = 8 * 60 * 60 * 1000
        last_funding_slot = -1

        def _dispatch_order(order: OrderSpec, ref_price: Decimal) -> None:
            if self._store is not None:
                self._store.save_order(order, run_id=effective_run_id)
            fill = executor.submit_order(order, ref_price)
            if fill is not None:
                _process_fill(fill, ref_price)

        def _process_fill(fill, ref_price: Decimal) -> None:
            if self._store is not None:
                self._store.save_fill(fill, run_id=effective_run_id)
            new_orders, cancel_ids, trade = oms.on_fill(fill)
            for cid in cancel_ids:
                executor.cancel_order(cid)
            for no in new_orders:
                _dispatch_order(no, ref_price)
            if trade is not None:
                closed_trades.append(trade)
                account.record_trade_result(trade.net_pnl, trade.realized_r)
                if self._store is not None:
                    self._store.save_trade(trade, run_id=effective_run_id)

        for bar in bars_5m:
            bar_day = datetime.fromtimestamp(bar.ts_close / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            if bar_day != account.current_day_utc:
                account.current_day_utc = bar_day
                account.daily_realized_pnl = ZERO
                account.daily_halted = False
                account.consecutive_losses = 0

            # 1. Simulate fills on resting orders at base-bar resolution (conservative SL-first)
            bar_fills = executor.on_bar(bar)
            for fill in bar_fills:
                _process_fill(fill, bar.close)

            # 1b. Optional conservative same-bar entry+SL ambiguity check (adverse SL-first)
            if (self._check_same_bar_sl or self._conservative_same_bar) and bar_fills:
                # conservative_same_bar forbids optimistic LIMIT TP fills on the entry fill bar,
                # while still evaluating newly placed protective STOP_MARKET SL orders.
                follow_fills = executor.on_bar(bar, allow_limit=not self._conservative_same_bar)
                if follow_fills:
                    same_bar_ambiguity_count += len(follow_fills)
                    for ff in follow_fills:
                        _process_fill(ff, bar.close)

            # 1c. Optional 8-hour perpetual funding cost on open positions when funding_rate_8h > 0
            if self._fee_model.funding_rate_8h > ZERO:
                funding_slot = bar.ts_close // eight_hours_ms
                if last_funding_slot >= 0 and funding_slot > last_funding_slot:
                    for pos in oms.active_positions().values():
                        if pos.filled_qty > ZERO:
                            f_cost = pos.filled_qty * bar.close * self._fee_model.funding_rate_8h
                            pos.total_fee += f_cost
                            total_funding_cost += f_cost
                last_funding_slot = funding_slot

            # 2. Resample base bar into closed required timeframes (strictly anti-lookahead)
            closed_tfs = resampler.on_bar(bar)
            if self._store is not None:
                for c_tf, c_bar in closed_tfs.items():
                    if c_tf is not base_tf:
                        extra_bars_to_store.append(c_bar)

            # 3~5. Process each configured execution-TF engine cleanly with strict OMS timeframe isolation
            for engine in engines:
                ctx_bar = closed_tfs.get(engine.ctx_tf) if engine.ctx_tf is not None else None
                exec_bar = closed_tfs.get(engine.exec_tf)

                # 3. Update active OMS positions on closed ExecTF bars
                if exec_bar is not None:
                    oms_orders, oms_cancels = oms.on_bar(
                        exec_bar,
                        engine.exec_bars,
                        advisor=engine.position_advisor,
                        timeframe_filter=(engine.timeframe_label if is_multi_tf else None),
                    )
                    for cid in oms_cancels:
                        executor.cancel_order(cid)
                    for no in oms_orders:
                        _dispatch_order(no, exec_bar.close)

                # 4. Update ContextTF state only if strategy declares a context timeframe
                if ctx_bar is not None and engine.ctx_tf is not None:
                    engine.on_context_bar(ctx_bar)

                if exec_bar is None:
                    continue

                # 5. Evaluate strategy engine on closed ExecTF bar
                snapshot_id = (
                    f"snap_{exec_bar.symbol}_{engine.timeframe_label}_{exec_bar.ts_close}"
                    if is_multi_tf
                    else f"snap_{exec_bar.symbol}_{exec_bar.ts_close}"
                )
                plans: list[TradePlan] = engine.on_exec_bar(exec_bar, self._instrument, snapshot_id)

                # Persist per-exec-bar cycle/Always-In snapshots for primary engine (dashboard ribbon)
                if self._store is not None and engine.ctx_tf is None and engine is primary_engine:
                    snapshots_to_store.append(engine.build_snapshot(snapshot_id, exec_bar.ts_close))

                for plan in plans:
                    total_signals += 1
                    evaluation = gate.evaluate(
                        plan=plan,
                        account=account,
                        active_positions=oms.active_positions(),
                        zone_registry=engine.zone_registry,
                        current_price=exec_bar.close,
                        now_ts_ms=exec_bar.ts_close,
                        opposing_level_provider=engine.opposing_level_provider,
                    )

                    if self._store is not None:
                        self._store.save_context_snapshot(
                            engine.build_snapshot(snapshot_id, exec_bar.ts_close),
                            run_id=effective_run_id,
                        )
                        sig_rat_json = (
                            json.dumps(plan.rationale.to_dict(), ensure_ascii=False)
                            if plan.rationale is not None
                            else "{}"
                        )
                        self._store.save_signal(
                            SignalRecord(
                                signal_id=plan.signal_id,
                                ts_event=plan.ts_event,
                                symbol=plan.symbol,
                                source=plan.source,
                                scenario_tag=plan.scenario_tag,
                                plan_json=json.dumps(asdict(plan), default=str),
                                risk_decision=evaluation.decision,
                                reject_reason=evaluation.reject_reason,
                                strategy_id=plan.strategy_id,
                                strategy_version=plan.strategy_version,
                                timeframe_pair=plan.timeframe_pair,
                                signal_rationale_json=sig_rat_json,
                            ),
                            run_id=effective_run_id,
                        )

                    if evaluation.decision is RiskDecision.APPROVED:
                        approved_signals += 1
                        _, entry_order = oms.submit_plan(plan, evaluation.approved_quantity, exec_bar.ts_close)
                        _dispatch_order(entry_order, exec_bar.close)
                    else:
                        rejected_signals += 1
                        reject_counter[evaluation.reject_reason] += 1

        by_scenario = self._aggregate_by_key(closed_trades, lambda t: t.open_scenario)
        by_close_reason = self._aggregate_by_key(closed_trades, lambda t: t.close_reason.value)

        report = BacktestReport(
            run_id=effective_run_id,
            total_bars=len(bars_5m),
            total_signals=total_signals,
            approved_signals=approved_signals,
            rejected_signals=rejected_signals,
            ending_equity=account.equity,
            trades=closed_trades,
            by_scenario=by_scenario,
            reject_reasons=dict(reject_counter),
            strategy_id=primary_engine.strategy_id,
            timeframe_pair=tf_label,
            by_close_reason=by_close_reason,
            same_bar_ambiguity_count=same_bar_ambiguity_count,
            total_funding_cost=total_funding_cost,
        )

        if self._store is not None:
            if extra_bars_to_store:
                self._store.save_bars_bulk(extra_bars_to_store, run_id=effective_run_id)
            if snapshots_to_store:
                self._store.save_context_snapshots_bulk(snapshots_to_store, run_id=effective_run_id)
            ret_pct = ((account.equity - self._initial_equity) / self._initial_equity) * Decimal("100")
            self._store.upsert_run(
                RunRecord(
                    run_id=effective_run_id,
                    env_mode=EnvMode.BACKTEST,
                    name=effective_name,
                    symbol=self._instrument.symbol,
                    started_at=started_at,
                    finished_at=finished_at,
                    params_json=json.dumps(params_meta, ensure_ascii=False, default=str),
                    created_at=executed_at,
                    summary_json=json.dumps(
                        {
                            "strategy_id": primary_engine.strategy_id,
                            "timeframe_pair": tf_label,
                            "timeframe_label": tf_label,
                            "total_bars": len(bars_5m),
                            "total_signals": total_signals,
                            "approved_signals": approved_signals,
                            "rejected_signals": rejected_signals,
                            "trades": len(closed_trades),
                            "win_rate": f"{report.win_rate * 100:.1f}",
                            "expectancy_r": f"{report.expectancy_r:+.3f}",
                            "profit_factor": f"{report.profit_factor:.2f}",
                            "payoff_ratio": f"{report.payoff_ratio:.2f}",
                            "max_drawdown_r": f"{report.max_drawdown_r:.2f}",
                            "mfe_capture": f"{report.mfe_capture_ratio:.2f}",
                            "ending_equity": f"{account.equity:.2f}",
                            "return_pct": f"{ret_pct:+.2f}",
                            "same_bar_ambiguity_count": same_bar_ambiguity_count,
                            "total_funding_cost": f"{total_funding_cost:.4f}",
                        },
                        ensure_ascii=False,
                    ),
                )
            )

        return report

    def run_is_oos_split(
        self,
        bars_5m: list[Bar],
        in_sample_ratio: float = 0.7,
        run_tag: str | None = None,
    ) -> tuple[BacktestReport, BacktestReport]:
        split_idx = int(len(bars_5m) * in_sample_ratio)
        tag = run_tag or uuid4().hex[:6]
        batch_ts = int(time.time() * 1000)
        probe_engines = self._build_engines()
        tf_label = (
            ",".join(e.timeframe_label for e in probe_engines)
            if len(probe_engines) > 1
            else probe_engines[0].timeframe_label
        )
        is_report = self.run(
            bars_5m[:split_idx],
            run_id=f"bt_{self._strategy_id}_{self._instrument.symbol}_is_{tag}",
            run_name=f"回测 {self._strategy_id} {self._instrument.symbol} [{tf_label} IS 70%] #{tag}",
            created_at=batch_ts,
            batch_tag=tag,
            split_role="IS",
        )
        oos_report = self.run(
            bars_5m[split_idx:],
            run_id=f"bt_{self._strategy_id}_{self._instrument.symbol}_oos_{tag}",
            run_name=f"回测 {self._strategy_id} {self._instrument.symbol} [{tf_label} OOS 30%] #{tag}",
            created_at=batch_ts,
            batch_tag=tag,
            split_role="OOS",
        )
        return is_report, oos_report

    @staticmethod
    def _aggregate_by_key(
        trades: list[TradeRecord], key_fn
    ) -> dict[str, ScenarioStats]:
        grouped: dict[str, list[TradeRecord]] = {}
        for t in trades:
            grouped.setdefault(key_fn(t), []).append(t)

        stats: dict[str, ScenarioStats] = {}
        for key, items in grouped.items():
            count = Decimal(len(items))
            wins = Decimal(sum(1 for t in items if t.net_pnl > ZERO))
            net_pnl = sum((t.net_pnl for t in items), ZERO)
            sum_r = sum((t.realized_r for t in items), ZERO)
            sum_mfe = sum((t.mfe_r for t in items), ZERO)
            sum_mae = sum((t.mae_r for t in items), ZERO)

            cum_r = ZERO
            peak_r = ZERO
            max_dd_r = ZERO
            for t in items:
                cum_r += t.realized_r
                peak_r = max(peak_r, cum_r)
                max_dd_r = max(max_dd_r, peak_r - cum_r)

            stats[key] = ScenarioStats(
                scenario=key,
                trades=len(items),
                win_rate=wins / count,
                expectancy_r=sum_r / count,
                net_pnl=net_pnl,
                max_drawdown_r=max_dd_r,
                avg_mfe_r=sum_mfe / count,
                avg_mae_r=sum_mae / count,
            )
        return stats
