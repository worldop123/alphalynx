"""资金人格测评（5 题）、6 大市场情景剧本库与 5 套 AI 专家人设模板。"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import (
    EARN_SCHEME_PRESETS,
    EarnSchemeCode,
    TradingMode,
    is_l4_rocket_scheme,
)
from alphalynx_shared.exceptions import NotFoundError

from alphalynx_engine.vaults.manager import CapitalSizeAdapter

# ======================================================================
# 1. 资金人格测评（5 题互动问卷）
# ======================================================================
QUIZ_QUESTIONS: list[dict[str, Any]] = [
    {
        "id": "capital_tier",
        "order": 1,
        "title": "本次计划投入该交易仓位的资金规模约为？",
        "options": [
            {
                "value": "micro_50",
                "label": "20 – 200 USDT（小资金试炼/火箭探索）",
                "capital_usdt": "100",
            },
            {
                "value": "starter_500",
                "label": "200 – 1,000 USDT（稳健起步）",
                "capital_usdt": "500",
            },
            {
                "value": "growth_5000",
                "label": "1,000 – 10,000 USDT（进阶组合配置）",
                "capital_usdt": "5000",
            },
            {
                "value": "pro_50000",
                "label": "10,000 USDT 以上（机构级多策略配置）",
                "capital_usdt": "20000",
            },
        ],
    },
    {
        "id": "max_drawdown_tolerance",
        "order": 2,
        "title": "账面最大可承受的临时回撤范围是？",
        "options": [
            {"value": "ultra_low", "label": "极敏感：希望控制在 2% – 4% 以内"},
            {"value": "low", "label": "较低：可接受 5% – 10% 阶段波动"},
            {"value": "medium", "label": "中等：可接受 12% – 25% 趋势波段回撤"},
            {
                "value": "high_capped",
                "label": "高弹性：专设小额隔离仓可承受最高 40% 回撤（亏完止损）",
            },
        ],
    },
    {
        "id": "horizon",
        "order": 3,
        "title": "您的预期资金运作周期是？",
        "options": [
            {"value": "short", "label": "短期抓机会（几天至数周）"},
            {"value": "medium", "label": "中期波段与套利（1 – 3 个月）"},
            {"value": "long", "label": "长期稳健滚雪球（3 个月以上）"},
        ],
    },
    {
        "id": "monitoring_frequency",
        "order": 4,
        "title": "日常看盘与管理机器人的频率？",
        "options": [
            {"value": "hands_off", "label": "基本不盯盘，希望全自动低频省心"},
            {"value": "daily", "label": "每日看 1-2 次通知简报即可"},
            {"value": "active", "label": "经常盯盘，结合雷达/热点手动介入或调参"},
        ],
    },
    {
        "id": "risk_style",
        "order": 5,
        "title": "最契合您当前诉求的赚U目标定位？",
        "options": [
            {"value": "cashflow_yield", "label": "现金流打底：活期生息、期现基差与费率套利"},
            {
                "value": "all_weather_barbell",
                "label": "守正出奇：大资金稳健为主，配少量资金搏高弹性（杠铃）",
            },
            {"value": "ai_autopilot", "label": "交给 Lynx Council AI 按市场周期动态调配策略权重"},
            {"value": "small_capital_rocket", "label": "小资金独立隔离仓搏取高倍突破收益"},
        ],
    },
]


@dataclass(frozen=True, slots=True)
class CapitalQuizEvaluation:
    """资金人格测评输出：推荐方案、历史回撤区间提示与一键部署包。"""

    recommended_scheme: EarnSchemeCode
    scheme_label_zh: str
    tier_label: str
    trading_mode: TradingMode
    historical_drawdown_range_pct: str
    risk_sources_zh: str
    drawdown_boundary_zh: str
    requires_risk_disclosure: bool
    capital_tier: str
    recommended_template_ids: tuple[str, ...]
    suggested_vault_name: str
    default_lockbox_pct: Decimal
    summary_zh: str


def evaluate_capital_quiz(answers: dict[str, Any]) -> CapitalQuizEvaluation:
    """根据 5 题测评结果匹配最负责任的 L0–L4/S1/S2 赚U方案并联动资金规模约束。"""
    cap_raw = str(answers.get("capital_tier", "starter_500"))
    dd_tol = str(answers.get("max_drawdown_tolerance", "low"))
    horizon = str(answers.get("horizon", "medium"))
    freq = str(answers.get("monitoring_frequency", "daily"))
    style = str(answers.get("risk_style", "all_weather_barbell"))

    cap_map = {
        "micro_50": Decimal("100"),
        "starter_500": Decimal("500"),
        "growth_5000": Decimal("5000"),
        "pro_50000": Decimal("25000"),
    }
    capital_usdt = cap_map.get(cap_raw, Decimal(str(answers.get("capital_usdt", "500"))))
    cap_tier = CapitalSizeAdapter.classify_tier(capital_usdt)

    # 核心决策树：严守小资金与回撤边界
    if dd_tol == "ultra_low":
        scheme = (
            EarnSchemeCode.L0_FIXED_YIELD
            if style == "cashflow_yield" or capital_usdt < Decimal("500")
            else EarnSchemeCode.L05_STABLE_CARRY
        )
    elif style == "ai_autopilot" and capital_usdt >= Decimal("200"):
        scheme = EarnSchemeCode.S2_AUTOPILOT
    elif (
        dd_tol == "high_capped"
        or style == "small_capital_rocket"
        or (capital_usdt <= Decimal("200") and horizon == "short")
    ):
        if capital_usdt <= Decimal("200"):
            scheme = (
                EarnSchemeCode.L4_ROCKET_RADAR_SNIPER
                if freq == "active"
                else EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL
            )
        else:
            # 超过 200U 严禁整仓直进 L4，强制引导 S1 杠铃隔离（90% 金库 + 10% 火箭）
            scheme = EarnSchemeCode.S1_BARBELL_DUAL
    elif style == "all_weather_barbell" and capital_usdt >= Decimal("500"):
        scheme = EarnSchemeCode.S1_BARBELL_DUAL
    elif dd_tol == "low":
        scheme = (
            EarnSchemeCode.L1_EARN_GRID
            if horizon in ("medium", "long")
            else EarnSchemeCode.L05_STABLE_CARRY
        )
    elif dd_tol == "medium":
        scheme = (
            EarnSchemeCode.L2_ALL_WEATHER
            if style != "small_capital_rocket"
            else EarnSchemeCode.L3_HUNTER_SWING
        )
    else:
        scheme = EarnSchemeCode.L2_ALL_WEATHER

    spec = EARN_SCHEME_PRESETS[scheme]
    # 使用 CapitalSizeAdapter 二次兜底兼容检查
    chk = CapitalSizeAdapter.evaluate(available_capital_usdt=capital_usdt, scheme_code=scheme)
    if not chk.compatible and chk.fallback_schemes:
        scheme = EarnSchemeCode(chk.fallback_schemes[0])
        spec = EARN_SCHEME_PRESETS[scheme]

    dd_ranges: dict[EarnSchemeCode, str] = {
        EarnSchemeCode.L0_FIXED_YIELD: "历史参考回撤约 0.2% – 1.8%（硬熔断上限 2%）",
        EarnSchemeCode.L05_STABLE_CARRY: "历史参考回撤约 0.8% – 3.5%（硬熔断上限 4%）",
        EarnSchemeCode.L1_EARN_GRID: "历史参考回撤约 2.5% – 7.5%（硬熔断上限 8%）",
        EarnSchemeCode.L2_ALL_WEATHER: "历史参考回撤约 5% – 14%（硬熔断上限 15%）",
        EarnSchemeCode.L3_HUNTER_SWING: "历史参考回撤约 10% – 23%（硬熔断上限 25%）",
        EarnSchemeCode.L4_ROCKET_OPTION_LOTTO: "单期最高可能回撤 100% 权利金（物理隔离 ≤200U）",
        EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL: "历史参考回撤 15% – 40%（触发即 7 天冷静期）",
        EarnSchemeCode.L4_ROCKET_RADAR_SNIPER: "历史参考回撤 15% – 40%（触发即 7 天冷静期）",
        EarnSchemeCode.S1_BARBELL_DUAL: "组合综合回撤通常控制在 4% – 11%（90% 金库护底）",
        EarnSchemeCode.S2_AUTOPILOT: "AI 按市场体制动态限仓，回撤阈值 5%–12% 可设",
    }
    tpl_map: dict[EarnSchemeCode, tuple[str, ...]] = {
        EarnSchemeCode.L0_FIXED_YIELD: ("tpl_earn_sweeper_btc_5000", "tpl_basis_rollover_btc_5000"),
        EarnSchemeCode.L05_STABLE_CARRY: (
            "tpl_funding_rotation_btc_5000",
            "tpl_cross_exchange_funding_eth_5000",
        ),
        EarnSchemeCode.L1_EARN_GRID: (
            "tpl_earn_backed_grid_btc_500",
            "tpl_value_averaging_eth_500",
        ),
        EarnSchemeCode.L2_ALL_WEATHER: (
            "tpl_multi_asset_trend_btc_5000",
            "tpl_vol_target_overlay_eth_5000",
            "tpl_option_wheel_btc_5000",
        ),
        EarnSchemeCode.L3_HUNTER_SWING: (
            "tpl_cross_sectional_momentum_sol_5000",
            "tpl_option_iron_condor_btc_5000",
        ),
        EarnSchemeCode.L4_ROCKET_OPTION_LOTTO: ("tpl_covered_call_btc_50",),
        EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL: ("tpl_profit_snowball_btc_50",),
        EarnSchemeCode.L4_ROCKET_RADAR_SNIPER: ("tpl_liquidation_reversal_btc_50",),
        EarnSchemeCode.S1_BARBELL_DUAL: (
            "tpl_earn_backed_grid_btc_5000",
            "tpl_profit_snowball_btc_50",
        ),
        EarnSchemeCode.S2_AUTOPILOT: (
            "tpl_ai_regime_switcher_btc_5000",
            "tpl_dynamic_kelly_allocator_btc_5000",
        ),
    }
    is_l4 = is_l4_rocket_scheme(scheme)
    summary = (
        f"匹配方案为【{spec.label_zh}】（最大杠杆 {spec.max_leverage}x，单日熔断 "
        f"{spec.daily_loss_limit_pct}%，总回撤熔断 {spec.max_drawdown_limit_pct}%）。"
        + (
            " 该方案需签署风险告知并物理隔离资金仓运行。"
            if is_l4
            else " 建议配合利润保险箱按期锁盈。"
        )
    )
    return CapitalQuizEvaluation(
        recommended_scheme=scheme,
        scheme_label_zh=spec.label_zh,
        tier_label=spec.tier_label,
        trading_mode=spec.base_trading_mode,
        historical_drawdown_range_pct=dd_ranges.get(scheme, "历史回撤受熔断阈值刚性约束"),
        risk_sources_zh=spec.risk_sources_zh,
        drawdown_boundary_zh=spec.drawdown_boundary_zh,
        requires_risk_disclosure=spec.requires_risk_disclosure,
        capital_tier=cap_tier,
        recommended_template_ids=tpl_map.get(scheme, ("tpl_spot_grid_btc_500",)),
        suggested_vault_name=f"{spec.tier_label} · 灵犀智能仓",
        default_lockbox_pct=spec.default_lockbox_pct,
        summary_zh=summary,
    )


# ======================================================================
# 2. 6 大市场情景剧本库（Market Playbooks）
# ======================================================================
@dataclass(frozen=True, slots=True)
class MarketPlaybook:
    """一键切换的市场情景剧本：打包多策略权重 + 专属风控参数 + IF→THEN 联动规则。"""

    code: str
    name_zh: str
    subtitle_zh: str
    applicable_regime: str
    recommended_scheme: EarnSchemeCode
    trading_mode: TradingMode
    strategy_weights: tuple[dict[str, str], ...]
    risk_overrides: dict[str, str]
    automation_rules: tuple[dict[str, Any], ...]
    risk_warning_zh: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name_zh": self.name_zh,
            "subtitle_zh": self.subtitle_zh,
            "applicable_regime": self.applicable_regime,
            "recommended_scheme": self.recommended_scheme.value,
            "trading_mode": self.trading_mode.value,
            "strategy_weights": [dict(x) for x in self.strategy_weights],
            "risk_overrides": dict(self.risk_overrides),
            "automation_rules": [dict(r) for r in self.automation_rules],
            "risk_warning_zh": self.risk_warning_zh,
        }


MARKET_PLAYBOOKS: dict[str, MarketPlaybook] = {
    "bull_main_wave": MarketPlaybook(
        code="bull_main_wave",
        name_zh="牛市主升浪剧本",
        subtitle_zh="顺势 CTA + 横截面领涨龙头 + 正向费率套利吃息，配合回撤阶梯移动止盈",
        applicable_regime="trending_up",
        recommended_scheme=EarnSchemeCode.L2_ALL_WEATHER,
        trading_mode=TradingMode.BALANCED,
        strategy_weights=(
            {"strategy_key": "multi_asset_trend", "weight_pct": "40", "role": "主升浪趋势主引擎"},
            {
                "strategy_key": "cross_sectional_momentum",
                "weight_pct": "30",
                "role": "强者恒强龙头轮动",
            },
            {"strategy_key": "funding_rotation", "weight_pct": "20", "role": "牛市高费率套利增厚"},
            {"strategy_key": "earn_sweeper", "weight_pct": "10", "role": "闲置缓冲吃息"},
        ),
        risk_overrides={
            "max_leverage": "4",
            "risk_per_trade_pct": "2.0",
            "daily_loss_limit_pct": "4.0",
            "max_drawdown_limit_pct": "15.0",
        },
        automation_rules=(
            {
                "name": "资金费率连续过热降杠杆",
                "metric": "funding_rate_annual_pct",
                "cmp": ">=",
                "value": "80",
                "action": "reduce_leverage_half",
            },
            {
                "name": "浮盈倍增自动划入利润保险箱",
                "metric": "vault_return_pct",
                "cmp": ">=",
                "value": "20",
                "action": "lockbox_sweep",
            },
        ),
        risk_warning_zh="牛市多头拥挤后的骤跌去杠杆插针往往来势极猛，禁止满杠杆追高并须定期锁盈入保险箱。",
    ),
    "choppy_monkey_arb": MarketPlaybook(
        code="choppy_monkey_arb",
        name_zh="震荡猴市套利剧本",
        subtitle_zh="生息现货网格 + 期权铁鹰收 Theta + 配对均值回归 + 周末低波网格",
        applicable_regime="ranging",
        recommended_scheme=EarnSchemeCode.L1_EARN_GRID,
        trading_mode=TradingMode.STEADY,
        strategy_weights=(
            {
                "strategy_key": "earn_backed_grid",
                "weight_pct": "40",
                "role": "区间高抛低吸+理财生息",
            },
            {"strategy_key": "pairs_trading", "weight_pct": "25", "role": "强相关双币价差回归"},
            {
                "strategy_key": "option_iron_condor",
                "weight_pct": "20",
                "role": "封顶亏损收割 Theta",
            },
            {"strategy_key": "weekend_low_vol_grid", "weight_pct": "15", "role": "周末低波周转"},
        ),
        risk_overrides={
            "max_leverage": "2",
            "risk_per_trade_pct": "1.5",
            "daily_loss_limit_pct": "2.5",
            "max_drawdown_limit_pct": "9.0",
        },
        automation_rules=(
            {
                "name": "放量真突破震荡箱体即暂停网格",
                "metric": "adx_14",
                "cmp": ">",
                "value": "35",
                "action": "pause_grid_bots",
            },
        ),
        risk_warning_zh="一旦盘整结束转入强单边下跌突破箱体，网格与铁鹰可能同时触发止损线。",
    ),
    "bear_defensive_shield": MarketPlaybook(
        code="bear_defensive_shield",
        name_zh="阴跌熊市防守剧本",
        subtitle_zh="活期理财底座 + 零杠杆正基差 + 价值平均缓慢吸筹，绝不逆势死扛合约多单",
        applicable_regime="trending_down",
        recommended_scheme=EarnSchemeCode.L0_FIXED_YIELD,
        trading_mode=TradingMode.CONSERVATIVE,
        strategy_weights=(
            {"strategy_key": "earn_sweeper", "weight_pct": "50", "role": "高比例现金生息避险"},
            {"strategy_key": "basis_rollover", "weight_pct": "25", "role": "零方向敞口固定收益"},
            {"strategy_key": "value_averaging", "weight_pct": "15", "role": "严控上限的长期定投"},
            {
                "strategy_key": "strategy_decay_monitor",
                "weight_pct": "10",
                "role": "全局衰退降权保护",
            },
        ),
        risk_overrides={
            "max_leverage": "1",
            "risk_per_trade_pct": "1.0",
            "daily_loss_limit_pct": "1.5",
            "max_drawdown_limit_pct": "5.0",
        },
        automation_rules=(
            {
                "name": "BTC 急跌自动暂停所有做多机器人",
                "metric": "change_1h_pct",
                "cmp": "<=",
                "value": "-3.0",
                "action": "pause_long_bots",
            },
        ),
        risk_warning_zh="流动性枯竭极端熊市可能出现稳定币脱锚或期现负基差短期浮亏，仍需分散平台。",
    ),
    "black_swan_wick_hunter": MarketPlaybook(
        code="black_swan_wick_hunter",
        name_zh="黑天鹅插针抄底剧本",
        subtitle_zh="严格隔离少量预算：瀑布分批接针（带时间止损）+ 爆仓簇衰竭反转",
        applicable_regime="high_volatility",
        recommended_scheme=EarnSchemeCode.L3_HUNTER_SWING,
        trading_mode=TradingMode.AGGRESSIVE,
        strategy_weights=(
            {
                "strategy_key": "smart_liquidation_hunter",
                "weight_pct": "50",
                "role": "带时间止损分批接针",
            },
            {
                "strategy_key": "liquidation_reversal",
                "weight_pct": "30",
                "role": "强平簇衰竭流动性反弹",
            },
            {
                "strategy_key": "vol_target_overlay",
                "weight_pct": "20",
                "role": "高波动动态封顶仓位",
            },
        ),
        risk_overrides={
            "max_leverage": "5",
            "risk_per_trade_pct": "2.0",
            "daily_loss_limit_pct": "6.0",
            "max_drawdown_limit_pct": "18.0",
        },
        automation_rules=(
            {
                "name": "极端 5 分钟跌幅 > 5% 触发熔断静默",
                "metric": "btc_5m_abs_change_pct",
                "cmp": ">=",
                "value": "5.0",
                "action": "block_new_aggressive_entries",
            },
        ),
        risk_warning_zh="极端崩盘往往伴随二段/三段踩踏与交易所卡顿滑点，必须使用固定时间止损与隔离仓。",
    ),
    "rate_cut_liquidity_easing": MarketPlaybook(
        code="rate_cut_liquidity_easing",
        name_zh="降息/流动性宽松剧本",
        subtitle_zh="S1 杠铃配置：多币趋势 + 期权买波/车轮 + 资金费率轮动共享宏观流动性溢出",
        applicable_regime="macro_easing",
        recommended_scheme=EarnSchemeCode.S1_BARBELL_DUAL,
        trading_mode=TradingMode.BALANCED,
        strategy_weights=(
            {
                "strategy_key": "multi_asset_trend",
                "weight_pct": "35",
                "role": "多板块流动性趋势配置",
            },
            {"strategy_key": "option_wheel", "weight_pct": "25", "role": "持币+备兑车轮双收"},
            {"strategy_key": "funding_rotation", "weight_pct": "25", "role": "高情绪资金费率捕捉"},
            {
                "strategy_key": "dynamic_kelly_allocator",
                "weight_pct": "15",
                "role": "1/4凯利动态调权",
            },
        ),
        risk_overrides={
            "max_leverage": "3",
            "risk_per_trade_pct": "2.0",
            "daily_loss_limit_pct": "3.5",
            "max_drawdown_limit_pct": "14.0",
        },
        automation_rules=(
            {
                "name": "预期兑现回撤超 8% 自动切回稳健模式",
                "metric": "vault_drawdown_pct",
                "cmp": ">=",
                "value": "8.0",
                "action": "switch_mode_steady",
            },
        ),
        risk_warning_zh="谨防市场提前计价降息并在决议落地后“买预期卖事实”剧烈洗盘。",
    ),
    "macro_event_high_vol": MarketPlaybook(
        code="macro_event_high_vol",
        name_zh="宏观事件高波博弈剧本",
        subtitle_zh="CPI / FOMC / 非农窗口：VRP 买波/跨式突破 + 宏观事件驱动 + 会前降杠杆保护",
        applicable_regime="event_volatility",
        recommended_scheme=EarnSchemeCode.L3_HUNTER_SWING,
        trading_mode=TradingMode.BALANCED,
        strategy_weights=(
            {"strategy_key": "event_driven", "weight_pct": "40", "role": "事件窗口快速方向介入"},
            {
                "strategy_key": "option_volatility_arb",
                "weight_pct": "35",
                "role": "IV/RV 溢价及突破博弈",
            },
            {
                "strategy_key": "vol_target_overlay",
                "weight_pct": "25",
                "role": "自动控波压缩事件尾部风险",
            },
        ),
        risk_overrides={
            "max_leverage": "3",
            "risk_per_trade_pct": "1.5",
            "daily_loss_limit_pct": "4.0",
            "max_drawdown_limit_pct": "12.0",
        },
        automation_rules=(
            {
                "name": "CPI/FOMC 发布前 30 分钟强制降为 1x 杠杆",
                "metric": "macro_countdown_min",
                "cmp": "<=",
                "value": "30",
                "action": "clamp_leverage_1x",
            },
        ),
        risk_warning_zh=(
            "数据公布 1 分钟内多空双向扫针极频繁，价差极大，建议严格限价并缩减名义规模。"
        ),
    ),
}


def apply_market_playbook(code: str, *, capital_usdt: Decimal) -> dict[str, Any]:
    """一键应用指定市场情景剧本，并按用户资金规模分配各个子策略绝对 USDT 预算。"""
    pb = MARKET_PLAYBOOKS.get(code)
    if pb is None:
        raise NotFoundError(f"未找到市场情景剧本: {code}")
    cap_chk = CapitalSizeAdapter.evaluate(
        available_capital_usdt=capital_usdt,
        scheme_code=pb.recommended_scheme,
    )
    allocations = []
    for item in pb.strategy_weights:
        w = Decimal(item["weight_pct"])
        alloc_usdt = (capital_usdt * w / Decimal("100")).quantize(Decimal("0.01"))
        allocations.append({**item, "allocated_usdt": str(alloc_usdt)})
    return {
        "playbook": pb.to_dict(),
        "capital_compatible": cap_chk.compatible,
        "capital_reason": cap_chk.reason,
        "fallback_schemes": list(cap_chk.fallback_schemes),
        "allocated_strategies": allocations,
    }


# ======================================================================
# 3. 5 套 AI 专家人设模板（Lynx Council 一键切换）
# ======================================================================
AI_EXPERT_PERSONAS: dict[str, dict[str, Any]] = {
    "wall_street_risk_guard": {
        "code": "wall_street_risk_guard",
        "icon": "🛡️",
        "name_zh": "华尔街保守风控派",
        "subtitle_zh": "把回撤放在第一位，疑罪从无、宁可踏空绝不冒险",
        "expert_weights": {
            "technical_analyst": "0.15",
            "derivatives_flow": "0.15",
            "macro_volatility": "0.25",
            "risk_skeptic": "0.45",
        },
        "min_confidence_threshold": 82,
        "max_risk_tier": "L1",
        "prompt_style_zh": (
            "强调尾部风险、相关性突变、流动性深度缺口与止损滑点压力，高门槛放行信号。"
        ),
    },
    "trend_momentum_hunter": {
        "code": "trend_momentum_hunter",
        "icon": "📈",
        "name_zh": "顺势趋势动量派",
        "subtitle_zh": "跟随主升/主跌浪核心结构，截断亏损让利润奔跑",
        "expert_weights": {
            "technical_analyst": "0.45",
            "derivatives_flow": "0.25",
            "macro_volatility": "0.15",
            "risk_skeptic": "0.15",
        },
        "min_confidence_threshold": 70,
        "max_risk_tier": "L3",
        "prompt_style_zh": "聚焦多周期均线共振、放量突破确认与移动止损跟踪，回避抄底猜顶。",
    },
    "mean_reversion_arbitrageur": {
        "code": "mean_reversion_arbitrageur",
        "icon": "⚖️",
        "name_zh": "均值回归套利派",
        "subtitle_zh": "专注价格/费率/IV 统计偏离与高胜率区间回归",
        "expert_weights": {
            "technical_analyst": "0.25",
            "derivatives_flow": "0.40",
            "macro_volatility": "0.20",
            "risk_skeptic": "0.15",
        },
        "min_confidence_threshold": 74,
        "max_risk_tier": "L2",
        "prompt_style_zh": (
            "优先评估布林带Z值偏离、资金费率均值回归空间与期权 VRP 正溢价套利性价比。"
        ),
    },
    "onchain_macro_whale": {
        "code": "onchain_macro_whale",
        "icon": "🐋",
        "name_zh": "链上资金宏观派",
        "subtitle_zh": "自上而下追踪流动性周期、稳定币流入与主力持仓异动",
        "expert_weights": {
            "technical_analyst": "0.15",
            "derivatives_flow": "0.35",
            "macro_volatility": "0.35",
            "risk_skeptic": "0.15",
        },
        "min_confidence_threshold": 72,
        "max_risk_tier": "L2",
        "prompt_style_zh": "结合美债/DXY/ETF净流入与链上大额充值提现异动研判中期配置权重。",
    },
    "aggressive_contrarian_sniper": {
        "code": "aggressive_contrarian_sniper",
        "icon": "⚡",
        "name_zh": "激进逆向猎手派",
        "subtitle_zh": "专供小额 L3/L4 隔离仓，捕捉爆仓极端踩踏后的快进快出",
        "expert_weights": {
            "technical_analyst": "0.20",
            "derivatives_flow": "0.45",
            "macro_volatility": "0.15",
            "risk_skeptic": "0.20",
        },
        "min_confidence_threshold": 68,
        "max_risk_tier": "L4",
        "prompt_style_zh": (
            "重点分析全网爆仓集群、插针盘口深度失衡与高盈亏比右侧确认点，强制固定硬止损。"
        ),
    },
}
