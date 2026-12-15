"""Binance 私有 User Data Stream 客户端（Spot 与 Futures 分别维护 listenKey）。

功能：
1. 自动创建 listenKey（Spot: /api/v3/userDataStream；Futures: /fapi/v1/listenKey 等）。
2. 每 30 分钟自动 PUT 续期 listenKey，断开/关闭时自动 DELETE 注销。
3. 标准化 executionReport / ORDER_TRADE_UPDATE / outboundAccountPosition / ACCOUNT_UPDATE。
"""

import asyncio
import contextlib
import json
import os
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx
import websockets
from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import ZERO, to_utc_ms, utc_now

from alphalynx_engine.exchanges.endpoints import resolve_endpoints
from alphalynx_engine.exchanges.exceptions import ExchangeAuthError, map_exchange_exception

logger = get_logger(__name__)

_LISTEN_KEY_PATHS: dict[str, str] = {
    "spot": "/api/v3/userDataStream",
    "usdm": "/fapi/v1/listenKey",
    "coinm": "/dapi/v1/listenKey",
    "papi": "/papi/v1/listenKey",
}

WsConnectFn = Callable[[str], Any]


@dataclass(frozen=True, slots=True)
class ParsedPrivateMessage:
    """私有 WebSocket 标准化解析结果。"""

    event_type: str  # balance_update | position_update | order_update | trade_fill
    exchange_ts: int
    symbol: str | None
    payload: dict[str, Any]


def parse_binance_user_event(raw: dict[str, Any]) -> list[ParsedPrivateMessage]:
    """将 Binance Spot/Futures User Data Stream JSON 转换为平台标准化私有事件。"""
    ev = str(raw.get("e") or "")
    now_ms = to_utc_ms(utc_now())
    ts_ms = int(raw.get("E") or raw.get("T") or now_ms)
    results: list[ParsedPrivateMessage] = []

    if ev == "listenKeyExpired":
        raise ConnectionError("Binance listenKeyExpired")

    if ev == "balanceUpdate":
        ccy = str(raw.get("a") or "").upper()
        delta = Decimal(str(raw.get("d") or "0"))
        results.append(
            ParsedPrivateMessage(
                event_type="balance_delta",
                exchange_ts=int(raw.get("T") or ts_ms),
                symbol=None,
                payload={
                    "currency": ccy,
                    "delta": delta,
                    "reason": "DEPOSIT_OR_TRANSFER",
                },
            )
        )
    elif ev == "outboundAccountPosition":
        balances = [
            {
                "currency": str(b.get("a") or ""),
                "free": Decimal(str(b.get("f") or "0")),
                "used": Decimal(str(b.get("l") or "0")),
                "total": Decimal(str(b.get("f") or "0")) + Decimal(str(b.get("l") or "0")),
            }
            for b in (raw.get("B") or [])
        ]
        results.append(
            ParsedPrivateMessage(
                event_type="balance_update",
                exchange_ts=ts_ms,
                symbol=None,
                payload={"balances": balances},
            )
        )
    elif ev == "ACCOUNT_UPDATE":
        acc = raw.get("a") or {}
        reason_m = str(acc.get("m") or "ORDER").upper()
        balances = [
            {
                "currency": str(b.get("a") or ""),
                "free": Decimal(str(b.get("cw") or b.get("wb") or "0")),
                "used": ZERO,
                "total": Decimal(str(b.get("wb") or "0")),
                "balance_change": Decimal(str(b.get("bc") or "0")),
            }
            for b in (acc.get("B") or [])
        ]
        positions = [
            {
                "symbol": str(p.get("s") or ""),
                "side": str(p.get("ps") or "BOTH").lower(),
                "contracts": abs(Decimal(str(p.get("pa") or "0"))),
                "signed_qty": Decimal(str(p.get("pa") or "0")),
                "entry_price": Decimal(str(p.get("ep") or "0")),
                "unrealized_pnl": Decimal(str(p.get("up") or "0")),
                "margin_mode": str(p.get("mt") or "cross").lower(),
            }
            for p in (acc.get("P") or [])
        ]
        if balances:
            results.append(
                ParsedPrivateMessage(
                    event_type="balance_update",
                    exchange_ts=ts_ms,
                    symbol=None,
                    payload={"balances": balances, "reason": reason_m},
                )
            )
        if positions:
            results.append(
                ParsedPrivateMessage(
                    event_type="position_update",
                    exchange_ts=ts_ms,
                    symbol=None,
                    payload={"positions": positions, "reason": reason_m},
                )
            )
        if reason_m in {"DEPOSIT", "WITHDRAW", "FUNDING_FEE", "ADMIN_SETTLEMENT"}:
            results.append(
                ParsedPrivateMessage(
                    event_type="account_ledger_trigger",
                    exchange_ts=ts_ms,
                    symbol=None,
                    payload={"reason": reason_m, "balances": balances},
                )
            )
    elif ev == "executionReport":
        sym = str(raw.get("s") or "")
        order_payload = {
            "order_id": str(raw.get("i") or ""),
            "client_order_id": raw.get("c"),
            "symbol": sym,
            "side": str(raw.get("S") or "BUY").lower(),
            "order_type": str(raw.get("o") or "LIMIT").lower(),
            "status": str(raw.get("X") or "NEW").lower(),
            "amount": Decimal(str(raw.get("q") or "0")),
            "filled": Decimal(str(raw.get("z") or "0")),
            "price": Decimal(str(raw.get("p") or "0")),
        }
        results.append(
            ParsedPrivateMessage(
                event_type="order_update",
                exchange_ts=ts_ms,
                symbol=sym,
                payload={"order": order_payload},
            )
        )
        last_qty = Decimal(str(raw.get("l") or "0"))
        if str(raw.get("x") or "") == "TRADE" and last_qty > ZERO:
            results.append(
                ParsedPrivateMessage(
                    event_type="trade_fill",
                    exchange_ts=int(raw.get("T") or ts_ms),
                    symbol=sym,
                    payload={
                        "trade_id": str(raw.get("t") or ""),
                        "order_id": str(raw.get("i") or ""),
                        "client_order_id": raw.get("c"),
                        "symbol": sym,
                        "side": str(raw.get("S") or "BUY").lower(),
                        "price": Decimal(str(raw.get("L") or raw.get("p") or "0")),
                        "amount": last_qty,
                        "fee": Decimal(str(raw.get("n") or "0")),
                        "fee_currency": raw.get("N"),
                    },
                )
            )
    elif ev == "ORDER_TRADE_UPDATE":
        o = raw.get("o") or {}
        sym = str(o.get("s") or "")
        order_payload = {
            "order_id": str(o.get("i") or ""),
            "client_order_id": o.get("c"),
            "symbol": sym,
            "side": str(o.get("S") or "BUY").lower(),
            "order_type": str(o.get("o") or "LIMIT").lower(),
            "status": str(o.get("X") or "NEW").lower(),
            "amount": Decimal(str(o.get("q") or "0")),
            "filled": Decimal(str(o.get("z") or "0")),
            "price": Decimal(str(o.get("p") or "0")),
            "average_price": Decimal(str(o.get("ap") or "0")),
        }
        results.append(
            ParsedPrivateMessage(
                event_type="order_update",
                exchange_ts=ts_ms,
                symbol=sym,
                payload={"order": order_payload},
            )
        )
        last_qty = Decimal(str(o.get("l") or "0"))
        if str(o.get("x") or "") == "TRADE" and last_qty > ZERO:
            results.append(
                ParsedPrivateMessage(
                    event_type="trade_fill",
                    exchange_ts=int(o.get("T") or ts_ms),
                    symbol=sym,
                    payload={
                        "trade_id": str(o.get("t") or ""),
                        "order_id": str(o.get("i") or ""),
                        "client_order_id": o.get("c"),
                        "symbol": sym,
                        "side": str(o.get("S") or "BUY").lower(),
                        "price": Decimal(str(o.get("L") or o.get("ap") or "0")),
                        "amount": last_qty,
                        "fee": Decimal(str(o.get("n") or "0")),
                        "fee_currency": o.get("N"),
                        "realized_pnl": Decimal(str(o.get("rp") or "0")),
                    },
                )
            )

    return results


class BinancePrivateStreamClient:
    """Binance Spot / Futures User Data Stream 长连接客户端。"""

    def __init__(
        self,
        *,
        env: AccountEnvironment,
        api_key: str,
        scope: str = "spot",
        keepalive_interval_seconds: float = 1500.0,
        http_client: httpx.AsyncClient | None = None,
        ws_connect: WsConnectFn | None = None,
    ) -> None:
        self.env = env
        self.api_key = api_key
        self.scope = scope.strip().lower()
        if self.scope not in _LISTEN_KEY_PATHS:
            raise ValueError(f"不支持的 Binance User Data Stream 业务线: {scope}")
        self._endpoint = resolve_endpoints("binance", env, business_line=self.scope)
        self._keepalive_interval = keepalive_interval_seconds
        self._owns_http = http_client is None
        proxy_url = (
            os.getenv("EXCHANGE_HTTP_PROXY")
            or os.getenv("HTTPS_PROXY")
            or os.getenv("https_proxy")
            or ""
        ).strip()
        self._http = http_client or httpx.AsyncClient(
            timeout=10.0,
            **({"proxy": proxy_url} if proxy_url else {}),
        )
        self._ws_connect = ws_connect or websockets.connect
        self._listen_key: str | None = None

    async def create_listen_key(self) -> str:
        """向 Binance REST 申请新的 listenKey。"""
        path = _LISTEN_KEY_PATHS[self.scope]
        resp = await self._http.post(
            f"{self._endpoint.rest_url}{path}",
            headers={"X-MBX-APIKEY": self.api_key},
        )
        if resp.status_code in {401, 403}:
            raise ExchangeAuthError("Binance API Key 无效或已失效", exchange="binance")
        if resp.status_code >= 400:
            raise map_exchange_exception(
                RuntimeError(resp.text),
                exchange="binance",
                raw_code=str(resp.status_code),
                raw_message=resp.text,
            )
        payload = resp.json()
        key = str(payload.get("listenKey") or "")
        if not key:
            raise ExchangeAuthError("Binance 未返回有效 listenKey", exchange="binance")
        self._listen_key = key
        return key

    async def keepalive_listen_key(self) -> None:
        """定时续期当前 listenKey 防止 60 分钟过期。"""
        if not self._listen_key:
            return
        path = _LISTEN_KEY_PATHS[self.scope]
        resp = await self._http.put(
            f"{self._endpoint.rest_url}{path}",
            params={"listenKey": self._listen_key},
            headers={"X-MBX-APIKEY": self.api_key},
        )
        if resp.status_code in {401, 403}:
            raise ExchangeAuthError("Binance API Key 在续期时失效", exchange="binance")
        if resp.status_code >= 400:
            raise ConnectionError(f"listenKey keepalive failed: {resp.status_code}")

    async def delete_listen_key(self) -> None:
        if not self._listen_key:
            return
        path = _LISTEN_KEY_PATHS[self.scope]
        with contextlib.suppress(Exception):
            await self._http.delete(
                f"{self._endpoint.rest_url}{path}",
                params={"listenKey": self._listen_key},
                headers={"X-MBX-APIKEY": self.api_key},
            )
        self._listen_key = None

    def build_ws_url(self, listen_key: str) -> str:
        base = (self._endpoint.private_ws_url or self._endpoint.public_ws_url).rstrip("/")
        return f"{base}/ws/{listen_key}"

    async def listen(self, stop_event: asyncio.Event) -> AsyncIterator[ParsedPrivateMessage]:
        """建立 User Data Stream 连接、启动续期协程并持续产出标准化私有事件。"""
        listen_key = await self.create_listen_key()
        ws_url = self.build_ws_url(listen_key)

        async def _keepalive_loop(stop_ev: asyncio.Event) -> None:
            while not stop_ev.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_ev.wait(), timeout=self._keepalive_interval)
                if stop_ev.is_set():
                    break
                await self.keepalive_listen_key()

        local_stop = asyncio.Event()
        keepalive_err: BaseException | None = None

        async def _keepalive_runner(stop_ev: asyncio.Event) -> None:
            nonlocal keepalive_err
            try:
                await _keepalive_loop(stop_ev)
            except asyncio.CancelledError:
                raise
            except BaseException as exc:  # noqa: BLE001
                keepalive_err = exc
                logger.warning(
                    "binance_listen_key_keepalive_failed",
                    scope=self.scope,
                    error=str(exc),
                )
                stop_ev.set()

        keepalive_task = asyncio.create_task(_keepalive_runner(local_stop))
        try:
            async with self._ws_connect(ws_url) as ws:
                while not stop_event.is_set() and not local_stop.is_set():
                    try:
                        raw_text = await asyncio.wait_for(ws.recv(), timeout=15.0)
                    except TimeoutError:
                        if keepalive_err is not None:
                            raise keepalive_err
                        continue
                    data = json.loads(raw_text)
                    if isinstance(data, dict):
                        for msg in parse_binance_user_event(data):
                            yield msg
                if keepalive_err is not None:
                    raise keepalive_err
        finally:
            local_stop.set()
            keepalive_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await keepalive_task
            await self.delete_listen_key()

    async def close(self) -> None:
        await self.delete_listen_key()
        if self._owns_http:
            await self._http.aclose()
