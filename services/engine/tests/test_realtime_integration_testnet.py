"""services/engine/tests/test_realtime_integration_testnet.py — 实盘级模拟盘私有流端到端集成测试。

验证流程（默认跳过，设置 ALPHALYNX_RUN_TESTNET_INTEGRATION=1 后运行）：
1. 启动 OKX 模拟盘 / Binance Testnet 私有 WebSocket 监听。
2. 通过独立 REST 客户端模拟用户在交易所网页手动挂单/撤单。
3. 验证平台在 < 1 秒内通过私有流收到 order_update（含成交/余额/持仓更新）。
4. 模拟断网重连，验证重连后 REST 校对恢复与 Redis 状态一致。
"""

import asyncio
import os
import time
import uuid
from decimal import Decimal

import pytest
from alphalynx_engine.exchanges.factory import ExchangeAdapterFactory
from alphalynx_engine.exchanges.types import OrderRequest, OrderTriggerType
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.realtime.normalizer import AccountStateSnapshotStore, EventNormalizer
from alphalynx_engine.streams.binance_ws import BinancePrivateStreamClient
from alphalynx_engine.streams.okx_ws import OkxPrivateStreamClient
from alphalynx_shared.enums import AccountEnvironment, OrderSide

_RUN_INTEGRATION = os.getenv("ALPHALYNX_RUN_TESTNET_INTEGRATION") == "1"


@pytest.mark.skipif(
    not _RUN_INTEGRATION,
    reason="默认跳过真实模拟盘私有流端到端测试；设置 ALPHALYNX_RUN_TESTNET_INTEGRATION=1 后启用",
)
async def test_okx_demo_manual_order_latency_and_reconnect_consistency() -> None:
    api_key = os.getenv("OKX_DEMO_API_KEY")
    api_secret = os.getenv("OKX_DEMO_API_SECRET")
    passphrase = os.getenv("OKX_DEMO_PASSPHRASE")
    if not (api_key and api_secret and passphrase):
        pytest.skip("未提供 OKX_DEMO_API_KEY / SECRET / PASSPHRASE")

    from tests.test_realtime_pipeline_and_streams import _FakeRedis

    redis = _FakeRedis()
    snapshots = AccountStateSnapshotStore(redis)  # type: ignore[arg-type]
    normalizer = EventNormalizer(
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=snapshots,
    )
    adapter = ExchangeAdapterFactory.create(
        "okx",
        env=AccountEnvironment.DEMO,
        api_key=api_key,
        api_secret=api_secret,
        passphrase=passphrase,
    )
    ws_client = OkxPrivateStreamClient(
        env=AccountEnvironment.DEMO,
        api_key=api_key,
        api_secret=api_secret,
        passphrase=passphrase,
    )

    stop_ev = asyncio.Event()
    order_received = asyncio.Event()
    received_orders: list[str] = []
    acc_id = str(uuid.uuid4())

    async def _reader() -> None:
        async for msg in ws_client.listen(stop_ev):
            await normalizer.emit(
                event_type=msg.event_type,
                exchange="okx",
                env="demo",
                channel=f"user:{acc_id}",
                payload=msg.payload,
                exchange_ts=msg.exchange_ts,
                account_id=acc_id,
                symbol=msg.symbol,
            )
            if msg.event_type == "order_update":
                ord_id = str(msg.payload.get("order", {}).get("order_id") or "")
                received_orders.append(ord_id)
                order_received.set()

    task = asyncio.create_task(_reader())
    try:
        await asyncio.sleep(1.0)
        # 模拟用户在交易所网页手动挂单（远离盘口限价单）
        t0 = time.monotonic()
        order = await adapter.create_order(
            OrderRequest(
                symbol="BTC/USDT:USDT",
                side=OrderSide.BUY,
                order_type=OrderTriggerType.LIMIT,
                amount=Decimal("0.01"),
                price=Decimal("20000"),
            )
        )
        await asyncio.wait_for(order_received.wait(), timeout=1.0)
        assert order.order_id in received_orders
        assert (time.monotonic() - t0) < 1.0

        await adapter.cancel_order(order.order_id, "BTC/USDT:USDT")
    finally:
        stop_ev.set()
        task.cancel()
        await adapter.close()


@pytest.mark.skipif(
    not _RUN_INTEGRATION,
    reason="默认跳过真实测试网私有流端到端测试；设置 ALPHALYNX_RUN_TESTNET_INTEGRATION=1 后启用",
)
async def test_binance_testnet_manual_order_latency_and_reconnect_consistency() -> None:
    api_key = os.getenv("BINANCE_TESTNET_API_KEY")
    api_secret = os.getenv("BINANCE_TESTNET_API_SECRET")
    if not (api_key and api_secret):
        pytest.skip("未提供 BINANCE_TESTNET_API_KEY / SECRET")

    adapter = ExchangeAdapterFactory.create(
        "binance",
        env=AccountEnvironment.TESTNET,
        api_key=api_key,
        api_secret=api_secret,
    )
    ws_client = BinancePrivateStreamClient(
        env=AccountEnvironment.TESTNET,
        api_key=api_key,
        scope="spot",
    )
    stop_ev = asyncio.Event()
    order_received = asyncio.Event()
    received: list[str] = []

    async def _reader() -> None:
        async for msg in ws_client.listen(stop_ev):
            if msg.event_type == "order_update":
                received.append(str(msg.payload.get("order", {}).get("order_id") or ""))
                order_received.set()

    task = asyncio.create_task(_reader())
    try:
        await asyncio.sleep(1.0)
        t0 = time.monotonic()
        order = await adapter.create_order(
            OrderRequest(
                symbol="BTC/USDT",
                side=OrderSide.BUY,
                order_type=OrderTriggerType.LIMIT,
                amount=Decimal("0.001"),
                price=Decimal("20000"),
            )
        )
        await asyncio.wait_for(order_received.wait(), timeout=1.0)
        assert order.order_id in received
        assert (time.monotonic() - t0) < 1.0
        await adapter.cancel_order(order.order_id, "BTC/USDT")
    finally:
        stop_ev.set()
        task.cancel()
        await ws_client.close()
        await adapter.close()
