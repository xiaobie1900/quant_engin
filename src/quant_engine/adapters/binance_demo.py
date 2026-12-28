"""Binance USDS-M Futures Demo REST ExecutionAdapter with HMAC-SHA256 signing and ProxyConfig."""

import hashlib
import hmac
import time
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx

from quant_engine.adapters.execution_base import (
    ExchangeOrder,
    ExchangePosition,
    ExchangeTrade,
    ExecutionAdapter,
)
from quant_engine.adapters.network import HttpClientFactory
from quant_engine.config import BinanceConfig, ProxyConfig
from quant_engine.domain.enums import OrderType, Side
from quant_engine.domain.models import OrderSpec

ZERO = Decimal("0")


class BinanceDemoExecutor(ExecutionAdapter):
    """Executes orders and queries ledger state on Binance USDS-M Futures Demo API."""

    def __init__(
        self,
        binance_config: BinanceConfig,
        proxy_config: ProxyConfig | None = None,
    ) -> None:
        self._binance = binance_config
        self._proxy = proxy_config or ProxyConfig()
        self._http_factory = HttpClientFactory(self._proxy)
        self._base_url = (
            binance_config.demo_fapi_url if binance_config.use_demo else binance_config.mainnet_fapi_url
        )

    @staticmethod
    def sign_params(params: dict[str, Any], api_secret: str) -> str:
        """Generate Binance HMAC-SHA256 query signature."""
        query = urlencode(params)
        return hmac.new(api_secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()

    @staticmethod
    def build_order_params(order: OrderSpec, timestamp_ms: int) -> dict[str, Any]:
        """Map domain OrderSpec to Binance /fapi/v1/order REST parameters."""
        params: dict[str, Any] = {
            "symbol": order.symbol,
            "side": "BUY" if order.side is Side.LONG else "SELL",
            "type": order.order_type.value,
            "quantity": str(order.quantity),
            "newClientOrderId": order.client_order_id,
            "timestamp": timestamp_ms,
        }
        if order.reduce_only:
            params["reduceOnly"] = "true"
        if order.order_type is OrderType.LIMIT:
            if order.price is None:
                raise ValueError("LIMIT order requires price")
            params["price"] = str(order.price)
            params["timeInForce"] = "GTC"
        elif order.order_type is OrderType.STOP_MARKET:
            if order.stop_price is None:
                raise ValueError("STOP_MARKET order requires stop_price")
            params["stopPrice"] = str(order.stop_price)
            params["workingType"] = "MARK_PRICE"
        return params

    @staticmethod
    def build_algo_order_params(order: OrderSpec, timestamp_ms: int) -> dict[str, Any]:
        """Map STOP_MARKET OrderSpec to Binance /fapi/v1/algoOrder REST parameters."""
        if order.stop_price is None:
            raise ValueError("STOP_MARKET order requires stop_price")
        params: dict[str, Any] = {
            "algoType": "CONDITIONAL",
            "symbol": order.symbol,
            "side": "BUY" if order.side is Side.LONG else "SELL",
            "type": order.order_type.value,
            "quantity": str(order.quantity),
            "triggerPrice": str(order.stop_price),
            "workingType": "MARK_PRICE",
            "clientAlgoId": order.client_order_id,
            "timestamp": timestamp_ms,
        }
        if order.reduce_only:
            params["reduceOnly"] = "true"
        return params

    def _signed_request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        allow_non_json: bool = False,
    ) -> Any:
        if not self._binance.api_key or not self._binance.api_secret:
            raise RuntimeError("Binance API key/secret must be configured for signed requests")

        headers = {"X-MBX-APIKEY": self._binance.api_key}
        max_attempts = 3
        last_exc: Exception | None = None

        for attempt in range(max_attempts):
            # Re-sign on retry so timestamp stays fresh within recvWindow
            payload = dict(params or {})
            payload["timestamp"] = int(time.time() * 1000)
            payload.setdefault("recvWindow", 5000)
            payload["signature"] = self.sign_params(payload, self._binance.api_secret)
            try:
                with self._http_factory.create_sync_client(self._base_url) as client:
                    resp = client.request(method, path, params=payload, headers=headers)
                    if resp.is_error:
                        raise RuntimeError(
                            f"Binance API error {resp.status_code} on {method} {path}: {resp.text}"
                        )
                    if allow_non_json:
                        try:
                            return resp.json()
                        except ValueError:
                            return resp.text
                    return resp.json()
            except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
                # Safe to retry because TCP/TLS handshake never completed (no order transmitted)
                last_exc = exc
                if attempt + 1 < max_attempts:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    @staticmethod
    def _is_tradfi_agreement_error(exc: Exception) -> bool:
        """Return True when Binance rejects a TradFi perpetual order pending agreement (-4411)."""
        msg = str(exc)
        return '"code":-4411' in msg or '"code": -4411' in msg or "TradFi-Perps agreement" in msg

    @staticmethod
    def _is_max_position_leverage_error(exc: Exception) -> bool:
        """Return True when Binance rejects an order exceeding current leverage notional cap (-2027)."""
        msg = str(exc)
        return (
            '"code":-2027' in msg
            or '"code": -2027' in msg
            or "Exceeded the maximum allowable position at current leverage" in msg
        )

    def sign_tradfi_agreement(self) -> str:
        """Sign Binance USDS-M Futures TradFi-Perps agreement (required for XAU/XAG contracts).

        Binance returns HTTP 200 with plain text ``SUCCESS`` despite ``application/json`` header.
        """
        res = self._signed_request("POST", "/fapi/v1/stock/contract", allow_non_json=True)
        return str(res)

    def set_leverage(self, symbol: str, leverage: int) -> int:
        """Set target initial leverage on Binance USDS-M Futures via POST /fapi/v1/leverage."""
        target = max(1, int(leverage))
        data = self._signed_request(
            "POST",
            "/fapi/v1/leverage",
            {"symbol": symbol, "leverage": target},
        )
        return int(data.get("leverage", target))

    def get_leverage_brackets(self, symbol: str) -> list[tuple[int, Decimal]]:
        """Return ``(initialLeverage, notionalCap)`` tiers for ``symbol`` sorted by leverage descending."""
        rows = self._signed_request("GET", "/fapi/v1/leverageBracket", {"symbol": symbol})
        if isinstance(rows, dict):
            rows = [rows]
        brackets: list[tuple[int, Decimal]] = []
        for item in rows:
            if str(item.get("symbol", "")) != symbol:
                continue
            for b in item.get("brackets", []):
                lev = int(b.get("initialLeverage", 0))
                cap = Decimal(str(b.get("notionalCap", "0")))
                if lev > 0 and cap > ZERO:
                    brackets.append((lev, cap))
        brackets.sort(key=lambda pair: pair[0], reverse=True)
        return brackets

    def _get_symbol_leverage_state(self, symbol: str) -> tuple[int | None, Decimal]:
        """Fetch current exchange leverage and existing position notional for ``symbol``."""
        rows = self._signed_request("GET", "/fapi/v2/positionRisk", {"symbol": symbol})
        if isinstance(rows, dict):
            rows = [rows]
        cur_lev: int | None = None
        existing_notional = ZERO
        for row in rows:
            if str(row.get("symbol", "")) != symbol:
                continue
            raw_lev = row.get("leverage")
            if raw_lev not in (None, ""):
                parsed_lev = int(Decimal(str(raw_lev)))
                if parsed_lev > 0:
                    cur_lev = parsed_lev
            amt = abs(Decimal(str(row.get("positionAmt", "0"))))
            if amt > ZERO:
                ref_px = Decimal(str(row.get("markPrice", "0")))
                if ref_px <= ZERO:
                    ref_px = Decimal(str(row.get("entryPrice", "0")))
                existing_notional += amt * ref_px
        return cur_lev, existing_notional

    def _resolve_lower_leverage_for_order(self, order: OrderSpec) -> tuple[int | None, int | None]:
        """Select the highest bracket leverage strictly below current leverage that covers order notional.

        Only ever lowers leverage (never increases it), preserving risk safety while raising the
        exchange notional cap (e.g. XAGUSDT 20x->5k, 10x->10k, 5x->50k).
        """
        try:
            cur_lev, existing_notional = self._get_symbol_leverage_state(order.symbol)
        except Exception:
            cur_lev, existing_notional = None, ZERO

        if cur_lev is not None and cur_lev <= 1:
            return cur_lev, None

        try:
            brackets = self.get_leverage_brackets(order.symbol)
        except Exception:
            brackets = []

        ref_price = order.price if (order.price is not None and order.price > ZERO) else order.stop_price
        # Add 5% buffer above estimated total notional so edge-of-bracket rounding does not re-trigger -2027
        needed_notional = (
            (existing_notional + order.quantity * ref_price) * Decimal("1.05")
            if (ref_price is not None and ref_price > ZERO)
            else ZERO
        )

        lower_tiers = [
            (lev, cap) for lev, cap in brackets if (cur_lev is None or lev < cur_lev)
        ]
        if lower_tiers:
            if needed_notional > ZERO:
                for lev, cap in lower_tiers:
                    if cap >= needed_notional:
                        return cur_lev, lev
            # Fallback to the next lower tier (or lowest available if needed_notional exceeds all tiers)
            return cur_lev, (lower_tiers[-1][0] if needed_notional > ZERO else lower_tiers[0][0])

        if cur_lev is not None and cur_lev > 1:
            return cur_lev, max(1, cur_lev // 2)
        return cur_lev, None

    def _submit_order_once(self, order: OrderSpec) -> str:
        now_ms = int(time.time() * 1000)
        if order.order_type is OrderType.STOP_MARKET:
            params = self.build_algo_order_params(order, now_ms)
            data = self._signed_request("POST", "/fapi/v1/algoOrder", params)
            return str(data.get("algoId", ""))
        params = self.build_order_params(order, now_ms)
        data = self._signed_request("POST", "/fapi/v1/order", params)
        return str(data.get("orderId", ""))

    def place_order(self, order: OrderSpec) -> str:
        signed_tradfi = False
        leverage_downgrades = 0
        max_leverage_downgrades = 2

        while True:
            try:
                return self._submit_order_once(order)
            except RuntimeError as exc:
                if self._is_tradfi_agreement_error(exc) and not signed_tradfi:
                    # Only auto-sign the TradFi-Perps agreement on Demo/Testnet; never silently sign on Mainnet
                    if not self._binance.use_demo:
                        raise RuntimeError(
                            f"{exc} (主网请先在 Binance Web/App TradFi 合约页面手动签署协议，"
                            "或显式调用 BinanceDemoExecutor.sign_tradfi_agreement())"
                        ) from exc
                    print(
                        f"[ORDER] 检测到 -4411 (TradFi-Perps 协议未签署)，模拟盘自动签署后重试: symbol={order.symbol}",
                        flush=True,
                    )
                    self.sign_tradfi_agreement()
                    signed_tradfi = True
                    continue

                if (
                    self._is_max_position_leverage_error(exc)
                    and not order.reduce_only
                    and leverage_downgrades < max_leverage_downgrades
                ):
                    cur_lev, target_lev = self._resolve_lower_leverage_for_order(order)
                    if target_lev is not None:
                        applied_lev = self.set_leverage(order.symbol, target_lev)
                        leverage_downgrades += 1
                        cur_label = f"{cur_lev}x" if cur_lev is not None else "未知"
                        print(
                            f"[ORDER] 检测到 -2027 (当前杠杆 {cur_label} 名义持仓上限不足)，"
                            f"已自动降杠杆至 {applied_lev}x 后重试: symbol={order.symbol}",
                            flush=True,
                        )
                        continue
                raise

    @staticmethod
    def _is_unknown_order_error(exc: Exception) -> bool:
        """Return True when Binance reports order already gone/filled/canceled (-2011)."""
        msg = str(exc)
        return '"code":-2011' in msg or '"code": -2011' in msg or "Unknown order sent" in msg

    def cancel_order(self, symbol: str, client_order_id: str) -> None:
        try:
            self._signed_request(
                "DELETE",
                "/fapi/v1/order",
                {"symbol": symbol, "origClientOrderId": client_order_id},
            )
        except RuntimeError as first_exc:
            try:
                self._signed_request(
                    "DELETE",
                    "/fapi/v1/algoOrder",
                    {"symbol": symbol, "clientAlgoId": client_order_id},
                )
            except RuntimeError as algo_exc:
                # Canceling an already-filled/canceled order is idempotent; do not tear down WS loop
                if self._is_unknown_order_error(algo_exc) and self._is_unknown_order_error(first_exc):
                    print(
                        f"[ORDER] 撤单跳过（订单已不存在/-2011）: symbol={symbol} client_order_id={client_order_id}",
                        flush=True,
                    )
                    return
                raise

    def get_positions(self) -> list[ExchangePosition]:
        rows = self._signed_request("GET", "/fapi/v2/positionRisk")
        result: list[ExchangePosition] = []
        for row in rows:
            amt = Decimal(str(row.get("positionAmt", "0")))
            if amt == ZERO:
                continue
            raw_lev = row.get("leverage")
            lev = Decimal(str(raw_lev)) if raw_lev not in (None, "") else None
            result.append(
                ExchangePosition(
                    symbol=str(row["symbol"]),
                    side=Side.LONG if amt > ZERO else Side.SHORT,
                    quantity=abs(amt),
                    entry_price=Decimal(str(row.get("entryPrice", "0"))),
                    unrealized_pnl=Decimal(str(row.get("unRealizedProfit", "0"))),
                    leverage=lev if (lev is not None and lev > ZERO) else None,
                )
            )
        return result

    def get_open_orders(self, symbol: str | None = None) -> list[ExchangeOrder]:
        params = {"symbol": symbol} if symbol else {}
        rows = self._signed_request("GET", "/fapi/v1/openOrders", params)
        result: list[ExchangeOrder] = []
        for row in rows:
            raw_type = str(row.get("type", "MARKET"))
            try:
                order_type = OrderType(raw_type)
            except ValueError:
                order_type = OrderType.MARKET
            raw_price = Decimal(str(row.get("price", "0")))
            raw_stop = Decimal(str(row.get("stopPrice", "0")))
            result.append(
                ExchangeOrder(
                    symbol=str(row["symbol"]),
                    client_order_id=str(row.get("clientOrderId", "")),
                    exchange_order_id=str(row.get("orderId", "")),
                    side=Side.LONG if str(row.get("side")) == "BUY" else Side.SHORT,
                    order_type=order_type,
                    quantity=Decimal(str(row.get("origQty", "0"))),
                    price=raw_price if raw_price > ZERO else None,
                    stop_price=raw_stop if raw_stop > ZERO else None,
                    reduce_only=bool(row.get("reduceOnly", False)),
                    status=str(row.get("status", "NEW")),
                    update_time_ms=int(row.get("updateTime", 0)),
                )
            )
        try:
            algo_rows = self._signed_request("GET", "/fapi/v1/openAlgoOrders", params)
            for row in algo_rows:
                raw_type = str(row.get("orderType", row.get("type", "STOP_MARKET")))
                try:
                    order_type = OrderType(raw_type)
                except ValueError:
                    order_type = OrderType.STOP_MARKET
                raw_trigger = Decimal(str(row.get("triggerPrice", row.get("stopPrice", "0"))))
                result.append(
                    ExchangeOrder(
                        symbol=str(row["symbol"]),
                        client_order_id=str(row.get("clientAlgoId", "")),
                        exchange_order_id=str(row.get("algoId", "")),
                        side=Side.LONG if str(row.get("side")) == "BUY" else Side.SHORT,
                        order_type=order_type,
                        quantity=Decimal(str(row.get("quantity", "0"))),
                        price=None,
                        stop_price=raw_trigger if raw_trigger > ZERO else None,
                        reduce_only=bool(row.get("reduceOnly", False)),
                        status=str(row.get("algoStatus", "NEW")),
                        update_time_ms=int(row.get("updateTime", row.get("createTime", 0))),
                    )
                )
        except Exception:
            pass
        return result

    def get_user_trades(self, symbol: str, start_time_ms: int | None = None) -> list[ExchangeTrade]:
        params: dict[str, Any] = {"symbol": symbol, "limit": 50}
        if start_time_ms is not None:
            params["startTime"] = start_time_ms
        rows = self._signed_request("GET", "/fapi/v1/userTrades", params)
        return [
            ExchangeTrade(
                symbol=str(row["symbol"]),
                exchange_order_id=str(row.get("orderId", "")),
                side=Side.LONG if str(row.get("side")) == "BUY" else Side.SHORT,
                price=Decimal(str(row.get("price", "0"))),
                quantity=Decimal(str(row.get("qty", "0"))),
                fee=Decimal(str(row.get("commission", "0"))),
                fee_asset=str(row.get("commissionAsset", "USDT")),
                ts_event=int(row.get("time", 0)),
            )
            for row in rows
        ]

    def get_account_equity(self) -> Decimal:
        data = self._signed_request("GET", "/fapi/v2/account")
        return Decimal(str(data.get("totalMarginBalance", data.get("totalWalletBalance", "0"))))
