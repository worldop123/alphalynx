"""单元测试：5 题资金人格测评、6 大情景剧本、150+ 官方模板、实证衰退下架、AI 人设与自动化库。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.templates import (
    AI_EXPERT_PERSONAS,
    MARKET_PLAYBOOKS,
    OFFICIAL_TEMPLATE_CATALOG,
    QUIZ_QUESTIONS,
    RISK_AND_AUTOMATION_TEMPLATES,
    TemplateEvidenceEvaluator,
    adapt_template_for_capital,
    apply_market_playbook,
    evaluate_capital_quiz,
    get_template_by_id,
)
from alphalynx_shared.enums import AccountEnvironment, EarnSchemeCode, ExchangeId, MarketType


def test_e5_quiz_questions_and_responsible_matching() -> None:
    assert len(QUIZ_QUESTIONS) == 5

    # 1. 极低回撤 + 现金流 -> L0
    res_l0 = evaluate_capital_quiz(
        {
            "capital_tier": "starter_500",
            "max_drawdown_tolerance": "ultra_low",
            "risk_style": "cashflow_yield",
        }
    )
    assert res_l0.recommended_scheme == EarnSchemeCode.L0_FIXED_YIELD
    assert res_l0.requires_risk_disclosure is False

    # 2. 小资金 (<=200U) 搏弹性 -> L4 并强制风险告知
    res_l4 = evaluate_capital_quiz(
        {
            "capital_tier": "micro_50",
            "max_drawdown_tolerance": "high_capped",
            "monitoring_frequency": "active",
            "risk_style": "small_capital_rocket",
        }
    )
    assert res_l4.recommended_scheme == EarnSchemeCode.L4_ROCKET_RADAR_SNIPER
    assert res_l4.requires_risk_disclosure is True

    # 3. 5,000U 想选高弹性 -> 防止整仓归零，引导 S1 杠铃双引擎（90% 金库 + 10% 火箭）
    res_barbell = evaluate_capital_quiz(
        {
            "capital_tier": "growth_5000",
            "max_drawdown_tolerance": "high_capped",
            "risk_style": "small_capital_rocket",
        }
    )
    assert res_barbell.recommended_scheme == EarnSchemeCode.S1_BARBELL_DUAL


def test_e5_playbooks_personas_and_automation_presets() -> None:
    assert len(MARKET_PLAYBOOKS) == 6
    expected_pb = {
        "bull_main_wave",
        "choppy_monkey_arb",
        "bear_defensive_shield",
        "black_swan_wick_hunter",
        "rate_cut_liquidity_easing",
        "macro_event_high_vol",
    }
    assert set(MARKET_PLAYBOOKS.keys()) == expected_pb
    for code, pb in MARKET_PLAYBOOKS.items():
        total_w = sum(Decimal(item["weight_pct"]) for item in pb.strategy_weights)
        assert total_w == Decimal("100"), f"{code} 权重之和应为 100%"
        applied = apply_market_playbook(code, capital_usdt=Decimal("5000"))
        assert len(applied["allocated_strategies"]) == len(pb.strategy_weights)

    # 5 套 AI 专家人设
    assert len(AI_EXPERT_PERSONAS) == 5
    for code, p in AI_EXPERT_PERSONAS.items():
        w_sum = sum(Decimal(v) for v in p["expert_weights"].values())
        assert w_sum == Decimal("1.00"), f"人设 {code} 专家权重之和应为 1"

    # 30+ 风控与自动化预设模板
    assert len(RISK_AND_AUTOMATION_TEMPLATES) >= 30
    codes = {t["code"] for t in RISK_AND_AUTOMATION_TEMPLATES}
    assert "cpi_pre_30m_1x" in codes
    assert "funding_3periods_overheat_trim" in codes
    assert "weekend_low_liquidity_guard" in codes
    assert "profit_lockbox_auto_sweep" in codes


def test_e5_catalog_150_plus_and_capital_adaptation_guard() -> None:
    assert len(OFFICIAL_TEMPLATE_CATALOG) >= 150
    reg = get_strategy_registry()
    tiers_seen = {t.capital_tier_tag for t in OFFICIAL_TEMPLATE_CATALOG}
    assert tiers_seen == {"50", "500", "5000", "50000"}

    forbidden = ("稳赚", "保本", "零风险", "必赚")
    for tpl in OFFICIAL_TEMPLATE_CATALOG:
        inst = reg.instantiate(tpl.strategy_key, tpl.params)
        assert inst.metadata.key == tpl.strategy_key
        txt = f"{tpl.title_zh} {tpl.description_zh} {tpl.risk_warning_zh}"
        for bad in forbidden:
            assert bad not in txt

    # 小资金适配：30U 尝试 5000U 大额模板 -> 必须拦截并给出兼容替代模板
    big_tpl = get_template_by_id("tpl_spot_grid_btc_5000")
    assert big_tpl is not None
    rejected = adapt_template_for_capital(
        big_tpl,
        available_capital_usdt=Decimal("30"),
        min_notional_usdt=Decimal("10"),
    )
    assert rejected["compatible"] is False
    assert len(rejected["fallback_templates"]) >= 1

    # 60U 启动 50U 档 10 格网格（min_notional=10 -> 最多 6 格）或 200U 启动 200U 10 格压缩
    grid_tpl = get_template_by_id("tpl_spot_grid_btc_500")
    assert grid_tpl is not None
    # 用 200U 启动要求 min_notional=30U -> 只能放 6 格（原 10 格被压缩为 6 格）
    compressed = adapt_template_for_capital(
        grid_tpl,
        available_capital_usdt=Decimal("200"),
        min_notional_usdt=Decimal("30"),
    )
    assert compressed["compatible"] is True
    assert compressed["recommended_grid_count"] == 6
    assert compressed["adapted_params"]["grid_count"] == 6


async def test_e5_weekly_rolling_backtest_and_decay_demotion() -> None:
    ev = TemplateEvidenceEvaluator()

    # 1. 衰退判定：近 90 天夏普转负且回撤超过历史极值 -> 自动标记 "暂不推荐（策略衰退）" 并降权
    decayed = ev.evaluate_metrics(
        template_id="tpl_trend_following_btc_500",
        strategy_key="trend_following",
        rolling_90d_return_pct=Decimal("-18.5"),
        rolling_365d_return_pct=Decimal("12.0"),
        rolling_90d_drawdown_pct=Decimal("24.0"),
        historical_max_drawdown_pct=Decimal("18.0"),
        rolling_90d_sharpe=Decimal("-0.65"),
        walk_forward_score=Decimal("0.28"),
        shadow_30d_return_pct=Decimal("-6.2"),
        shadow_drawdown_pct=Decimal("19.5"),
    )
    assert decayed.recommendation_status == "demoted_decay"
    assert decayed.is_featured is False
    assert decayed.rank_weight < 20
    assert decayed.demotion_reason_zh is not None
    assert "暂不推荐（策略衰退）" in decayed.demotion_reason_zh

    # 2. 真实 BacktestEngine 驱动每周滚动回测与样本外 Walk-Forward 刷新
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    bars: list[NormalizedKline] = []
    px = Decimal("80000")
    for i in range(120):
        step = Decimal("120") if i % 3 != 0 else Decimal("-90")
        px = max(Decimal("50000"), px + step)
        open_ms = int((t0 + timedelta(days=i)).timestamp() * 1000)
        bars.append(
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.DEMO,
                market_type=MarketType.SPOT,
                symbol="BTC/USDT",
                timeframe="1d",
                open_time_ms=open_ms,
                open=px,
                high=px * Decimal("1.01"),
                low=px * Decimal("0.99"),
                close=px,
                volume=Decimal("500"),
                is_closed=True,
            )
        )
    tpl_a = get_template_by_id("tpl_spot_grid_btc_500")
    tpl_b = get_template_by_id("tpl_value_averaging_btc_500")
    assert tpl_a is not None and tpl_b is not None
    weekly = await ev.run_weekly_evidence_refresh(
        bars=bars,
        templates=[tpl_a, tpl_b],
    )
    assert len(weekly) == 2
    assert all(r.template_id in {tpl_a.template_id, tpl_b.template_id} for r in weekly)
