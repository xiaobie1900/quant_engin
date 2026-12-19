"""Domain enumerations for market data, PA regimes, orders, and position states."""

from enum import StrEnum


class Timeframe(StrEnum):
    M1 = "1m"
    M3 = "3m"
    M5 = "5m"
    M15 = "15m"
    M30 = "30m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1d"

    @property
    def interval_ms(self) -> int:
        _ms_map = {
            Timeframe.M1: 60 * 1000,
            Timeframe.M3: 3 * 60 * 1000,
            Timeframe.M5: 5 * 60 * 1000,
            Timeframe.M15: 15 * 60 * 1000,
            Timeframe.M30: 30 * 60 * 1000,
            Timeframe.H1: 60 * 60 * 1000,
            Timeframe.H4: 4 * 60 * 60 * 1000,
            Timeframe.D1: 24 * 60 * 60 * 1000,
        }
        if self in _ms_map:
            return _ms_map[self]
        raise ValueError(f"Unsupported timeframe: {self}")


class AssetClass(StrEnum):
    """Cross-asset classification for 3-layer parameter inheritance."""

    CRYPTO_PERP = "CRYPTO_PERP"
    CRYPTO_EVENT = "CRYPTO_EVENT"
    US_EQUITY = "US_EQUITY"
    PRECIOUS_METAL = "PRECIOUS_METAL"
    ENERGY_FUTURES = "ENERGY_FUTURES"
    CN_A_SHARE = "CN_A_SHARE"


class SessionCalendar(StrEnum):
    """Trading session calendar identifier (Phase 3 cross-market readiness)."""

    CRYPTO_24X7 = "CRYPTO_24X7"
    US_RTH = "US_RTH"
    COMEX_GLOBEX = "COMEX_GLOBEX"
    CN_A_SHARE = "CN_A_SHARE"


class StructureState(StrEnum):
    """Objective HTF market structure state derived from lag-confirmed swings."""

    BULL_STRUCTURE = "BULL_STRUCTURE"
    BEAR_STRUCTURE = "BEAR_STRUCTURE"
    TRANSITION_CHOCH = "TRANSITION_CHOCH"
    RANGE_BOUND = "RANGE_BOUND"


class MarketCycle(StrEnum):
    """Al Brooks 4-state market cycle classification."""

    STRONG_TREND = "STRONG_TREND"
    BROAD_CHANNEL = "BROAD_CHANNEL"
    TRADING_RANGE = "TRADING_RANGE"
    CHOP_BARBWIRE = "CHOP_BARBWIRE"


class SetupType(StrEnum):
    """Pluggable PA_V2 setup detectors."""

    H2_L2_PULLBACK = "H2_L2_PULLBACK"
    BO_RETEST_FLIP = "BO_RETEST_FLIP"
    FAILED_BO_SWEEP = "FAILED_BO_SWEEP"
    MTR_REVERSAL = "MTR_REVERSAL"


class TrailMode(StrEnum):
    """Stop-loss trailing algorithm used by PositionManager."""

    BAR_EXTREME = "BAR_EXTREME"
    STRUCTURE_SWING = "STRUCTURE_SWING"


class DataSliceMode(StrEnum):
    """Dataset curation mode for automated evolution."""

    RECENT_ADAPTIVE = "RECENT_ADAPTIVE"
    REGIME_BALANCED = "REGIME_BALANCED"
    CUSTOM_SLICE = "CUSTOM_SLICE"


class RegimeLabel(StrEnum):
    """Rolling-window market regime tag for historical dataset curation."""

    TREND_UP = "TREND_UP"
    TREND_DOWN = "TREND_DOWN"
    HIGH_VOL_RANGE = "HIGH_VOL_RANGE"
    LOW_VOL_CHOP = "LOW_VOL_CHOP"


class DriftSeverity(StrEnum):
    """Strategy health & drift monitor alert level."""

    GREEN = "GREEN"
    YELLOW = "YELLOW"
    RED = "RED"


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
    PARTIAL_THEN_TRAIL = "PARTIAL_THEN_TRAIL"
    STRUCTURE_TRAIL = "STRUCTURE_TRAIL"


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
