"""L0: BarAnatomy — single-pass immutable candlestick feature extraction (Decimal precision)."""

from dataclasses import dataclass
from decimal import Decimal

from quant_engine.domain.models import Bar
from quant_engine.strategy.pa_v2_1.config import PaV21Config

ZERO = Decimal("0")
ONE = Decimal("1")
HALF = Decimal("0.5")


@dataclass(frozen=True, slots=True)
class BarFeatures:
    """Immutable L0 bar anatomy consumed read-only by L1~L6 without redundant recomputation."""

    bar: Bar
    bar_index: int
    range_val: Decimal
    body_val: Decimal
    body_ratio: Decimal
    clv: Decimal  # Close Location Value in [0, 1] (1 = close at high, 0 = close at low)
    upper_wick_ratio: Decimal
    lower_wick_ratio: Decimal
    atr_ratio: Decimal
    overlap_prev: Decimal
    is_bull: bool
    is_bear: bool
    is_bull_trend_bar: bool
    is_bear_trend_bar: bool
    is_doji: bool
    is_inside: bool
    is_outside: bool
    is_ii: bool
    is_ioi: bool
    is_bull_gap_bar: bool  # Entire bar strictly above EMA20
    is_bear_gap_bar: bool  # Entire bar strictly below EMA20
    is_climax: bool
    is_too_small: bool

    @property
    def is_trend_bar(self) -> bool:
        return self.is_bull_trend_bar or self.is_bear_trend_bar


class BarAnatomy:
    """Computes immutable BarFeatures incrementally from each closed bar."""

    def __init__(self, cfg: PaV21Config) -> None:
        self._cfg = cfg
        self._prev: BarFeatures | None = None
        self._prev2: BarFeatures | None = None
        self._index: int = -1

    def analyze(self, bar: Bar, atr: Decimal | None, ema: Decimal | None) -> BarFeatures:
        """Produce immutable BarFeatures for a newly closed execution-TF bar."""
        self._index += 1
        rng = bar.high - bar.low
        body = abs(bar.close - bar.open)

        if rng > ZERO:
            body_ratio = body / rng
            clv = (bar.close - bar.low) / rng
            upper_wick = bar.high - max(bar.open, bar.close)
            lower_wick = min(bar.open, bar.close) - bar.low
            upper_wick_ratio = upper_wick / rng
            lower_wick_ratio = lower_wick / rng
        else:
            body_ratio = ZERO
            clv = HALF
            upper_wick_ratio = ZERO
            lower_wick_ratio = ZERO

        atr_ratio = (rng / atr) if (atr is not None and atr > ZERO) else ONE

        # Overlap ratio relative to the smaller of the two bar ranges
        overlap_prev = ZERO
        is_inside = False
        is_outside = False
        if self._prev is not None:
            pb = self._prev.bar
            ov_high = min(bar.high, pb.high)
            ov_low = max(bar.low, pb.low)
            ov_len = max(ZERO, ov_high - ov_low)
            denom = min(rng, self._prev.range_val)
            if denom > ZERO:
                overlap_prev = min(ONE, ov_len / denom)
            elif rng == ZERO and self._prev.range_val == ZERO and bar.close == pb.close:
                overlap_prev = ONE

            is_inside = bar.high <= pb.high and bar.low >= pb.low
            is_outside = (
                bar.high >= pb.high
                and bar.low <= pb.low
                and (bar.high > pb.high or bar.low < pb.low)
            )

        is_ii = is_inside and (self._prev is not None and self._prev.is_inside)
        is_ioi = (
            is_inside
            and (self._prev is not None and self._prev.is_outside)
            and (self._prev2 is not None and self._prev2.is_inside)
        )

        is_bull = bar.close > bar.open
        is_bear = bar.close < bar.open
        bear_clv_max = ONE - self._cfg.trend_bar_clv_min

        is_bull_trend_bar = (
            is_bull
            and body_ratio >= self._cfg.trend_bar_body_ratio
            and clv >= self._cfg.trend_bar_clv_min
        )
        is_bear_trend_bar = (
            is_bear
            and body_ratio >= self._cfg.trend_bar_body_ratio
            and clv <= bear_clv_max
        )
        is_doji = body_ratio <= self._cfg.doji_body_ratio

        # Brooks EMA gap bar: entire bar does not touch EMA20
        is_bull_gap_bar = ema is not None and bar.low > ema
        is_bear_gap_bar = ema is not None and bar.high < ema

        is_climax = atr_ratio >= self._cfg.climax_bar_atr
        is_too_small = atr_ratio < self._cfg.min_bar_atr

        feat = BarFeatures(
            bar=bar,
            bar_index=self._index,
            range_val=rng,
            body_val=body,
            body_ratio=body_ratio,
            clv=clv,
            upper_wick_ratio=upper_wick_ratio,
            lower_wick_ratio=lower_wick_ratio,
            atr_ratio=atr_ratio,
            overlap_prev=overlap_prev,
            is_bull=is_bull,
            is_bear=is_bear,
            is_bull_trend_bar=is_bull_trend_bar,
            is_bear_trend_bar=is_bear_trend_bar,
            is_doji=is_doji,
            is_inside=is_inside,
            is_outside=is_outside,
            is_ii=is_ii,
            is_ioi=is_ioi,
            is_bull_gap_bar=is_bull_gap_bar,
            is_bear_gap_bar=is_bear_gap_bar,
            is_climax=is_climax,
            is_too_small=is_too_small,
        )
        self._prev2 = self._prev
        self._prev = feat
        return feat
