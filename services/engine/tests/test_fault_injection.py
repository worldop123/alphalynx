"""上线前全链路故障注入测试套件（Chaos / Fault Injection）。

覆盖 7 大高危故障场景：
1. 交易所断网：指数退避重试 + 断路器熔断（OPEN）与冷却恢复（HALF_OPEN -> CLOSED）
2. WebSocket 断开：私有流自动重连计数、拉取 REST 快照补全断档、seq 单调递增
3. 下单超时：交易所已接单但响应超时，OMS 通过 client_order_id 探测防重单（严格只下 1 单）
4. Worker 进程被 kill：分布式锁失效后备用 Worker 接管、对账修复挂单与幽灵仓位
5. Redis 重启：短暂断连故障后 RedisEventBus / SnapshotStore 自动恢复且不污染状态
6. 数据库短暂不可用：OperationalError 短暂故障后重试恢复并保证落库完整
7. DeepSeek 超时：AiDecisionOrchestrator 安全降级为纯规则决断并记录审计日志
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from alphalynx_engine.ai import (
    AiDecisionOrchestrator,
    LLMProviderConfig,
    MarketContextBuilder,
    OpenAICompatibleLLMClient,
)
from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.core.runner import BotWorkerManager
from alphalynx_engine.exchanges.exceptions import ExchangeNetworkError
from alphalynx_engine.exchanges.types import (
    BalanceItem,
    MarginMode,
    OrderInfo,
    OrderRequest,
    PositionItem,
)
from alphalynx_engine.execution import OmsOrderStatus, OrderManager
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.realtime.normalizer import AccountStateSnapshotStore, EventNormalizer
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_engine.streams.binance_ws import ParsedPrivateMessage
from alphalynx_engine.streams.metrics import PRIVATE_WS_RECONNECT_TOTAL
from alphalynx_engine.streams.pool_manager import PrivateStreamPoolManager
from alphalynx_shared.crypto.envelope import ExchangeSecretPayload
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    AiCallRecord,
    Bot,
    BotEvent,
    BotOrder,
    ExchangeAccount,
    ExchangeCredential,
    Tenant,
    TradingModeProfile,
    User,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    BotStatus,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
    TradingMode,
)
from alphalynx_shared.resilience import (
    AsyncCircuitBreaker,
    CircuitBreakerOpenError,
    CircuitState,
    RetryPolicy,
    execute_with_resilience,
)
from alphalynx_shared.types import ZERO, to_utc_ms, utc_now
from sqlalchemy import select
from sqlalchemy.exc import OperationalError


class _FaultyMemoryRedis:
    """支持故障注入（断连/重启期间报错）的内存异步 Redis 替身。"""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self.down: bool = False
        self._seq = 0

    def _check_alive(self) -> None:
        if self.down:
            raise ConnectionError("Redis connection lost during simulated restart")

    async def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool = False,
        ex: int | None = None,
    ) -> bool:
        self._check_alive()
        _ = ex
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    async def get(self, key: str) -> str | None:
        self._check_alive()
        return self.kv.get(key)

    async def eval(self, _script: str, _numkeys: int, key: str, owner: str) -> int:
        self._check_alive()
        if self.kv.get(key) == owner:
            del self.kv[key]
            return 1
        return 0

    async def xadd(
        self,
        stream: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        self._check_alive()
        _ = (maxlen, approximate)
        self._seq += 1
        entry_id = f"{to_utc_ms(utc_now())}-{self._seq}"
        self.streams.setdefault(stream, []).append((entry_id, dict(fields)))
        return entry_id


class _StubDecryptor:
    async def decrypt_account(self, _account: ExchangeAccount) -> ExchangeSecretPayload:
        return ExchangeSecretPayload(
            api_key="fault_test_key",
            api_secret="fault_test_secret",
            passphrase="fault_test_passphrase",
        )


def _make_order_info(
    *,
    oid: str,
    cid: str | None,
    symbol: str = "BTC/USDT:USDT",
    status: str = "open",
    amount: Decimal = Decimal("0.1"),
    filled: Decimal = ZERO,
    price: Decimal | None = Decimal("95000"),
) -> OrderInfo:
    now = utc_now()
    return OrderInfo(
        order_id=oid,
        client_order_id=cid,
        symbol=symbol,
        side=OrderSide.BUY,
        order_type="limit",
        status=status,
        amount=amount,
        filled=filled,
        remaining=max(ZERO, amount - filled),
        price=price,
        average_price=price if filled > ZERO else None,
        stop_price=None,
        created_at=now,
        updated_at=now,
    )


async def test_fault_exchange_network_outage_retry_and_circuit_breaker() -> None:
    """场景 1：交易所断网时指数退避重试恢复；持续断网触发断路器开启并在冷却后半开恢复。"""
    now_clock = [100.0]
    breaker = AsyncCircuitBreaker(
        "okx:demo:fault_test",
        failure_threshold=3,
        recovery_timeout_seconds=10.0,
        clock=lambda: now_clock[0],
    )
    policy = RetryPolicy(
        max_retries=2,
        base_delay_seconds=0.001,
        max_delay_seconds=0.002,
        jitter_ratio=0.0,
    )

    # 1a. 短暂断网 2 次后第 3 次恢复正常
    transient_attempts = 0

    async def _flaky_ticker() -> Decimal:
        nonlocal transient_attempts
        transient_attempts += 1
        if transient_attempts <= 2:
            raise ExchangeNetworkError("exchange socket reset", exchange="okx")
        return Decimal("95120.5")

    price = await execute_with_resilience(
        _flaky_ticker,
        timeout_seconds=1.0,
        retry_policy=policy,
        circuit_breaker=breaker,
        retry_exceptions=(ExchangeNetworkError, TimeoutError, asyncio.TimeoutError, OSError),
    )
    assert price == Decimal("95120.5")
    assert transient_attempts == 3
    assert breaker.state == CircuitState.CLOSED

    # 1b. 持续断网超过阈值 -> 断路器跳闸 OPEN，后续请求被快速拒绝（不打向交易所）
    sustained_attempts = 0

    async def _outage_ticker() -> Decimal:
        nonlocal sustained_attempts
        sustained_attempts += 1
        raise ExchangeNetworkError("503 network unreachable", exchange="okx")

    with pytest.raises(ExchangeNetworkError):
        await execute_with_resilience(
            _outage_ticker,
            timeout_seconds=1.0,
            retry_policy=policy,
            circuit_breaker=breaker,
            retry_exceptions=(ExchangeNetworkError, TimeoutError, asyncio.TimeoutError, OSError),
        )
    assert sustained_attempts == 3
    assert breaker.state == CircuitState.OPEN

    calls_before_short_circuit = sustained_attempts
    with pytest.raises(CircuitBreakerOpenError):
        await execute_with_resilience(
            _outage_ticker,
            timeout_seconds=1.0,
            retry_policy=policy,
            circuit_breaker=breaker,
            retry_exceptions=(ExchangeNetworkError, TimeoutError, asyncio.TimeoutError, OSError),
        )
    assert sustained_attempts == calls_before_short_circuit

    # 1c. 冷却期结束后进入 HALF_OPEN，探测成功即恢复 CLOSED
    now_clock[0] += 11.0
    assert breaker.state == CircuitState.HALF_OPEN

    async def _recovered_ticker() -> Decimal:
        return Decimal("95200")

    recovered = await execute_with_resilience(
        _recovered_ticker,
        timeout_seconds=1.0,
        retry_policy=policy,
        circuit_breaker=breaker,
        retry_exceptions=(ExchangeNetworkError, TimeoutError, asyncio.TimeoutError, OSError),
    )
    assert recovered == Decimal("95200")
    assert breaker.state == CircuitState.CLOSED


async def test_fault_websocket_disconnect_reconnects_and_reconciles() -> None:
    """场景 2：私有 WebSocket 断开重连，自动拉取 REST 快照校对并维持单调递增 seq。"""
    redis = _FaultyMemoryRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    tracker = ChannelSequenceTracker()
    snapshots = AccountStateSnapshotStore(redis)  # type: ignore[arg-type]
    normalizer = EventNormalizer(bus=bus, seq_tracker=tracker, snapshot_store=snapshots)

    acc_id = uuid.uuid4()
    user_id = uuid.uuid4()
    tenant_id = uuid.uuid4()
    account = ExchangeAccount(
        id=acc_id,
        tenant_id=tenant_id,
        user_id=user_id,
        exchange="okx",
        env="demo",
        label="Fault WS Account",
        key_id="k1",
        dek_nonce_b64="n",
        encrypted_dek_b64="d",
        encrypted_key={"nonce_b64": "a", "ciphertext_b64": "b"},
        encrypted_secret={"nonce_b64": "a", "ciphertext_b64": "b"},
        encrypted_passphrase=None,
        key_fingerprint="fp-ws-fault",
        masked_api_key="okx***1234",
        permissions={"read": True, "trade": True, "withdraw": False},
        status="active",
    )

    rest_pulls = 0
    ws_connects = 0

    class _FakeRestAdapter:
        async def fetch_balance(self) -> list[BalanceItem]:
            nonlocal rest_pulls
            rest_pulls += 1
            bal = Decimal("5000") if rest_pulls == 1 else Decimal("5250")
            return [BalanceItem(currency="USDT", free=bal, used=ZERO, total=bal, equity=bal)]

        async def fetch_positions(self) -> list[PositionItem]:
            return []

        async def fetch_open_orders(self, symbol: str | None = None) -> list[OrderInfo]:
            _ = symbol
            if rest_pulls <= 1:
                return []
            return [_make_order_info(oid="rest-missed-1", cid="c-missed-1")]

        async def fetch_my_trades(
            self, symbol: str | None = None, since: int | None = None, limit: int = 100
        ) -> list[Any]:
            _ = (symbol, since, limit)
            return []

        async def close(self) -> None:
            return None

    class _DroppingWsClient:
        async def listen(self, stop_event: asyncio.Event) -> AsyncIterator[ParsedPrivateMessage]:
            nonlocal ws_connects
            ws_connects += 1
            if ws_connects == 1:
                yield ParsedPrivateMessage(
                    event_type="order_update",
                    exchange_ts=to_utc_ms(utc_now()),
                    symbol="BTC/USDT:USDT",
                    payload={"order_id": "ws-before-drop"},
                )
                raise ConnectionError("simulated_ws_disconnect")

            yield ParsedPrivateMessage(
                event_type="order_update",
                exchange_ts=to_utc_ms(utc_now()),
                symbol="BTC/USDT:USDT",
                payload={"order_id": "ws-after-reconnect"},
            )
            stop_event.set()

        async def close(self) -> None:
            return None

    pool = PrivateStreamPoolManager(
        worker_id="ws-node-1",
        cluster_nodes=["ws-node-1"],
        redis_client=redis,  # type: ignore[arg-type]
        decryptor=_StubDecryptor(),  # type: ignore[arg-type]
        normalizer=normalizer,
        snapshots=snapshots,
        reconcile_interval_seconds=10.0,
        reconnect_base_delay=0.01,
        rest_adapter_factory=lambda *_a: _FakeRestAdapter(),  # type: ignore[arg-type]
        ws_client_factory=lambda *_a: [_DroppingWsClient()],
    )

    before_reconn = PRIVATE_WS_RECONNECT_TOTAL.labels(
        exchange="okx", env="demo", reason="ConnectionError"
    )._value.get()

    stop_ev = asyncio.Event()

    class _BoundedWsClient(_DroppingWsClient):
        async def listen(self, local_stop: asyncio.Event) -> AsyncIterator[ParsedPrivateMessage]:
            nonlocal ws_connects
            ws_connects += 1
            if ws_connects == 1:
                yield ParsedPrivateMessage(
                    event_type="order_update",
                    exchange_ts=to_utc_ms(utc_now()),
                    symbol="BTC/USDT:USDT",
                    payload={"order_id": "ws-before-drop"},
                )
                raise ConnectionError("simulated_ws_disconnect")
            yield ParsedPrivateMessage(
                event_type="order_update",
                exchange_ts=to_utc_ms(utc_now()),
                symbol="BTC/USDT:USDT",
                payload={"order_id": "ws-after-reconnect"},
            )
            stop_ev.set()
            local_stop.set()

    pool._ws_client_factory = lambda *_a: [_BoundedWsClient()]  # noqa: SLF001
    await asyncio.wait_for(pool._account_supervisor(account, stop_ev), timeout=3.0)  # noqa: SLF001

    after_reconn = PRIVATE_WS_RECONNECT_TOTAL.labels(
        exchange="okx", env="demo", reason="ConnectionError"
    )._value.get()

    assert ws_connects == 2
    assert rest_pulls >= 2
    assert after_reconn >= before_reconn + 1

    # 验证断线重连拉取的 REST 快照已补回断档期间新增余额与挂单
    snap = await snapshots.get_full_account_snapshot(str(acc_id))
    assert snap["balances"][0]["total"] == "5250"
    assert any(o["order_id"] == "rest-missed-1" for o in snap["open_orders"])


async def test_fault_order_timeout_idempotent_prevents_duplicate() -> None:
    """场景 3：下单请求超时（交易所已收单但回包超时），OMS 幂等探测防重单（严格只下 1 单）。"""
    shield = LynxShield(signing_secret="fault-shield-secret-2026")
    oms = OrderManager(shield=shield)

    policy = RiskPolicy.from_mode(TradingMode.STEADY, allowed_strategies=("trend_following",))
    intent = OrderIntent(
        intent_id="idem-timeout-001",
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        bot_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("0.05"),
        price=Decimal("94500"),
        reference_price=Decimal("94500"),
        leverage=Decimal("2"),
        stop_loss_price=Decimal("92500"),
        strategy_code="trend_following",
    )
    verdict = shield.evaluate(
        intent,
        policy=policy,
        account=AccountRiskSnapshot(
            current_equity_usdt=Decimal("10000"),
            peak_equity_usdt=Decimal("10000"),
            daily_start_equity_usdt=Decimal("10000"),
            daily_pnl_usdt=ZERO,
        ),
    )
    assert verdict.decision == RiskDecision.APPROVED

    exchange_book: dict[str, OrderInfo] = {}
    create_calls = 0

    class _TimeoutAfterCreateAdapter:
        exchange = "okx"

        async def create_order(self, req: OrderRequest) -> OrderInfo:
            nonlocal create_calls
            create_calls += 1
            assert req.client_order_id is not None
            # 交易所侧实际已落单成功，但响应在网关处超时
            exchange_book[req.client_order_id] = _make_order_info(
                oid="ex-timeout-ack-77",
                cid=req.client_order_id,
                symbol=req.symbol,
                status="open",
                amount=req.amount,
                price=req.price,
            )
            raise ExchangeNetworkError("read timeout after exchange accepted order", exchange="okx")

        async def fetch_order(
            self, _order_id: str, _symbol: str, *, client_order_id: str | None = None
        ) -> OrderInfo:
            if client_order_id and client_order_id in exchange_book:
                return exchange_book[client_order_id]
            raise AssertionError("unexpected fetch_order miss")

        async def fetch_open_orders(self, _symbol: str | None = None) -> list[OrderInfo]:
            return list(exchange_book.values())

    adapter = _TimeoutAfterCreateAdapter()

    async def _no_sleep(_sec: float) -> None:
        return None

    rec1 = await oms.submit_idempotent(
        intent,
        risk_token=verdict.token,
        adapter=adapter,  # type: ignore[arg-type]
        sleep_fn=_no_sleep,
    )
    # 再次重放相同意图，依然直接复用幂等档案，create_calls 严格保持 1
    rec2 = await oms.submit_idempotent(
        intent,
        risk_token=verdict.token,
        adapter=adapter,  # type: ignore[arg-type]
        sleep_fn=_no_sleep,
    )
    assert create_calls == 1
    assert rec1 is rec2
    assert rec1.exchange_order_id == "ex-timeout-ack-77"
    assert rec1.status == OmsOrderStatus.NEW


async def test_fault_worker_killed_failover_and_reconcile(tmp_path: Path) -> None:
    """场景 4：Worker 进程被 kill 后锁失效，备用 Worker 接管并对账修复订单与幽灵仓位。"""
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'fault_failover.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    tid, uid, cid, pid, bid = (
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
    )
    async with sf() as session, session.begin():
        session.add(Tenant(id=tid, name="Failover Tenant", slug=f"ft-{tid.hex[:6]}"))
        session.add(
            User(
                id=uid,
                tenant_id=tid,
                email=f"ft_{uid.hex[:6]}@alphalynx.io",
                display_name="FaultTester",
                password_hash="argon2",
            )
        )
        session.add(
            ExchangeCredential(
                id=cid,
                tenant_id=tid,
                user_id=uid,
                exchange="okx",
                environment="demo",
                label="OKX Demo",
                masked_api_key="okx_****1234",
                key_fingerprint=f"fp-{cid.hex[:8]}",
                encrypted_envelope={"version": 1},
            )
        )
        session.add(
            TradingModeProfile(
                id=pid,
                tenant_id=tid,
                user_id=uid,
                name="Steady",
                mode="steady",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=["ema_trend"],
                is_circuit_breaker_enabled=True,
                is_default=True,
            )
        )
        bot = Bot(
            id=bid,
            tenant_id=tid,
            user_id=uid,
            credential_id=cid,
            profile_id=pid,
            name="FailoverBot",
            exchange="okx",
            environment="demo",
            market_type="linear_perp",
            symbol="BTC/USDT:USDT",
            symbols_json=["BTC/USDT:USDT"],
            strategy_code="ema_trend",
            trading_mode="steady",
            status=BotStatus.CREATED.value,
            strategy_params={"qty": "0.1"},
            allocated_equity_usdt=Decimal("2000"),
            current_equity_usdt=Decimal("2000"),
            peak_equity_usdt=Decimal("2000"),
            daily_pnl_usdt=ZERO,
        )
        session.add(bot)
        # 本地账本残留 1 笔在原 Worker 崩溃前尚未关闭的订单（交易所已不存在）
        session.add(
            BotOrder(
                tenant_id=tid,
                user_id=uid,
                bot_id=bid,
                client_order_id="stale-before-kill-1",
                exchange_order_id="ex-stale-1",
                exchange="okx",
                env="demo",
                symbol="BTC/USDT:USDT",
                side="buy",
                order_type="limit",
                status="open",
                price=Decimal("94000"),
                amount=Decimal("0.1"),
                filled=ZERO,
                avg_price=None,
                fee=ZERO,
            )
        )

    redis = _FaultyMemoryRedis()
    norm = EventNormalizer(
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=AccountStateSnapshotStore(redis),  # type: ignore[arg-type]
    )
    reg = get_strategy_registry()

    mock_adapter = AsyncMock()
    mock_adapter.fetch_open_orders.return_value = [
        _make_order_info(oid="ex-live-orphan-2", cid="c-orphan-2", amount=Decimal("0.05"))
    ]
    mock_adapter.fetch_positions.return_value = [
        PositionItem(
            symbol="BTC/USDT:USDT",
            side="long",
            contracts=Decimal("0.25"),
            notional=Decimal("23750"),
            entry_price=Decimal("95000"),
            mark_price=Decimal("95100"),
            liquidation_price=Decimal("65000"),
            leverage=Decimal("3"),
            margin_mode=MarginMode.ISOLATED,
            unrealized_pnl=Decimal("25"),
            timestamp=utc_now(),
        )
    ]
    mock_adapter.fetch_my_trades.return_value = []

    w_killed = BotWorkerManager(
        worker_id="worker-killed",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=reg,
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    w_backup = BotWorkerManager(
        worker_id="worker-backup",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=reg,
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    await w_killed.beat_heartbeat()
    await w_backup.beat_heartbeat()
    await redis.set(f"lock:bot_runner:{bid}", "worker-killed", nx=True, ex=30)

    # 模拟 worker-killed 被 SIGKILL（心跳与锁超时释放），worker-backup 刷新分片环并接管
    redis.kv.pop("bot:worker:heartbeat:worker-killed", None)
    redis.kv.pop(f"lock:bot_runner:{bid}", None)

    alive = await w_backup.refresh_cluster_workers()
    assert alive == ["worker-backup"]
    assert w_backup.owns_bot(str(bid)) is True

    policy = RiskPolicy.from_mode(TradingMode.STEADY, allowed_strategies=("ema_trend",))
    runtime = await w_backup.start_bot(bot, policy=policy, reason="备用 Worker 接管")
    assert runtime is not None
    assert runtime.pnl_tracker.positions["BTC/USDT:USDT"].signed_qty == Decimal("0.25")

    async with sf() as session:
        stale_row = await session.scalar(
            select(BotOrder).where(BotOrder.client_order_id == "stale-before-kill-1")
        )
        assert stale_row is not None
        assert stale_row.status == "reconciled_closed"
        orphan_row = await session.scalar(
            select(BotOrder).where(BotOrder.exchange_order_id == "ex-live-orphan-2")
        )
        # 无 ALX 前缀的交易所挂单属于账户真实层的外部手动单，按 SSOT 设计不得被误认领进机器人订单账本
        assert orphan_row is None
        evs = (await session.scalars(select(BotEvent).where(BotEvent.bot_id == bid))).all()
        assert any(e.event_type == "ghost_position_detected" for e in evs)

    await w_backup.shutdown()
    await engine.dispose()


async def test_fault_redis_restart_transient_failure_and_recovery() -> None:
    """场景 5：Redis 重启短暂不可用后自动恢复，实时事件流与账户快照继续写入且 seq 不回退。"""
    redis = _FaultyMemoryRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    tracker = ChannelSequenceTracker()
    snapshots = AccountStateSnapshotStore(redis)  # type: ignore[arg-type]
    norm = EventNormalizer(bus=bus, seq_tracker=tracker, snapshot_store=snapshots)

    ev1 = await norm.emit(
        event_type="ticker",
        exchange="okx",
        env=AccountEnvironment.DEMO,
        channel="public:ticker.okx.BTC-USDT-USDT",
        payload={"last": "95000"},
    )
    assert ev1.seq == 1

    # 模拟 Redis 重启窗口：底层连接中断抛出 ConnectionError
    redis.down = True
    with pytest.raises(ConnectionError, match="Redis"):
        await norm.emit(
            event_type="ticker",
            exchange="okx",
            env=AccountEnvironment.DEMO,
            channel="public:ticker.okx.BTC-USDT-USDT",
            payload={"last": "95010"},
        )

    # Redis 重启完毕恢复可用 -> 后续推送与快照立即恢复成功，且序列号单调递增不倒退
    redis.down = False
    ev2 = await norm.emit(
        event_type="ticker",
        exchange="okx",
        env=AccountEnvironment.DEMO,
        channel="public:ticker.okx.BTC-USDT-USDT",
        payload={"last": "95020"},
    )
    assert ev2.seq > ev1.seq
    snap = await snapshots.get_channel_snapshot("public:ticker.okx.BTC-USDT-USDT")
    assert snap is not None
    assert snap["data"]["last"] == "95020"


async def test_fault_database_transient_unavailability_recovery(tmp_path: Path) -> None:
    """场景 6：数据库短暂不可用（OperationalError）后自动退避重试并恢复正常读写。"""
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'fault_db.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    attempts = 0
    tid = uuid.uuid4()

    async def _write_tenant_with_fault() -> str:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise OperationalError(
                "INSERT INTO tenants ...", {}, Exception("database temporarily unavailable")
            )
        async with sf() as session, session.begin():
            session.add(Tenant(id=tid, name="DB Recovery Tenant", slug=f"dbr-{tid.hex[:6]}"))
        return str(tid)

    saved_tid = await execute_with_resilience(
        _write_tenant_with_fault,
        timeout_seconds=2.0,
        retry_policy=RetryPolicy(
            max_retries=3, base_delay_seconds=0.005, max_delay_seconds=0.01, jitter_ratio=0.0
        ),
        retry_exceptions=(OperationalError,),
    )
    assert saved_tid == str(tid)
    assert attempts == 3

    async with sf() as session:
        row = await session.scalar(select(Tenant).where(Tenant.id == tid))
        assert row is not None
        assert row.name == "DB Recovery Tenant"

    await engine.dispose()


async def test_fault_deepseek_timeout_degrades_to_rules(tmp_path: Path) -> None:
    """场景 7：DeepSeek 调用超时后 AiDecisionOrchestrator 自动降级为纯规则决断并持久化错误审计。"""
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'fault_deepseek.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    tid, uid = uuid.uuid4(), uuid.uuid4()
    async with sf() as session, session.begin():
        session.add(
            Tenant(id=tid, name="AI Fault Tenant", slug=f"aif-{tid.hex[:6]}", plan_tier="pro")
        )
        session.add(
            User(
                id=uid,
                tenant_id=tid,
                email=f"aif_{uid.hex[:6]}@alphalynx.io",
                display_name="AiFault",
                password_hash="argon2",
            )
        )

    def _timeout_transport(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("DeepSeek upstream timed out")

    http = httpx.AsyncClient(transport=httpx.MockTransport(_timeout_transport))
    llm_client = OpenAICompatibleLLMClient(
        LLMProviderConfig(
            provider="deepseek",
            api_key="sk-fault-test",
            timeout_seconds=0.05,
            max_retries=0,
        ),
        http_client=http,
    )
    orchestrator = AiDecisionOrchestrator(
        llm_client=llm_client,
        shield=LynxShield(signing_secret="fault-shield-secret-2026"),
    )
    summary = MarketContextBuilder().build(
        symbol="BTC/USDT:USDT",
        timeframe="1h",
        last_price=Decimal("95000"),
        trends_by_tf={"15m": "up", "1h": "up", "4h": "up"},
        indicators={"ema20": "94200", "rsi14": "61", "adx": "29"},
        volatility_pct=Decimal("1.8"),
    )

    async with sf() as session, session.begin():
        res = await orchestrator.decide(
            summary=summary,
            tenant_id=str(tid),
            user_id=str(uid),
            plan_tier="pro",
            session=session,
        )
        assert res.fallback_triggered is True
        assert "Timeout" in res.fallback_reason or "ReadTimeout" in res.fallback_reason
        assert res.decision.symbol == "BTC/USDT:USDT"
        assert res.decision.action in {"open_long", "open_short", "close", "hold", "adjust"}

    async with sf() as session:
        err_calls = (
            await session.scalars(select(AiCallRecord).where(AiCallRecord.user_id == uid))
        ).all()
        assert any(c.status == "error" for c in err_calls)

    await http.aclose()
    await engine.dispose()
