"""tests/test_risk_shield_and_execution.py — Lynx Shield 风控、防自成交、执行路由与影子撮合测试。"""

from dataclasses import replace
from decimal import Decimal

import pytest
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.execution.router import ExecutionRouter
from alphalynx_engine.execution.shadow import ShadowMatchingEngine
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    OrderIntent,
    RestingOrderRef,
    RiskPolicy,
)
from alphalynx_engine.risk.shield import LynxShield, RiskTokenVerificationError
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderStatus,
    OrderType,
    RiskDecision,
    TradingMode,
)
from alphalynx_shared.types import ONE


def _make_intent(
    *,
    quantity: Decimal = Decimal("0.01"),
    price: Decimal | None = Decimal("90000"),
    reference_price: Decimal = Decimal("90000"),
    leverage: Decimal = ONE,
    side: OrderSide = OrderSide.BUY,
    order_type: OrderType = OrderType.LIMIT,
    stop_loss_price: Decimal | None = None,
    reduce_only: bool = False,
    strategy_code: str = "trend_ema",
    environment: AccountEnvironment = AccountEnvironment.SHADOW,
) -> OrderIntent:
    return OrderIntent(
        intent_id="intent-001",
        tenant_id="t-1",
        user_id="u-1",
        bot_id="b-1",
        credential_id="c-1",
        exchange=ExchangeId.OKX,
        environment=environment,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        side=side,
        order_type=order_type,
        quantity=quantity,
        price=price,
        reference_price=reference_price,
        leverage=leverage,
        stop_loss_price=stop_loss_price,
        reduce_only=reduce_only,
        strategy_code=strategy_code,
    )


def test_risk_policy_never_allows_disabling_circuit_breakers() -> None:
    with pytest.raises(ValueError, match="不可关闭"):
        RiskPolicy(
            mode=TradingMode.CUSTOM,
            max_leverage=Decimal("3"),
            risk_per_trade_pct=Decimal("1.5"),
            daily_loss_limit_pct=Decimal("3"),
            max_drawdown_limit_pct=Decimal("12"),
            is_circuit_breaker_enabled=False,
        )

    with pytest.raises(ValueError, match="必须大于 0"):
        RiskPolicy(
            mode=TradingMode.AI_MANAGED,
            max_leverage=Decimal("3"),
            risk_per_trade_pct=Decimal("1.5"),
            daily_loss_limit_pct=Decimal("0"),
            max_drawdown_limit_pct=Decimal("10"),
        )


def test_lynx_shield_enforces_modes_circuit_breakers_and_self_trade_prevention() -> None:
    shield = LynxShield(signing_secret="shield-signing-secret-at-least-32-bytes")
    steady = RiskPolicy.from_mode(TradingMode.STEADY, allowed_strategies=("trend_ema",))
    healthy_acct = AccountRiskSnapshot(
        current_equity_usdt=Decimal("10000"),
        peak_equity_usdt=Decimal("10000"),
        daily_start_equity_usdt=Decimal("10000"),
        daily_pnl_usdt=Decimal("0"),
    )

    # 1. 合法稳健模式订单通过（90000 * 0.001 = 90U <= 10000 * 1.5% = 150U）
    ok_res = shield.evaluate(
        _make_intent(quantity=Decimal("0.001"), leverage=Decimal("3")),
        policy=steady,
        account=healthy_acct,
    )
    assert ok_res.approved is True
    assert ok_res.token is not None

    # 2. 超出杠杆上限 -> 拒绝
    high_lev = shield.evaluate(
        _make_intent(quantity=Decimal("0.001"), leverage=Decimal("5")),
        policy=steady,
        account=healthy_acct,
    )
    assert high_lev.decision == RiskDecision.REJECTED
    assert high_lev.rule_code == "MAX_LEVERAGE_EXCEEDED"

    # 3. 超出单笔风险比例 -> 拒绝（90000 * 0.01 / 1 = 900U > 150U）
    high_risk = shield.evaluate(
        _make_intent(quantity=Decimal("0.01")),
        policy=steady,
        account=healthy_acct,
    )
    assert high_risk.decision == RiskDecision.REJECTED
    assert high_risk.rule_code == "SINGLE_TRADE_RISK_EXCEEDED"

    # 4. 日亏损熔断 -> 拒绝开仓但允许 reduce_only 平仓
    daily_broken_acct = AccountRiskSnapshot(
        current_equity_usdt=Decimal("9650"),
        peak_equity_usdt=Decimal("10000"),
        daily_start_equity_usdt=Decimal("10000"),
        daily_pnl_usdt=Decimal("-350"),  # 亏损 3.5% >= 3%
    )
    cb_open = shield.evaluate(
        _make_intent(quantity=Decimal("0.001")),
        policy=steady,
        account=daily_broken_acct,
    )
    assert cb_open.decision == RiskDecision.CIRCUIT_BREAK
    assert cb_open.rule_code == "DAILY_LOSS_CIRCUIT_BREAKER"

    cb_close = shield.evaluate(
        _make_intent(quantity=Decimal("0.001"), side=OrderSide.SELL, reduce_only=True),
        policy=steady,
        account=daily_broken_acct,
    )
    assert cb_close.approved is True

    # 5. 总回撤熔断
    dd_acct = AccountRiskSnapshot(
        current_equity_usdt=Decimal("8700"),
        peak_equity_usdt=Decimal("10000"),  # 回撤 13% >= 12%
        daily_start_equity_usdt=Decimal("8800"),
        daily_pnl_usdt=Decimal("-100"),
    )
    dd_res = shield.evaluate(
        _make_intent(quantity=Decimal("0.001")),
        policy=steady,
        account=dd_acct,
    )
    assert dd_res.decision == RiskDecision.CIRCUIT_BREAK
    assert dd_res.rule_code == "MAX_DRAWDOWN_CIRCUIT_BREAKER"

    # 6. 极限模式硬校验：<= 200U 且签署风险告知书
    extreme_unack = RiskPolicy.from_mode(TradingMode.EXTREME)
    assert (
        shield.evaluate(
            _make_intent(quantity=Decimal("0.0001"), leverage=Decimal("20")),
            policy=extreme_unack,
            account=AccountRiskSnapshot(
                Decimal("150"), Decimal("150"), Decimal("150"), Decimal("0")
            ),
        ).rule_code
        == "EXTREME_MODE_NOT_ACKNOWLEDGED"
    )
    extreme_ok = RiskPolicy.from_mode(
        TradingMode.EXTREME, extreme_mode_enabled=True, extreme_risk_acknowledged=True
    )
    assert (
        shield.evaluate(
            _make_intent(quantity=Decimal("0.0001"), leverage=Decimal("20")),
            policy=extreme_ok,
            account=AccountRiskSnapshot(
                Decimal("250"), Decimal("250"), Decimal("250"), Decimal("0")
            ),
        ).rule_code
        == "EXTREME_EQUITY_EXCEEDED"
    )
    assert (
        shield.evaluate(
            _make_intent(quantity=Decimal("0.001"), leverage=Decimal("20")),
            policy=extreme_ok,
            account=AccountRiskSnapshot(
                Decimal("180"), Decimal("180"), Decimal("180"), Decimal("0")
            ),
        ).approved
        is True
    )

    # 7. 反自成交 / 对敲拦截
    resting = (
        RestingOrderRef(
            order_id="rest-1",
            credential_id="c-1",
            symbol="BTC/USDT:USDT",
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            price=Decimal("89950"),
        ),
    )
    wash = shield.evaluate(
        _make_intent(quantity=Decimal("0.001"), price=Decimal("90000"), side=OrderSide.BUY),
        policy=steady,
        account=healthy_acct,
        resting_orders=resting,
    )
    assert wash.decision == RiskDecision.REJECTED
    assert wash.rule_code == "SELF_TRADE_PREVENTED"


async def test_execution_router_cannot_bypass_risk_shield_and_shadow_matches() -> None:
    shield = LynxShield(signing_secret="shield-signing-secret-at-least-32-bytes")
    shadow = ShadowMatchingEngine(initial_capital_usdt=Decimal("10000"))
    router = ExecutionRouter(shield=shield, shadow_engine=shadow)

    policy = RiskPolicy.from_mode(TradingMode.BALANCED, allowed_strategies=("trend_ema",))
    intent = _make_intent(
        quantity=Decimal("0.01"),
        price=None,
        order_type=OrderType.MARKET,
        leverage=Decimal("5"),
    )

    # 无风控令牌强行调用执行层 -> 必须抛出 RiskTokenVerificationError
    with pytest.raises(RiskTokenVerificationError):
        await router.execute(intent, risk_token=None)

    res = shield.evaluate(
        intent,
        policy=policy,
        account=shadow.to_risk_snapshot({"BTC/USDT:USDT": Decimal("90000")}),
    )
    assert res.approved is True and res.token is not None

    # 篡改令牌 -> 必须拒绝
    tampered = replace(res.token, quantity=Decimal("99"))
    with pytest.raises(RiskTokenVerificationError):
        await router.execute(intent, risk_token=tampered)

    # 合法令牌 -> 影子盘撮合成交
    exec_res = await router.execute(
        intent,
        risk_token=res.token,
        shadow_bid=Decimal("89990"),
        shadow_ask=Decimal("90000"),
    )
    assert exec_res.is_simulated is True
    assert exec_res.status == OrderStatus.FILLED
    assert shadow.positions["BTC/USDT:USDT"].quantity == Decimal("0.01")

    # 挂限价卖单，在下一根 K 线触及后撮合平仓并核算已实现盈亏
    sell_intent = _make_intent(
        side=OrderSide.SELL,
        order_type=OrderType.LIMIT,
        quantity=Decimal("0.01"),
        price=Decimal("92000"),
        reduce_only=True,
    )
    sell_risk = shield.evaluate(
        sell_intent,
        policy=policy,
        account=shadow.to_risk_snapshot({"BTC/USDT:USDT": Decimal("90500")}),
    )
    sell_exec = await router.execute(
        sell_intent,
        risk_token=sell_risk.token,
        shadow_bid=Decimal("90500"),
        shadow_ask=Decimal("90510"),
    )
    assert sell_exec.status == OrderStatus.OPEN

    bar = NormalizedKline(
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        timeframe="1h",
        open_time_ms=1765640000000,
        open=Decimal("90500"),
        high=Decimal("92500"),
        low=Decimal("90400"),
        close=Decimal("92100"),
        volume=Decimal("100"),
        is_closed=True,
    )
    matched = shadow.on_kline_bar(bar)
    assert len(matched) == 1
    assert shadow.positions["BTC/USDT:USDT"].quantity == Decimal("0")
    assert shadow.realized_pnl_usdt > Decimal("15")
