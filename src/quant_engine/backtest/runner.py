"""Event-driven 5m backtest runner producing per-scenario expectancy and MFE/MAE reports."""

import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from quant_engine.adapters.paper_executor import FeeSlippageModel, PaperExecutor
from quant_engine.config import RiskConfig
from quant_engine.domain.enums import EnvMode, RiskDecision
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
from quant_engine.strategy.htf_context import HTFContextEngine
from quant_engine.strategy.resampler import SingleSourceResampler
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


class BacktestRunner:
    """Replays 5m bars through Resampler -> HTFContext -> Scenarios -> RiskGate -> OMS -> PaperExecutor."""

    def __init__(
        self,
        instrument: InstrumentSpec,
        scenarios: list[ScenarioPlugin],
        risk_config: RiskConfig | None = None,
        fee_model: FeeSlippageModel | None = None,
        initial_equity: Decimal = Decimal("10000"),
        store: SQLiteStore | None = None,
    ) -> None:
        self._instrument = instrument
        self._scenarios = scenarios
        self._risk_cfg = risk_config or RiskConfig()
        self._fee_model = fee_model or FeeSlippageModel()
        self._initial_equity = initial_equity
        self._store = store

    def run(
        self,
        bars_5m: list[Bar],
        run_id: str | None = None,
        run_name: str | None = None,
    ) -> BacktestReport:
        # Generate a unique run_id per backtest round so prior rounds are never overwritten
        effective_run_id = run_id or f"bt_{self._instrument.symbol}_{uuid4().hex[:8]}"
        effective_name = run_name or f"回测 {self._instrument.symbol} ({len(bars_5m)} bars)"
        started_at = bars_5m[0].ts_open if bars_5m else 0
        finished_at = bars_5m[-1].ts_close if bars_5m else 0

        if self._store is not None:
            self._store.upsert_run(
                RunRecord(
                    run_id=effective_run_id,
                    env_mode=EnvMode.BACKTEST,
                    name=effective_name,
                    symbol=self._instrument.symbol,
                    started_at=started_at,
                    finished_at=finished_at,
                    params_json=json.dumps(
                        {
                            "initial_equity": str(self._initial_equity),
                            "scenarios": [s.name for s in self._scenarios],
                            "min_stop_loss_pct": str(self._risk_cfg.min_stop_loss_pct),
                            "min_rr_ratio": str(self._risk_cfg.min_rr_ratio),
                        },
                        ensure_ascii=False,
                    ),
                )
            )
            self._store.save_bars_bulk(bars_5m, run_id=effective_run_id)

        resampler = SingleSourceResampler(self._instrument.symbol)
        ctx = HTFContextEngine(self._instrument.symbol)
        instruments = {self._instrument.symbol: self._instrument}
        gate = PortfolioRiskGate(self._risk_cfg, instruments)
        oms = PositionManager(instruments)
        executor = PaperExecutor(self._fee_model)
        account = AccountState(equity=self._initial_equity)

        total_signals = 0
        approved_signals = 0
        rejected_signals = 0
        reject_counter: Counter[str] = Counter()
        closed_trades: list[TradeRecord] = []
        h1_bars_to_store: list[Bar] = []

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
                account.equity += trade.net_pnl
                account.daily_realized_pnl += trade.net_pnl
                if trade.net_pnl < ZERO:
                    account.consecutive_losses += 1
                else:
                    account.consecutive_losses = 0
                if self._store is not None:
                    self._store.save_trade(trade, run_id=effective_run_id)

        for bar in bars_5m:
            bar_day = datetime.fromtimestamp(bar.ts_close / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            if bar_day != account.current_day_utc:
                account.current_day_utc = bar_day
                account.daily_realized_pnl = ZERO
                account.daily_halted = False
                account.consecutive_losses = 0

            # 1. Simulate fills on resting orders first
            for fill in executor.on_bar(bar):
                _process_fill(fill, bar.close)

            # 2. Update active position state machines (TTL, MFE/MAE, trailing, premise)
            oms_orders, oms_cancels = oms.on_5m_bar(bar, list(ctx.m5_bars))
            for cid in oms_cancels:
                executor.cancel_order(cid)
            for no in oms_orders:
                _dispatch_order(no, bar.close)

            # 3. Resample 5m -> 1H (strictly closed 1H bars only)
            h1_bar = resampler.on_5m_bar(bar)
            if h1_bar is not None:
                ctx.on_1h_bar(h1_bar)
                h1_bars_to_store.append(h1_bar)

            # 4. Update 5m context & regime
            ctx.on_5m_bar(bar)
            snapshot_id = f"snap_{bar.symbol}_{bar.ts_close}"

            # 5. Evaluate scenario plugins
            for plugin in self._scenarios:
                plan: TradePlan | None = plugin.evaluate(bar, ctx, self._instrument, snapshot_id)
                if plan is None:
                    continue

                total_signals += 1
                evaluation = gate.evaluate(
                    plan=plan,
                    account=account,
                    active_positions=oms.active_positions(),
                    zone_registry=ctx.registry,
                    current_price=bar.close,
                    now_ts_ms=bar.ts_close,
                )

                if self._store is not None:
                    self._store.save_context_snapshot(
                        ctx.build_snapshot(snapshot_id, bar.ts_close),
                        run_id=effective_run_id,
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
                        ),
                        run_id=effective_run_id,
                    )

                if evaluation.decision is RiskDecision.APPROVED:
                    approved_signals += 1
                    _, entry_order = oms.submit_plan(plan, evaluation.approved_quantity, bar.ts_close)
                    _dispatch_order(entry_order, bar.close)
                else:
                    rejected_signals += 1
                    reject_counter[evaluation.reject_reason] += 1

        by_scenario = self._aggregate_by_scenario(closed_trades)
        if self._store is not None:
            self._store.save_bars_bulk(h1_bars_to_store, run_id=effective_run_id)
            ret_pct = ((account.equity - self._initial_equity) / self._initial_equity) * Decimal("100")
            self._store.upsert_run(
                RunRecord(
                    run_id=effective_run_id,
                    env_mode=EnvMode.BACKTEST,
                    name=effective_name,
                    symbol=self._instrument.symbol,
                    started_at=started_at,
                    finished_at=finished_at,
                    params_json=json.dumps(
                        {
                            "initial_equity": str(self._initial_equity),
                            "scenarios": [s.name for s in self._scenarios],
                            "min_stop_loss_pct": str(self._risk_cfg.min_stop_loss_pct),
                            "min_rr_ratio": str(self._risk_cfg.min_rr_ratio),
                        },
                        ensure_ascii=False,
                    ),
                    summary_json=json.dumps(
                        {
                            "total_bars": len(bars_5m),
                            "total_signals": total_signals,
                            "approved_signals": approved_signals,
                            "rejected_signals": rejected_signals,
                            "trades": len(closed_trades),
                            "ending_equity": f"{account.equity:.2f}",
                            "return_pct": f"{ret_pct:+.2f}",
                        },
                        ensure_ascii=False,
                    ),
                )
            )

        return BacktestReport(
            run_id=effective_run_id,
            total_bars=len(bars_5m),
            total_signals=total_signals,
            approved_signals=approved_signals,
            rejected_signals=rejected_signals,
            ending_equity=account.equity,
            trades=closed_trades,
            by_scenario=by_scenario,
            reject_reasons=dict(reject_counter),
        )

    def run_is_oos_split(
        self,
        bars_5m: list[Bar],
        in_sample_ratio: float = 0.7,
        run_tag: str | None = None,
    ) -> tuple[BacktestReport, BacktestReport]:
        split_idx = int(len(bars_5m) * in_sample_ratio)
        tag = run_tag or uuid4().hex[:6]
        is_report = self.run(
            bars_5m[:split_idx],
            run_id=f"bt_{self._instrument.symbol}_is_{tag}",
            run_name=f"回测 {self._instrument.symbol} [IS 70%] #{tag}",
        )
        oos_report = self.run(
            bars_5m[split_idx:],
            run_id=f"bt_{self._instrument.symbol}_oos_{tag}",
            run_name=f"回测 {self._instrument.symbol} [OOS 30%] #{tag}",
        )
        return is_report, oos_report

    @staticmethod
    def _aggregate_by_scenario(trades: list[TradeRecord]) -> dict[str, ScenarioStats]:
        grouped: dict[str, list[TradeRecord]] = {}
        for t in trades:
            grouped.setdefault(t.open_scenario, []).append(t)

        stats: dict[str, ScenarioStats] = {}
        for scenario, items in grouped.items():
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

            stats[scenario] = ScenarioStats(
                scenario=scenario,
                trades=len(items),
                win_rate=wins / count,
                expectancy_r=sum_r / count,
                net_pnl=net_pnl,
                max_drawdown_r=max_dd_r,
                avg_mfe_r=sum_mfe / count,
                avg_mae_r=sum_mae / count,
            )
        return stats
