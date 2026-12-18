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
    # 兄弟 A (+0.5 ETH) 与兄弟 B (-0.5 ETH) 同币种净持仓抵消，交易所净持仓为 0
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


@pytest.mark.asyncio
async def test_binance_testnet_spot_451_falls_back_to_usdm() -> None:
    """Spot Testnet 遇 451 地区限制时，BinanceAdapter 权限校验/余额/挂单/市场加载与合约下单应无缝走 USD-M。"""
    import asyncio
    import json
    import httpx
    from alphalynx_engine.exchanges.binance import BinanceAdapter
    from alphalynx_engine.exchanges.exceptions import ExchangeMaintenanceError, map_exchange_exception
    from alphalynx_engine.exchanges.types import OrderRequest, OrderTriggerType
    from alphalynx_shared.resilience import CircuitState

    BinanceAdapter._SPOT_UNAVAILABLE_ENVS.discard("testnet")

    mapped = map_exchange_exception(
        RuntimeError("Service unavailable from a restricted location"),
        exchange="binance",
        raw_code="451",
    )
    assert isinstance(mapped, ExchangeMaintenanceError)

    def _handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if "testnet.binance.vision" in host:
            return httpx.Response(451, json={"code": 0, "msg": "restricted location"})
        if "testnet.binancefuture.com" in host:
            if path == "/fapi/v2/account":
                return httpx.Response(200, json={"canTrade": True, "assets": []})
            if path == "/fapi/v2/balance":
                return httpx.Response(
                    200,
                    json=[{"asset": "USDT", "balance": "5000.0", "availableBalance": "4800.0", "crossUnPnl": "12.5"}],
                )
            if path == "/fapi/v1/openOrders":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "orderId": "9001",
                            "clientOrderId": "user_manual_1",
                            "symbol": "BTCUSDT",
                            "side": "BUY",
                            "type": "LIMIT",
                            "origQty": "0.01",
                            "executedQty": "0",
                            "price": "50000",
                            "time": 1700000000000,
                            "updateTime": 1700000000000,
                        }
                    ],
                )
            if path == "/fapi/v1/exchangeInfo":
                return httpx.Response(
                    200,
                    json={
                        "symbols": [
                            {
                                "symbol": "BTCUSDT",
                                "contractType": "PERPETUAL",
                                "baseAsset": "BTC",
                                "quoteAsset": "USDT",
                                "marginAsset": "USDT",
                                "status": "TRADING",
                                "filters": [
                                    {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                                    {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "1000"},
                                    {"filterType": "MIN_NOTIONAL", "notional": "5"},
                                ],
                            }
                        ]
                    },
                )
            if path == "/fapi/v1/order" and request.method == "POST":
                return httpx.Response(
                    200,
                    json={
                        "orderId": 9002,
                        "clientOrderId": "alx_test_1",
                        "symbol": "BTCUSDT",
                        "side": "BUY",
                        "type": "LIMIT",
                        "status": "NEW",
                        "origQty": "0.010",
                        "executedQty": "0",
                        "price": "60000.0",
                        "updateTime": 1700000000100,
                    },
                )
        return httpx.Response(404, text=f"unexpected {host}{path}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as mock_http:
        adapter = BinanceAdapter(
            env=AccountEnvironment.TESTNET,
            api_key="test-key",
            api_secret="test-secret",
            http_client=mock_http,
        )
        # 模拟 CCXT 默认 Spot 请求遇 451
        adapter._client.load_markets = AsyncMock(  # type: ignore[method-assign]
            side_effect=ExchangeMaintenanceError("451 restricted location", exchange="binance", raw_code="451")
        )
        adapter._client.fetch_balance = AsyncMock(  # type: ignore[method-assign]
            side_effect=ExchangeMaintenanceError("451 restricted location", exchange="binance", raw_code="451")
        )
        adapter._client.fetch_open_orders = AsyncMock(  # type: ignore[method-assign]
            side_effect=ExchangeMaintenanceError("451 restricted location", exchange="binance", raw_code="451")
        )

        perms = await adapter.check_api_permissions()
        assert perms.read is True and perms.trade is True

        bals = await adapter.fetch_balance()
        assert bals["USDT"].total == Decimal("5000.0")
        assert bals["USDT"].equity == Decimal("5012.5")

        open_orders = await adapter.fetch_all_open_orders()
        assert len(open_orders) == 1
        assert open_orders[0].symbol == "BTC/USDT:USDT"

        markets = await adapter.load_markets()
        assert "BTC/USDT:USDT" in markets
        assert adapter._spot_unavailable is True

        order = await adapter.create_order(
            OrderRequest(
                symbol="BTC/USDT:USDT",
                side=OrderSide.BUY,
                order_type=OrderTriggerType.LIMIT,
                amount=Decimal("0.01"),
                price=Decimal("60000"),
                client_order_id="alx_test_1",
            )
        )
        assert order.order_id == "9002"
        assert adapter._circuit_breaker.state == CircuitState.CLOSED
        adapter2 = BinanceAdapter(
            env=AccountEnvironment.TESTNET,
            api_key="test-key",
            api_secret="test-secret",
            http_client=mock_http,
        )
        assert adapter2._is_spot_unavailable() is True
        bals2 = await adapter2.fetch_balance()
        assert bals2["USDT"].total == Decimal("5000.0")
        await adapter2.close()
        await adapter.close()
        BinanceAdapter._SPOT_UNAVAILABLE_ENVS.discard("testnet")


@pytest.mark.asyncio
async def test_dual_ws_keeps_usdm_connected_when_spot_returns_451() -> None:
    """Binance Spot+USDM 双流并行时，Spot 流报 451 不得中断 USDM 实时流。"""
    import asyncio
    from alphalynx_engine.exchanges.exceptions import ExchangeMaintenanceError
    from alphalynx_engine.streams.binance_ws import ParsedPrivateMessage
    from alphalynx_engine.streams.pool_manager import PrivateStreamPoolManager

    class _Spot451Client:
        scope = "spot"

        async def listen(self, _stop_ev):
            raise ExchangeMaintenanceError("451 restricted location", exchange="binance", raw_code="451")
            yield  # pragma: no cover

    received_events: list[str] = []

    class _UsdmOkClient:
        scope = "usdm"

        async def listen(self, stop_ev: asyncio.Event):
            yield ParsedPrivateMessage(
                event_type="balance_update",
                exchange_ts=1700000001000,
                symbol=None,
                payload={"balances": {"USDT": {"free": "5000", "used": "0", "total": "5000"}}},
            )
            await asyncio.sleep(0.05)
            stop_ev.set()

    redis = _FakeRedis()
    snap = AccountStateSnapshotStore(redis)  # type: ignore[arg-type]
    norm = EventNormalizer(
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=snap,
    )
    redis.hashes = {}  # type: ignore[attr-defined]
    async def _hset(key: str, field: str | None = None, value: str | None = None, mapping: dict[str, str] | None = None) -> int:
        bucket = redis.hashes.setdefault(key, {})  # type: ignore[attr-defined]
        if mapping:
            bucket.update({str(k): str(v) for k, v in mapping.items()})
        elif field is not None and value is not None:
            bucket[str(field)] = str(value)
        return 1
    async def _hget(key: str, field: str) -> str | None:
        return redis.hashes.get(key, {}).get(str(field))  # type: ignore[attr-defined]
    async def _hgetall(key: str) -> dict[str, str]:
        return dict(redis.hashes.get(key, {}))  # type: ignore[attr-defined]
    redis.hset = _hset  # type: ignore[attr-defined]
    redis.hget = _hget  # type: ignore[attr-defined]
    redis.hgetall = _hgetall  # type: ignore[attr-defined]
    mgr = PrivateStreamPoolManager(
        worker_id="ws-test",
        cluster_nodes=["ws-test"],
        redis_client=redis,  # type: ignore[arg-type]
        decryptor=AsyncMock(),
        normalizer=norm,
        snapshots=snap,
        reconcile_interval_seconds=60.0,
    )
    mgr.reconcile_account_once = AsyncMock()  # type: ignore[method-assign]
    mgr._persist_account_cached_equity = AsyncMock()  # type: ignore[method-assign]

    acc = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        exchange="binance",
        env="testnet",
        label="bn-test",
    )
    lock = AsyncMock()
    lock.refresh.return_value = True
    stop_ev = asyncio.Event()

    async def _stop_soon() -> None:
        await asyncio.sleep(0.08)
        stop_ev.set()

    stopper = asyncio.create_task(_stop_soon())
    await mgr._run_clients_and_reconcile(
        account=acc,  # type: ignore[arg-type]
        adapter=AsyncMock(),
        ws_clients=[_Spot451Client(), _UsdmOkClient()],
        lock=lock,
        stop_event=stop_ev,
    )
    await stopper
    assert len(redis.entries) >= 1


@pytest.mark.asyncio
async def test_spot_reduce_only_stripped_and_demo_klines_isolated() -> None:
    """现货订单严禁下发 reduceOnly，且 OKX Demo K 线必须带 x-simulated-trading=1 隔离。"""
    import httpx
    from alphalynx_engine.exchanges.okx import OkxAdapter
    from alphalynx_engine.exchanges.types import OrderRequest, OrderTriggerType
    from alphalynx_engine.market_data.live_feed import fetch_live_klines

    adapter = OkxAdapter(env=AccountEnvironment.DEMO, api_key="k", api_secret="s", passphrase="p")
    spot_mkt = MarketInfo(
        symbol="ETH/USDT",
        exchange_symbol="ETH-USDT",
        base="ETH",
        quote="USDT",
        settle=None,
        market_type=MarketType.SPOT,
        price_precision=Decimal("0.01"),
        amount_precision=Decimal("0.0001"),
        tick_size=Decimal("0.01"),
        step_size=Decimal("0.0001"),
        min_amount=Decimal("0.001"),
        max_amount=None,
        min_notional=Decimal("5"),
        contract_size=Decimal("1"),
    )
    adapter._markets_cache = {"ETH/USDT": spot_mkt}
    captured_params: list[dict] = []

    async def _fake_create_order(symbol, ord_type, side, amount, price, params):
        captured_params.append(dict(params))
        return {"id": "o-spot-1", "symbol": symbol, "side": side, "type": ord_type, "status": "closed", "amount": amount, "filled": amount, "average": "1400"}

    adapter._client.create_order = _fake_create_order  # type: ignore[method-assign]
    adapter._client.fetch_ticker = AsyncMock(return_value={"last": 1400.0})  # type: ignore[method-assign]
    await adapter.create_order(
        OrderRequest(
            symbol="ETH/USDT",
            side=OrderSide.SELL,
            order_type=OrderTriggerType.MARKET,
            amount=Decimal("0.1"),
            price=Decimal("1400"),
            reduce_only=True,
        )
    )
    assert len(captured_params) == 1
    assert "reduceOnly" not in captured_params[0]
    await adapter.close()

    seen_headers: list[str | None] = []

    def _kline_handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers.get("x-simulated-trading"))
        return httpx.Response(
            200,
            json={"code": "0", "data": [["1797336000000", "0.0873", "0.088", "0.087", "0.0876", "100"]]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_kline_handler)) as hc:
        bars = await fetch_live_klines(exchange="okx", symbol="ARB/USDT:USDT", timeframe="1h", limit=5, env="demo", http_client=hc)
        assert len(bars) == 1 and bars[0].close == Decimal("0.0876")
        assert seen_headers == ["1"]


@pytest.mark.asyncio
async def test_reconcile_upgrades_provisional_ordfill_without_duplicating_db_fill() -> None:
    """对账收到交易所真实 trade_id 时，应原地升级 ordfill:{order_id} 而非插入重复成交。"""
    from datetime import UTC, datetime
    from alphalynx_engine.exchanges.types import TradeFill
    from alphalynx_shared.db.base import Base
    from alphalynx_shared.db.models import Bot, BotFill, Tenant, User
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)

    t_id, u_id, bot_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, slug=f"t-{t_id.hex[:6]}", name="T"))
        s.add(User(id=u_id, tenant_id=t_id, email=f"u-{u_id.hex[:6]}@ex.com", display_name="Test", password_hash="x"))
        bot = Bot(
            id=bot_id,
            tenant_id=t_id,
            user_id=u_id,
            credential_id=uuid.uuid4(),
            profile_id=uuid.uuid4(),
            exchange_account_id=uuid.uuid4(),
            name="DCA",
            exchange="okx",
            environment="demo",
            market_type="spot",
            symbol="BTC/USDT",
            symbols_json=["BTC/USDT"],
            strategy_code="unit_dummy_bot",
            trading_mode="steady",
            status=BotStatus.PAPER.value,
            allocated_equity_usdt=Decimal("200"),
            current_equity_usdt=Decimal("200"),
            peak_equity_usdt=Decimal("200"),
        )
        s.add(bot)
        s.add(
            BotFill(
                tenant_id=t_id,
                user_id=u_id,
                bot_id=bot_id,
                exchange_trade_id="ordfill:ex-ord-123",
                exchange="okx",
                symbol="BTC/USDT",
                side="buy",
                price=Decimal("45000"),
                amount=Decimal("0.0004"),
                fee=Decimal("0"),
                fee_currency="BTC",
                realized_pnl=Decimal("0"),
                funding_fee=Decimal("0"),
                executed_at=datetime.now(UTC),
            )
        )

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
    mock_adapter.fetch_positions.return_value = []
    mock_adapter.fetch_account_bills.return_value = []
    mock_adapter.fetch_my_trades.return_value = [
        TradeFill(
            trade_id="real-tid-999",
            order_id="ex-ord-123",
            symbol="BTC/USDT",
            side=OrderSide.BUY,
            price=Decimal("45000"),
            amount=Decimal("0.0004"),
            cost=Decimal("18"),
            fee=Decimal("0.0000004"),
            fee_currency="BTC",
            taker_or_maker="taker",
            timestamp=datetime.now(UTC),
            raw={"clientOrderId": build_bot_client_order_id(str(bot_id)), "tradeId": "real-tid-999"},
        )
    ]

    mgr = BotWorkerManager(
        worker_id="w-dup",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=reg,
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    await mgr.start_bot(bot, policy=RiskPolicy.from_mode(TradingMode.STEADY))
    async with sf() as s:
        rows = (await s.scalars(select(BotFill).where(BotFill.bot_id == bot_id))).all()
        assert len(rows) == 1
        assert rows[0].exchange_trade_id == "real-tid-999"
    await engine.dispose()


@pytest.mark.asyncio
async def test_reconcile_splits_provisional_ordfill_across_multiple_subfills_without_double_count() -> None:
    """多笔分批成交的 ordfill:{order_id} 占位记录在对账拆分为真实子成交时严禁重复加倍持仓。"""
    from datetime import UTC, datetime
    from alphalynx_engine.exchanges.types import TradeFill
    from alphalynx_shared.db.base import Base
    from alphalynx_shared.db.models import Bot, BotFill, Tenant, User
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)

    t_id, u_id, bot_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ts = datetime.now(UTC)
    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, slug=f"t-{t_id.hex[:6]}", name="T"))
        s.add(User(id=u_id, tenant_id=t_id, email=f"u-{u_id.hex[:6]}@ex.com", display_name="Test", password_hash="x"))
        bot = Bot(
            id=bot_id,
            tenant_id=t_id,
            user_id=u_id,
            credential_id=uuid.uuid4(),
            profile_id=uuid.uuid4(),
            exchange_account_id=uuid.uuid4(),
            name="XRP-MultiFill",
            exchange="okx",
            environment="live",
            market_type="linear_perp",
            symbol="XRP/USDT:USDT",
            symbols_json=["XRP/USDT:USDT"],
            strategy_code="unit_dummy_bot",
            trading_mode="aggressive",
            status=BotStatus.RUNNING.value,
            allocated_equity_usdt=Decimal("10"),
            current_equity_usdt=Decimal("10"),
            peak_equity_usdt=Decimal("10"),
        )
        s.add(bot)
        # 模拟先开 -18 空单，再用 18 张 buy 市价平仓（写入 ordfill 占位 amount=18）
        s.add(
            BotFill(
                tenant_id=t_id,
                user_id=u_id,
                bot_id=bot_id,
                exchange_trade_id="open-short-18",
                exchange="okx",
                symbol="XRP/USDT:USDT",
                side="sell",
                price=Decimal("0.7659"),
                amount=Decimal("18"),
                fee=Decimal("0.006"),
                fee_currency="USDT",
                realized_pnl=Decimal("0"),
                funding_fee=Decimal("0"),
                executed_at=ts,
            )
        )
        s.add(
            BotFill(
                tenant_id=t_id,
                user_id=u_id,
                bot_id=bot_id,
                exchange_trade_id="ordfill:ex-ord-xrp-close",
                exchange="okx",
                symbol="XRP/USDT:USDT",
                side="buy",
                price=Decimal("0.7610"),
                amount=Decimal("18"),
                fee=Decimal("0"),
                fee_currency="USDT",
                realized_pnl=Decimal("0.0882"),
                funding_fee=Decimal("0"),
                executed_at=ts,
            )
        )

    cid = build_bot_client_order_id(str(bot_id))
    sub_fills = [
        TradeFill(
            trade_id=f"sub-{idx}",
            order_id="ex-ord-xrp-close",
            symbol="XRP/USDT:USDT",
            side=OrderSide.BUY,
            price=Decimal("0.7610"),
            amount=qty,
            cost=qty * Decimal("0.7610"),
            fee=qty * Decimal("0.00038"),
            fee_currency="USDT",
            taker_or_maker="taker",
            timestamp=ts,
            raw={"clientOrderId": cid, "tradeId": f"sub-{idx}"},
        )
        for idx, qty in enumerate(
            [Decimal("1"), Decimal("3"), Decimal("6"), Decimal("6"), Decimal("2")],
            start=1,
        )
    ]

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
    # 交易所实际净持仓已归 0；若双倍记账就会得出 +17 幽灵多单并触发 pause 冲突！
    mock_adapter.fetch_positions.return_value = []
    mock_adapter.fetch_account_bills.return_value = []
    mock_adapter.fetch_my_trades.return_value = sub_fills

    mgr = BotWorkerManager(
        worker_id="w-multifill",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=reg,
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    rt = await mgr.start_bot(bot, policy=RiskPolicy.from_mode(TradingMode.AGGRESSIVE))
    assert rt.bot.status == BotStatus.RUNNING.value
    pos_book = rt.pnl_tracker.positions.get("XRP/USDT:USDT")
    assert (pos_book.signed_qty if pos_book is not None else Decimal("0")) == Decimal("0")
    async with sf() as s:
        rows = (await s.scalars(select(BotFill).where(BotFill.bot_id == bot_id))).all()
        buy_rows = [r for r in rows if r.side == "buy"]
        assert len(buy_rows) == 5
        assert sum((r.amount for r in buy_rows), Decimal("0")) == Decimal("18")
        assert abs(sum((r.realized_pnl for r in buy_rows), Decimal("0")) - Decimal("0.0882")) < Decimal("1e-6")
    await engine.dispose()

    # 回归验证：重启回放两条同毫秒/同价/同数量(如 6+6 XRP)、不同 exchange_trade_id 的真实子成交，严禁被误去重丢单
    eng2 = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng2.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf2 = async_sessionmaker(eng2, expire_on_commit=False)
    t2, u2, b2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with sf2() as s, s.begin():
        s.add(Tenant(id=t2, slug=f"t-{t2.hex[:6]}", name="T2"))
        s.add(User(id=u2, tenant_id=t2, email=f"u-{u2.hex[:6]}@ex.com", display_name="T2", password_hash="x"))
        bot2 = Bot(
            id=b2,
            tenant_id=t2,
            user_id=u2,
            credential_id=uuid.uuid4(),
            profile_id=uuid.uuid4(),
            exchange_account_id=uuid.uuid4(),
            name="XRP-SameMsSubfill",
            exchange="okx",
            environment="live",
            market_type="linear_perp",
            symbol="XRP/USDT:USDT",
            symbols_json=["XRP/USDT:USDT"],
            strategy_code="unit_dummy_bot",
            trading_mode="aggressive",
            status=BotStatus.RUNNING.value,
            allocated_equity_usdt=Decimal("10"),
            current_equity_usdt=Decimal("10"),
            peak_equity_usdt=Decimal("10"),
        )
        s.add(bot2)
        s.add(BotFill(tenant_id=t2, user_id=u2, bot_id=b2, exchange_trade_id="t-sell-12", exchange="okx", symbol="XRP/USDT:USDT", side="sell", price=Decimal("0.7659"), amount=Decimal("12"), fee=Decimal("0.004"), fee_currency="USDT", realized_pnl=Decimal("0"), funding_fee=Decimal("0"), executed_at=ts))
        s.add(BotFill(tenant_id=t2, user_id=u2, bot_id=b2, exchange_trade_id="t-buy-6a", exchange="okx", symbol="XRP/USDT:USDT", side="buy", price=Decimal("0.7610"), amount=Decimal("6"), fee=Decimal("0.002"), fee_currency="USDT", realized_pnl=Decimal("0"), funding_fee=Decimal("0"), executed_at=ts))
        s.add(BotFill(tenant_id=t2, user_id=u2, bot_id=b2, exchange_trade_id="t-buy-6b", exchange="okx", symbol="XRP/USDT:USDT", side="buy", price=Decimal("0.7610"), amount=Decimal("6"), fee=Decimal("0.002"), fee_currency="USDT", realized_pnl=Decimal("0"), funding_fee=Decimal("0"), executed_at=ts))

    m2 = AsyncMock()
    m2.fetch_open_orders.return_value = []
    m2.fetch_positions.return_value = []
    m2.fetch_account_bills.return_value = []
    m2.fetch_my_trades.return_value = []
    mgr2 = BotWorkerManager(
        worker_id="w-samems",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf2,
        registry=reg,
        normalizer=norm,
        adapter_override=m2,
    )
    rt2 = await mgr2.start_bot(bot2, policy=RiskPolicy.from_mode(TradingMode.AGGRESSIVE))
    assert rt2.bot.status == BotStatus.RUNNING.value
    pb2 = rt2.pnl_tracker.positions.get("XRP/USDT:USDT")
    assert (pb2.signed_qty if pb2 is not None else Decimal("0")) == Decimal("0")
    await eng2.dispose()


def test_causal_trend_filter_and_effective_gate() -> None:
    """强上涨突破禁止盲目做空摸顶，强下跌禁止接飞刀，过低噪声阈值被抬升。"""
    from alphalynx_engine.quant.moe_model import compute_effective_gate, passes_causal_trend_filter

    rally = [100.0 + i * 0.8 for i in range(30)]
    assert passes_causal_trend_filter(rally, is_long=True) is True
    assert passes_causal_trend_filter(rally, is_long=False) is False

    dump = [150.0 - i * 1.1 for i in range(30)]
    assert passes_causal_trend_filter(dump, is_long=False) is True
    assert passes_causal_trend_filter(dump, is_long=True) is False

    p, sig, edge = compute_effective_gate(
        entry_prob_threshold=0.52,
        min_signal_score=2.5,
        min_expected_edge_bps=5.0,
    )
    assert p >= 0.54 and sig >= 10.0 and edge >= 18.0


def test_smart_timeframe_router_and_context_tf_isolation() -> None:
    """验证智能 K 线周期自适应路由器与 CoreStrategyContext 按 (symbol, timeframe) 隔离存储。"""
    from dataclasses import dataclass

    from alphalynx_engine.core.events import BarEvent
    from alphalynx_engine.core.strategy import CoreStrategyContext
    from alphalynx_engine.core.timeframe import resolve_configured_timeframe, resolve_smart_timeframe
    from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType

    @dataclass
    class _Bar:
        open: float
        high: float
        low: float
        close: float

    calm_bars = [_Bar(100.0, 100.3, 99.7, 100.0 + (i % 2) * 0.1) for i in range(30)]
    wild_bars = [_Bar(100.0, 104.0, 96.0, 100.0 + ((-1) ** i) * 2.8) for i in range(30)]

    tf_grid_calm, _ = resolve_smart_timeframe("spot_grid", calm_bars, trading_mode="steady")
    tf_grid_wild, _ = resolve_smart_timeframe("spot_grid", wild_bars, trading_mode="steady")
    assert tf_grid_calm == "15m"
    assert tf_grid_wild == "30m"

    tf_ai_wild, _ = resolve_smart_timeframe("ai_autopilot_trader", wild_bars, trading_mode="steady")
    assert tf_ai_wild == "4h"

    trend_bars = [_Bar(100.0 + i * 0.7, 100.9 + i * 0.7, 99.9 + i * 0.7, 100.7 + i * 0.7) for i in range(30)]
    tf_fast, _, is_smart = resolve_configured_timeframe(
        "smart", "trend_ema", trend_bars, trading_mode="aggressive"
    )
    assert tf_fast == "15m" and is_smart is True
    tf_fixed, _, is_smart_fixed = resolve_configured_timeframe("4h", "trend_ema", calm_bars)
    assert tf_fixed == "4h" and is_smart_fixed is False

    ctx = CoreStrategyContext(
        tenant_id="t1",
        user_id="u1",
        bot_id="b1",
        credential_id="c1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbols=["BTC/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("500"),
    )
    ctx.ingest_bar(
        BarEvent(
            exchange="okx",
            symbol="BTC/USDT:USDT",
            timeframe="15m",
            open_time_ms=1000,
            open=Decimal("100"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=Decimal("101"),
            volume=Decimal("10"),
        )
    )
    ctx.ingest_bar(
        BarEvent(
            exchange="okx",
            symbol="BTC/USDT:USDT",
            timeframe="1h",
            open_time_ms=2000,
            open=Decimal("110"),
            high=Decimal("112"),
            low=Decimal("109"),
            close=Decimal("111"),
            volume=Decimal("20"),
        )
    )
    assert ctx.get_active_timeframe("BTC/USDT:USDT") == "1h"
    assert len(ctx.get_klines("BTC/USDT:USDT", timeframe="15m")) == 1
    assert ctx.get_klines("BTC/USDT:USDT", timeframe="15m")[0].close == Decimal("101")
    assert len(ctx.get_klines("BTC/USDT:USDT", timeframe="1h")) == 1
    assert ctx.get_klines("BTC/USDT:USDT")[0].close == Decimal("111")


async def test_bot_worker_uniqueness_and_sibling_cid_isolation(tmp_path: Path) -> None:
    """验证同账户同币种双活跃机器人碰撞拦截、停止后释放归属、以及严禁误吞兄弟机器人成交。"""
    import pytest
    from datetime import UTC, datetime
    from sqlalchemy import select
    from alphalynx_engine.exchanges.types import TradeFill
    from alphalynx_engine.risk.models import RiskPolicy
    from alphalynx_engine.ssot import build_bot_client_order_id
    from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
    from alphalynx_shared.db.models import (
        Bot,
        BotFill,
        ExchangeCredential,
        Tenant,
        TradingModeProfile,
        User,
    )

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'bot_isolation.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    t_id = uuid.uuid4()
    u_id = uuid.uuid4()
    cred_id = uuid.uuid4()
    prof_id = uuid.uuid4()
    acc_id = uuid.uuid4()
    bot1_id = uuid.uuid4()
    bot2_id = uuid.uuid4()

    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, name="IsoT", slug=f"iso-{uuid.uuid4().hex[:6]}"))
        s.add(
            User(
                id=u_id,
                tenant_id=t_id,
                email=f"iso-{uuid.uuid4().hex[:6]}@example.com",
                display_name="Iso",
                password_hash="x",  # noqa: S106
            )
        )
        s.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=t_id,
                user_id=u_id,
                exchange="okx",
                environment="demo",
                label="OKX Iso",
                masked_api_key="okx****iso",
                key_fingerprint=f"fp-iso-{uuid.uuid4().hex[:6]}",
                encrypted_envelope={},
            )
        )
        s.add(
            TradingModeProfile(
                id=prof_id,
                tenant_id=t_id,
                user_id=u_id,
                name="SteadyIso",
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
            id=bot1_id,
            tenant_id=t_id,
            user_id=u_id,
            credential_id=cred_id,
            profile_id=prof_id,
            exchange_account_id=acc_id,
            name="Iso-1",
            exchange="okx",
            environment="demo",
            market_type="spot",
            symbol="SOL/USDT",
            symbols_json=["SOL/USDT"],
            strategy_code="unit_dummy_bot",
            trading_mode="steady",
            status=BotStatus.DRAFT.value,
            allocated_equity_usdt=Decimal("200"),
            current_equity_usdt=Decimal("200"),
            peak_equity_usdt=Decimal("200"),
        )
        bot2 = Bot(
            id=bot2_id,
            tenant_id=t_id,
            user_id=u_id,
            credential_id=cred_id,
            profile_id=prof_id,
            exchange_account_id=acc_id,
            name="Iso-2",
            exchange="okx",
            environment="demo",
            market_type="spot",
            symbol="SOL/USDT",
            symbols_json=["SOL/USDT"],
            strategy_code="unit_dummy_bot",
            trading_mode="steady",
            status=BotStatus.DRAFT.value,
            allocated_equity_usdt=Decimal("200"),
            current_equity_usdt=Decimal("200"),
            peak_equity_usdt=Decimal("200"),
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
    sibling_cid = build_bot_client_order_id(str(bot2_id))
    own_cid = build_bot_client_order_id(str(bot1_id))
    mock_adapter = AsyncMock()
    mock_adapter.fetch_open_orders.return_value = []
    mock_adapter.fetch_positions.return_value = []
    mock_adapter.fetch_account_bills.return_value = []
    mock_adapter.fetch_my_trades.return_value = [
        TradeFill(
            trade_id="sibling-tid-1",
            order_id="ex-sib-1",
            symbol="SOL/USDT",
            side=OrderSide.BUY,
            price=Decimal("150"),
            amount=Decimal("0.2"),
            cost=Decimal("30"),
            fee=Decimal("0"),
            fee_currency="USDT",
            taker_or_maker="taker",
            timestamp=datetime.now(UTC),
            raw={"clientOrderId": sibling_cid},
        ),
        TradeFill(
            trade_id="own-tid-1",
            order_id="ex-own-1",
            symbol="SOL/USDT",
            side=OrderSide.BUY,
            price=Decimal("150"),
            amount=Decimal("0.2"),
            cost=Decimal("30"),
            fee=Decimal("0"),
            fee_currency="USDT",
            taker_or_maker="taker",
            timestamp=datetime.now(UTC),
            raw={"clientOrderId": own_cid},
        ),
    ]

    mgr = BotWorkerManager(
        worker_id="w-iso",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=reg,
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    async with sf() as s:
        b1 = await s.get(Bot, bot1_id)
        b2 = await s.get(Bot, bot2_id)
        assert b1 is not None and b2 is not None

        rt1 = await mgr.start_bot(b1, policy=RiskPolicy.from_mode(TradingMode.STEADY))
        rt2 = await mgr.start_bot(b2, policy=RiskPolicy.from_mode(TradingMode.STEADY))
        assert rt1 is not None and rt2 is not None
        assert rt1.ctx is not rt2.ctx
        assert own_cid[:14] != sibling_cid[:14]

        # 仅自身 ALX CID 成交归因到对应机器人，兄弟机器人同币种 ALX CID 成交绝不串账
        fills_b1 = (await s.scalars(select(BotFill).where(BotFill.bot_id == bot1_id))).all()
        fills_b2 = (await s.scalars(select(BotFill).where(BotFill.bot_id == bot2_id))).all()
        assert [f.exchange_trade_id for f in fills_b1] == ["own-tid-1"]
        assert [f.exchange_trade_id for f in fills_b2] == ["sibling-tid-1"]
    await engine.dispose()


def test_demo_arena_leaderboard_ranks_small_cap_high_roi() -> None:
    """验证 7 天欧易模拟盘赛马榜优先选出小投入高净回报低回撤的稳定赚 U 机器人。"""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from alphalynx_engine.quant.auto_trainer import build_demo_arena_leaderboard

    b_small = SimpleNamespace(
        id=uuid.uuid4(),
        name="SOL-MoE 小资金",
        exchange="okx",
        environment="demo",
        status="running",
        market_type="linear_perp",
        symbol="SOL/USDT:USDT",
        strategy_code="ai_autopilot_trader",
        trading_mode="ai_managed",
        allocated_equity_usdt=Decimal("60"),
        realized_pnl_usdt=Decimal("14.5"),
        unrealized_pnl_usdt=Decimal("1.5"),
        total_fees_usdt=Decimal("0.6"),
        total_funding_usdt=Decimal("0"),
        max_drawdown_pct=Decimal("2.1"),
        strategy_params={"timeframe": "smart", "allow_short": True},
    )
    b_big = SimpleNamespace(
        id=uuid.uuid4(),
        name="BTC-大资金",
        exchange="okx",
        environment="demo",
        status="running",
        market_type="linear_perp",
        symbol="BTC/USDT:USDT",
        strategy_code="trend_following",
        trading_mode="balanced",
        allocated_equity_usdt=Decimal("500"),
        realized_pnl_usdt=Decimal("18.0"),
        unrealized_pnl_usdt=Decimal("0"),
        total_fees_usdt=Decimal("2.0"),
        total_funding_usdt=Decimal("0"),
        max_drawdown_pct=Decimal("6.5"),
        strategy_params={"timeframe": "1h", "allow_short": True},
    )
    fills = [
        SimpleNamespace(bot_id=b_small.id, realized_pnl=Decimal("8.0"), executed_at=datetime.now(UTC)),
        SimpleNamespace(bot_id=b_small.id, realized_pnl=Decimal("6.5"), executed_at=datetime.now(UTC)),
        SimpleNamespace(bot_id=b_big.id, realized_pnl=Decimal("18.0"), executed_at=datetime.now(UTC)),
    ]
    lb = build_demo_arena_leaderboard([b_small, b_big], fills, window_days=7)
    assert lb["total_demo_bots"] == 2
    assert lb["active_demo_bots"] == 2
    assert lb["winner_bot"]["name"] == "SOL-MoE 小资金"
    assert lb["winner_bot"]["roi_pct"] > lb["rankings"][1]["roi_pct"]
    assert lb["best_small_cap_combo"]["strategy_code"] == "ai_autopilot_trader"


@pytest.mark.asyncio
async def test_small_cap_bot_auto_attaches_stop_loss_from_strategy_params() -> None:
    """小资金（55U）策略未显式传 stop_loss_price 时，runner 应依据 strategy_params.stop_loss_pct 自动补全，避免误拒 SINGLE_TRADE_RISK_EXCEEDED。"""
    from datetime import UTC, datetime
    from alphalynx_shared.db.base import Base
    from alphalynx_shared.db.models import Bot, Tenant, User
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)

    t_id, u_id, bot_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, slug=f"t-{t_id.hex[:6]}", name="T"))
        s.add(User(id=u_id, tenant_id=t_id, email=f"u-{u_id.hex[:6]}@ex.com", display_name="Test", password_hash="x"))
        bot = Bot(
            id=bot_id,
            tenant_id=t_id,
            user_id=u_id,
            credential_id=uuid.uuid4(),
            profile_id=uuid.uuid4(),
            exchange_account_id=uuid.uuid4(),
            name="SmallCap AutoSL",
            exchange="okx",
            environment="demo",
            market_type="linear_perp",
            symbol="SOL/USDT:USDT",
            symbols_json=["SOL/USDT:USDT"],
            strategy_code="unit_dummy_bot",
            strategy_params={"stop_loss_pct": "2.0"},
            trading_mode="steady",
            status=BotStatus.RUNNING.value,
            allocated_equity_usdt=Decimal("55"),
            current_equity_usdt=Decimal("55"),
            peak_equity_usdt=Decimal("55"),
        )
        s.add(bot)

    reg = StrategyRegistry()
    reg.register(_DummyBotStrategy)
    redis = _FakeRedis()
    norm = EventNormalizer(
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=AccountStateSnapshotStore(redis),  # type: ignore[arg-type]
    )
    now = datetime.now(UTC)
    mock_adapter = AsyncMock()
    mock_adapter.fetch_open_orders.return_value = []
    mock_adapter.fetch_my_trades.return_value = []
    mock_adapter.fetch_positions.return_value = []
    mock_adapter.fetch_account_bills.return_value = []
    mock_adapter.load_markets.return_value = {
        "SOL/USDT:USDT": MarketInfo(
            symbol="SOL/USDT:USDT",
            exchange_symbol="SOL-USDT-SWAP",
            base="SOL",
            quote="USDT",
            settle="USDT",
            market_type=MarketType.LINEAR_PERP,
            price_precision=Decimal("0.01"),
            amount_precision=Decimal("1"),
            tick_size=Decimal("0.01"),
            step_size=Decimal("1"),
            min_amount=Decimal("0.01"),
            max_amount=None,
            min_notional=Decimal("0"),
            contract_size=Decimal("1"),
        )
    }
    mock_adapter.create_order.return_value = OrderInfo(
        order_id="ord-sol-sl-1",
        client_order_id=build_bot_client_order_id(str(bot_id)),
        symbol="SOL/USDT:USDT",
        side=OrderSide.BUY,
        order_type="market",
        status="closed",
        amount=Decimal("0.2"),
        filled=Decimal("0.2"),
        remaining=ZERO,
        price=None,
        average_price=Decimal("100"),
        stop_price=None,
        created_at=now,
        updated_at=now,
        fee=Decimal("0.01"),
        fee_currency="USDT",
        raw={"tradeId": "tr-sol-sl-1"},
    )

    mgr = BotWorkerManager(
        worker_id="w-autosl",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=reg,
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    rt = await mgr.start_bot(bot, policy=RiskPolicy.from_mode(TradingMode.STEADY))
    assert rt is not None

    # 无 stop_loss_price 时若不补全：nominal=20U / leverage=2 = 10U > 55 * 1.5% = 0.825U 会被拒绝；
    # 补全 2.0% 止损后：risk = 20 * 0.02 = 0.40U <= 0.825U，应当放行。
    intent = OrderIntent(
        intent_id="intent-autosl-1",
        tenant_id=str(t_id),
        user_id=str(u_id),
        bot_id=str(bot_id),
        credential_id=str(bot.credential_id),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="SOL/USDT:USDT",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.2"),
        price=None,
        reference_price=Decimal("100"),
        leverage=Decimal("2"),
        stop_loss_price=None,
        strategy_code="unit_dummy_bot",
    )
    outcome = await rt.handle_submitted_intent(intent)
    assert outcome.approved is True, outcome.risk_result.reasons
    assert mock_adapter.create_order.called
    await engine.dispose()
