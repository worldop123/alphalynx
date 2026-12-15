"""150+ 官方策略参数模板库（覆盖全策略 × 主流币 × 四档资金 × L0–L4）与资金自动降级适配。"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import EARN_SCHEME_PRESETS, EarnSchemeCode, TradingMode
from alphalynx_shared.types import ZERO

from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.vaults.manager import CapitalSizeAdapter

_SYMBOL_PRICE_PROFILES: dict[str, dict[str, str]] = {
    "BTC/USDT": {"low": "55000", "high": "105000", "step": "0.0001", "ref": "90000"},
    "ETH/USDT": {"low": "1800", "high": "4200", "step": "0.001", "ref": "3000"},
    "SOL/USDT": {"low": "85", "high": "260", "step": "0.01", "ref": "180"},
    "BNB/USDT": {"low": "380", "high": "860", "step": "0.01", "ref": "620"},
    "XRP/USDT": {"low": "1.2", "high": "3.8", "step": "1", "ref": "2.4"},
    "DOGE/USDT": {"low": "0.12", "high": "0.48", "step": "10", "ref": "0.32"},
    "BTC/USDT:USDT": {"low": "55000", "high": "105000", "step": "0.001", "ref": "90000"},
    "ETH/USDT:USDT": {"low": "1800", "high": "4200", "step": "0.01", "ref": "3000"},
    "SOL/USDT:USDT": {"low": "85", "high": "260", "step": "0.1", "ref": "180"},
}

_CAPITAL_TIERS: tuple[tuple[str, Decimal, str], ...] = (
    ("50", Decimal("50"), "50U 微仓入门"),
    ("500", Decimal("500"), "500U 稳健起步"),
    ("5000", Decimal("5000"), "5,000U 进阶组合"),
    ("50000", Decimal("50000"), "50,000U+ 机构配置"),
)


@dataclass(frozen=True, slots=True)
class StrategyParameterTemplate:
    """官方预置参数模板条目（全部通过对应策略 Pydantic 模型严格校验）。"""

    template_id: str
    strategy_key: str
    strategy_name: str
    symbol: str
    capital_tier_tag: str  # 50 | 500 | 5000 | 50000
    min_capital_usdt: Decimal
    earn_tier: str  # L0 | L0.5 | L1 | L2 | L3 | L4 | S1 | S2
    scheme_code: EarnSchemeCode
    trading_mode: TradingMode
    title_zh: str
    description_zh: str
    risk_warning_zh: str
    params: dict[str, Any]
    requested_grid_count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "template_id": self.template_id,
            "strategy_key": self.strategy_key,
            "strategy_name": self.strategy_name,
            "symbol": self.symbol,
            "capital_tier_tag": self.capital_tier_tag,
            "min_capital_usdt": format(self.min_capital_usdt, "f"),
            "earn_tier": self.earn_tier,
            "scheme_code": self.scheme_code.value,
            "trading_mode": self.trading_mode.value,
            "title_zh": self.title_zh,
            "description_zh": self.description_zh,
            "risk_warning_zh": self.risk_warning_zh,
            "params": dict(self.params),
            "requested_grid_count": self.requested_grid_count,
        }


def _scheme_for_tier(earn_tier: str, strategy_key: str) -> EarnSchemeCode:
    if earn_tier == "L0":
        return EarnSchemeCode.L0_FIXED_YIELD
    if earn_tier == "L0.5":
        return EarnSchemeCode.L05_STABLE_CARRY
    if earn_tier == "L1":
        return EarnSchemeCode.L1_EARN_GRID
    if earn_tier == "L2":
        return EarnSchemeCode.L2_ALL_WEATHER
    if earn_tier == "L3":
        return EarnSchemeCode.L3_HUNTER_SWING
    if earn_tier == "L4":
        if "reversal" in strategy_key or "listing" in strategy_key or "hunter" in strategy_key:
            return EarnSchemeCode.L4_ROCKET_RADAR_SNIPER
        if "option" in strategy_key:
            return EarnSchemeCode.L4_ROCKET_OPTION_LOTTO
        return EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL
    if earn_tier == "S1":
        return EarnSchemeCode.S1_BARBELL_DUAL
    if earn_tier == "S2":
        return EarnSchemeCode.S2_AUTOPILOT
    return EarnSchemeCode.L2_ALL_WEATHER


def _pick_default_tier(allowed_tiers: list[str], allowed_modes: list[str]) -> str:
    if allowed_tiers:
        return allowed_tiers[0]
    if "conservative" in allowed_modes:
        return "L1"
    if "steady" in allowed_modes:
        return "L2"
    if "aggressive" in allowed_modes:
        return "L3"
    if "extreme" in allowed_modes:
        return "L4"
    return "L2"


def _customize_params(
    *,
    strategy_key: str,
    defaults: dict[str, Any],
    symbol: str,
    cap_usdt: Decimal,
) -> tuple[dict[str, Any], int | None]:
    p = dict(defaults)
    prof = _SYMBOL_PRICE_PROFILES.get(symbol, _SYMBOL_PRICE_PROFILES["BTC/USDT"])
    ref_px = Decimal(prof["ref"])
    req_grids: int | None = None

    if "lower_price" in p and "upper_price" in p:
        p["lower_price"] = prof["low"]
        p["upper_price"] = prof["high"]
    if "stop_loss_price" in p and p["stop_loss_price"] is not None:
        p["stop_loss_price"] = str(
            (Decimal(prof["low"]) * Decimal("0.88")).quantize(Decimal("0.01"))
        )
    if "stop_loss_lower" in p and p["stop_loss_lower"] is not None:
        p["stop_loss_lower"] = str(
            (Decimal(prof["low"]) * Decimal("0.88")).quantize(Decimal("0.01"))
        )
    if "stop_loss_upper" in p and p["stop_loss_upper"] is not None:
        p["stop_loss_upper"] = str(
            (Decimal(prof["high"]) * Decimal("1.12")).quantize(Decimal("0.01"))
        )
    if "grid_count" in p:
        grids = 5 if cap_usdt <= Decimal("100") else (10 if cap_usdt <= Decimal("1000") else 18)
        p["grid_count"] = grids
        req_grids = grids
    if "order_qty" in p and ref_px > ZERO:
        slice_u = max(Decimal("10"), cap_usdt * Decimal("0.08"))
        step = Decimal(prof["step"])
        raw_qty = max(step, ((slice_u / ref_px) // step) * step)
        p["order_qty"] = str(raw_qty.normalize())
    if "leg_notional_usdt" in p:
        p["leg_notional_usdt"] = str(max(Decimal("25"), cap_usdt * Decimal("0.20")))
    if "order_notional_usdt" in p:
        p["order_notional_usdt"] = str(max(Decimal("25"), cap_usdt * Decimal("0.15")))
    if "target_growth_per_period_usdt" in p:
        p["target_growth_per_period_usdt"] = str(max(Decimal("25"), cap_usdt * Decimal("0.05")))
    if "max_buy_per_period_usdt" in p:
        p["max_buy_per_period_usdt"] = str(max(Decimal("50"), cap_usdt * Decimal("0.15")))
    if "safety_buffer_usdt" in p:
        p["safety_buffer_usdt"] = str(min(Decimal("500"), cap_usdt * Decimal("0.20")))
    if "qty_step" in p:
        p["qty_step"] = prof["step"]
    if strategy_key == "earn_backed_grid" and cap_usdt < Decimal("100"):
        p["earn_api_enabled"] = False
    return p, req_grids


def build_official_template_catalog() -> list[StrategyParameterTemplate]:
    """生成全策略 × 主流币 × 四档资金 × L0–L4 的 150+ 官方校验合格模板库。"""
    registry = get_strategy_registry()
    strategies = registry.list_strategies()
    spot_symbols = ("BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT")
    perp_symbols = ("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT")
    extra_spot = ("XRP/USDT", "DOGE/USDT")

    templates: list[StrategyParameterTemplate] = []
    seen_ids: set[str] = set()

    for meta in strategies:
        s_key = str(meta["key"])
        s_name = str(meta["name"])
        markets = list(meta["supported_markets"])
        is_perp_only = markets == ["linear_perp"]
        base_syms = perp_symbols if is_perp_only else spot_symbols
        earn_tier = _pick_default_tier(
            list(meta.get("allowed_earn_tiers") or []),
            list(meta.get("allowed_trading_modes") or []),
        )
        scheme_code = _scheme_for_tier(earn_tier, s_key)
        spec = EARN_SCHEME_PRESETS[scheme_code]
        allowed_mode_strs = list(meta.get("allowed_trading_modes") or ["steady"])
        t_mode = (
            spec.base_trading_mode
            if spec.base_trading_mode.value in allowed_mode_strs
            else TradingMode(allowed_mode_strs[0])
        )
        defaults = dict(meta.get("default_params") or {})
        guide = meta.get("guide_zh") or {}
        risk_warn = str(
            guide.get("risk") or "历史回测与模板表现不代表未来收益，严格受 Lynx Shield 熔断保护。"
        )

        # 每个策略均以 BTC 主导生成全套 4 档资金（50/500/5000/50000）模板（46*4=184）
        primary_sym = base_syms[0]
        for cap_tag, cap_val, cap_label in _CAPITAL_TIERS:
            slug_sym = primary_sym.split("/")[0].lower()
            tpl_id = f"tpl_{s_key}_{slug_sym}_{cap_tag}"
            if tpl_id not in seen_ids:
                seen_ids.add(tpl_id)
                params, req_grids = _customize_params(
                    strategy_key=s_key,
                    defaults=defaults,
                    symbol=primary_sym,
                    cap_usdt=cap_val,
                )
                registry.instantiate(s_key, params)
                min_cap = max(Decimal(str(meta["min_capital_usdt"])), min(cap_val, Decimal("50")))
                if s_key in (
                    "profit_snowball",
                    "liquidation_reversal",
                    "smart_liquidation_hunter",
                    "new_listing_momentum",
                    "event_driven",
                ):
                    min_cap = min(cap_val, Decimal("20"))
                templates.append(
                    StrategyParameterTemplate(
                        template_id=tpl_id,
                        strategy_key=s_key,
                        strategy_name=s_name,
                        symbol=primary_sym,
                        capital_tier_tag=cap_tag,
                        min_capital_usdt=min_cap,
                        earn_tier=earn_tier,
                        scheme_code=scheme_code,
                        trading_mode=t_mode,
                        title_zh=f"{s_name} · {primary_sym}（{cap_label}）",
                        description_zh=str(guide.get("applicable_market") or s_name),
                        risk_warning_zh=risk_warn,
                        params=params,
                        requested_grid_count=req_grids,
                    )
                )

        # 同时为多币种/热门板块（ETH/SOL/BNB/XRP/DOGE）生成常用 500U / 5000U 档位扩展模板
        extra_pairs = list(base_syms[1:]) + (
            list(extra_spot)
            if s_key
            in ("spot_grid", "smart_dca", "trend_following", "earn_backed_grid", "value_averaging")
            else []
        )
        for sym in extra_pairs:
            for c_tag, c_val in (("500", Decimal("500")), ("5000", Decimal("5000"))):
                slug_sym = sym.split("/")[0].lower()
                tpl_id = f"tpl_{s_key}_{slug_sym}_{c_tag}"
                if tpl_id in seen_ids:
                    continue
                seen_ids.add(tpl_id)
                params, req_grids = _customize_params(
                    strategy_key=s_key,
                    defaults=defaults,
                    symbol=sym,
                    cap_usdt=c_val,
                )
                registry.instantiate(s_key, params)
                templates.append(
                    StrategyParameterTemplate(
                        template_id=tpl_id,
                        strategy_key=s_key,
                        strategy_name=s_name,
                        symbol=sym,
                        capital_tier_tag=c_tag,
                        min_capital_usdt=max(
                            Decimal(str(meta["min_capital_usdt"])), min(c_val, Decimal("50"))
                        ),
                        earn_tier=earn_tier,
                        scheme_code=scheme_code,
                        trading_mode=t_mode,
                        title_zh=f"{s_name} · {sym}（热门板块 {c_tag}U）",
                        description_zh=str(guide.get("applicable_market") or s_name),
                        risk_warning_zh=risk_warn,
                        params=params,
                        requested_grid_count=req_grids,
                    )
                )

    return templates


OFFICIAL_TEMPLATE_CATALOG: list[StrategyParameterTemplate] = build_official_template_catalog()
_TEMPLATES_BY_ID: dict[str, StrategyParameterTemplate] = {
    t.template_id: t for t in OFFICIAL_TEMPLATE_CATALOG
}


def get_template_by_id(template_id: str) -> StrategyParameterTemplate | None:
    return _TEMPLATES_BY_ID.get(template_id)


def adapt_template_for_capital(
    template: StrategyParameterTemplate,
    *,
    available_capital_usdt: Decimal,
    min_notional_usdt: Decimal = Decimal("5"),
) -> dict[str, Any]:
    """联动资金规模适配器检查模板是否可启动；不兼容则自动拦截并给出降级替代模板。"""
    cap_res = CapitalSizeAdapter.evaluate(
        available_capital_usdt=available_capital_usdt,
        scheme_code=template.scheme_code,
        min_notional_usdt=min_notional_usdt,
        requested_grid_count=template.requested_grid_count,
    )
    compatible = cap_res.compatible and (available_capital_usdt >= template.min_capital_usdt)
    adapted_params = dict(template.params)
    reason = cap_res.reason
    if available_capital_usdt < template.min_capital_usdt:
        compatible = False
        reason = (
            f"当前可用资金 {available_capital_usdt}U 低于模板【{template.title_zh}】"
            f"最低启动资金 {template.min_capital_usdt}U，已拦截并为您匹配替代模板"
        )
    elif (
        compatible and cap_res.recommended_grid_count is not None and "grid_count" in adapted_params
    ):
        adapted_params["grid_count"] = cap_res.recommended_grid_count

    alternatives: list[dict[str, Any]] = []
    if not compatible:
        for t in OFFICIAL_TEMPLATE_CATALOG:
            if t.min_capital_usdt <= available_capital_usdt:
                alt_chk = CapitalSizeAdapter.evaluate(
                    available_capital_usdt=available_capital_usdt,
                    scheme_code=t.scheme_code,
                    min_notional_usdt=min_notional_usdt,
                    requested_grid_count=t.requested_grid_count,
                )
                if alt_chk.compatible:
                    alternatives.append(t.to_dict())
            if len(alternatives) >= 4:
                break

    return {
        "template_id": template.template_id,
        "compatible": compatible,
        "capital_tier": cap_res.capital_tier,
        "reason": reason,
        "adapted_params": adapted_params,
        "recommended_grid_count": cap_res.recommended_grid_count,
        "fallback_templates": alternatives,
    }
