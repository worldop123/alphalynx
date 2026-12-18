"""智能盘口定价与超时追价器回归测试（覆盖现货/合约/期权及防买高卖低钳位）。"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType, OrderSide, OrderType, TradingMode

from alphalynx_engine.core.events import OrderBookEvent
from alphalynx_engine.core.execution_gateway import BotExecutionGateway
from alphalynx_engine.core.pnl_tracker import BotPnlTracker
from alphalynx_engine.core.runner import BotInstanceRuntime, BotWorkerManager
from alphalynx_engine.core.strategy import CoreStrategyContext
from alphalynx_engine.exchanges.types import OrderInfo
from alphalynx_engine.execution.smart_pricing import compute_smart_order_pricing
from alphalynx_engine.risk.models import OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_engine.strategies.ai_autopilot import AiAutopilotTraderStrategy


def _make_intent(
    *,
    market_type: MarketType = MarketType.SPOT,
    side: OrderSide = OrderSide.BUY,
    order_type: OrderType = OrderType.MARKET,
    qty: Decimal = Decimal("1"),
    price: Decimal | None = Decimal("100"),
    ref_px: Decimal = Decimal("100"),
    reduce_only: bool = False,
    metadata: dict | None = None,
) -> OrderIntent:
    return OrderIntent(
        intent_id=uuid.uuid4().hex,
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        bot_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=market_type,
        symbol="ETH/USDT" if market_type == MarketType.SPOT else "ETH/USDT:USDT",
        side=side,
        order_type=order_type,
        quantity=qty,
        price=price,
        reference_price=ref_px,
        stop_loss_price=ref_px * (Decimal("0.98") if side == OrderSide.BUY else Decimal("1.02")),
        reduce_only=reduce_only,
        leverage=Decimal("1") if market_type == MarketType.SPOT else Decimal("3"),
        metadata=metadata or {},
    )


def test_spot_wide_spread_converts_market_to_maker_limit_and_emergency_stays_market() -> None:
    ob = OrderBookEvent(
        exchange="okx",
        symbol="ETH/USDT",
        bids=((Decimal("100.00"), Decimal("5")),),
        asks=((Decimal("100.20"), Decimal("5")),),  # 20 bps spread
        ts_ms=1000,
    )
    buy_intent = _make_intent(market_type=MarketType.SPOT, side=OrderSide.BUY, order_type=OrderType.MARKET)
    dec = compute_smart_order_pricing(buy_intent, orderbook=ob, tick_size=Decimal("0.01"))
    assert dec.adjusted is True
    assert dec.order_type == OrderType.LIMIT
    assert dec.price == Decimal("100.01")  # buy at best_bid + 1 tick instead of paying 100.20

    sell_intent = _make_intent(market_type=MarketType.SPOT, side=OrderSide.SELL, order_type=OrderType.MARKET)
    dec_sell = compute_smart_order_pricing(sell_intent, orderbook=ob, tick_size=Decimal("0.01"))
    assert dec_sell.adjusted is True
    assert dec_sell.order_type == OrderType.LIMIT
    assert dec_sell.price == Decimal("100.19")  # sell at best_ask - 1 tick instead of hitting 100.00

    # Emergency stop-loss close must stay MARKET
    urgent_close = _make_intent(
        market_type=MarketType.LINEAR_PERP,
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        reduce_only=True,
        metadata={"reason": "触发多单实时止损", "urgent": True},
    )
    dec_urg = compute_smart_order_pricing(urgent_close, orderbook=ob, tick_size=Decimal("0.01"))
    assert dec_urg.order_type == OrderType.MARKET


def test_limit_and_post_only_clamped_against_overpaying_and_51006() -> None:
    ob = OrderBookEvent(
        exchange="okx",
        symbol="ETH/USDT:USDT",
        bids=((Decimal("1500.00"), Decimal("10")),),
        asks=((Decimal("1500.10"), Decimal("10")),),
        ts_ms=1000,
    )
    # Strategy accidentally quotes far above best_ask -> clamped safely near BBO
    overbid = _make_intent(
        market_type=MarketType.LINEAR_PERP,
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        price=Decimal("1560.00"),
        ref_px=Decimal("1560.00"),
    )
    dec = compute_smart_order_pricing(overbid, orderbook=ob, tick_size=Decimal("0.01"))
    assert dec.adjusted is True
    assert dec.price <= Decimal("1504.60")

    # Post-only ask quoted below best_bid would cross -> clamped above best_bid
    cross_post_only = _make_intent(
        market_type=MarketType.LINEAR_PERP,
        side=OrderSide.SELL,
        order_type=OrderType.POST_ONLY,
        price=Decimal("1499.00"),
        ref_px=Decimal("1500.05"),
    )
    dec_po = compute_smart_order_pricing(cross_post_only, orderbook=ob, tick_size=Decimal("0.01"))
    assert dec_po.adjusted is True
    assert dec_po.order_type == OrderType.POST_ONLY
    assert dec_po.price >= Decimal("1500.01")


def test_options_never_blind_market_and_progressive_chase() -> None:
    ob = OrderBookEvent(
        exchange="okx",
        symbol="BTC-260626-50000-C",
        bids=((Decimal("0.0500"), Decimal("2")),),
        asks=((Decimal("0.0600"), Decimal("2")),),  # wide options spread
        ts_ms=1000,
    )
    opt_buy = _make_intent(
        market_type=MarketType.OPTION,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        ref_px=Decimal("0.0550"),
    )
    d0 = compute_smart_order_pricing(opt_buy, orderbook=ob, tick_size=Decimal("0.0005"), chase_attempt=0)
    d1 = compute_smart_order_pricing(opt_buy, orderbook=ob, tick_size=Decimal("0.0005"), chase_attempt=1)
    d2 = compute_smart_order_pricing(opt_buy, orderbook=ob, tick_size=Decimal("0.0005"), chase_attempt=2)
    assert d0.order_type == OrderType.LIMIT and d0.price == Decimal("0.055")
    assert d1.order_type == OrderType.LIMIT and d1.price == Decimal("0.0575")
    assert d2.order_type == OrderType.LIMIT and d2.price == Decimal("0.06")


@pytest.mark.asyncio
async def test_stale_resting_order_is_cancelled_and_repriced() -> None:
    cancelled_ids: list[str] = []
    created_requests: list[object] = []

    class _FakeAdapter:
        async def cancel_order(self, order_id: str, symbol: str, *, client_order_id=None):  # noqa: ANN001, ANN202
            cancelled_ids.append(order_id)
            return None

        async def fetch_orderbook(self, symbol: str, limit: int = 5):  # noqa: ANN202
            return SimpleNamespace(
                bids=[SimpleNamespace(price=Decimal("100.00"), amount=Decimal("5"))],
                asks=[SimpleNamespace(price=Decimal("100.02"), amount=Decimal("5"))],
            )

        async def load_markets(self):  # noqa: ANN202
            return {
                "SOL/USDT:USDT": SimpleNamespace(
                    contract_size=Decimal("1"),
                    price_tick=Decimal("0.01"),
                )
            }

        async def create_order(self, req):  # noqa: ANN001, ANN202
            created_requests.append(req)
            now = datetime.now(UTC)
            return OrderInfo(
                order_id="chase-ord-2",
                client_order_id=req.client_order_id,
                symbol=req.symbol,
                side=req.side,
                order_type="limit",
                status="open",
                amount=req.amount,
                filled=Decimal("0"),
                remaining=req.amount,
                price=req.price,
                average_price=None,
                stop_price=None,
                created_at=now,
                updated_at=now,
                raw={},
            )

    bot_id = uuid.uuid4()
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    acc_id = uuid.uuid4()
    bot = SimpleNamespace(
        id=bot_id,
        tenant_id=tenant_id,
        user_id=user_id,
        exchange_account_id=acc_id,
        exchange="okx",
        environment="demo",
        market_type="linear_perp",
        symbol="SOL/USDT:USDT",
        strategy_code="ai_autopilot_trader",
        strategy_params={"stop_loss_pct": "2.0"},
        allocated_equity_usdt=Decimal("100"),
        status="running",
    )
    adapter = _FakeAdapter()
    pol = RiskPolicy.from_mode(TradingMode.BALANCED, allowed_strategies=("ai_autopilot_trader",))
    gw = BotExecutionGateway(
        shield=LynxShield(signing_secret="test-smart-chase-secret-32bytes-ok"),
        policy=pol,
        environment=AccountEnvironment.DEMO,
        adapter=adapter,  # type: ignore[arg-type]
    )
    ctx = CoreStrategyContext(
        bot_id=str(bot_id),
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        credential_id=str(acc_id),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbols=["SOL/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("100"),
        leverage=Decimal("3"),
    )
    rt = BotInstanceRuntime(
        bot=bot,  # type: ignore[arg-type]
        strategy=AiAutopilotTraderStrategy(),
        ctx=ctx,
        gateway=gw,
        pnl_tracker=BotPnlTracker(
            bot_id=bot_id,
            tenant_id=tenant_id,
            user_id=user_id,
            exchange="okx",
            env="demo",
            allocated_capital=Decimal("100"),
        ),
        policy=pol,
        environment=AccountEnvironment.DEMO,
        adapter=adapter,  # type: ignore[arg-type]
    )
    mgr = BotWorkerManager(worker_id="w-test", redis_client=None, session_factory=None)  # type: ignore[arg-type]

    stale_time = datetime.now(UTC) - timedelta(seconds=75)
    stale_ord = OrderInfo(
        order_id="stuck-ord-1",
        client_order_id="ALXstuck123",
        symbol="SOL/USDT:USDT",
        side=OrderSide.BUY,
        order_type="limit",
        status="open",
        amount=Decimal("0.5"),
        filled=Decimal("0"),
        remaining=Decimal("0.5"),
        price=Decimal("98.00"),
        average_price=None,
        stop_price=None,
        created_at=stale_time,
        updated_at=stale_time,
        raw={},
    )
    chased = await mgr._chase_stale_bot_orders(rt, [stale_ord])  # noqa: SLF001
    assert chased == 1
    assert cancelled_ids == ["stuck-ord-1"]
    assert len(created_requests) == 1
    # Chase #1 places aggressive limit at best_ask - tick (100.01) or best_ask (100.02), never stale 98.00
    assert created_requests[0].price >= Decimal("100.00")


@pytest.mark.asyncio
async def test_cancel_all_only_cancels_bot_orders_preserving_manual_orders() -> None:
    cancelled: list[str] = []
    bot_id = str(uuid.uuid4())
    bot_prefix = "".join(ch for ch in bot_id if ch.isalnum())[:10]
    now = datetime.now(UTC)

    class _MockBookAdapter:
        async def fetch_open_orders(self, symbol=None):  # noqa: ANN001, ANN202
            return [
                OrderInfo(
                    order_id="bot-ord-1",
                    client_order_id=f"ALX{bot_prefix}abc",
                    symbol="BTC/USDT:USDT",
                    side=OrderSide.BUY,
                    order_type="limit",
                    status="open",
                    amount=Decimal("0.1"),
                    filled=Decimal("0"),
                    remaining=Decimal("0.1"),
                    price=Decimal("45000"),
                    average_price=None,
                    stop_price=None,
                    created_at=now,
                    updated_at=now,
                    raw={},
                ),
                OrderInfo(
                    order_id="user-manual-ord-99",
                    client_order_id="okx_app_manual_1",
                    symbol="BTC/USDT:USDT",
                    side=OrderSide.BUY,
                    order_type="limit",
                    status="open",
                    amount=Decimal("0.5"),
                    filled=Decimal("0"),
                    remaining=Decimal("0.5"),
                    price=Decimal("44000"),
                    average_price=None,
                    stop_price=None,
                    created_at=now,
                    updated_at=now,
                    raw={},
                ),
            ]

        async def cancel_order(self, order_id: str, symbol: str, *, client_order_id=None):  # noqa: ANN001, ANN202
            cancelled.append(order_id)
            return None

        async def cancel_all(self, symbol=None):  # noqa: ANN001, ANN202
            raise AssertionError("cancel_all must NOT be called blindly when bot_id is set")

    pol = RiskPolicy.from_mode(TradingMode.STEADY, allowed_strategies=("ai_autopilot_trader",))
    gw = BotExecutionGateway(
        shield=LynxShield(signing_secret="test-isolate-secret-32bytes-valid"),
        policy=pol,
        environment=AccountEnvironment.LIVE,
        adapter=_MockBookAdapter(),  # type: ignore[arg-type]
        bot_id=bot_id,
    )
    await gw.cancel_all("BTC/USDT:USDT")
    assert cancelled == ["bot-ord-1"]


@pytest.mark.asyncio
async def test_reduce_only_never_closes_beyond_bot_own_position() -> None:
    bot_id = uuid.uuid4()
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    acc_id = uuid.uuid4()
    bot = SimpleNamespace(
        id=bot_id,
        tenant_id=tenant_id,
        user_id=user_id,
        exchange_account_id=acc_id,
        exchange="okx",
        environment="live",
        market_type="linear_perp",
        symbol="BTC/USDT:USDT",
        strategy_code="ai_autopilot_trader",
        strategy_params={},
        allocated_equity_usdt=Decimal("100"),
        status="running",
    )
    pol = RiskPolicy.from_mode(TradingMode.STEADY, allowed_strategies=("ai_autopilot_trader",))
    gw = BotExecutionGateway(
        shield=LynxShield(signing_secret="test-reduce-guard-32bytes-valid!"),
        policy=pol,
        environment=AccountEnvironment.LIVE,
        bot_id=str(bot_id),
    )
    ctx = CoreStrategyContext(
        bot_id=str(bot_id),
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        credential_id=str(acc_id),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=MarketType.LINEAR_PERP,
        symbols=["BTC/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("100"),
        leverage=Decimal("3"),
    )
    rt = BotInstanceRuntime(
        bot=bot,  # type: ignore[arg-type]
        strategy=AiAutopilotTraderStrategy(),
        ctx=ctx,
        gateway=gw,
        pnl_tracker=BotPnlTracker(
            bot_id=bot_id,
            tenant_id=tenant_id,
            user_id=user_id,
            exchange="okx",
            env="live",
            allocated_capital=Decimal("100"),
        ),
        policy=pol,
        environment=AccountEnvironment.LIVE,
    )
    # Bot owns 0 BTC (user might have manual BTC position on exchange) -> must reject cleanly
    intent = _make_intent(
        market_type=MarketType.LINEAR_PERP,
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        qty=Decimal("0.2"),
        price=Decimal("45000"),
        ref_px=Decimal("45000"),
        reduce_only=True,
    )
    out = await rt.handle_submitted_intent(intent)
    assert out.approved is False
    assert out.risk_result.rule_code == "BOT_ALREADY_FLAT"


@pytest.mark.asyncio
async def test_ccxt_adapter_fetch_order_book_and_max_3_entry_chases() -> None:
    """真实 CcxtAdapter 只有 fetch_order_book + tick_size：追价必须拿新盘口且入场最多追3次。"""
    cancelled_ids: list[str] = []
    created_requests: list[object] = []

    class _RealShapedAdapter:
        async def cancel_order(self, order_id: str, symbol: str, *, client_order_id=None):  # noqa: ANN001, ANN202
            cancelled_ids.append(order_id)
            return None

        async def fetch_order_book(self, symbol: str, *, limit: int = 20):  # noqa: ANN001, ANN202
            return SimpleNamespace(
                bids=[SimpleNamespace(price=Decimal("0.7605"), amount=Decimal("1000"))],
                asks=[SimpleNamespace(price=Decimal("0.7606"), amount=Decimal("1000"))],
            )

        async def load_markets(self):  # noqa: ANN202
            return {
                "XRP/USDT:USDT": SimpleNamespace(
                    contract_size=Decimal("1"),
                    tick_size=Decimal("0.0001"),
                )
            }

        async def create_order(self, req):  # noqa: ANN001, ANN202
            created_requests.append(req)
            now = datetime.now(UTC)
            return OrderInfo(
                order_id=f"chase-{len(created_requests)}",
                client_order_id=req.client_order_id,
                symbol=req.symbol,
                side=req.side,
                order_type="limit",
                status="open",
                amount=req.amount,
                filled=Decimal("0"),
                remaining=req.amount,
                price=req.price,
                average_price=None,
                stop_price=None,
                created_at=now,
                updated_at=now,
                raw={},
            )

    bot_id = uuid.uuid4()
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    acc_id = uuid.uuid4()
    bot = SimpleNamespace(
        id=bot_id,
        tenant_id=tenant_id,
        user_id=user_id,
        exchange_account_id=acc_id,
        exchange="okx",
        environment="live",
        market_type="linear_perp",
        symbol="XRP/USDT:USDT",
        strategy_code="ai_autopilot_trader",
        strategy_params={"stop_loss_pct": "1.5"},
        allocated_equity_usdt=Decimal("10"),
        status="running",
    )
    adapter = _RealShapedAdapter()
    pol = RiskPolicy.from_mode(TradingMode.AGGRESSIVE, allowed_strategies=("ai_autopilot_trader",), max_leverage=Decimal("15"))
    gw = BotExecutionGateway(
        shield=LynxShield(signing_secret="test-real-shaped-chase-32bytes!"),
        policy=pol,
        environment=AccountEnvironment.LIVE,
        adapter=adapter,  # type: ignore[arg-type]
        bot_id=str(bot_id),
    )
    ctx = CoreStrategyContext(
        bot_id=str(bot_id),
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        credential_id=str(acc_id),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=MarketType.LINEAR_PERP,
        symbols=["XRP/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("10"),
        leverage=Decimal("8"),
    )
    rt = BotInstanceRuntime(
        bot=bot,  # type: ignore[arg-type]
        strategy=AiAutopilotTraderStrategy(),
        ctx=ctx,
        gateway=gw,
        pnl_tracker=BotPnlTracker(
            bot_id=bot_id,
            tenant_id=tenant_id,
            user_id=user_id,
            exchange="okx",
            env="live",
            allocated_capital=Decimal("10"),
        ),
        policy=pol,
        environment=AccountEnvironment.LIVE,
        adapter=adapter,  # type: ignore[arg-type]
    )
    mgr = BotWorkerManager(
        worker_id="w-chase-2",
        redis_client=SimpleNamespace(),  # type: ignore[arg-type]
        session_factory=None,
        decryptor=SimpleNamespace(),  # type: ignore[arg-type]
        shield=LynxShield(signing_secret="test-mgr-chase-32bytes-secret!"),
    )
    stale_time = datetime.now(UTC) - timedelta(seconds=60)
    eo = SimpleNamespace(
        order_id="old-xrp-1",
        client_order_id="ALX-xrp-1",
        symbol="XRP/USDT:USDT",
        side=OrderSide.SELL,
        order_type="post_only",
        amount=Decimal("15"),
        filled=Decimal("0"),
        remaining=Decimal("15"),
        price=Decimal("0.7727"),
        reduce_only=False,
        created_at=stale_time,
    )
    # Chase 1 -> must reprice down from 0.7727 to 0.7605 (real best_bid) instead of staying stuck at 0.7727
    chased = await mgr._chase_stale_bot_orders(rt, [eo])  # noqa: SLF001
    assert chased == 1
    assert len(created_requests) == 1
    assert Decimal(str(getattr(created_requests[0], "price"))) == Decimal("0.7605")

    # Chase 4 -> exceeds max 3 entry chases, must cancel and NOT re-hang
    rt._order_chase_counts["XRP/USDT:USDT"] = 3  # noqa: SLF001
    chased_4 = await mgr._chase_stale_bot_orders(rt, [eo])  # noqa: SLF001
    assert chased_4 == 1
    assert len(created_requests) == 1  # No new order placed!

    # 开启防追高杀跌偏移上限 max_entry_chase_drift_pct=0.25 时，行情已下跌 -1.5% 的卖单直接撤单放弃，绝不杀跌开空
    rt.bot.strategy_params = {"stop_loss_pct": "2.8", "max_entry_chase_drift_pct": "0.25"}
    rt._order_chase_counts.clear()  # noqa: SLF001
    cancelled_before = len(cancelled_ids)
    chased_guard = await mgr._chase_stale_bot_orders(rt, [eo])  # noqa: SLF001
    assert chased_guard == 1
    assert len(cancelled_ids) == cancelled_before + 1
    assert len(created_requests) == 1  # 严禁在杀跌地板价重挂新卖单!

