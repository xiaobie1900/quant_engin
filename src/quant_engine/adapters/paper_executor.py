"""Local PaperExecutor simulating Binance USDS-M Futures fills, fees, and slippage."""

from dataclasses import dataclass
from decimal import Decimal

from quant_engine.domain.enums import OrderStatus, OrderType, Side
from quant_engine.domain.models import Bar, FillEvent, InstrumentSpec, OrderSpec

ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class FeeSlippageModel:
    maker_fee_rate: Decimal = Decimal("0.0002")
    taker_fee_rate: Decimal = Decimal("0.0005")
    slippage_bps: Decimal = Decimal("2")
    funding_rate_8h: Decimal = ZERO
    commission_per_unit: Decimal = ZERO

    @classmethod
    def from_instrument(cls, instrument: InstrumentSpec) -> "FeeSlippageModel":
        if instrument.fee_profile is None:
            return cls()
        fp = instrument.fee_profile
        return cls(
            maker_fee_rate=fp.maker_fee_rate,
            taker_fee_rate=fp.taker_fee_rate,
            slippage_bps=fp.slippage_bps,
            funding_rate_8h=fp.funding_rate_8h,
            commission_per_unit=fp.commission_per_unit,
        )


class PaperExecutor:
    """Simulates resting LIMIT/STOP_MARKET and immediate MARKET orders on 5m bars."""

    def __init__(self, fee_model: FeeSlippageModel | None = None) -> None:
        self._model = fee_model or FeeSlippageModel()
        self._open_orders: dict[str, OrderSpec] = {}
        self._exec_seq: int = 0

    def _next_exec_id(self) -> str:
        self._exec_seq += 1
        return f"paper_ex_{self._exec_seq}"

    def _apply_slippage(self, price: Decimal, side: Side, is_taker: bool) -> Decimal:
        if not is_taker or self._model.slippage_bps <= ZERO:
            return price
        slip = price * (self._model.slippage_bps / Decimal("10000"))
        return (price + slip) if side is Side.LONG else (price - slip)

    def _make_fill(
        self, order: OrderSpec, raw_price: Decimal, is_taker: bool, ts_event: int
    ) -> FillEvent:
        fill_price = self._apply_slippage(raw_price, order.side, is_taker)
        fee_rate = self._model.taker_fee_rate if is_taker else self._model.maker_fee_rate
        fee = fill_price * order.quantity * fee_rate + (self._model.commission_per_unit * order.quantity)
        return FillEvent(
            client_order_id=order.client_order_id,
            exchange_order_id=self._next_exec_id(),
            position_id=order.position_id,
            symbol=order.symbol,
            purpose=order.purpose,
            side=order.side,
            order_type=order.order_type,
            fill_price=fill_price,
            quantity=order.quantity,
            fee=fee,
            fee_asset="USDT",
            ts_event=ts_event,
            expected_price=raw_price,
            status=OrderStatus.FILLED,
        )

    def submit_order(self, order: OrderSpec, ref_price: Decimal) -> FillEvent | None:
        if order.order_type is OrderType.MARKET:
            return self._make_fill(order, ref_price, is_taker=True, ts_event=order.ts_event)
        self._open_orders[order.client_order_id] = order
        return None

    def cancel_order(self, client_order_id: str) -> None:
        self._open_orders.pop(client_order_id, None)

    def on_bar(self, bar: Bar, *, allow_limit: bool = True) -> list[FillEvent]:
        """Evaluate resting orders against a closed 5m bar (conservative SL-first ordering).

        Args:
            bar: Newly closed base-timeframe bar.
            allow_limit: When False, skip resting LIMIT orders (used for conservative same-bar
                second-pass checks so newly placed TP orders cannot fill optimistically on the
                entry bar while protective STOP_MARKET SL orders can still trigger).
        """
        fills: list[FillEvent] = []
        # Process STOP_MARKET orders before LIMIT TP to avoid optimistic intra-bar bias
        ordered = sorted(
            [o for o in self._open_orders.values() if o.symbol == bar.symbol],
            key=lambda o: 0 if o.order_type is OrderType.STOP_MARKET else 1,
        )
        for order in ordered:
            if order.client_order_id not in self._open_orders:
                continue
            triggered_price: Decimal | None = None
            is_taker = True

            if order.order_type is OrderType.STOP_MARKET and order.stop_price is not None:
                if order.side is Side.LONG and bar.high >= order.stop_price:
                    triggered_price = max(bar.open, order.stop_price)
                elif order.side is Side.SHORT and bar.low <= order.stop_price:
                    triggered_price = min(bar.open, order.stop_price)
            elif allow_limit and order.order_type is OrderType.LIMIT and order.price is not None:
                is_taker = False
                if order.side is Side.LONG and bar.low <= order.price:
                    triggered_price = min(bar.open, order.price)
                elif order.side is Side.SHORT and bar.high >= order.price:
                    triggered_price = max(bar.open, order.price)

            if triggered_price is not None:
                self._open_orders.pop(order.client_order_id, None)
                fills.append(self._make_fill(order, triggered_price, is_taker=is_taker, ts_event=bar.ts_close))
        return fills
