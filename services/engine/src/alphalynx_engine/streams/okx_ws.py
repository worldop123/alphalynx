"""OKX V5 私有 WebSocket 客户端（login + account/positions/orders/balance_and_position）。"""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import time
from collections.abc import AsyncIterator, Callable
from decimal import Decimal
from typing import Any

import websockets
from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.types import ZERO, to_utc_ms, utc_now

from alphalynx_engine.exchanges.endpoints import resolve_endpoints
from alphalynx_engine.exchanges.exceptions import ExchangeAuthError
from alphalynx_engine.streams.binance_ws import ParsedPrivateMessage

WsConnectFn = Callable[[str], Any]

_OKX_AUTH_ERROR_CODES = frozenset(
    {"60001", "60002", "60003", "60004", "60005", "60006", "60007", "60008", "60009"}
)


def parse_okx_private_event(raw: dict[str, Any]) -> list[ParsedPrivateMessage]:
    """将 OKX 私有频道推送帧转换为平台标准化私有事件。"""
    arg = raw.get("arg") or {}
    channel = str(arg.get("channel") or "")
    rows = raw.get("data") or []
    if not rows or not channel:
        return []

    now_ms = to_utc_ms(utc_now())
    parsed: list[ParsedPrivateMessage] = []

    if channel in {"account", "balance_and_position"}:
        balances: list[dict[str, Any]] = []
        positions: list[dict[str, Any]] = []
        for item in rows:
            ts = int(item.get("uTime") or item.get("pTime") or now_ms)
            details = item.get("details") or item.get("balData") or []
            for d in details:
                eq = Decimal(str(d.get("eq") or d.get("cashBal") or "0"))
                avail = Decimal(str(d.get("availBal") or d.get("availEq") or eq))
                balances.append(
                    {
                        "currency": str(d.get("ccy") or ""),
                        "free": avail,
                        "used": max(ZERO, eq - avail),
                        "total": eq,
                    }
                )
            for p in item.get("posData") or []:
                pos_qty = Decimal(str(p.get("pos") or "0"))
                raw_side = str(p.get("posSide") or "").strip().lower()
                resolved_side = raw_side if raw_side in {"long", "short"} else ("long" if pos_qty >= ZERO else "short")
                positions.append(
                    {
                        "symbol": str(p.get("instId") or ""),
                        "side": resolved_side,
                        "contracts": abs(pos_qty),
                        "entry_price": Decimal(str(p.get("avgPx") or "0")),
                        "unrealized_pnl": Decimal(str(p.get("upl") or "0")),
                    }
                )
            if balances:
                parsed.append(
                    ParsedPrivateMessage(
                        event_type="balance_update",
                        exchange_ts=ts,
                        symbol=None,
                        payload={"balances": balances},
                    )
                )
            if positions:
                parsed.append(
                    ParsedPrivateMessage(
                        event_type="position_update",
                        exchange_ts=ts,
                        symbol=None,
                        payload={"positions": positions},
                    )
                )
    elif channel == "positions":
        positions_list: list[dict[str, Any]] = []
        latest_ts = now_ms
        for p in rows:
            latest_ts = int(p.get("uTime") or now_ms)
            pos_qty = Decimal(str(p.get("pos") or "0"))
            raw_side = str(p.get("posSide") or "").strip().lower()
            resolved_side = raw_side if raw_side in {"long", "short"} else ("long" if pos_qty >= ZERO else "short")
            positions_list.append(
                {
                    "symbol": str(p.get("instId") or ""),
                    "side": resolved_side,
                    "contracts": abs(pos_qty),
                    "entry_price": Decimal(str(p.get("avgPx") or "0")),
                    "mark_price": Decimal(str(p.get("markPx") or "0")),
                    "liquidation_price": (Decimal(str(p["liqPx"])) if p.get("liqPx") else None),
                    "leverage": Decimal(str(p.get("lever") or "1")),
                    "unrealized_pnl": Decimal(str(p.get("upl") or "0")),
                    "margin_mode": str(p.get("mgnMode") or "cross").lower(),
                }
            )
        parsed.append(
            ParsedPrivateMessage(
                event_type="position_update",
                exchange_ts=latest_ts,
                symbol=None,
                payload={"positions": positions_list},
            )
        )
    elif channel == "orders":
        for o in rows:
            ts = int(o.get("uTime") or o.get("cTime") or now_ms)
            inst_id = str(o.get("instId") or "")
            parsed.append(
                ParsedPrivateMessage(
                    event_type="order_update",
                    exchange_ts=ts,
                    symbol=inst_id,
                    payload={
                        "order": {
                            "order_id": str(o.get("ordId") or ""),
                            "client_order_id": o.get("clOrdId") or None,
                            "symbol": inst_id,
                            "side": str(o.get("side") or "buy").lower(),
                            "order_type": str(o.get("ordType") or "limit").lower(),
                            "status": str(o.get("state") or "live").lower(),
                            "amount": Decimal(str(o.get("sz") or "0")),
                            "filled": Decimal(str(o.get("accFillSz") or "0")),
                            "price": Decimal(str(o["px"])) if o.get("px") else None,
                            "average_price": Decimal(str(o["avgPx"])) if o.get("avgPx") else None,
                        }
                    },
                )
            )
            fill_sz = Decimal(str(o.get("fillSz") or "0"))
            if fill_sz > ZERO:
                parsed.append(
                    ParsedPrivateMessage(
                        event_type="trade_fill",
                        exchange_ts=int(o.get("fillTime") or ts),
                        symbol=inst_id,
                        payload={
                            "trade_id": str(o.get("tradeId") or ""),
                            "order_id": str(o.get("ordId") or ""),
                            "client_order_id": o.get("clOrdId") or None,
                            "symbol": inst_id,
                            "side": str(o.get("side") or "buy").lower(),
                            "price": Decimal(str(o.get("fillPx") or o.get("avgPx") or "0")),
                            "amount": fill_sz,
                            "fee": Decimal(str(o.get("fillFee") or "0")),
                            "fee_currency": o.get("fillFeeCcy"),
                            "realized_pnl": Decimal(str(o.get("pnl") or "0")),
                        },
                    )
                )
    elif channel == "orders-algo":
        for o in rows:
            ts = int(o.get("uTime") or o.get("cTime") or now_ms)
            inst_id = str(o.get("instId") or "")
            raw_state = str(o.get("state") or "live").lower()
            norm_status = {
                "live": "open",
                "pause": "paused",
                "effective": "filled",
                "partially_effective": "partially_filled",
                "canceled": "canceled",
                "cancelled": "canceled",
                "order_failed": "rejected",
                "partially_failed": "rejected",
            }.get(raw_state, raw_state)
            trig_raw = o.get("tpTriggerPx") or o.get("slTriggerPx") or o.get("triggerPx")
            px_raw = o.get("tpOrdPx") or o.get("slOrdPx") or o.get("ordPx")
            parsed.append(
                ParsedPrivateMessage(
                    event_type="order_update",
                    exchange_ts=ts,
                    symbol=inst_id,
                    payload={
                        "order": {
                            "order_id": str(o.get("algoId") or ""),
                            "client_order_id": o.get("algoClOrdId") or None,
                            "symbol": inst_id,
                            "side": str(o.get("side") or "buy").lower(),
                            "order_type": str(o.get("ordType") or "conditional").lower(),
                            "status": norm_status,
                            "amount": Decimal(str(o.get("sz") or "0")),
                            "filled": Decimal(str(o.get("actualSz") or "0")),
                            "price": Decimal(str(px_raw)) if px_raw and str(px_raw) != "-1" else None,
                            "stop_price": Decimal(str(trig_raw)) if trig_raw else None,
                            "is_algo": True,
                        }
                    },
                )
            )

    return parsed


class OkxPrivateStreamClient:
    """OKX V5 私有 WebSocket 客户端（区分 live / demo wspap 地址）。"""

    def __init__(
        self,
        *,
        env: AccountEnvironment,
        api_key: str,
        api_secret: str,
        passphrase: str,
        heartbeat_interval_seconds: float = 25.0,
        ws_connect: WsConnectFn | None = None,
    ) -> None:
        self.env = env
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self._endpoint = resolve_endpoints("okx", env)
        self._heartbeat_interval = heartbeat_interval_seconds
        self._ws_connect = ws_connect or websockets.connect

    def build_login_payload(self, timestamp: int | None = None) -> dict[str, Any]:
        ts = str(timestamp if timestamp is not None else int(time.time()))
        prehash = f"{ts}GET/users/self/verify"
        digest = hmac.new(
            self.api_secret.encode("utf-8"),
            prehash.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        sign = base64.b64encode(digest).decode("ascii")
        return {
            "op": "login",
            "args": [
                {
                    "apiKey": self.api_key,
                    "passphrase": self.passphrase,
                    "timestamp": ts,
                    "sign": sign,
                }
            ],
        }

    def build_subscribe_payload(self) -> dict[str, Any]:
        return {
            "op": "subscribe",
            "args": [
                {"channel": "account"},
                {"channel": "positions", "instType": "ANY"},
                {"channel": "orders", "instType": "ANY"},
                {"channel": "orders-algo", "instType": "ANY"},
                {"channel": "balance_and_position"},
            ],
        }

    async def listen(self, stop_event: asyncio.Event) -> AsyncIterator[ParsedPrivateMessage]:
        """连接 OKX 私有 WS、完成 login 与 4 频道订阅、维持 ping 心跳并产出标准事件。"""
        ws_url = self._endpoint.private_ws_url or "wss://wspap.okx.com/ws/v5/private"

        async with self._ws_connect(ws_url) as ws:
            await ws.send(json.dumps(self.build_login_payload()))
            login_raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
            login_ack = json.loads(login_raw)
            login_code = str(login_ack.get("code") or "")
            if login_ack.get("event") == "error" or (
                login_ack.get("event") == "login" and login_code != "0"
            ):
                if login_code in _OKX_AUTH_ERROR_CODES:
                    raise ExchangeAuthError(
                        f"OKX 私有 WS 登录鉴权失败: {login_ack.get('msg')}",
                        exchange="okx",
                        raw_code=login_code,
                    )
                raise ConnectionError(f"OKX login error: {login_ack}")

            await ws.send(json.dumps(self.build_subscribe_payload()))

            async def _ping_loop(stop_ev: asyncio.Event) -> None:
                while not stop_ev.is_set():
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop_ev.wait(), timeout=self._heartbeat_interval)
                    if stop_ev.is_set():
                        break
                    await ws.send("ping")

            local_stop = asyncio.Event()
            ping_task = asyncio.create_task(_ping_loop(local_stop))
            try:
                while not stop_event.is_set():
                    raw_frame = await asyncio.wait_for(ws.recv(), timeout=35.0)
                    if raw_frame == "pong":
                        continue
                    data = json.loads(raw_frame)
                    if isinstance(data, dict):
                        if data.get("event") == "error":
                            err_code = str(data.get("code") or "")
                            if err_code in _OKX_AUTH_ERROR_CODES:
                                raise ExchangeAuthError(
                                    f"OKX 私有流权限异常: {data.get('msg')}",
                                    exchange="okx",
                                    raw_code=err_code,
                                )
                            continue
                        for msg in parse_okx_private_event(data):
                            yield msg
            finally:
                local_stop.set()
                ping_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await ping_task
