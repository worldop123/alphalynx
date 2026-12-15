"""公共行情存储层：Redis 最新值 + Redis Streams 广播 + TimescaleDB 持久化。"""

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import FundingRateRecord, OhlcvBar
from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.types import ensure_utc, from_utc_ms, to_utc_ms, utc_now
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alphalynx_engine.exchanges.types import (
    FundingRateInfo,
    MarkPriceInfo,
    OhlcvCandle,
    OrderBookSnapshot,
    TickerInfo,
)
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import (
    ChannelSequenceTracker,
    channel_for_public_kline,
    channel_for_public_orderbook,
    channel_for_public_ticker,
    sanitize_symbol_for_channel,
    serialize_decimal_payload,
)


def redis_latest_key(
    data_type: str,
    exchange: str,
    symbol: str,
    timeframe: str | None = None,
) -> str:
    """生成公共行情 Redis 最新值存储 Key。"""
    norm_ex = exchange.strip().lower()
    norm_sym = sanitize_symbol_for_channel(symbol)
    if timeframe:
        return f"market:latest:{data_type}:{norm_ex}:{norm_sym}:{timeframe}"
    return f"market:latest:{data_type}:{norm_ex}:{norm_sym}"


def _serialize_dt_payload(payload: Any) -> Any:
    """将含 datetime / Decimal / dataclass 的行情结构转为 JSON 安全对象。"""
    if isinstance(payload, datetime):
        return payload.isoformat()
    if isinstance(payload, Decimal):
        return format(payload, "f")
    if isinstance(payload, dict):
        return {str(k): _serialize_dt_payload(v) for k, v in payload.items()}
    if isinstance(payload, (list, tuple)):
        return [_serialize_dt_payload(v) for v in payload]
    raw = serialize_decimal_payload(payload)
    if isinstance(raw, (dict, list)):
        return _serialize_dt_payload(raw)
    return raw


class MarketDataStore:
    """统一封装公共行情的 Redis 缓存、Redis Streams 实时广播与 TimescaleDB 落库。"""

    def __init__(
        self,
        *,
        redis_client: Redis,
        bus: RedisEventBus,
        seq_tracker: ChannelSequenceTracker,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        latest_ttl_seconds: int = 86400,
    ) -> None:
        self._redis = redis_client
        self._bus = bus
        self._seq_tracker = seq_tracker
        self._session_factory = session_factory
        self._latest_ttl = latest_ttl_seconds

    async def _cache_and_publish(
        self,
        *,
        data_type: str,
        exchange: str,
        symbol: str,
        channel: str,
        event_type: str,
        event_ts_ms: int,
        payload: dict[str, Any],
        timeframe: str | None = None,
    ) -> None:
        encoded = json.dumps(_serialize_dt_payload(payload), separators=(",", ":"))
        key = redis_latest_key(data_type, exchange, symbol, timeframe)
        await self._redis.set(key, encoded, ex=self._latest_ttl)

        env_msg = await self._seq_tracker.build_envelope(
            channel=channel,
            event_type=event_type,
            environment=AccountEnvironment.LIVE,
            event_ts_ms=event_ts_ms,
            payload=_serialize_dt_payload(payload),
        )
        await self._bus.publish(env_msg)

    async def publish_ticker(self, exchange: str, ticker: TickerInfo) -> None:
        """缓存最新 Ticker 并广播至 Redis Streams。"""
        ts_ms = to_utc_ms(ticker.timestamp)
        await self._cache_and_publish(
            data_type="ticker",
            exchange=exchange,
            symbol=ticker.symbol,
            channel=channel_for_public_ticker(exchange, ticker.symbol),
            event_type="ticker",
            event_ts_ms=ts_ms,
            payload={
                "exchange": exchange,
                "symbol": ticker.symbol,
                "last": ticker.last,
                "bid": ticker.bid,
                "ask": ticker.ask,
                "high_24h": ticker.high_24h,
                "low_24h": ticker.low_24h,
                "volume_24h": ticker.volume_24h,
                "quote_volume_24h": ticker.quote_volume_24h,
                "timestamp_ms": ts_ms,
            },
        )

    async def publish_orderbook(self, exchange: str, book: OrderBookSnapshot) -> None:
        """缓存最新盘口深度快照并广播至 Redis Streams。"""
        ts_ms = to_utc_ms(book.timestamp)
        await self._cache_and_publish(
            data_type="orderbook",
            exchange=exchange,
            symbol=book.symbol,
            channel=channel_for_public_orderbook(exchange, book.symbol),
            event_type="orderbook",
            event_ts_ms=ts_ms,
            payload={
                "exchange": exchange,
                "symbol": book.symbol,
                "bids": [{"price": float(lvl.price), "size": float(lvl.amount)} for lvl in book.bids],
                "asks": [{"price": float(lvl.price), "size": float(lvl.amount)} for lvl in book.asks],
                "nonce": book.nonce,
                "timestamp_ms": ts_ms,
            },
        )

    async def publish_trades(
        self,
        exchange: str,
        symbol: str,
        trades: list[dict[str, Any]],
    ) -> None:
        """缓存最新逐笔成交并广播至 Redis Streams。"""
        if not trades:
            return
        from datetime import UTC, datetime

        normalized_trades: list[dict[str, Any]] = []
        for idx, tr in enumerate(trades):
            ts_raw = tr.get("timestamp_ms") or tr.get("timestamp") or to_utc_ms(utc_now())
            ts_ms = int(ts_raw)
            time_lbl = str(tr.get("timeLabel") or "")
            if not time_lbl:
                time_lbl = datetime.fromtimestamp(ts_ms / 1000, tz=UTC).astimezone().strftime("%H:%M:%S")
            normalized_trades.append(
                {
                    "id": str(tr.get("id") or f"{ts_ms}-{idx}"),
                    "price": float(tr.get("price") or 0.0),
                    "size": float(tr.get("size") if tr.get("size") is not None else (tr.get("amount") or 0.0)),
                    "side": "buy" if str(tr.get("side") or "buy").lower() == "buy" else "sell",
                    "timestamp_ms": ts_ms,
                    "timeLabel": time_lbl,
                }
            )
        last_ts_ms = int(normalized_trades[0].get("timestamp_ms") or to_utc_ms(utc_now()))
        ch = f"public:trades.{exchange}.{sanitize_symbol_for_channel(symbol)}"
        await self._cache_and_publish(
            data_type="trade",
            exchange=exchange,
            symbol=symbol,
            channel=ch,
            event_type="trade",
            event_ts_ms=last_ts_ms,
            payload={"exchange": exchange, "symbol": symbol, "trades": normalized_trades},
        )

    async def publish_quotes_summary(self, summary: dict[str, Any]) -> None:
        """缓存全市场行情汇总并广播至 public:market.quotes 频道。"""
        serialized = _serialize_dt_payload(summary)
        encoded = json.dumps(serialized, separators=(",", ":"))
        await self._redis.set("market:latest:quotes_summary", encoded, ex=60)
        ts_ms = int(summary.get("updated_at_ms") or to_utc_ms(utc_now()))
        env_msg = await self._seq_tracker.build_envelope(
            channel="public:market.quotes",
            event_type="quotes_summary",
            environment=AccountEnvironment.LIVE,
            event_ts_ms=ts_ms,
            payload=serialized,
        )
        await self._bus.publish(env_msg)

    async def publish_funding_rate(
        self,
        exchange: str,
        info: FundingRateInfo,
        *,
        persist: bool = True,
    ) -> None:
        """缓存资金费率、广播至 Redis Streams 并可选写入 TimescaleDB。"""
        ts_ms = to_utc_ms(info.timestamp)
        ch = f"public:funding.{exchange}.{sanitize_symbol_for_channel(info.symbol)}"
        await self._cache_and_publish(
            data_type="funding_rate",
            exchange=exchange,
            symbol=info.symbol,
            channel=ch,
            event_type="funding_rate",
            event_ts_ms=ts_ms,
            payload={
                "exchange": exchange,
                "symbol": info.symbol,
                "funding_rate": info.funding_rate,
                "next_funding_rate": info.next_funding_rate,
                "mark_price": info.mark_price,
                "index_price": info.index_price,
                "timestamp_ms": ts_ms,
            },
        )
        if persist and self._session_factory is not None:
            async with self._session_factory() as session, session.begin():
                await self.upsert_funding_rates(
                    session,
                    exchange=exchange,
                    symbol=info.symbol,
                    records=[
                        {
                            "funding_time": ensure_utc(info.funding_timestamp or info.timestamp),
                            "funding_rate": info.funding_rate,
                            "mark_price": info.mark_price,
                            "index_price": info.index_price,
                        }
                    ],
                )

    async def publish_mark_price(self, exchange: str, info: MarkPriceInfo) -> None:
        """缓存最新标记价格与指数价格并广播至 Redis Streams。"""
        ts_ms = to_utc_ms(info.timestamp)
        ch = f"public:mark_price.{exchange}.{sanitize_symbol_for_channel(info.symbol)}"
        await self._cache_and_publish(
            data_type="mark_price",
            exchange=exchange,
            symbol=info.symbol,
            channel=ch,
            event_type="mark_price",
            event_ts_ms=ts_ms,
            payload={
                "exchange": exchange,
                "symbol": info.symbol,
                "mark_price": info.mark_price,
                "index_price": info.index_price,
                "timestamp_ms": ts_ms,
            },
        )

    async def publish_ohlcv(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        candles: list[OhlcvCandle],
        *,
        persist: bool = True,
    ) -> None:
        """缓存最新 K 线、广播至 Redis Streams 并幂等持久化到 TimescaleDB ohlcv 表。"""
        if not candles:
            return
        latest = candles[-1]
        ts_ms = to_utc_ms(latest.timestamp)
        await self._cache_and_publish(
            data_type="kline",
            exchange=exchange,
            symbol=symbol,
            timeframe=timeframe,
            channel=channel_for_public_kline(exchange, symbol, timeframe),
            event_type="kline",
            event_ts_ms=ts_ms,
            payload={
                "exchange": exchange,
                "symbol": symbol,
                "timeframe": timeframe,
                "bars": [
                    {
                        "open_time_ms": to_utc_ms(c.timestamp),
                        "open": c.open,
                        "high": c.high,
                        "low": c.low,
                        "close": c.close,
                        "volume": c.volume,
                    }
                    for c in candles
                ],
            },
        )
        if persist and self._session_factory is not None:
            async with self._session_factory() as session, session.begin():
                await self.upsert_ohlcv_bars(
                    session,
                    exchange=exchange,
                    symbol=symbol,
                    timeframe=timeframe,
                    candles=candles,
                )

    async def get_latest(
        self,
        data_type: str,
        exchange: str,
        symbol: str,
        timeframe: str | None = None,
    ) -> dict[str, Any] | None:
        """从 Redis 读取指定行情的最新快照。"""
        raw = await self._redis.get(redis_latest_key(data_type, exchange, symbol, timeframe))
        if raw is None:
            return None
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        loaded = json.loads(text)
        return loaded if isinstance(loaded, dict) else None

    async def upsert_ohlcv_bars(
        self,
        session: AsyncSession,
        *,
        exchange: str,
        symbol: str,
        timeframe: str,
        candles: list[OhlcvCandle],
        is_closed: bool = True,
    ) -> int:
        """按复合主键 (exchange, symbol, timeframe, open_time) 幂等写入 K 线。"""
        if not candles:
            return 0
        deduped: dict[datetime, OhlcvCandle] = {ensure_utc(c.timestamp): c for c in candles}
        rows = [
            {
                "exchange": exchange.strip().lower(),
                "symbol": symbol,
                "timeframe": timeframe,
                "open_time": open_dt,
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "volume": bar.volume,
                "quote_volume": None,
                "trades_count": None,
                "is_closed": is_closed,
            }
            for open_dt, bar in sorted(deduped.items(), key=lambda pair: pair[0])
        ]

        bind = session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else "postgresql"
        if dialect_name == "sqlite":
            stmt_sq = sqlite_insert(OhlcvBar).values(rows)
            stmt_sq = stmt_sq.on_conflict_do_update(
                index_elements=["exchange", "symbol", "timeframe", "open_time"],
                set_={
                    "open": stmt_sq.excluded.open,
                    "high": stmt_sq.excluded.high,
                    "low": stmt_sq.excluded.low,
                    "close": stmt_sq.excluded.close,
                    "volume": stmt_sq.excluded.volume,
                    "is_closed": stmt_sq.excluded.is_closed,
                },
            )
            await session.execute(stmt_sq)
        else:
            stmt_pg = pg_insert(OhlcvBar).values(rows)
            stmt_pg = stmt_pg.on_conflict_do_update(
                index_elements=["exchange", "symbol", "timeframe", "open_time"],
                set_={
                    "open": stmt_pg.excluded.open,
                    "high": stmt_pg.excluded.high,
                    "low": stmt_pg.excluded.low,
                    "close": stmt_pg.excluded.close,
                    "volume": stmt_pg.excluded.volume,
                    "is_closed": stmt_pg.excluded.is_closed,
                },
            )
            await session.execute(stmt_pg)
        return len(rows)

    async def upsert_funding_rates(
        self,
        session: AsyncSession,
        *,
        exchange: str,
        symbol: str,
        records: list[dict[str, Any]],
    ) -> int:
        """幂等写入资金费率历史表 funding_rates。"""
        if not records:
            return 0
        deduped: dict[datetime, dict[str, Any]] = {
            ensure_utc(item["funding_time"]): item for item in records
        }
        rows = [
            {
                "exchange": exchange.strip().lower(),
                "symbol": symbol,
                "funding_time": ftime,
                "funding_rate": item["funding_rate"],
                "mark_price": item.get("mark_price"),
                "index_price": item.get("index_price"),
            }
            for ftime, item in sorted(deduped.items(), key=lambda pair: pair[0])
        ]
        bind = session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else "postgresql"
        if dialect_name == "sqlite":
            stmt_sq = sqlite_insert(FundingRateRecord).values(rows)
            stmt_sq = stmt_sq.on_conflict_do_update(
                index_elements=["exchange", "symbol", "funding_time"],
                set_={
                    "funding_rate": stmt_sq.excluded.funding_rate,
                    "mark_price": stmt_sq.excluded.mark_price,
                    "index_price": stmt_sq.excluded.index_price,
                },
            )
            await session.execute(stmt_sq)
        else:
            stmt_pg = pg_insert(FundingRateRecord).values(rows)
            stmt_pg = stmt_pg.on_conflict_do_update(
                index_elements=["exchange", "symbol", "funding_time"],
                set_={
                    "funding_rate": stmt_pg.excluded.funding_rate,
                    "mark_price": stmt_pg.excluded.mark_price,
                    "index_price": stmt_pg.excluded.index_price,
                },
            )
            await session.execute(stmt_pg)
        return len(rows)

    async def query_ohlcv(
        self,
        session: AsyncSession,
        *,
        exchange: str,
        symbol: str,
        timeframe: str,
        start_ms: int | None = None,
        end_ms: int | None = None,
        limit: int = 500,
    ) -> list[OhlcvCandle]:
        """按时间范围升序查询数据库内存储的历史 K 线。"""
        stmt = select(OhlcvBar).where(
            OhlcvBar.exchange == exchange.strip().lower(),
            OhlcvBar.symbol == symbol,
            OhlcvBar.timeframe == timeframe,
        )
        if start_ms is not None:
            stmt = stmt.where(OhlcvBar.open_time >= from_utc_ms(start_ms))
        if end_ms is not None:
            stmt = stmt.where(OhlcvBar.open_time <= from_utc_ms(end_ms))
        stmt = stmt.order_by(OhlcvBar.open_time.desc()).limit(limit)
        rows = (await session.scalars(stmt)).all()
        rows_asc = list(reversed(rows))
        return [
            OhlcvCandle(
                timestamp=ensure_utc(row.open_time)
                if row.open_time.tzinfo
                else from_utc_ms(int(row.open_time.timestamp() * 1000)),
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                volume=row.volume,
            )
            for row in rows_asc
        ]
