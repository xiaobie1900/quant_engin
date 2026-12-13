"""L1 Market Structure Tracker (BOS/CHoCH) and Al Brooks 4-State Market Cycle Classifier."""

from collections import deque
from dataclasses import dataclass
from decimal import Decimal

from quant_engine.domain.enums import MarketCycle, Side, StructureState
from quant_engine.domain.models import Bar

ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class SwingPoint:
    """Lag-confirmed swing high or swing low on a context or execution timeframe."""

    price: Decimal
    ts_open: int
    ts_confirmed: int
    is_high: bool


class StructureTracker:
    """Tracks lag-confirmed swing highs/lows and classifies BOS / CHoCH / StructureState.

    Anti-lookahead invariant: a pivot at index ``mid`` is only confirmed once ``left_right``
    subsequent closed bars have completed.
    """

    def __init__(self, left_right: int = 2, max_swings: int = 12) -> None:
        self.left_right = left_right
        self._window: deque[Bar] = deque(maxlen=left_right * 2 + 1)
        self.swing_highs: deque[SwingPoint] = deque(maxlen=max_swings)
        self.swing_lows: deque[SwingPoint] = deque(maxlen=max_swings)
        self.state: StructureState = StructureState.RANGE_BOUND
        self.trend_bias: Side | None = None
        self.last_event: str = "INIT"  # BOS_UP | BOS_DOWN | CHOCH_UP | CHOCH_DOWN | RANGE

    @property
    def last_swing_high(self) -> SwingPoint | None:
        return self.swing_highs[-1] if self.swing_highs else None

    @property
    def last_swing_low(self) -> SwingPoint | None:
        return self.swing_lows[-1] if self.swing_lows else None

    @property
    def range_high(self) -> Decimal | None:
        if not self.swing_highs:
            return None
        recent = list(self.swing_highs)[-3:]
        return max(s.price for s in recent)

    @property
    def range_low(self) -> Decimal | None:
        if not self.swing_lows:
            return None
        recent = list(self.swing_lows)[-3:]
        return min(s.price for s in recent)

    def on_bar(self, bar: Bar) -> tuple[SwingPoint | None, SwingPoint | None]:
        """Consume a closed bar; return any newly confirmed (swing_high, swing_low)."""
        self._window.append(bar)
        new_high: SwingPoint | None = None
        new_low: SwingPoint | None = None

        if len(self._window) == self.left_right * 2 + 1:
            mid = self.left_right
            pivot = self._window[mid]
            if all(pivot.high > b.high for i, b in enumerate(self._window) if i != mid):
                new_high = SwingPoint(
                    price=pivot.high,
                    ts_open=pivot.ts_open,
                    ts_confirmed=bar.ts_close,
                    is_high=True,
                )
                self.swing_highs.append(new_high)
            if all(pivot.low < b.low for i, b in enumerate(self._window) if i != mid):
                new_low = SwingPoint(
                    price=pivot.low,
                    ts_open=pivot.ts_open,
                    ts_confirmed=bar.ts_close,
                    is_high=False,
                )
                self.swing_lows.append(new_low)

        self._update_structure(bar)
        return new_high, new_low

    def _update_structure(self, bar: Bar) -> None:
        last_sh = self.last_swing_high
        last_sl = self.last_swing_low

        # 1. Price close breaks prior swing high/low -> BOS or CHoCH
        if last_sh is not None and bar.close > last_sh.price:
            if self.state is StructureState.BEAR_STRUCTURE:
                self.state = StructureState.TRANSITION_CHOCH
                self.trend_bias = Side.LONG
                self.last_event = "CHOCH_UP"
            else:
                self.state = StructureState.BULL_STRUCTURE
                self.trend_bias = Side.LONG
                self.last_event = "BOS_UP"
            return

        if last_sl is not None and bar.close < last_sl.price:
            if self.state is StructureState.BULL_STRUCTURE:
                self.state = StructureState.TRANSITION_CHOCH
                self.trend_bias = Side.SHORT
                self.last_event = "CHOCH_DOWN"
            else:
                self.state = StructureState.BEAR_STRUCTURE
                self.trend_bias = Side.SHORT
                self.last_event = "BOS_DOWN"
            return

        # 2. Classic HH+HL / LH+LL progression when at least 2 swings of each side exist
        if len(self.swing_highs) >= 2 and len(self.swing_lows) >= 2:
            sh_prev, sh_curr = self.swing_highs[-2], self.swing_highs[-1]
            sl_prev, sl_curr = self.swing_lows[-2], self.swing_lows[-1]

            if sh_curr.price > sh_prev.price and sl_curr.price > sl_prev.price:
                self.state = StructureState.BULL_STRUCTURE
                self.trend_bias = Side.LONG
                self.last_event = "HH_HL"
            elif sh_curr.price < sh_prev.price and sl_curr.price < sl_prev.price:
                self.state = StructureState.BEAR_STRUCTURE
                self.trend_bias = Side.SHORT
                self.last_event = "LH_LL"
            elif self.state not in (StructureState.TRANSITION_CHOCH,):
                self.state = StructureState.RANGE_BOUND
                self.trend_bias = None
                self.last_event = "RANGE"


class MarketCycleClassifier:
    """Classifies Al Brooks 4-state market cycle primarily on ExecTF (Trade the chart in front of you)."""

    @staticmethod
    def _overlap_ratio(bars: list[Bar]) -> Decimal:
        """Compute average pairwise overlap ratio across consecutive bars (0=no overlap, 1=full)."""
        if len(bars) < 2:
            return ZERO
        ratios: list[Decimal] = []
        for prev, curr in zip(bars[:-1], bars[1:]):
            overlap = min(prev.high, curr.high) - max(prev.low, curr.low)
            denom = max(prev.range, curr.range)
            if denom <= ZERO or overlap <= ZERO:
                ratios.append(ZERO)
            else:
                ratios.append(min(Decimal("1"), overlap / denom))
        return sum(ratios, ZERO) / Decimal(len(ratios))

    def classify(
        self,
        exec_bars: list[Bar],
        exec_structure: StructureTracker,
        ema_exec: Decimal | None,
        prev_ema_exec: Decimal | None,
        atr_exec: Decimal | None,
    ) -> MarketCycle:
        # 1. Barbwire / low-vol chop check on execution timeframe (hard no-trade)
        if len(exec_bars) >= 5 and atr_exec is not None and atr_exec > ZERO:
            recent_exec = exec_bars[-5:]
            span = max(b.high for b in recent_exec) - min(b.low for b in recent_exec)
            doji_cnt = sum(
                1 for b in recent_exec if b.range > ZERO and (b.body / b.range) < Decimal("0.28")
            )
            overlap_exec = self._overlap_ratio(recent_exec)
            if span < atr_exec * Decimal("2.1") and (doji_cnt >= 3 or overlap_exec >= Decimal("0.72")):
                return MarketCycle.CHOP_BARBWIRE

        if not exec_bars or ema_exec is None or atr_exec is None or atr_exec <= ZERO:
            return MarketCycle.TRADING_RANGE

        last_exec = exec_bars[-1]
        dist_from_ema = abs(last_exec.close - ema_exec) / atr_exec
        ema_slope = (
            abs(ema_exec - prev_ema_exec) / atr_exec
            if prev_ema_exec is not None and atr_exec > ZERO
            else ZERO
        )
        exec_overlap = self._overlap_ratio(exec_bars[-5:]) if len(exec_bars) >= 5 else Decimal("0.5")

        # 2. Strong Trend (Tight Channel / Breakout) on ExecTF
        if exec_structure.state in (StructureState.BULL_STRUCTURE, StructureState.BEAR_STRUCTURE):
            if dist_from_ema >= Decimal("0.65") and ema_slope >= Decimal("0.08") and exec_overlap < Decimal("0.55"):
                return MarketCycle.STRONG_TREND
            return MarketCycle.BROAD_CHANNEL

        # 3. Transition CHoCH behaves like a broad channel or range edge
        if exec_structure.state is StructureState.TRANSITION_CHOCH:
            if dist_from_ema >= Decimal("0.50"):
                return MarketCycle.BROAD_CHANNEL
            return MarketCycle.TRADING_RANGE

        # 4. Range bound, unless ExecTF EMA displacement is very strong
        if dist_from_ema >= Decimal("1.10") and ema_slope >= Decimal("0.12") and exec_overlap < Decimal("0.45"):
            return MarketCycle.STRONG_TREND

        return MarketCycle.TRADING_RANGE
