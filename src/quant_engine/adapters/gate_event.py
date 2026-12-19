"""Gate Event Contract & CrossEx Prediction Adapter (Shadow Dry-Run + API v4 Live Port).

Respects strict API compliance:
  - Uses official Gate API v4 HMAC-SHA512 authentication (`https://api.gateio.ws/api/v4`)
    for CrossEx Prediction endpoints (`/crossex/prediction/*`) and future official Gate Event
    Contract v4 routes when enabled.
  - Supports zero-risk Shadow Dry-Run mode (default) with real-time 1m Binance Spot/Perp feed
    and Feishu/Telegram/Console actionable signal notifications.
"""

from dataclasses import dataclass
from decimal import Decimal
import hashlib
import hmac
import json
import time
from typing import Any, Protocol

from quant_engine.adapters.network import HttpClientFactory
from quant_engine.config import ProxyConfig
from quant_engine.domain.event_models import EventOrderBookQuote, EventSignalPlan, GateEventFeeModel, ONE


class EventExecutionPort(Protocol):
    """Hexagonal execution port implemented by Paper/Dry-Run and Gate API v4 Live adapters."""

    def place_event_order(
        self,
        plan: EventSignalPlan,
        shares: Decimal,
        *,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        ...


@dataclass(frozen=True, slots=True)
class GateApiCredentials:
    """Gate API v4 credentials loaded from GateConfig / env vars (never hardcoded)."""

    api_key: str = ""
    api_secret: str = ""
    use_testnet: bool = True
    testnet_base_url: str = "https://api-testnet.gateapi.io"
    mainnet_base_url: str = "https://api.gateio.ws"
    base_url: str = ""
    api_prefix: str = "/api/v4"
    order_endpoint: str = "/crossex/prediction/orders"

    @property
    def effective_base_url(self) -> str:
        if self.base_url:
            return self.base_url
        return self.testnet_base_url if self.use_testnet else self.mainnet_base_url

    @classmethod
    def from_gate_config(
        cls,
        gate_cfg: Any,
        *,
        use_testnet_override: bool | None = None,
    ) -> "GateApiCredentials":
        use_tn = gate_cfg.use_testnet if use_testnet_override is None else use_testnet_override
        return cls(
            api_key=(gate_cfg.api_key or "").strip(),
            api_secret=(gate_cfg.api_secret or "").strip(),
            use_testnet=bool(use_tn),
            testnet_base_url=gate_cfg.testnet_base_url,
            mainnet_base_url=gate_cfg.mainnet_base_url,
        )


class GateEventExecutor:
    """Official Gate API v4 HMAC-SHA512 signed adapter with default Shadow Dry-Run protection."""

    def __init__(
        self,
        credentials: GateApiCredentials | None = None,
        proxy_config: ProxyConfig | None = None,
        fee_model: GateEventFeeModel | None = None,
    ) -> None:
        self._creds = credentials or GateApiCredentials()
        self._proxy = proxy_config or ProxyConfig()
        self._http_factory = HttpClientFactory(self._proxy)
        self._fee = fee_model or GateEventFeeModel()

    def build_v4_headers(
        self,
        method: str,
        path: str,
        query: str = "",
        body: str = "",
        *,
        timestamp: int | None = None,
    ) -> dict[str, str]:
        """Generate standard Gate API v4 HMAC-SHA512 signature headers."""
        ts = str(timestamp if timestamp is not None else int(time.time()))
        hashed_body = hashlib.sha512(body.encode("utf-8")).hexdigest()
        sign_str = f"{method.upper()}\n{path}\n{query}\n{hashed_body}\n{ts}"
        signature = hmac.new(
            self._creds.api_secret.encode("utf-8"),
            sign_str.encode("utf-8"),
            hashlib.sha512,
        ).hexdigest()
        return {
            "KEY": self._creds.api_key,
            "Timestamp": ts,
            "SIGN": signature,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    @property
    def effective_base_url(self) -> str:
        return self._creds.effective_base_url

    def fetch_gate_spot_ticker(self, pair: str = "ETH_USDT") -> dict[str, Any]:
        """Read official public Gate v4 spot ticker for cross-venue sanity check."""
        with self._http_factory.create_sync_client(self.effective_base_url) as client:
            resp = client.get(f"{self._creds.api_prefix}/spot/tickers", params={"currency_pair": pair})
            resp.raise_for_status()
            rows = resp.json()
            return rows[0] if rows else {}

    def fetch_prediction_symbols(self) -> list[dict[str, Any]]:
        """Query official Gate CrossEx prediction market symbols/rules."""
        full_path = f"{self._creds.api_prefix}/crossex/prediction/rule/symbols"
        headers = (
            self.build_v4_headers("GET", full_path)
            if (self._creds.api_key and self._creds.api_secret)
            else {"Accept": "application/json"}
        )
        with self._http_factory.create_sync_client(self.effective_base_url) as client:
            resp = client.get(full_path, headers=headers)
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, list) else [data]

    def verify_private_auth(self) -> dict[str, Any]:
        """Verify HMAC-SHA512 API v4 credentials against Gate Testnet/Mainnet private endpoints."""
        if not (self._creds.api_key and self._creds.api_secret):
            return {
                "ok": False,
                "endpoint": "",
                "status_code": None,
                "detail": "未配置 QE_GATE__API_KEY / QE_GATE__API_SECRET",
            }
        # Probe CrossEx fund_accounts first, then fall back to standard spot/futures accounts
        candidates = (
            "/crossex/fund_accounts",
            "/spot/accounts",
            "/futures/usdt/accounts",
        )
        last_err = ""
        last_code: int | None = None
        with self._http_factory.create_sync_client(self.effective_base_url) as client:
            for ep in candidates:
                full_path = f"{self._creds.api_prefix}{ep}"
                headers = self.build_v4_headers("GET", full_path)
                try:
                    resp = client.get(full_path, headers=headers)
                    last_code = resp.status_code
                    if resp.status_code == 200:
                        body = resp.json()
                        count_info = f"{len(body)} 条账户记录" if isinstance(body, list) else "账户对象已返回"
                        return {
                            "ok": True,
                            "endpoint": ep,
                            "status_code": 200,
                            "detail": f"鉴权通过 ({ep} -> 200 OK, {count_info})",
                        }
                    last_err = f"{ep} -> HTTP {resp.status_code}: {resp.text[:160]}"
                    # Stop immediately on explicit invalid key/signature (401)
                    if resp.status_code == 401:
                        break
                except Exception as exc:
                    last_err = f"{ep} -> {exc}"
        return {
            "ok": False,
            "endpoint": candidates[0],
            "status_code": last_code,
            "detail": last_err or "私有接口鉴权未通过",
        }

    def place_event_order(
        self,
        plan: EventSignalPlan,
        shares: Decimal,
        *,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Submit order via Gate API v4 when live keys are provided, or simulate cleanly in Dry-Run."""
        est_fee = self._fee.order_fee(plan.limit_price, shares, is_maker=plan.is_maker_entry)
        est_cost = (plan.limit_price * shares + est_fee).quantize(Decimal("0.01"))
        payload = {
            "symbol": plan.symbol,
            "window_start_ts": plan.window_start_ts,
            "window_end_ts": plan.window_end_ts,
            "outcome": plan.outcome.value,
            "side": "buy",
            "type": "limit" if plan.is_maker_entry else "market",
            "price": str(plan.limit_price),
            "qty": str(shares),
            "est_fee_usdt": str(est_fee),
            "est_cost_usdt": str(est_cost),
            "settlement_track": plan.settlement_track.value,
            "execution_mode": plan.execution_mode.value,
        }

        if dry_run or not (self._creds.api_key and self._creds.api_secret):
            return {
                "status": "DRY_RUN_SIMULATED",
                "order_id": f"dry_{plan.signal_id}",
                "payload": payload,
                "rationale": plan.rationale_summary,
            }

        body = json.dumps(payload, separators=(",", ":"))
        full_path = f"{self._creds.api_prefix}{self._creds.order_endpoint}"
        headers = self.build_v4_headers("POST", full_path, "", body)
        with self._http_factory.create_sync_client(self.effective_base_url) as client:
            resp = client.post(full_path, headers=headers, content=body)
            resp.raise_for_status()
            return resp.json()

    @staticmethod
    def build_shadow_quote_from_spot(
        *,
        window_start_ts: int,
        window_end_ts: int,
        ts_event: int,
        fair_prob_up: Decimal,
        half_spread_taker: Decimal = Decimal("0.01"),
    ) -> EventOrderBookQuote:
        """Build conservative real-time shadow orderbook quote when live private book is unavailable."""
        fee = GateEventFeeModel()
        mid = fee.round_price(fair_prob_up)
        dn_mid = ONE - mid
        return EventOrderBookQuote(
            window_start_ts=window_start_ts,
            window_end_ts=window_end_ts,
            ts_event=ts_event,
            up_bid=mid,
            up_ask=fee.round_price(mid + half_spread_taker),
            down_bid=dn_mid,
            down_ask=fee.round_price(dn_mid + half_spread_taker),
            mid_prob_up=mid,
            is_synthetic=True,
        )
