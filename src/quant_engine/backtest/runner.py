"""Event-driven 5m backtest runner producing per-scenario expectancy and MFE/MAE reports."""

import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal

from quant_engine.adapters.paper_executor import FeeSlippageModel, PaperExecutor
from quant_engine.config import RiskConfig
from quant_engine.domain.enums import RiskDecision
from quant_engine.domain.models import (
    AccountState,
    Bar,
    InstrumentSpec,
    OrderSpec,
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

    def run(self, bars_5m: list[Bar]) -> BacktestReport:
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

        def _dispatch_order(order: OrderSpec, ref_price: Decimal) -> None:
            if self._store is not None:
                self._store.save_order(order)
            fill = executor.submit_order(order, ref_price)
            if fill is not None:
                _process_fill(fill, ref_price)

        def _process_fill(fill, ref_price: Decimal) -> None:
            if self._store is not None:
                self._store.save_fill(fill)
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
                    self._store.save_trade(trade)

        for bar in bars_5m:
            bar_day = datetime.fromtimestamp(bar.ts_close / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            if bar_day != account.current_day_utc:
                account.current_day_utc = bar_day
                account.daily_realized_pnl = ZERO
                account.daily_halted = False
                account.consecutive_losses = 0

            if self._store is not None:
                self._store.save_bar(bar)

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
                if self._store is not None:
                    self._store.save_bar(h1_bar)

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
                    self._store.save_context_snapshot(ctx.build_snapshot(snapshot_id, bar.ts_close))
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
                        )
                    )

                if evaluation.decision is RiskDecision.APPROVED:
                    approved_signals += 1
                    _, entry_order = oms.submit_plan(plan, evaluation.approved_quantity, bar.ts_close)
                    _dispatch_order(entry_order, bar.close)
                else:
                    rejected_signals += 1
                    reject_counter[evaluation.reject_reason] += 1

        return BacktestReport(
            total_bars=len(bars_5m),
            total_signals=total_signals,
            approved_signals=approved_signals,
            rejected_signals=rejected_signals,
            ending_equity=account.equity,
            trades=closed_trades,
            by_scenario=self._aggregate_by_scenario(closed_trades),
            reject_reasons=dict(reject_counter),
        )

    def run_is_oos_split(
        self, bars_5m: list[Bar], in_sample_ratio: float = 0.7
    ) -> tuple[BacktestReport, BacktestReport]:
        split_idx = int(len(bars_5m) * in_sample_ratio)
        return self.run(bars_5m[:split_idx]), self.run(bars_5m[split_idx:])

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
