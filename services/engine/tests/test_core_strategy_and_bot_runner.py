"""services/engine/tests/test_core_strategy_and_bot_runner.py — 策略框架与机器人运行时单元测试。"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from alphalynx_engine.core.builtin_strategies import (
    EmaTrendStrategy,
    GridNeutralStrategy,
    RsiReversionStrategy,
)
from alphalynx_engine.core.events import (
    AISignalEvent,
    BarEvent,
    FillEvent,
    FundingEvent,
    OrderBookEvent,
    OrderUpdateEvent,
    TickEvent,
    TimerEvent,
)
from alphalynx_engine.core.registry import StrategyRegistry, get_strategy_registry
from alphalynx_engine.core.runner import (
    BotControlCommand,
    BotWorkerManager,
    publish_bot_command,
)
from alphalynx_engine.core.state_machine import BotStateMachine, InvalidBotTransitionError
from alphalynx_engine.core.strategy import BaseStrategy, StrategyMetadata
from alphalynx_engine.exchanges.types import MarginMode, OrderInfo, PositionItem
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.realtime.normalizer import AccountStateSnapshotStore, EventNormalizer
from alphalynx_engine.risk.models import RiskPolicy
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    Bot,
    BotEvent,
    BotFill,
    BotLog,
    BotOrder,
    ExchangeCredential,
    PositionsSnapshot,
    Tenant,
    TradingModeProfile,
    User,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    BotStatus,
    MarketType,
    OrderSide,
    OrderType,
    TradingMode,
)
from alphalynx_shared.types import ZERO, utc_now
from pydantic import BaseModel, Field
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
        return [(b"alphalynx:bot:commands", batch)]

    async def xack(self, _stream: str, _group: str, *ids: str) -> int:
        self.acked.extend(ids)
        return len(ids)


class _LifecycleTestParams(BaseModel):
    qty: Decimal = Field(default=Decimal("0.05"), gt=ZERO, description="测试下单数量")


class _LifecycleProbeStrategy(BaseStrategy[_LifecycleTestParams]):
    params_model = _LifecycleTestParams
    metadata = StrategyMetadata(
        key="probe_strategy",
        name="生命周期探针策略",
        category="trend",
        supported_markets=(MarketType.LINEAR_PERP,),
        risk_level="low",
        min_capital_usdt=Decimal("50"),
        suitable_regimes=("all",),
    )

    def __init__(self, params: dict[str, Any] | _LifecycleTestParams | None = None) -> None:
        super().__init__(params)
        self.seen_events: list[str] = []

    async def on_init(self) -> None:
        self.seen_events.append("init")

    async def on_start(self) -> None:
        self.seen_events.append("start")

    async def on_bar(self, event: BarEvent) -> None:
        self.seen_events.append(f"bar:{event.close}")
        if self.ctx.get_position(event.symbol) == ZERO and self.ctx.get_indicators(event.symbol):
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=self.params.qty,
                reference_price=event.close,
                stop_loss_price=event.close - Decimal("1000"),
            )

    async def on_tick(self, event: TickEvent) -> None:
        self.seen_events.append(f"tick:{event.last}")

    async def on_orderbook(self, event: OrderBookEvent) -> None:
        self.seen_events.append(f"book:{event.symbol}")

    async def on_funding(self, event: FundingEvent) -> None:
        self.seen_events.append(f"funding:{event.funding_rate}")

    async def on_order_update(self, event: OrderUpdateEvent) -> None:
        self.seen_events.append(f"order:{event.status}")

    async def on_fill(self, event: FillEvent) -> None:
        self.seen_events.append(f"fill:{event.amount}")

    async def on_timer(self, event: TimerEvent) -> None:
        self.seen_events.append(f"timer:{event.timer_id}")

    async def on_ai_signal(self, event: AISignalEvent) -> None:
        self.seen_events.append(f"ai:{event.stance}")

    async def on_stop(self) -> None:
        self.seen_events.append("stop")

    def save_state(self) -> dict[str, Any]:
        return {"seen_count": len(self.seen_events)}

    def load_state(self, state: dict[str, Any]) -> None:
        self.seen_events.append(f"restored:{state.get('seen_count', 0)}")


async def _seed_bot_db(
    tmp_path: Path,
    *,
    db_name: str,
    env: AccountEnvironment = AccountEnvironment.SHADOW,
    strategy_code: str = "probe_strategy",
    strategy_params: dict[str, Any] | None = None,
) -> tuple[Any, Bot]:
    db_url = f"sqlite+aiosqlite:///{tmp_path / db_name}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    cred_id = uuid.uuid4()
    profile_id = uuid.uuid4()
    bot_id = uuid.uuid4()

    bot = Bot(
        id=bot_id,
        tenant_id=tenant_id,
        user_id=user_id,
        credential_id=cred_id,
        profile_id=profile_id,
        name="Core Test Bot",
        exchange="okx",
        environment=env.value,
        market_type=MarketType.LINEAR_PERP.value,
        symbol="BTC/USDT:USDT",
        symbols_json=["BTC/USDT:USDT"],
        mode="paper" if env != AccountEnvironment.LIVE else "live",
        strategy_code=strategy_code,
        trading_mode=TradingMode.STEADY.value,
        status=BotStatus.CREATED.value,
        strategy_params=strategy_params or {},
        allocated_equity_usdt=Decimal("10000"),
        current_equity_usdt=Decimal("10000"),
        peak_equity_usdt=Decimal("10000"),
    )

    async with session_factory() as session, session.begin():
        session.add(Tenant(id=tenant_id, name="CoreT", slug=f"core-{tenant_id.hex[:6]}"))
        session.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email=f"core-{user_id.hex[:6]}@alphalynx.io",
                display_name="Core User",
                password_hash="hash",  # noqa: S106
            )
        )
        session.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                environment=env.value,
                label="Cred",
                masked_api_key="okx_****1234",
                key_fingerprint=f"fp-{cred_id.hex[:8]}",
                encrypted_envelope={"version": 1},
            )
        )
        session.add(
            TradingModeProfile(
                id=profile_id,
                tenant_id=tenant_id,
                user_id=user_id,
                mode=TradingMode.STEADY.value,
                name="Steady",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("2"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=[],
            )
        )
        session.add(bot)

    return (engine, session_factory), bot


def test_strategy_registry_autodiscover_and_pydantic_schema() -> None:
    reg = get_strategy_registry()
    strategies = reg.list_strategies()
    keys = {s["key"] for s in strategies}
    assert {"ema_trend", "rsi_reversion", "grid_neutral"} <= keys

    ema_schema = reg.get_strategy_schema("ema_trend")
    assert ema_schema["category"] == "trend"
    assert "fast_period" in ema_schema["params_schema"]["properties"]
    assert ema_schema["params_schema"]["properties"]["fast_period"]["minimum"] == 2


async def test_state_machine_strict_transitions_and_audit_events(tmp_path: Path) -> None:
    (engine, session_factory), bot = await _seed_bot_db(tmp_path, db_name="sm.db")
    try:
        async with session_factory() as session, session.begin():
            db_bot = await session.scalar(select(Bot).where(Bot.id == bot.id))
            assert db_bot is not None
            await BotStateMachine.transition(
                db_bot, BotStatus.RUNNING, reason="启动实盘测试", session=session
            )
            await BotStateMachine.transition(
                db_bot, BotStatus.CIRCUIT_BROKEN, reason="单日亏损达到熔断线", session=session
            )
            # 熔断后严禁直接跃迁回 RUNNING
            with pytest.raises(InvalidBotTransitionError):
                await BotStateMachine.transition(
                    db_bot, BotStatus.RUNNING, reason="绕过复核", session=session
                )
            await BotStateMachine.transition(
                db_bot, BotStatus.STOPPED, reason="人工复核重置停止", session=session
            )

        async with session_factory() as session:
            events = (
                await session.scalars(
                    select(BotEvent).where(BotEvent.bot_id == bot.id).order_by(BotEvent.occurred_at)
                )
            ).all()
            assert len(events) == 3
            assert events[1].to_status == BotStatus.CIRCUIT_BROKEN.value
            assert "熔断" in events[1].reason
    finally:
        await engine.dispose()


async def test_shadow_and_demo_parity_events_orders_fills_pnl_and_state(tmp_path: Path) -> None:
    # 1. 本地影子盘运行策略：覆盖全部 8 类事件 + 撮合 + 资金费 + PnL + 状态持久化
    (engine_shadow, sf_shadow), bot_shadow = await _seed_bot_db(
        tmp_path, db_name="shadow.db", env=AccountEnvironment.SHADOW
    )
    reg = StrategyRegistry()
    reg.auto_discover("alphalynx_engine.core.builtin_strategies")
    reg.register(_LifecycleProbeStrategy)

    redis = _FakeRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    norm = EventNormalizer(
        bus=bus,
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=AccountStateSnapshotStore(redis),  # type: ignore[arg-type]
    )
    policy = RiskPolicy.from_mode(TradingMode.STEADY)

    mgr_shadow = BotWorkerManager(
        worker_id="w1",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf_shadow,
        registry=reg,
        normalizer=norm,
    )
    rt = await mgr_shadow.start_bot(bot_shadow, policy=policy, reason="启动影子盘")
    assert rt is not None
    assert rt.bot.status == BotStatus.PAPER.value

    await rt.dispatch_event(
        TickEvent(exchange="okx", symbol="BTC/USDT:USDT", last=Decimal("70000"), ts_ms=1000)
    )
    await rt.dispatch_event(
        OrderBookEvent(
            exchange="okx",
            symbol="BTC/USDT:USDT",
            bids=((Decimal("69999"), Decimal("2")),),
            asks=((Decimal("70001"), Decimal("2")),),
            ts_ms=1001,
        )
    )
    outcomes = await rt.dispatch_event(
        BarEvent(
            exchange="okx",
            symbol="BTC/USDT:USDT",
            timeframe="1m",
            open_time_ms=60_000,
            open=Decimal("70000"),
            high=Decimal("70100"),
            low=Decimal("69950"),
            close=Decimal("70000"),
            volume=Decimal("10"),
        )
    )
    assert len(outcomes) == 1 and outcomes[0].approved is True
    assert rt.pnl_tracker.positions["BTC/USDT:USDT"].signed_qty == Decimal("0.05")

    # 价格上涨 + 资金费率结算 + 定时器快照 + AI 信号
    await rt.dispatch_event(
        FundingEvent(
            exchange="okx",
            symbol="BTC/USDT:USDT",
            funding_rate=Decimal("0.0001"),
            mark_price=Decimal("72000"),
            ts_ms=120_000,
        )
    )
    await rt.dispatch_event(
        TimerEvent(timer_id="minute-snap", interval_seconds=60, fired_at_ms=120_000)
    )
    await rt.dispatch_event(
        AISignalEvent(
            signal_id="sig-1",
            symbol="BTC/USDT:USDT",
            stance="bullish",
            confidence=Decimal("0.85"),
            suggested_action="hold",
            reason="多专家看涨",
            ts_ms=120_001,
        )
    )

    # 未实现盈亏 = (72000 - 70000*1.0003) * 0.05 > 0
    assert rt.pnl_tracker.unrealized_pnl > ZERO
    assert rt.pnl_tracker.total_fees > ZERO
    assert rt.pnl_tracker.total_funding > ZERO
    assert rt.pnl_tracker.return_pct > ZERO

    async with sf_shadow() as session:
        assert len((await session.scalars(select(BotOrder))).all()) == 1
        assert len((await session.scalars(select(BotFill))).all()) == 1
        assert len((await session.scalars(select(PositionsSnapshot))).all()) >= 2

    # 测试紧急平仓指令（通过 Redis Streams 投递并由 BotRunner 消费执行）
    await publish_bot_command(
        redis,  # type: ignore[arg-type]
        BotControlCommand(bot_id=str(bot_shadow.id), action="emergency_close", reason="一键全平"),
    )
    handled = await mgr_shadow.consume_commands_once()
    assert handled == 1
    assert rt.pnl_tracker.positions["BTC/USDT:USDT"].signed_qty == ZERO

    await engine_shadow.dispose()

    # 2. 交易所模拟盘 (env=demo) 使用完全相同的策略代码运行（零修改）
    (engine_demo, sf_demo), bot_demo = await _seed_bot_db(
        tmp_path, db_name="demo.db", env=AccountEnvironment.DEMO
    )
    mock_adapter = AsyncMock()
    mock_adapter.fetch_open_orders.return_value = []
    mock_adapter.fetch_positions.return_value = []
    mock_adapter.fetch_my_trades.return_value = []
    mock_adapter.create_order.return_value = OrderInfo(
        order_id="okx-demo-100",
        client_order_id="cli-demo-1",
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        order_type="market",
        status="filled",
        amount=Decimal("0.05"),
        filled=Decimal("0.05"),
        remaining=ZERO,
        price=None,
        average_price=Decimal("70010"),
        stop_price=None,
        created_at=utc_now(),
        updated_at=utc_now(),
        fee=Decimal("1.75"),
        fee_currency="USDT",
    )

    mgr_demo = BotWorkerManager(
        worker_id="w-demo",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf_demo,
        registry=reg,
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    rt_demo = await mgr_demo.start_bot(bot_demo, policy=policy)
    assert rt_demo is not None
    demo_out = await rt_demo.dispatch_event(
        BarEvent(
            exchange="okx",
            symbol="BTC/USDT:USDT",
            timeframe="1m",
            open_time_ms=60_000,
            open=Decimal("70000"),
            high=Decimal("70100"),
            low=Decimal("69950"),
            close=Decimal("70000"),
            volume=Decimal("10"),
        )
    )
    assert len(demo_out) == 1 and demo_out[0].is_simulated is True
    assert rt_demo.pnl_tracker.positions["BTC/USDT:USDT"].signed_qty == Decimal("0.05")
    await mgr_demo.shutdown()
    await engine_demo.dispose()


async def test_multi_worker_crash_failover_ghost_position_and_commands(tmp_path: Path) -> None:
    (engine, sf), bot = await _seed_bot_db(
        tmp_path, db_name="failover.db", env=AccountEnvironment.DEMO
    )
    reg = StrategyRegistry()
    reg.register(_LifecycleProbeStrategy)
    redis = _FakeRedis()
    norm = EventNormalizer(
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=AccountStateSnapshotStore(redis),  # type: ignore[arg-type]
    )
    policy = RiskPolicy.from_mode(TradingMode.STEADY)

    # 交易所存在一笔崩溃前本机器人已委托、但成交尚未落库的恢复仓位（必须有本机器人下单记录才会恢复，不接管用户手工单）
    async with sf() as session, session.begin():
        session.add(
            BotOrder(
                tenant_id=bot.tenant_id,
                user_id=bot.user_id,
                bot_id=bot.id,
                exchange="okx",
                env="demo",
                exchange_order_id="pre-crash-ord-1",
                client_order_id=f"ALX{str(bot.id).replace('-', '')[:8]}precrash1",
                symbol="BTC/USDT:USDT",
                side="buy",
                order_type="market",
                price=Decimal("70000"),
                amount=Decimal("0.3"),
                filled=Decimal("0"),
                status="open",
            )
        )
    mock_adapter = AsyncMock()
    mock_adapter.fetch_open_orders.return_value = []
    mock_adapter.fetch_my_trades.return_value = []
    mock_adapter.fetch_positions.return_value = [
        PositionItem(
            symbol="BTC/USDT:USDT",
            side="long",
            contracts=Decimal("0.3"),
            notional=Decimal("21000"),
            entry_price=Decimal("70000"),
            mark_price=Decimal("70500"),
            liquidation_price=Decimal("58000"),
            leverage=Decimal("5"),
            margin_mode=MarginMode.CROSS,
            unrealized_pnl=Decimal("150"),
            timestamp=datetime.now(UTC),
        )
    ]

    w1 = BotWorkerManager(
        worker_id="worker-1",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=reg,
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    w2 = BotWorkerManager(
        worker_id="worker-2",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=reg,
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    await w1.beat_heartbeat()
    await w2.beat_heartbeat()
    await w1.refresh_cluster_workers()
    await w2.refresh_cluster_workers()

    # 模拟 worker-1 心跳过期崩溃，worker-2 自动刷新集群并接管该机器人
    redis.kv.pop("bot:worker:heartbeat:worker-1", None)
    del_script = (
        "if redis.call('get', KEYS[1]) == ARGV[1] "
        "then return redis.call('del', KEYS[1]) else return 0 end"
    )
    await redis.eval(
        del_script,
        1,
        f"lock:bot_runner:{bot.id}",
        "worker-1",
    )
    alive = await w2.refresh_cluster_workers()
    assert alive == ["worker-2"]
    assert w2.owns_bot(str(bot.id)) is True

    rt2 = await w2.start_bot(bot, policy=policy, reason="worker-2 崩溃接管恢复")
    assert rt2 is not None
    # 启动对账自动修复幽灵仓位并写 bot_events / bot_logs
    assert rt2.pnl_tracker.positions["BTC/USDT:USDT"].signed_qty == Decimal("0.3")
    assert rt2.ctx.get_position("BTC/USDT:USDT") == Decimal("0.3")

    # 测试热改参数 & 暂停指令
    await w2.handle_control_command(
        BotControlCommand(
            bot_id=str(bot.id),
            action="update_params",
            params={"qty": "0.12"},
            reason="调大下单规模",
        )
    )
    assert rt2.strategy.params.qty == Decimal("0.12")
    await w2.handle_control_command(
        BotControlCommand(bot_id=str(bot.id), action="pause", reason="用户暂停")
    )
    assert rt2.bot.status == BotStatus.PAUSED.value
    await w2.handle_control_command(
        BotControlCommand(bot_id=str(bot.id), action="start", reason="用户恢复")
    )
    assert rt2.bot.status == BotStatus.PAPER.value
    await w2.handle_control_command(
        BotControlCommand(bot_id=str(bot.id), action="stop", reason="用户停止")
    )
    assert rt2.bot.status == BotStatus.STOPPED.value

    async with sf() as session:
        evs = (await session.scalars(select(BotEvent).where(BotEvent.bot_id == bot.id))).all()
        assert any(e.event_type == "ghost_position_detected" for e in evs)
        logs = (await session.scalars(select(BotLog).where(BotLog.bot_id == bot.id))).all()
        assert any("ghost_positions" in log.message for log in logs)

    await w2.shutdown()
    await engine.dispose()


async def test_builtin_strategies_shadow_limits_and_risk_veto(tmp_path: Path) -> None:
    # 1. 验证三大内置策略 (EMA 趋势 / RSI 均值回归 / 区间网格) 事件驱动与状态保存/恢复
    (engine, sf), bot = await _seed_bot_db(
        tmp_path,
        db_name="builtins.db",
        env=AccountEnvironment.SHADOW,
        strategy_code="ema_trend",
        strategy_params={"fast_period": 2, "slow_period": 5, "position_pct": "2"},
    )
    reg = get_strategy_registry()
    redis = _FakeRedis()
    norm = EventNormalizer(
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=AccountStateSnapshotStore(redis),  # type: ignore[arg-type]
    )
    policy = RiskPolicy.from_mode(TradingMode.STEADY)
    mgr = BotWorkerManager(
        worker_id="w-builtin",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=reg,
        normalizer=norm,
    )
    rt = await mgr.start_bot(bot, policy=policy, reason="内置 EMA 策略启动")
    assert rt is not None

    # 连续推送下降后反转上涨 K 线触发 EMA 金叉开多再死叉平仓
    prices = [
        Decimal("70000"),
        Decimal("69000"),
        Decimal("68000"),
        Decimal("71000"),
        Decimal("73000"),
        Decimal("66000"),
        Decimal("65000"),
    ]
    for i, px in enumerate(prices):
        await rt.dispatch_event(
            BarEvent(
                exchange="okx",
                symbol="BTC/USDT:USDT",
                timeframe="1m",
                open_time_ms=60_000 * (i + 1),
                open=px,
                high=px + Decimal("200"),
                low=px - Decimal("200"),
                close=px,
                volume=Decimal("5"),
            )
        )

    assert isinstance(rt.strategy, EmaTrendStrategy)
    saved = rt.strategy.save_state()
    restored = EmaTrendStrategy({"fast_period": 2, "slow_period": 5})
    restored.load_state(saved)
    assert restored.save_state()["bar_count"] == len(prices)

    # 2. 验证本地影子盘限价挂单撮合与 cancel_all
    assert rt.shadow_broker is not None
    limit_outcome = await rt.ctx.submit_order(
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("0.01"),
        price=Decimal("64000"),
        reference_price=Decimal("65000"),
        stop_loss_price=Decimal("62000"),
    )
    assert limit_outcome.approved is True
    assert len(rt.shadow_broker.get_resting_refs()) == 1
    matched_events = rt.shadow_broker.on_market_price(
        symbol="BTC/USDT:USDT",
        high=Decimal("65000"),
        low=Decimal("63500"),
        bid=Decimal("63900"),
        ask=Decimal("64000"),
        ts_ms=500_000,
    )
    assert len(matched_events) == 1
    assert len(rt.shadow_broker.get_resting_refs()) == 0

    # 超大单无止损应被 Lynx Shield 一票否决
    veto_outcome = await rt.ctx.submit_order(
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.5"),
        reference_price=Decimal("65000"),
    )
    assert veto_outcome.approved is False

    await rt.ctx.cancel_all("BTC/USDT:USDT")

    # 3. 覆盖 RsiReversionStrategy 与 GridNeutralStrategy 逻辑与参数热更
    rsi_strat = RsiReversionStrategy(
        {"oversold": Decimal("35"), "overbought": Decimal("65"), "position_pct": "2"}
    )
    rsi_strat.bind_context(rt.ctx)
    rt.pnl_tracker.positions.clear()
    rt.ctx.sync_account_state(positions={"BTC/USDT:USDT": ZERO})
    # 连续推送下跌 K 线使增量指标引擎计算出超卖 RSI，再触发策略买入与超买平仓
    rsi_bar: BarEvent | None = None
    for idx in range(16):
        px_down = Decimal("64000") - Decimal(idx * 250)
        rsi_bar = BarEvent(
            exchange="okx",
            symbol="BTC/USDT:USDT",
            timeframe="1m",
            open_time_ms=600_000 + idx * 60_000,
            open=px_down,
            high=px_down + Decimal("100"),
            low=px_down - Decimal("100"),
            close=px_down,
            volume=Decimal("3"),
        )
        rt.ctx.ingest_bar(rsi_bar)
    assert rsi_bar is not None
    await rsi_strat.on_bar(rsi_bar)
    grid_strat = GridNeutralStrategy(
        {
            "lower_price": Decimal("60000"),
            "upper_price": Decimal("68000"),
            "grid_count": 4,
            "order_qty": Decimal("0.002"),
        }
    )
    grid_strat.bind_context(rt.ctx)
    await grid_strat.on_bar(
        BarEvent(
            exchange="okx",
            symbol="BTC/USDT:USDT",
            timeframe="1m",
            open_time_ms=660_000,
            open=Decimal("64000"),
            high=Decimal("64100"),
            low=Decimal("63900"),
            close=Decimal("64000"),
            volume=Decimal("2"),
        )
    )
    await grid_strat.on_fill(
        FillEvent(
            trade_id="grid-fill-1",
            order_id="ord-1",
            client_order_id="cli-1",
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            price=Decimal("62000"),
            amount=Decimal("0.002"),
            fee=Decimal("0.02"),
            fee_currency="USDT",
            realized_pnl=ZERO,
            ts_ms=660_001,
        )
    )
    assert grid_strat.save_state()["fill_count"] == 1

    await mgr.shutdown()
    await engine.dispose()
