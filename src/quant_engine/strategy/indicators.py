"""Incremental rolling indicators using bounded deques and Decimal precision."""

from collections import deque
from decimal import Decimal

from quant_engine.domain.models import Bar

ZERO = Decimal("0")


class RollingEMA:
    """Incremental Exponential Moving Average."""

    def __init__(self, period: int) -> None:
        if period <= 0:
            raise ValueError("EMA period must be positive")
        self.period = period
        self._alpha = Decimal("2") / Decimal(period + 1)
        self._one_minus_alpha = Decimal("1") - self._alpha
        self._seed: deque[Decimal] = deque(maxlen=period)
        self.value: Decimal | None = None

    def update(self, price: Decimal) -> Decimal | None:
        if self.value is None:
            self._seed.append(price)
            if len(self._seed) == self.period:
                self.value = sum(self._seed, ZERO) / Decimal(self.period)
            return self.value
        self.value = price * self._alpha + self.value * self._one_minus_alpha
        return self.value


class RollingATR:
    """Incremental Wilder-style Average True Range."""

    def __init__(self, period: int = 14) -> None:
        if period <= 0:
            raise ValueError("ATR period must be positive")
        self.period = period
        self._seed: deque[Decimal] = deque(maxlen=period)
        self._prev_close: Decimal | None = None
        self.value: Decimal | None = None

    def update(self, bar: Bar) -> Decimal | None:
        if self._prev_close is None:
            tr = bar.high - bar.low
        else:
            tr = max(
                bar.high - bar.low,
                abs(bar.high - self._prev_close),
                abs(bar.low - self._prev_close),
            )
        self._prev_close = bar.close

        if self.value is None:
            self._seed.append(tr)
            if len(self._seed) == self.period:
                self.value = sum(self._seed, ZERO) / Decimal(self.period)
            return self.value

        period_dec = Decimal(self.period)
        self.value = ((self.value * (period_dec - Decimal("1"))) + tr) / period_dec
        return self.value
