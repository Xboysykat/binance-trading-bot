"""Minimal Binance USDⓈ-M Futures REST client (public market data + signed trading).

Only endpoint groups needed by the bot are implemented:
  * market data: ping, time, exchangeInfo, klines, mark price
  * account read: account, position risk, open orders, income, user trades
  * trading: leverage, margin type, market order, STOP_MARKET / TAKE_PROFIT_MARKET
    (closePosition=true), cancel all orders, reduce-only market close

No withdrawal, transfer or transfer-related endpoint exists in this client.
API keys are only sent in the X-MBX-APIKEY header and are never logged.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import requests

from .indicators import Candle


class BinanceAPIError(Exception):
    """Binance answered and refused the request (order was not accepted)."""

    def __init__(self, message: str, code: Optional[int] = None, status: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.status = status


class BinanceRequestUnknown(Exception):
    """Network problem or server error: the request outcome is unknown."""


@dataclass(frozen=True)
class SymbolRules:
    symbol: str
    status: str
    tick_size: float
    step_size: float
    min_qty: float
    max_qty: float
    min_notional: float


def _dec(value) -> Decimal:
    return Decimal(str(value))


def format_quantity(quantity: float, step_size: float) -> str:
    """Round down to the lot step and return a plain decimal string."""
    step = _dec(step_size)
    q = (_dec(quantity) / step).to_integral_value(rounding=ROUND_DOWN) * step
    return format(q, "f")


def format_price(price: float, tick_size: float, rounding=ROUND_HALF_UP) -> str:
    """Round to the price tick and return a plain decimal string."""
    tick = _dec(tick_size)
    p = (_dec(price) / tick).to_integral_value(rounding=rounding) * tick
    return format(p, "f")


class BinanceFuturesClient:
    """Thin, explicit HTTP client for Binance USDⓈ-M Futures."""

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        base_url: str,
        recv_window: int = 5000,
        timeout: float = 15.0,
    ):
        if not api_key or not api_secret:
            # Public-only use (backtest data, pings) is allowed; signed calls check below.
            pass
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key or ""
        self._api_secret = api_secret or ""
        self._recv_window = int(recv_window)
        self._timeout = float(timeout)
        self._time_offset_ms = 0
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "futures-bot/1.0"})
        self._rules_cache: Dict[str, SymbolRules] = {}

    def __repr__(self) -> str:  # never show secrets
        return f"BinanceFuturesClient(base_url={self.base_url!r})"

    # ------------------------------------------------------------------ HTTP core

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        signed: bool = False,
    ) -> Any:
        params = dict(params or {})
        url = self.base_url + path
        headers: Dict[str, str] = {}
        if signed:
            if not self._api_key or not self._api_secret:
                raise ValueError("API key and secret are required for signed requests")
            params["timestamp"] = int(time.time() * 1000) + self._time_offset_ms
            params["recvWindow"] = self._recv_window
            query = urlencode(params)
            signature = hmac.new(
                self._api_secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256
            ).hexdigest()
            url = f"{url}?{query}&signature={signature}"
            headers["X-MBX-APIKEY"] = self._api_key
            request_params = None
        else:
            request_params = params
        try:
            response = self._session.request(
                method.upper(), url, params=request_params, headers=headers, timeout=self._timeout
            )
        except requests.RequestException as exc:
            # Do not include the URL: a signed URL contains the signature.
            raise BinanceRequestUnknown(f"network error ({type(exc).__name__}) on {method.upper()} {path}") from None

        if response.status_code >= 500 or response.status_code == 408:
            raise BinanceRequestUnknown(f"HTTP {response.status_code} on {method.upper()} {path}")

        try:
            body = response.json()
        except ValueError:
            if response.status_code >= 400:
                raise BinanceAPIError(
                    f"HTTP {response.status_code} on {method.upper()} {path}", status=response.status_code
                ) from None
            raise BinanceRequestUnknown(f"unreadable response on {method.upper()} {path}") from None

        if response.status_code >= 400:
            code = body.get("code") if isinstance(body, dict) else None
            msg = body.get("msg") if isinstance(body, dict) else str(body)[:120]
            raise BinanceAPIError(
                f"{msg} (code {code}, HTTP {response.status_code})", code=code, status=response.status_code
            )
        return body

    # ------------------------------------------------------------------ public API

    def ping(self) -> None:
        self._request("GET", "/fapi/v1/ping")

    def server_time(self) -> int:
        return int(self._request("GET", "/fapi/v1/time")["serverTime"])

    def sync_time(self) -> None:
        """Store the offset between the exchange clock and the local clock."""
        self._time_offset_ms = self.server_time() - int(time.time() * 1000)

    def mark_price(self, symbol: str) -> float:
        data = self._request("GET", "/fapi/v1/premiumIndex", {"symbol": symbol})
        return float(data["markPrice"])

    def klines(self, symbol: str, interval: str, limit: int = 200) -> List[Candle]:
        raw = self._request(
            "GET", "/fapi/v1/klines", {"symbol": symbol, "interval": interval, "limit": int(limit)}
        )
        now_ms = int(time.time() * 1000)
        candles: List[Candle] = []
        for k in raw:
            close_time = int(k[6])
            candles.append(
                Candle(
                    open_time=int(k[0]),
                    open=float(k[1]),
                    high=float(k[2]),
                    low=float(k[3]),
                    close=float(k[4]),
                    volume=float(k[5]),
                    close_time=close_time,
                    closed=close_time < now_ms,
                )
            )
        return candles

    def symbol_rules(self, symbol: str) -> SymbolRules:
        """Trading filters (tick size, lot step, minimums) for one symbol."""
        if symbol in self._rules_cache:
            return self._rules_cache[symbol]
        info = self._request("GET", "/fapi/v1/exchangeInfo")
        for item in info.get("symbols", []):
            if item.get("symbol") != symbol:
                continue
            filters = {f.get("filterType"): f for f in item.get("filters", [])}
            lot = filters.get("LOT_SIZE") or filters.get("MARKET_LOT_SIZE") or {}
            price_filter = filters.get("PRICE_FILTER", {})
            notional = filters.get("MIN_NOTIONAL", {})
            rules = SymbolRules(
                symbol=symbol,
                status=str(item.get("status", "UNKNOWN")),
                tick_size=float(price_filter.get("tickSize", "0.01")),
                step_size=float(lot.get("stepSize", "0.001")),
                min_qty=float(lot.get("minQty", "0")),
                max_qty=float(lot.get("maxQty", "0") or 0),
                min_notional=float(notional.get("notional", "0") or 0),
            )
            self._rules_cache[symbol] = rules
            return rules
        raise BinanceAPIError(f"symbol {symbol} was not found in exchangeInfo")

    # ------------------------------------------------------------------ signed API

    def account(self) -> dict:
        return self._request("GET", "/fapi/v2/account", signed=True)

    def dual_side_position(self) -> bool:
        data = self._request("GET", "/fapi/v1/positionSide/dual", signed=True)
        return bool(data.get("dualSidePosition", False))

    def position_risk(self, symbol: str) -> List[dict]:
        """Raw positionRisk rows for a symbol (includes entryPrice)."""
        data = self._request("GET", "/fapi/v2/positionRisk", {"symbol": symbol}, signed=True)
        return list(data or [])

    def position_amt(self, symbol: str) -> float:
        """Signed position size for a symbol in One-way mode (0 = flat)."""
        data = self._request("GET", "/fapi/v2/positionRisk", {"symbol": symbol}, signed=True)
        if isinstance(data, dict):
            data = [data]
        total = 0.0
        for item in data:
            if item.get("symbol") == symbol and str(item.get("positionSide", "BOTH")) == "BOTH":
                total += float(item.get("positionAmt", 0) or 0)
        return total

    def open_orders(self, symbol: str) -> List[dict]:
        data = self._request("GET", "/fapi/v1/openOrders", {"symbol": symbol}, signed=True)
        return list(data or [])

    def open_algo_orders(self, symbol: str) -> List[dict]:
        """Open conditional (algo) orders for a symbol (stop/take-profit)."""
        data = self._request("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol}, signed=True)
        return list(data or [])

    def cancel_all_algo_orders(self, symbol: str) -> None:
        """Cancel every open conditional (algo) order on a symbol."""
        try:
            self._request("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": symbol}, signed=True)
        except BinanceAPIError:
            # Some accounts return -2011 when there is nothing to cancel; ignore.
            pass

    def cancel_algo_order(self, symbol: str, algo_id) -> None:
        """Cancel one conditional (algo) order by its algo id."""
        if algo_id is None:
            return
        try:
            self._request("DELETE", "/fapi/v1/algoOrder", {"symbol": symbol, "algoId": algo_id}, signed=True)
        except BinanceAPIError as exc:
            # -2011: unknown order; treat as already gone.
            if getattr(exc, "code", None) not in (-2011, -4046):
                raise

    def income(self, start_time: int, limit: int = 1000) -> List[dict]:
        data = self._request(
            "GET", "/fapi/v1/income", {"startTime": int(start_time), "limit": int(limit)}, signed=True
        )
        return list(data or [])

    def user_trades(self, symbol: str, start_time: int, limit: int = 100) -> List[dict]:
        data = self._request(
            "GET",
            "/fapi/v1/userTrades",
            {"symbol": symbol, "startTime": int(start_time), "limit": int(limit)},
            signed=True,
        )
        return list(data or [])

    def set_margin_type_isolated(self, symbol: str) -> None:
        try:
            self._request(
                "POST", "/fapi/v1/marginType", {"symbol": symbol, "marginType": "ISOLATED"}, signed=True
            )
        except BinanceAPIError as exc:
            # -4046: "No need to change margin type." (already ISOLATED)
            if exc.code != -4046:
                raise

    def set_leverage(self, symbol: str, leverage: int) -> dict:
        return self._request(
            "POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": int(leverage)}, signed=True
        )

    def place_market_order(self, symbol: str, side: str, quantity: str, new_client_order_id: str) -> dict:
        return self._request(
            "POST",
            "/fapi/v1/order",
            {
                "symbol": symbol,
                "side": side,
                "type": "MARKET",
                "quantity": quantity,
                "newClientOrderId": new_client_order_id,
                "newOrderRespType": "RESULT",
            },
            signed=True,
        )

    def place_limit_order(
        self,
        symbol: str,
        side: str,
        quantity: str,
        price: str,
        new_client_order_id: str,
        post_only: bool = False,
        reduce_only: bool = False,
    ) -> dict:
        """LIMIT order. ``post_only`` uses GTX (maker only); ``reduce_only`` for a limit take."""
        params = {
            "symbol": symbol,
            "side": side,
            "type": "LIMIT",
            "timeInForce": "GTX" if post_only else "GTC",
            "quantity": quantity,
            "price": price,
            "newClientOrderId": new_client_order_id,
            "newOrderRespType": "RESULT",
        }
        if reduce_only:
            params["reduceOnly"] = "true"
        return self._request("POST", "/fapi/v1/order", params, signed=True)

    def place_stop_market(
        self, symbol: str, side: str, stop_price: str, new_client_order_id: str, working_type: str = "MARK_PRICE"
    ) -> dict:
        """Exchange-side stop loss that closes the whole position when triggered.

        Conditional orders moved to the Algo Order API (POST /fapi/v1/algoOrder) on
        USDⓈ-M Futures; the old /fapi/v1/order path returns -4120.
        """
        return self._request(
            "POST",
            "/fapi/v1/algoOrder",
            {
                "algoType": "CONDITIONAL",
                "symbol": symbol,
                "side": side,
                "type": "STOP_MARKET",
                "triggerPrice": stop_price,
                "closePosition": "true",
                "workingType": working_type,
                "clientAlgoId": new_client_order_id,
            },
            signed=True,
        )

    def place_take_profit_market(
        self, symbol: str, side: str, stop_price: str, new_client_order_id: str, working_type: str = "MARK_PRICE"
    ) -> dict:
        """Exchange-side take profit that closes the whole position when triggered."""
        return self._request(
            "POST",
            "/fapi/v1/algoOrder",
            {
                "algoType": "CONDITIONAL",
                "symbol": symbol,
                "side": side,
                "type": "TAKE_PROFIT_MARKET",
                "triggerPrice": stop_price,
                "closePosition": "true",
                "workingType": working_type,
                "clientAlgoId": new_client_order_id,
            },
            signed=True,
        )

    def query_order(self, symbol: str, client_order_id: str) -> dict:
        return self._request(
            "GET",
            "/fapi/v1/order",
            {"symbol": symbol, "origClientOrderId": client_order_id},
            signed=True,
        )

    def cancel_all_orders(self, symbol: str) -> None:
        try:
            self._request("DELETE", "/fapi/v1/allOpenOrders", {"symbol": symbol}, signed=True)
        except BinanceAPIError:
            pass
        self.cancel_all_algo_orders(symbol)

    def cancel_order(self, symbol: str, client_order_id: str) -> dict:
        return self._request(
            "DELETE",
            "/fapi/v1/order",
            {"symbol": symbol, "origClientOrderId": client_order_id},
            signed=True,
        )

    def close_position_market(self, symbol: str, side: str, quantity: str, new_client_order_id: str) -> dict:
        """Reduce-only market order, used only for emergency closes."""
        return self._request(
            "POST",
            "/fapi/v1/order",
            {
                "symbol": symbol,
                "side": side,
                "type": "MARKET",
                "quantity": quantity,
                "reduceOnly": "true",
                "newClientOrderId": new_client_order_id,
                "newOrderRespType": "RESULT",
            },
            signed=True,
        )
