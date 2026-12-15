"""公共行情 WebSocket 优先采集器与新币上线/下架发现服务。"""

import asyncio
from dataclasses import dataclass

from alphalynx_shared.enums import AccountEnvironment, MarketType
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import to_utc_ms, utc_now

from alphalynx_engine.exchange_adapters.base import ExchangeAdapter
from alphalynx_engine.exchange_adapters.models import InstrumentInfo
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import (
    ChannelSequenceTracker,
    channel_for_public_kline,
    channel_for_public_orderbook,
    channel_for_public_ticker,
)

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class InstrumentDiff:
    """交易所全量交易对同步差异（新币上线与下架）。"""

    listed: tuple[InstrumentInfo, ...]
    delisted: tuple[InstrumentInfo, ...]


class InstrumentSyncService:
    """全市场交易对同步与新币上线/下架自动感知器（服务 Lynx Radar）。"""

    def __init__(
        self,
        *,
        adapter: ExchangeAdapter,
        bus: RedisEventBus,
        seq_tracker: ChannelSequenceTracker,
    ) -> None:
        self._adapter = adapter
        self._bus = bus
        self._seq_tracker = seq_tracker
        self._known: dict[str, InstrumentInfo] = {}

    async def sync_once(self, *, market_type: MarketType | None = None) -> InstrumentDiff:
        """执行一次全量交易对同步并推送新上线/下架事件。"""
        current_list = await self._adapter.load_instruments(market_type=market_type)
        current_map = {item.symbol: item for item in current_list if item.is_active}

        listed = tuple(inst for sym, inst in current_map.items() if sym not in self._known)
        delisted = tuple(inst for sym, inst in self._known.items() if sym not in current_map)
        self._known = current_map

        now_ms = to_utc_ms(utc_now())
        for inst in listed:
            env = await self._seq_tracker.build_envelope(
                channel="radar:instruments",
                event_type="instrument_listing",
                environment=AccountEnvironment.LIVE,
                event_ts_ms=now_ms,
                payload=inst,
            )
            await self._bus.publish(env)

        for inst in delisted:
            env = await self._seq_tracker.build_envelope(
                channel="radar:instruments",
                event_type="instrument_delisting",
                environment=AccountEnvironment.LIVE,
                event_ts_ms=now_ms,
                payload=inst,
            )
            await self._bus.publish(env)

        return InstrumentDiff(listed=listed, delisted=delisted)


class PublicMarketDataService:
    """公共行情采集器：REST 初始快照 + WebSocket 主链路 + 断线指数退避重连。"""

    def __init__(
        self,
        *,
        adapter: ExchangeAdapter,
        bus: RedisEventBus,
        seq_tracker: ChannelSequenceTracker,
    ) -> None:
        self._adapter = adapter
        self._bus = bus
        self._seq_tracker = seq_tracker

    async def publish_initial_snapshots(
        self,
        symbol: str,
        *,
        timeframe: str = "1m",
        orderbook_limit: int = 20,
    ) -> None:
        """首次订阅时通过 REST 拉取 Ticker/K线/深度初始快照并立即推送。"""
        ticker, klines, orderbook = await asyncio.gather(
            self._adapter.fetch_ticker(symbol),
            self._adapter.fetch_ohlcv(symbol, timeframe, limit=100),
            self._adapter.fetch_orderbook(symbol, limit=orderbook_limit),
        )
        ex = self._adapter.exchange_id.value

        await self._bus.publish(
            await self._seq_tracker.build_envelope(
                channel=channel_for_public_ticker(ex, symbol),
                event_type="ticker_snapshot",
                environment=self._adapter.environment,
                event_ts_ms=ticker.event_ts_ms,
                payload=ticker,
            )
        )
        if klines:
            await self._bus.publish(
                await self._seq_tracker.build_envelope(
                    channel=channel_for_public_kline(ex, symbol, timeframe),
                    event_type="kline_snapshot",
                    environment=self._adapter.environment,
                    event_ts_ms=klines[-1].open_time_ms,
                    payload={"symbol": symbol, "timeframe": timeframe, "klines": klines},
                )
            )
        await self._bus.publish(
            await self._seq_tracker.build_envelope(
                channel=channel_for_public_orderbook(ex, symbol),
                event_type="orderbook_snapshot",
                environment=self._adapter.environment,
                event_ts_ms=orderbook.event_ts_ms,
                payload=orderbook,
            )
        )

    async def stream_ticker_once(self, symbol: str) -> None:
        """从 WS 消费一帧 Ticker 并推入实时总线。"""
        ticker = await self._adapter.watch_ticker(symbol)
        env = await self._seq_tracker.build_envelope(
            channel=channel_for_public_ticker(self._adapter.exchange_id.value, symbol),
            event_type="ticker",
            environment=self._adapter.environment,
            event_ts_ms=ticker.event_ts_ms,
            payload=ticker,
        )
        await self._bus.publish(env)

    async def stream_orderbook_once(self, symbol: str, *, limit: int = 20) -> None:
        """从 WS 消费一帧盘口深度并推入实时总线。"""
        book = await self._adapter.watch_orderbook(symbol, limit=limit)
        env = await self._seq_tracker.build_envelope(
            channel=channel_for_public_orderbook(self._adapter.exchange_id.value, symbol),
            event_type="orderbook",
            environment=self._adapter.environment,
            event_ts_ms=book.event_ts_ms,
            payload=book,
        )
        await self._bus.publish(env)

    async def run_ticker_loop(
        self,
        symbol: str,
        stop_event: asyncio.Event,
        *,
        reconnect_base_delay: float = 0.5,
    ) -> None:
        """持续运行公共 Ticker WebSocket 监听循环（支持优雅停机与断线重连）。"""
        attempt = 0
        while not stop_event.is_set():
            try:
                await self.stream_ticker_once(symbol)
                attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                attempt += 1
                delay = min(15.0, reconnect_base_delay * (2 ** min(attempt - 1, 5)))
                logger.warning(
                    "public_ws_ticker_reconnecting",
                    exchange=self._adapter.exchange_id.value,
                    symbol=symbol,
                    attempt=attempt,
                    delay_seconds=delay,
                    error_type=type(exc).__name__,
                )
                await asyncio.sleep(delay)
