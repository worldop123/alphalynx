"""扩展底座单元测试：Vaults 隔离、利润保险箱、8 大赚U方案、回撤阶梯、冷静期与规模适配。"""

from datetime import timedelta
from decimal import Decimal

import pytest
from alphalynx_engine.risk import (
    AccountRiskSnapshot,
    LynxShield,
    OrderIntent,
    RiskEvaluationContext,
    RiskPolicy,
    VaultRiskSnapshot,
)
from alphalynx_engine.vaults import (
    CapitalSizeAdapter,
    VaultManager,
    VaultRuleError,
    VaultState,
    compute_drawdown_leverage_multiplier,
)
from alphalynx_shared.enums import (
    EARN_SCHEME_PRESETS,
    AccountEnvironment,
    EarnSchemeCode,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
    VaultIsolationMode,
    VaultStatus,
)
from alphalynx_shared.types import ONE, ZERO, utc_now


class _FakeSubaccountAdapter:
    def __init__(self) -> None:
        self.created_labels: list[str] = []
        self.transfers: list[tuple[str, Decimal, str, str]] = []

    async def create_subaccount(self, label: str) -> str:
        self.created_labels.append(label)
        return "sub-uid-999"

    async def internal_transfer(
        self,
        *,
        asset: str,
        amount: Decimal,
        from_account: str,
        to_account: str,
    ) -> str:
        self.transfers.append((asset, amount, from_account, to_account))
        return "tx-sub-001"


def _vault_state(
    *,
    scheme: EarnSchemeCode = EarnSchemeCode.L2_ALL_WEATHER,
    principal: Decimal = Decimal("1000"),
    equity: Decimal | None = None,
    peak: Decimal | None = None,
    budget: Decimal | None = None,
    lockbox_pct: Decimal = Decimal("25"),
    lockbox_locked: Decimal = ZERO,
    sweep_mult: Decimal = Decimal("2.0"),
    safety_cushion_enabled: bool = False,
    risk_acknowledged: bool = False,
) -> VaultState:
    eq = equity if equity is not None else principal
    return VaultState(
        vault_id="v-1",
        user_id="u-1",
        tenant_id="t-1",
        name="TestVault",
        scheme_code=scheme,
        isolation_mode=VaultIsolationMode.PLATFORM_QUOTA,
        status=VaultStatus.ACTIVE,
        initial_principal_usdt=principal,
        current_equity_usdt=eq,
        peak_equity_usdt=peak if peak is not None else max(principal, eq),
        daily_start_equity_usdt=principal,
        daily_pnl_usdt=ZERO,
        available_budget_usdt=budget if budget is not None else eq,
        lockbox_pct=lockbox_pct,
        lockbox_locked_usdt=lockbox_locked,
        sweep_multiplier=sweep_mult,
        safety_cushion_enabled=safety_cushion_enabled,
        risk_acknowledged=risk_acknowledged,
        started_at=utc_now(),
    )


def _shield() -> LynxShield:
    return LynxShield(signing_secret="e0-shield-signing-secret-32chars")  # noqa: S106


def _intent(
    *,
    market_type: MarketType = MarketType.LINEAR_PERP,
    side: OrderSide = OrderSide.BUY,
    quantity: Decimal = Decimal("0.01"),
    price: Decimal = Decimal("50000"),
    leverage: Decimal = Decimal("2"),
    reduce_only: bool = False,
    metadata: dict[str, object] | None = None,
) -> OrderIntent:
    return OrderIntent(
        intent_id="intent-e0-1",
        tenant_id="t-1",
        user_id="u-1",
        bot_id="bot-e0-1",
        credential_id="cred-1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=market_type,
        symbol="BTC/USDT:USDT",
        side=side,
        order_type=OrderType.LIMIT,
        quantity=quantity,
        price=price,
        reference_price=price,
        leverage=leverage,
        stop_loss_price=(
            price * Decimal("0.94") if side == OrderSide.BUY else price * Decimal("1.06")
        ),
        reduce_only=reduce_only,
        strategy_code="ema_trend",
        metadata=metadata or {},
    )


def test_all_earn_schemes_present_and_compliant() -> None:
    assert len(EARN_SCHEME_PRESETS) == 10
    banned_words = ("稳赚", "保本", "零风险", "必赚")
    for spec in EARN_SCHEME_PRESETS.values():
        assert spec.daily_loss_limit_pct > ZERO
        assert spec.max_drawdown_limit_pct > ZERO
        assert spec.min_cooldown_days >= 3
        text = f"{spec.label_zh} {spec.risk_sources_zh} {spec.drawdown_boundary_zh}"
        for bad in banned_words:
            assert bad not in text


async def test_vault_isolation_modes_and_withdraw_rejection() -> None:
    with pytest.raises(VaultRuleError, match="提现"):
        await VaultManager.resolve_isolation(
            preferred_mode=VaultIsolationMode.EXCHANGE_SUBACCOUNT,
            vault_name="bad",
            initial_principal_usdt=Decimal("500"),
            has_withdraw_permission=True,
        )

    # 无子账户/划转权限自动降级为平台严格额度隔离模式
    mode, sub_uid, _note = await VaultManager.resolve_isolation(
        preferred_mode=VaultIsolationMode.EXCHANGE_SUBACCOUNT,
        vault_name="quota",
        initial_principal_usdt=Decimal("500"),
        has_subaccount_transfer_permission=False,
    )
    assert mode == VaultIsolationMode.PLATFORM_QUOTA
    assert sub_uid is None

    # 有安全子账户权限时走真实划转链路
    adapter = _FakeSubaccountAdapter()
    mode2, sub_uid2, _ = await VaultManager.resolve_isolation(
        preferred_mode=VaultIsolationMode.EXCHANGE_SUBACCOUNT,
        vault_name="sub-vault",
        initial_principal_usdt=Decimal("500"),
        subaccount_adapter=adapter,
        has_subaccount_transfer_permission=True,
    )
    assert mode2 == VaultIsolationMode.EXCHANGE_SUBACCOUNT
    assert sub_uid2 == "sub-uid-999"
    assert adapter.transfers == [("USDT", Decimal("500"), "MAIN", "sub-uid-999")]


def test_profit_lockbox_monotonic_and_2x_profit_sweep() -> None:
    v = _vault_state(
        principal=Decimal("100"),
        lockbox_pct=Decimal("25"),
        sweep_mult=Decimal("2.0"),
    )
    # 1. 盈利 +40U: 25% = 10U 锁入只进不出保险箱，可用预算 130U，未到 2x(200U)
    res1 = VaultManager.apply_realized_profit_and_sweep(v, realized_pnl_usdt=Decimal("40"))
    assert res1.locked_to_lockbox_usdt == Decimal("10")
    assert res1.updated_vault.lockbox_locked_usdt == Decimal("10")
    assert res1.updated_vault.available_budget_usdt == Decimal("130")
    assert not res1.triggered_sweep

    # 2. 尝试转出保险箱额度必须强制抛错
    with pytest.raises(VaultRuleError, match="只进不出"):
        VaultManager.withdraw_from_lockbox(res1.updated_vault, Decimal("5"))

    # 3. 再盈利 +120U: 锁入 30U（累计 40U），可用预算达 220U >= 2x(200U) 触发抽离:
    # 抽离 1x本金(100U) + 50%*(220-100)=60U = 160U
    res2 = VaultManager.apply_realized_profit_and_sweep(
        res1.updated_vault, realized_pnl_usdt=Decimal("120")
    )
    assert res2.locked_to_lockbox_usdt == Decimal("30")
    assert res2.updated_vault.lockbox_locked_usdt == Decimal("40")
    assert res2.triggered_sweep
    assert res2.swept_to_treasury_usdt == Decimal("160")
    assert res2.updated_vault.available_budget_usdt == Decimal("60")


def test_drawdown_tiered_deleverage_and_lynx_shield_close_only() -> None:
    assert compute_drawdown_leverage_multiplier(Decimal("5")) == ONE
    assert compute_drawdown_leverage_multiplier(Decimal("12")) == Decimal("0.50")
    assert compute_drawdown_leverage_multiplier(Decimal("22")) == Decimal("0.25")
    assert compute_drawdown_leverage_multiplier(Decimal("31")) == ZERO

    shield = _shield()
    policy = RiskPolicy.from_earn_scheme(EarnSchemeCode.L3_HUNTER_SWING)  # max_lev=10x
    acct = AccountRiskSnapshot(
        current_equity_usdt=Decimal("880"),
        peak_equity_usdt=Decimal("1000"),
        daily_start_equity_usdt=Decimal("1000"),
        daily_pnl_usdt=Decimal("-20"),
    )

    # 回撤 12% -> 最大杠杆折半至 5x，请求 8x 必须被拒绝
    v_12 = VaultRiskSnapshot(
        vault_id="v-12",
        scheme_code=EarnSchemeCode.L3_HUNTER_SWING,
        initial_principal_usdt=Decimal("1000"),
        current_equity_usdt=Decimal("880"),
        peak_equity_usdt=Decimal("1000"),
        daily_start_equity_usdt=Decimal("1000"),
        daily_pnl_usdt=Decimal("-20"),
        available_budget_usdt=Decimal("880"),
    )
    r1 = shield.evaluate(
        _intent(leverage=Decimal("8")),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(vault=v_12),
    )
    assert r1.decision == RiskDecision.REJECTED
    assert r1.rule_code == "VAULT_DRAWDOWN_LEVERAGE_CAPPED"

    # 回撤 32%（> 25% 方案总熔断或 >=30% 阶梯阈值）：新开仓拒绝，reduce_only 平仓允许
    v_32 = VaultRiskSnapshot(
        vault_id="v-32",
        scheme_code=EarnSchemeCode.L3_HUNTER_SWING,
        initial_principal_usdt=Decimal("1000"),
        current_equity_usdt=Decimal("680"),
        peak_equity_usdt=Decimal("1000"),
        daily_start_equity_usdt=Decimal("800"),
        daily_pnl_usdt=Decimal("-10"),
        available_budget_usdt=Decimal("680"),
    )
    r_open = shield.evaluate(
        _intent(leverage=Decimal("2"), reduce_only=False),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(vault=v_32),
    )
    assert not r_open.approved
    assert r_open.decision == RiskDecision.CIRCUIT_BREAK

    # 回撤 32% 且方案总回撤上限 40% 时，准确命中 >=30% 阶梯仅允许平仓硬规则
    l4_pol = RiskPolicy.from_earn_scheme(
        EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL, risk_acknowledged=True
    )
    v_tier_30 = VaultRiskSnapshot(
        vault_id="v-tier-30",
        scheme_code=EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL,
        initial_principal_usdt=Decimal("100"),
        current_equity_usdt=Decimal("68"),
        peak_equity_usdt=Decimal("100"),
        daily_start_equity_usdt=Decimal("70"),
        daily_pnl_usdt=Decimal("-2"),
        available_budget_usdt=Decimal("68"),
        risk_acknowledged=True,
    )
    r_tier_30 = shield.evaluate(
        _intent(leverage=Decimal("2"), quantity=Decimal("0.001"), reduce_only=False),
        policy=l4_pol,
        account=AccountRiskSnapshot(
            current_equity_usdt=Decimal("68"),
            peak_equity_usdt=Decimal("100"),
            daily_start_equity_usdt=Decimal("70"),
            daily_pnl_usdt=Decimal("-2"),
        ),
        context=RiskEvaluationContext(vault=v_tier_30),
    )
    assert r_tier_30.rule_code == "VAULT_DRAWDOWN_CLOSE_ONLY"
    r_close = shield.evaluate(
        _intent(side=OrderSide.SELL, leverage=Decimal("2"), reduce_only=True),
        policy=policy,
        account=acct,
        context=RiskEvaluationContext(vault=v_32),
    )
    assert r_close.approved


def test_l4_rocket_submodes_cooldown_and_monthly_topup_limits() -> None:
    shield = _shield()
    acct = AccountRiskSnapshot(
        current_equity_usdt=Decimal("100"),
        peak_equity_usdt=Decimal("100"),
        daily_start_equity_usdt=Decimal("100"),
        daily_pnl_usdt=ZERO,
    )

    # 1. 期权彩票型严禁做永续合约或卖方期权
    pol_lotto = RiskPolicy.from_earn_scheme(
        EarnSchemeCode.L4_ROCKET_OPTION_LOTTO, risk_acknowledged=True
    )
    v_lotto = VaultRiskSnapshot(
        vault_id="v-lotto",
        scheme_code=EarnSchemeCode.L4_ROCKET_OPTION_LOTTO,
        initial_principal_usdt=Decimal("100"),
        current_equity_usdt=Decimal("100"),
        peak_equity_usdt=Decimal("100"),
        daily_start_equity_usdt=Decimal("100"),
        available_budget_usdt=Decimal("100"),
        risk_acknowledged=True,
    )
    bad_perp = shield.evaluate(
        _intent(market_type=MarketType.LINEAR_PERP, leverage=ONE, quantity=Decimal("0.001")),
        policy=pol_lotto,
        account=acct,
        context=RiskEvaluationContext(vault=v_lotto),
    )
    assert bad_perp.rule_code == "L4_OPTION_BUYER_ONLY"
    ok_buy_opt = shield.evaluate(
        _intent(
            market_type=MarketType.OPTION,
            side=OrderSide.BUY,
            leverage=ONE,
            quantity=Decimal("0.01"),
            price=Decimal("500"),
        ),
        policy=pol_lotto,
        account=acct,
        context=RiskEvaluationContext(vault=v_lotto),
    )
    assert ok_buy_opt.approved

    # 2. 浮盈滚仓严禁亏损加仓
    pol_snow = RiskPolicy.from_earn_scheme(
        EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL, risk_acknowledged=True
    )
    v_loss = VaultRiskSnapshot(
        vault_id="v-snow",
        scheme_code=EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL,
        initial_principal_usdt=Decimal("100"),
        current_equity_usdt=Decimal("100"),
        peak_equity_usdt=Decimal("100"),
        daily_start_equity_usdt=Decimal("100"),
        available_budget_usdt=Decimal("100"),
        risk_acknowledged=True,
        existing_symbol_unrealized_pnl_usdt=Decimal("-5"),
    )
    bad_avg = shield.evaluate(
        _intent(quantity=Decimal("0.001"), leverage=Decimal("5")),
        policy=pol_snow,
        account=acct,
        context=RiskEvaluationContext(vault=v_loss),
    )
    assert bad_avg.rule_code == "L4_LOSS_AVERAGING_FORBIDDEN"

    # 3. 冷静期锁定与月补仓上限（1次 & <=10% 总权益）
    now = utc_now()
    v_raw = _vault_state(
        scheme=EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL,
        principal=Decimal("50"),
        risk_acknowledged=True,
    )
    cooled = VaultManager.trigger_cooldown(v_raw, now=now)
    assert cooled.cooldown_until is not None
    assert cooled.cooldown_until >= now + timedelta(days=7)
    with pytest.raises(VaultRuleError, match="冷静期"):
        VaultManager.validate_and_apply_topup(
            cooled,
            amount_usdt=Decimal("20"),
            total_user_equity_usdt=Decimal("1000"),
            now=now + timedelta(days=2),
        )

    # 解除冷静期后可补仓 1 次且 <= 10% (1000*10%=100U)，第 2 次拦截
    after_cool = VaultManager.validate_and_apply_topup(
        v_raw,
        amount_usdt=Decimal("50"),
        total_user_equity_usdt=Decimal("1000"),
        now=now,
    )
    assert after_cool.topup_count_month == 1
    with pytest.raises(VaultRuleError, match="最多补仓"):
        VaultManager.validate_and_apply_topup(
            after_cool,
            amount_usdt=Decimal("10"),
            total_user_equity_usdt=Decimal("1000"),
            now=now,
        )


def test_safety_cushion_barbell_and_capital_size_adapter() -> None:
    # 1. 安全垫渐进放量：未满天数前仅 50% 预算
    now = utc_now()
    v_cush = _vault_state(principal=Decimal("1000"), safety_cushion_enabled=True)
    assert VaultManager.safety_cushion_ratio(v_cush, now=now + timedelta(days=2)) == Decimal("0.5")
    assert VaultManager.safety_cushion_ratio(v_cush, now=now + timedelta(days=8)) == ONE

    shield = _shield()
    pol = RiskPolicy.from_earn_scheme(EarnSchemeCode.L2_ALL_WEATHER)
    acct = AccountRiskSnapshot(
        current_equity_usdt=Decimal("10000"),
        peak_equity_usdt=Decimal("10000"),
        daily_start_equity_usdt=Decimal("10000"),
        daily_pnl_usdt=ZERO,
    )
    # 预算 200U * 安全垫 0.5 = 100U 保证金上限（2x -> 最大名义 200U = 0.004 BTC @ 50000）
    v_snap = VaultRiskSnapshot(
        vault_id="v-cush",
        scheme_code=EarnSchemeCode.L2_ALL_WEATHER,
        initial_principal_usdt=Decimal("200"),
        current_equity_usdt=Decimal("200"),
        peak_equity_usdt=Decimal("200"),
        daily_start_equity_usdt=Decimal("200"),
        available_budget_usdt=Decimal("200"),
        safety_cushion_ratio=Decimal("0.5"),
    )
    res_cush = shield.evaluate(
        _intent(quantity=Decimal("0.005"), leverage=Decimal("2"), price=Decimal("50000")),
        policy=pol,
        account=acct,
        context=RiskEvaluationContext(vault=v_snap),
    )
    assert res_cush.approved
    assert res_cush.was_reduced
    assert res_cush.adjusted_intent is not None
    assert res_cush.adjusted_intent.quantity <= Decimal("0.004")

    # 2. 杠铃双引擎：900 金库 + 200 火箭 (total=1100 -> 10% target_rocket=110 -> 抽回 90U)
    plan = VaultManager.compute_barbell_rebalance(
        vault_equity_usdt=Decimal("900"),
        rocket_equity_usdt=Decimal("200"),
        rocket_ratio_pct=Decimal("10"),
    )
    assert plan.direction == "rocket_to_vault"
    assert plan.transfer_usdt == Decimal("90")

    # 3. 资金规模适配器：30U 小资金请求 50 格网格（最小 5U/格 -> 压缩为 6 格）
    fit = CapitalSizeAdapter.evaluate(
        available_capital_usdt=Decimal("30"),
        scheme_code=EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL,
        min_notional_usdt=Decimal("5"),
        requested_grid_count=50,
    )
    assert fit.compatible
    assert fit.recommended_grid_count == 6
    assert fit.compressed_from_grid_count == 50

    unfit = CapitalSizeAdapter.evaluate(
        available_capital_usdt=Decimal("30"),
        scheme_code=EarnSchemeCode.L2_ALL_WEATHER,
        min_notional_usdt=Decimal("5"),
    )
    assert not unfit.compatible
    assert "l4_rocket_profit_snowball" in unfit.fallback_schemes


def test_l0_l05_l1_scheme_hard_boundaries() -> None:
    shield = _shield()
    acct = AccountRiskSnapshot(
        current_equity_usdt=Decimal("1000"),
        peak_equity_usdt=Decimal("1000"),
        daily_start_equity_usdt=Decimal("1000"),
        daily_pnl_usdt=ZERO,
    )

    # L0 禁止净方向性暴露
    r_l0 = shield.evaluate(
        _intent(market_type=MarketType.SPOT, leverage=ONE, quantity=Decimal("0.001")),
        policy=RiskPolicy.from_earn_scheme(EarnSchemeCode.L0_FIXED_YIELD),
        account=acct,
        context=RiskEvaluationContext(
            vault=VaultRiskSnapshot(
                vault_id="v-l0",
                scheme_code=EarnSchemeCode.L0_FIXED_YIELD,
                initial_principal_usdt=Decimal("1000"),
                current_equity_usdt=Decimal("1000"),
                peak_equity_usdt=Decimal("1000"),
                daily_start_equity_usdt=Decimal("1000"),
                available_budget_usdt=Decimal("1000"),
                current_net_exposure_pct=Decimal("3"),
            )
        ),
    )
    assert r_l0.rule_code == "L0_ZERO_NET_EXPOSURE"

    # L0.5 要求强平距离 >= 30%
    r_l05 = shield.evaluate(
        _intent(leverage=Decimal("3"), quantity=Decimal("0.001")),
        policy=RiskPolicy.from_earn_scheme(EarnSchemeCode.L05_STABLE_CARRY),
        account=acct,
        context=RiskEvaluationContext(
            vault=VaultRiskSnapshot(
                vault_id="v-l05",
                scheme_code=EarnSchemeCode.L05_STABLE_CARRY,
                initial_principal_usdt=Decimal("1000"),
                current_equity_usdt=Decimal("1000"),
                peak_equity_usdt=Decimal("1000"),
                daily_start_equity_usdt=Decimal("1000"),
                available_budget_usdt=Decimal("1000"),
                liquidation_distance_pct=Decimal("22"),
            )
        ),
    )
    assert r_l05.rule_code == "SCHEME_LIQUIDATION_DISTANCE_LOW"

    # L1 仅限白名单 1x 现货
    r_l1 = shield.evaluate(
        _intent(market_type=MarketType.SPOT, leverage=ONE, quantity=Decimal("0.001")),
        policy=RiskPolicy.from_earn_scheme(EarnSchemeCode.L1_EARN_GRID),
        account=acct,
        context=RiskEvaluationContext(
            vault=VaultRiskSnapshot(
                vault_id="v-l1",
                scheme_code=EarnSchemeCode.L1_EARN_GRID,
                initial_principal_usdt=Decimal("1000"),
                current_equity_usdt=Decimal("1000"),
                peak_equity_usdt=Decimal("1000"),
                daily_start_equity_usdt=Decimal("1000"),
                available_budget_usdt=Decimal("1000"),
                is_whitelist_symbol=False,
            )
        ),
    )
    assert r_l1.rule_code == "SCHEME_WHITELIST_ONLY"
