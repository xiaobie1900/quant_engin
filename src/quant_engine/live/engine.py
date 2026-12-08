"""LiveTradingEngine connecting BinanceMainnetWSFeed, ReconciliationEngine, and ExecutionAdapter."""

import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
import json
import time

from quant_engine.adapters.binance_history import BinanceHistoryFetcher
from quant_engine.adapters.binance_ws import BinanceMainnetWSFeed
from quant_engine.adapters.execution_base import ExecutionAdapter
from quant_engine.adapters.notifier import ConsoleNotifier, Notifier
from quant_engine.config import AppConfig
from quant_engine.domain.enums import EnvMode, RiskDecision, Timeframe
from quant_engine.domain.models import AccountState, Bar, RunRecord, SignalRecord
from quant_engine.oms.position_sm import PositionManager
from quant_engine.oms.reconciliation import ReconciliationEngine
from quant_engine.risk.portfolio_gate import PortfolioRiskGate
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.htf_context import HTFContextEngine
from quant_engine.strategy.resampler import SingleSourceResampler
from quant_engine.strategy.scenarios.base import ScenarioPlugin

ZERO = Decimal("0")


class LiveTradingEngine:
    """Orchestrates real-time 5m bar processing with startup/reconnect reconciliation."""

    def __init__(
        self,
        config: AppConfig,
        executor: ExecutionAdapter,
        scenarios: list[ScenarioPlugin],
        store: SQLiteStore | None = None,
        notifier: Notifier | None = None,
        dry_run: bool = False,
        run_id: str | None = None,
        run_name: str | None = None,
    ) -> None:
        self._cfg = config
        self._instruments = config.instrument_map()
        self._executor = executor
        self._scenarios = scenarios
        self._store = store
        self._notifier = notifier or ConsoleNotifier()
        self._dry_run = dry_run

        self._env_mode = EnvMode.DEMO if config.binance.use_demo else EnvMode.MAINNET
        ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        self.run_id = run_id or f"{self._env_mode.value.lower()}_{ts_tag}"
        mode_label = "模拟盘(DRY-RUN)" if dry_run else ("模拟盘" if self._env_mode is EnvMode.DEMO else "实盘")
        self._run_name = run_name or f"{mode_label} {ts_tag}"

        self._resamplers = {sym: SingleSourceResampler(sym) for sym in self._instruments}
        self._contexts = {sym: HTFContextEngine(sym) for sym in self._instruments}
        self._gate = PortfolioRiskGate(config.risk, self._instruments)
        self._oms = PositionManager(self._instruments)
        self._reconciler = ReconciliationEngine(
            executor=executor,
            oms=self._oms,
            instruments=self._instruments,
            config=config.reconciliation,
            store=store,
            notifier=self._notifier,
            run_id=self.run_id,
        )
        self._account = AccountState(equity=Decimal("10000"))
        self._last_bar_open: dict[str, int] = {}

        if self._store is not None:
            self._store.upsert_run(
                RunRecord(
                    run_id=self.run_id,
                    env_mode=self._env_mode,
                    name=self._run_name,
                    symbol=",".join(self._instruments.keys()),
                    started_at=int(time.time() * 1000),
                )
            )

    def warmup(self, symbol: str, historical_5m_bars: list[Bar]) -> None:
        """Warm up 1H/5m indicators and KeyZones without placing orders."""
        resampler = self._resamplers[symbol]
        ctx = self._contexts[symbol]
        for bar in historical_5m_bars:
            h1 = resampler.on_5m_bar(bar)
            if h1 is not None:
                ctx.on_1h_bar(h1)
            ctx.on_5m_bar(bar)
            self._last_bar_open[symbol] = max(self._last_bar_open.get(symbol, 0), bar.ts_open)
        if self._store is not None and historical_5m_bars:
            # Persist recent warmup bars so the live review chart displays context immediately
            self._store.save_bars_bulk(historical_5m_bars[-120:], run_id=self.run_id)

    async def on_reconnect(self, reason: str) -> None:
        """Run startup/reconnect reconciliation and refresh account equity."""
        if self._dry_run:
            self._notifier.send("LiveEngine Dry-Run", f"WS connected ({reason}), skipping exchange reconcile.")
            return
        now_ms = int(time.time() * 1000)
        report = self._reconciler.reconcile(reason=reason, now_ts_ms=now_ms)
        try:
            self._account.equity = self._executor.get_account_equity()
        except Exception:
            pass
        self._notifier.send(
            f"对账完成 ({reason})",
            f"ghost={len(report.adopted_ghost_positions)} offline_closed={len(report.settled_offline_closes)} "
            f"restored_sl={len(report.restored_sl_orders)} canceled_stale={len(report.canceled_stale_orders)}",
        )

    async def on_5m_bar(self, bar: Bar, source: str = "WS") -> None:
        """Process one closed 5m bar from WS feed or REST fallback (deduplicated)."""
        if bar.symbol not in self._instruments:
            return
        if bar.ts_open <= self._last_bar_open.get(bar.symbol, 0):
            return
        self._last_bar_open[bar.symbol] = bar.ts_open

        bar_day = datetime.fromtimestamp(bar.ts_close / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        if bar_day != self._account.current_day_utc:
            self._account.current_day_utc = bar_day
            self._account.daily_realized_pnl = ZERO
            self._account.daily_halted = False
            self._account.consecutive_losses = 0

        if self._store is not None:
            self._store.save_bar(bar, run_id=self.run_id)

        resampler = self._resamplers[bar.symbol]
        ctx = self._contexts[bar.symbol]

        h1_bar = resampler.on_5m_bar(bar)
        if h1_bar is not None:
            ctx.on_1h_bar(h1_bar)
            if self._store is not None:
                self._store.save_bar(h1_bar, run_id=self.run_id)

        ctx.on_5m_bar(bar)
        bar_time_utc = datetime.fromtimestamp(bar.ts_close / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        print(
            f"[BAR][{source}] {bar_time_utc} {bar.symbol} close={bar.close} "
            f"regime={ctx.regime.value} active_pos={len(self._oms.active_positions())}",
            flush=True,
        )

        # Pause new entries while reconciliation lock is held
        if self._reconciler.is_reconciling:
            return

        # Update active position state machines (TTL, trailing SL, premise, time stop)
        oms_orders, oms_cancels = self._oms.on_5m_bar(bar, list(ctx.m5_bars))
        if not self._dry_run:
            for cid in oms_cancels:
                self._executor.cancel_order(bar.symbol, cid)
            for ord_spec in oms_orders:
                if self._store is not None:
                    self._store.save_order(ord_spec, run_id=self.run_id)
                self._executor.place_order(ord_spec)

        # Evaluate scenario plugins
        snapshot_id = f"live_{bar.symbol}_{bar.ts_close}"
        instrument = self._instruments[bar.symbol]
        for plugin in self._scenarios:
            plan = plugin.evaluate(bar, ctx, instrument, snapshot_id)
            if plan is None:
                continue

            evaluation = self._gate.evaluate(
                plan=plan,
                account=self._account,
                active_positions=self._oms.active_positions(),
                zone_registry=ctx.registry,
                current_price=bar.close,
                now_ts_ms=bar.ts_close,
            )

            if self._store is not None:
                self._store.save_context_snapshot(
                    ctx.build_snapshot(snapshot_id, bar.ts_close), run_id=self.run_id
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
                    run_id=self.run_id,
                )

            if evaluation.decision is RiskDecision.APPROVED:
                _, entry_order = self._oms.submit_plan(plan, evaluation.approved_quantity, bar.ts_close)
                if self._store is not None:
                    self._store.save_order(entry_order, run_id=self.run_id)
                if not self._dry_run:
                    self._executor.place_order(entry_order)
                self._notifier.send(
                    f"新信号执行 ({'DRY-RUN' if self._dry_run else 'DEMO'})",
                    f"{plan.symbol} {plan.side.value} {plan.scenario_tag} qty={evaluation.approved_quantity} entry={plan.entry_spec.entry_price} sl={plan.initial_stop_loss}",
                )
            else:
                print(
                    f"[REJECT] {bar_time_utc} {plan.symbol} {plan.scenario_tag} "
                    f"reason={evaluation.reject_reason}",
                    flush=True,
                )

    async def _poll_latest_closed_bars(self, fetcher: BinanceHistoryFetcher) -> None:
        m5_ms = Timeframe.M5.interval_ms
        poll_end = int(time.time() * 1000)
        poll_start = poll_end - 2 * m5_ms
        for sym in self._instruments:
            bars = await asyncio.to_thread(
                fetcher.fetch_klines, sym, poll_start, poll_end, Timeframe.M5
            )
            for bar in bars:
                if bar.ts_close <= poll_end:
                    await self.on_5m_bar(bar, source="REST")

    async def _rest_kline_fallback_loop(self) -> None:
        """Poll Binance REST 5m klines shortly after each 5m close in case WS stalls."""
        fetcher = BinanceHistoryFetcher(self._cfg.proxy, self._cfg.binance)
        m5_ms = Timeframe.M5.interval_ms
        try:
            await self._poll_latest_closed_bars(fetcher)
        except Exception as exc:
            print(f"[REST-POLL] 启动初始拉取异常 ({type(exc).__name__}: {exc})", flush=True)

        while True:
            try:
                now_ms = int(time.time() * 1000)
                next_close_ms = ((now_ms // m5_ms) + 1) * m5_ms
                sleep_s = max(1.0, (next_close_ms - now_ms) / 1000.0 + 3.0)
                next_str = datetime.fromtimestamp(
                    (next_close_ms + 3000) / 1000, tz=timezone.utc
                ).strftime("%H:%M:%S UTC")
                print(f"[REST-POLL] 等待下一根 5m K 线收盘 ({next_str})...", flush=True)
                await asyncio.sleep(sleep_s)
                await self._poll_latest_closed_bars(fetcher)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[REST-POLL] 兜底拉取异常 ({type(exc).__name__}: {exc})", flush=True)
                await asyncio.sleep(5.0)

    async def run_forever(self) -> None:
        mode = "DRY-RUN" if self._dry_run else ("DEMO" if self._cfg.binance.use_demo else "MAINNET")
        symbols_str = ",".join(self._instruments.keys())
        started_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
        print(
            f"[LIVE] {started_at} 启动实时引擎: mode={mode} symbols={symbols_str} (含 5m REST 收盘兜底轮询)",
            flush=True,
        )
        feed = BinanceMainnetWSFeed(
            symbols=list(self._instruments.keys()),
            binance_config=self._cfg.binance,
            proxy_config=self._cfg.proxy,
        )
        await asyncio.gather(
            feed.run(
                on_bar=lambda bar: self.on_5m_bar(bar, source="WS"),
                on_reconnect=self.on_reconnect,
            ),
            self._rest_kline_fallback_loop(),
        )
