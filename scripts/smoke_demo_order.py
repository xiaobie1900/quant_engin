"""3-second smoke test for Binance USDS-M Futures Demo API (auth, equity, place & cancel order).

Usage:
  1. Copy .env.example to .env and fill QE_BINANCE__API_KEY / QE_BINANCE__API_SECRET
  2. Run: .venv\\Scripts\\python.exe scripts/smoke_demo_order.py
"""

from decimal import Decimal
import time

from quant_engine.adapters.binance_demo import BinanceDemoExecutor
from quant_engine.adapters.binance_history import BinanceHistoryFetcher
from quant_engine.config import AppConfig
from quant_engine.domain.enums import OrderPurpose, OrderType, Side, Timeframe
from quant_engine.domain.models import OrderSpec, round_price_tick, round_to_step


def main() -> None:
    cfg = AppConfig.from_yaml("config/settings.example.yaml")
    if not cfg.binance.api_key or not cfg.binance.api_secret:
        raise SystemExit(
            "Missing QE_BINANCE__API_KEY or QE_BINANCE__API_SECRET in .env. "
            "Copy .env.example to .env and fill your Binance Futures Demo API keys first."
        )

    symbol = "BTCUSDT"
    inst = cfg.instrument_map()[symbol]
    executor = BinanceDemoExecutor(cfg.binance, cfg.proxy)

    print("1. Querying Demo account equity...")
    equity = executor.get_account_equity()
    print(f"   Account equity: {equity} USDT")

    print("2. Querying current open positions & orders...")
    positions = executor.get_positions()
    open_orders = executor.get_open_orders(symbol)
    print(f"   Open positions: {len(positions)} | Open orders ({symbol}): {len(open_orders)}")

    # Fetch latest 5m close to place a safe LIMIT BUY order at 90% of market price (>= 120 USDT notional)
    now_ms = int(time.time() * 1000)
    recent = BinanceHistoryFetcher(cfg.proxy, cfg.binance).fetch_klines(
        symbol, now_ms - 15 * 60 * 1000, now_ms, Timeframe.M5
    )
    ref_price = recent[-1].close
    safe_limit_price = round_price_tick(ref_price * Decimal("0.90"), inst.tick_size)
    safe_qty = max(
        Decimal("0.003"),
        round_to_step((Decimal("120") / safe_limit_price) + inst.step_size, inst.step_size),
    )
    client_oid = f"smoke_{int(time.time())}"

    test_order = OrderSpec(
        client_order_id=client_oid,
        position_id="smoke_test",
        symbol=symbol,
        side=Side.LONG,
        purpose=OrderPurpose.ENTRY,
        order_type=OrderType.LIMIT,
        quantity=safe_qty,
        price=safe_limit_price,
        reduce_only=False,
        ts_event=now_ms,
    )

    print(f"3. Placing safe LIMIT BUY {symbol} qty={safe_qty} @ {safe_limit_price} (90% of {ref_price})...")
    ex_order_id = executor.place_order(test_order)
    print(f"   Order accepted! exchange_order_id={ex_order_id}, client_order_id={client_oid}")

    print("4. Verifying order appears in openOrders...")
    active = executor.get_open_orders(symbol)
    matched = [o for o in active if o.client_order_id == client_oid]
    print(f"   Found in openOrders: {len(matched) == 1}")

    print("5. Canceling test order...")
    executor.cancel_order(symbol, client_oid)
    print("   Canceled successfully! Binance Demo order flow verified.")


if __name__ == "__main__":
    main()
