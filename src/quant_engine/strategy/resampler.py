"""Single-source 5m -> 1H resampler with strict anti-lookahead guarantees."""

from decimal import Decimal

from quant_engine.domain.enums import Timeframe
from quant_engine.domain.models import Bar


class SingleSourceResampler:
    """Aggregates closed 5m bars into strictly closed UTC-aligned 1H bars.

    Anti-lookahead rule: an in-progress 1H bar is NEVER emitted before its
    hour closes (i.e. when the 12th 5m bar closes or when a bar from a new
    UTC hour arrives).
    """

    HOUR_MS = Timeframe.H1.interval_ms
    M5_MS = Timeframe.M5.interval_ms

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self._bucket_open_ts: int | None = None
        self._open: Decimal | None = None
        self._high: Decimal | None = None
        self._low: Decimal | None = None
        self._close: Decimal | None = None
        self._volume: Decimal = Decimal("0")
        self._bar_count: int = 0

    @classmethod
    def align_hour_open(cls, ts_open: int) -> int:
        return (ts_open // cls.HOUR_MS) * cls.HOUR_MS

    def _build_closed_hour_bar(self) -> Bar:
        assert self._bucket_open_ts is not None
        assert self._open is not None
        assert self._high is not None
        assert self._low is not None
        assert self._close is not None
        return Bar(
            symbol=self.symbol,
            timeframe=Timeframe.H1,
            ts_open=self._bucket_open_ts,
            ts_close=self._bucket_open_ts + self.HOUR_MS - 1,
            open=self._open,
            high=self._high,
            low=self._low,
            close=self._close,
            volume=self._volume,
            is_closed=True,
        )

    def _reset_bucket(self, bucket_open_ts: int, bar: Bar) -> None:
        self._bucket_open_ts = bucket_open_ts
        self._open = bar.open
        self._high = bar.high
        self._low = bar.low
        self._close = bar.close
        self._volume = bar.volume
        self._bar_count = 1

    def on_5m_bar(self, bar: Bar) -> Bar | None:
        """Process one closed 5m bar and return a completed 1H bar if its hour just closed."""
        if not bar.is_closed or bar.timeframe is not Timeframe.M5:
            return None

        bucket_open = self.align_hour_open(bar.ts_open)
        completed: Bar | None = None

        if self._bucket_open_ts is None:
            self._reset_bucket(bucket_open, bar)
        elif bucket_open > self._bucket_open_ts:
            # A new hour started before the previous bucket emitted; emit previous hour now.
            completed = self._build_closed_hour_bar()
            self._reset_bucket(bucket_open, bar)
        elif bucket_open == self._bucket_open_ts:
            assert self._high is not None and self._low is not None
            self._high = max(self._high, bar.high)
            self._low = min(self._low, bar.low)
            self._close = bar.close
            self._volume += bar.volume
            self._bar_count += 1
        else:
            # Out-of-order stale bar ignored.
            return None

        # Exact hour end (e.g. 13:55 bar closing at 13:59:59.999)
        hour_end_open = self._bucket_open_ts + self.HOUR_MS - self.M5_MS
        if bar.ts_open >= hour_end_open:
            completed = self._build_closed_hour_bar()
            self._bucket_open_ts = None
            self._open = None
            self._high = None
            self._low = None
            self._close = None
            self._volume = Decimal("0")
            self._bar_count = 0

        return completed
