"""回归测试：验证 contract_size 单位一致、多机器人共享账户对账不误判、K 线去重与 Tick 止损保护。"""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from alphalynx_engine.core.events import BarEvent, FillEvent, TickEvent, TimerEvent
from alphalynx_engine.core.execution_gateway import BotExecutionGateway
from alphalynx_engine.core.pnl_tracker import BotPnlTracker
from alphalynx_engine.core.registry import StrategyRegistry
from alphalynx_engine.core.runner import BotWorkerManager
from alphalynx_engine.core.strategy import BaseStrategy, CoreStrategyContext, StrategyMetadata
from alphalynx_engine.exchanges.types import MarketInfo, OrderInfo
from alphalynx_engine.pnl.realtime_pnl import RealtimePnlService
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.realtime.normalizer import AccountStateSnapshotStore, EventNormalizer
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_engine.ssot import build_bot_client_order_id
from alphalynx_shared.enums import (
    AccountEnvironment,
    BotStatus,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    TradingMode,
)
from alphalynx_shared.types import ZERO, utc_now
from pydantic import BaseModel


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.entries: list[tuple[bytes, dict[bytes, bytes]]] = []

    async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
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

    async def xadd(self, _name: str, fields: dict[str, str], **_kwargs) -> bytes:
        eid = f"{len(self.entries) + 1}-0".encode()
        self.entries.append((eid, {k.encode(): v.encode() for k, v in fields.items()}))
        return eid


class _DummyParams(BaseModel):
    pass


class _DummyBotStrategy(BaseStrategy[_DummyParams]):
    metadata = StrategyMetadata(
        key="unit_dummy_bot",
        name="Unit Dummy",
        category="trend",
        supported_markets=(MarketType.LINEAR_PERP,),
        risk_level="low",
        min_capital_usdt=Decimal("10"),
        suitable_regimes=("all",),
    )
    params_model = _DummyParams


@pytest.mark.asyncio
async def test_execution_gateway_normalizes_subone_contract_size() -> None:
    """OKX BNB-USDT-SWAP (ctVal=0.01) 发送 2 张时，Fill 与 PnL 必须还原为 0.02 BNB 而非 2.0 BNB。"""
    shield = LynxShield(signing_secret="test-secret-key-at-least-32-bytes-long")
    policy = RiskPolicy.from_mode(TradingMode.STEADY)
    adapter = AsyncMock()
    adapter._client = object()
    adapter.load_markets.return_value = {
        "BNB/USDT:USDT": MarketInfo(
            symbol="BNB/USDT:USDT",
            exchange_symbol="BNB-USDT-SWAP",
            base="BNB",
            quote="USDT",
            settle="USDT",
            market_type=MarketType.LINEAR_PERP,
            price_precision=Decimal("0.1"),
            amount_precision=Decimal("1"),
            tick_size=Decimal("0.1"),
            step_size=Decimal("1"),
            min_amount=Decimal("1"),
            max_amount=None,
            min_notional=Decimal("0"),
            contract_size=Decimal("0.01"),
        )
    }
    now = utc_now()
    adapter.create_order.return_value = OrderInfo(
        order_id="ord-bnb-1",
        client_order_id="ALX123",
        symbol="BNB/USDT:USDT",
        side=OrderSide.SELL,
        order_type="market",
        status="closed",
        amount=Decimal("2"),
        filled=Decimal("2"),
        remaining=ZERO,
        price=None,
        average_price=Decimal("430"),
        stop_price=None,
        created_at=now,
        updated_at=now,
        fee=Decimal("0.0043"),
        fee_currency="USDT",
        raw={"tradeId": "tr-1"},
    )
    gw = BotExecutionGateway(
        shield=shield,
        policy=policy,
        environment=AccountEnvironment.DEMO,
        adapter=adapter,
    )
    intent = OrderIntent(
        intent_id="intent-1",
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        bot_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="BNB/USDT:USDT",
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.02"),
        price=None,
        reference_price=Decimal("430"),
        stop_loss_price=Decimal("450"),
        strategy_code="ai_autopilot_trader",
    )
    outcome = await gw.execute_intent(
        intent,
        account=AccountRiskSnapshot(
            current_equity_usdt=Decimal("50"),
            peak_equity_usdt=Decimal("50"),
            daily_start_equity_usdt=Decimal("50"),
            daily_pnl_usdt=ZERO,
        ),
    )
    assert outcome.approved is True
    assert outcome.fill_event is not None
    # 发送 2 张 -> 回传必须按 0.01 还原成 0.02 BNB
    assert adapter.create_order.call_args.args[0].amount == Decimal("2")
    assert outcome.fill_event.amount == Decimal("0.02")

    tracker = BotPnlTracker(
        bot_id=intent.bot_id,
        tenant_id=intent.tenant_id,
        user_id=intent.user_id,
        exchange="okx",
        env="demo",
        allocated_capital=Decimal("50"),
    )
    tracker.apply_fill(outcome.fill_event)
    tracker.on_mark_price("BNB/USDT:USDT", Decimal("432"))
    # (430 - 432) * 0.02 = -0.04 USDT（绝不是 -4.00 USDT！）
    assert tracker.unrealized_pnl == Decimal("-0.04")


def test_realtime_pnl_preserves_subone_contract_size() -> None:
    redis = _FakeRedis()
    norm = EventNormalizer(
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=AccountStateSnapshotStore(redis),  # type: ignore[arg-type]
    )
    pnl = RealtimePnlService(normalizer=norm)
    pnl.update_positions(
        account_id="acc-1",
        tenant_id="t-1",
        user_id="u-1",
        exchange="okx",
        env="demo",
        positions=[
            {
                "symbol": "BTC/USDT:USDT",
                "side": "short",
                "contracts": "0.08",
                "entry_price": "44700",
                "mark_price": "44500",
                "contract_size": "0.01",
            }
        ],
    )
    summary = pnl.compute_account_summary("acc-1")
    assert summary is not None
    # (44700 - 44500) * 0.08 * 0.01 = 0.16 USDT（不再被 max(1, 0.01) 放大 100 倍成 16 USDT）
    assert summary.unrealized_pnl_usdt == Decimal("0.16")


def test_ingest_bar_deduplicates_unclosed_same_timestamp() -> None:
    ctx = CoreStrategyContext(
        tenant_id="t",
        user_id="u",
        bot_id="b",
        credential_id="c",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbols=["BTC/USDT:USDT"],
        strategy_key="trend_following",
        allocated_capital=Decimal("100"),
    )
    b1 = BarEvent("okx", "BTC/USDT:USDT", "1h", 1000, Decimal("100"), Decimal("105"), Decimal("99"), Decimal("102"), Decimal("10"), is_closed=True)
    b2 = BarEvent("okx", "BTC/USDT:USDT", "1h", 2000, Decimal("102"), Decimal("106"), Decimal("101"), Decimal("104"), Decimal("12"), is_closed=False)
    b2_update = BarEvent("okx", "BTC/USDT:USDT", "1h", 2000, Decimal("102"), Decimal("107"), Decimal("101"), Decimal("105"), Decimal("15"), is_closed=False)
    ctx.ingest_bar(b1)
    ctx.ingest_bar(b2)
    ctx.ingest_bar(b2_update)
    klines = ctx.get_klines("BTC/USDT:USDT")
    assert len(klines) == 2
    assert klines[-1].close == Decimal("105")


def test_spot_buy_fee_in_base_currency_deducted_from_position() -> None:
    tracker = BotPnlTracker(
        bot_id="b1",
        tenant_id="t1",
        user_id="u1",
        exchange="okx",
        env="demo",
        allocated_capital=Decimal("100"),
    )
    tracker.apply_fill(
        FillEvent(
            trade_id="t-spot-1",
            order_id="o-spot-1",
            client_order_id="ALX1",
            symbol="SOL/USDT",
            side=OrderSide.BUY,
            price=Decimal("50"),
            amount=Decimal("1.000"),
            fee=Decimal("0.001"),
            fee_currency="SOL",
            realized_pnl=ZERO,
            ts_ms=1000,
        )
    )
    assert tracker.positions["SOL/USDT"].signed_qty == Decimal("0.999")


@pytest.mark.asyncio
async def test_sibling_bots_sharing_account_do_not_trigger_reconcile_mismatch(tmp_path: SimpleNamespace) -> None:
    from pathlib import Path
    from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
    from alphalynx_shared.db.models import Bot, ExchangeCredential, Tenant, TradingModeProfile, User

    db_url = f"sqlite+aiosqlite:///{Path(str(tmp_path)) / 'sib.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    t_id, u_id, cred_id, prof_id, acct_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    b1_id, b2_id = uuid.uuid4(), uuid.uuid4()

    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, name="Sib", slug="sib-t"))
        s.add(User(id=u_id, tenant_id=t_id, email="sib@example.com", display_name="Sib", password_hash="x"))  # noqa: S106
        s.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=t_id,
                user_id=u_id,
                exchange="okx",
                environment="demo",
                label="OKX Demo",
                masked_api_key="okx****1111",
                key_fingerprint="fp-sib",
                encrypted_envelope={},
            )
        )
        s.add(
            TradingModeProfile(
                id=prof_id,
                tenant_id=t_id,
                user_id=u_id,
                name="Steady",
                mode="steady",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=["unit_dummy_bot"],
                is_circuit_breaker_enabled=True,
                is_default=True,
            )
        )
        bot1 = Bot(
            id=b1_id,
            tenant_id=t_id,
            user_id=u_id,
            credential_id=cred_id,
            profile_id=prof_id,
            exchange_account_id=acct_id,
            name="Sibling A",
            exchange="okx",
            environment="demo",
            market_type="linear_perp",
            symbol="ETH/USDT:USDT",
            symbols_json=["ETH/USDT:USDT"],
            strategy_code="unit_dummy_bot",
            trading_mode="steady",
            status=BotStatus.PAPER.value,
            allocated_equity_usdt=Decimal("500"),
            current_equity_usdt=Decimal("500"),
            peak_equity_usdt=Decimal("500"),
        )
        bot2 = Bot(
            id=b2_id,
            tenant_id=t_id,
            user_id=u_id,
            credential_id=cred_id,
            profile_id=prof_id,
            exchange_account_id=acct_id,
            name="Sibling B",
            exchange="okx",
            environment="demo",
            market_type="linear_perp",
            symbol="ETH/USDT:USDT",
            symbols_json=["ETH/USDT:USDT"],
            strategy_code="unit_dummy_bot",
            trading_mode="steady",
            status=BotStatus.PAPER.value,
            allocated_equity_usdt=Decimal("500"),
            current_equity_usdt=Decimal("500"),
            peak_equity_usdt=Decimal("500"),
        )
        s.add_all([bot1, bot2])

    reg = StrategyRegistry()
    reg.register(_DummyBotStrategy)
    redis = _FakeRedis()
    norm = EventNormalizer(
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=AccountStateSnapshotStore(redis),  # type: ignore[arg-type]
    )
    mock_adapter = AsyncMock()
    mock_adapter.fetch_open_orders.return_value = []
    mock_adapter.fetch_my_trades.return_value = []
    mock_adapter.fetch_account_bills.return_value = []
    # 兄弟 A (+0.5) 与 兄弟 B (-0.5) 抵消，交易所净持仓返回空列表（0）
    mock_adapter.fetch_positions.return_value = []
    mock_adapter.load_markets.return_value = {}

    mgr = BotWorkerManager(
        worker_id="w-sib",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=reg,
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    pol = RiskPolicy.from_mode(TradingMode.STEADY)
    rt1 = await mgr.start_bot(bot1, policy=pol)
    rt2 = await mgr.start_bot(bot2, policy=pol)
    assert rt1 is not None and rt2 is not None

    rt1.pnl_tracker.apply_fill(
        FillEvent("ft1", "fo1", build_bot_client_order_id(str(b1_id)), "ETH/USDT:USDT", OrderSide.BUY, Decimal("1400"), Decimal("0.5"), ZERO, "USDT", ZERO, 1000)
    )
    rt1._sync_ctx_positions()
    rt2.pnl_tracker.apply_fill(
        FillEvent("ft2", "fo2", build_bot_client_order_id(str(b2_id)), "ETH/USDT:USDT", OrderSide.SELL, Decimal("1400"), Decimal("0.5"), ZERO, "USDT", ZERO, 1001)
    )
    rt2._sync_ctx_positions()

    reports = await mgr.reconcile_all_active_bots()
    assert len(reports) == 2
    assert all(not r.paused_for_conflict and not r.conflicts_detected for r in reports)
    # 同时验证 TimerEvent 与 TickEvent 分发不会抛出 TypeError
    await rt1.dispatch_event(TimerEvent(timer_id="t1", interval_seconds=30, fired_at_ms=2000))
    await rt1.dispatch_event(TickEvent(exchange="okx", symbol="ETH/USDT:USDT", last=Decimal("1405"), ts_ms=2100))
    await engine.dispose()
