"""生产级执行引擎单元测试：OMS 状态机、幂等性、WS+REST 兜底、执行算法、TP/SL 与失败处置。"""

import asyncio
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from alphalynx_engine.core.events import FillEvent, OrderUpdateEvent
from alphalynx_engine.exchange_adapters.models import NormalizedPosition
from alphalynx_engine.exchanges.exceptions import (
    ExchangeError,
    ExchangeNetworkError,
    ExchangeRateLimitError,
    InsufficientBalanceError,
    InvalidPrecisionError,
)
from alphalynx_engine.exchanges.types import (
    MarketInfo,
    OrderInfo,
    OrderRequest,
    OrderTriggerType,
    TickerInfo,
    TimeInForce,
    TradeFill,
)
from alphalynx_engine.execution import (
    AlgoContext,
    ConditionalKind,
    ConditionalStatus,
    ExecutionFailureClassifier,
    FailureAction,
    IcebergExecutor,
    InvalidOmsTransitionError,
    LimitChaseExecutor,
    OmsOrderRecord,
    OmsOrderStatus,
    OrderManager,
    SlippageProtectedMarketExecutor,
    TpSlManager,
    TwapExecutor,
)
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    OrderIntent,
    RiskPolicy,
)
from alphalynx_engine.risk.shield import LynxShield, RiskTokenVerificationError
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import BotFill, BotOrder, Tenant, User
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    TradingMode,
)
from alphalynx_shared.types import ONE, ZERO, utc_now
from sqlalchemy import select


class _FakeRedis:
    def __init__(self) -> None:
        self.streams: list[tuple[str, dict[str, Any]]] = []

    async def xadd(
        self,
        stream: str,
        fields: dict[str, Any],
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        _ = maxlen, approximate
        self.streams.append((stream, fields))
        return f"{len(self.streams)}-0"


def _shield() -> LynxShield:
    return LynxShield(signing_secret="alphalynx-execution-engine-secret-32b")


def _healthy_acct() -> AccountRiskSnapshot:
    return AccountRiskSnapshot(
        current_equity_usdt=Decimal("100000"),
        peak_equity_usdt=Decimal("100000"),
        daily_start_equity_usdt=Decimal("100000"),
        daily_pnl_usdt=ZERO,
    )


def _intent(
    *,
    cid: str | None = None,
    exchange: ExchangeId = ExchangeId.OKX,
    side: OrderSide = OrderSide.BUY,
    order_type: OrderType = OrderType.LIMIT,
    quantity: Decimal = Decimal("0.1"),
    price: Decimal | None = Decimal("50000"),
    reference_price: Decimal = Decimal("50000"),
    tenant_id: str = "t-1",
    user_id: str = "u-1",
    bot_id: str = "",
) -> OrderIntent:
    return OrderIntent(
        intent_id=cid or f"cid-{uuid.uuid4().hex[:8]}",
        tenant_id=tenant_id,
        user_id=user_id,
        bot_id=bot_id,
        credential_id="cred-1",
        exchange=exchange,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        side=side,
        order_type=order_type,
        quantity=quantity,
        price=price,
        reference_price=reference_price,
        leverage=Decimal("2"),
        stop_loss_price=Decimal("48000") if side == OrderSide.BUY else Decimal("52000"),
        strategy_code="ema_trend",
    )


def _order_info(
    *,
    oid: str = "ex-1",
    cid: str = "cid-1",
    status: str = "open",
    amount: Decimal = Decimal("0.1"),
    filled: Decimal = ZERO,
    price: Decimal | None = Decimal("50000"),
    avg_price: Decimal | None = None,
    side: OrderSide = OrderSide.BUY,
) -> OrderInfo:
    now = utc_now()
    return OrderInfo(
        order_id=oid,
        client_order_id=cid,
        symbol="BTC/USDT:USDT",
        side=side,
        order_type="limit",
        status=status,
        amount=amount,
        filled=filled,
        remaining=max(ZERO, amount - filled),
        price=price,
        average_price=avg_price,
        stop_price=None,
        created_at=now,
        updated_at=now,
    )


async def test_oms_state_machine_idempotency_ws_rest_fallback_and_quality(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'oms.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    async with sf() as session, session.begin():
        session.add(Tenant(id=tenant_id, name="OmsT", slug="oms-t"))
        session.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="oms@alphalynx.io",
                display_name="OMS User",
                password_hash="hash",  # noqa: S106
            )
        )

    shield = _shield()
    policy = RiskPolicy.from_mode(TradingMode.STEADY)
    acct = _healthy_acct()
    redis = _FakeRedis()
    alerts: list[tuple[str, str]] = []

    async def _on_alert(sev: str, title: str, _details: dict[str, Any]) -> None:
        alerts.append((sev, title))

    oms = OrderManager(
        shield=shield,
        session_factory=sf,
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        alert_callback=_on_alert,
    )

    # 1. 状态机非法逆转保护
    rec_sm = OmsOrderRecord(
        client_order_id="sm-1",
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        bot_id="",
        exchange="okx",
        env="demo",
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        order_type="limit",
        amount=Decimal("0.1"),
        expected_price=Decimal("50000"),
    )
    rec_sm.transition(OmsOrderStatus.NEW, source="test")
    rec_sm.transition(OmsOrderStatus.FILLED, source="test")
    with pytest.raises(InvalidOmsTransitionError):
        rec_sm.transition(OmsOrderStatus.NEW, source="bad")

    # 2. client_order_id 幂等防重：首次网络超时但交易所已落地 -> 重试前反查发现并复用，不重复下单
    intent = _intent(
        cid="idem-order-1",
        quantity=Decimal("0.1"),
        price=Decimal("50000"),
        tenant_id=str(tenant_id),
        user_id=str(user_id),
    )
    risk = shield.evaluate(intent, policy=policy, account=acct)
    assert risk.token is not None

    mock_adapter = AsyncMock()
    mock_adapter.exchange = "okx"
    mock_adapter.create_order.side_effect = [ExchangeNetworkError("timeout")]
    mock_adapter.fetch_order.return_value = _order_info(
        oid="ex-idem-1", cid="idem-order-1", status="open", amount=Decimal("0.1")
    )

    async def _no_sleep(_sec: float) -> None:
        return None

    rec1 = await oms.submit_idempotent(
        intent, risk_token=risk.token, adapter=mock_adapter, sleep_fn=_no_sleep
    )
    assert rec1.status == OmsOrderStatus.NEW
    assert rec1.exchange_order_id == "ex-idem-1"
    assert mock_adapter.create_order.call_count == 1

    # 重复提交相同 client_order_id -> 直接返回已有记录，不再调用交易所下单
    rec2 = await oms.submit_idempotent(
        intent, risk_token=risk.token, adapter=mock_adapter, sleep_fn=_no_sleep
    )
    assert rec2 is rec1
    assert mock_adapter.create_order.call_count == 1

    # 3. WS 私有推送更新部分成交 + 去重成交计算滑点与耗时
    await oms.ingest_ws_order_update(
        OrderUpdateEvent(
            order_id="ex-idem-1",
            client_order_id="idem-order-1",
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            order_type="limit",
            status="partially_filled",
            amount=Decimal("0.1"),
            filled=Decimal("0.04"),
            average_price=Decimal("50010"),
            ts_ms=rec1.created_ts_ms + 120,
        )
    )
    await oms.ingest_ws_fill(
        FillEvent(
            trade_id="tr-1",
            order_id="ex-idem-1",
            client_order_id="idem-order-1",
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            price=Decimal("50010"),
            amount=Decimal("0.04"),
            fee=Decimal("1"),
            fee_currency="USDT",
            realized_pnl=ZERO,
            ts_ms=rec1.created_ts_ms + 120,
        )
    )
    # 重复推送同 trade_id 应幂等忽略
    await oms.ingest_ws_fill(
        FillEvent(
            trade_id="tr-1",
            order_id="ex-idem-1",
            client_order_id="idem-order-1",
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            price=Decimal("50010"),
            amount=Decimal("0.04"),
            fee=Decimal("1"),
            fee_currency="USDT",
            realized_pnl=ZERO,
            ts_ms=rec1.created_ts_ms + 120,
        )
    )
    assert rec1.status == OmsOrderStatus.PARTIALLY_FILLED
    assert rec1.filled == Decimal("0.04")

    # 4. 模拟 WS 漏推第二笔成交：定期 REST 轮询兜底自动补全订单/成交/持仓
    mock_adapter.fetch_open_orders.return_value = []
    mock_adapter.fetch_order.return_value = _order_info(
        oid="ex-idem-1",
        cid="idem-order-1",
        status="filled",
        amount=Decimal("0.1"),
        filled=Decimal("0.1"),
        avg_price=Decimal("50025"),
    )
    mock_adapter.fetch_my_trades.return_value = [
        TradeFill(
            trade_id="tr-2",
            order_id="ex-idem-1",
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            price=Decimal("50035"),
            amount=Decimal("0.06"),
            cost=Decimal("3002.1"),
            fee=Decimal("1.5"),
            fee_currency="USDT",
            taker_or_maker="maker",
            timestamp=datetime.now(UTC),
        )
    ]
    mock_adapter.fetch_positions.return_value = []
    reconcile_rep = await oms.poll_rest_fallback(mock_adapter)
    assert reconcile_rep["orders_reconciled"] == 1
    assert reconcile_rep["fills_reconciled"] == 1
    assert rec1.status == OmsOrderStatus.FILLED
    assert rec1.filled == Decimal("0.1")

    await oms.ingest_ws_position(
        NormalizedPosition(
            exchange=ExchangeId.OKX,
            environment=AccountEnvironment.DEMO,
            market_type=MarketType.LINEAR_PERP,
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.1"),
            entry_price=Decimal("50025"),
            mark_price=Decimal("50200"),
            liquidation_price=Decimal("40000"),
            leverage=Decimal("2"),
            unrealized_pnl=Decimal("17.5"),
            margin_used=Decimal("2500"),
            event_ts_ms=rec1.created_ts_ms + 200,
        )
    )
    assert oms.get_cached_position("BTC/USDT:USDT") == Decimal("0.1")

    # 验证执行质量指标与 DB 持久化
    q = rec1.compute_execution_quality()
    assert q.expected_price == Decimal("50000")
    assert q.actual_avg_price == Decimal("50025")
    assert q.slippage_pct == Decimal("0.05")
    assert q.slippage_bps == Decimal("5.00")
    assert q.fill_ratio == ONE
    assert q.submit_to_complete_ms is not None

    async with sf() as session:
        db_ord = await session.scalar(
            select(BotOrder).where(BotOrder.client_order_id == "idem-order-1")
        )
        assert db_ord is not None and db_ord.status == OmsOrderStatus.FILLED.value
        assert Decimal(db_ord.raw_json["execution_quality"]["slippage_bps"]) == Decimal("5")
        db_fills = (await session.scalars(select(BotFill))).all()
        assert len(db_fills) == 2

    stop_ev = asyncio.Event()
    stop_ev.set()
    await oms.run_reconcile_loop(mock_adapter, interval_seconds=0.05, stop_event=stop_ev)
    await engine.dispose()


async def test_failure_handling_retry_degrade_and_abort_alerts() -> None:
    classifier = ExecutionFailureClassifier(max_retries=2, base_delay_seconds=0.1)
    assert classifier.classify(ExchangeRateLimitError(), attempt=0).action == FailureAction.RETRY
    assert classifier.classify(ExchangeRateLimitError(), attempt=2).action == FailureAction.ABORT
    assert classifier.classify(InvalidPrecisionError(), attempt=0).action == FailureAction.DEGRADE
    assert (
        classifier.classify(ExchangeError("Post only rejected", raw_code="51006"), attempt=0).action
        == FailureAction.DEGRADE
    )
    assert classifier.classify(InsufficientBalanceError(), attempt=0).action == FailureAction.ABORT
    assert (
        classifier.classify(RiskTokenVerificationError("tampered"), attempt=0).action
        == FailureAction.ABORT
    )

    # 验证 OMS 在精度错误时降级重新对齐后提交成功，在余额不足时 ABORT 并触发告警
    shield = _shield()
    policy = RiskPolicy.from_mode(TradingMode.STEADY)
    acct = _healthy_acct()
    redis = _FakeRedis()
    alerts: list[tuple[str, str]] = []

    async def _on_alert(sev: str, title: str, _details: dict[str, Any]) -> None:
        alerts.append((sev, title))

    oms = OrderManager(
        shield=shield,
        failure_classifier=classifier,
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        alert_callback=_on_alert,
    )

    mkt = MarketInfo(
        symbol="BTC/USDT:USDT",
        exchange_symbol="BTC-USDT-SWAP",
        base="BTC",
        quote="USDT",
        settle="USDT",
        market_type=MarketType.LINEAR_PERP,
        price_precision=Decimal("0.1"),
        amount_precision=Decimal("0.01"),
        tick_size=Decimal("0.1"),
        step_size=Decimal("0.01"),
        min_amount=Decimal("0.01"),
        max_amount=None,
        min_notional=Decimal("10"),
        contract_size=ONE,
    )
    adapter = AsyncMock()
    adapter.exchange = "okx"
    adapter.load_markets.return_value = {"BTC/USDT:USDT": mkt}
    adapter.create_order.side_effect = [
        InvalidPrecisionError("step size mismatch"),
        _order_info(oid="ex-deg-1", cid="deg-1", status="open", amount=Decimal("0.12")),
    ]

    deg_intent = _intent(cid="deg-1", quantity=Decimal("0.1234"), price=Decimal("50000.12"))
    deg_token = shield.evaluate(deg_intent, policy=policy, account=acct).token
    rec_deg = await oms.submit_idempotent(deg_intent, risk_token=deg_token, adapter=adapter)
    assert rec_deg.status == OmsOrderStatus.NEW
    assert rec_deg.amount == Decimal("0.12")
    assert adapter.create_order.call_args_list[1].args[0].amount == Decimal("0.12")

    # 余额不足 -> 立即放弃、状态为 REJECTED 并推送告警
    adapter.create_order.side_effect = [InsufficientBalanceError("no margin")]
    abort_intent = _intent(cid="abort-1", quantity=Decimal("0.05"))
    abort_token = shield.evaluate(abort_intent, policy=policy, account=acct).token
    rec_abort = await oms.submit_idempotent(abort_intent, risk_token=abort_token, adapter=adapter)
    assert rec_abort.status == OmsOrderStatus.REJECTED
    assert len(alerts) == 1
    assert len(redis.streams) == 1

    # Post-Only 穿盘被拒 -> 自动降级为 IOC 限价单提交成功
    adapter.create_order.side_effect = [
        ExchangeError("Post only rejected", raw_code="51006"),
        _order_info(
            oid="ex-po-deg",
            cid="po-deg-1",
            status="filled",
            amount=Decimal("0.05"),
            filled=Decimal("0.05"),
            avg_price=Decimal("50000"),
        ),
    ]
    po_intent = _intent(cid="po-deg-1", order_type=OrderType.POST_ONLY, quantity=Decimal("0.05"))
    po_token = shield.evaluate(po_intent, policy=policy, account=acct).token
    rec_po = await oms.submit_idempotent(
        po_intent, risk_token=po_token, adapter=adapter, allow_post_only_degrade=True
    )
    assert rec_po.status == OmsOrderStatus.FILLED
    second_req: OrderRequest = adapter.create_order.call_args_list[-1].args[0]
    assert second_req.post_only is False
    assert second_req.time_in_force == TimeInForce.IOC


async def test_execution_algos_limit_chase_twap_iceberg_and_ioc_market() -> None:
    shield = _shield()
    oms = OrderManager(shield=shield)
    ctx = AlgoContext(
        tenant_id="t-1",
        user_id="u-1",
        bot_id="b-1",
        credential_id="c-1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        strategy_code="ema_trend",
        policy=RiskPolicy.from_mode(TradingMode.BALANCED),
        account=_healthy_acct(),
        leverage=Decimal("3"),
        stop_loss_price=Decimal("48000"),
        tick_size=Decimal("0.1"),
        step_size=Decimal("0.01"),
    )

    async def _no_sleep(_sec: float) -> None:
        return None

    # 1. 滑点保护市价单 (IOC 限价模拟，BUY 50000 + 0.5% = 50250)
    ioc_adapter = AsyncMock()
    ioc_adapter.exchange = "okx"
    ioc_adapter.fetch_ticker.return_value = TickerInfo(
        symbol="BTC/USDT:USDT",
        last=Decimal("50000"),
        bid=Decimal("49995"),
        ask=Decimal("50000"),
        high_24h=None,
        low_24h=None,
        volume_24h=None,
        quote_volume_24h=None,
        timestamp=utc_now(),
    )

    async def _ioc_create(req: OrderRequest) -> OrderInfo:
        return _order_info(
            oid=f"ex-{req.client_order_id}",
            cid=req.client_order_id or "",
            status="filled",
            amount=req.amount,
            filled=req.amount,
            price=req.price,
            avg_price=Decimal("50010"),
        )

    ioc_adapter.create_order.side_effect = _ioc_create
    ioc_exec = SlippageProtectedMarketExecutor(shield=shield, oms=oms, adapter=ioc_adapter)
    ioc_rep = await ioc_exec.execute(
        ctx=ctx, side=OrderSide.BUY, quantity=Decimal("0.2"), max_slippage_pct=Decimal("0.5")
    )
    assert ioc_rep.filled_quantity == Decimal("0.20")
    sent_ioc_req: OrderRequest = ioc_adapter.create_order.call_args.args[0]
    assert sent_ioc_req.time_in_force == TimeInForce.IOC
    assert sent_ioc_req.order_type == OrderTriggerType.LIMIT
    assert sent_ioc_req.price == Decimal("50250.0")

    # 2. TWAP：0.50 拆成 3 片执行，总成交等于 0.50
    twap_exec = TwapExecutor(shield=shield, oms=oms, adapter=ioc_adapter, sleep_fn=_no_sleep)
    twap_rep = await twap_exec.execute(
        ctx=ctx,
        side=OrderSide.BUY,
        total_quantity=Decimal("0.50"),
        slices=3,
        duration_seconds=0.3,
    )
    assert len(twap_rep.child_orders) == 3
    assert [c.amount for c in twap_rep.child_orders] == [
        Decimal("0.16"),
        Decimal("0.16"),
        Decimal("0.18"),
    ]
    assert twap_rep.filled_quantity == Decimal("0.50")

    # 3. 冰山单：总量 0.30，每次最多展示 0.10 -> 严格拆为 3 轮挂单
    ice_adapter = AsyncMock()
    ice_adapter.exchange = "okx"
    ice_orders_seen: list[Decimal] = []

    async def _ice_create(req: OrderRequest) -> OrderInfo:
        ice_orders_seen.append(req.amount)
        return _order_info(
            oid=f"ice-{len(ice_orders_seen)}",
            cid=req.client_order_id or "",
            status="filled",
            amount=req.amount,
            filled=req.amount,
            price=req.price,
            avg_price=req.price,
        )

    ice_adapter.create_order.side_effect = _ice_create
    ice_exec = IcebergExecutor(shield=shield, oms=oms, adapter=ice_adapter, sleep_fn=_no_sleep)
    ice_rep = await ice_exec.execute(
        ctx=ctx,
        side=OrderSide.BUY,
        total_quantity=Decimal("0.30"),
        display_quantity=Decimal("0.10"),
        limit_price=Decimal("49900"),
    )
    assert ice_orders_seen == [Decimal("0.10"), Decimal("0.10"), Decimal("0.10")]
    assert ice_rep.filled_quantity == Decimal("0.30")

    # 4. 限价追单：挂 Post-Only 后买一上跳触发撤单重挂，达到 max_chases=1 后转 IOC 成交
    def _tk(last: str, bid: str, ask: str) -> TickerInfo:
        return TickerInfo(
            "BTC/USDT:USDT",
            Decimal(last),
            Decimal(bid),
            Decimal(ask),
            None,
            None,
            None,
            None,
            utc_now(),
        )

    chase_adapter = AsyncMock()
    chase_adapter.exchange = "okx"
    chase_adapter.fetch_ticker.side_effect = [
        _tk("50000", "50000", "50005"),  # init_ticker
        _tk("50000", "50000", "50005"),  # 第一次挂单 quote
        _tk("50100", "50100", "50105"),  # 盘口上跳至 50100 (0.2% >= 0.05%)
        _tk("50100", "50100", "50105"),  # 重挂 quote
        _tk("50200", "50200", "50205"),  # 超过 max_chases=1 -> 撤单转 IOC
        _tk("50200", "50200", "50205"),  # IOC fetch_ticker
    ]
    chase_reqs: list[OrderRequest] = []

    async def _chase_create(req: OrderRequest) -> OrderInfo:
        chase_reqs.append(req)
        if req.time_in_force == TimeInForce.IOC:
            return _order_info(
                oid=f"ch-ioc-{len(chase_reqs)}",
                cid=req.client_order_id or "",
                status="filled",
                amount=req.amount,
                filled=req.amount,
                price=req.price,
                avg_price=Decimal("50205"),
            )
        return _order_info(
            oid=f"ch-po-{len(chase_reqs)}",
            cid=req.client_order_id or "",
            status="open",
            amount=req.amount,
            filled=ZERO,
            price=req.price,
        )

    chase_adapter.create_order.side_effect = _chase_create
    chase_adapter.fetch_order.side_effect = [
        _order_info(
            oid="ch-po-1", cid="c1", status="open", amount=Decimal("0.1"), price=Decimal("50000")
        ),
        _order_info(
            oid="ch-po-2", cid="c2", status="open", amount=Decimal("0.1"), price=Decimal("50100")
        ),
    ]
    chase_adapter.cancel_order.side_effect = [
        _order_info(oid="ch-po-1", cid="c1", status="canceled", amount=Decimal("0.1")),
        _order_info(oid="ch-po-2", cid="c2", status="canceled", amount=Decimal("0.1")),
    ]

    chase_exec = LimitChaseExecutor(
        shield=shield, oms=oms, adapter=chase_adapter, sleep_fn=_no_sleep
    )
    chase_rep = await chase_exec.execute(
        ctx=ctx,
        side=OrderSide.BUY,
        quantity=Decimal("0.1"),
        chase_deviation_pct=Decimal("0.05"),
        max_chases=1,
        fallback_to_ioc=True,
    )
    assert chase_rep.chases_count == 1
    assert chase_rep.fallback_triggered is True
    assert chase_rep.filled_quantity == Decimal("0.10")
    assert chase_reqs[0].post_only is True
    assert chase_reqs[1].post_only is True and chase_reqs[1].price == Decimal("50100.0")
    assert chase_reqs[2].time_in_force == TimeInForce.IOC


async def test_tp_sl_native_local_fallback_and_trailing_stop() -> None:
    shield = _shield()
    oms = OrderManager(shield=shield)
    mgr = TpSlManager(shield=shield, oms=oms, prefer_native=True)
    policy = RiskPolicy.from_mode(TradingMode.STEADY)
    acct = _healthy_acct()

    # 1. OKX 优先原生 algo conditional order；Binance 原生 STOP_MARKET
    okx_adapter = AsyncMock()
    okx_adapter.exchange = "okx"
    okx_adapter.create_order.return_value = _order_info(
        oid="okx-algo-1", cid="cond-1", status="open"
    )

    okx_rule = await mgr.attach_rule(
        adapter=okx_adapter,
        policy=policy,
        account=acct,
        tenant_id="t-1",
        user_id="u-1",
        bot_id="b-1",
        credential_id="c-1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        position_side=OrderSide.BUY,
        quantity=Decimal("0.1"),
        kind=ConditionalKind.STOP_LOSS,
        trigger_price=Decimal("48000"),
    )
    assert okx_rule.mode == "exchange_native"
    okx_req: OrderRequest = okx_adapter.create_order.call_args.args[0]
    assert okx_req.params["ordType"] == "conditional"
    assert okx_req.params["slTriggerPx"] == "48000.00"

    bn_adapter = AsyncMock()
    bn_adapter.exchange = "binance"
    bn_adapter.create_order.return_value = _order_info(oid="bn-tp-1", cid="cond-tp", status="open")
    bn_rule = await mgr.attach_rule(
        adapter=bn_adapter,
        policy=policy,
        account=acct,
        tenant_id="t-1",
        user_id="u-1",
        bot_id="b-1",
        credential_id="c-1",
        exchange=ExchangeId.BINANCE,
        environment=AccountEnvironment.TESTNET,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        position_side=OrderSide.BUY,
        quantity=Decimal("0.1"),
        kind=ConditionalKind.TAKE_PROFIT,
        trigger_price=Decimal("55000"),
    )
    assert bn_rule.mode == "exchange_native"
    bn_req: OrderRequest = bn_adapter.create_order.call_args.args[0]
    assert bn_req.order_type == OrderTriggerType.TAKE_PROFIT
    assert bn_req.reduce_only is True

    # 2. 原生接口不支持时自动降级本地监控兜底 + 价格触及止损自动市价 IOC 平仓
    fallback_adapter = AsyncMock()
    fallback_adapter.exchange = "okx"
    fallback_adapter.create_order.side_effect = [
        ExchangeError("algo unsupported"),
        _order_info(
            oid="ex-sl-fire-1",
            cid="fire-1",
            status="filled",
            amount=Decimal("0.1"),
            filled=Decimal("0.1"),
            avg_price=Decimal("47950"),
            side=OrderSide.SELL,
        ),
    ]
    fb_rule = await mgr.attach_rule(
        adapter=fallback_adapter,
        policy=policy,
        account=acct,
        tenant_id="t-1",
        user_id="u-1",
        bot_id="b-1",
        credential_id="c-1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="ETH/USDT:USDT",
        position_side=OrderSide.BUY,
        quantity=Decimal("0.1"),
        kind=ConditionalKind.STOP_LOSS,
        trigger_price=Decimal("48000"),
    )
    assert fb_rule.mode == "local_fallback"
    assert (
        await mgr.on_market_price(
            symbol="ETH/USDT:USDT",
            mark_price=Decimal("48500"),
            adapter=fallback_adapter,
            policy=policy,
            account=acct,
        )
        == []
    )
    fired = await mgr.on_market_price(
        symbol="ETH/USDT:USDT",
        mark_price=Decimal("47980"),
        adapter=fallback_adapter,
        policy=policy,
        account=acct,
    )
    assert len(fired) == 1
    assert fired[0].status == ConditionalStatus.TRIGGERED
    assert fired[0].triggered_oms_order is not None
    assert fired[0].triggered_oms_order.status == OmsOrderStatus.FILLED

    # 3. 移动止损：价格上涨棘轮上移触发价并同步 amend 原生单；价格回调穿破则触发保护平仓
    trail_adapter = AsyncMock()
    trail_adapter.exchange = "okx"
    trail_adapter.create_order.side_effect = [
        _order_info(oid="okx-trail-1", cid="tr-cond", status="open"),
        _order_info(
            oid="okx-trail-exit",
            cid="tr-exit",
            status="filled",
            amount=Decimal("0.1"),
            filled=Decimal("0.1"),
            avg_price=Decimal("53900"),
            side=OrderSide.SELL,
        ),
    ]
    trail_rule = await mgr.attach_rule(
        adapter=trail_adapter,
        policy=policy,
        account=acct,
        tenant_id="t-1",
        user_id="u-1",
        bot_id="b-1",
        credential_id="c-1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="SOL/USDT:USDT",
        position_side=OrderSide.BUY,
        quantity=Decimal("0.1"),
        kind=ConditionalKind.TRAILING_STOP,
        trigger_price=Decimal("49000"),
        trailing_callback_pct=Decimal("2"),
        initial_mark_price=Decimal("50000"),
    )
    # 价格涨到 55000 -> 移动止损上移到 55000 * 0.98 = 53900 并 amend 原生单
    await mgr.on_market_price(
        symbol="SOL/USDT:USDT",
        mark_price=Decimal("55000"),
        adapter=trail_adapter,
        policy=policy,
        account=acct,
    )
    assert trail_rule.trigger_price == Decimal("53900.00")
    assert trail_adapter.amend_order.call_count == 1
    # 价格微回落到 54200 -> 移动止损不下移（棘轮锁利润）
    await mgr.on_market_price(
        symbol="SOL/USDT:USDT",
        mark_price=Decimal("54200"),
        adapter=trail_adapter,
        policy=policy,
        account=acct,
    )
    assert trail_rule.trigger_price == Decimal("53900.00")
    # 价格跌破 53900 -> 撤销旧原生单并立即提交保护平仓单
    trail_fired = await mgr.on_market_price(
        symbol="SOL/USDT:USDT",
        mark_price=Decimal("53850"),
        adapter=trail_adapter,
        policy=policy,
        account=acct,
    )
    assert len(trail_fired) == 1
    assert trail_adapter.cancel_order.call_count == 1
    assert trail_fired[0].triggered_oms_order is not None
    assert await mgr.cancel_rule(okx_rule.rule_id, adapter=okx_adapter) is True


async def test_oms_partial_fill_and_cancel_race_condition() -> None:
    """竞态验证：部分成交后并发撤单/终态回报，已成交量保留且收敛为 CANCELED。"""
    shield = _shield()
    policy = RiskPolicy.from_mode(TradingMode.STEADY, allowed_strategies=("ema_trend",))
    acct = _healthy_acct()
    oms = OrderManager(shield=shield)

    intent = _intent(
        cid="race-partial-cancel-1",
        quantity=Decimal("0.5"),
        price=Decimal("50000"),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
    )
    risk = shield.evaluate(intent, policy=policy, account=acct)
    assert risk.token is not None

    mock_adapter = AsyncMock()
    mock_adapter.exchange = "okx"
    mock_adapter.create_order.return_value = _order_info(
        oid="ex-race-1", cid="race-partial-cancel-1", status="open", amount=Decimal("0.5")
    )
    rec = await oms.submit_idempotent(intent, risk_token=risk.token, adapter=mock_adapter)
    assert rec.status == OmsOrderStatus.NEW

    # 1. 收到 WS 部分成交 0.2 BTC
    await oms.ingest_ws_fill(
        FillEvent(
            trade_id="tr-race-1",
            order_id="ex-race-1",
            client_order_id="race-partial-cancel-1",
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            price=Decimal("49950"),
            amount=Decimal("0.2"),
            fee=Decimal("0.2"),
            fee_currency="USDT",
            realized_pnl=ZERO,
            ts_ms=1765600001000,
        )
    )
    assert rec.status == OmsOrderStatus.PARTIALLY_FILLED
    assert rec.filled == Decimal("0.2")
    assert rec.remaining == Decimal("0.3")

    # 2. 撤单请求刚落地时收到交易所已撤销回报，且带回同批 0.2 已成交
    await oms.ingest_ws_order_update(
        OrderUpdateEvent(
            order_id="ex-race-1",
            client_order_id="race-partial-cancel-1",
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            order_type="limit",
            status="canceled",
            amount=Decimal("0.5"),
            filled=Decimal("0.2"),
            average_price=Decimal("49950"),
            ts_ms=1765600002000,
        )
    )
    assert rec.status == OmsOrderStatus.CANCELED
    assert rec.filled == Decimal("0.2")
    assert rec.remaining == Decimal("0.3")

    # 3. 迟到的新挂单/部分成交乱序回报不能逆转 CANCELED 终态
    await oms.ingest_ws_order_update(
        OrderUpdateEvent(
            order_id="ex-race-1",
            client_order_id="race-partial-cancel-1",
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            order_type="limit",
            status="open",
            amount=Decimal("0.5"),
            filled=Decimal("0.1"),
            average_price=Decimal("49950"),
            ts_ms=1765600000500,
        )
    )
    assert rec.status == OmsOrderStatus.CANCELED
    assert rec.filled == Decimal("0.2")
