"""PA_V2.1 Signal Funnel & Offline Missed-Move Diagnostic Tool.

=============================================================================
ANTI-LOOKAHEAD NOTICE:
The ZigZag swing segmentation in the "Missed-Move Report" section uses
ex-post full-series data STRICTLY FOR OFFLINE DIAGNOSTIC REPORTING.
It is NEVER imported by, fed into, or used as a feature/parameter in any
strategy, risk, or OMS component.
=============================================================================

Usage:
  .venv/Scripts/python.exe scripts/diagnose_pa_v2_1.py --symbol BTCUSDT --exec-tf 15m
  .venv/Scripts/python.exe scripts/diagnose_pa_v2_1.py --symbol BTCUSDT --exec-tf 5m 15m 30m 1h --slice dev
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from quant_engine.adapters.paper_executor import FeeSlippageModel, PaperExecutor
from quant_engine.config import AppConfig
from quant_engine.domain.enums import PositionState, RiskDecision, Side, Timeframe
from quant_engine.domain.models import Bar, FeeProfile, InstrumentSpec, TradeRecord
from quant_engine.oms.position_sm import PositionManager
from quant_engine.risk.portfolio_gate import AccountState, PortfolioRiskGate
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.strategy.multi_resampler import MultiTimeframeResampler
from quant_engine.strategy.pa_v2_1.engine import PaV21Engine

ZERO = Decimal("0")


def _fmt_ts(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _extract_offline_zigzag_legs(
    exec_bars: list[Bar],
    atr_series: list[Decimal | None],
    atr_mult: Decimal = Decimal("4.0"),
    min_move_pct: Decimal = Decimal("0.025"),
) -> list[dict[str, Any]]:
    """OFFLINE-ONLY ex-post ZigZag leg extractor for missed-move coverage analysis.

    NEVER used by any live/backtest strategy logic.
    """
    if len(exec_bars) < 30:
        return []

    pivots: list[tuple[int, Decimal, str]] = []  # (idx, price, "H"|"L")
    direction = 0  # 1 = searching for high, -1 = searching for low
    ext_idx = 0
    ext_px = exec_bars[0].close

    for i, b in enumerate(exec_bars):
        atr = atr_series[i]
        if atr is None or atr <= ZERO:
            continue
        thresh = max(atr * atr_mult, b.close * min_move_pct)
        if direction == 0:
            if b.high - ext_px >= thresh:
                pivots.append((ext_idx, ext_px, "L"))
                direction = 1
                ext_idx, ext_px = i, b.high
            elif ext_px - b.low >= thresh:
                pivots.append((ext_idx, ext_px, "H"))
                direction = -1
                ext_idx, ext_px = i, b.low
        elif direction == 1:
            if b.high > ext_px:
                ext_idx, ext_px = i, b.high
            elif ext_px - b.low >= thresh:
                pivots.append((ext_idx, ext_px, "H"))
                direction = -1
                ext_idx, ext_px = i, b.low
        else:
            if b.low < ext_px:
                ext_idx, ext_px = i, b.low
            elif b.high - ext_px >= thresh:
                pivots.append((ext_idx, ext_px, "L"))
                direction = 1
                ext_idx, ext_px = i, b.high

    if pivots:
        pivots.append((ext_idx, ext_px, "H" if direction == 1 else "L"))

    legs: list[dict[str, Any]] = []
    for k in range(len(pivots) - 1):
        i0, p0, _ = pivots[k]
        i1, p1, _ = pivots[k + 1]
        if i1 <= i0 or p0 <= ZERO:
            continue
        side = "LONG" if p1 > p0 else "SHORT"
        move_pct = abs(p1 - p0) / p0
        if move_pct < min_move_pct:
            continue
        atr_mid = atr_series[(i0 + i1) // 2] or Decimal("1")
        legs.append(
            {
                "start_idx": i0,
                "end_idx": i1,
                "start_ts": exec_bars[i0].ts_open,
                "end_ts": exec_bars[i1].ts_close,
                "side": side,
                "start_px": float(p0),
                "end_px": float(p1),
                "move_pct": float(move_pct * Decimal("100")),
                "move_atr": float(abs(p1 - p0) / atr_mid) if atr_mid > ZERO else 0.0,
                "bars": i1 - i0,
            }
        )
    return legs


def diagnose_single_tf(
    bars_5m: list[Bar],
    instrument: InstrumentSpec,
    risk_cfg: Any,
    exec_tf: Timeframe,
    params: dict[str, Any],
    funding_rate_8h: Decimal = Decimal("0.0001"),
    conservative_same_bar: bool = True,
) -> dict[str, Any]:
    """Run an instrumented PA_V2.1 backtest and produce full funnel + missed-move diagnostics."""
    # Inject funding rate into fee profile so strategy, risk gate, and paper executor align
    fp = instrument.fee_profile or FeeProfile()
    eff_fp = FeeProfile(
        maker_fee_rate=fp.maker_fee_rate,
        taker_fee_rate=fp.taker_fee_rate,
        slippage_bps=fp.slippage_bps,
        funding_rate_8h=funding_rate_8h,
        commission_per_unit=fp.commission_per_unit,
    )
    eff_inst = InstrumentSpec(
        symbol=instrument.symbol,
        tick_size=instrument.tick_size,
        step_size=instrument.step_size,
        min_notional=instrument.min_notional,
        correlation_group=instrument.correlation_group,
        asset_class=instrument.asset_class,
        session_calendar=instrument.session_calendar,
        fee_profile=eff_fp,
    )

    engine = PaV21Engine(symbol=eff_inst.symbol, exec_tf=exec_tf, ctx_tf=None, params=params)
    resampler = MultiTimeframeResampler(eff_inst.symbol, Timeframe.M5, engine.required_timeframes())
    instruments = {eff_inst.symbol: eff_inst}
    gate = PortfolioRiskGate(risk_cfg, instruments)
    oms = PositionManager(instruments, advisor=engine.position_advisor)
    fee_model = FeeSlippageModel.from_instrument(eff_inst)
    executor = PaperExecutor(fee_model)
    account = AccountState(equity=Decimal("10000"))

    # Wrap each L4 detector to count raw detections per setup
    raw_detected: Counter[str] = Counter()
    for det in engine._detectors:
        orig_detect = det.detect
        setup_name = det.setup_type.value

        def _make_wrapper(fn, name):
            def _wrapped(ev):
                cand = fn(ev)
                if cand is not None:
                    raw_detected[name] += 1
                return cand

            return _wrapped

        det.detect = _make_wrapper(orig_detect, setup_name)  # type: ignore[method-assign]

    emitted_by_setup: Counter[str] = Counter()
    approved_by_setup: Counter[str] = Counter()
    rejected_by_reason: Counter[str] = Counter()
    rejected_by_setup_reason: dict[str, Counter[str]] = defaultdict(Counter)
    max_pos_pending_vs_open: Counter[str] = Counter()
    cycle_counts: Counter[str] = Counter()
    ai_counts: Counter[str] = Counter()
    tr_active_in_trend = 0

    closed_trades: list[TradeRecord] = []
    exec_bars_all: list[Bar] = []
    atr_series: list[Decimal | None] = []
    submitted_plan_ids: dict[str, str] = {}  # position_id -> setup_tag
    filled_pos_ids: set[str] = set()
    same_bar_ambiguity = 0
    eight_hours_ms = 8 * 60 * 60 * 1000
    last_funding_slot = -1

    def _dispatch(order, ref_px):
        fill = executor.submit_order(order, ref_px)
        if fill is not None:
            _on_fill(fill, ref_px)

    def _on_fill(fill, ref_px):
        if fill.purpose.value == "ENTRY":
            filled_pos_ids.add(fill.position_id)
        new_orders, cancels, trade = oms.on_fill(fill)
        for cid in cancels:
            executor.cancel_order(cid)
        for no in new_orders:
            _dispatch(no, ref_px)
        if trade is not None:
            closed_trades.append(trade)
            account.equity += trade.net_pnl
            account.daily_realized_pnl += trade.net_pnl
            if trade.net_pnl < ZERO:
                account.consecutive_losses += 1
            else:
                account.consecutive_losses = 0

    for bar in bars_5m:
        bar_day = datetime.fromtimestamp(bar.ts_close / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        if bar_day != account.current_day_utc:
            account.current_day_utc = bar_day
            account.daily_realized_pnl = ZERO
            account.daily_halted = False
            account.consecutive_losses = 0

        bar_fills = executor.on_bar(bar)
        for fill in bar_fills:
            _on_fill(fill, bar.close)

        if conservative_same_bar and bar_fills:
            follow_fills = executor.on_bar(bar, allow_limit=False)
            if follow_fills:
                same_bar_ambiguity += len(follow_fills)
                for ff in follow_fills:
                    _on_fill(ff, bar.close)

        if fee_model.funding_rate_8h > ZERO:
            slot = bar.ts_close // eight_hours_ms
            if last_funding_slot >= 0 and slot > last_funding_slot:
                for pos in oms.active_positions().values():
                    if pos.filled_qty > ZERO:
                        pos.total_fee += pos.filled_qty * bar.close * fee_model.funding_rate_8h
            last_funding_slot = slot

        exec_bar = resampler.on_bar(bar).get(exec_tf)
        if exec_bar is None:
            continue

        oms_orders, oms_cancels = oms.on_bar(exec_bar, engine.exec_bars, advisor=engine.position_advisor)
        for cid in oms_cancels:
            executor.cancel_order(cid)
        for no in oms_orders:
            _dispatch(no, exec_bar.close)

        plans = engine.on_exec_bar(exec_bar, eff_inst, f"snap_{exec_bar.ts_close}")
        exec_bars_all.append(exec_bar)
        atr_series.append(engine.ctx.atr_value)

        cs = engine._last_cycle_state
        cycle_counts[cs.cycle.value] += 1
        ai_counts[cs.always_in.value] += 1
        if engine.ctx.tr.active and cs.cycle.value in ("BROAD_CHANNEL", "TIGHT_CHANNEL", "BREAKOUT"):
            tr_active_in_trend += 1

        for plan in plans:
            emitted_by_setup[plan.scenario_tag] += 1
            ev = gate.evaluate(
                plan=plan,
                account=account,
                active_positions=oms.active_positions(),
                zone_registry=engine.zone_registry,
                current_price=exec_bar.close,
                now_ts_ms=exec_bar.ts_close,
                opposing_level_provider=engine.opposing_level_provider,
            )
            if ev.decision is RiskDecision.APPROVED:
                approved_by_setup[plan.scenario_tag] += 1
                pos_ctx, entry_order = oms.submit_plan(plan, ev.approved_quantity, exec_bar.ts_close)
                submitted_plan_ids[pos_ctx.position_id] = plan.scenario_tag
                _dispatch(entry_order, exec_bar.close)
            else:
                rejected_by_reason[ev.reject_reason] += 1
                rejected_by_setup_reason[plan.scenario_tag][ev.reject_reason] += 1
                if ev.reject_reason == "MAX_POSITIONS_PER_SYMBOL":
                    sym_pos = [
                        p
                        for p in oms.active_positions().values()
                        if p.plan.symbol == plan.symbol
                        and p.state
                        in {
                            PositionState.PENDING_ENTRY,
                            PositionState.OPEN_INITIAL,
                            PositionState.OPEN_TRAILING,
                            PositionState.CLOSING,
                        }
                    ]
                    if sym_pos and all(p.state is PositionState.PENDING_ENTRY for p in sym_pos):
                        max_pos_pending_vs_open["BLOCKED_BY_PENDING_ENTRY"] += 1
                    else:
                        max_pos_pending_vs_open["BLOCKED_BY_OPEN_POSITION"] += 1

    # Filled vs unfilled entries per setup
    filled_by_setup: Counter[str] = Counter()
    unfilled_by_setup: Counter[str] = Counter()
    for pid, stag in submitted_plan_ids.items():
        if pid in filled_pos_ids:
            filled_by_setup[stag] += 1
        else:
            unfilled_by_setup[stag] += 1

    # Trade stats per setup and overall
    def _agg(trades: list[TradeRecord]) -> dict[str, Any]:
        n = len(trades)
        if n == 0:
            return {"trades": 0, "win_rate": 0.0, "exp_r": 0.0, "sum_r": 0.0, "pf": 0.0, "max_dd_r": 0.0, "avg_mfe_r": 0.0, "avg_mae_r": 0.0}
        r_vals = [float(t.realized_r) for t in trades]
        wins = sum(1 for t in trades if t.net_pnl > ZERO)
        gw = sum(float(t.net_pnl) for t in trades if t.net_pnl > ZERO)
        gl = abs(sum(float(t.net_pnl) for t in trades if t.net_pnl < ZERO))
        cum = peak = dd = 0.0
        for r in r_vals:
            cum += r
            peak = max(peak, cum)
            dd = max(dd, peak - cum)
        return {
            "trades": n,
            "win_rate": round(wins / n * 100, 1),
            "exp_r": round(sum(r_vals) / n, 4),
            "sum_r": round(sum(r_vals), 2),
            "pf": round(gw / gl, 2) if gl > 0 else (9.99 if gw > 0 else 0.0),
            "max_dd_r": round(dd, 2),
            "avg_mfe_r": round(sum(float(t.mfe_r) for t in trades) / n, 2),
            "avg_mae_r": round(sum(float(t.mae_r) for t in trades) / n, 2),
        }

    trades_by_setup: dict[str, list[TradeRecord]] = defaultdict(list)
    for t in closed_trades:
        trades_by_setup[t.open_scenario].append(t)

    all_setups = sorted(set(raw_detected) | set(emitted_by_setup) | set(trades_by_setup))
    setup_funnel = {}
    for s in all_setups:
        setup_funnel[s] = {
            "raw_detected": raw_detected[s],
            "emitted_l5": emitted_by_setup[s],
            "risk_approved": approved_by_setup[s],
            "entry_filled": filled_by_setup[s],
            "entry_unfilled": unfilled_by_setup[s],
            "risk_rejects": dict(rejected_by_setup_reason[s]),
            "trade_stats": _agg(trades_by_setup[s]),
        }

    # Offline missed-move coverage
    legs = _extract_offline_zigzag_legs(exec_bars_all, atr_series)
    captured = 0
    lags: list[int] = []
    missed_legs: list[dict[str, Any]] = []
    for leg in legs:
        matching = [
            t
            for t in closed_trades
            if t.side.value == leg["side"] and leg["start_ts"] <= t.open_ts <= leg["end_ts"]
        ]
        if matching:
            captured += 1
            first_t = min(matching, key=lambda x: x.open_ts)
            lag_bars = max(0, int((first_t.open_ts - leg["start_ts"]) / exec_tf.interval_ms))
            lags.append(lag_bars)
        else:
            missed_legs.append(leg)

    missed_legs.sort(key=lambda x: x["move_pct"], reverse=True)
    span_years = max(0.01, (bars_5m[-1].ts_close - bars_5m[0].ts_open) / (365.25 * 86400 * 1000))
    overall = _agg(closed_trades)
    overall["trades_per_year"] = round(overall["trades"] / span_years, 1)
    overall["ending_equity"] = round(float(account.equity), 2)
    overall["same_bar_ambiguity"] = same_bar_ambiguity

    return {
        "exec_tf": exec_tf.value,
        "span_start": _fmt_ts(bars_5m[0].ts_open),
        "span_end": _fmt_ts(bars_5m[-1].ts_close),
        "span_years": round(span_years, 2),
        "exec_bars": len(exec_bars_all),
        "overall": overall,
        "close_reasons": dict(Counter(t.close_reason.value for t in closed_trades)),
        "l5_rejected_reasons": dict(engine.planner.rejected_reasons),
        "risk_rejected_reasons": dict(rejected_by_reason),
        "max_pos_breakdown": dict(max_pos_pending_vs_open),
        "cycle_distribution": {k: round(v / max(1, len(exec_bars_all)) * 100, 1) for k, v in cycle_counts.items()},
        "always_in_distribution": {k: round(v / max(1, len(exec_bars_all)) * 100, 1) for k, v in ai_counts.items()},
        "tr_active_during_trend_bars": tr_active_in_trend,
        "setup_funnel": setup_funnel,
        "offline_missed_moves": {
            "total_major_legs": len(legs),
            "captured_legs": captured,
            "coverage_pct": round(captured / max(1, len(legs)) * 100, 1),
            "avg_entry_lag_bars": round(sum(lags) / len(lags), 1) if lags else None,
            "top_10_missed": [
                {
                    "start": _fmt_ts(m["start_ts"]),
                    "end": _fmt_ts(m["end_ts"]),
                    "side": m["side"],
                    "move_pct": round(m["move_pct"], 2),
                    "move_atr": round(m["move_atr"], 1),
                    "bars": m["bars"],
                }
                for m in missed_legs[:10]
            ],
        },
    }


def _print_summary(rep: dict[str, Any]) -> None:
    ov = rep["overall"]
    print(f"\n==================== PA_V2.1 DIAG [{rep['exec_tf']}] ({rep['span_start']} -> {rep['span_end']}, {rep['span_years']}y) ====================")
    print(
        f"Trades={ov['trades']} ({ov['trades_per_year']}/yr) | WR={ov['win_rate']}% | ExpR={ov['exp_r']:+.3f}R | "
        f"SumR={ov['sum_r']:+.1f}R | PF={ov['pf']} | MaxDD={ov['max_dd_r']}R | AvgMFE={ov['avg_mfe_r']}R | "
        f"AvgMAE={ov['avg_mae_r']}R | Eq={ov['ending_equity']}"
    )
    print(f"Close reasons : {rep['close_reasons']}")
    print(f"L5 rejects    : {rep['l5_rejected_reasons']}")
    print(f"Risk rejects  : {rep['risk_rejected_reasons']} | MAX_POS={rep['max_pos_breakdown']}")
    print(f"Cycle dist %  : {rep['cycle_distribution']} | tr_active_in_trend={rep['tr_active_during_trend_bars']}")
    print(f"AlwaysIn %    : {rep['always_in_distribution']}")
    print(f"\n  {'Setup':<20} {'Raw':>5} {'L5Pass':>6} {'RiskOK':>6} {'Fill':>5} {'Unfl':>5} {'Tr':>4} {'WR%':>5} {'ExpR':>7} {'SumR':>7} {'PF':>5} {'MFE':>5}")
    for s, d in rep["setup_funnel"].items():
        ts = d["trade_stats"]
        print(
            f"  {s:<20} {d['raw_detected']:>5} {d['emitted_l5']:>6} {d['risk_approved']:>6} "
            f"{d['entry_filled']:>5} {d['entry_unfilled']:>5} {ts['trades']:>4} {ts['win_rate']:>5.1f} "
            f"{ts['exp_r']:>+7.3f} {ts['sum_r']:>+7.1f} {ts['pf']:>5.2f} {ts['avg_mfe_r']:>5.2f}"
        )
    mm = rep["offline_missed_moves"]
    print(
        f"\nOffline Missed-Move Coverage: {mm['captured_legs']}/{mm['total_major_legs']} "
        f"({mm['coverage_pct']}%), avg_lag={mm['avg_entry_lag_bars']} bars"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PA_V2.1 signal funnel & offline missed-move diagnostics.")
    parser.add_argument("--symbol", default="BTCUSDT", help="Target symbol (default BTCUSDT)")
    parser.add_argument("--exec-tf", nargs="+", default=["15m"], help="Execution timeframe(s), e.g. 5m 15m 30m 1h")
    parser.add_argument("--slice", choices=["dev", "full"], default="dev", help="dev (first 75% only) or full")
    parser.add_argument("--dev-ratio", type=float, default=0.75, help="Dev split ratio (default 0.75)")
    parser.add_argument("--config", default="config/settings.example.yaml", help="YAML config path")
    parser.add_argument("--params-json", default=None, help="Optional JSON file overriding strategy params")
    parser.add_argument("--risk-json", default=None, help="Optional JSON file overriding risk config")
    parser.add_argument("--output", default="data/compare/diag/baseline_diag.json", help="Output JSON path")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = AppConfig.from_yaml(args.config)
    inst = cfg.instrument_map()[args.symbol]
    pq = ParquetBarStore(cfg.storage.parquet_dir)
    all_bars = pq.read_bars(args.symbol, Timeframe.M5)
    if args.slice == "dev":
        bars = all_bars[: int(len(all_bars) * args.dev_ratio)]
    else:
        bars = all_bars

    risk_cfg = cfg.resolve_risk_config(None, strategy_id="pa_v2.1", symbol=args.symbol)
    if args.risk_json:
        risk_overrides = json.loads(Path(args.risk_json).read_text(encoding="utf-8"))
        risk_cfg = risk_cfg.model_copy(update=risk_overrides)

    params = cfg.strategy.resolve_params("pa_v2.1", args.symbol, inst.asset_class)
    if args.params_json:
        params.update(json.loads(Path(args.params_json).read_text(encoding="utf-8")))

    results = {}
    for tf_str in args.exec_tf:
        tf = Timeframe(tf_str)
        rep = diagnose_single_tf(bars, inst, risk_cfg, tf, params)
        results[tf_str] = rep
        _print_summary(rep)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nDiagnostics saved to {out_path}")


if __name__ == "__main__":
    main()
