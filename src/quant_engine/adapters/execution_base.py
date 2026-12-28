"""Abstract ExecutionAdapter contract and normalized exchange ledger snapshots."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal

from quant_engine.domain.enums import OrderType, Side
from quant_engine.domain.models import OrderSpec


@dataclass(frozen=True, slots=True)
class ExchangePosition:
    """Normalized open position reported by the exchange ledger."""

    symbol: str
    side: Side
    quantity: Decimal
    entry_price: Decimal
    unrealized_pnl: Decimal = Decimal("0")
    leverage: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ExchangeOrder:
    """Normalized active order reported by the exchange ledger."""

    symbol: str
    client_order_id: str
    exchange_order_id: str
    side: Side
    order_type: OrderType
    quantity: Decimal
    price: Decimal | None = None
    stop_price: Decimal | None = None
    reduce_only: bool = False
    status: str = "NEW"
    update_time_ms: int = 0


@dataclass(frozen=True, slots=True)
class ExchangeTrade:
    """Normalized historical user trade fill from exchange ledger."""

    symbol: str
    exchange_order_id: str
    side: Side
    price: Decimal
    quantity: Decimal
    fee: Decimal
    fee_asset: str
    ts_event: int


class ExecutionAdapter(ABC):
    """Port interface for live/demo exchange execution (replaceable by NautilusTrader)."""

    @abstractmethod
    def place_order(self, order: OrderSpec) -> str:
        """Submit order and return exchange_order_id."""

    @abstractmethod
    def cancel_order(self, symbol: str, client_order_id: str) -> None:
        """Cancel an open order by client_order_id."""

    @abstractmethod
    def get_positions(self) -> list[ExchangePosition]:
        """Fetch all non-zero open positions from exchange."""

    @abstractmethod
    def get_open_orders(self, symbol: str | None = None) -> list[ExchangeOrder]:
        """Fetch active resting/conditional orders from exchange."""

    @abstractmethod
    def get_user_trades(self, symbol: str, start_time_ms: int | None = None) -> list[ExchangeTrade]:
        """Fetch recent trade fills for offline reconciliation."""

    @abstractmethod
    def get_account_equity(self) -> Decimal:
        """Fetch total wallet/margin equity in USDT."""

    def set_leverage(self, symbol: str, leverage: int) -> int | None:
        """Configure target leverage on the exchange (no-op by default for paper/mock adapters)."""
        return None
