"""智能仓位与净利收割引擎 + 风控红线单元测试与脉冲/趋势对比回测。"""

import uuid
from decimal import Decimal

from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskRuleAction,
    TradingMode,
)
from alphalynx_shared.types import ONE, ZERO

from alphalynx_engine.execution.dynamic_harvest import (
    AdaptiveLeverageGovernor,
    DynamicPositionConfig,
    DynamicPositionHarvestEngine,
    FeeAwareNetPnlCalculator,
    HarvestActionType,
    HarvestLadderRung,
    HarvestMode,
    PositionHarvestState,
    PulseSignalSnapshot,
)
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    BotRiskState,
    MarketSpecContext,
    OrderIntent,
    RiskChainState,
    RiskEvaluationContext,
    RiskPolicy,
    RiskRuleConfig,
)
from alphalynx_engine.risk.rules import RiskRuleChain


def _make_intent(
    *,
    symbol: str = "BTC/USDT:USDT",
    side: OrderSide = OrderSide.BUY,
    qty: Decimal = Decimal("0.1"),
    price: Decimal = Decimal("50000"),
    leverage: Decimal = Decimal("2"),
    strategy_code: str = "trend_following",
    metadata: dict | None = None,
) -> OrderIntent:
    return OrderIntent(
        intent_id=uuid.uuid4().hex,
        tenant_id="t1",
        user_id="u1",
        bot_id="b1",
        credential_id="c1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol=symbol,
        side=side,
        order_type=OrderType.MARKET,
        quantity=qty,
        price=None,
        reference_price=price,
        leverage=leverage,
        stop_loss_price=price * Decimal("0.96") if side == OrderSide.BUY else price * Decimal("1.04"),
        strategy_code=strategy_code,
        metadata=metadata or {},
    )


def test_micro_profit_surface_gain_blocked_after_taker_fees() -> None:
    """极端微利场景：表面赚 0.08%，扣完双边 Taker 0.10%+滑点后净亏，严禁误判止盈跑路。"""
    entry_px = Decimal("50000")
    mark_px = Decimal("50040")  # +0.08% 表面浮盈 = +4U on 0.1 BTC (5000U notional)
    cfg = DynamicPositionConfig(
        harvest_mode=HarvestMode.PULSE_ADAPTIVE,
        entry_fee_bps=Decimal("5.0"),  # 0.05%
        exit_fee_bps=Decimal("5.0"),  # 0.05% -> 双边 0.10% = 5.002U
        estimated_slippage_bps=Decimal("2.0"),  # +0.02% = 1.0U
        pulse_min_net_harvest_pct=Decimal("0.05"),
    )
    state = PositionHarvestState(opened_at_ts_ms=1_000_000)
    # 即便市场突然出现脉冲衰减信号，扣费后净亏也绝对不能以止盈/收割名义平仓
    sig = PulseSignalSnapshot(
        atr_current=Decimal("400"),
        atr_entry=Decimal("350"),
        price_extension_atr=Decimal("2.8"),
        volume_ratio_to_avg=Decimal("0.4"),
        orderbook_sell_pressure=Decimal("0.8"),
    )
    dec = DynamicPositionHarvestEngine.evaluate_step(
        cfg=cfg,
        state=state,
        side=OrderSide.BUY,
        quantity=Decimal("0.1"),
        entry_price=entry_px,
        mark_price=mark_px,
        leverage=Decimal("2"),
        signal=sig,
        now_ts_ms=1_300_000,
    )
    assert dec.valuation is not None
    assert dec.valuation.gross_unrealized_pnl_usdt > ZERO  # 表面赚 +4.00U
    assert dec.valuation.net_pnl_usdt < ZERO  # 扣完双边 0.10%+0.02% 实际约 -2.00U
    assert dec.valuation.is_net_profitable is False
    assert dec.valuation.true_breakeven_price > entry_px
    assert dec.action == HarvestActionType.BLOCKED_NET_NEGATIVE


def test_steady_ladder_and_protected_breakeven_pyramid() -> None:
    """验证模式 A 阶梯落袋 + 真实保本止损 + 仅在 1R 保护后才允许递减金字塔加仓。"""
    cfg = DynamicPositionConfig(
        harvest_mode=HarvestMode.STEADY_HARVEST,
        harvest_ladder=[
            HarvestLadderRung(trigger_net_pct=Decimal("1.5"), close_ratio_pct=Decimal("50"), move_sl_to_breakeven=True),
            HarvestLadderRung(trigger_net_pct=Decimal("8.0"), close_ratio_pct=Decimal("30"), move_sl_to_breakeven=True),
        ],
        pyramid_enabled=True,
        pyramid_min_net_r=Decimal("1.0"),
        pyramid_layer_ratios=[Decimal("0.50"), Decimal("0.30"), Decimal("0.20")],
        entry_fee_bps=Decimal("5.0"),
        exit_fee_bps=Decimal("5.0"),
        estimated_slippage_bps=Decimal("2.0"),
        breakeven_buffer_pct=Decimal("0.05"),
    )
    state = PositionHarvestState(
        opened_at_ts_ms=1_000_000,
        initial_risk_usdt=Decimal("40"),  # 1R = 40U
    )
    # Step 1: 1x/2x 等值 5000U，2x 保证金 2500U，上涨 1% -> 表面 +50U，net ROI ~ +1.76% 触发第 1 档 50% 落袋
    dec1 = DynamicPositionHarvestEngine.evaluate_step(
        cfg=cfg,
        state=state,
        side=OrderSide.BUY,
        quantity=Decimal("0.1"),
        entry_price=Decimal("50000"),
        mark_price=Decimal("50550"),
        leverage=Decimal("2"),
        now_ts_ms=1_600_000,
    )
    assert dec1.action == HarvestActionType.PARTIAL_HARVEST
    assert dec1.quantity_to_trade == Decimal("0.0500")
    assert dec1.new_stop_loss_price is not None
    assert dec1.new_stop_loss_price > Decimal("50050")  # 必须高于裸开仓价以覆盖双边费用
    assert state.breakeven_stop_active is True

    # Step 2: 剩余 0.05 仓位继续大涨到 51800 (+90U, > 1R=40U)，满足保本后触发第 1 次 50% 递减浮盈加仓
    dec2 = DynamicPositionHarvestEngine.evaluate_step(
        cfg=cfg,
        state=state,
        side=OrderSide.BUY,
        quantity=Decimal("0.05"),
        entry_price=Decimal("50000"),
        mark_price=Decimal("51800"),
        leverage=Decimal("2"),
        base_position_qty=Decimal("0.05"),
        now_ts_ms=2_000_000,
    )
    assert dec2.action == HarvestActionType.PYRAMID_ADD
    assert dec2.quantity_to_trade == Decimal("0.0250")
    assert dec2.new_stop_loss_price is not None
    # 加仓合仓均价 (0.05*50000 + 0.025*51800)/0.075 = 50600，新保护止损必须高于 50600
    assert dec2.new_stop_loss_price > Decimal("50600")


def test_pulse_vs_trend_adaptive_simulation_with_fees_funding_slippage() -> None:
    """对比回测：脉冲诱多急拉后萎缩 vs 放量真趋势突破（含手续费、资金费与滑点）。"""
    cfg_pulse = DynamicPositionConfig(
        harvest_mode=HarvestMode.PULSE_ADAPTIVE,
        entry_fee_bps=Decimal("4.0"),
        exit_fee_bps=Decimal("5.0"),
        estimated_slippage_bps=Decimal("3.0"),
        pulse_min_net_harvest_pct=Decimal("0.5"),
        pulse_fast_close_ratio_pct=Decimal("80"),
        trailing_drawdown_pct=Decimal("1.0"),
        trend_trailing_widening_mult=Decimal("2.0"),
    )

    def simulate_path(prices: list[Decimal], signals: list[PulseSignalSnapshot], funding_per_step: Decimal) -> Decimal:
        state = PositionHarvestState(opened_at_ts_ms=1000)
        qty = Decimal("0.1")
        entry = prices[0]
        realized = ZERO
        cum_funding = ZERO
        for step_idx, (px, sig) in enumerate(zip(prices[1:], signals, strict=True), start=1):
            cum_funding += funding_per_step
            dec = DynamicPositionHarvestEngine.evaluate_step(
                cfg=cfg_pulse,
                state=state,
                side=OrderSide.BUY,
                quantity=qty,
                entry_price=entry,
                mark_price=px,
                leverage=Decimal("2"),
                cumulative_funding_usdt=cum_funding,
                signal=sig,
                now_ts_ms=1000 + step_idx * 3600_000,
            )
            if dec.action in (HarvestActionType.PARTIAL_HARVEST, HarvestActionType.FULL_HARVEST, HarvestActionType.TIME_DECAY_EXIT):
                trade_q = min(qty, dec.quantity_to_trade)
                ratio = trade_q / qty
                step_val = FeeAwareNetPnlCalculator.evaluate_position(
                    side=OrderSide.BUY,
                    quantity=trade_q,
                    entry_price=entry,
                    mark_price=px,
                    leverage=Decimal("2"),
                    cumulative_funding_usdt=cum_funding * ratio,
                    entry_fee_bps=cfg_pulse.entry_fee_bps,
                    exit_fee_bps=cfg_pulse.exit_fee_bps,
                    estimated_slippage_bps=cfg_pulse.estimated_slippage_bps,
                )
                realized += step_val.net_pnl_usdt
                cum_funding *= (ONE - ratio)
                qty -= trade_q
                if qty <= ZERO:
                    break
        if qty > ZERO:
            rem_val = FeeAwareNetPnlCalculator.evaluate_position(
                side=OrderSide.BUY,
                quantity=qty,
                entry_price=entry,
                mark_price=prices[-1],
                leverage=Decimal("2"),
                cumulative_funding_usdt=cum_funding,
                entry_fee_bps=cfg_pulse.entry_fee_bps,
                exit_fee_bps=cfg_pulse.exit_fee_bps,
                estimated_slippage_bps=cfg_pulse.estimated_slippage_bps,
            )
            realized += rem_val.net_pnl_usdt
        return realized

    # 场景 1：脉冲假突破（急拉到 50900 但量萎缩 + 卖压高，随后暴跌打回 49900）
    pulse_prices = [Decimal("50000"), Decimal("50900"), Decimal("50100"), Decimal("49900")]
    pulse_signals = [
        PulseSignalSnapshot(Decimal("350"), Decimal("300"), price_extension_atr=Decimal("2.6"), volume_ratio_to_avg=Decimal("0.45"), orderbook_sell_pressure=Decimal("0.78")),
        PulseSignalSnapshot(Decimal("350"), Decimal("300"), price_extension_atr=Decimal("0.5"), volume_ratio_to_avg=Decimal("0.9")),
        PulseSignalSnapshot(Decimal("350"), Decimal("300"), price_extension_atr=Decimal("0.1"), volume_ratio_to_avg=Decimal("1.0")),
    ]
    pulse_net = simulate_path(pulse_prices, pulse_signals, funding_per_step=Decimal("-0.3"))
    # 若不做脉冲快收，拿到底直接倒亏；脉冲自适应高点快收后总净利依然稳稳为正！
    assert pulse_net > Decimal("45")

    # 场景 2：真趋势延续（50000 -> 50700 -> 小洗盘回撤 50350 -> 52400 放量主升）
    trend_prices = [Decimal("50000"), Decimal("50700"), Decimal("50350"), Decimal("51500"), Decimal("52400")]
    trend_signals = [
        PulseSignalSnapshot(Decimal("300"), Decimal("300"), ema_trend_aligned=True, breakout_volume_confirmed=True),
        PulseSignalSnapshot(Decimal("300"), Decimal("300"), ema_trend_aligned=True, breakout_volume_confirmed=True),
        PulseSignalSnapshot(Decimal("300"), Decimal("300"), ema_trend_aligned=True, breakout_volume_confirmed=True),
        PulseSignalSnapshot(Decimal("300"), Decimal("300"), ema_trend_aligned=True, breakout_volume_confirmed=True),
    ]
    trend_net = simulate_path(trend_prices, trend_signals, funding_per_step=Decimal("0.2"))
    # 小洗盘（回撤约 1.37%）因真趋势宽追踪 2.0x 未被震下车，成功吃到主升浪净利 > 120U
    assert trend_net > Decimal("120")


def test_time_decay_exit_on_sideways_negative_funding() -> None:
    """模式 C 时间衰减逃生：横盘 20 小时且资金费率持续流血，触发退出。"""
    cfg = DynamicPositionConfig(
        time_decay_enabled=True,
        max_sideways_hours=Decimal("18"),
        sideways_min_net_pct=Decimal("0.5"),
        negative_funding_bleed_exit=True,
    )
    state = PositionHarvestState(opened_at_ts_ms=0)
    dec = DynamicPositionHarvestEngine.evaluate_step(
        cfg=cfg,
        state=state,
        side=OrderSide.BUY,
        quantity=Decimal("0.1"),
        entry_price=Decimal("50000"),
        mark_price=Decimal("50060"),
        cumulative_funding_usdt=Decimal("-3.5"),
        now_ts_ms=20 * 3600_000,
    )
    assert dec.action == HarvestActionType.TIME_DECAY_EXIT
    assert dec.quantity_to_trade == Decimal("0.1")


def test_risk_redlines_reject_loss_averaging_and_unsafe_leverage() -> None:
    """风控拦截测试：浮亏时绝不允许加仓或加杠杆；全仓/逐仓边界严格受控。"""
    chain = RiskRuleChain()
    policy = RiskPolicy.from_mode(TradingMode.STEADY)  # 上限 3x

    def eval_with_bot(intent: OrderIntent, bot_state: BotRiskState):
        state = RiskChainState(
            original_intent=intent,
            working_intent=intent,
            policy=policy,
            account=AccountRiskSnapshot(
                current_equity_usdt=Decimal("5000"),
                peak_equity_usdt=Decimal("5000"),
                daily_start_equity_usdt=Decimal("5000"),
                daily_pnl_usdt=ZERO,
            ),
            resting_orders=(),
            context=RiskEvaluationContext(
                market=MarketSpecContext(last_price=Decimal("50000"), step_size=Decimal("0.001"), min_notional=Decimal("10")),
                bot=bot_state,
                config=RiskRuleConfig(require_stop_loss=False, max_add_layers=3),
            ),
            enforce_stop_loss=False,
        )
        return chain.run(state)

    # 1. 常规策略在扣费浮亏时同向加仓 -> 被 DynamicPositionSafetyRule 拦截 REJECT
    loss_bot = BotRiskState(
        open_positions_count=1,
        open_position_symbols={"BTC/USDT:USDT": Decimal("0.01")},
        open_position_net_pnl_by_symbol={"BTC/USDT:USDT": Decimal("-4.5")},
    )
    v_loss = eval_with_bot(_make_intent(qty=Decimal("0.01"), strategy_code="trend_following"), loss_bot)
    assert v_loss.action == RiskRuleAction.REJECT
    assert v_loss.rule_code == "UNPROTECTED_LOSS_AVERAGING_FORBIDDEN"

    # 2. 仅专门的 martingale_capped 在自身层数内豁免
    v_mart = eval_with_bot(_make_intent(qty=Decimal("0.01"), strategy_code="martingale_capped"), loss_bot)
    assert v_mart.action in (RiskRuleAction.ALLOW, RiskRuleAction.REDUCE)

    # 3. 企图在存在持仓浮亏时申请加杠杆 -> 坚决 REJECT
    lev_inc_intent = _make_intent(
        symbol="ETH/USDT:USDT",
        price=Decimal("3000"),
        qty=Decimal("0.1"),
        leverage=Decimal("3"),
        metadata={"leverage_change_requested": "increase", "auto_increase_leverage_enabled": True},
    )
    v_lev = eval_with_bot(lev_inc_intent, loss_bot)
    assert v_lev.action == RiskRuleAction.REJECT
    assert v_lev.rule_code == "LEVERAGE_INCREASE_DURING_LOSS_FORBIDDEN"

    # 4. AdaptiveLeverageGovernor 测试逐仓持仓禁止改杠杆时优先建议减仓 + 稳健上限 3x
    cfg_lev = DynamicPositionConfig(
        auto_deleverage_enabled=True,
        auto_increase_leverage_enabled=True,
        max_custom_leverage=Decimal("10"),
        margin_mode="isolated",
    )
    gov_iso = AdaptiveLeverageGovernor.evaluate(
        cfg=cfg_lev,
        trading_mode=TradingMode.STEADY,
        current_leverage=Decimal("3"),
        has_open_position=True,
        valuation=FeeAwareNetPnlCalculator.evaluate_position(
            side=OrderSide.BUY, quantity=Decimal("0.1"), entry_price=Decimal("50000"), mark_price=Decimal("49500")
        ),
        atr_ratio=Decimal("2.4"),
        consecutive_losses=0,
        drawdown_pct=Decimal("2"),
        exchange_allows_in_pos_leverage_edit=False,
    )
    assert gov_iso.action == "blocked_or_derisk_first"
    assert gov_iso.recommend_position_reduce_first is True

    # 空仓低波动强趋势 + 用户主动开启 -> 受模式上限 3x 约束
    gov_up = AdaptiveLeverageGovernor.evaluate(
        cfg=cfg_lev,
        trading_mode=TradingMode.STEADY,
        current_leverage=Decimal("2"),
        has_open_position=False,
        valuation=None,
        atr_ratio=Decimal("0.9"),
        consecutive_losses=0,
        drawdown_pct=ZERO,
        adx_value=Decimal("32"),
    )
    assert gov_up.action == "increase"
    assert gov_up.target_leverage == Decimal("3")  # 不能超过稳健模式上限 3x
