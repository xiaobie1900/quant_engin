"""Strongly-typed application configuration with ProxyConfig and YAML/.env loading."""

from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from quant_engine.domain.enums import EnvMode
from quant_engine.domain.models import InstrumentSpec


class ProxyConfig(BaseModel):
    """Unified proxy configuration for REST and WebSocket adapters."""

    enabled: bool = False
    http_proxy: str | None = None
    socks5_proxy: str | None = None
    ws_proxy: str | None = None
    timeout_seconds: float = 15.0

    @property
    def httpx_proxy_url(self) -> str | None:
        if not self.enabled:
            return None
        return self.socks5_proxy or self.http_proxy


class StorageConfig(BaseModel):
    """Per-environment physical SQLite DB paths plus Parquet historical cache dir."""

    backtest_db_path: Path = Path("data/backtest.db")
    demo_db_path: Path = Path("data/demo.db")
    mainnet_db_path: Path = Path("data/mainnet.db")
    parquet_dir: Path = Path("data/parquet")

    def db_path_for(self, env_mode: EnvMode) -> Path:
        if env_mode is EnvMode.BACKTEST:
            return self.backtest_db_path
        if env_mode is EnvMode.DEMO:
            return self.demo_db_path
        return self.mainnet_db_path

    def all_db_paths(self) -> dict[EnvMode, Path]:
        return {
            EnvMode.BACKTEST: self.backtest_db_path,
            EnvMode.DEMO: self.demo_db_path,
            EnvMode.MAINNET: self.mainnet_db_path,
        }


class RiskConfig(BaseModel):
    risk_per_trade_pct: Decimal = Decimal("0.01")
    max_portfolio_risk_pct: Decimal = Decimal("0.025")
    max_correlated_risk_pct: Decimal = Decimal("0.018")
    max_positions_per_symbol: int = 1
    allow_hedge: bool = False
    min_stop_loss_pct: Decimal = Decimal("0.0025")
    min_rr_ratio: Decimal = Decimal("1.5")
    daily_loss_limit_pct: Decimal = Decimal("0.03")
    max_consecutive_losses: int = 5
    max_leverage: Decimal = Decimal("5")
    max_signal_staleness_ms: int = 10_000


class SymbolConfig(BaseModel):
    symbol: str
    tick_size: Decimal
    step_size: Decimal
    min_notional: Decimal = Decimal("5")
    correlation_group: str = "CRYPTO_MAJOR"

    def to_instrument(self) -> InstrumentSpec:
        return InstrumentSpec(
            symbol=self.symbol,
            tick_size=self.tick_size,
            step_size=self.step_size,
            min_notional=self.min_notional,
            correlation_group=self.correlation_group,
        )


class BinanceConfig(BaseModel):
    api_key: str = ""
    api_secret: str = ""
    use_demo: bool = True
    mainnet_fapi_url: str = "https://fapi.binance.com"
    demo_fapi_url: str = "https://demo-fapi.binance.com"
    mainnet_ws_url: str = "wss://fstream.binance.com/stream"
    ws_heartbeat_timeout_s: float = 90.0


class NotifierConfig(BaseModel):
    feishu_webhook_url: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""


class ReconciliationConfig(BaseModel):
    emergency_sl_pct: Decimal = Decimal("0.015")
    auto_place_emergency_sl: bool = True
    auto_restore_missing_sl: bool = True


class AppConfig(BaseSettings):
    """Top-level configuration loaded from YAML and QE_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="QE_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    proxy: ProxyConfig = Field(default_factory=ProxyConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    binance: BinanceConfig = Field(default_factory=BinanceConfig)
    notifier: NotifierConfig = Field(default_factory=NotifierConfig)
    reconciliation: ReconciliationConfig = Field(default_factory=ReconciliationConfig)
    symbols: list[SymbolConfig] = Field(
        default_factory=lambda: [
            SymbolConfig(
                symbol="BTCUSDT",
                tick_size=Decimal("0.1"),
                step_size=Decimal("0.001"),
                min_notional=Decimal("5"),
                correlation_group="CRYPTO_MAJOR",
            ),
            SymbolConfig(
                symbol="ETHUSDT",
                tick_size=Decimal("0.01"),
                step_size=Decimal("0.001"),
                min_notional=Decimal("5"),
                correlation_group="CRYPTO_MAJOR",
            ),
        ]
    )

    @classmethod
    def from_yaml(cls, path: Path | str) -> "AppConfig":
        raw: dict[str, Any] = {}
        yaml_path = Path(path)
        if yaml_path.exists():
            loaded = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        return cls(**raw)

    def instrument_map(self) -> dict[str, InstrumentSpec]:
        return {item.symbol: item.to_instrument() for item in self.symbols}
