"""供策略与回测引擎调用的公共行情内部 Python 接口。"""

from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import Asset, Market
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_engine.exchanges.types import OhlcvCandle
from alphalynx_engine.market_data.indicators import (
    IncrementalIndicatorEngine,
    compute_indicators_batch,
)
from alphalynx_engine.market_data.storage import MarketDataStore
from alphalynx_engine.market_data.ws_collector import CcxtProMarketCollector, SubscriptionKey


class StrategyMarketDataClient:
    """面向策略与回测模块的统一行情读取、去重订阅与指标计算客户端。"""

    def __init__(
        self,
        *,
        store: MarketDataStore,
        collector: CcxtProMarketCollector | None = None,
    ) -> None:
        self._store = store
        self._collector = collector

    async def subscribe_bot_feeds(
        self,
        *,
        bot_id: str,
        exchange: str,
        symbol: str,
        timeframe: str = "1m",
        include_orderbook: bool = False,
        include_funding: bool = False,
        start_loop: bool = True,
    ) -> None:
        """为机器人按去重键订阅所需公共行情流（多机器人自动共享底层连接）。"""
        if self._collector is None:
            return
        keys = [
            SubscriptionKey(exchange=exchange, symbol=symbol, data_type="ticker"),
            SubscriptionKey(
                exchange=exchange, symbol=symbol, data_type="kline", timeframe=timeframe
            ),
            SubscriptionKey(exchange=exchange, symbol=symbol, data_type="mark_price"),
        ]
        if include_orderbook:
            keys.append(SubscriptionKey(exchange=exchange, symbol=symbol, data_type="orderbook"))
        if include_funding:
            keys.append(SubscriptionKey(exchange=exchange, symbol=symbol, data_type="funding_rate"))
        for key in keys:
            await self._collector.subscribe(key, bot_id, start_loop=start_loop)

    async def unsubscribe_bot_feeds(
        self,
        *,
        bot_id: str,
        exchange: str,
        symbol: str,
        timeframe: str = "1m",
    ) -> None:
        """机器人停机时释放其公共行情引用计数。"""
        if self._collector is None:
            return
        for key in (
            SubscriptionKey(exchange=exchange, symbol=symbol, data_type="ticker"),
            SubscriptionKey(
                exchange=exchange, symbol=symbol, data_type="kline", timeframe=timeframe
            ),
            SubscriptionKey(exchange=exchange, symbol=symbol, data_type="mark_price"),
            SubscriptionKey(exchange=exchange, symbol=symbol, data_type="orderbook"),
            SubscriptionKey(exchange=exchange, symbol=symbol, data_type="funding_rate"),
        ):
            await self._collector.unsubscribe(key, bot_id)

    async def get_latest_ticker(self, exchange: str, symbol: str) -> dict[str, Any] | None:
        return await self._store.get_latest("ticker", exchange, symbol)

    async def get_latest_orderbook(self, exchange: str, symbol: str) -> dict[str, Any] | None:
        return await self._store.get_latest("orderbook", exchange, symbol)

    async def get_latest_funding_rate(self, exchange: str, symbol: str) -> dict[str, Any] | None:
        return await self._store.get_latest("funding_rate", exchange, symbol)

    async def get_latest_mark_price(self, exchange: str, symbol: str) -> dict[str, Any] | None:
        return await self._store.get_latest("mark_price", exchange, symbol)

    async def get_klines(
        self,
        session: AsyncSession,
        *,
        exchange: str,
        symbol: str,
        timeframe: str = "1m",
        start_ms: int | None = None,
        end_ms: int | None = None,
        limit: int = 500,
    ) -> list[OhlcvCandle]:
        """从 TimescaleDB 读取历史/实时 K 线序列。"""
        return await self._store.query_ohlcv(
            session,
            exchange=exchange,
            symbol=symbol,
            timeframe=timeframe,
            start_ms=start_ms,
            end_ms=end_ms,
            limit=limit,
        )

    async def get_latest_indicators(
        self,
        session: AsyncSession,
        *,
        exchange: str,
        symbol: str,
        timeframe: str = "1m",
        limit: int = 250,
    ) -> dict[str, Any] | None:
        """基于历史 K 线执行增量技术指标计算并返回最新一帧全套指标。"""
        bars = await self.get_klines(
            session,
            exchange=exchange,
            symbol=symbol,
            timeframe=timeframe,
            limit=limit,
        )
        if not bars:
            return None
        snapshots = compute_indicators_batch(bars)
        return snapshots[-1]

    @staticmethod
    def create_indicator_engine(**kwargs: Any) -> IncrementalIndicatorEngine:
        """创建可供策略实例持有、每根新 K 线 O(1) 增量更新的指标引擎。"""
        return IncrementalIndicatorEngine(**kwargs)

    async def get_market_metadata(
        self,
        session: AsyncSession,
        *,
        exchange: str,
        symbol: str,
    ) -> Market | None:
        row: Market | None = await session.scalar(
            select(Market).where(Market.exchange == exchange.lower(), Market.symbol == symbol)
        )
        return row

    async def get_canonical_asset(
        self,
        session: AsyncSession,
        *,
        canonical_symbol: str,
    ) -> Asset | None:
        row: Asset | None = await session.scalar(
            select(Asset).where(Asset.canonical_symbol == canonical_symbol.upper())
        )
        return row

    @staticmethod
    def scale_canonical_price(raw_price: Decimal, multiplier: Decimal) -> Decimal:
        """将 1000PEPE 等倍率合约价格换算回基础币种价格。"""
        return raw_price / multiplier if multiplier > Decimal("0") else raw_price
