"""Domain enumerations for market data, PA regimes, orders, and position states."""

from enum import StrEnum


class Timeframe(StrEnum):
    M5 = "5m"
    H1 = "1h"

    @property
    def interval_ms(self) -> int:
        if self is Timeframe.M5:
            return 5 * 60 * 1000
        if self is Timeframe.H1:
            return 60 * 60 * 1000
        raise ValueError(f"Unsupported timeframe: {self}")


class Side(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"

    @property
    def opposite(self) -> "Side":
        return Side.SHORT if self is Side.LONG else Side.LONG


class OrderType(StrEnum):
    MARKET = "MARKET"
    STOP_MARKET = "STOP_MARKET"
    LIMIT = "LIMIT"


class OrderPurpose(StrEnum):
    ENTRY = "ENTRY"
    INITIAL_SL = "INITIAL_SL"
    TRAIL_SL = "TRAIL_SL"
    LIMIT_TP = "LIMIT_TP"
    CLOSE = "CLOSE"


class OrderStatus(StrEnum):
    NEW = "NEW"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"


class PositionState(StrEnum):
    IDLE = "IDLE"
    PENDING_ENTRY = "PENDING_ENTRY"
    OPEN_INITIAL = "OPEN_INITIAL"
    OPEN_TRAILING = "OPEN_TRAILING"
    CLOSING = "CLOSING"
    CLOSED = "CLOSED"


class MarketRegime(StrEnum):
    BREAKOUT_AIL = "BREAKOUT_AIL"
    TREND_PULLBACK = "TREND_PULLBACK"
    RANGE_SWEEP = "RANGE_SWEEP"
    BARBWIRE_NO_TRADE = "BARBWIRE_NO_TRADE"


class ExitMode(StrEnum):
    FIXED_LIMIT_TP = "FIXED_LIMIT_TP"
    TARGET_THEN_TRAIL = "TARGET_THEN_TRAIL"


class CloseReason(StrEnum):
    INITIAL_SL = "INITIAL_SL"
    LIMIT_TP = "LIMIT_TP"
    TRAILING_SL = "TRAILING_SL"
    PREMISE_INVALID = "PREMISE_INVALID"
    TIME_STOP = "TIME_STOP"
    RISK_KILL = "RISK_KILL"
    MANUAL = "MANUAL"


class ZoneKind(StrEnum):
    SWING = "SWING"
    SESSION = "SESSION"
    VOLUME = "VOLUME"
    MANUAL = "MANUAL"


class ZoneRole(StrEnum):
    SUPPORT = "SUPPORT"
    RESISTANCE = "RESISTANCE"
    FLIPPED_SUPPORT = "FLIPPED_SUPPORT"
    FLIPPED_RESISTANCE = "FLIPPED_RESISTANCE"


class SignalSource(StrEnum):
    PYTHON_PA = "PYTHON_PA"
    TV_WEBHOOK = "TV_WEBHOOK"


class RiskDecision(StrEnum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class EnvMode(StrEnum):
    """Execution environment category used to isolate backtest, demo, and live data."""

    BACKTEST = "BACKTEST"
    DEMO = "DEMO"
    MAINNET = "MAINNET"
