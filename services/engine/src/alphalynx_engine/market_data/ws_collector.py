"""CCXT Pro WebSocket 去重公共行情采集器。

核心能力：
1. 订阅 ticker / K 线 / 深度 / 成交 / 资金费率 / 标记价格 6 类 WebSocket 数据流。
2. 按 (exchange, symbol, data_type, timeframe) 引用计数去重：多机器人共享同一条订阅链路。
3. 断线自动指数退避重连，重连后自动调用 REST 适配器补齐缺失 K 线。
4. 实时执行时间戳断档与价格跳变质量检查，写入 Redis + TimescaleDB 并上报 Prometheus 指标。
"""

import asyncio
import contextlib
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import ONE, ZERO, from_utc_ms, to_utc_ms, utc_now

from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.types import (
    FundingRateInfo,
    MarkPriceInfo,
    OhlcvCandle,
    OrderBookLevel,
    OrderBookSnapshot,
    TickerInfo,
)
from alphalynx_engine.market_data.metrics import (
    MARKET_ACTIVE_SUBSCRIPTIONS,
    MARKET_MESSAGE_LATENCY_MS,
    MARKET_WS_RECONNECT_TOTAL,
)
from alphalynx_engine.market_data.quality import DataQualityChecker, timeframe_to_ms
from alphalynx_engine.market_data.storage import MarketDataStore

logger = get_logger(__name__)


def _d(val: Any, default: Decimal | None = None) -> Decimal | None:
    if val is None or val == "":
        return default
    return Decimal(str(val))


def _d_req(val: Any, default: Decimal = ZERO) -> Decimal:
    parsed = _d(val, default)
    return parsed if parsed is not None else default


@dataclass(frozen=True, slots=True)
class SubscriptionKey:
    """公共行情去重订阅键（多机器人同键共享同一路 WS 监听任务）。"""

    exchange: str
    symbol: str
    data_type: str  # ticker | kline | orderbook | trade | funding_rate | mark_price
    timeframe: str = ""

    def normalized(self) -> "SubscriptionKey":
        return SubscriptionKey(
            exchange=self.exchange.strip().lower(),
            symbol=self.symbol.strip(),
            data_type=self.data_type.strip().lower(),
            timeframe=self.timeframe.strip(),
        )


class CcxtProMarketCollector:
    """基于 CCXT Pro WebSocket 与 REST 补全的多交易所公共行情采集器。"""

    def __init__(
        self,
        *,
        store: MarketDataStore,
        rest_adapters: dict[str, ExchangeAdapter] | None = None,
        ws_clients: dict[str, Any] | None = None,
        quality_checker: DataQualityChecker | None = None,
        reconnect_base_delay: float = 0.25,
        reconnect_max_delay: float = 15.0,
    ) -> None:
        self._store = store
        self._rest_adapters: dict[str, ExchangeAdapter] = {
            k.lower(): v for k, v in (rest_adapters or {}).items()
        }
        self._ws_clients: dict[str, Any] = {k.lower(): v for k, v in (ws_clients or {}).items()}
        self._quality = quality_checker or DataQualityChecker()
        self._reconnect_base = reconnect_base_delay
        self._reconnect_max = reconnect_max_delay

        self._subscribers: dict[SubscriptionKey, set[str]] = defaultdict(set)
        self._tasks: dict[SubscriptionKey, asyncio.Task[None]] = {}
        self._last_kline_ts_ms: dict[tuple[str, str, str], int] = {}
        self._lock = asyncio.Lock()

    def register_exchange(
        self,
        exchange: str,
        *,
        rest_adapter: ExchangeAdapter,
        ws_client: Any | None = None,
    ) -> None:
        """动态注册某交易所的 REST 适配器与 CCXT Pro WS 客户端。"""
        norm = exchange.strip().lower()
        self._rest_adapters[norm] = rest_adapter
        if ws_client is not None:
            self._ws_clients[norm] = ws_client

    def _get_ws_client(self, exchange: str) -> Any:
        client = self._ws_clients.get(exchange)
        if client is not None:
            return client
        import ccxt.pro as ccxt_pro  # type: ignore[import-untyped]

        cls = getattr(ccxt_pro, exchange, None)
        if cls is None:
            raise ValueError(f"CCXT Pro 不支持交易所 {exchange}")
        client = cls({"enableRateLimit": True})
        self._ws_clients[exchange] = client
        return client

    def get_active_subscriptions(self) -> dict[SubscriptionKey, int]:
        """返回每个去重订阅键当前的引用计数（即订阅它的机器人/消费者数量）。"""
        return {key: len(ids) for key, ids in self._subscribers.items() if ids}

    async def subscribe(
        self,
        key: SubscriptionKey,
        subscriber_id: str,
        *,
        start_loop: bool = True,
    ) -> bool:
        """订阅指定行情流；仅当首次引用时启动后台 WS 任务，返回是否新建底层流。"""
        norm_key = key.normalized()
        created_new = False
        async with self._lock:
            subs = self._subscribers[norm_key]
            was_empty = len(subs) == 0
            subs.add(subscriber_id)
            if was_empty:
                created_new = True
                self._update_subscription_gauge(norm_key.exchange, norm_key.data_type)
                if start_loop and norm_key not in self._tasks:
                    self._tasks[norm_key] = asyncio.create_task(
                        self._watch_loop(norm_key),
                        name=f"ws:{norm_key.exchange}:{norm_key.data_type}:{norm_key.symbol}",
                    )
        return created_new

    async def unsubscribe(self, key: SubscriptionKey, subscriber_id: str) -> bool:
        """退订指定行情流；仅当引用归零时停止后台 WS 任务，返回是否销毁底层流。"""
        norm_key = key.normalized()
        stopped = False
        task_to_cancel: asyncio.Task[None] | None = None
        async with self._lock:
            subs = self._subscribers.get(norm_key)
            if not subs:
                return False
            subs.discard(subscriber_id)
            if not subs:
                self._subscribers.pop(norm_key, None)
                task_to_cancel = self._tasks.pop(norm_key, None)
                stopped = True
                self._update_subscription_gauge(norm_key.exchange, norm_key.data_type)

        if task_to_cancel is not None:
            task_to_cancel.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task_to_cancel
        return stopped

    def _update_subscription_gauge(self, exchange: str, data_type: str) -> None:
        count = sum(
            1
            for k, subs in self._subscribers.items()
            if k.exchange == exchange and k.data_type == data_type and subs
        )
        MARKET_ACTIVE_SUBSCRIPTIONS.labels(exchange=exchange, channel_type=data_type).set(count)

    async def _watch_loop(self, key: SubscriptionKey) -> None:
        """单路去重 WS 循环：含断线重连、REST K 线补齐与质量检查。"""
        attempt = 0
        needs_backfill = key.data_type == "kline"
        while True:
            try:
                if needs_backfill and key.data_type == "kline":
                    await self.backfill_missing_klines(
                        key.exchange,
                        key.symbol,
                        key.timeframe or "1m",
                    )
                    needs_backfill = False

                await self.consume_once(key)
                attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                attempt += 1
                needs_backfill = True
                MARKET_WS_RECONNECT_TOTAL.labels(
                    exchange=key.exchange,
                    channel_type=key.data_type,
                    reason=type(exc).__name__,
                ).inc()
                delay = min(
                    self._reconnect_max,
                    self._reconnect_base * (2 ** min(attempt - 1, 6)),
                )
                logger.warning(
                    "ccxt_pro_ws_reconnecting",
                    exchange=key.exchange,
                    symbol=key.symbol,
                    data_type=key.data_type,
                    attempt=attempt,
                    delay_seconds=delay,
                    error_type=type(exc).__name__,
                )
                await asyncio.sleep(delay)

    async def backfill_missing_klines(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        *,
        fallback_limit: int = 100,
    ) -> int:
        """断线重连或断档时使用 REST fetch_ohlcv 补齐缺失 K 线并入库。"""
        norm_ex = exchange.strip().lower()
        adapter = self._rest_adapters.get(norm_ex)
        if adapter is None:
            return 0

        last_ts = self._last_kline_ts_ms.get((norm_ex, symbol, timeframe))
        since_dt = from_utc_ms(last_ts) if last_ts is not None else None
        bars = await adapter.fetch_ohlcv(
            symbol,
            timeframe,
            since=since_dt,
            limit=fallback_limit,
        )
        if not bars:
            return 0
        self._last_kline_ts_ms[(norm_ex, symbol, timeframe)] = to_utc_ms(bars[-1].timestamp)
        await self._store.publish_ohlcv(norm_ex, symbol, timeframe, bars, persist=True)
        return len(bars)

    async def consume_once(self, key: SubscriptionKey) -> None:
        """消费一帧 CCXT Pro WS 消息，执行质量检查、存储推送与延迟打点。"""
        norm = key.normalized()
        ws_client = self._get_ws_client(norm.exchange)
        now_ms = to_utc_ms(utc_now())

        if norm.data_type == "ticker":
            raw = await ws_client.watch_ticker(norm.symbol)
            ts_ms = int(raw.get("timestamp") or now_ms)
            last_px = _d(raw.get("last"))
            if last_px is not None:
                self._quality.check_price_spike(
                    exchange=norm.exchange, symbol=norm.symbol, price=last_px, data_type="ticker"
                )
            ticker = TickerInfo(
                symbol=norm.symbol,
                last=last_px,
                bid=_d(raw.get("bid")),
                ask=_d(raw.get("ask")),
                high_24h=_d(raw.get("high")),
                low_24h=_d(raw.get("low")),
                volume_24h=_d(raw.get("baseVolume")),
                quote_volume_24h=_d(raw.get("quoteVolume")),
                timestamp=from_utc_ms(ts_ms),
            )
            await self._store.publish_ticker(norm.exchange, ticker)
            self._record_latency(norm.exchange, "ticker", ts_ms)
            return

        if norm.data_type == "kline":
            tf = norm.timeframe or "1m"
            rows: list[list[Any]] = await ws_client.watch_ohlcv(norm.symbol, tf)
            bars: list[OhlcvCandle] = []
            for row in rows:
                bar_ts = int(row[0])
                close_px = _d_req(row[4], ONE)
                anomaly = self._quality.check_kline_timestamp(
                    exchange=norm.exchange,
                    symbol=norm.symbol,
                    timeframe=tf,
                    open_time_ms=bar_ts,
                )
                if anomaly is not None and anomaly.expected_ms is not None:
                    # 发现时间戳断档，立即触发一次 REST 补洞
                    await self.backfill_missing_klines(
                        norm.exchange,
                        norm.symbol,
                        tf,
                        fallback_limit=max(
                            10,
                            (bar_ts - anomaly.expected_ms) // timeframe_to_ms(tf) + 5,
                        ),
                    )
                self._quality.check_price_spike(
                    exchange=norm.exchange, symbol=norm.symbol, price=close_px, data_type="kline"
                )
                bars.append(
                    OhlcvCandle(
                        timestamp=from_utc_ms(bar_ts),
                        open=_d_req(row[1]),
                        high=_d_req(row[2]),
                        low=_d_req(row[3]),
                        close=close_px,
                        volume=_d_req(row[5]),
                    )
                )
            if bars:
                last_bar_ms = to_utc_ms(bars[-1].timestamp)
                self._last_kline_ts_ms[(norm.exchange, norm.symbol, tf)] = last_bar_ms
                await self._store.publish_ohlcv(norm.exchange, norm.symbol, tf, bars, persist=True)
                self._record_latency(norm.exchange, "kline", last_bar_ms)
            return

        if norm.data_type == "orderbook":
            raw = await ws_client.watch_order_book(norm.symbol, 20)
            ts_ms = int(raw.get("timestamp") or now_ms)
            bids = tuple(
                OrderBookLevel(price=_d_req(lvl[0]), amount=_d_req(lvl[1]))
                for lvl in (raw.get("bids") or [])[:20]
            )
            asks = tuple(
                OrderBookLevel(price=_d_req(lvl[0]), amount=_d_req(lvl[1]))
                for lvl in (raw.get("asks") or [])[:20]
            )
            book = OrderBookSnapshot(
                symbol=norm.symbol,
                bids=bids,
                asks=asks,
                timestamp=from_utc_ms(ts_ms),
                nonce=raw.get("nonce"),
            )
            await self._store.publish_orderbook(norm.exchange, book)
            self._record_latency(norm.exchange, "orderbook", ts_ms)
            return

        if norm.data_type == "trade":
            raw_trades: list[dict[str, Any]] = await ws_client.watch_trades(norm.symbol)
            cleaned_trades: list[dict[str, Any]] = []
            for t in raw_trades:
                px = _d_req(t.get("price"))
                self._quality.check_price_spike(
                    exchange=norm.exchange, symbol=norm.symbol, price=px, data_type="trade"
                )
                cleaned_trades.append(
                    {
                        "id": str(t.get("id") or ""),
                        "side": str(t.get("side") or "buy"),
                        "price": px,
                        "amount": _d_req(t.get("amount")),
                        "timestamp": int(t.get("timestamp") or now_ms),
                    }
                )
            await self._store.publish_trades(norm.exchange, norm.symbol, cleaned_trades)
            last_ts = int(cleaned_trades[-1]["timestamp"]) if cleaned_trades else now_ms
            self._record_latency(norm.exchange, "trade", last_ts)
            return

        if norm.data_type == "funding_rate":
            raw = await ws_client.watch_funding_rate(norm.symbol)
            ts_ms = int(raw.get("timestamp") or now_ms)
            info = FundingRateInfo(
                symbol=norm.symbol,
                funding_rate=_d_req(raw.get("fundingRate")),
                next_funding_rate=_d(raw.get("nextFundingRate")),
                funding_timestamp=(
                    from_utc_ms(int(raw["fundingTimestamp"]))
                    if raw.get("fundingTimestamp")
                    else from_utc_ms(ts_ms)
                ),
                next_funding_timestamp=(
                    from_utc_ms(int(raw["nextFundingTimestamp"]))
                    if raw.get("nextFundingTimestamp")
                    else None
                ),
                mark_price=_d(raw.get("markPrice")),
                index_price=_d(raw.get("indexPrice")),
                timestamp=from_utc_ms(ts_ms),
            )
            await self._store.publish_funding_rate(norm.exchange, info, persist=True)
            self._record_latency(norm.exchange, "funding_rate", ts_ms)
            return

        if norm.data_type == "mark_price":
            if hasattr(ws_client, "watch_mark_price"):
                raw = await ws_client.watch_mark_price(norm.symbol)
            else:
                raw = await ws_client.watch_funding_rate(norm.symbol)
            ts_ms = int(raw.get("timestamp") or now_ms)
            mark_px = _d_req(raw.get("markPrice") or raw.get("last"))
            self._quality.check_price_spike(
                exchange=norm.exchange, symbol=norm.symbol, price=mark_px, data_type="mark_price"
            )
            mp = MarkPriceInfo(
                symbol=norm.symbol,
                mark_price=mark_px,
                index_price=_d(raw.get("indexPrice")),
                timestamp=from_utc_ms(ts_ms),
            )
            await self._store.publish_mark_price(norm.exchange, mp)
            self._record_latency(norm.exchange, "mark_price", ts_ms)
            return

        raise ValueError(f"不支持的公共行情订阅类型: {norm.data_type}")

    def _record_latency(self, exchange: str, data_type: str, event_ts_ms: int) -> None:
        now_ms = to_utc_ms(utc_now())
        latency = float(max(0, now_ms - event_ts_ms))
        MARKET_MESSAGE_LATENCY_MS.labels(exchange=exchange, channel_type=data_type).observe(latency)

    async def close(self) -> None:
        """优雅关闭所有活跃去重 WS 订阅任务及底层客户端连接。"""
        tasks = list(self._tasks.values())
        self._tasks.clear()
        self._subscribers.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for client in self._ws_clients.values():
            if hasattr(client, "close"):
                await client.close()
