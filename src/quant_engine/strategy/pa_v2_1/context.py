"""L1: ChartContext — pure single-timeframe EMA20, gap-bar streaks, dual-tier swings, trendlines, TR & S/R."""

from collections import deque
from dataclasses import dataclass
from decimal import Decimal

from quant_engine.domain.models import Bar
from quant_engine.strategy.indicators import RollingATR, RollingEMA
from quant_engine.strategy.pa_v2_1.anatomy import BarAnatomy, BarFeatures
from quant_engine.strategy.pa_v2_1.config import PaV21Config

ZERO = Decimal("0")
ONE = Decimal("1")
TWO = Decimal("2")
THREE = Decimal("3")


@dataclass(frozen=True, slots=True)
class SwingPoint:
    """Lag-confirmed swing high or swing low (strictly anti-lookahead)."""

    bar_index: int
    ts_close: int
    price: Decimal
    is_high: bool
    is_major: bool


@dataclass(frozen=True, slots=True)
class TrendLine:
    """Linear trendline or channel line anchored by two lag-confirmed major swings."""

    idx1: int
    price1: Decimal
    idx2: int
    price2: Decimal
    slope: Decimal  # price change per bar

    def value_at(self, bar_index: int) -> Decimal:
        return self.price2 + self.slope * Decimal(bar_index - self.idx2)


@dataclass(frozen=True, slots=True)
class TradingRangeState:
    """Single-TF trading range box derived from overlap, flat EMA, and alternating extremes."""

    active: bool = False
    high: Decimal = ZERO
    low: Decimal = ZERO
    mid: Decimal = ZERO
    upper_third: Decimal = ZERO
    lower_third: Decimal = ZERO
    height_atr: Decimal = ZERO
    bars_in_range: int = 0

    @property
    def height(self) -> Decimal:
        return max(ZERO, self.high - self.low)


@dataclass(slots=True)
class KeyLevel:
    """Single-TF support/resistance price band from major swings or TR boundaries."""

    level_id: str
    price: Decimal
    low: Decimal
    high: Decimal
    is_resistance: bool
    touch_count: int = 1
    source: str = "MAJOR_SWING"


class ChartContext:
    """Incremental single-timeframe chart context (zero HTF data, bounded deques, Decimal precision)."""

    def __init__(self, symbol: str, cfg: PaV21Config) -> None:
        self.symbol = symbol
        self.cfg = cfg
        self.anatomy = BarAnatomy(cfg)
        self.ema20 = RollingEMA(cfg.ema_period)
        self.slow_ema: RollingEMA | None = RollingEMA(cfg.slow_ema_period) if cfg.slow_ema_period > 0 else None
        self.atr14 = RollingATR(cfg.atr_period)

        self.bars: deque[Bar] = deque(maxlen=200)
        self.features: deque[BarFeatures] = deque(maxlen=200)
        self._ema_history: deque[Decimal] = deque(maxlen=30)
        self._vol_history: deque[Decimal] = deque(maxlen=21)

        # Brooks 20-gap-bar tracking
        self.bull_ema_gap_count: int = 0
        self.bear_ema_gap_count: int = 0
        self.prev_bull_gap_streak: int = 0
        self.prev_bear_gap_streak: int = 0
        self.bars_since_bull_gap_streak: int = 999
        self.bars_since_bear_gap_streak: int = 999

        # Dual-tier lag-confirmed swings
        self.minor_highs: deque[SwingPoint] = deque(maxlen=20)
        self.minor_lows: deque[SwingPoint] = deque(maxlen=20)
        self.major_highs: deque[SwingPoint] = deque(maxlen=16)
        self.major_lows: deque[SwingPoint] = deque(maxlen=16)
        self.new_minor_high: SwingPoint | None = None
        self.new_minor_low: SwingPoint | None = None
        self.new_major_high: SwingPoint | None = None
        self.new_major_low: SwingPoint | None = None

        # Trendlines & channel lines
        self.bull_trendline: TrendLine | None = None
        self.bear_trendline: TrendLine | None = None
        self.bull_channel_line: TrendLine | None = None
        self.bear_channel_line: TrendLine | None = None
        self.bull_trendline_broken: bool = False
        self.bear_trendline_broken: bool = False
        self.bull_channel_overshoot: bool = False
        self.bear_channel_overshoot: bool = False

        # Trading range & S/R levels (prev_tr snapshots prior bar's TR strictly before current bar arrives)
        self.tr: TradingRangeState = TradingRangeState()
        self.prev_tr: TradingRangeState = TradingRangeState()
        self.key_levels: list[KeyLevel] = []
        self._tr_bars_counter: int = 0

    @property
    def current_bar_index(self) -> int:
        return self.features[-1].bar_index if self.features else -1

    @property
    def ema_value(self) -> Decimal | None:
        return self.ema20.value

    @property
    def slow_ema_value(self) -> Decimal | None:
        return self.slow_ema.value if self.slow_ema is not None else None

    @property
    def atr_value(self) -> Decimal | None:
        return self.atr14.value

    @property
    def ema_slope_atr(self) -> Decimal:
        """EMA20 slope per bar normalized by ATR14 over configurable lookback (default 10 bars)."""
        atr = self.atr14.value
        span = max(5, self.cfg.ema_slope_lookback)
        if atr is None or atr <= ZERO or len(self._ema_history) < (span + 1):
            return ZERO
        diff = self._ema_history[-1] - self._ema_history[-(span + 1)]
        return (diff / Decimal(span)) / atr

    @property
    def avg_recent_overlap(self) -> Decimal:
        if len(self.features) < 5:
            return ZERO
        recent = list(self.features)[-10:]
        return sum((f.overlap_prev for f in recent), ZERO) / Decimal(len(recent))

    @property
    def recent_volume_ratio(self) -> Decimal:
        """Causal ratio of current bar volume to mean volume of strictly prior closed bars (up to 20)."""
        if len(self._vol_history) < 6:
            return ONE
        prior = list(self._vol_history)[:-1]
        mean_vol = sum(prior, ZERO) / Decimal(len(prior))
        if mean_vol <= ZERO:
            return ONE
        return self._vol_history[-1] / mean_vol

    def on_bar(self, bar: Bar) -> BarFeatures:
        """Advance L0 + L1 state by one closed execution-TF bar."""
        # Snapshot previous bar's TR state before current bar enters (strictly anti-lookahead for TR_BREAKOUT)
        self.prev_tr = self.tr
        self.new_minor_high = None
        self.new_minor_low = None
        self.new_major_high = None
        self.new_major_low = None

        atr = self.atr14.update(bar)
        ema = self.ema20.update(bar.close)
        if self.slow_ema is not None:
            self.slow_ema.update(bar.close)
        if ema is not None:
            self._ema_history.append(ema)
        self._vol_history.append(bar.volume)

        feat = self.anatomy.analyze(bar, atr=atr, ema=ema)
        self.bars.append(bar)
        self.features.append(feat)

        # 1. Update EMA gap-bar counters (Brooks 20-gap-bar rule)
        self._update_ema_gap_counts(feat)

        # 2. Lag-confirmed dual-tier swing detection (strictly anti-lookahead)
        self._detect_swings(self.cfg.minor_swing_lr, is_major=False)
        self._detect_swings(self.cfg.major_swing_lr, is_major=True)

        # 3. Rebuild trendlines / channel lines & check breaks / overshoots
        self._update_trendlines(feat)

        # 4. Update Trading Range detection
        self._update_trading_range(feat, atr)

        # 5. Refresh single-TF S/R levels from major swings & TR edges
        self._update_key_levels(bar, atr)

        return feat

    def _update_ema_gap_counts(self, feat: BarFeatures) -> None:
        if feat.is_bull_gap_bar:
            self.bull_ema_gap_count += 1
        else:
            if self.bull_ema_gap_count >= self.cfg.ema_gap_streak_min:
                self.prev_bull_gap_streak = self.bull_ema_gap_count
                self.bars_since_bull_gap_streak = 0
            else:
                self.bars_since_bull_gap_streak = min(999, self.bars_since_bull_gap_streak + 1)
            self.bull_ema_gap_count = 0

        if feat.is_bear_gap_bar:
            self.bear_ema_gap_count += 1
        else:
            if self.bear_ema_gap_count >= self.cfg.ema_gap_streak_min:
                self.prev_bear_gap_streak = self.bear_ema_gap_count
                self.bars_since_bear_gap_streak = 0
            else:
                self.bars_since_bear_gap_streak = min(999, self.bars_since_bear_gap_streak + 1)
            self.bear_ema_gap_count = 0

    def _detect_swings(self, lr: int, is_major: bool) -> None:
        win_len = 2 * lr + 1
        if len(self.features) < win_len:
            return
        window = list(self.features)[-win_len:]
        pivot = window[lr]
        pb = pivot.bar

        is_sh = all(pb.high >= w.bar.high for i, w in enumerate(window) if i != lr) and any(
            pb.high > w.bar.high for i, w in enumerate(window) if i != lr
        )
        is_sl = all(pb.low <= w.bar.low for i, w in enumerate(window) if i != lr) and any(
            pb.low < w.bar.low for i, w in enumerate(window) if i != lr
        )

        if is_sh:
            sp = SwingPoint(pivot.bar_index, pb.ts_close, pb.high, is_high=True, is_major=is_major)
            if is_major:
                if not self.major_highs or self.major_highs[-1].bar_index != sp.bar_index:
                    self.major_highs.append(sp)
                    self.new_major_high = sp
            else:
                if not self.minor_highs or self.minor_highs[-1].bar_index != sp.bar_index:
                    self.minor_highs.append(sp)
                    self.new_minor_high = sp

        if is_sl:
            sp = SwingPoint(pivot.bar_index, pb.ts_close, pb.low, is_high=False, is_major=is_major)
            if is_major:
                if not self.major_lows or self.major_lows[-1].bar_index != sp.bar_index:
                    self.major_lows.append(sp)
                    self.new_major_low = sp
            else:
                if not self.minor_lows or self.minor_lows[-1].bar_index != sp.bar_index:
                    self.minor_lows.append(sp)
                    self.new_minor_low = sp

    @staticmethod
    def _build_line(p1: SwingPoint, p2: SwingPoint) -> TrendLine | None:
        dx = p2.bar_index - p1.bar_index
        if dx <= 0:
            return None
        slope = (p2.price - p1.price) / Decimal(dx)
        return TrendLine(p1.bar_index, p1.price, p2.bar_index, p2.price, slope)

    def _update_trendlines(self, feat: BarFeatures) -> None:
        idx = feat.bar_index
        bar = feat.bar

        # Bull trendline from last 2 ascending major lows; bull channel line from last 2 ascending major highs
        if len(self.major_lows) >= 2 and self.major_lows[-1].price > self.major_lows[-2].price:
            self.bull_trendline = self._build_line(self.major_lows[-2], self.major_lows[-1])
        if len(self.major_highs) >= 2 and self.major_highs[-1].price > self.major_highs[-2].price:
            self.bull_channel_line = self._build_line(self.major_highs[-2], self.major_highs[-1])

        # Bear trendline from last 2 descending major highs; bear channel line from last 2 descending major lows
        if len(self.major_highs) >= 2 and self.major_highs[-1].price < self.major_highs[-2].price:
            self.bear_trendline = self._build_line(self.major_highs[-2], self.major_highs[-1])
        if len(self.major_lows) >= 2 and self.major_lows[-1].price < self.major_lows[-2].price:
            self.bear_channel_line = self._build_line(self.major_lows[-2], self.major_lows[-1])

        self.bull_trendline_broken = (
            self.bull_trendline is not None and bar.close < self.bull_trendline.value_at(idx)
        )
        self.bear_trendline_broken = (
            self.bear_trendline is not None and bar.close > self.bear_trendline.value_at(idx)
        )
        self.bull_channel_overshoot = (
            self.bull_channel_line is not None and bar.high > self.bull_channel_line.value_at(idx)
        )
        self.bear_channel_overshoot = (
            self.bear_channel_line is not None and bar.low < self.bear_channel_line.value_at(idx)
        )

    def _update_trading_range(self, feat: BarFeatures, atr: Decimal | None) -> None:
        lookback = self.cfg.tr_lookback
        if atr is None or atr <= ZERO or len(self.features) < lookback:
            self.tr = TradingRangeState(active=False)
            self._tr_bars_counter = 0
            return

        window = list(self.features)[-lookback:]
        box_high = max(f.bar.high for f in window)
        box_low = min(f.bar.low for f in window)
        height = box_high - box_low
        height_atr = height / atr if atr > ZERO else ZERO
        avg_ov = sum((f.overlap_prev for f in window), ZERO) / Decimal(len(window))
        flat_ema = abs(self.ema_slope_atr) <= self.cfg.tr_ema_slope_max_atr

        # Check alternating direction (net displacement small relative to box height)
        net_move = abs(window[-1].bar.close - window[0].bar.open)
        contained = height > ZERO and (net_move / height) <= Decimal("0.55")

        # Require genuine two-sided EMA crossings (bars closing both above and below EMA20)
        ema_now = self.ema20.value
        ema_crossings = 0
        if ema_now is not None:
            prev_above: bool | None = None
            for f in window:
                cur_above = f.bar.close >= ema_now
                if prev_above is not None and cur_above != prev_above:
                    ema_crossings += 1
                prev_above = cur_above

        is_tr = (
            avg_ov >= self.cfg.tr_overlap_threshold
            and flat_ema
            and contained
            and ema_crossings >= 2
            and Decimal("1.5") <= height_atr <= Decimal("12.0")
        )
        if is_tr:
            self._tr_bars_counter += 1
            mid = (box_high + box_low) / TWO
            third = height / THREE
            self.tr = TradingRangeState(
                active=True,
                high=box_high,
                low=box_low,
                mid=mid,
                upper_third=box_high - third,
                lower_third=box_low + third,
                height_atr=height_atr,
                bars_in_range=self._tr_bars_counter,
            )
        else:
            self._tr_bars_counter = 0
            self.tr = TradingRangeState(
                active=False,
                high=box_high,
                low=box_low,
                mid=(box_high + box_low) / TWO,
                upper_third=box_high - (height / THREE),
                lower_third=box_low + (height / THREE),
                height_atr=height_atr,
                bars_in_range=0,
            )

    def _update_key_levels(self, bar: Bar, atr: Decimal | None) -> None:
        if atr is None or atr <= ZERO:
            return
        band = atr * Decimal("0.22")

        def _add_or_merge(price: Decimal, is_res: bool, source: str) -> None:
            low = price - band
            high = price + band
            for lvl in self.key_levels:
                if lvl.is_resistance == is_res and lvl.low <= high and low <= lvl.high:
                    lvl.touch_count += 1
                    lvl.low = min(lvl.low, low)
                    lvl.high = max(lvl.high, high)
                    lvl.price = (lvl.low + lvl.high) / TWO
                    return
            self.key_levels.append(
                KeyLevel(
                    level_id=f"{source}_{len(self.key_levels) + 1}",
                    price=price,
                    low=low,
                    high=high,
                    is_resistance=is_res,
                    touch_count=1,
                    source=source,
                )
            )

        if self.new_major_high is not None:
            _add_or_merge(self.new_major_high.price, is_res=True, source="MAJOR_SWING_HIGH")
        if self.new_major_low is not None:
            _add_or_merge(self.new_major_low.price, is_res=False, source="MAJOR_SWING_LOW")

        # Keep bounded most recent/relevant levels
        if len(self.key_levels) > 16:
            self.key_levels = self.key_levels[-16:]
