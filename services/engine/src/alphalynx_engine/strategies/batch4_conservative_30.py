"""内置策略库 3.0 — 第一批保守类 8 个高阶策略（L0 / L0.5 / L1 / S1）。

包含策略：
1. earn_backed_grid: 生息现货网格
2. funding_rotation: 多币资金费率轮动套利
3. cross_exchange_funding: 跨所资金费率差套利
4. basis_rollover: 期现基差 + 自动展期
5. option_wheel: 期权车轮策略（CSP -> 接币 -> Covered Call）
6. earn_sweeper: 理财自动清扫器
7. dual_investment_picker: 双币投资智能选择器
8. value_averaging: 价值平均定投
"""

from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.enums import ExchangeId, MarketType, OrderSide, OrderType, TradingMode
from alphalynx_shared.types import HUNDRED, ONE, ZERO
from pydantic import BaseModel, Field, model_validator

from alphalynx_engine.core.events import BarEvent, FundingEvent, TimerEvent
from alphalynx_engine.core.strategy import BaseStrategy, StrategyMetadata

_BPS_DIVISOR = Decimal("10000")
_HOURS_PER_YEAR = Decimal("8760")
_DAYS_PER_YEAR = Decimal("365")


def _dec(raw: Any, default: Decimal = ZERO) -> Decimal:
    if isinstance(raw, Decimal):
        return raw
    if raw is None:
        return default
    return Decimal(str(raw))


def _step_down(value: Decimal, step: Decimal) -> Decimal:
    if step <= ZERO:
        return value
    return ((value // step) * step).quantize(step.normalize())


def _select_option_leg(
    chain: list[dict[str, Any]],
    *,
    option_type: Literal["call", "put"],
    target_delta: Decimal,
    min_dte_days: int,
    max_dte_days: int,
) -> dict[str, Any] | None:
    candidates: list[tuple[Decimal, dict[str, Any]]] = []
    for item in chain:
        right = str(item.get("option_type") or item.get("right") or "").lower()
        if right != option_type:
            continue
        dte = int(item.get("dte_days", 0))
        if dte < min_dte_days or dte > max_dte_days:
            continue
        delta_abs = abs(_dec(item.get("delta")))
        if delta_abs <= ZERO:
            continue
        candidates.append((abs(delta_abs - target_delta), item))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[0][1]


# ======================================================================
# 1. earn_backed_grid 生息现货网格
# ======================================================================
class EarnBackedGridParams(BaseModel):
    """生息现货网格参数：待成交闲置买单资金自动计入活期生息池并在近价触发赎回。"""

    lower_price: Decimal = Field(default=Decimal("55000"), gt=ZERO, description="网格下边界")
    upper_price: Decimal = Field(default=Decimal("105000"), gt=ZERO, description="网格上边界")
    grid_count: int = Field(default=10, ge=2, le=120, description="网格切分数")
    order_qty: Decimal = Field(default=Decimal("0.002"), gt=ZERO, description="单格下单数量")
    redeem_buffer_grids: int = Field(
        default=2, ge=1, le=10, description="距离当前价几格内释放闲置理财为可用挂单"
    )
    earn_api_enabled: bool = Field(
        default=True, description="是否具备交易所理财直连权限，关闭或无权限时输出模拟额度提示"
    )
    assumed_earn_apy_pct: Decimal = Field(
        default=Decimal("4.5"), ge=ZERO, le=Decimal("50"), description="活期理财参考年化%"
    )
    stop_loss_price: Decimal | None = Field(
        default=Decimal("48000"), gt=ZERO, description="整体底部保护止损价"
    )

    @model_validator(mode="after")
    def _check_bounds(self) -> "EarnBackedGridParams":
        if self.lower_price >= self.upper_price:
            raise ValueError("lower_price 必须小于 upper_price")
        return self


class EarnBackedGridStrategy(BaseStrategy[EarnBackedGridParams]):
    """earn_backed_grid：震荡价差 + 待成交区活期生息双轮增厚策略。"""

    params_model = EarnBackedGridParams
    metadata = StrategyMetadata(
        key="earn_backed_grid",
        name="生息现货网格",
        category="grid",
        supported_markets=(MarketType.SPOT,),
        risk_level="low",
        min_capital_usdt=Decimal("200"),
        suitable_regimes=("ranging", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L1", "L2", "S1", "S2"),
        principle_zh=(
            "将传统现货网格划分为近价交易带与远端挂单等待区；"
            "等待区尚未成交的 USDT 申购交易所活期理财获取底层利息，"
            "价格靠近下档格线时再按需赎回挂单。"
        ),
        applicable_market_zh="中长期区间震荡、高流动性现货主流币（如 BTC/ETH），拒绝盲目追高。",
        risk_warning_zh=(
            "极端单边深跌仍会造成现货持仓浮亏；若赎回存在短暂延迟可能触发局部挂单延后，"
            "须保留合理缓冲格并配置底部止损。"
        ),
        capital_advice_zh="建议资金 ≥ 300 USDT（低于 200U 建议降低网格数以满足最小名义下单额）。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital": "5000",
        },
    )

    def _build_levels(self) -> list[Decimal]:
        step = (self.params.upper_price - self.params.lower_price) / Decimal(self.params.grid_count)
        return [
            (self.params.lower_price + step * Decimal(i)).quantize(Decimal("0.01"))
            for i in range(self.params.grid_count + 1)
        ]

    async def on_start(self) -> None:
        self._last_level_idx: int | None = None
        self._earn_reserve_usdt: Decimal = ZERO
        self._pending_earn_mode: str = (
            "api_ready" if self.params.earn_api_enabled else "reminder_only"
        )

    async def on_bar(self, event: BarEvent) -> None:
        px = event.close
        if px <= ZERO:
            return
        pos = self.ctx.get_position(event.symbol)
        if (
            self.params.stop_loss_price is not None
            and px <= self.params.stop_loss_price
            and pos > ZERO
        ):
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=pos,
                reference_price=px,
                reduce_only=True,
                metadata={"reason": "earn_grid_stop_loss"},
            )
            self._earn_reserve_usdt = ZERO
            return

        levels = self._build_levels()
        cur_idx = 0
        for idx, lv in enumerate(levels):
            if px >= lv:
                cur_idx = idx

        # 统计远端待买网格金额，纳入活期生息池建议额度
        safe_lower_idx = max(0, cur_idx - self.params.redeem_buffer_grids)
        far_levels = levels[:safe_lower_idx]
        target_earn = sum((lv * self.params.order_qty for lv in far_levels), ZERO).quantize(
            Decimal("0.01")
        )
        self._earn_reserve_usdt = target_earn

        if self._last_level_idx is None:
            self._last_level_idx = cur_idx
            return

        if cur_idx < self._last_level_idx and px >= self.params.lower_price:
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=self.params.order_qty,
                price=px,
                reference_price=px,
                stop_loss_price=self.params.stop_loss_price,
                metadata={
                    "grid_step": cur_idx,
                    "earn_pool_usdt": str(self._earn_reserve_usdt),
                    "earn_mode": self._pending_earn_mode,
                },
            )
        elif cur_idx > self._last_level_idx and pos >= self.params.order_qty:
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.SELL,
                order_type=OrderType.LIMIT,
                quantity=self.params.order_qty,
                price=px,
                reference_price=px,
                reduce_only=True,
                metadata={
                    "grid_step": cur_idx,
                    "earn_pool_usdt": str(self._earn_reserve_usdt),
                },
            )
        self._last_level_idx = cur_idx

    def save_state(self) -> dict[str, Any]:
        return {
            "last_level_idx": self._last_level_idx,
            "earn_reserve_usdt": str(self._earn_reserve_usdt),
            "earn_mode": self._pending_earn_mode,
        }

    def load_state(self, state: dict[str, Any]) -> None:
        self._last_level_idx = state.get("last_level_idx")
        self._earn_reserve_usdt = Decimal(str(state.get("earn_reserve_usdt", "0")))
        self._pending_earn_mode = str(state.get("earn_mode", "api_ready"))


# ======================================================================
# 2. funding_rotation 多币资金费率轮动套利
# ======================================================================
class FundingRotationParams(BaseModel):
    """多币种资金费率轮动 Delta 中性套利参数（换仓先扣除双边滑点与手续费）。"""

    top_n_holdings: int = Field(default=3, ge=1, le=10, description="同时持有的最大币种组数")
    min_daily_volume_usdt: Decimal = Field(
        default=Decimal("20000000"), gt=ZERO, description="入选币种最小 24h 成交额"
    )
    min_annual_funding_pct: Decimal = Field(
        default=Decimal("10"), ge=ZERO, description="入场最低年化资金费率%"
    )
    round_trip_fee_bps: Decimal = Field(
        default=Decimal("16"), ge=ZERO, description="双腿开平总手续费成本(bps)"
    )
    slippage_bps: Decimal = Field(
        default=Decimal("8"), ge=ZERO, description="预估双腿换仓滑点(bps)"
    )
    min_rotation_edge_bps: Decimal = Field(
        default=Decimal("10"), ge=ZERO, description="扣除摩擦成本后换仓净收益门槛(bps)"
    )
    expected_hold_periods: int = Field(
        default=9, ge=1, le=90, description="预估稳定持有结算次数（默认 3 天 = 9 期）"
    )
    leg_notional_usdt: Decimal = Field(
        default=Decimal("1000"), gt=ZERO, description="单币单套 Delta 中性名义金额"
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="下单数量步长")


class FundingRotationStrategy(BaseStrategy[FundingRotationParams]):
    """funding_rotation：流动性过滤 + 净换仓收益覆盖摩擦成本后才轮动。"""

    params_model = FundingRotationParams
    metadata = StrategyMetadata(
        key="funding_rotation",
        name="多币资金费率轮动套利",
        category="arbitrage",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="low",
        min_capital_usdt=Decimal("500"),
        suitable_regimes=("trending", "ranging", "high_volatility"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L0.5", "L1", "L2", "S2"),
        principle_zh=(
            "实时扫描高流动性主流永续合约资金费率，优选年化最高的 N 个标的构建"
            "「现货做多 + 永续等额做空」Delta 中性组合；"
            "仅当新标的在预估持有期内的费率差严格覆盖双边手续费、滑点及最低净利门槛时才轮动。"
        ),
        applicable_market_zh="牛市杠杆多头情绪偏暖、永续合约资金费率持续高于 10% 年化期。",
        risk_warning_zh=(
            "负资金费率反转、极速行情下期现货瞬时价差扩大导致保证金率承压，"
            "须保留 ≥ 30% 强平缓冲空间。"
        ),
        capital_advice_zh="建议资金 ≥ 1,000 USDT，按多币分散降低单一币种费率骤降风险。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "8h",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_start(self) -> None:
        self._active_rates: dict[str, Decimal] = {}

    async def on_funding(self, event: FundingEvent) -> None:
        rate_ann = (event.funding_rate * Decimal("3") * _DAYS_PER_YEAR * HUNDRED).quantize(
            Decimal("0.01")
        )
        universe = self.ctx.get_auxiliary_data("funding_universe")
        if not isinstance(universe, list):
            universe = [
                {
                    "symbol": event.symbol,
                    "funding_rate_8h": str(event.funding_rate),
                    "volume_24h_usdt": str(self.params.min_daily_volume_usdt * Decimal("2")),
                    "price": str(_dec(event.mark_price, ZERO)),
                }
            ]

        eligible: list[tuple[Decimal, dict[str, Any]]] = []
        for item in universe:
            vol = _dec(item.get("volume_24h_usdt"))
            if vol < self.params.min_daily_volume_usdt:
                continue
            r_8h = _dec(item.get("funding_rate_8h"))
            ann = r_8h * Decimal("3") * _DAYS_PER_YEAR * HUNDRED
            if ann >= self.params.min_annual_funding_pct:
                eligible.append((ann, item))

        eligible.sort(key=lambda pair: pair[0], reverse=True)
        desired = {
            str(item["symbol"]): (ann, item) for ann, item in eligible[: self.params.top_n_holdings]
        }
        friction_bps = self.params.round_trip_fee_bps + self.params.slippage_bps

        # 退出费率已转负或不再覆盖换仓收益的旧仓位
        worst_new_edge = (
            max((ann for ann, _ in eligible[: self.params.top_n_holdings]), default=ZERO)
            if eligible
            else ZERO
        )
        for cur_sym, cur_rate_8h in list(self._active_rates.items()):
            cur_ann = cur_rate_8h * Decimal("3") * _DAYS_PER_YEAR * HUNDRED
            if cur_sym not in desired:
                if cur_ann <= ZERO:
                    await self.ctx.close_position(cur_sym)
                    self._active_rates.pop(cur_sym, None)
                    continue
                edge_bps = (
                    ((worst_new_edge - cur_ann) / HUNDRED / Decimal("3") / _DAYS_PER_YEAR)
                    * Decimal(self.params.expected_hold_periods)
                    * _BPS_DIVISOR
                )
                if edge_bps - friction_bps >= self.params.min_rotation_edge_bps:
                    await self.ctx.close_position(cur_sym)
                    self._active_rates.pop(cur_sym, None)

        # 开立符合净收益门槛的新 Delta 中性组合
        for sym, (_ann, item) in desired.items():
            if len(self._active_rates) >= self.params.top_n_holdings or sym in self._active_rates:
                continue
            r_8h = _dec(item.get("funding_rate_8h"))
            gross_hold_bps = r_8h * Decimal(self.params.expected_hold_periods) * _BPS_DIVISOR
            if gross_hold_bps - friction_bps < self.params.min_rotation_edge_bps:
                continue
            px = _dec(item.get("price"), _dec(event.mark_price, ZERO))
            if px <= ZERO:
                continue
            qty = _step_down(self.params.leg_notional_usdt / px, self.params.qty_step)
            if qty <= ZERO:
                continue
            spot_sym = sym.split(":")[0]
            await self.ctx.submit_order(
                symbol=spot_sym,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                market_type_override=MarketType.SPOT,
                metadata={"leg": "spot_long_rotation", "rate_8h": str(r_8h)},
            )
            await self.ctx.submit_order(
                symbol=sym,
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                stop_loss_price=(px * Decimal("1.15")).quantize(Decimal("0.01")),
                market_type_override=MarketType.LINEAR_PERP,
                metadata={"leg": "perp_short_rotation", "ann_pct": str(rate_ann)},
            )
            self._active_rates[sym] = r_8h


# ======================================================================
# 3. cross_exchange_funding 跨所资金费率差套利
# ======================================================================
class CrossExchangeFundingParams(BaseModel):
    """跨所资金费率差套利参数：低/负费率所做多 + 高费率所做空并联动监控保证金率。"""

    long_exchange: ExchangeId = Field(default=ExchangeId.OKX, description="默认低费率做多所")
    short_exchange: ExchangeId = Field(default=ExchangeId.BINANCE, description="默认高费率做空所")
    min_spread_8h_bps: Decimal = Field(
        default=Decimal("3"), gt=ZERO, description="入场双边 8h 费率差门槛(bps)"
    )
    max_margin_ratio_pct: Decimal = Field(
        default=Decimal("65"), gt=ZERO, le=Decimal("90"), description="单边保证金率预警同步减仓线%"
    )
    leg_notional_usdt: Decimal = Field(default=Decimal("1000"), gt=ZERO, description="单边名义金额")
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="下单步长")


class CrossExchangeFundingStrategy(BaseStrategy[CrossExchangeFundingParams]):
    """cross_exchange_funding：跨所做多低费率永续 + 做空高费率永续，双边保证金率联动减仓。"""

    params_model = CrossExchangeFundingParams
    metadata = StrategyMetadata(
        key="cross_exchange_funding",
        name="跨所资金费率差套利",
        category="arbitrage",
        supported_markets=(MarketType.LINEAR_PERP,),
        risk_level="low",
        min_capital_usdt=Decimal("800"),
        suitable_regimes=("all",),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L0.5", "L1", "L2"),
        principle_zh=(
            "同一永续合约在不同交易所之间常因持仓结构产生资金费率分化。"
            "在低费率或负费率交易所开多（赚取负费率或少付）并在高正费率交易所等额开空（收取费率），"
            "同步联动监控双所保证金率，任一所逼近预警线则触发双边同比例减仓。"
        ),
        applicable_market_zh="全天候跨平台分化阶段，需用户在两个以上交易所保持充足保证金。",
        risk_warning_zh="单边极端拉升会导致空头所在交易所保证金急速消耗而多头所浮盈，无法即时跨所划转时易发生单腿风控。",
        capital_advice_zh="建议两边合计 ≥ 1,000 USDT 并保留 35% 以上可用保证金缓冲。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_funding(self, event: FundingEvent) -> None:
        cross_data = self.ctx.get_auxiliary_data("cross_exchange_funding")
        if not isinstance(cross_data, dict):
            return

        long_ex = ExchangeId(str(cross_data.get("long_exchange", self.params.long_exchange.value)))
        short_ex = ExchangeId(
            str(cross_data.get("short_exchange", self.params.short_exchange.value))
        )
        long_rate = _dec(cross_data.get("long_rate_8h"))
        short_rate = _dec(cross_data.get("short_rate_8h"))
        margin_long = _dec(cross_data.get("long_margin_ratio_pct"), Decimal("10"))
        margin_short = _dec(cross_data.get("short_margin_ratio_pct"), Decimal("10"))
        px = _dec(cross_data.get("mark_price"), _dec(event.mark_price, ZERO))
        if px <= ZERO:
            return

        is_open = bool(cross_data.get("is_open", False))
        # 双边保证金联动减仓保护
        if is_open and (
            margin_long >= self.params.max_margin_ratio_pct
            or margin_short >= self.params.max_margin_ratio_pct
        ):
            reduce_qty = _step_down(
                (self.params.leg_notional_usdt / Decimal("2")) / px, self.params.qty_step
            )
            if reduce_qty > ZERO:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=reduce_qty,
                    reference_price=px,
                    reduce_only=True,
                    exchange_override=long_ex,
                    metadata={"reason": "cross_margin_sync_deleverage"},
                )
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=reduce_qty,
                    reference_price=px,
                    reduce_only=True,
                    exchange_override=short_ex,
                    metadata={"reason": "cross_margin_sync_deleverage"},
                )
            return

        spread_bps = (short_rate - long_rate) * _BPS_DIVISOR
        if is_open and spread_bps <= ZERO:
            qty = _step_down(self.params.leg_notional_usdt / px, self.params.qty_step)
            if qty > ZERO:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=px,
                    reduce_only=True,
                    exchange_override=long_ex,
                    metadata={"reason": "funding_spread_converged"},
                )
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=px,
                    reduce_only=True,
                    exchange_override=short_ex,
                    metadata={"reason": "funding_spread_converged"},
                )
            return

        if not is_open and spread_bps >= self.params.min_spread_8h_bps:
            qty = _step_down(self.params.leg_notional_usdt / px, self.params.qty_step)
            if qty <= ZERO:
                return
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                stop_loss_price=(px * Decimal("0.85")).quantize(Decimal("0.01")),
                exchange_override=long_ex,
                metadata={"leg": "cross_funding_long", "spread_bps": str(spread_bps)},
            )
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                stop_loss_price=(px * Decimal("1.15")).quantize(Decimal("0.01")),
                exchange_override=short_ex,
                metadata={"leg": "cross_funding_short", "spread_bps": str(spread_bps)},
            )


# ======================================================================
# 4. basis_rollover 期现基差 + 自动展期
# ======================================================================
class BasisRolloverParams(BaseModel):
    """期现正向基差自动展期参数（当季到期前自动平旧开新移仓至次季）。"""

    min_annualized_basis_pct: Decimal = Field(
        default=Decimal("8"), gt=ZERO, description="入场及展期最低年化正向基差%"
    )
    rollover_days_before_expiry: int = Field(
        default=3, ge=1, le=14, description="距当季合约到期前几天自动展期"
    )
    leg_notional_usdt: Decimal = Field(default=Decimal("2000"), gt=ZERO, description="单边名义金额")
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="数量步长")


class BasisRolloverStrategy(BaseStrategy[BasisRolloverParams]):
    """basis_rollover：锁定正向期现基差，并在到期窗口平滑展期移仓至次季。"""

    params_model = BasisRolloverParams
    metadata = StrategyMetadata(
        key="basis_rollover",
        name="期现基差与自动展期",
        category="arbitrage",
        supported_markets=(MarketType.SPOT, MarketType.DELIVERY),
        risk_level="low",
        min_capital_usdt=Decimal("1000"),
        suitable_regimes=("trending", "ranging"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L0", "L0.5", "L1", "L2"),
        principle_zh=(
            "买入现货同时卖出等额当季交割合约锁死正向基差（类似固定收益现金流）；"
            "临近到期 N 天时自动检查次季合约年化基差，若达标则平当季空腿"
            "同时开次季空腿无敞口平滑展期。"
        ),
        applicable_market_zh="交割溢价显著、适合低杠杆固收替代配置的衍生品周期。",
        risk_warning_zh="极端插针或移仓瞬间两条腿价差滑点可能吞噬部分收益，务必限制最低年化安全边际。",
        capital_advice_zh="建议资金 ≥ 1,000 USDT，使用 1x-2x 全保证金覆盖避免到期前被强平。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_bar(self, event: BarEvent) -> None:
        info = self.ctx.get_auxiliary_data("delivery_contracts")
        if not isinstance(info, dict):
            return
        spot_px = _dec(info.get("spot_price"), event.close)
        near_sym = str(info.get("near_symbol") or "")
        near_px = _dec(info.get("near_price"))
        near_dte = int(info.get("near_dte_days", 30))
        next_sym = str(info.get("next_symbol") or "")
        next_px = _dec(info.get("next_price"))
        next_dte = int(info.get("next_dte_days", 90))
        if spot_px <= ZERO or near_px <= ZERO or not near_sym:
            return

        near_pos = self.ctx.get_position(near_sym)
        if near_pos < ZERO and near_dte <= self.params.rollover_days_before_expiry:
            roll_qty = abs(near_pos)
            await self.ctx.submit_order(
                symbol=near_sym,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=roll_qty,
                reference_price=near_px,
                reduce_only=True,
                market_type_override=MarketType.DELIVERY,
                metadata={"action": "rollover_close_near"},
            )
            if next_sym and next_px > spot_px and next_dte > near_dte:
                next_ann = (
                    ((next_px - spot_px) / spot_px) * (_DAYS_PER_YEAR / Decimal(next_dte)) * HUNDRED
                )
                if next_ann >= self.params.min_annualized_basis_pct:
                    await self.ctx.submit_order(
                        symbol=next_sym,
                        side=OrderSide.SELL,
                        order_type=OrderType.MARKET,
                        quantity=roll_qty,
                        reference_price=next_px,
                        stop_loss_price=(next_px * Decimal("1.20")).quantize(Decimal("0.01")),
                        market_type_override=MarketType.DELIVERY,
                        metadata={"action": "rollover_open_next", "ann_pct": str(next_ann)},
                    )
            return

        if near_pos == ZERO and near_dte > self.params.rollover_days_before_expiry:
            ann_basis = (
                ((near_px - spot_px) / spot_px)
                * (_DAYS_PER_YEAR / Decimal(max(1, near_dte)))
                * HUNDRED
            )
            if ann_basis >= self.params.min_annualized_basis_pct:
                qty = _step_down(self.params.leg_notional_usdt / spot_px, self.params.qty_step)
                if qty <= ZERO:
                    return
                await self.ctx.submit_order(
                    symbol=event.symbol.split(":")[0],
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=spot_px,
                    market_type_override=MarketType.SPOT,
                    metadata={"action": "basis_open_spot"},
                )
                await self.ctx.submit_order(
                    symbol=near_sym,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=near_px,
                    stop_loss_price=(near_px * Decimal("1.20")).quantize(Decimal("0.01")),
                    market_type_override=MarketType.DELIVERY,
                    metadata={"action": "basis_open_delivery", "ann_pct": str(ann_basis)},
                )


# ======================================================================
# 5. option_wheel 期权车轮策略
# ======================================================================
class OptionWheelParams(BaseModel):
    """期权车轮策略参数（卖 CSP 接币 -> 卖备兑看涨高抛循环）。"""

    target_put_delta: Decimal = Field(
        default=Decimal("0.25"),
        ge=Decimal("0.08"),
        le=Decimal("0.45"),
        description="卖 Put 目标 Delta",
    )
    target_call_delta: Decimal = Field(
        default=Decimal("0.25"),
        ge=Decimal("0.08"),
        le=Decimal("0.45"),
        description="卖 Call 目标 Delta",
    )
    min_dte_days: int = Field(default=5, ge=1, le=30, description="最短到期天数")
    max_dte_days: int = Field(default=21, ge=3, le=90, description="最长到期天数")
    contract_qty: Decimal = Field(default=Decimal("0.1"), gt=ZERO, description="单轮期权合约张数")


class OptionWheelStrategy(BaseStrategy[OptionWheelParams]):
    """option_wheel：现金担保卖看跌（CSP）被行权持币后转为备兑看涨（Covered Call）循环。"""

    params_model = OptionWheelParams
    metadata = StrategyMetadata(
        key="option_wheel",
        name="期权车轮收益循环",
        category="options",
        supported_markets=(MarketType.SPOT, MarketType.OPTION),
        risk_level="low",
        min_capital_usdt=Decimal("1000"),
        suitable_regimes=("ranging", "trending"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L1", "L2", "S2"),
        principle_zh=(
            "两阶段滚动赚取时间价值（Theta）：阶段一持 U 卖出虚值现金担保看跌（CSP），"
            "若到期未跌破行权价则赚取权利金；若跌破接币则进入阶段二，"
            "卖出对应数量备兑看涨（Covered Call）直到高于成本价被行权卖出回 U，完成车轮循环。"
        ),
        applicable_market_zh="对主流资产愿意长期持仓或区间摆动的市场环境。",
        risk_warning_zh="单边深熊时 CSP 接币仍面临现货浮亏，需按完整现金足额担保，禁止裸空杠杆。",
        capital_advice_zh=(
            "建议资金足以 100% 现金担保对应合约名义面值（例如 0.1 BTC 约需 ≥ 8,000U）。"
        ),
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1d",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_start(self) -> None:
        self._wheel_phase: str = "csp"

    async def on_bar(self, event: BarEvent) -> None:
        chain = self.ctx.get_auxiliary_data("option_chain")
        if not isinstance(chain, list) or not chain:
            return
        spot_sym = event.symbol.split(":")[0]
        spot_qty = self.ctx.get_position(spot_sym)
        if spot_qty >= self.params.contract_qty:
            self._wheel_phase = "covered_call"
            leg = _select_option_leg(
                chain,
                option_type="call",
                target_delta=self.params.target_call_delta,
                min_dte_days=self.params.min_dte_days,
                max_dte_days=self.params.max_dte_days,
            )
            side = OrderSide.SELL
        else:
            self._wheel_phase = "csp"
            leg = _select_option_leg(
                chain,
                option_type="put",
                target_delta=self.params.target_put_delta,
                min_dte_days=self.params.min_dte_days,
                max_dte_days=self.params.max_dte_days,
            )
            side = OrderSide.SELL

        if leg is None or self.ctx.get_position(str(leg["symbol"])) != ZERO:
            return
        opt_sym = str(leg["symbol"])
        mark_px = _dec(leg.get("mark_price"), Decimal("0.01"))
        if mark_px <= ZERO:
            return
        await self.ctx.submit_order(
            symbol=opt_sym,
            side=side,
            order_type=OrderType.LIMIT,
            quantity=self.params.contract_qty,
            price=mark_px,
            reference_price=mark_px,
            stop_loss_price=(mark_px * Decimal("3")).quantize(Decimal("0.0001")),
            market_type_override=MarketType.OPTION,
            metadata={"wheel_phase": self._wheel_phase, "strike": str(leg.get("strike"))},
        )


# ======================================================================
# 6. earn_sweeper 理财自动清扫器
# ======================================================================
class EarnSweeperParams(BaseModel):
    """闲置 USDT 跨策略自动清扫申购/赎回活期理财参数。"""

    safety_buffer_usdt: Decimal = Field(
        default=Decimal("500"), ge=ZERO, description="保留在合约/现货可用账户的保证金安全缓冲额"
    )
    min_sweep_usdt: Decimal = Field(
        default=Decimal("50"), gt=ZERO, description="触发单次活期申购的最小闲置资金门槛"
    )
    has_earn_api_permission: bool = Field(
        default=True, description="是否已授权交易所理财 API，否则降级为安全提示"
    )


class EarnSweeperStrategy(BaseStrategy[EarnSweeperParams]):
    """earn_sweeper：统一调度全部空闲 USDT 生息，需用保证金时自动发出赎回指令。"""

    params_model = EarnSweeperParams
    metadata = StrategyMetadata(
        key="earn_sweeper",
        name="闲置U理财自动清扫器",
        category="arbitrage",
        supported_markets=(MarketType.SPOT,),
        risk_level="low",
        min_capital_usdt=Decimal("100"),
        suitable_regimes=("all",),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L0", "L0.5", "L1", "L2", "S1", "S2"),
        principle_zh=(
            "在保障各运行策略留足保证金安全缓冲垫（safety_buffer_usdt）的前提下，"
            "定期扫描可用闲置 USDT 并调度 Binance Simple Earn / OKX 余币宝 / Bitget 理财吃息；"
            "若账户可用资金跌破缓冲线则立即触发赎回；未开理财权限时安全降级为收益提醒。"
        ),
        applicable_market_zh="全天候资金管理叠加，适合有多笔网格、套利待命闲置 USDT 的账户。",
        risk_warning_zh="极端剧烈波动期间部分平台赎回到账偶发秒级延迟，缓冲垫不可设为 0。",
        capital_advice_zh="适合 100 USDT 及以上全规模账户作为底座增厚。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1d",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_start(self) -> None:
        self._last_sweep_action: dict[str, Any] | None = None

    async def on_timer(self, event: TimerEvent) -> None:
        _ = event
        avail = self.ctx.get_balance("USDT")
        invested = _dec(self.ctx.get_auxiliary_data("earn_invested_usdt"), ZERO)
        mode = "executed" if self.params.has_earn_api_permission else "reminder_only"

        excess = avail - self.params.safety_buffer_usdt
        if excess >= self.params.min_sweep_usdt:
            self._last_sweep_action = {
                "action": "subscribe",
                "asset": "USDT",
                "amount": str(excess.quantize(Decimal("0.01"))),
                "mode": mode,
            }
            return

        if excess < ZERO and invested > ZERO:
            redeem_amt = min(invested, abs(excess)).quantize(Decimal("0.01"))
            self._last_sweep_action = {
                "action": "redeem",
                "asset": "USDT",
                "amount": str(redeem_amt),
                "mode": mode,
            }
            return

        self._last_sweep_action = {"action": "hold", "amount": "0", "mode": mode}

    def save_state(self) -> dict[str, Any]:
        return {"last_sweep_action": self._last_sweep_action}

    def load_state(self, state: dict[str, Any]) -> None:
        self._last_sweep_action = state.get("last_sweep_action")


# ======================================================================
# 7. dual_investment_picker 双币投资智能选择器
# ======================================================================
class DualInvestmentPickerParams(BaseModel):
    """双币投资智能选择器参数（开放 API 时下单，否则仅输出精选产品建议）。"""

    min_discount_pct: Decimal = Field(
        default=Decimal("3"), ge=Decimal("0.5"), le=Decimal("30"), description="低买目标折扣率%"
    )
    min_apy_pct: Decimal = Field(
        default=Decimal("12"), ge=ZERO, description="候选产品最低年化参考收益%"
    )
    max_term_days: int = Field(default=7, ge=1, le=30, description="最长锁定期天数")
    api_enabled: bool = Field(
        default=False, description="是否启用交易所双币直连申购，默认仅生成精选推荐"
    )


class DualInvestmentPickerStrategy(BaseStrategy[DualInvestmentPickerParams]):
    """dual_investment_picker：结合技术支撑位从双币产品库精选低买/高卖方案。"""

    params_model = DualInvestmentPickerParams
    metadata = StrategyMetadata(
        key="dual_investment_picker",
        name="双币投资智能选择器",
        category="options",
        supported_markets=(MarketType.SPOT, MarketType.OPTION),
        risk_level="low",
        min_capital_usdt=Decimal("200"),
        suitable_regimes=("ranging", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L0", "L0.5", "L1"),
        principle_zh=(
            "按用户设定的低买折扣边界、最长锁定期与最低年化门槛，在双币理财产品池中自动筛选最优挂钩价；"
            "若交易所尚未授权自动认购接口，则输出「精选产品建议清单」供用户一键核对。"
        ),
        applicable_market_zh="想按理想折扣价逢低接现货、或在锁定期换取额外票息的保守配置。",
        risk_warning_zh="双币投资本质类似卖期权：币价暴跌触发交割后会以高于市价的挂钩价接到现货，且期满前不可提前赎回。",
        capital_advice_zh="建议用闲置准备逢低买入的 USDT，并控制单期锁定时间 ≤ 7 天。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1d",
            "lookback_days": 730,
            "initial_capital": "5000",
        },
    )

    async def on_start(self) -> None:
        self._last_picks: list[dict[str, Any]] = []

    async def on_bar(self, event: BarEvent) -> None:
        px = event.close
        if px <= ZERO:
            return
        products = self.ctx.get_auxiliary_data("dual_investment_products")
        if not isinstance(products, list):
            return
        max_target_strike = px * (ONE - self.params.min_discount_pct / HUNDRED)
        picks: list[tuple[Decimal, dict[str, Any]]] = []
        for item in products:
            apy = _dec(item.get("apy_pct"))
            term = int(item.get("term_days", 99))
            strike = _dec(item.get("target_price"))
            if (
                apy >= self.params.min_apy_pct
                and term <= self.params.max_term_days
                and ZERO < strike <= max_target_strike
            ):
                picks.append((apy, dict(item)))
        picks.sort(key=lambda pair: pair[0], reverse=True)
        self._last_picks = [p[1] for p in picks[:3]]

    def save_state(self) -> dict[str, Any]:
        return {"last_picks": self._last_picks}

    def load_state(self, state: dict[str, Any]) -> None:
        self._last_picks = list(state.get("last_picks") or [])


# ======================================================================
# 8. value_averaging 价值平均定投
# ======================================================================
class ValueAveragingParams(BaseModel):
    """价值平均（VA）定投参数：按目标组合市值曲线动态调节买卖额度。"""

    target_growth_per_period_usdt: Decimal = Field(
        default=Decimal("200"), gt=ZERO, description="每期期望持仓市值增长额"
    )
    max_buy_per_period_usdt: Decimal = Field(
        default=Decimal("600"), gt=ZERO, description="单期最大买入金额上限（防止极端大额抄底）"
    )
    allow_rebalance_sell: bool = Field(
        default=True, description="超额上涨超越目标曲线时是否小幅减仓锁定低成本"
    )
    interval_bars: int = Field(default=7, ge=1, le=90, description="每间隔多少根 K 线定投一次")
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="下单步长")
    stop_loss_pct: Decimal = Field(
        default=Decimal("35"), ge=Decimal("5"), le=Decimal("80"), description="极端止损百分比"
    )


class ValueAveragingStrategy(BaseStrategy[ValueAveragingParams]):
    """value_averaging：低位多买、高位少买或适度高抛的数学优化版定投策略。"""

    params_model = ValueAveragingParams
    metadata = StrategyMetadata(
        key="value_averaging",
        name="价值平均定投（VA）",
        category="mean_reversion",
        supported_markets=(MarketType.SPOT,),
        risk_level="low",
        min_capital_usdt=Decimal("200"),
        suitable_regimes=("ranging", "trending"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L1", "L2", "S1", "S2"),
        principle_zh=(
            "每期设定递增值目标市值曲线（Target = 期数 × 每期增量）。"
            "若下跌导致当前持仓市值低于目标曲线则补足差额；若大幅上涨超过曲线则少买"
            "或高抛回笼 USDT，较固定金额 DCA 更有效压低筹码均价。"
        ),
        applicable_market_zh="中长期定投配置主流数字资产（BTC/ETH），适合平滑周期波动。",
        risk_warning_zh="持续单边熊市会使单期补仓触及单期上限、现金消耗加快，必须预先准备现金储备。",
        capital_advice_zh="建议预留至少 10 期单期资金以防低位时无现金可补。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1d",
            "lookback_days": 730,
            "initial_capital": "5000",
        },
    )

    async def on_start(self) -> None:
        self._bar_count = 0
        self._period_idx = 0

    async def on_bar(self, event: BarEvent) -> None:
        self._bar_count += 1
        if self._bar_count % self.params.interval_bars != 0:
            return
        px = event.close
        if px <= ZERO:
            return

        self._period_idx += 1
        pos = self.ctx.get_position(event.symbol)
        cur_val = pos * px
        target_val = self.params.target_growth_per_period_usdt * Decimal(self._period_idx)
        delta_usdt = target_val - cur_val

        if delta_usdt > Decimal("10"):
            buy_usdt = min(delta_usdt, self.params.max_buy_per_period_usdt)
            qty = _step_down(buy_usdt / px, self.params.qty_step)
            if qty > ZERO:
                sl = (px * (ONE - self.params.stop_loss_pct / HUNDRED)).quantize(Decimal("0.01"))
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=px,
                    stop_loss_price=sl,
                    metadata={"va_period": self._period_idx, "target_val": str(target_val)},
                )
        elif delta_usdt < Decimal("-10") and self.params.allow_rebalance_sell and pos > ZERO:
            sell_usdt = min(abs(delta_usdt), self.params.max_buy_per_period_usdt)
            qty = min(pos, _step_down(sell_usdt / px, self.params.qty_step))
            if qty > ZERO:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=px,
                    reduce_only=True,
                    metadata={"va_period": self._period_idx, "action": "va_trim"},
                )

    def save_state(self) -> dict[str, Any]:
        return {"bar_count": self._bar_count, "period_idx": self._period_idx}

    def load_state(self, state: dict[str, Any]) -> None:
        self._bar_count = int(state.get("bar_count", 0))
        self._period_idx = int(state.get("period_idx", 0))
