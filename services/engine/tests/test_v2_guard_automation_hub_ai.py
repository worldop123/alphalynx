"""V2 核心引擎单元测试：Lynx Guard、IF->THEN 自动化、Lynx Hub 跟单/防作弊与 AI 套件。"""

import uuid
from datetime import timedelta
from decimal import Decimal

from alphalynx_engine.ai.suite import (
    AiBriefingGenerator,
    AiRiskCheckupEngine,
    AiTradingCoach,
    ManualTradeSample,
    PositionRiskInput,
    VisualBlockCompiler,
)
from alphalynx_engine.automation import (
    AUTOMATION_TEMPLATES,
    AutomationEvalSnapshot,
    ConditionAutomationEngine,
    compute_macro_countdown_minutes,
)
from alphalynx_engine.guard import (
    GuardEvalContext,
    GuardPositionSnapshot,
    LynxGuardEngine,
)
from alphalynx_engine.hub import (
    AntiCheatDetector,
    CopyTradingEngine,
    LeaderTradeSignal,
    compute_verified_bot_metrics,
)
from alphalynx_engine.risk.models import AccountRiskSnapshot, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_shared.db.models import (
    AutomationRule,
    Bot,
    BotFill,
    CopyFollowConfig,
    EquitySnapshot,
    GuardRule,
    MacroEvent,
)
from alphalynx_shared.enums import AccountEnvironment, OrderSide, RiskDecision, TradingMode
from alphalynx_shared.types import ZERO, utc_now


def _shield_and_ctx(plan_tier: str = "pro") -> tuple[LynxShield, GuardEvalContext]:
    shield = LynxShield(signing_secret="v2-engine-shield-secret-2026")
    policy = RiskPolicy.from_mode(
        TradingMode.STEADY,
        allowed_strategies=("lynx_guard", "automation_engine", "copy_trading"),
    )
    acct = AccountRiskSnapshot(
        current_equity_usdt=Decimal("10000"),
        peak_equity_usdt=Decimal("10000"),
        daily_start_equity_usdt=Decimal("10000"),
        daily_pnl_usdt=ZERO,
    )
    ctx = GuardEvalContext(
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        plan_tier=plan_tier,
        policy=policy,
        account=acct,
    )
    return shield, ctx


def test_lynx_guard_free_vs_pro_manual_position_and_liq_reduce() -> None:
    shield, free_ctx = _shield_and_ctx("free")
    _, pro_ctx = _shield_and_ctx("pro")
    guard = LynxGuardEngine(shield=shield)

    default_rule = GuardRule(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        name="全局默认守护",
        direction="both",
        is_default=True,
        sl_mode="fixed_pct",
        sl_value=Decimal("3"),
        tp_pct=Decimal("6"),
        trailing_tp_pct=Decimal("1.5"),
        breakeven_trigger_pct=Decimal("2"),
        liq_alert_pct=Decimal("8"),
        liq_auto_reduce_pct=Decimal("50"),
        enabled=True,
    )
    btc_rule = GuardRule(
        id=uuid.uuid4(),
        tenant_id=default_rule.tenant_id,
        user_id=default_rule.user_id,
        name="OKX BTC 多单精细守护",
        exchange="okx",
        symbol="BTC/USDT:USDT",
        direction="long",
        is_default=False,
        sl_mode="fixed_pct",
        sl_value=Decimal("2"),
        tp_pct=Decimal("8"),
        trailing_tp_pct=Decimal("2"),
        breakeven_trigger_pct=Decimal("3"),
        liq_alert_pct=Decimal("8"),
        liq_auto_reduce_pct=Decimal("50"),
        enabled=True,
    )
    pos = GuardPositionSnapshot(
        exchange_account_id=str(uuid.uuid4()),
        exchange="okx",
        environment=AccountEnvironment.DEMO,
        symbol="BTC/USDT:USDT",
        direction="long",
        quantity=Decimal("0.04"),
        entry_price=Decimal("90000"),
        mark_price=Decimal("93600"),  # +4% 浮盈 -> 应触发保本止损 (移动至开仓价 90000)
        liquidation_price=Decimal("88000"),  # 距强平 ~5.98% <= 8% -> 触发预警与自动减仓
        leverage=Decimal("3"),
    )

    # Free 版仅享基础止损 + 强平告警（无自动止盈/保本/自动减仓）
    free_plan = guard.evaluate_position(pos, rules=[default_rule, btc_rule], ctx=free_ctx)
    assert free_plan.matched_rule_id == str(btc_rule.id)
    assert free_plan.sl_price is not None
    assert free_plan.tp_price is None
    assert free_plan.breakeven_triggered is False
    assert free_plan.liquidation_alert_triggered is True
    assert free_plan.auto_reduce_qty == ZERO

    # Pro 版解锁保本止损、止盈、移动止盈与强平自动减仓 50% (全部通过 LynxShield)
    pro_plan = guard.evaluate_position(pos, rules=[default_rule, btc_rule], ctx=pro_ctx)
    assert pro_plan.breakeven_triggered is True
    assert pro_plan.sl_price == Decimal("90000.00")
    assert pro_plan.tp_price == Decimal("97200.00")
    assert pro_plan.trailing_tp_pct == Decimal("2")
    assert pro_plan.auto_reduce_qty == Decimal("0.0200")


def test_automation_engine_and_macro_countdown_with_cooldown_and_risk() -> None:
    shield, ctx = _shield_and_ctx("pro")
    engine = ConditionAutomationEngine(shield=shield)
    now = utc_now()
    macro_events = [
        MacroEvent(
            id=uuid.uuid4(),
            code="FOMC",
            title="美联储 FOMC 利率决议",
            country="US",
            impact_level="high",
            event_time_utc=now + timedelta(minutes=25),
            source="admin",
            is_active=True,
        )
    ]
    countdowns = compute_macro_countdown_minutes(macro_events, now=now)
    assert Decimal("24") <= countdowns["FOMC"] <= Decimal("26")

    fomc_tpl = AUTOMATION_TEMPLATES[1]
    rule_fomc = AutomationRule(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        name=fomc_tpl["name"],
        description=fomc_tpl["description"],
        condition_tree_json=fomc_tpl["condition_tree"],
        action_type=fomc_tpl["action_type"],
        action_params_json=fomc_tpl["action_params"],
        cooldown_seconds=3600,
        last_triggered_at=None,
        enabled=True,
    )
    snap = AutomationEvalSnapshot(
        prices={"BTC/USDT:USDT": Decimal("92000")},
        macro_countdown_min=countdowns,
        now_utc=now,
    )
    res1 = engine.evaluate_rule(
        rule_fomc,
        snap,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        policy=ctx.policy,
        account=ctx.account,
    )
    assert res1.matched is True
    assert res1.status == "triggered"

    # 冷却期内重复评估自动跳过
    rule_fomc.last_triggered_at = now - timedelta(seconds=60)
    res2 = engine.evaluate_rule(
        rule_fomc,
        snap,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        policy=ctx.policy,
        account=ctx.account,
    )
    assert res2.skipped_cooldown is True
    assert res2.status == "skipped_cooldown"

    # 交易类动作经由 LynxShield 审核（单日亏损超 3% 稳健模式拒单）
    reduce_rule = AutomationRule(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        name="回撤减仓",
        description="",
        condition_tree_json={"metric": "drawdown_pct", "cmp": ">=", "value": "5"},
        action_type="reduce_position",
        action_params_json={"symbol": "BTC/USDT:USDT", "quantity": "0.02"},
        cooldown_seconds=600,
        last_triggered_at=None,
        enabled=True,
    )
    loss_acct = AccountRiskSnapshot(
        current_equity_usdt=Decimal("9500"),
        peak_equity_usdt=Decimal("10000"),
        daily_start_equity_usdt=Decimal("10000"),
        daily_pnl_usdt=Decimal("-500"),
    )
    res_risk = engine.evaluate_rule(
        reduce_rule,
        AutomationEvalSnapshot(
            drawdown_pct=Decimal("6.5"), prices={"BTC/USDT:USDT": Decimal("92000")}
        ),
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        policy=ctx.policy,
        account=loss_acct,
    )
    # reduce_only=True 减仓应被风控放行（稳健允许平仓降险）
    assert res_risk.status == "triggered"
    assert res_risk.risk_decision == RiskDecision.APPROVED.value


def test_hub_verified_metrics_copy_trading_and_anti_cheat() -> None:
    shield, ctx = _shield_and_ctx("pro")
    now = utc_now()
    bot = Bot(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        credential_id=uuid.uuid4(),
        profile_id=uuid.uuid4(),
        name="Verified Bot",
        exchange="okx",
        environment="live",
        market_type="linear_perp",
        symbol="BTC/USDT:USDT",
        strategy_code="trend_following",
        trading_mode="steady",
        allocated_equity_usdt=Decimal("1000"),
        current_equity_usdt=Decimal("1180"),
        peak_equity_usdt=Decimal("1200"),
        created_at=now - timedelta(days=12),
    )
    snaps = [
        EquitySnapshot(
            tenant_id=bot.tenant_id,
            user_id=bot.user_id,
            bot_id=bot.id,
            equity_usdt=Decimal("1000"),
            snapshot_at=now - timedelta(days=3),
        ),
        EquitySnapshot(
            tenant_id=bot.tenant_id,
            user_id=bot.user_id,
            bot_id=bot.id,
            equity_usdt=Decimal("1200"),
            snapshot_at=now - timedelta(days=2),
        ),
        EquitySnapshot(
            tenant_id=bot.tenant_id,
            user_id=bot.user_id,
            bot_id=bot.id,
            equity_usdt=Decimal("1140"),
            snapshot_at=now - timedelta(days=1),
        ),
        EquitySnapshot(
            tenant_id=bot.tenant_id,
            user_id=bot.user_id,
            bot_id=bot.id,
            equity_usdt=Decimal("1180"),
            snapshot_at=now,
        ),
    ]
    verified = compute_verified_bot_metrics(bot, snaps, fills_count=24, now=now)
    assert verified.roi_pct == Decimal("18.00")
    assert verified.max_drawdown_pct == Decimal("5.00")
    assert verified.running_days == 12
    assert verified.sharpe_ratio > ZERO

    copy_engine = CopyTradingEngine(shield=shield)
    cfg_ok = CopyFollowConfig(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        listing_id=uuid.uuid4(),
        leader_user_id=bot.user_id,
        exchange_account_id=uuid.uuid4(),
        copy_ratio=Decimal("0.5"),
        max_per_trade_usdt=Decimal("1000"),
        max_drawdown_pct=Decimal("10"),
        peak_equity_usdt=Decimal("10000"),
        current_drawdown_pct=Decimal("2"),
        status="active",
    )
    cfg_dd = CopyFollowConfig(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        listing_id=cfg_ok.listing_id,
        leader_user_id=bot.user_id,
        exchange_account_id=uuid.uuid4(),
        copy_ratio=Decimal("0.5"),
        max_per_trade_usdt=Decimal("1000"),
        max_drawdown_pct=Decimal("10"),
        peak_equity_usdt=Decimal("10000"),
        current_drawdown_pct=Decimal("11"),
        status="active",
    )
    outcomes = copy_engine.fanout_leader_trade(
        LeaderTradeSignal(
            leader_user_id=str(bot.user_id),
            exchange="okx",
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            notional_usdt=Decimal("1000"),
            reference_price=Decimal("90000"),
            stop_loss_price=Decimal("87500"),
        ),
        followers=[
            (cfg_ok, ctx.policy, ctx.account),
            (cfg_dd, ctx.policy, ctx.account),
        ],
    )
    assert outcomes[0].executed is True
    assert outcomes[1].paused_by_drawdown is True
    assert cfg_dd.status == "paused_drawdown"

    # 防作弊检测
    wash = AntiCheatDetector.detect_wash_stat_padding(
        [
            BotFill(
                tenant_id=bot.tenant_id,
                user_id=bot.user_id,
                bot_id=bot.id,
                exchange_trade_id="t1",
                exchange="okx",
                symbol="BTC/USDT:USDT",
                side="buy",
                price=Decimal("90000"),
                amount=Decimal("0.1"),
                executed_at=now,
            ),
            BotFill(
                tenant_id=bot.tenant_id,
                user_id=bot.user_id,
                bot_id=bot.id,
                exchange_trade_id="t2",
                exchange="okx",
                symbol="BTC/USDT:USDT",
                side="sell",
                price=Decimal("90005"),
                amount=Decimal("0.1"),
                executed_at=now + timedelta(seconds=1),
            ),
        ]
    )
    assert len(wash) == 1
    self_flags = AntiCheatDetector.detect_multi_account_self_follow(
        leader_user_id="u1",
        follower_user_id="u2",
        leader_ips={"1.2.3.4"},
        follower_ips={"1.2.3.4"},
        mutual_following_pairs={("u2", "u1")},
    )
    assert len(self_flags) == 2


def test_ai_briefing_coach_risk_checkup_and_visual_blocks() -> None:
    now = utc_now()
    digest = AiBriefingGenerator.generate(
        period="morning",
        market_regime="trend_up",
        btc_price=Decimal("95000"),
        btc_24h_pct=Decimal("2.8"),
        radar_top=[
            {
                "symbol": "ETH/USDT:USDT",
                "opportunity_type": "trend_breakout",
                "score": "86",
                "ai_summary": "放量突破",
            }
        ],
        equity_usdt=Decimal("12500"),
        daily_pnl_usdt=Decimal("320"),
        active_bots=3,
    )
    assert "Morning Briefing" in digest.summary_md

    coach = AiTradingCoach.analyze_30d(
        [
            ManualTradeSample(
                symbol="BTC/USDT:USDT",
                side="buy",
                notional_usdt=Decimal("20000"),  # oversize + fomo + bag hold
                realized_pnl_usdt=Decimal("-300"),
                price_change_1h_pct=Decimal("5.5"),
                hold_minutes=900,
                executed_at=now - timedelta(days=1),
            )
        ],
        account_equity_usdt=Decimal("10000"),
        now=now,
    )
    assert coach.score < 80
    assert {b["type"] for b in coach.detected_biases} == {
        "fomo_chasing",
        "holding_losers",
        "oversizing",
    }

    checkup = AiRiskCheckupEngine.inspect(
        equity_usdt=Decimal("5000"),
        positions=[
            PositionRiskInput(
                symbol="BTC/USDT:USDT",
                notional_usdt=Decimal("30000"),
                leverage=Decimal("6"),
                liquidation_distance_pct=Decimal("7.5"),
                direction="long",
            )
        ],
    )
    assert checkup.risk_score >= 75
    assert checkup.risk_level == "critical"

    blocks = VisualBlockCompiler.natural_language_to_blocks("用 RSI 超卖做均值回归策略")
    compiled = VisualBlockCompiler.compile_blocks(blocks)
    assert compiled["strategy_code"] == "mean_reversion"
    assert compiled["params"]["oversold"] == 30
