"""services/engine/tests/test_market_data_service.py — 公共行情服务全模块单元测试。

覆盖：
0. 全市场交易对同步 Diff（5类事件）、跨交易所 assets 映射 (1000PEPE<->PEPE) 与 CoinGecko 增强
1. CCXT Pro WS 6类数据流订阅与多机器人去重引用计数
2. Redis 最新值/Streams 广播与 TimescaleDB ohlcv / funding_rates 持久化
3. 断线重连 REST 自动补齐、K 线断档检查、价格跳变质量告警
4. 历史数据批量下载与断点续传
5. 12 类增量技术指标纯 Decimal 精确计算
6. 策略内部 Python 行情接口
7. Prometheus 指标（订阅数、延迟、重连次数、质量异常）
"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from alphalynx_engine.exchanges.types import MarketInfo, OhlcvCandle
from alphalynx_engine.market_data.downloader import HistoricalDataDownloader
from alphalynx_engine.market_data.feed import StrategyMarketDataClient
from alphalynx_engine.market_data.indicators import (
    IncrementalIndicatorEngine,
    IncrementalSMA,
    compute_indicators_batch,
)
from alphalynx_engine.market_data.metrics import (
    MARKET_ACTIVE_SUBSCRIPTIONS,
    MARKET_MESSAGE_LATENCY_MS,
    MARKET_QUALITY_ANOMALIES_TOTAL,
    MARKET_WS_RECONNECT_TOTAL,
)
from alphalynx_engine.market_data.quality import DataQualityChecker, timeframe_to_ms
from alphalynx_engine.market_data.storage import MarketDataStore
from alphalynx_engine.market_data.symbol_sync import (
    CoinGeckoEnricher,
    MarketSyncManager,
    normalize_canonical_symbol,
)
from alphalynx_engine.market_data.ws_collector import CcxtProMarketCollector, SubscriptionKey
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    Asset,
    DownloadCheckpoint,
    FundingRateRecord,
    Market,
    OhlcvBar,
)
from alphalynx_shared.enums import MarketType
from alphalynx_shared.types import to_utc_ms
from sqlalchemy import select


class _FakeRedis:
    """兼容 MarketDataStore 与 RedisEventBus 的内存 Redis 替身。"""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.streams: list[tuple[str, dict[str, Any]]] = []

    async def set(self, key: str, value: str, *, ex: int | None = None) -> bool:
        _ = ex
        self.kv[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def xadd(
        self,
        stream_key: str,
        fields: dict[str, Any],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        _ = (maxlen, approximate)
        self.streams.append((stream_key, fields))
        return f"{len(self.streams)}-0"


def _mk_info(
    symbol: str,
    base: str,
    *,
    market_type: MarketType = MarketType.SPOT,
    active: bool = True,
    max_leverage: str | None = None,
    expiry_ms: int | None = None,
) -> MarketInfo:
    raw: dict[str, Any] = {}
    if max_leverage is not None:
        raw["maxLeverage"] = max_leverage
        raw["leverageTiers"] = [{"maxLeverage": max_leverage}]
    if expiry_ms is not None:
        raw["expiry"] = expiry_ms
    return MarketInfo(
        symbol=symbol,
        exchange_symbol=symbol.replace("/", "-"),
        base=base,
        quote="USDT",
        settle="USDT" if market_type != MarketType.SPOT else None,
        market_type=market_type,
        price_precision=Decimal("0.01"),
        amount_precision=Decimal("0.001"),
        tick_size=Decimal("0.01"),
        step_size=Decimal("0.001"),
        min_amount=Decimal("0.001"),
        max_amount=Decimal("1000"),
        min_notional=Decimal("5"),
        contract_size=Decimal("1"),
        active=active,
        raw=raw,
    )


async def test_symbol_sync_all_diff_events_canonical_assets_and_coingecko(tmp_path: Path) -> None:
    canon, mult = normalize_canonical_symbol("1000PEPE")
    assert canon == "PEPE" and mult == Decimal("1000")
    canon_k, mult_k = normalize_canonical_symbol("kPEPE")
    assert canon_k == "PEPE" and mult_k == Decimal("1000")
    canon_m, mult_m = normalize_canonical_symbol("1MBABYDOGE")
    assert canon_m == "BABYDOGE" and mult_m == Decimal("1000000")

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'sync.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

    def _cg_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/coins/markets"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "pepe",
                        "symbol": "pepe",
                        "name": "Pepe",
                        "market_cap": 4500000000,
                        "market_cap_rank": 22,
                    },
                    {
                        "id": "bitcoin",
                        "symbol": "btc",
                        "name": "Bitcoin",
                        "market_cap": 1800000000000,
                        "market_cap_rank": 1,
                    },
                ],
            )
        if request.url.path.endswith("/coins/pepe"):
            return httpx.Response(200, json={"categories": ["Meme", "Ethereum Ecosystem"]})
        if request.url.path.endswith("/coins/bitcoin"):
            return httpx.Response(200, json={"categories": ["Layer 1", "Store of Value"]})
        return httpx.Response(404, json={})

    cg_http = httpx.AsyncClient(transport=httpx.MockTransport(_cg_handler))
    enricher = CoinGeckoEnricher(http_client=cg_http)
    redis = _FakeRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    sync_mgr = MarketSyncManager(
        bus=bus,
        seq_tracker=ChannelSequenceTracker(),
        sync_interval_seconds=300,
        coingecko_enricher=enricher,
    )

    with pytest.raises(ValueError):
        MarketSyncManager(
            bus=bus,
            seq_tracker=ChannelSequenceTracker(),
            sync_interval_seconds=120,
        )

    adapter = AsyncMock()
    adapter.exchange = "binance"
    exp1_ms = to_utc_ms(datetime(2026, 12, 25, 8, 0, tzinfo=UTC))
    exp2_ms = to_utc_ms(datetime(2027, 1, 29, 8, 0, tzinfo=UTC))

    adapter.load_markets.return_value = {
        "BTC/USDT": _mk_info("BTC/USDT", "BTC"),
        "PEPE/USDT": _mk_info("PEPE/USDT", "PEPE"),
        "1000PEPE/USDT:USDT": _mk_info(
            "1000PEPE/USDT:USDT",
            "1000PEPE",
            market_type=MarketType.LINEAR_PERP,
            max_leverage="50",
        ),
        "BTC-261225-90000-C": _mk_info(
            "BTC-261225-90000-C",
            "BTC",
            market_type=MarketType.OPTION,
            expiry_ms=exp1_ms,
        ),
    }

    async with session_factory() as session, session.begin():
        first_events = await sync_mgr.sync_exchange(adapter, session=session)
    assert any(e.event_type == "new_listing" for e in first_events)
    assert any(e.event_type == "new_option_expiry" for e in first_events)

    # 第二轮同步触发 5 类 Diff：listing/delisted/status/leverage/expiry
    adapter.load_markets.return_value = {
        "PEPE/USDT": _mk_info("PEPE/USDT", "PEPE", active=False),
        "1000PEPE/USDT:USDT": _mk_info(
            "1000PEPE/USDT:USDT",
            "1000PEPE",
            market_type=MarketType.LINEAR_PERP,
            max_leverage="25",
        ),
        "SOL/USDT": _mk_info("SOL/USDT", "SOL"),
        "BTC-261225-90000-C": _mk_info(
            "BTC-261225-90000-C",
            "BTC",
            market_type=MarketType.OPTION,
            expiry_ms=exp1_ms,
        ),
        "BTC-270129-100000-C": _mk_info(
            "BTC-270129-100000-C",
            "BTC",
            market_type=MarketType.OPTION,
            expiry_ms=exp2_ms,
        ),
    }
    async with session_factory() as session, session.begin():
        second_events = await sync_mgr.sync_exchange(adapter, session=session)

    ev_types = {e.event_type for e in second_events}
    assert ev_types == {
        "new_listing",
        "delisted",
        "status_changed",
        "leverage_tier_changed",
        "new_option_expiry",
    }

    async with session_factory() as session:
        pepe_asset = await session.scalar(select(Asset).where(Asset.canonical_symbol == "PEPE"))
        assert pepe_asset is not None
        assert set(pepe_asset.symbol_aliases_json) >= {"PEPE", "1000PEPE"}
        assert pepe_asset.multiplier_map_json.get("1000PEPE") == "1000"
        assert "Meme" in pepe_asset.sectors_json
        assert pepe_asset.market_cap_usd == Decimal("4500000000")

        delisted_btc = await session.scalar(
            select(Market).where(Market.exchange == "binance", Market.symbol == "BTC/USDT")
        )
        assert delisted_btc is not None
        assert delisted_btc.status == "delisted"
        assert delisted_btc.active is False

    assert len(redis.streams) >= len(first_events) + len(second_events)
    await enricher.close()
    await cg_http.aclose()
    await engine.dispose()


async def test_ccxt_pro_dedup_quality_backfill_and_prometheus(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'ws_market.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

    redis = _FakeRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    store = MarketDataStore(
        redis_client=redis,  # type: ignore[arg-type]
        bus=bus,
        seq_tracker=ChannelSequenceTracker(),
        session_factory=session_factory,
    )

    base_dt = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    rest_adapter = AsyncMock()
    rest_adapter.exchange = "okx"
    rest_adapter.fetch_ohlcv.return_value = [
        OhlcvCandle(
            timestamp=base_dt + timedelta(minutes=1),
            open=Decimal("70010"),
            high=Decimal("70050"),
            low=Decimal("70000"),
            close=Decimal("70040"),
            volume=Decimal("5"),
        )
    ]

    ws_client = AsyncMock()
    now_ms = to_utc_ms(base_dt)
    ws_client.watch_ticker.return_value = {
        "last": "70100.5",
        "bid": "70100.0",
        "ask": "70101.0",
        "high": "71000",
        "low": "69000",
        "baseVolume": "1234.5",
        "quoteVolume": "86000000",
        "timestamp": now_ms,
    }
    # 第一帧 12:00，第二帧直接跳到 12:03 触发断档检测与 REST 补洞 + 价格跳变告警
    ws_client.watch_ohlcv.side_effect = [
        [[now_ms, "70000", "70020", "69980", "70010", "3.1"]],
        [[now_ms + 180_000, "95000", "95100", "94900", "95000", "4.0"]],
    ]
    ws_client.watch_order_book.return_value = {
        "bids": [["70100", "1.2"]],
        "asks": [["70101", "0.9"]],
        "nonce": 42,
        "timestamp": now_ms,
    }
    ws_client.watch_trades.return_value = [
        {"id": "t1", "side": "buy", "price": "70100.5", "amount": "0.25", "timestamp": now_ms}
    ]
    ws_client.watch_funding_rate.return_value = {
        "fundingRate": "0.00015",
        "nextFundingRate": "0.00018",
        "markPrice": "70105",
        "indexPrice": "70100",
        "timestamp": now_ms,
    }
    ws_client.watch_mark_price.return_value = {
        "markPrice": "70106",
        "indexPrice": "70100",
        "timestamp": now_ms,
    }

    quality = DataQualityChecker(max_jump_ratio=Decimal("0.20"))
    collector = CcxtProMarketCollector(
        store=store,
        rest_adapters={"okx": rest_adapter},
        ws_clients={"okx": ws_client},
        quality_checker=quality,
        reconnect_base_delay=0.01,
    )

    # 1. 多机器人去重订阅（仅第一次创建，计数为 2）
    k_kline = SubscriptionKey("okx", "BTC/USDT", "kline", "1m")
    assert await collector.subscribe(k_kline, "bot-alpha", start_loop=False) is True
    assert await collector.subscribe(k_kline, "bot-beta", start_loop=False) is False
    assert collector.get_active_subscriptions()[k_kline.normalized()] == 2
    assert (
        MARKET_ACTIVE_SUBSCRIPTIONS.labels(exchange="okx", channel_type="kline")._value.get() == 1.0
    )

    # 2. 消费 6 类数据流，验证断档 REST 补齐、TimescaleDB 持久化与 Redis 缓存
    await collector.consume_once(SubscriptionKey("okx", "BTC/USDT", "ticker"))
    await collector.consume_once(k_kline)
    await collector.consume_once(k_kline)
    await collector.consume_once(SubscriptionKey("okx", "BTC/USDT", "orderbook"))
    await collector.consume_once(SubscriptionKey("okx", "BTC/USDT", "trade"))
    await collector.consume_once(SubscriptionKey("okx", "BTC/USDT", "funding_rate"))
    await collector.consume_once(SubscriptionKey("okx", "BTC/USDT", "mark_price"))

    assert rest_adapter.fetch_ohlcv.await_count >= 1
    assert await store.get_latest("ticker", "okx", "BTC/USDT") is not None
    assert await store.get_latest("orderbook", "okx", "BTC/USDT") is not None
    assert await store.get_latest("funding_rate", "okx", "BTC/USDT") is not None
    assert await store.get_latest("mark_price", "okx", "BTC/USDT") is not None

    async with session_factory() as session:
        bars = (await session.scalars(select(OhlcvBar).order_by(OhlcvBar.open_time))).all()
        assert len(bars) >= 3  # 12:00 + 补齐的 12:01 + 12:03
        fr_rows = (await session.scalars(select(FundingRateRecord))).all()
        assert len(fr_rows) == 1

    # 3. 退订去重引用释放
    assert await collector.unsubscribe(k_kline, "bot-alpha") is False
    assert await collector.unsubscribe(k_kline, "bot-beta") is True
    assert (
        MARKET_ACTIVE_SUBSCRIPTIONS.labels(exchange="okx", channel_type="kline")._value.get() == 0.0
    )

    # 4. 断线重连循环测试（触发一次异常后重连成功）
    reconnect_before = MARKET_WS_RECONNECT_TOTAL.labels(
        exchange="okx", channel_type="ticker", reason="ConnectionError"
    )._value.get()
    tick_calls = 0

    async def _flaky_ticker(_sym: str) -> dict[str, Any]:
        nonlocal tick_calls
        tick_calls += 1
        if tick_calls == 1:
            raise ConnectionError("ws dropped")
        await asyncio.sleep(0.05)
        return ws_client.watch_ticker.return_value

    ws_client.watch_ticker.side_effect = _flaky_ticker
    k_ticker = SubscriptionKey("okx", "ETH/USDT", "ticker")
    await collector.subscribe(k_ticker, "bot-gamma", start_loop=True)
    await asyncio.sleep(0.08)
    await collector.unsubscribe(k_ticker, "bot-gamma")

    reconnect_after = MARKET_WS_RECONNECT_TOTAL.labels(
        exchange="okx", channel_type="ticker", reason="ConnectionError"
    )._value.get()
    assert reconnect_after > reconnect_before
    assert (
        MARKET_QUALITY_ANOMALIES_TOTAL.labels(
            exchange="okx", anomaly_type="timestamp_gap"
        )._value.get()
        >= 1.0
    )
    assert (
        MARKET_QUALITY_ANOMALIES_TOTAL.labels(
            exchange="okx", anomaly_type="price_spike"
        )._value.get()
        >= 1.0
    )
    assert MARKET_MESSAGE_LATENCY_MS.labels(exchange="okx", channel_type="ticker") is not None

    await collector.close()
    await engine.dispose()


async def test_historical_downloader_checkpoint_resume(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'downloader.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

    redis = _FakeRedis()
    store = MarketDataStore(
        redis_client=redis,  # type: ignore[arg-type]
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        session_factory=session_factory,
    )
    downloader = HistoricalDataDownloader(
        store=store, session_factory=session_factory, batch_limit=2
    )

    start_dt = datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
    end_dt = start_dt + timedelta(minutes=3)
    all_bars = [
        OhlcvCandle(
            timestamp=start_dt + timedelta(minutes=i),
            open=Decimal(100 + i),
            high=Decimal(102 + i),
            low=Decimal(99 + i),
            close=Decimal(101 + i),
            volume=Decimal("10"),
        )
        for i in range(4)
    ]

    adapter = AsyncMock()
    adapter.exchange = "binance"
    # 第一批返回前 2 根，第二批模拟网络中断失败，第三批断点续传返回剩余 2 根
    adapter.fetch_ohlcv.side_effect = [
        all_bars[:2],
        TimeoutError("network interrupted"),
        all_bars[2:],
    ]

    with pytest.raises(TimeoutError):
        await downloader.download_ohlcv(
            adapter=adapter,
            symbol="BTC/USDT",
            timeframe="1m",
            start_time=start_dt,
            end_time=end_dt,
        )

    async with session_factory() as session:
        cp = await session.scalar(select(DownloadCheckpoint))
        assert cp is not None
        assert cp.status == "failed"
        assert cp.last_synced_ms == to_utc_ms(all_bars[1].timestamp)

    res = await downloader.download_ohlcv(
        adapter=adapter,
        symbol="BTC/USDT",
        timeframe="1m",
        start_time=start_dt,
        end_time=end_dt,
    )
    assert res.completed is True
    assert res.resumed_from_ms == to_utc_ms(all_bars[1].timestamp)
    assert res.records_downloaded == 2

    async with session_factory() as session:
        stored = await store.query_ohlcv(
            session, exchange="binance", symbol="BTC/USDT", timeframe="1m"
        )
        assert len(stored) == 4

    # 测试资金费率历史下载
    from alphalynx_engine.exchanges.types import FundingHistoryItem

    adapter.fetch_funding_history.return_value = [
        FundingHistoryItem(
            symbol="BTC/USDT:USDT", funding_rate=Decimal("0.0001"), timestamp=start_dt
        ),
        FundingHistoryItem(
            symbol="BTC/USDT:USDT",
            funding_rate=Decimal("0.00012"),
            timestamp=start_dt + timedelta(hours=8),
        ),
    ]
    fr_res = await downloader.download_funding_history(
        adapter=adapter,
        symbol="BTC/USDT:USDT",
        start_time=start_dt,
        end_time=start_dt + timedelta(hours=16),
    )
    assert fr_res.completed is True
    assert fr_res.records_downloaded == 2

    # 测试 StrategyMarketDataClient 内部 Python 接口
    collector = CcxtProMarketCollector(store=store)
    feed = StrategyMarketDataClient(store=store, collector=collector)
    await feed.subscribe_bot_feeds(
        bot_id="bot-strategy-1",
        exchange="binance",
        symbol="BTC/USDT",
        timeframe="1m",
        include_orderbook=True,
        include_funding=True,
        start_loop=False,
    )
    assert len(collector.get_active_subscriptions()) == 5
    async with session_factory() as session:
        klines = await feed.get_klines(
            session, exchange="binance", symbol="BTC/USDT", timeframe="1m"
        )
        assert len(klines) == 4
        ind_snap = await feed.get_latest_indicators(
            session, exchange="binance", symbol="BTC/USDT", timeframe="1m"
        )
        assert ind_snap is not None
    await feed.unsubscribe_bot_feeds(
        bot_id="bot-strategy-1",
        exchange="binance",
        symbol="BTC/USDT",
        timeframe="1m",
    )
    assert len(collector.get_active_subscriptions()) == 0
    await collector.close()
    await engine.dispose()


def test_incremental_indicators_all_12_and_strategy_feed_scaling() -> None:
    assert timeframe_to_ms("15m") == 900_000
    assert timeframe_to_ms("4h") == 14_400_000

    # 校验 O(1) SMA 精确度
    sma = IncrementalSMA(3)
    assert sma.update(Decimal("10")) is None
    assert sma.update(Decimal("20")) is None
    assert sma.update(Decimal("30")) == Decimal("20")
    assert sma.update(Decimal("40")) == Decimal("30")

    base_dt = datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
    bars = [
        OhlcvCandle(
            timestamp=base_dt + timedelta(minutes=i),
            open=Decimal(100 + i),
            high=Decimal(103 + i),
            low=Decimal(98 + i),
            close=Decimal(101 + i + (2 if i % 3 == 0 else -1)),
            volume=Decimal(50 + i * 2),
        )
        for i in range(45)
    ]

    engine = IncrementalIndicatorEngine(
        ema_periods=(5, 12),
        sma_periods=(5, 20),
        rsi_period=14,
        bb_period=20,
        atr_period=14,
        adx_period=14,
        supertrend_period=10,
        donchian_period=20,
        volume_ma_period=10,
    )
    last_snap: dict[str, Any] = {}
    for bar in bars:
        last_snap = engine.update(bar)

    assert isinstance(last_snap["ema"][5], Decimal)
    assert isinstance(last_snap["sma"][20], Decimal)
    assert last_snap["macd"] is not None and isinstance(last_snap["macd"].histogram, Decimal)
    assert isinstance(last_snap["rsi"], Decimal)
    assert Decimal("0") <= last_snap["rsi"] <= Decimal("100")
    assert last_snap["bollinger"] is not None
    boll = last_snap["bollinger"]
    assert boll.upper > boll.middle > boll.lower
    assert isinstance(last_snap["atr"], Decimal)
    assert last_snap["adx"] is not None and isinstance(last_snap["adx"].adx, Decimal)
    assert last_snap["supertrend"] is not None and last_snap["supertrend"].direction in {1, -1}
    assert last_snap["donchian"] is not None
    assert last_snap["donchian"].upper >= last_snap["donchian"].lower
    assert isinstance(last_snap["vwap"], Decimal)
    assert isinstance(last_snap["obv"], Decimal)
    assert isinstance(last_snap["volume_ma"], Decimal)

    batch = compute_indicators_batch(bars)
    assert len(batch) == 45
    scaled = StrategyMarketDataClient.scale_canonical_price(Decimal("0.012"), Decimal("1000"))
    assert scaled == Decimal("0.000012")
