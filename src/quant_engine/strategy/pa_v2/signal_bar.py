"""L3 Signal Bar Quality Scorer (CLV, body/wick strength, noise & climax guards)."""

from dataclasses import dataclass
from decimal import Decimal

from quant_engine.domain.enums import Side
from quant_engine.domain.models import Bar

ZERO = Decimal("0")
ONE = Decimal("1")


@dataclass(frozen=True, slots=True)
class SignalBarScore:
    """Structured quality assessment of a candidate execution-TF signal bar."""

    passed: bool
    score: Decimal
    clv: Decimal
    body_ratio: Decimal
    reject_wick_ratio: Decimal
    atr_ratio: Decimal
    is_trend_bar: bool
    is_pin_bar: bool
    reject_reason: str = ""


class SignalBarScorer:
    """Scores an execution-TF bar against Al Brooks signal-bar quality criteria."""

    def __init__(
        self,
        min_clv: Decimal = Decimal("0.60"),
        min_body_ratio: Decimal = Decimal("0.50"),
        min_wick_ratio: Decimal = Decimal("0.45"),
        min_bar_atr: Decimal = Decimal("0.35"),
        max_bar_atr: Decimal = Decimal("2.40"),
    ) -> None:
        self.min_clv = min_clv
        self.min_body_ratio = min_body_ratio
        self.min_wick_ratio = min_wick_ratio
        self.min_bar_atr = min_bar_atr
        self.max_bar_atr = max_bar_atr

    def score(self, bar: Bar, side: Side, atr: Decimal | None) -> SignalBarScore:
        if bar.range <= ZERO or atr is None or atr <= ZERO:
            return SignalBarScore(
                passed=False,
                score=ZERO,
                clv=ZERO,
                body_ratio=ZERO,
                reject_wick_ratio=ZERO,
                atr_ratio=ZERO,
                is_trend_bar=False,
                is_pin_bar=False,
                reject_reason="ZERO_RANGE_OR_ATR",
            )

        atr_ratio = bar.range / atr
        body_ratio = bar.body / bar.range

        if side is Side.LONG:
            clv = (bar.close - bar.low) / bar.range
            reject_wick = min(bar.open, bar.close) - bar.low
            dir_ok = bar.close >= bar.open or (clv >= Decimal("0.70") and reject_wick / bar.range >= self.min_wick_ratio)
        else:
            clv = (bar.high - bar.close) / bar.range
            reject_wick = bar.high - max(bar.open, bar.close)
            dir_ok = bar.close <= bar.open or (clv >= Decimal("0.70") and reject_wick / bar.range >= self.min_wick_ratio)

        reject_wick_ratio = max(ZERO, reject_wick / bar.range)
        is_trend_bar = body_ratio >= self.min_body_ratio and (
            (side is Side.LONG and bar.is_bullish) or (side is Side.SHORT and bar.is_bearish)
        )
        is_pin_bar = reject_wick_ratio >= self.min_wick_ratio and clv >= self.min_clv

        # Hard gates
        if atr_ratio < self.min_bar_atr:
            return SignalBarScore(
                False, ZERO, clv, body_ratio, reject_wick_ratio, atr_ratio, is_trend_bar, is_pin_bar, "BAR_TOO_SMALL_NOISE"
            )
        if atr_ratio > self.max_bar_atr:
            return SignalBarScore(
                False, ZERO, clv, body_ratio, reject_wick_ratio, atr_ratio, is_trend_bar, is_pin_bar, "BAR_TOO_LARGE_CLIMAX"
            )
        if clv < self.min_clv or not dir_ok:
            return SignalBarScore(
                False, ZERO, clv, body_ratio, reject_wick_ratio, atr_ratio, is_trend_bar, is_pin_bar, "WEAK_CLV"
            )
        if not (is_trend_bar or is_pin_bar):
            return SignalBarScore(
                False, ZERO, clv, body_ratio, reject_wick_ratio, atr_ratio, is_trend_bar, is_pin_bar, "NO_BODY_OR_REJECTION"
            )

        # Composite 0..1 quality score
        strength_component = max(body_ratio, reject_wick_ratio)
        # Ideal ATR ratio around 0.8~1.5 scores highest
        atr_score = max(ZERO, ONE - abs(atr_ratio - Decimal("1.1")) / Decimal("1.5"))
        raw_score = Decimal("0.45") * clv + Decimal("0.35") * strength_component + Decimal("0.20") * atr_score
        clamped = min(ONE, max(ZERO, raw_score))

        return SignalBarScore(
            passed=True,
            score=clamped,
            clv=clv,
            body_ratio=body_ratio,
            reject_wick_ratio=reject_wick_ratio,
            atr_ratio=atr_ratio,
            is_trend_bar=is_trend_bar,
            is_pin_bar=is_pin_bar,
        )
