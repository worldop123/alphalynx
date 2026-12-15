"""基于 CCXT Pro 的通用交易所私有数据流客户端（Bybit/Bitget/Deribit 等）。"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.types import ZERO, to_utc_ms, utc_now

from alphalynx_engine.exchanges.endpoints import resolve_endpoints
from alphalynx_engine.exchanges.exceptions import ExchangeAuthError, map_exchange_exception
from alphalynx_engine.streams.binance_ws import ParsedPrivateMessage


class CcxtProPrivateStreamClient:
    """基于 CCXT Pro 的通用交易所私有 WebSocket 流监听器。"""

    def __init__(
        self,
        *,
        exchange: str,
        env: AccountEnvironment,
        api_key: str,
        api_secret: str,
        passphrase: str | None = None,
        ws_client: Any | None = None,
    ) -> None:
        self.exchange = exchange.strip().lower()
        self.env = env
        self._api_key = api_key
        self._api_secret = api_secret
        self._passphrase = passphrase
        self._ws_client = ws_client

    def _ensure_client(self) -> Any:
        if self._ws_client is not None:
            return self._ws_client
        import ccxt.pro as ccxt_pro  # type: ignore[import-untyped]

        cls = getattr(ccxt_pro, self.exchange, None)
        if cls is None:
            raise ValueError(f"CCXT Pro 不支持交易所 {self.exchange}")
        cfg: dict[str, Any] = {
            "apiKey": self._api_key,
            "secret": self._api_secret,
            "enableRateLimit": True,
        }
        if self._passphrase:
            cfg["password"] = self._passphrase
        try:
            spec = resolve_endpoints(self.exchange, self.env)
            if spec.headers:
                cfg["headers"] = dict(spec.headers)
        except Exception:  # noqa: BLE001, S110
            pass
        client = cls(cfg)
        if self.env in {AccountEnvironment.DEMO, AccountEnvironment.TESTNET} and hasattr(
            client, "set_sandbox_mode"
        ):
            client.set_sandbox_mode(True)
        self._ws_client = client
        return client

    async def listen(self, stop_event: asyncio.Event) -> AsyncIterator[ParsedPrivateMessage]:
        """并发运行余额、持仓、订单与成交 4 个 CCXT Pro 监听协程并聚合输出。"""
        client = self._ensure_client()
        queue: asyncio.Queue[ParsedPrivateMessage | BaseException] = asyncio.Queue()

        async def _watch_balance() -> None:
            while not stop_event.is_set():
                raw = await client.watch_balance()
                free_map = raw.get("free") or {}
                used_map = raw.get("used") or {}
                total_map = raw.get("total") or {}
                balances = [
                    {
                        "currency": ccy,
                        "free": Decimal(str(free_map.get(ccy) or "0")),
                        "used": Decimal(str(used_map.get(ccy) or "0")),
                        "total": Decimal(str(total_map.get(ccy) or "0")),
                    }
                    for ccy in sorted(set(free_map) | set(total_map))
                ]
                await queue.put(
                    ParsedPrivateMessage(
                        event_type="balance_update",
                        exchange_ts=to_utc_ms(utc_now()),
                        symbol=None,
                        payload={"balances": balances},
                    )
                )
                await asyncio.sleep(0)

        async def _watch_positions() -> None:
            if not hasattr(client, "watch_positions"):
                return
            while not stop_event.is_set():
                rows = await client.watch_positions()
                if not rows:
                    await asyncio.sleep(0.01)
                    continue
                positions = []
                for p in rows:
                    raw_side = str(p.get("side") or "").strip().lower()
                    if raw_side not in {"long", "short"}:
                        raw_pos = Decimal(str((p.get("info") or {}).get("pos") or p.get("contracts") or "0"))
                        raw_side = "long" if raw_pos >= Decimal("0") else "short"
                    positions.append(
                        {
                            "symbol": str(p.get("symbol") or ""),
                            "side": raw_side,
                            "contracts": abs(Decimal(str(p.get("contracts") or "0"))),
                            "entry_price": Decimal(str(p.get("entryPrice") or "0")),
                            "mark_price": Decimal(str(p.get("markPrice") or "0")),
                            "liquidation_price": (
                                Decimal(str(p["liquidationPrice"]))
                                if p.get("liquidationPrice") is not None
                                else None
                            ),
                            "leverage": Decimal(str(p.get("leverage") or "1")),
                            "unrealized_pnl": Decimal(str(p.get("unrealizedPnl") or "0")),
                            "margin_mode": str(p.get("marginMode") or "cross").lower(),
                        }
                    )
                await queue.put(
                    ParsedPrivateMessage(
                        event_type="position_update",
                        exchange_ts=to_utc_ms(utc_now()),
                        symbol=None,
                        payload={"positions": positions},
                    )
                )

        async def _watch_orders() -> None:
            while not stop_event.is_set():
                rows = await client.watch_orders()
                if not rows:
                    await asyncio.sleep(0.01)
                    continue
                for o in rows:
                    sym = str(o.get("symbol") or "")
                    await queue.put(
                        ParsedPrivateMessage(
                            event_type="order_update",
                            exchange_ts=int(o.get("timestamp") or to_utc_ms(utc_now())),
                            symbol=sym,
                            payload={
                                "order": {
                                    "order_id": str(o.get("id") or ""),
                                    "client_order_id": o.get("clientOrderId"),
                                    "symbol": sym,
                                    "side": str(o.get("side") or "buy").lower(),
                                    "order_type": str(o.get("type") or "limit").lower(),
                                    "status": str(o.get("status") or "open").lower(),
                                    "amount": Decimal(str(o.get("amount") or "0")),
                                    "filled": Decimal(str(o.get("filled") or "0")),
                                    "price": (
                                        Decimal(str(o["price"]))
                                        if o.get("price") is not None
                                        else None
                                    ),
                                }
                            },
                        )
                    )

        async def _watch_trades() -> None:
            if not hasattr(client, "watch_my_trades"):
                return
            while not stop_event.is_set():
                rows = await client.watch_my_trades()
                if not rows:
                    await asyncio.sleep(0.01)
                    continue
                for t in rows:
                    sym = str(t.get("symbol") or "")
                    fee_obj = t.get("fee") or {}
                    await queue.put(
                        ParsedPrivateMessage(
                            event_type="trade_fill",
                            exchange_ts=int(t.get("timestamp") or to_utc_ms(utc_now())),
                            symbol=sym,
                            payload={
                                "trade_id": str(t.get("id") or ""),
                                "order_id": str(t.get("order") or ""),
                                "symbol": sym,
                                "side": str(t.get("side") or "buy").lower(),
                                "price": Decimal(str(t.get("price") or "0")),
                                "amount": Decimal(str(t.get("amount") or "0")),
                                "fee": Decimal(str(fee_obj.get("cost") or ZERO)),
                                "fee_currency": fee_obj.get("currency"),
                            },
                        )
                    )

        async def _run_sub(coro: Any) -> None:
            try:
                await coro
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                mapped = map_exchange_exception(exc, exchange=self.exchange)
                await queue.put(mapped)

        tasks = [
            asyncio.create_task(_run_sub(_watch_balance())),
            asyncio.create_task(_run_sub(_watch_positions())),
            asyncio.create_task(_run_sub(_watch_orders())),
            asyncio.create_task(_run_sub(_watch_trades())),
        ]
        try:
            while not stop_event.is_set():
                item = await queue.get()
                if isinstance(item, ExchangeAuthError):
                    raise item
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            for t in tasks:
                t.cancel()
            for t in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await t

    async def close(self) -> None:
        if self._ws_client is not None and hasattr(self._ws_client, "close"):
            await self._ws_client.close()
