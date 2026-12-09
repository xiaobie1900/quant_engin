"""Market regime tagging and dataset slicing (RECENT_ADAPTIVE / REGIME_BALANCED / CUSTOM_SLICE)."""

from dataclasses import dataclass
from decimal import Decimal

from quant_engine.domain.enums import DataSliceMode, RegimeLabel
from quant_engine.domain.models import Bar

ZERO = Decimal("0")
DAY_MS = 24 * 60 * 60 * 1000


@dataclass(frozen=True, slots=True)
class RegimeWindow:
    """Tagged rolling historical window describing market context."""

    start_ts: int
    end_ts: int
    start_idx: int
    end_idx: int
    label: RegimeLabel
    net_return_pct: Decimal
    avg_range_pct: Decimal
    efficiency_ratio: Decimal


@dataclass(frozen=True, slots=True)
class CuratedDataset:
    """Curated bar slice with regime composition and fold decay metadata."""

    mode: DataSliceMode
    bars: list[Bar]
    windows: list[RegimeWindow]
    regime_distribution: dict[str, float]


class DatasetCurator:
    """Tags historical bars by rolling market regime and slices datasets for evolution."""

    def __init__(self, window_days: int = 7) -> None:
        self.window_days = max(1, window_days)

    def tag_windows(self, bars: list[Bar]) -> list[RegimeWindow]:
        """Partition bars into rolling non-overlapping windows and classify each regime."""
        if not bars:
            return []
        window_ms = self.window_days * DAY_MS
        windows: list[RegimeWindow] = []

        start_idx = 0
        n = len(bars)
        while start_idx < n:
            w_start_ts = bars[start_idx].ts_open
            w_end_limit = w_start_ts + window_ms
            end_idx = start_idx
            while end_idx + 1 < n and bars[end_idx + 1].ts_open < w_end_limit:
                end_idx += 1

            chunk = bars[start_idx : end_idx + 1]
            if len(chunk) >= 10:
                windows.append(self._classify_chunk(chunk, start_idx, end_idx))
            start_idx = end_idx + 1

        return windows

    @staticmethod
    def _classify_chunk(chunk: list[Bar], start_idx: int, end_idx: int) -> RegimeWindow:
        first_open = chunk[0].open
        last_close = chunk[-1].close
        net_move = last_close - first_open
        net_ret_pct = (net_move / first_open) if first_open > ZERO else ZERO

        path_len = sum((abs(b.close - b.open) for b in chunk), ZERO)
        efficiency = (abs(net_move) / path_len) if path_len > ZERO else ZERO
        avg_range_pct = (
            sum(((b.high - b.low) / b.open for b in chunk if b.open > ZERO), ZERO)
            / Decimal(len(chunk))
        )

        # Classify into 4 canonical market regimes
        if net_ret_pct >= Decimal("0.04") and efficiency >= Decimal("0.18"):
            label = RegimeLabel.TREND_UP
        elif net_ret_pct <= Decimal("-0.04") and efficiency >= Decimal("0.18"):
            label = RegimeLabel.TREND_DOWN
        elif avg_range_pct >= Decimal("0.0025"):
            label = RegimeLabel.HIGH_VOL_RANGE
        else:
            label = RegimeLabel.LOW_VOL_CHOP

        return RegimeWindow(
            start_ts=chunk[0].ts_open,
            end_ts=chunk[-1].ts_close,
            start_idx=start_idx,
            end_idx=end_idx,
            label=label,
            net_return_pct=net_ret_pct,
            avg_range_pct=avg_range_pct,
            efficiency_ratio=efficiency,
        )

    @staticmethod
    def _regime_distribution(windows: list[RegimeWindow]) -> dict[str, float]:
        if not windows:
            return {}
        counts: dict[str, int] = {}
        for w in windows:
            counts[w.label.value] = counts.get(w.label.value, 0) + 1
        total = len(windows)
        return {k: round(v / total, 4) for k, v in sorted(counts.items())}

    def curate(
        self,
        bars: list[Bar],
        mode: DataSliceMode = DataSliceMode.RECENT_ADAPTIVE,
        recent_days: int = 90,
        start_ts_ms: int | None = None,
        end_ts_ms: int | None = None,
        target_regimes: list[RegimeLabel] | None = None,
    ) -> CuratedDataset:
        """Return a chronologically ordered bar slice curated according to ``mode``."""
        if not bars:
            return CuratedDataset(mode=mode, bars=[], windows=[], regime_distribution={})

        all_windows = self.tag_windows(bars)

        if mode is DataSliceMode.CUSTOM_SLICE:
            sliced = [
                b
                for b in bars
                if (start_ts_ms is None or b.ts_open >= start_ts_ms)
                and (end_ts_ms is None or b.ts_close <= end_ts_ms)
            ]
            if target_regimes:
                allowed = set(target_regimes)
                selected_indices: set[int] = set()
                for w in all_windows:
                    if w.label in allowed:
                        selected_indices.update(range(w.start_idx, w.end_idx + 1))
                sliced = [
                    bars[i]
                    for i in sorted(selected_indices)
                    if (start_ts_ms is None or bars[i].ts_open >= start_ts_ms)
                    and (end_ts_ms is None or bars[i].ts_close <= end_ts_ms)
                ]
            sub_windows = self.tag_windows(sliced)
            return CuratedDataset(
                mode=mode,
                bars=sliced,
                windows=sub_windows,
                regime_distribution=self._regime_distribution(sub_windows),
            )

        if mode is DataSliceMode.REGIME_BALANCED:
            # Recent 60% + earliest historical contrasting regime windows up to 40%
            cutoff_ts = bars[-1].ts_close - int(recent_days * 0.6) * DAY_MS
            recent_bars = [b for b in bars if b.ts_open >= cutoff_ts]
            older_windows = [w for w in all_windows if w.end_ts < cutoff_ts]
            recent_windows = [w for w in all_windows if w.start_ts >= cutoff_ts]
            recent_labels = {w.label for w in recent_windows}

            # Prioritize older windows whose regime differs from recent dominant regimes
            contrasting = [w for w in older_windows if w.label not in recent_labels]
            fallback = [w for w in older_windows if w.label in recent_labels]
            pool = contrasting + fallback
            target_older_bars = int(len(recent_bars) * (0.4 / 0.6)) if recent_bars else 0

            chosen_older: list[Bar] = []
            for w in pool:
                if len(chosen_older) >= target_older_bars:
                    break
                chosen_older.extend(bars[w.start_idx : w.end_idx + 1])

            combined = sorted(
                {b.ts_open: b for b in (chosen_older + recent_bars)}.values(),
                key=lambda b: b.ts_open,
            )
            sub_windows = self.tag_windows(combined)
            return CuratedDataset(
                mode=mode,
                bars=combined,
                windows=sub_windows,
                regime_distribution=self._regime_distribution(sub_windows),
            )

        # Default: RECENT_ADAPTIVE
        cutoff_ts = bars[-1].ts_close - recent_days * DAY_MS
        sliced = [b for b in bars if b.ts_open >= cutoff_ts]
        if not sliced:
            sliced = list(bars)
        sub_windows = self.tag_windows(sliced)
        return CuratedDataset(
            mode=mode,
            bars=sliced,
            windows=sub_windows,
            regime_distribution=self._regime_distribution(sub_windows),
        )
