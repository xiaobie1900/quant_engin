"""Generic single-source multi-timeframe resampler with strict anti-lookahead guarantees."""

from decimal import Decimal
from typing import Iterable

from quant_engine.domain.enums import Timeframe
from quant_engine.domain.models import Bar

ZERO = Decimal("0")


class _TimeframeBucket:
    """Internal UTC-aligned accumulator for a single target timeframe."""

    __slots__ = (
        "symbol",
        "base_ms",
        "target_tf",
        "target_ms",
        "_bucket_open_ts",
        "_open",
        "_high",
        "_low",
        "_close",
        "_volume",
        "_bar_count",
    )

    def __init__(self, symbol: str, base_tf: Timeframe, target_tf: Timeframe) -> None:
        if target_tf.interval_ms < base_tf.interval_ms:
            raise ValueError(
                f"Target timeframe {target_tf.value} cannot be smaller than base {base_tf.value}"
            )
        if target_tf.interval_ms % base_tf.interval_ms != 0:
            raise ValueError(
                f"Target timeframe {target_tf.value} must be an integer multiple of base {base_tf.value}"
            )
        self.symbol = symbol
        self.base_ms = base_tf.interval_ms
        self.target_tf = target_tf
        self.target_ms = target_tf.interval_ms
        self._bucket_open_ts: int | None = None
        self._open: Decimal | None = None
        self._high: Decimal | None = None
        self._low: Decimal | None = None
        self._close: Decimal | None = None
        self._volume: Decimal = ZERO
        self._bar_count: int = 0

    def align_open(self, ts_open: int) -> int:
        return (ts_open // self.target_ms) * self.target_ms

    def _build_closed_bar(self) -> Bar:
        assert self._bucket_open_ts is not None
        assert self._open is not None
        assert self._high is not None
        assert self._low is not None
        assert self._close is not None
        return Bar(
            symbol=self.symbol,
            timeframe=self.target_tf,
            ts_open=self._bucket_open_ts,
            ts_close=self._bucket_open_ts + self.target_ms - 1,
            open=self._open,
            high=self._high,
            low=self._low,
            close=self._close,
            volume=self._volume,
            is_closed=True,
        )

    def _reset(self, bucket_open_ts: int, bar: Bar) -> None:
        self._bucket_open_ts = bucket_open_ts
        self._open = bar.open
        self._high = bar.high
        self._low = bar.low
        self._close = bar.close
        self._volume = bar.volume
        self._bar_count = 1

    def _clear(self) -> None:
        self._bucket_open_ts = None
        self._open = None
        self._high = None
        self._low = None
        self._close = None
        self._volume = ZERO
        self._bar_count = 0

    def update(self, bar: Bar) -> Bar | None:
        # Pass-through when target timeframe equals base timeframe
        if self.target_ms == self.base_ms:
            return bar

        bucket_open = self.align_open(bar.ts_open)
        completed: Bar | None = None

        if self._bucket_open_ts is None:
            self._reset(bucket_open, bar)
        elif bucket_open > self._bucket_open_ts:
            # A new UTC bucket arrived before the previous closed cleanly (e.g. gap); emit previous bucket.
            completed = self._build_closed_bar()
            self._reset(bucket_open, bar)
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

        # Exact bucket close: last base bar inside the UTC-aligned target bucket
        bucket_last_open = self._bucket_open_ts + self.target_ms - self.base_ms
        if bar.ts_open >= bucket_last_open:
            completed = self._build_closed_bar()
            self._clear()

        return completed


class MultiTimeframeResampler:
    """Aggregates closed base bars (e.g. 1m or 5m) into arbitrary closed UTC-aligned timeframes.

    Anti-lookahead invariant:
    - Unclosed bars are ignored.
    - A target bar is NEVER emitted before its UTC boundary closes.
    - Supports pass-through when a target timeframe equals ``base_tf``.
    """

    def __init__(
        self,
        symbol: str,
        base_tf: Timeframe = Timeframe.M5,
        target_tfs: Iterable[Timeframe] = (Timeframe.M5, Timeframe.H1),
    ) -> None:
        self.symbol = symbol
        self.base_tf = base_tf
        unique_targets: list[Timeframe] = []
        for tf in target_tfs:
            if tf not in unique_targets:
                unique_targets.append(tf)
        self.target_tfs = tuple(unique_targets)
        self._buckets: dict[Timeframe, _TimeframeBucket] = {
            tf: _TimeframeBucket(symbol=symbol, base_tf=base_tf, target_tf=tf)
            for tf in self.target_tfs
        }

    def on_bar(self, bar: Bar) -> dict[Timeframe, Bar]:
        """Process one closed base bar and return a mapping of newly closed target bars."""
        if not bar.is_closed or bar.timeframe is not self.base_tf:
            return {}
        emitted: dict[Timeframe, Bar] = {}
        for tf, bucket in self._buckets.items():
            closed = bucket.update(bar)
            if closed is not None:
                emitted[tf] = closed
        return emitted
