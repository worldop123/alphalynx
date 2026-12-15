"""六层风控责任链、持仓守护任务与风控审计测试。"""

import asyncio
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

from alphalynx_engine.core.execution_gateway import BotExecutionGateway
from alphalynx_engine.exchange_adapters.models import NormalizedPosition
from alphalynx_engine.exchanges.types import OrderInfo, OrderRequest
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.risk import (
    AccountExposureState,
    AccountRiskSnapshot,
    BotRiskState,
    LynxShield,
    MarketSpecContext,
    MonitorCycleReport,
    MonitoredBotPortfolio,
    OrderIntent,
    PlatformRiskController,
    PositionRiskMonitor,
    RestingOrderRef,
    RiskAuditService,
    RiskEvaluationContext,
    RiskPolicy,
    RiskRuleConfig,
    load_risk_policy_from_db,
)
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import RiskEvent, Tenant, TradingModeConfig, User
from alphalynx_shared.enums import (
    TRADING_MODE_PRESETS,
    AccountEnvironment,
    CircuitBreakerAction,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
    TradingMode,
)
from alphalynx_shared.types import ONE, ZERO, utc_now
from sqlalchemy import select


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.streams: list[tuple[str, dict[str, Any]]] = []

    async def get(self, key: str) -> Any:
        return self.kv.get(key)

    async def set(self, key: str, val: Any, ex: int | None = None) -> bool:
        _ = ex
        self.kv[key] = val
        return True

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


def _intent(
    *,
    exchange: ExchangeId = ExchangeId.OKX,
    market_type: MarketType = MarketType.LINEAR_PERP,
    side: OrderSide = OrderSide.BUY,
    order_type: OrderType = OrderType.LIMIT,
    quantity: Decimal = Decimal("0.1"),
    price: Decimal | None = Decimal("50000"),
    reference_price: Decimal = Decimal("50000"),
    leverage: Decimal = Decimal("3"),
    stop_loss_price: Decimal | None = Decimal("49000"),
    reduce_only: bool = False,
    strategy_code: str = "ema_trend",
    user_id: str = "u-1",
    credential_id: str = "cred-1",
    bot_id: str = "bot-1",
    ai_assisted: bool = False,
) -> OrderIntent:
    return OrderIntent(
        intent_id=f"intent-{uuid.uuid4().hex[:8]}",
        tenant_id=str(uuid.uuid4()),
        user_id=user_id,
        bot_id=bot_id,
        credential_id=credential_id,
        exchange=exchange,
        environment=AccountEnvironment.DEMO,
        market_type=market_type,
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
        ai_assisted=ai_assisted,
    )


def _healthy_account(equity: str = "10000") -> AccountRiskSnapshot:
    eq = Decimal(equity)
    return AccountRiskSnapshot(
        current_equity_usdt=eq,
        peak_equity_usdt=eq,
        daily_start_equity_usdt=eq,
        daily_pnl_usdt=ZERO,
    )


def _shield() -> LynxShield:
    return LynxShield(signing_secret="alphalynx-risk-chain-test-secret-32b")


def test_order_level_rules_and_boundary_cases() -> None:
    shield = _shield()
    policy = RiskPolicy.from_mode(TradingMode.AGGRESSIVE)
    acct = _healthy_account("100000")

    # 1. 价格偏离防胖手指：边界 5.00% 通过，5.01% 拒绝
    cfg = RiskRuleConfig(max_price_deviation_pct=Decimal("5"), require_stop_loss=True)
    ctx_dev_ok = RiskEvaluationContext(
        market=MarketSpecContext(last_price=Decimal("50000")),
        config=cfg,
    )
    ok_boundary = shield.evaluate(
        _intent(price=Decimal("52500"), stop_loss_price=Decimal("49000"), quantity=Decimal("0.1")),
        policy=policy,
        account=acct,
        context=ctx_dev_ok,
    )
    assert ok_boundary.approved is True

    bad_fat_finger = shield.evaluate(
        _intent(price=Decimal("52505"), stop_loss_price=Decimal("49000"), quantity=Decimal("0.1")),
        policy=policy,
        account=acct,
        context=ctx_dev_ok,
    )
    assert bad_fat_finger.decision == RiskDecision.REJECTED
    assert bad_fat_finger.rule_code == "PRICE_DEVIATION_EXCEEDED"

    # 2. 单笔最大名义价值：超限时缩量 REDUCE，关闭缩量开关时 REJECT
    ctx_notional_reduce = RiskEvaluationContext(
        market=MarketSpecContext(last_price=Decimal("50000"), step_size=Decimal("0.01")),
        config=RiskRuleConfig(
            max_single_notional_usdt=Decimal("10000"),
            allow_quantity_reduction=True,
        ),
    )
    reduced = shield.evaluate(
        _intent(quantity=Decimal("0.5"), price=Decimal("50000"), stop_loss_price=Decimal("49500")),
        policy=policy,
        account=acct,
        context=ctx_notional_reduce,
    )
    assert reduced.approved is True
    assert reduced.was_reduced is True
    assert reduced.adjusted_intent is not None
    assert reduced.adjusted_intent.quantity == Decimal("0.20")
    assert reduced.token is not None
    assert reduced.token.quantity == Decimal("0.20")

    ctx_notional_reject = RiskEvaluationContext(
        market=MarketSpecContext(last_price=Decimal("50000")),
        config=RiskRuleConfig(
            max_single_notional_usdt=Decimal("10000"),
            allow_quantity_reduction=False,
        ),
    )
    rejected_notional = shield.evaluate(
        _intent(quantity=Decimal("0.5"), price=Decimal("50000"), stop_loss_price=Decimal("49500")),
        policy=policy,
        account=acct,
        context=ctx_notional_reject,
    )
    assert rejected_notional.decision == RiskDecision.REJECTED
    assert rejected_notional.rule_code == "MAX_SINGLE_NOTIONAL_EXCEEDED"

    # 3. 滑点上限：市价单卖一偏离 1.5% > 1.0% 拒绝
    ctx_slip = RiskEvaluationContext(
        market=MarketSpecContext(last_price=Decimal("50000"), best_ask=Decimal("50750")),
        config=RiskRuleConfig(max_slippage_pct=Decimal("1")),
    )
    slip_reject = shield.evaluate(
        _intent(
            order_type=OrderType.MARKET,
            price=None,
            reference_price=Decimal("50000"),
            quantity=Decimal("0.01"),
        ),
        policy=policy,
        account=acct,
        context=ctx_slip,
    )
    assert slip_reject.decision == RiskDecision.REJECTED
    assert slip_reject.rule_code == "SLIPPAGE_LIMIT_EXCEEDED"

    # 4. 精度对齐 & 最小数量 / 最小名义价值校验
    ctx_prec = RiskEvaluationContext(
        market=MarketSpecContext(
            last_price=Decimal("50000"),
            step_size=Decimal("0.01"),
            tick_size=Decimal("0.5"),
            min_amount=Decimal("0.01"),
            min_notional=Decimal("100"),
        ),
    )
    aligned = shield.evaluate(
        _intent(
            quantity=Decimal("0.029"),
            price=Decimal("50000.3"),
            stop_loss_price=Decimal("49000"),
        ),
        policy=policy,
        account=acct,
        context=ctx_prec,
    )
    assert aligned.approved is True and aligned.was_reduced is True
    assert aligned.adjusted_intent is not None
    assert aligned.adjusted_intent.quantity == Decimal("0.02")
    assert aligned.adjusted_intent.price == Decimal("50000.0")

    below_min = shield.evaluate(
        _intent(
            quantity=Decimal("0.001"),
            price=Decimal("50000"),
            stop_loss_price=Decimal("49000"),
        ),
        policy=policy,
        account=acct,
        context=ctx_prec,
    )
    assert below_min.decision == RiskDecision.REJECTED
    assert below_min.rule_code == "PRECISION_ROUNDED_TO_ZERO"

    below_notional = shield.evaluate(
        _intent(
            quantity=Decimal("0.01"),
            price=Decimal("5000"),
            reference_price=Decimal("5000"),
            stop_loss_price=Decimal("4900"),
        ),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(
            market=MarketSpecContext(
                last_price=Decimal("5000"),
                step_size=Decimal("0.01"),
                min_amount=Decimal("0.01"),
                min_notional=Decimal("100"),
            )
        ),
    )
    assert below_notional.decision == RiskDecision.REJECTED
    assert below_notional.rule_code == "BELOW_MIN_NOTIONAL"


def test_position_level_atr_stoploss_leverage_and_liquidation_distance() -> None:
    shield = _shield()
    policy = RiskPolicy.from_mode(TradingMode.AGGRESSIVE)
    acct = _healthy_account("50000")

    # 1. 开仓未传止损且无 ATR -> 拒绝
    no_sl = shield.evaluate(
        _intent(stop_loss_price=None, quantity=Decimal("0.05")),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(config=RiskRuleConfig(require_stop_loss=True)),
    )
    assert no_sl.decision == RiskDecision.REJECTED
    assert no_sl.rule_code == "MISSING_STOP_LOSS"

    # 2. 止损方向错误（多单止损 >= 入场价）-> 拒绝
    wrong_dir = shield.evaluate(
        _intent(side=OrderSide.BUY, price=Decimal("50000"), stop_loss_price=Decimal("50500")),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(config=RiskRuleConfig(require_stop_loss=True)),
    )
    assert wrong_dir.rule_code == "INVALID_STOP_LOSS_DIRECTION"

    # 3. 未传止损但有 ATR -> 系统自动按 2x ATR 补充止损并放行
    ctx_atr = RiskEvaluationContext(
        market=MarketSpecContext(
            last_price=Decimal("50000"),
            atr=Decimal("250"),
            tick_size=Decimal("0.1"),
        ),
        config=RiskRuleConfig(require_stop_loss=True, atr_stop_multiplier=Decimal("2")),
    )
    atr_filled = shield.evaluate(
        _intent(
            side=OrderSide.BUY,
            quantity=Decimal("0.1"),
            price=Decimal("50000"),
            stop_loss_price=None,
        ),
        policy=policy,
        account=acct,
        context=ctx_atr,
    )
    assert atr_filled.approved is True
    assert atr_filled.was_reduced is True
    assert atr_filled.adjusted_intent is not None
    assert atr_filled.adjusted_intent.stop_loss_price == Decimal("49500.0")

    # 4. 预估强平价距离过近（如 10x + mmr=0.005 => 强平距离 9.5% < 阈值 10%）-> 拒绝
    ctx_liq = RiskEvaluationContext(
        market=MarketSpecContext(last_price=Decimal("50000"), maint_margin_rate=Decimal("0.005")),
        config=RiskRuleConfig(min_liquidation_distance_pct=Decimal("10")),
    )
    too_close = shield.evaluate(
        _intent(quantity=Decimal("0.01"), leverage=Decimal("10"), stop_loss_price=Decimal("49500")),
        policy=policy,
        account=acct,
        context=ctx_liq,
    )
    assert too_close.decision == RiskDecision.REJECTED
    assert too_close.rule_code == "LIQUIDATION_DISTANCE_TOO_CLOSE"


def test_bot_and_account_cross_bot_exposure_rules() -> None:
    shield = _shield()
    policy = RiskPolicy.from_mode(TradingMode.AGGRESSIVE)
    acct = _healthy_account("100000")

    # 1. 最大持仓数限制
    res_max_pos = shield.evaluate(
        _intent(quantity=Decimal("0.05")),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(
            bot=BotRiskState(open_positions_count=2, open_position_symbols={"ETH/USDT:USDT": ONE}),
            config=RiskRuleConfig(max_open_positions=2),
        ),
    )
    assert res_max_pos.rule_code == "BOT_MAX_POSITIONS_EXCEEDED"

    # 2. 马丁加仓最大层数限制
    res_layers = shield.evaluate(
        _intent(side=OrderSide.BUY, quantity=Decimal("0.05")),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(
            bot=BotRiskState(
                open_positions_count=1,
                open_position_symbols={"BTC/USDT:USDT": Decimal("0.1")},
                add_layers_by_symbol={"BTC/USDT:USDT": 3},
            ),
            config=RiskRuleConfig(max_add_layers=3),
        ),
    )
    assert res_layers.rule_code == "BOT_MAX_ADD_LAYERS_EXCEEDED"

    # 3. 连续亏损 N 次触发拒绝并标记自动暂停机器人
    res_consec = shield.evaluate(
        _intent(quantity=Decimal("0.05")),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(
            bot=BotRiskState(consecutive_losses=4),
            config=RiskRuleConfig(max_consecutive_losses=4),
        ),
    )
    assert res_consec.decision == RiskDecision.REJECTED
    assert res_consec.rule_code == "BOT_CONSECUTIVE_LOSSES_PAUSED"
    assert res_consec.auto_pause_bot is True

    # 4. 单日最大交易次数
    res_daily = shield.evaluate(
        _intent(quantity=Decimal("0.05")),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(
            bot=BotRiskState(daily_trades_count=50),
            config=RiskRuleConfig(max_daily_trades=50),
        ),
    )
    assert res_daily.rule_code == "BOT_MAX_DAILY_TRADES_EXCEEDED"

    # 5. 同账户多机器人同币种合并敞口计算（bot-a 6000U + bot-b 3000U，上限 10000U -> 缩量 0.02）
    res_merged = shield.evaluate(
        _intent(quantity=Decimal("0.1"), price=Decimal("50000"), stop_loss_price=Decimal("49000")),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(
            exposure=AccountExposureState(
                total_exposure_usdt=Decimal("9000"),
                symbol_exposures_by_bot={
                    "bot-a": Decimal("6000"),
                    "bot-b": Decimal("3000"),
                },
            ),
            config=RiskRuleConfig(
                max_symbol_exposure_usdt=Decimal("10000"),
                max_total_exposure_usdt=Decimal("25000"),
                allow_quantity_reduction=True,
            ),
        ),
    )
    assert res_merged.approved is True and res_merged.was_reduced is True
    assert res_merged.adjusted_intent is not None
    assert res_merged.adjusted_intent.quantity == Decimal("0.02000000")

    # 若跨机器人合并敞口已无剩余额度 -> 直接拒绝
    res_merged_full = shield.evaluate(
        _intent(quantity=Decimal("0.1"), price=Decimal("50000"), stop_loss_price=Decimal("49000")),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(
            exposure=AccountExposureState(
                total_exposure_usdt=Decimal("10000"),
                symbol_exposures_by_bot={
                    "bot-a": Decimal("6000"),
                    "bot-b": Decimal("4000"),
                },
            ),
            config=RiskRuleConfig(max_symbol_exposure_usdt=Decimal("10000")),
        ),
    )
    assert res_merged_full.decision == RiskDecision.REJECTED
    assert res_merged_full.rule_code == "CROSS_BOT_SYMBOL_EXPOSURE_EXCEEDED"


async def test_platform_and_compliance_stp_rules_and_gateway_execution() -> None:
    redis = _FakeRedis()
    ctrl = PlatformRiskController(redis)  # type: ignore[arg-type]
    shield = LynxShield(
        signing_secret="alphalynx-risk-chain-test-secret-32b",
        platform_controller=ctrl,
    )
    policy = RiskPolicy.from_mode(TradingMode.AGGRESSIVE)
    acct = _healthy_account("50000")

    # 1. 全局紧急停止开关
    await ctrl.set_global_emergency_stop(True, reason="后台应急演练")
    res_estop = shield.evaluate(_intent(quantity=Decimal("0.05")), policy=policy, account=acct)
    assert res_estop.decision == RiskDecision.CIRCUIT_BREAK
    assert res_estop.rule_code == "PLATFORM_GLOBAL_EMERGENCY_STOP"
    await ctrl.set_global_emergency_stop(False)

    # 2. 交易所异常暂停
    await ctrl.set_exchange_paused("okx", True)
    res_ex = shield.evaluate(
        _intent(exchange=ExchangeId.OKX, quantity=Decimal("0.05")), policy=policy, account=acct
    )
    assert res_ex.rule_code == "PLATFORM_EXCHANGE_PAUSED"
    res_other_ex = shield.evaluate(
        _intent(exchange=ExchangeId.BINANCE, quantity=Decimal("0.05")),
        policy=policy,
        account=acct,
    )
    assert res_other_ex.approved is True
    assert res_other_ex.stp_params == {"selfTradePreventionMode": "EXPIRE_MAKER"}
    await ctrl.set_exchange_paused("okx", False)

    # 3. 极端行情熔断（BTC 5分钟下跌 -6%）：禁止开新仓，允许 reduce_only 平仓
    await ctrl.update_btc_5m_change(Decimal("-6"), threshold_pct=Decimal("5"))
    res_ext_open = shield.evaluate(_intent(quantity=Decimal("0.05")), policy=policy, account=acct)
    assert res_ext_open.decision == RiskDecision.CIRCUIT_BREAK
    assert res_ext_open.rule_code == "PLATFORM_EXTREME_MARKET_CIRCUIT_BREAK"

    res_ext_close = shield.evaluate(
        _intent(quantity=Decimal("0.05"), side=OrderSide.SELL, reduce_only=True),
        policy=policy,
        account=acct,
    )
    assert res_ext_close.approved is True
    await ctrl.update_btc_5m_change(Decimal("0"))

    # 4. 合规反自成交：同用户跨账户不同 credential_id 的反向穿价挂单也要拦截
    cross_orders = (
        RestingOrderRef(
            order_id="cross-sell-1",
            credential_id="cred-other",
            user_id="u-1",
            exchange=ExchangeId.OKX,
            bot_id="bot-other",
            symbol="BTC/USDT:USDT",
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            price=Decimal("49950"),
        ),
    )
    res_cross_wash = shield.evaluate(
        _intent(user_id="u-1", credential_id="cred-1", side=OrderSide.BUY, price=Decimal("50000")),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(cross_account_orders=cross_orders),
    )
    assert res_cross_wash.decision == RiskDecision.REJECTED
    assert res_cross_wash.rule_code == "SELF_TRADE_PREVENTED"

    # 5. Gateway 端到端链路：缩量后用修改后的数量 + STP 参数真实下单
    mock_adapter = AsyncMock()
    mock_adapter.create_order.return_value = OrderInfo(
        order_id="okx-stp-1",
        client_order_id="cli-1",
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        order_type="limit",
        status="open",
        amount=Decimal("0.10"),
        filled=ZERO,
        remaining=Decimal("0.10"),
        price=Decimal("50000"),
        average_price=None,
        stop_price=Decimal("49000"),
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    gateway = BotExecutionGateway(
        shield=shield,
        policy=policy,
        environment=AccountEnvironment.DEMO,
        adapter=mock_adapter,
    )
    ctx_shrink = RiskEvaluationContext(
        market=MarketSpecContext(last_price=Decimal("50000"), step_size=Decimal("0.01")),
        config=RiskRuleConfig(max_single_notional_usdt=Decimal("5000")),
    )
    out = await gateway.execute_intent(
        _intent(quantity=Decimal("0.5"), price=Decimal("50000"), stop_loss_price=Decimal("49500")),
        account=acct,
        risk_context=ctx_shrink,
    )
    assert out.approved is True
    assert out.risk_result.was_reduced is True
    sent_req: OrderRequest = mock_adapter.create_order.call_args.args[0]
    assert sent_req.amount == Decimal("0.10")
    assert sent_req.params == {"stpMode": "cancel_maker"}


async def test_risk_audit_db_notifications_trading_modes_and_monitor(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'risk_audit.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    steady_spec = TRADING_MODE_PRESETS[TradingMode.STEADY]
    async with sf() as session, session.begin():
        session.add(Tenant(id=tenant_id, name="RiskT", slug=f"risk-{tenant_id.hex[:6]}"))
        session.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email=f"risk-{user_id.hex[:6]}@alphalynx.io",
                display_name="Risk User",
                password_hash="hash",  # noqa: S106
            )
        )
        session.add(
            TradingModeConfig(
                mode=TradingMode.STEADY.value,
                label_zh=steady_spec.label_zh,
                max_leverage=Decimal("4"),
                risk_per_trade_pct=steady_spec.risk_per_trade_pct,
                daily_loss_limit_pct=steady_spec.daily_loss_limit_pct,
                max_drawdown_limit_pct=steady_spec.max_drawdown_limit_pct,
                allowed_strategies=["ema_trend"],
                circuit_breaker_action=CircuitBreakerAction.CLOSE_ALL.value,
                is_circuit_breaker_enabled=True,
                enabled_by_default=True,
                requires_risk_disclosure=False,
            )
        )

    async with sf() as session:
        loaded_policy = await load_risk_policy_from_db(session, TradingMode.STEADY)
    assert loaded_policy.max_leverage == Decimal("4")
    assert loaded_policy.circuit_breaker_action == CircuitBreakerAction.CLOSE_ALL

    redis = _FakeRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    seq = ChannelSequenceTracker()
    audit = RiskAuditService(session_factory=sf, bus=bus, seq_tracker=seq)
    shield = LynxShield(
        signing_secret="alphalynx-risk-chain-test-secret-32b",
        audit_service=audit,
    )

    # 1. evaluate_and_audit 落库并通过 RedisEventBus 发通知
    ok_intent = OrderIntent(
        intent_id="aud-1",
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        bot_id="",
        credential_id="c-1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("0.05"),
        price=Decimal("50000"),
        reference_price=Decimal("50000"),
        leverage=Decimal("2"),
        stop_loss_price=Decimal("49000"),
        strategy_code="ema_trend",
        ai_assisted=True,
    )
    res_aud = await shield.evaluate_and_audit(
        ok_intent, policy=loaded_policy, account=_healthy_account("10000")
    )
    assert res_aud.approved is True

    # 2. 持仓守护任务：强平距离过近（7% <= 8%）自动减仓 50%，并触发通知与落库
    submitted_closes: list[tuple[OrderIntent, dict[str, str]]] = []
    paused_bots: list[tuple[str, str]] = []

    async def _on_reduce(intent: OrderIntent, token: Any, stp: dict[str, str]) -> None:
        shield.verify_token(token, intent)
        submitted_closes.append((intent, stp))

    async def _on_pause(bot_id: str, reason: str) -> None:
        paused_bots.append((bot_id, reason))

    monitor = PositionRiskMonitor(
        shield=shield,
        audit_service=audit,
        warning_liq_distance_pct=Decimal("12"),
        auto_deleverage_liq_distance_pct=Decimal("8"),
        critical_liq_distance_pct=Decimal("4"),
        deleverage_ratio=Decimal("0.5"),
    )
    near_liq_pos = NormalizedPosition(
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        quantity=Decimal("0.4"),
        entry_price=Decimal("50000"),
        mark_price=Decimal("46000"),
        liquidation_price=Decimal("42780"),  # (46000-42780)/46000 = 7.0% <= 8%
        leverage=Decimal("10"),
        unrealized_pnl=Decimal("-1600"),
        margin_used=Decimal("2000"),
        event_ts_ms=1_765_640_000_000,
    )
    p_deleverage = MonitoredBotPortfolio(
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        bot_id=str(uuid.uuid4()),
        credential_id="c-1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        policy=loaded_policy,
        account=_healthy_account("10000"),
        positions=[near_liq_pos],
        submit_reduce_order=_on_reduce,
        pause_bot=_on_pause,
    )
    report1: MonitorCycleReport = await monitor.run_once([p_deleverage])
    assert len(report1.actions) == 1
    assert report1.actions[0].action_type == "deleverage"
    assert report1.actions[0].executed is True
    assert len(submitted_closes) == 1
    assert submitted_closes[0][0].quantity == Decimal("0.2")
    assert submitted_closes[0][0].reduce_only is True

    # 3. 熔断动作验证：CLOSE_ALL 全平 + 暂停；STOP_NEW_ORDERS 只暂停不开新仓
    broken_acct = AccountRiskSnapshot(
        current_equity_usdt=Decimal("9600"),
        peak_equity_usdt=Decimal("10000"),
        daily_start_equity_usdt=Decimal("10000"),
        daily_pnl_usdt=Decimal("-400"),  # -4% >= 3%
    )
    p_cb_close_all = MonitoredBotPortfolio(
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        bot_id=str(uuid.uuid4()),
        credential_id="c-1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        policy=loaded_policy,  # CLOSE_ALL
        account=broken_acct,
        positions=[near_liq_pos],
        submit_reduce_order=_on_reduce,
        pause_bot=_on_pause,
    )
    p_cb_stop_only = MonitoredBotPortfolio(
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        bot_id=str(uuid.uuid4()),
        credential_id="c-1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        policy=RiskPolicy.from_mode(
            TradingMode.STEADY, circuit_breaker_action=CircuitBreakerAction.STOP_NEW_ORDERS
        ),
        account=broken_acct,
        positions=[near_liq_pos],
        submit_reduce_order=_on_reduce,
        pause_bot=_on_pause,
    )
    report2 = await monitor.run_once([p_cb_close_all, p_cb_stop_only])
    types = {a.action_type for a in report2.actions}
    assert types == {"circuit_break_close_all", "circuit_break_stop_new"}
    assert len(submitted_closes) == 2 and submitted_closes[1][0].quantity == Decimal("0.4")
    assert len(paused_bots) == 2

    # 4. 验证 run_forever 后台循环可正常启动并优雅停止
    stop_ev = asyncio.Event()
    stop_ev.set()
    await monitor.run_forever(
        lambda: asyncio.sleep(0, result=[]),
        interval_seconds=0.05,
        stop_event=stop_ev,
    )

    # 5. 验证 risk_events 表落库与实时通知推送均已触发
    async with sf() as session:
        rows = (await session.scalars(select(RiskEvent))).all()
        assert len(rows) >= 4
        assert all(r.notified is True for r in rows)
        assert any(r.decision == RiskDecision.CIRCUIT_BREAK.value for r in rows)
    assert len(redis.streams) >= 4
    await engine.dispose()
