"""L3: BarCounter — Al Brooks H1/H2/H3 & L1/L2/L3 pullback bar counting and push counting."""

from dataclasses import dataclass
from decimal import Decimal

from quant_engine.strategy.pa_v2_1.anatomy import BarFeatures
from quant_engine.strategy.pa_v2_1.context import ChartContext

ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class BarCountState:
    """Current H/L pullback count and multi-push impulse count."""

    h_count: int  # 0, 1, 2, 3...
    l_count: int  # 0, 1, 2, 3...
    h_triggered_now: bool  # Current bar just incremented h_count
    l_triggered_now: bool  # Current bar just incremented l_count
    pullback_bull_legs: int
    pullback_bear_legs: int
    bull_push_count: int  # Consecutive rising swing highs (for bull wedge = 3)
    bear_push_count: int  # Consecutive falling swing lows (for bear wedge = 3)
    h2_setup_armed: bool = False  # H1 done + 2nd leg pullback ready -> signal bar high + 1 tick is H2 entry
    l2_setup_armed: bool = False  # L1 done + 2nd leg pullback ready -> signal bar low - 1 tick is L2 entry


class BarCounter:
    """Strictly tracks Brooks H1/H2/H3 and L1/L2/L3 counts and 3-push wedge impulses."""

    def __init__(self) -> None:
        self.h_count: int = 0
        self.l_count: int = 0
        self._in_bull_pb: bool = False
        self._in_bear_pb: bool = False
        self._bull_pb_ready: bool = False  # Saw a down/pause bar before next H break
        self._bear_pb_ready: bool = False  # Saw an up/pause bar before next L break
        self._impulse_high: Decimal = ZERO
        self._impulse_low: Decimal = ZERO
        self._bull_pb_legs: int = 0
        self._bear_pb_legs: int = 0
        self._prev_feat: BarFeatures | None = None

    def update(self, feat: BarFeatures, ctx: ChartContext) -> BarCountState:
        """Advance H/L bar counts and push counts on a newly closed bar."""
        bar = feat.bar
        h_triggered = False
        l_triggered = False

        if self._prev_feat is None:
            self._impulse_high = bar.high
            self._impulse_low = bar.low
            self._prev_feat = feat
            return BarCountState(0, 0, False, False, 0, 0, 0, 0)

        prev = self._prev_feat.bar

        # --- Bull pullback H1/H2/H3 counting ---
        if bar.high > self._impulse_high:
            # New impulse high resets bull pullback count
            self._impulse_high = bar.high
            self.h_count = 0
            self._in_bull_pb = False
            self._bull_pb_ready = False
            self._bull_pb_legs = 0
        else:
            # Below impulse high -> pullback active
            if bar.low < prev.low or bar.is_bearish or bar.high <= prev.high:
                if not self._in_bull_pb:
                    self._in_bull_pb = True
                if not self._bull_pb_ready and (bar.low < prev.low or bar.is_bearish):
                    self._bull_pb_ready = True
                    self._bull_pb_legs += 1
            if self._in_bull_pb and self._bull_pb_ready and bar.high > prev.high:
                self.h_count += 1
                h_triggered = True
                self._bull_pb_ready = False

        # --- Bear pullback L1/L2/L3 counting (exact mirror) ---
        if self._impulse_low == ZERO or bar.low < self._impulse_low:
            # New impulse low resets bear pullback count
            self._impulse_low = bar.low
            self.l_count = 0
            self._in_bear_pb = False
            self._bear_pb_ready = False
            self._bear_pb_legs = 0
        else:
            if bar.high > prev.high or bar.is_bullish or bar.low >= prev.low:
                if not self._in_bear_pb:
                    self._in_bear_pb = True
                if not self._bear_pb_ready and (bar.high > prev.high or bar.is_bullish):
                    self._bear_pb_ready = True
                    self._bear_pb_legs += 1
            if self._in_bear_pb and self._bear_pb_ready and bar.low < prev.low:
                self.l_count += 1
                l_triggered = True
                self._bear_pb_ready = False

        # --- Push counts from confirmed swings (for 3-push wedges) ---
        bull_pushes = self._count_rising_swings(ctx.minor_highs)
        bear_pushes = self._count_falling_swings(ctx.minor_lows)

        # Classic Brooks H2/L2 signal-bar arming: 1st leg done (h_count==1) & 2nd leg pullback active
        h2_armed = self._in_bull_pb and self.h_count == 1 and self._bull_pb_ready
        l2_armed = self._in_bear_pb and self.l_count == 1 and self._bear_pb_ready

        self._prev_feat = feat
        return BarCountState(
            h_count=self.h_count,
            l_count=self.l_count,
            h_triggered_now=h_triggered,
            l_triggered_now=l_triggered,
            pullback_bull_legs=self._bull_pb_legs,
            pullback_bear_legs=self._bear_pb_legs,
            bull_push_count=bull_pushes,
            bear_push_count=bear_pushes,
            h2_setup_armed=h2_armed,
            l2_setup_armed=l2_armed,
        )

    @staticmethod
    def _count_rising_swings(swings) -> int:
        if not swings:
            return 0
        pts = list(swings)
        count = 1
        for i in range(len(pts) - 1, 0, -1):
            if pts[i].price > pts[i - 1].price:
                count += 1
            else:
                break
        return count

    @staticmethod
    def _count_falling_swings(swings) -> int:
        if not swings:
            return 0
        pts = list(swings)
        count = 1
        for i in range(len(pts) - 1, 0, -1):
            if pts[i].price < pts[i - 1].price:
                count += 1
            else:
                break
        return count
