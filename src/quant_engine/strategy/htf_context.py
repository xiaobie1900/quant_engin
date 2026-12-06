"""1H KeyZone Registry (with S/R flip & confluence) and MarketRegime classifier."""

from collections import deque
from decimal import Decimal

from quant_engine.domain.enums import MarketRegime, Side, ZoneKind, ZoneRole
from quant_engine.domain.models import Bar, ContextSnapshot, PriceZone
from quant_engine.strategy.indicators import RollingATR, RollingEMA

ZERO = Decimal("0")
DAY_MS = 24 * 60 * 60 * 1000


class KeyZoneRegistry:
    """Stores active HTF PriceZones, handles S/R flips, and merges confluent zones."""

    def __init__(self, max_zones: int = 24) -> None:
        self._max_zones = max_zones
        self._zones: list[PriceZone] = []

    @property
    def zones(self) -> list[PriceZone]:
        return list(self._zones)

    def add_or_merge(self, candidate: PriceZone) -> None:
        for existing in self._zones:
            if existing.symbol == candidate.symbol and existing.overlaps(candidate):
                existing.low = min(existing.low, candidate.low)
                existing.high = max(existing.high, candidate.high)
                existing.strength += candidate.strength
                for src in candidate.sources:
                    if src not in existing.sources:
                        existing.sources.append(src)
                return
        self._zones.append(candidate)
        if len(self._zones) > self._max_zones:
            # Evict weakest oldest zone
            self._zones.sort(key=lambda z: (z.strength, z.created_ts), reverse=True)
            self._zones = self._zones[: self._max_zones]

    def on_1h_bar(self, bar: Bar) -> None:
        """Update touch counts and S/R flip state on closed 1H bars."""
        for zone in self._zones:
            if zone.low <= bar.high and bar.low <= zone.high:
                zone.touch_count += 1
            if zone.role in (ZoneRole.SUPPORT, ZoneRole.FLIPPED_SUPPORT) and bar.close < zone.low:
                zone.role = ZoneRole.FLIPPED_RESISTANCE
                zone.flipped = True
            elif zone.role in (ZoneRole.RESISTANCE, ZoneRole.FLIPPED_RESISTANCE) and bar.close > zone.high:
                zone.role = ZoneRole.FLIPPED_SUPPORT
                zone.flipped = True

    def nearest_opposing_zone(self, side: Side, price: Decimal) -> PriceZone | None:
        """Return nearest opposing zone in the direction of the trade."""
        if side is Side.LONG:
            candidates = [
                z
                for z in self._zones
                if z.low > price and z.role in (ZoneRole.RESISTANCE, ZoneRole.FLIPPED_RESISTANCE)
            ]
            return min(candidates, key=lambda z: z.low, default=None)
        candidates = [
            z
            for z in self._zones
            if z.high < price and z.role in (ZoneRole.SUPPORT, ZoneRole.FLIPPED_SUPPORT)
        ]
        return max(candidates, key=lambda z: z.high, default=None)

    def zones_near(self, price: Decimal, tolerance: Decimal) -> list[PriceZone]:
        return [z for z in self._zones if (z.low - tolerance) <= price <= (z.high + tolerance)]


class SwingZoneProvider:
    """Detects lag-confirmed 1H swing highs/lows without lookahead bias."""

    def __init__(self, left_right: int = 2, band_atr_mult: Decimal = Decimal("0.3")) -> None:
        self.left_right = left_right
        self.band_atr_mult = band_atr_mult
        self._window: deque[Bar] = deque(maxlen=left_right * 2 + 1)

    def on_1h_bar(self, bar: Bar, atr_1h: Decimal | None) -> list[PriceZone]:
        self._window.append(bar)
        if len(self._window) < self.left_right * 2 + 1 or atr_1h is None or atr_1h <= ZERO:
            return []

        mid_idx = self.left_right
        pivot = self._window[mid_idx]
        half_band = atr_1h * self.band_atr_mult
        emitted: list[PriceZone] = []

        if all(pivot.high > b.high for i, b in enumerate(self._window) if i != mid_idx):
            emitted.append(
                PriceZone(
                    zone_id=f"swing_h_{pivot.symbol}_{pivot.ts_open}",
                    symbol=pivot.symbol,
                    low=pivot.high - half_band,
                    high=pivot.high + half_band,
                    kind=ZoneKind.SWING,
                    role=ZoneRole.RESISTANCE,
                    strength=Decimal("1.0"),
                    created_ts=bar.ts_close,
                    sources=["SWING_HIGH_1H"],
                )
            )
        if all(pivot.low < b.low for i, b in enumerate(self._window) if i != mid_idx):
            emitted.append(
                PriceZone(
                    zone_id=f"swing_l_{pivot.symbol}_{pivot.ts_open}",
                    symbol=pivot.symbol,
                    low=pivot.low - half_band,
                    high=pivot.low + half_band,
                    kind=ZoneKind.SWING,
                    role=ZoneRole.SUPPORT,
                    strength=Decimal("1.0"),
                    created_ts=bar.ts_close,
                    sources=["SWING_LOW_1H"],
                )
            )
        return emitted


class SessionLevelProvider:
    """Tracks Previous Day High / Low (PDH/PDL) in UTC."""

    def __init__(self, band_atr_mult: Decimal = Decimal("0.25")) -> None:
        self.band_atr_mult = band_atr_mult
        self._current_day: int | None = None
        self._day_high: Decimal | None = None
        self._day_low: Decimal | None = None

    def on_1h_bar(self, bar: Bar, atr_1h: Decimal | None) -> list[PriceZone]:
        day_bucket = bar.ts_open // DAY_MS
        emitted: list[PriceZone] = []

        if self._current_day is None:
            self._current_day = day_bucket
            self._day_high = bar.high
            self._day_low = bar.low
            return []

        if day_bucket > self._current_day:
            if atr_1h is not None and atr_1h > ZERO and self._day_high is not None and self._day_low is not None:
                half_band = atr_1h * self.band_atr_mult
                emitted.append(
                    PriceZone(
                        zone_id=f"pdh_{bar.symbol}_{self._current_day}",
                        symbol=bar.symbol,
                        low=self._day_high - half_band,
                        high=self._day_high + half_band,
                        kind=ZoneKind.SESSION,
                        role=ZoneRole.RESISTANCE,
                        strength=Decimal("1.5"),
                        created_ts=bar.ts_close,
                        sources=["PDH"],
                    )
                )
                emitted.append(
                    PriceZone(
                        zone_id=f"pdl_{bar.symbol}_{self._current_day}",
                        symbol=bar.symbol,
                        low=self._day_low - half_band,
                        high=self._day_low + half_band,
                        kind=ZoneKind.SESSION,
                        role=ZoneRole.SUPPORT,
                        strength=Decimal("1.5"),
                        created_ts=bar.ts_close,
                        sources=["PDL"],
                    )
                )
            self._current_day = day_bucket
            self._day_high = bar.high
            self._day_low = bar.low
        else:
            assert self._day_high is not None and self._day_low is not None
            self._day_high = max(self._day_high, bar.high)
            self._day_low = min(self._day_low, bar.low)

        return emitted


class HTFContextEngine:
    """Maintains 1H indicators, KeyZoneRegistry, and MarketRegime state."""

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.registry = KeyZoneRegistry()
        self.swing_provider = SwingZoneProvider()
        self.session_provider = SessionLevelProvider()
        self.atr_1h = RollingATR(14)
        self.ema20_1h = RollingEMA(20)
        self.h1_bars: deque[Bar] = deque(maxlen=50)
        self.m5_bars: deque[Bar] = deque(maxlen=60)
        self.atr_5m = RollingATR(14)
        self.ema20_5m = RollingEMA(20)
        self.regime: MarketRegime = MarketRegime.RANGE_SWEEP
        self.trend_side: Side | None = None

    def add_manual_zone(self, zone: PriceZone) -> None:
        self.registry.add_or_merge(zone)

    def on_1h_bar(self, bar: Bar) -> None:
        self.h1_bars.append(bar)
        atr = self.atr_1h.update(bar)
        ema = self.ema20_1h.update(bar.close)
        self.registry.on_1h_bar(bar)

        for z in self.swing_provider.on_1h_bar(bar, atr):
            self.registry.add_or_merge(z)
        for z in self.session_provider.on_1h_bar(bar, atr):
            self.registry.add_or_merge(z)

        if ema is not None and atr is not None and atr > ZERO:
            dist_from_ema = abs(bar.close - ema)
            if dist_from_ema < atr * Decimal("0.35"):
                self.trend_side = None
            elif bar.close > ema:
                self.trend_side = Side.LONG
            else:
                self.trend_side = Side.SHORT

    def on_5m_bar(self, bar: Bar) -> MarketRegime:
        self.m5_bars.append(bar)
        atr5 = self.atr_5m.update(bar)
        self.ema20_5m.update(bar.close)
        self.regime = self._classify_regime(atr5)
        return self.regime

    def _classify_regime(self, atr5: Decimal | None) -> MarketRegime:
        if len(self.m5_bars) < 5 or atr5 is None or atr5 <= ZERO:
            return MarketRegime.RANGE_SWEEP

        recent = list(self.m5_bars)[-5:]
        total_high = max(b.high for b in recent)
        total_low = min(b.low for b in recent)
        span = total_high - total_low
        avg_body = sum((b.body for b in recent), ZERO) / Decimal("5")

        # Barbwire: tight overlapping range with tiny bodies and multiple dojis
        doji_count = sum(1 for b in recent if b.range > ZERO and (b.body / b.range) < Decimal("0.25"))
        if span < atr5 * Decimal("2.0") and doji_count >= 3:
            return MarketRegime.BARBWIRE_NO_TRADE

        # Strong breakout / Always-In: last 2 bars break out of prior 8-bar range with strong closes
        b1, b2 = recent[-2], recent[-1]
        strong_b2 = b2.body > atr5 * Decimal("1.1") and b2.range > ZERO and (b2.body / b2.range) > Decimal("0.6")
        same_dir = (b1.is_bullish and b2.is_bullish) or (b1.is_bearish and b2.is_bearish)
        if strong_b2 and same_dir and avg_body > atr5 * Decimal("0.6"):
            if len(self.m5_bars) >= 10:
                prior = list(self.m5_bars)[-10:-2]
                prior_high = max(b.high for b in prior)
                prior_low = min(b.low for b in prior)
                if (b2.is_bullish and b2.close > prior_high) or (b2.is_bearish and b2.close < prior_low):
                    return MarketRegime.BREAKOUT_AIL
            else:
                return MarketRegime.BREAKOUT_AIL

        if self.trend_side is not None:
            return MarketRegime.TREND_PULLBACK
        return MarketRegime.RANGE_SWEEP

    def build_snapshot(self, snapshot_id: str, ts_event: int) -> ContextSnapshot:
        zones_payload = [
            {
                "zone_id": z.zone_id,
                "low": str(z.low),
                "high": str(z.high),
                "kind": z.kind.value,
                "role": z.role.value,
                "strength": str(z.strength),
                "flipped": z.flipped,
            }
            for z in self.registry.zones
        ]
        indicators_payload = {
            "atr_1h": str(self.atr_1h.value) if self.atr_1h.value is not None else "",
            "ema20_1h": str(self.ema20_1h.value) if self.ema20_1h.value is not None else "",
            "atr_5m": str(self.atr_5m.value) if self.atr_5m.value is not None else "",
            "ema20_5m": str(self.ema20_5m.value) if self.ema20_5m.value is not None else "",
        }
        return ContextSnapshot(
            snapshot_id=snapshot_id,
            symbol=self.symbol,
            ts_event=ts_event,
            regime=self.regime,
            htf_zones=zones_payload,
            indicators=indicators_payload,
        )
