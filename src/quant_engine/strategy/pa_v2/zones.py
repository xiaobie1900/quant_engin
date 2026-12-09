"""Enhanced KeyZoneRegistry with freshness decay, S/R Flip queries, and multi-TF support."""

from decimal import Decimal

from quant_engine.domain.enums import Side, ZoneKind, ZoneRole
from quant_engine.domain.models import Bar, PriceZone
from quant_engine.strategy.htf_context import KeyZoneRegistry, SessionLevelProvider, SwingZoneProvider

ZERO = Decimal("0")
WEEK_MS = 7 * 24 * 60 * 60 * 1000


class WeeklyLevelProvider:
    """Tracks Previous Week High / Low (PWH/PWL) in UTC for higher-TF confluence."""

    def __init__(self, band_atr_mult: Decimal = Decimal("0.25")) -> None:
        self.band_atr_mult = band_atr_mult
        self._current_week: int | None = None
        self._week_high: Decimal | None = None
        self._week_low: Decimal | None = None

    def on_bar(self, bar: Bar, atr_ctx: Decimal | None) -> list[PriceZone]:
        week_bucket = bar.ts_open // WEEK_MS
        emitted: list[PriceZone] = []

        if self._current_week is None:
            self._current_week = week_bucket
            self._week_high = bar.high
            self._week_low = bar.low
            return []

        if week_bucket > self._current_week:
            if (
                atr_ctx is not None
                and atr_ctx > ZERO
                and self._week_high is not None
                and self._week_low is not None
            ):
                half_band = atr_ctx * self.band_atr_mult
                emitted.append(
                    PriceZone(
                        zone_id=f"pwh_{bar.symbol}_{self._current_week}",
                        symbol=bar.symbol,
                        low=self._week_high - half_band,
                        high=self._week_high + half_band,
                        kind=ZoneKind.SESSION,
                        role=ZoneRole.RESISTANCE,
                        strength=Decimal("1.8"),
                        created_ts=bar.ts_close,
                        sources=["PWH"],
                    )
                )
                emitted.append(
                    PriceZone(
                        zone_id=f"pwl_{bar.symbol}_{self._current_week}",
                        symbol=bar.symbol,
                        low=self._week_low - half_band,
                        high=self._week_low + half_band,
                        kind=ZoneKind.SESSION,
                        role=ZoneRole.SUPPORT,
                        strength=Decimal("1.8"),
                        created_ts=bar.ts_close,
                        sources=["PWL"],
                    )
                )
            self._current_week = week_bucket
            self._week_high = bar.high
            self._week_low = bar.low
        else:
            assert self._week_high is not None and self._week_low is not None
            self._week_high = max(self._week_high, bar.high)
            self._week_low = min(self._week_low, bar.low)

        return emitted


class EnhancedKeyZoneRegistry(KeyZoneRegistry):
    """KeyZoneRegistry subclass adding freshness-weighted ranking and directional queries."""

    def __init__(self, max_zones: int = 30) -> None:
        super().__init__(max_zones=max_zones)
        self._last_flipped_ts: dict[str, int] = {}

    def on_context_bar(self, bar: Bar) -> list[PriceZone]:
        """Update touch counts and S/R flip state on any ContextTF bar; return newly flipped zones."""
        newly_flipped: list[PriceZone] = []
        for zone in self._zones:
            if zone.low <= bar.high and bar.low <= zone.high:
                zone.touch_count += 1
            if zone.role in (ZoneRole.SUPPORT, ZoneRole.FLIPPED_SUPPORT) and bar.close < zone.low:
                zone.role = ZoneRole.FLIPPED_RESISTANCE
                zone.flipped = True
                self._last_flipped_ts[zone.zone_id] = bar.ts_close
                newly_flipped.append(zone)
            elif zone.role in (ZoneRole.RESISTANCE, ZoneRole.FLIPPED_RESISTANCE) and bar.close > zone.high:
                zone.role = ZoneRole.FLIPPED_SUPPORT
                zone.flipped = True
                self._last_flipped_ts[zone.zone_id] = bar.ts_close
                newly_flipped.append(zone)
        return newly_flipped

    def support_zones_near(self, price: Decimal, tolerance: Decimal) -> list[PriceZone]:
        return sorted(
            [
                z
                for z in self._zones
                if z.role in (ZoneRole.SUPPORT, ZoneRole.FLIPPED_SUPPORT)
                and (z.low - tolerance) <= price <= (z.high + tolerance)
            ],
            key=lambda z: z.effective_strength,
            reverse=True,
        )

    def resistance_zones_near(self, price: Decimal, tolerance: Decimal) -> list[PriceZone]:
        return sorted(
            [
                z
                for z in self._zones
                if z.role in (ZoneRole.RESISTANCE, ZoneRole.FLIPPED_RESISTANCE)
                and (z.low - tolerance) <= price <= (z.high + tolerance)
            ],
            key=lambda z: z.effective_strength,
            reverse=True,
        )

    def recent_flipped_zones(self, side: Side, now_ts: int, max_age_ms: int) -> list[PriceZone]:
        """Return zones that recently flipped into support (for LONG) or resistance (for SHORT)."""
        target_role = ZoneRole.FLIPPED_SUPPORT if side is Side.LONG else ZoneRole.FLIPPED_RESISTANCE
        result: list[PriceZone] = []
        for z in self._zones:
            if z.role is target_role and z.flipped:
                flip_ts = self._last_flipped_ts.get(z.zone_id, 0)
                if flip_ts > 0 and (now_ts - flip_ts) <= max_age_ms:
                    result.append(z)
        return sorted(result, key=lambda z: z.effective_strength, reverse=True)


__all__ = [
    "EnhancedKeyZoneRegistry",
    "SessionLevelProvider",
    "SwingZoneProvider",
    "WeeklyLevelProvider",
]
