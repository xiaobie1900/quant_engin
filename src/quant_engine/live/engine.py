"""LiveTradingEngine connecting BinanceMainnetWSFeed, ReconciliationEngine, and ExecutionAdapter."""

import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
import json
import time

from quant_engine.adapters.binance_history import BinanceHistoryFetcher
from quant_engine.adapters.binance_ws import BinanceMainnetWSFeed
from quant_engine.adapters.execution_base import ExchangeOrder, ExchangePosition, ExecutionAdapter
from quant_engine.adapters.notifier import (
    ConsoleNotifier,
    Notifier,
    format_perp_reconcile_summary,
    format_perp_signal_alert,
)
from quant_engine.config import AppConfig
from quant_engine.domain.enums import EnvMode, OrderType, RiskDecision, Timeframe
from quant_engine.domain.models import AccountState, Bar, RunRecord, SignalRecord, TradePlan
from quant_engine.oms.position_sm import PositionManager
from quant_engine.oms.reconciliation import ReconciliationEngine
from quant_engine.risk.portfolio_gate import PortfolioRiskGate
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.multi_resampler import MultiTimeframeResampler
from quant_engine.strategy.registry import StrategyEngineProtocol, default_strategy_registry
from quant_engine.strategy.scenarios.base import ScenarioPlugin

ZERO = Decimal("0")


class LiveTradingEngine:
    """Orchestrates real-time 5m bar processing with startup/reconnect reconciliation."""

    def __init__(
        self,
        config: AppConfig,
        executor: ExecutionAdapter,
        scenarios: list[ScenarioPlugin] | None = None,
        store: SQLiteStore | None = None,
        notifier: Notifier | None = None,
        dry_run: bool = False,
        run_id: str | None = None,
        run_name: str | None = None,
        strategy_id: str = "pa_v1_mvp",
        exec_tf: Timeframe | None = None,
        ctx_tf: Timeframe | None = Timeframe.H1,
        risk_level: str | None = None,
        strategy_level: str | None = None,
        exec_tfs: list[Timeframe] | None = None,
    ) -> None:
        self._cfg = config
        self._effective_risk = config.resolve_risk_config(risk_level, strategy_id=strategy_id)
        self._risk_level = risk_level
        self._strategy_level = strategy_level if strategy_id == "pa_v2.1" else None
        self._instruments = config.instrument_map()
        self._executor = executor
        self._scenarios = scenarios
        self._store = store
        self._notifier = notifier or ConsoleNotifier()
        self._dry_run = dry_run
        self._strategy_id = strategy_id
        self._exec_tf = exec_tf
        self._ctx_tf = None if strategy_id == "pa_v2.1" else ctx_tf

        self._engines: dict[str, StrategyEngineProtocol] = {}
        self._engines_by_symbol: dict[str, list[StrategyEngineProtocol]] = {}
        self._exec_tfs_by_symbol: dict[str, list[Timeframe]] = {}
        explicit_tf_arg: list[Timeframe] | Timeframe | None = exec_tfs if exec_tfs else exec_tf
        for sym, inst in self._instruments.items():
            sym_tfs = config.strategy.resolve_exec_tfs(
                strategy_id=strategy_id,
                symbol=sym,
                explicit_tfs=explicit_tf_arg,
            )
            sym_tfs = sorted(list(dict.fromkeys(sym_tfs)), key=lambda tf: tf.interval_ms)
            self._exec_tfs_by_symbol[sym] = sym_tfs
            sym_engines: list[StrategyEngineProtocol] = []
            for tf in sym_tfs:
                resolved_params = config.strategy.resolve_params(
                    strategy_id=strategy_id,
                    symbol=sym,
                    asset_class=inst.asset_class,
                    strategy_level=self._strategy_level,
                    exec_tf=tf,
                )
                extra_kwargs = (
                    {"scenarios": scenarios} if (strategy_id == "pa_v1_mvp" and scenarios is not None) else {}
                )
                sym_engines.append(
                    default_strategy_registry.create(
                        strategy_id,
                        symbol=sym,
                        exec_tf=tf,
                        ctx_tf=self._ctx_tf,
                        params=resolved_params,
                        **extra_kwargs,
                    )
                )
            self._engines_by_symbol[sym] = sym_engines
            # Primary engine alias preserved for backward compatibility (adopted plan & preview snapshot)
            self._engines[sym] = sym_engines[0]

        sym_tf_labels = {
            s: (",".join(e.timeframe_label for e in engs) if len(engs) > 1 else engs[0].timeframe_label)
            for s, engs in self._engines_by_symbol.items()
            if engs
        }
        unique_labels = list(dict.fromkeys(sym_tf_labels.values()))
        if len(unique_labels) == 1:
            self._tf_label = unique_labels[0]
        elif sym_tf_labels:
            self._tf_label = "/".join(f"{s}:{lbl}" for s, lbl in sym_tf_labels.items())
        else:
            fallback_tf = exec_tf or Timeframe.M5
            self._tf_label = f"{fallback_tf.value}+{self._ctx_tf.value}" if self._ctx_tf is not None else fallback_tf.value
        self._env_mode = EnvMode.DEMO if config.binance.use_demo else EnvMode.MAINNET
        # Demo / Mainnet share one continuous canonical run_id per environment so restarts never fragment the timeline
        self.run_id = run_id or f"{self._env_mode.value.lower()}_continuous"
        mode_label = "模拟盘(DRY-RUN)" if dry_run else ("模拟盘连续实录" if self._env_mode is EnvMode.DEMO else "实盘连续实录")
        self._run_name = run_name or f"{mode_label} [{strategy_id} {self._tf_label}]"

        self._resamplers: dict[str, MultiTimeframeResampler] = {}
        for sym in self._instruments:
            req_tfs: list[Timeframe] = []
            for eng in self._engines_by_symbol[sym]:
                for rtf in eng.required_timeframes():
                    if rtf not in req_tfs:
                        req_tfs.append(rtf)
            self._resamplers[sym] = MultiTimeframeResampler(
                sym,
                base_tf=Timeframe.M5,
                target_tfs=tuple(req_tfs),
            )

        self._gate = PortfolioRiskGate(self._effective_risk, self._instruments)
        self._oms = PositionManager(self._instruments)
        self._mode_label = "DRY_RUN" if dry_run else self._env_mode.value
        self._reconciler = ReconciliationEngine(
            executor=executor,
            oms=self._oms,
            instruments=self._instruments,
            config=config.reconciliation,
            store=store,
            notifier=self._notifier,
            run_id=self.run_id,
            adopted_plan_factory=self._build_adopted_plan,
            mode_label=self._mode_label,
            default_leverage=self._effective_risk.max_leverage,
        )
        self._account = AccountState(equity=Decimal("10000"))
        self._last_bar_open: dict[str, int] = {}
        self._startup_ready: asyncio.Event = asyncio.Event()
        self._gap_healing_symbols: set[str] = set()
        self._gap_fetcher: BinanceHistoryFetcher | None = None
        self._leverage_synced: bool = False

        if self._store is not None:
            started_ms = int(time.time() * 1000)
            self._store.upsert_run(
                RunRecord(
                    run_id=self.run_id,
                    env_mode=self._env_mode,
                    name=self._run_name,
                    symbol=",".join(self._instruments.keys()),
                    started_at=started_ms,
                    created_at=started_ms,
                    params_json=json.dumps(
                        {
                            "strategy_id": strategy_id,
                            "exec_tf": exec_tf.value if exec_tf is not None else None,
                            "exec_tfs_by_symbol": {
                                s: [tf.value for tf in tfs] for s, tfs in self._exec_tfs_by_symbol.items()
                            },
                            "ctx_tf": self._ctx_tf.value if self._ctx_tf is not None else None,
                            "timeframe_label": self._tf_label,
                            "risk_level": self._risk_level,
                            "strategy_level": self._strategy_level,
                            "sizing_mode": self._effective_risk.sizing_mode,
                            "max_leverage": str(self._effective_risk.max_leverage),
                            "dry_run": dry_run,
                        }
                    ),
                )
            )

    def warmup(self, symbol: str, historical_5m_bars: list[Bar]) -> None:
        """Warm up context/execution indicators across all configured timeframes without placing orders."""
        resampler = self._resamplers[symbol]
        engines = self._engines_by_symbol[symbol]
        inst = self._instruments[symbol]
        for bar in historical_5m_bars:
            emitted = resampler.on_bar(bar)
            for engine in engines:
                ctx_bar = emitted.get(engine.ctx_tf) if engine.ctx_tf is not None else None
                if ctx_bar is not None:
                    engine.on_context_bar(ctx_bar)
                exec_bar = emitted.get(engine.exec_tf)
                if exec_bar is not None:
                    engine.on_exec_bar(
                        exec_bar, inst, f"warmup_{symbol}_{engine.timeframe_label}_{exec_bar.ts_close}"
                    )
            self._last_bar_open[symbol] = max(self._last_bar_open.get(symbol, 0), bar.ts_open)
        if self._store is not None and historical_5m_bars:
            # Persist recent warmup bars so the live review chart displays context immediately
            self._store.save_bars_bulk(historical_5m_bars[-120:], run_id=self.run_id)

    def _build_adopted_plan(
        self,
        ex_pos: ExchangePosition,
        ex_orders: list[ExchangeOrder],
        now_ts_ms: int,
    ) -> TradePlan | None:
        """Delegate takeover of an existing exchange position to the active symbol strategy engine."""
        engine = self._engines.get(ex_pos.symbol)
        instrument = self._instruments.get(ex_pos.symbol)
        if engine is None or instrument is None:
            return None
        builder = getattr(engine, "build_adopted_plan", None)
        if not callable(builder):
            return None
        sl_orders = [
            o
            for o in ex_orders
            if o.symbol == ex_pos.symbol
            and o.reduce_only
            and o.order_type is OrderType.STOP_MARKET
            and o.side is ex_pos.side.opposite
            and o.stop_price is not None
        ]
        existing_sl_price = (
            max(sl_orders, key=lambda o: o.update_time_ms).stop_price if sl_orders else None
        )
        return builder(
            symbol=ex_pos.symbol,
            side=ex_pos.side,
            entry_price=ex_pos.entry_price,
            instrument=instrument,
            now_ts_ms=now_ts_ms,
            fallback_sl_pct=self._cfg.reconciliation.emergency_sl_pct,
            existing_sl_price=existing_sl_price,
        )

    def _sync_exchange_leverage_once(self) -> None:
        """Sync exchange symbol leverage to configured max_leverage once on initial live connect.

        Prevents Binance default 20x leverage from imposing tight notional caps on TradFi
        perpetuals (e.g. XAGUSDT 20x caps notional at 5,000 USDT -> error -2027).
        """
        if self._leverage_synced or self._dry_run:
            return
        self._leverage_synced = True
        target_lev = max(1, int(self._effective_risk.max_leverage))
        for sym in self._instruments:
            try:
                applied = self._executor.set_leverage(sym, target_lev)
                if applied is not None:
                    print(
                        f"[LEVERAGE] {sym} 交易所杠杆已同步为 {applied}x (配置上限 {target_lev}x)",
                        flush=True,
                    )
            except Exception as exc:
                print(
                    f"[WARN] {sym} 同步交易所杠杆至 {target_lev}x 失败（不中断启动）: {exc}",
                    flush=True,
                )

    async def on_reconnect(self, reason: str) -> None:
        """Run startup/reconnect reconciliation and refresh account equity."""
        try:
            if self._dry_run:
                self._notifier.send(
                    "🔄 启动就绪 | 只读模拟",
                    f"策略：{self._strategy_id} · {self._tf_label}（跳过交易所对账：{reason}）",
                )
                return
            self._sync_exchange_leverage_once()
            now_ms = int(time.time() * 1000)
            report = self._reconciler.reconcile(reason=reason, now_ts_ms=now_ms)
            try:
                new_eq = self._executor.get_account_equity()
                self._account.equity = new_eq
                if new_eq > self._account.peak_equity:
                    self._account.peak_equity = new_eq
            except Exception:
                pass
            title, body = format_perp_reconcile_summary(
                mode_label=self._mode_label,
                reason=reason,
                strategy_id=self._strategy_id,
                timeframe_label=self._tf_label,
                equity=self._account.equity,
                adopted=len(report.adopted_ghost_positions),
                offline_closed=len(report.settled_offline_closes),
                restored_sl=len(report.restored_sl_orders),
                restored_tp=len(report.restored_tp_orders),
                canceled_stale=len(report.canceled_stale_orders),
                ts_event=now_ms,
            )
            self._notifier.send(title, body)
        finally:
            self._startup_ready.set()

    async def on_5m_bar(self, bar: Bar, source: str = "WS") -> None:
        """Process one closed 5m bar from WS feed or REST fallback (deduplicated & gap-healed)."""
        if bar.symbol not in self._instruments:
            return
        prev_open = self._last_bar_open.get(bar.symbol, 0)
        if bar.ts_open <= prev_open:
            return

        # Inline gap guard: if WS pushes a newer 5m bar ahead of REST after a network drop,
        # backfill missing intermediate closed 5m bars in chronological order first.
        m5_ms = Timeframe.M5.interval_ms
        if (
            prev_open > 0
            and bar.ts_open > prev_open + m5_ms
            and bar.symbol not in self._gap_healing_symbols
        ):
            self._gap_healing_symbols.add(bar.symbol)
            try:
                if self._gap_fetcher is None:
                    self._gap_fetcher = BinanceHistoryFetcher(self._cfg.proxy, self._cfg.binance)
                gap_start = max(bar.ts_open - 1500 * m5_ms, prev_open + m5_ms)
                gap_end = bar.ts_open - 1
                missed_bars = await asyncio.to_thread(
                    self._gap_fetcher.fetch_klines,
                    bar.symbol,
                    gap_start,
                    gap_end,
                    Timeframe.M5,
                )
                ordered_missed = sorted(
                    (b for b in missed_bars if prev_open < b.ts_open < bar.ts_open),
                    key=lambda b: b.ts_open,
                )
                if ordered_missed:
                    print(
                        f"[GAP-HEAL] {bar.symbol} 检测到盘中 5m 断层，已按序自动回补 {len(ordered_missed)} 根缺失 K 线",
                        flush=True,
                    )
                    for mb in ordered_missed:
                        await self.on_5m_bar(mb, source="GAP-REST")
            except Exception as exc:
                print(
                    f"[WARN] {bar.symbol} 盘中断层自动回补失败 ({type(exc).__name__}: {exc})",
                    flush=True,
                )
            finally:
                self._gap_healing_symbols.discard(bar.symbol)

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
        engines = self._engines_by_symbol[bar.symbol]
        is_multi_tf = len(engines) > 1
        primary_engine = engines[0]

        emitted = resampler.on_bar(bar)
        if self._store is not None:
            for c_tf, c_bar in emitted.items():
                if c_tf is not Timeframe.M5:
                    self._store.save_bar(c_bar, run_id=self.run_id)

        bar_time_utc = datetime.fromtimestamp(bar.ts_close / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        snap_preview = primary_engine.build_snapshot(f"preview_{bar.ts_close}", bar.ts_close)
        print(
            f"[BAR][{source}] {bar_time_utc} {bar.symbol} close={bar.close} "
            f"regime={snap_preview.regime.value} active_pos={len(self._oms.active_positions())}",
            flush=True,
        )

        # Pause new entries while reconciliation lock is held
        if self._reconciler.is_reconciling:
            return

        instrument = self._instruments[bar.symbol]
        for engine in engines:
            ctx_bar = emitted.get(engine.ctx_tf) if engine.ctx_tf is not None else None
            if ctx_bar is not None:
                engine.on_context_bar(ctx_bar)

            exec_bar = emitted.get(engine.exec_tf)
            if exec_bar is None:
                continue

            # Update active position state machines strictly on closed exec_tf bars
            # (timeframe_filter guarantees multi-TF isolation on the same symbol)
            oms_orders, oms_cancels = self._oms.on_bar(
                exec_bar,
                list(engine.exec_bars),
                advisor=engine.position_advisor,
                timeframe_filter=(engine.timeframe_label if is_multi_tf else None),
            )
            if not self._dry_run:
                for cid in oms_cancels:
                    try:
                        self._executor.cancel_order(bar.symbol, cid)
                    except Exception as exc:
                        print(
                            f"[ERROR] 撤单异常（不中断行情流）: symbol={bar.symbol} cid={cid} err={exc}",
                            flush=True,
                        )
                        self._notifier.send(
                            f"⚠️ 撤单异常 | {bar.symbol}",
                            f"client_order_id：{cid}\n原因：{exc}",
                            level="WARNING",
                        )
                for ord_spec in oms_orders:
                    if self._store is not None:
                        self._store.save_order(ord_spec, run_id=self.run_id)
                    try:
                        self._executor.place_order(ord_spec)
                    except Exception as exc:
                        print(
                            f"[ERROR] 下单异常（不中断行情流）: symbol={bar.symbol} cid={ord_spec.client_order_id} err={exc}",
                            flush=True,
                        )
                        self._notifier.send(
                            f"🚨 下单异常 | {bar.symbol}",
                            f"client_order_id：{ord_spec.client_order_id}\n原因：{exc}",
                            level="ERROR",
                        )

            # Evaluate strategy engine on closed execution-timeframe bar
            snapshot_id = (
                f"live_{bar.symbol}_{engine.timeframe_label}_{exec_bar.ts_close}"
                if is_multi_tf
                else f"live_{bar.symbol}_{exec_bar.ts_close}"
            )
            plans = engine.on_exec_bar(exec_bar, instrument, snapshot_id)
            for plan in plans:
                evaluation = self._gate.evaluate(
                    plan=plan,
                    account=self._account,
                    active_positions=self._oms.active_positions(),
                    zone_registry=engine.zone_registry,
                    current_price=exec_bar.close,
                    now_ts_ms=exec_bar.ts_close,
                    opposing_level_provider=engine.opposing_level_provider,
                )

                if self._store is not None:
                    self._store.save_context_snapshot(
                        engine.build_snapshot(snapshot_id, exec_bar.ts_close), run_id=self.run_id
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
                            strategy_id=engine.strategy_id,
                            strategy_version=engine.strategy_version,
                            timeframe_pair=engine.timeframe_label,
                            signal_rationale_json=(
                                json.dumps(plan.rationale.to_dict(), ensure_ascii=False)
                                if plan.rationale is not None
                                else "{}"
                            ),
                        ),
                        run_id=self.run_id,
                    )

                if evaluation.decision is RiskDecision.APPROVED:
                    pos_ctx, entry_order = self._oms.submit_plan(plan, evaluation.approved_quantity, exec_bar.ts_close)
                    if not self._dry_run:
                        try:
                            self._executor.place_order(entry_order)
                        except Exception as exc:
                            # Roll back local PENDING_ENTRY so a rejected order never consumes a risk slot
                            self._oms.reject_pending_entry(pos_ctx.position_id, str(exc))
                            print(
                                f"[ERROR] 开仓下单异常（不中断行情流）: symbol={plan.symbol} "
                                f"cid={entry_order.client_order_id} err={exc}",
                                flush=True,
                            )
                            self._notifier.send(
                                f"🚨 开仓下单异常 | {plan.symbol}",
                                f"策略：{engine.strategy_id} ({engine.timeframe_label})\n"
                                f"client_order_id：{entry_order.client_order_id}\n原因：{exc}",
                                level="ERROR",
                            )
                            continue
                    if self._store is not None:
                        self._store.save_order(entry_order, run_id=self.run_id)
                    sig_title, sig_body = format_perp_signal_alert(
                        mode_label=self._mode_label,
                        strategy_id=engine.strategy_id,
                        timeframe_label=engine.timeframe_label,
                        symbol=plan.symbol,
                        side=plan.side.value,
                        scenario_tag=plan.scenario_tag,
                        quantity=evaluation.approved_quantity,
                        entry_price=plan.entry_spec.entry_price,
                        order_type=plan.entry_spec.order_type.value,
                        stop_loss=plan.initial_stop_loss,
                        take_profit=plan.exit_policy.take_profit_price or plan.exit_policy.partial_tp_price,
                        exit_mode=plan.exit_policy.exit_mode.value,
                        risk_amount=evaluation.risk_amount,
                        ts_event=exec_bar.ts_close,
                        equity=self._account.equity,
                        leverage=self._effective_risk.max_leverage,
                        leverage_source="配置",
                    )
                    self._notifier.send(sig_title, sig_body)
                else:
                    print(
                        f"[REJECT] {bar_time_utc} {plan.symbol} [{plan.timeframe_pair}] {plan.scenario_tag} "
                        f"reason={evaluation.reject_reason}",
                        flush=True,
                    )

    async def _poll_latest_closed_bars(self, fetcher: BinanceHistoryFetcher) -> None:
        m5_ms = Timeframe.M5.interval_ms
        poll_end = int(time.time() * 1000)
        default_start = poll_end - 2 * m5_ms
        max_backfill_start = poll_end - 1500 * m5_ms
        for sym in self._instruments:
            last_open = self._last_bar_open.get(sym)
            poll_start = (
                max(max_backfill_start, last_open + m5_ms)
                if last_open is not None and last_open > 0
                else default_start
            )
            if poll_start > poll_end:
                continue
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
        # Wait for initial STARTUP reconciliation so adopted positions & equity are ready before bar processing
        try:
            await asyncio.wait_for(self._startup_ready.wait(), timeout=15.0)
        except asyncio.TimeoutError:
            pass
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
            f"[LIVE] {started_at} 启动实时引擎: mode={mode} run_id={self.run_id} "
            f"strategy={self._strategy_id} tf={self._tf_label} "
            f"symbols={symbols_str} (含 5m REST 收盘兜底轮询)",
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
