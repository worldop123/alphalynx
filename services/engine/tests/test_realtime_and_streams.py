"""tests/test_realtime_and_streams.py — 实时总线、公共行情与私有流手动同步测试。"""

import base64
import json
import os
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_engine.exchange_adapters.base import ExchangeAdapter
from alphalynx_engine.exchange_adapters.models import (
    ApiPermissionReport,
    InstrumentInfo,
    NormalizedBalance,
    NormalizedKline,
    NormalizedOrder,
    NormalizedOrderbook,
    NormalizedPosition,
    NormalizedTicker,
    NormalizedTrade,
    OrderbookLevel,
)
from alphalynx_engine.market_data.collector import InstrumentSyncService, PublicMarketDataService
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.centrifugo import CentrifugoPublisher, RealtimeBridge
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.streams.private_stream import CredentialStreamSpec, PrivateKeyStreamWorker
from alphalynx_shared.crypto.envelope import (
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
)
from alphalynx_shared.crypto.kms import EnvMasterKeyProvider
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderStatus,
    OrderType,
)


class _InMemoryRedisStream:
    """内存模拟 Redis Streams，用于离线确定性验证事件总线与消费组。"""

    def __init__(self) -> None:
        self.entries: list[tuple[bytes, dict[bytes, bytes]]] = []
        self.acked: list[bytes] = []
        self._cursor = 0

    async def xadd(
        self,
        _name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> bytes:
        _ = (maxlen, approximate)
        entry_id = f"{len(self.entries) + 1}-0".encode()
        encoded_fields = {k.encode(): v.encode() for k, v in fields.items()}
        self.entries.append((entry_id, encoded_fields))
        return entry_id

    async def xgroup_create(self, **_kwargs: Any) -> None:
        return None

    async def xreadgroup(
        self, **_kwargs: Any
    ) -> list[tuple[bytes, list[tuple[bytes, dict[bytes, bytes]]]]]:
        if self._cursor >= len(self.entries):
            return []
        batch = self.entries[self._cursor :]
        self._cursor = len(self.entries)
        return [(b"alphalynx:events:realtime", batch)]

    async def xack(self, _stream: str, _group: str, *ids: str) -> int:
        for item in ids:
            self.acked.append(item.encode())
        return len(ids)


class _FakeAdapter(ExchangeAdapter):
    """可控行情与私有订单测试适配器。"""

    def __init__(
        self,
        *,
        exchange_id: ExchangeId = ExchangeId.OKX,
        environment: AccountEnvironment = AccountEnvironment.DEMO,
    ) -> None:
        self.exchange_id = exchange_id
        self.environment = environment
        self.instruments: list[InstrumentInfo] = []
        self.ws_orders_queue: list[list[NormalizedOrder]] = []

    async def close(self) -> None:
        return None

    async def inspect_api_permissions(self) -> ApiPermissionReport:
        return ApiPermissionReport(
            exchange=self.exchange_id,
            environment=self.environment,
            can_read=True,
            can_trade=True,
            can_withdraw=False,
        )

    async def load_instruments(
        self, *, market_type: MarketType | None = None
    ) -> list[InstrumentInfo]:
        _ = market_type
        return list(self.instruments)

    async def fetch_ticker(self, symbol: str) -> NormalizedTicker:
        return NormalizedTicker(
            exchange=self.exchange_id,
            environment=self.environment,
            market_type=MarketType.LINEAR_PERP,
            symbol=symbol,
            last_price=Decimal("95000.50"),
            bid_price=Decimal("95000.00"),
            ask_price=Decimal("95001.00"),
            volume_24h=Decimal("5000000"),
            funding_rate=Decimal("0.0001"),
            mark_price=Decimal("95000.25"),
            index_price=Decimal("94999.90"),
            event_ts_ms=1765640000000,
        )

    async def fetch_ohlcv(
        self, symbol: str, timeframe: str, *, limit: int = 200
    ) -> list[NormalizedKline]:
        _ = limit
        return [
            NormalizedKline(
                exchange=self.exchange_id,
                environment=self.environment,
                market_type=MarketType.LINEAR_PERP,
                symbol=symbol,
                timeframe=timeframe,
                open_time_ms=1765640000000,
                open=Decimal("94900"),
                high=Decimal("95100"),
                low=Decimal("94850"),
                close=Decimal("95000.50"),
                volume=Decimal("120.5"),
                is_closed=True,
            )
        ]

    async def fetch_orderbook(self, symbol: str, *, limit: int = 20) -> NormalizedOrderbook:
        _ = limit
        return NormalizedOrderbook(
            exchange=self.exchange_id,
            environment=self.environment,
            market_type=MarketType.LINEAR_PERP,
            symbol=symbol,
            bids=(OrderbookLevel(Decimal("95000"), Decimal("2.5")),),
            asks=(OrderbookLevel(Decimal("95001"), Decimal("1.8")),),
            event_ts_ms=1765640000000,
        )

    async def fetch_balances(self) -> list[NormalizedBalance]:
        return [
            NormalizedBalance(
                exchange=self.exchange_id,
                environment=self.environment,
                asset="USDT",
                free=Decimal("1000"),
                used=Decimal("200"),
                total=Decimal("1200"),
                event_ts_ms=1765640000000,
            )
        ]

    async def fetch_positions(self) -> list[NormalizedPosition]:
        return [
            NormalizedPosition(
                exchange=self.exchange_id,
                environment=self.environment,
                market_type=MarketType.LINEAR_PERP,
                symbol="BTC/USDT:USDT",
                side=OrderSide.BUY,
                quantity=Decimal("0.1"),
                entry_price=Decimal("94000"),
                mark_price=Decimal("95000"),
                liquidation_price=Decimal("82000"),
                leverage=Decimal("3"),
                unrealized_pnl=Decimal("100"),
                margin_used=Decimal("3133.33"),
                event_ts_ms=1765640000000,
            )
        ]

    async def fetch_open_orders(self, symbol: str | None = None) -> list[NormalizedOrder]:
        _ = symbol
        return []

    async def fetch_recent_trades(
        self, symbol: str | None = None, *, since_ms: int | None = None
    ) -> list[NormalizedOrder]:
        _ = (symbol, since_ms)
        return []

    async def watch_ticker(self, symbol: str) -> NormalizedTicker:
        return await self.fetch_ticker(symbol)

    async def watch_ohlcv(self, symbol: str, timeframe: str) -> list[NormalizedKline]:
        return await self.fetch_ohlcv(symbol, timeframe)

    async def watch_orderbook(self, symbol: str, *, limit: int = 20) -> NormalizedOrderbook:
        return await self.fetch_orderbook(symbol, limit=limit)

    async def watch_trades(self, symbol: str) -> list[NormalizedTrade]:
        return []

    async def watch_balances(self) -> list[NormalizedBalance]:
        return await self.fetch_balances()

    async def watch_positions(self) -> list[NormalizedPosition]:
        return await self.fetch_positions()

    async def watch_orders(self, symbol: str | None = None) -> list[NormalizedOrder]:
        _ = symbol
        return self.ws_orders_queue.pop(0) if self.ws_orders_queue else []

    async def place_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        order_type: OrderType,
        quantity: Decimal,
        price: Decimal | None = None,
        client_order_id: str | None = None,
        reduce_only: bool = False,
    ) -> NormalizedOrder:
        _ = reduce_only
        return NormalizedOrder(
            exchange=self.exchange_id,
            environment=self.environment,
            market_type=MarketType.LINEAR_PERP,
            symbol=symbol,
            client_order_id=client_order_id,
            exchange_order_id="fake-ex-1",
            side=side,
            order_type=order_type,
            status=OrderStatus.FILLED,
            price=price,
            quantity=quantity,
            filled_quantity=quantity,
            avg_fill_price=price or Decimal("95000"),
        )

    async def cancel_order(self, *, symbol: str, order_id: str) -> bool:
        _ = (symbol, order_id)
        return True


async def test_market_data_bus_and_centrifugo_bridge() -> None:
    redis_mock = _InMemoryRedisStream()
    bus = RedisEventBus(redis_mock)  # type: ignore[arg-type]
    seq = ChannelSequenceTracker()
    adapter = _FakeAdapter(environment=AccountEnvironment.DEMO)

    # 1. 测试公共行情初始快照与 WS 消费
    md = PublicMarketDataService(adapter=adapter, bus=bus, seq_tracker=seq)
    await md.publish_initial_snapshots("BTC/USDT:USDT")
    await md.stream_ticker_once("BTC/USDT:USDT")
    assert len(redis_mock.entries) == 4

    # 2. 测试 Centrifugo Bridge 批量转发与序列号校验
    captured_batches: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "cfg-secret-key"
        captured_batches.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"replies": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        publisher = CentrifugoPublisher(
            api_url="http://centrifugo:8000/api",
            api_key="cfg-secret-key",
            http_client=http_client,
        )
        bridge = RealtimeBridge(bus=bus, publisher=publisher)
        await bridge.initialize()
        forwarded = await bridge.forward_once()
        assert forwarded == 4
        assert len(redis_mock.acked) == 4

    commands = captured_batches[0]["commands"]
    assert len(commands) == 4
    first_data = (commands[0].get("publish") or commands[0].get("params"))["data"]
    assert first_data["is_simulated"] is True
    assert first_data["seq"] == 1
    assert first_data["payload"]["last_price"] == "95000.50"


async def test_instrument_sync_detects_listing_and_delisting() -> None:
    redis_mock = _InMemoryRedisStream()
    bus = RedisEventBus(redis_mock)  # type: ignore[arg-type]
    seq = ChannelSequenceTracker()
    adapter = _FakeAdapter()

    btc = InstrumentInfo(
        exchange=ExchangeId.OKX,
        symbol="BTC/USDT:USDT",
        raw_symbol="BTC-USDT-SWAP",
        market_type=MarketType.LINEAR_PERP,
        base="BTC",
        quote="USDT",
        settle="USDT",
        tick_size=Decimal("0.1"),
        lot_size=Decimal("0.01"),
        min_notional=Decimal("5"),
    )
    new_coin = InstrumentInfo(
        exchange=ExchangeId.OKX,
        symbol="LYNX/USDT:USDT",
        raw_symbol="LYNX-USDT-SWAP",
        market_type=MarketType.LINEAR_PERP,
        base="LYNX",
        quote="USDT",
        settle="USDT",
        tick_size=Decimal("0.001"),
        lot_size=Decimal("1"),
        min_notional=Decimal("5"),
    )

    sync = InstrumentSyncService(adapter=adapter, bus=bus, seq_tracker=seq)
    adapter.instruments = [btc]
    diff1 = await sync.sync_once()
    assert [i.symbol for i in diff1.listed] == ["BTC/USDT:USDT"]
    assert diff1.delisted == ()

    adapter.instruments = [new_coin]
    diff2 = await sync.sync_once()
    assert [i.symbol for i in diff2.listed] == ["LYNX/USDT:USDT"]
    assert [i.symbol for i in diff2.delisted] == ["BTC/USDT:USDT"]


async def test_private_stream_decrypts_and_detects_manual_exchange_app_orders() -> None:
    redis_mock = _InMemoryRedisStream()
    bus = RedisEventBus(redis_mock)  # type: ignore[arg-type]
    seq = ChannelSequenceTracker()

    kek_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    cipher = EnvelopeCipher(EnvMasterKeyProvider(kek_b64, key_id="v1"))
    aad = build_credential_aad(tenant_id="t1", user_id="u1", credential_id="c1")
    envelope = await cipher.encrypt_secret(
        ExchangeSecretPayload(api_key="okx_key_1234", api_secret="okx_sec_5678", passphrase="pw"),
        aad=aad,
    )

    fake_adapter = _FakeAdapter(environment=AccountEnvironment.LIVE)
    fake_adapter.ws_orders_queue.append(
        [
            NormalizedOrder(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.LIVE,
                market_type=MarketType.LINEAR_PERP,
                symbol="BTC/USDT:USDT",
                client_order_id="bot-cl-001",
                exchange_order_id="ex-ord-1",
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                status=OrderStatus.FILLED,
                price=Decimal("95000"),
                quantity=Decimal("0.05"),
                filled_quantity=Decimal("0.05"),
                avg_fill_price=Decimal("95000"),
                event_ts_ms=1765640001000,
            ),
            NormalizedOrder(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.LIVE,
                market_type=MarketType.LINEAR_PERP,
                symbol="ETH/USDT:USDT",
                client_order_id="app-manual-999",  # 用户在交易所 App 手动下单
                exchange_order_id="ex-ord-2",
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                status=OrderStatus.FILLED,
                price=None,
                quantity=Decimal("1.2"),
                filled_quantity=Decimal("1.2"),
                avg_fill_price=Decimal("3200"),
                event_ts_ms=1765640002000,
            ),
        ]
    )

    spec = CredentialStreamSpec(
        credential_id="c1",
        tenant_id="t1",
        user_id="u1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        encrypted_envelope=envelope,
        engine_client_order_ids={"bot-cl-001"},
    )
    worker = PrivateKeyStreamWorker(
        spec=spec,
        cipher=cipher,
        bus=bus,
        seq_tracker=seq,
        adapter_factory=lambda _ex, _env, _payload: fake_adapter,
    )

    await worker.publish_initial_snapshot()
    count = await worker.poll_ws_orders_once()
    assert count == 2

    envelopes = [
        json.loads(fields[b"envelope"].decode("utf-8")) for _id, fields in redis_mock.entries
    ]
    event_types = [e["event_type"] for e in envelopes]
    assert "balance_snapshot" in event_types
    assert "position_snapshot" in event_types
    assert "order_update" in event_types
    assert "manual_order_sync" in event_types

    manual_events = [e for e in envelopes if e["event_type"] == "manual_order_sync"]
    assert len(manual_events) == 1
    assert manual_events[0]["is_simulated"] is False
    assert manual_events[0]["payload"]["is_manual_sync"] is True
    assert manual_events[0]["payload"]["order"]["symbol"] == "ETH/USDT:USDT"

    # 测试余额/持仓 WS 更新与定时 REST 校对及 PrivateStreamManager 生命周期
    assert await worker.poll_ws_balances_once() == 1
    assert await worker.poll_ws_positions_once() == 1
    await worker.reconcile_once()

    from alphalynx_engine.streams.private_stream import PrivateStreamManager

    mgr = PrivateStreamManager(
        cipher=cipher,
        bus=bus,
        seq_tracker=seq,
        adapter_factory=lambda _ex, _env, _payload: fake_adapter,
    )
    await mgr.start_stream(spec)
    assert "c1" in mgr.active_credential_ids
    await mgr.stop_all()
    assert mgr.active_credential_ids == ()
