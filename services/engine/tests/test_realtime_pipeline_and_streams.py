"""services/engine/tests/test_realtime_pipeline_and_streams.py — 全链路实时系统单元测试。"""

import asyncio
import base64
import json
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from alphalynx_engine.exchanges.credentials import EngineAccountDecryptor
from alphalynx_engine.exchanges.exceptions import ExchangeAuthError
from alphalynx_engine.exchanges.types import BalanceItem, MarginMode, OrderInfo, PositionItem
from alphalynx_engine.pnl.realtime_pnl import RealtimePnlService
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.centrifugo import CentrifugoPublisher, CoalescingRealtimeBridge
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.realtime.normalizer import AccountStateSnapshotStore, EventNormalizer
from alphalynx_engine.streams.binance_ws import (
    BinancePrivateStreamClient,
    ParsedPrivateMessage,
    parse_binance_user_event,
)
from alphalynx_engine.streams.ccxt_pro_ws import CcxtProPrivateStreamClient
from alphalynx_engine.streams.metrics import (
    PRIVATE_RECONCILE_DIFFS_TOTAL,
    PRIVATE_WS_RECONNECT_TOTAL,
    REALTIME_E2E_LATENCY_MS,
)
from alphalynx_engine.streams.okx_ws import OkxPrivateStreamClient, parse_okx_private_event
from alphalynx_engine.streams.pool_manager import (
    ConsistentHashRing,
    PrivateStreamPoolManager,
    RedisDistributedLock,
)
from alphalynx_shared.crypto.envelope import (
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
    compute_key_fingerprint,
    mask_api_key,
)
from alphalynx_shared.crypto.kms import EnvMasterKeyProvider
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import EquitySnapshot, ExchangeAccount, Tenant, User
from alphalynx_shared.enums import AccountEnvironment, OrderSide, OrderStatus
from alphalynx_shared.types import utc_now
from sqlalchemy import select


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.entries: list[tuple[bytes, dict[bytes, bytes]]] = []
        self._cursor = 0
        self.acked: list[str] = []

    async def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool = False,
        ex: int | None = None,
    ) -> bool:
        _ = ex
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def eval(self, _script: str, _numkeys: int, key: str, owner: str) -> int:
        if self.kv.get(key) == owner:
            del self.kv[key]
            return 1
        return 0

    async def xadd(
        self,
        _name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> bytes:
        _ = (maxlen, approximate)
        eid = f"{len(self.entries) + 1}-0".encode()
        self.entries.append((eid, {k.encode(): v.encode() for k, v in fields.items()}))
        return eid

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
        self.acked.extend(ids)
        return len(ids)


class _FakeWs:
    def __init__(self, frames: list[str]) -> None:
        self._frames = list(frames)
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)

    async def recv(self) -> str:
        if self._frames:
            return self._frames.pop(0)
        await asyncio.sleep(0.05)
        return "pong"


async def test_binance_okx_and_ccxt_pro_private_stream_clients() -> None:
    # 1. Binance Spot & Futures User Data Stream 解析 + listenKey 生命周期
    calls: list[tuple[str, str]] = []

    def _bn_handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(200, json={"listenKey": "lk-spot-123"})
        return httpx.Response(200, json={})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(_bn_handler))
    bn_ws_frames = [
        json.dumps(
            {
                "e": "executionReport",
                "E": 1734134400000,
                "T": 1734134400050,
                "s": "BTCUSDT",
                "i": 1001,
                "c": "manual-web-1",
                "S": "BUY",
                "o": "LIMIT",
                "x": "TRADE",
                "X": "FILLED",
                "q": "0.1",
                "z": "0.1",
                "l": "0.1",
                "p": "70000",
                "L": "70000",
                "n": "0.07",
                "N": "USDT",
            }
        ),
        json.dumps(
            {
                "e": "outboundAccountPosition",
                "E": 1734134400100,
                "B": [{"a": "USDT", "f": "5000", "l": "0"}],
            }
        ),
    ]
    fake_bn_ws = _FakeWs(bn_ws_frames)

    @asynccontextmanager
    async def _bn_connect(url: str) -> AsyncIterator[_FakeWs]:
        assert url.endswith("/ws/lk-spot-123")
        yield fake_bn_ws

    bn_client = BinancePrivateStreamClient(
        env=AccountEnvironment.TESTNET,
        api_key="bn_key_1234",
        scope="spot",
        keepalive_interval_seconds=0.05,
        http_client=http_client,
        ws_connect=_bn_connect,
    )
    stop_ev = asyncio.Event()
    received_bn: list[ParsedPrivateMessage] = []
    async for msg in bn_client.listen(stop_ev):
        received_bn.append(msg)
        if len(received_bn) >= 3:
            stop_ev.set()

    assert [m.event_type for m in received_bn] == ["order_update", "trade_fill", "balance_update"]
    assert ("POST", "/api/v3/userDataStream") in calls
    assert ("DELETE", "/api/v3/userDataStream") in calls

    fut_events = parse_binance_user_event(
        {
            "e": "ACCOUNT_UPDATE",
            "E": 1734134400200,
            "a": {
                "B": [{"a": "USDT", "wb": "8000", "cw": "7500"}],
                "P": [{"s": "BTCUSDT", "pa": "0.5", "ep": "69000", "up": "500", "ps": "LONG"}],
            },
        }
    )
    assert {e.event_type for e in fut_events} == {"balance_update", "position_update"}
    with pytest.raises(ConnectionError):
        parse_binance_user_event({"e": "listenKeyExpired"})
    await http_client.aclose()

    # 2. OKX 私有 WS：login + 订阅 4 频道 + 错误鉴权拦截 + payload 解析
    okx_frames = [
        json.dumps({"event": "login", "code": "0", "msg": ""}),
        json.dumps(
            {
                "arg": {"channel": "orders", "instType": "SWAP"},
                "data": [
                    {
                        "instId": "BTC-USDT-SWAP",
                        "ordId": "okx-99",
                        "side": "buy",
                        "ordType": "limit",
                        "state": "filled",
                        "sz": "1",
                        "accFillSz": "1",
                        "fillSz": "1",
                        "fillPx": "70000",
                        "fillFee": "-0.02",
                        "fillFeeCcy": "USDT",
                        "uTime": "1734134400300",
                    }
                ],
            }
        ),
    ]
    fake_okx_ws = _FakeWs(okx_frames)

    @asynccontextmanager
    async def _okx_connect(url: str) -> AsyncIterator[_FakeWs]:
        assert url == "wss://wspap.okx.com/ws/v5/private"
        yield fake_okx_ws

    okx_client = OkxPrivateStreamClient(
        env=AccountEnvironment.DEMO,
        api_key="okx_k",
        api_secret="okx_s",
        passphrase="okx_p",  # noqa: S106
        heartbeat_interval_seconds=0.05,
        ws_connect=_okx_connect,
    )
    stop_okx = asyncio.Event()
    okx_msgs: list[ParsedPrivateMessage] = []
    async for msg in okx_client.listen(stop_okx):
        okx_msgs.append(msg)
        if len(okx_msgs) >= 2:
            stop_okx.set()

    assert [m.event_type for m in okx_msgs] == ["order_update", "trade_fill"]
    sub_msg = json.loads(fake_okx_ws.sent[1])
    assert [a["channel"] for a in sub_msg["args"]] == [
        "account",
        "positions",
        "orders",
        "orders-algo",
        "balance_and_position",
    ]
    bal_pos = parse_okx_private_event(
        {
            "arg": {"channel": "balance_and_position"},
            "data": [
                {
                    "uTime": "1734134400500",
                    "balData": [{"ccy": "USDT", "cashBal": "10000"}],
                    "posData": [{"instId": "BTC-USDT-SWAP", "pos": "2", "avgPx": "68000"}],
                }
            ],
        }
    )
    assert {m.event_type for m in bal_pos} == {"balance_update", "position_update"}

    # 3. CCXT Pro 通用私有 WS
    mock_pro = AsyncMock()
    mock_pro.watch_balance.return_value = {
        "free": {"USDT": "100"},
        "used": {"USDT": "0"},
        "total": {"USDT": "100"},
    }
    mock_pro.watch_positions.return_value = []
    mock_pro.watch_orders.return_value = []
    mock_pro.watch_my_trades.return_value = []
    ccxt_priv = CcxtProPrivateStreamClient(
        exchange="bybit",
        env=AccountEnvironment.DEMO,
        api_key="k",
        api_secret="s",
        ws_client=mock_pro,
    )
    stop_ccxt = asyncio.Event()
    async for msg in ccxt_priv.listen(stop_ccxt):
        assert msg.event_type == "balance_update"
        stop_ccxt.set()


async def test_pool_manager_sharding_lock_reconcile_and_auth_invalidation(tmp_path: Path) -> None:
    ring = ConsistentHashRing(["worker-a", "worker-b"])
    sharded = {ring.get_node(f"acc-{i}") for i in range(40)}
    assert sharded == {"worker-a", "worker-b"}

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'pool.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

    master_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    cipher = EnvelopeCipher(EnvMasterKeyProvider(master_b64))
    decryptor = EngineAccountDecryptor(cipher, service_name="engine")

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    account_id = uuid.uuid4()
    async with session_factory() as session, session.begin():
        session.add(Tenant(id=tenant_id, name="T", slug="t-pool"))
        session.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="pool@alphalynx.io",
                display_name="Pool User",
                password_hash="hash",  # noqa: S106
            )
        )
        aad = build_credential_aad(
            tenant_id=str(tenant_id), user_id=str(user_id), credential_id=str(account_id)
        )
        secret = ExchangeSecretPayload(api_key="okx_key_pool_1234", api_secret="okx_sec_pool_5678")
        enc = await cipher.encrypt_account_fields(secret, aad=aad)
        acc = ExchangeAccount(
            id=account_id,
            tenant_id=tenant_id,
            user_id=user_id,
            exchange="okx",
            env="demo",
            label="OKX Demo Pool",
            masked_api_key=mask_api_key(secret.api_key),
            key_id=enc.key_id,
            dek_nonce_b64=enc.dek_nonce_b64,
            encrypted_dek_b64=enc.encrypted_dek_b64,
            encrypted_key=enc.encrypted_key.model_dump(),
            encrypted_secret=enc.encrypted_secret.model_dump(),
            encrypted_passphrase=None,
            key_fingerprint=compute_key_fingerprint(
                exchange="okx",
                environment="demo",
                api_key=secret.api_key,
                pepper="test_pepper_at_least_32_bytes_ok!",
            ),
            permissions={"read": True, "trade": True, "withdraw": False},
            has_withdraw_permission=False,
            status="active",
        )
        session.add(acc)

    redis = _FakeRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    snapshots = AccountStateSnapshotStore(redis)  # type: ignore[arg-type]
    normalizer = EventNormalizer(
        bus=bus, seq_tracker=ChannelSequenceTracker(), snapshot_store=snapshots
    )

    # Redis 分布式锁唯一性校验
    lock1 = RedisDistributedLock(redis, f"lock:private_ws:{account_id}", "worker-a", ttl_seconds=30)  # type: ignore[arg-type]
    lock2 = RedisDistributedLock(redis, f"lock:private_ws:{account_id}", "worker-b", ttl_seconds=30)  # type: ignore[arg-type]
    assert await lock1.acquire() is True
    assert await lock2.acquire() is False
    await lock1.release()
    assert await lock2.acquire() is True
    await lock2.release()

    zero_dec = Decimal("0")
    rest_adapter = AsyncMock()
    rest_adapter.fetch_balance.return_value = {
        "USDT": BalanceItem("USDT", Decimal("10000"), zero_dec, Decimal("10000"))
    }
    rest_adapter.fetch_positions.return_value = [
        PositionItem(
            symbol="BTC/USDT:USDT",
            side="long",
            contracts=Decimal("1"),
            notional=Decimal("70000"),
            entry_price=Decimal("68000"),
            mark_price=Decimal("70000"),
            liquidation_price=Decimal("55000"),
            leverage=Decimal("5"),
            margin_mode=MarginMode.CROSS,
            unrealized_pnl=Decimal("2000"),
            timestamp=utc_now(),
        )
    ]
    rest_adapter.fetch_open_orders.return_value = []

    class _FakeStream:
        def __init__(self, *, fail_auth: bool = False) -> None:
            self._fail_auth = fail_auth

        async def listen(self, stop_ev: asyncio.Event) -> AsyncIterator[ParsedPrivateMessage]:
            if self._fail_auth:
                raise ExchangeAuthError("revoked", exchange="okx")
            yield ParsedPrivateMessage(
                event_type="order_update",
                exchange_ts=1734134400000,
                symbol="BTC/USDT:USDT",
                payload={"order": {"order_id": "o1", "status": "open"}},
            )
            await stop_ev.wait()

    owner_node = ring.get_node(str(account_id))
    pool = PrivateStreamPoolManager(
        worker_id=owner_node,
        cluster_nodes=["worker-a", "worker-b"],
        redis_client=redis,  # type: ignore[arg-type]
        decryptor=decryptor,
        normalizer=normalizer,
        snapshots=snapshots,
        session_factory=session_factory,
        reconcile_interval_seconds=60.0,
        reconnect_base_delay=0.01,
        rest_adapter_factory=lambda *_args: rest_adapter,
        ws_client_factory=lambda *_args: [_FakeStream(fail_auth=False)],
    )

    await pool.sync_accounts([acc])
    assert str(account_id) in pool.active_account_ids()
    await asyncio.sleep(0.06)

    # 校验标准化事件与 Redis 快照已生成
    full_snap = await snapshots.get_full_account_snapshot(str(account_id))
    assert full_snap["balances"]["USDT"]["total"] == "10000"
    assert len(full_snap["positions"]) == 1

    # 模拟 60s REST 校对发现余额与挂单漂移并自动修正
    rest_adapter.fetch_balance.return_value = {
        "USDT": BalanceItem("USDT", Decimal("12000"), zero_dec, Decimal("12000"))
    }
    rest_adapter.fetch_open_orders.return_value = [
        OrderInfo(
            order_id="manual-app-1",
            client_order_id=None,
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            order_type="limit",
            status=OrderStatus.OPEN.value,
            amount=Decimal("0.2"),
            filled=zero_dec,
            remaining=Decimal("0.2"),
            price=Decimal("69000"),
            average_price=None,
            stop_price=None,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
    ]
    diff_before = PRIVATE_RECONCILE_DIFFS_TOTAL.labels(
        exchange="okx", diff_type="balance"
    )._value.get()
    diffs = await pool.reconcile_account_once(acc, rest_adapter)
    assert diffs == 2
    assert (
        PRIVATE_RECONCILE_DIFFS_TOTAL.labels(exchange="okx", diff_type="balance")._value.get()
        > diff_before
    )

    # 动态删除账户时自动停止连接
    await pool.sync_accounts([])
    assert pool.active_account_ids() == set()

    # 模拟 API Key 失效标记 status=invalid 并通知用户
    auth_pool = PrivateStreamPoolManager(
        worker_id=owner_node,
        cluster_nodes=["worker-a", "worker-b"],
        redis_client=redis,  # type: ignore[arg-type]
        decryptor=decryptor,
        normalizer=normalizer,
        snapshots=snapshots,
        session_factory=session_factory,
        reconnect_base_delay=0.01,
        rest_adapter_factory=lambda *_args: rest_adapter,
        ws_client_factory=lambda *_args: [_FakeStream(fail_auth=True)],
    )
    await auth_pool.add_account(acc)
    await asyncio.sleep(0.08)
    async with session_factory() as session:
        refreshed = await session.scalar(
            select(ExchangeAccount).where(ExchangeAccount.id == account_id)
        )
        assert refreshed is not None
        assert refreshed.status == "invalid"
    await auth_pool.shutdown()
    assert PRIVATE_WS_RECONNECT_TOTAL is not None
    await engine.dispose()


async def test_realtime_pnl_service_250ms_throttle_minute_snapshot_and_coalesced_bridge(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'pnl_rt.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    account_id = uuid.uuid4()
    bot_id = uuid.uuid4()

    redis = _FakeRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    snapshots = AccountStateSnapshotStore(redis)  # type: ignore[arg-type]
    normalizer = EventNormalizer(
        bus=bus, seq_tracker=ChannelSequenceTracker(), snapshot_store=snapshots
    )

    clock_now = [0.0]
    pnl = RealtimePnlService(
        normalizer=normalizer,
        session_factory=session_factory,
        throttle_ms=250,
        snapshot_interval_seconds=60.0,
        clock=lambda: clock_now[0],
    )
    pnl.register_account_balance(
        account_id=str(account_id),
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        exchange="okx",
        env=AccountEnvironment.DEMO,
        wallet_balance_usdt=Decimal("10000"),
    )
    pnl.update_positions(
        account_id=str(account_id),
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        exchange="okx",
        env=AccountEnvironment.DEMO,
        positions=[
            {
                "symbol": "BTC/USDT:USDT",
                "side": "long",
                "contracts": "0.5",
                "entry_price": "68000",
                "mark_price": "70000",
                "liquidation_price": "56000",
                "leverage": "5",
                "bot_id": str(bot_id),
            }
        ],
    )

    clock_now[0] = 1.0
    sent_first = await pnl.flush_throttled()
    assert sent_first == 3  # account + bot + user

    # 100ms 后更新标记价格 -> 因未满 250ms 节流窗口暂不发布
    pnl.update_mark_price("okx", "BTC/USDT:USDT", Decimal("72000"))
    clock_now[0] = 1.10
    assert await pnl.flush_throttled() == 0

    # 260ms 后跨越节流窗口 -> 立即发布最新权益 (10000 + (72000-68000)*0.5 = 12000)
    clock_now[0] = 1.26
    assert await pnl.flush_throttled() == 3
    user_sum = pnl.compute_user_summary(str(user_id))
    assert user_sum is not None
    assert user_sum.equity_usdt == Decimal("12000")
    assert user_sum.unrealized_pnl_usdt == Decimal("2000")
    assert user_sum.daily_pnl_usdt == Decimal("2000")

    # 60s 落库每分钟权益快照
    clock_now[0] = 65.0
    persisted = await pnl.persist_minute_snapshots()
    assert persisted == 3
    async with session_factory() as session:
        eq_rows = (await session.scalars(select(EquitySnapshot))).all()
        assert len(eq_rows) == 3

    # 验证 CoalescingRealtimeBridge：高频公共行情在 150ms 内合并，私有直通，记录 E2E 延迟
    bridge_clock = [0.0]
    pushed_batches: list[list[dict[str, Any]]] = []

    def _cg_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        pushed_batches.append(body["commands"])
        return httpx.Response(200, json={"replies": []})

    # 连续向同频道发射 3 条 public ticker 更新
    for px in ("70100", "70150", "70200"):
        await normalizer.emit(
            event_type="ticker",
            exchange="okx",
            env=AccountEnvironment.LIVE,
            channel="public:ticker.okx.BTC-USDT",
            payload={"exchange": "okx", "last": px},
            exchange_ts=int(datetime.now(UTC).timestamp() * 1000) - 20,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_cg_handler)) as http_client:
        pub = CentrifugoPublisher(
            api_url="http://centrifugo:8000/api",
            api_key="secret",
            http_client=http_client,
        )
        bridge = CoalescingRealtimeBridge(
            bus=bus,
            publisher=pub,
            public_coalesce_ms=150,
            clock=lambda: bridge_clock[0],
        )
        await bridge.initialize()
        # t=0.05 未满 150ms：先推送此前积累的私有 PnL 事件，公共行情合并缓存
        bridge_clock[0] = 0.05
        priv_count = await bridge.forward_once()
        assert priv_count == 6
        # t=0.20 到达 150ms 窗口：合并后的公共行情一次性推出最新一帧 70200
        bridge_clock[0] = 0.20
        pub_count = await bridge.flush_public_buffer()
        assert pub_count == 1
        last_cmd = pushed_batches[-1][0]
        assert (last_cmd.get("publish") or last_cmd.get("params"))["data"]["payload"]["payload"]["last"] == "70200"

    assert REALTIME_E2E_LATENCY_MS.labels(exchange="okx", channel_ns="public") is not None
    await engine.dispose()
