"""第一批 MVP 核心量化策略。

包含：spot_grid / futures_grid / smart_dca / trend_following / funding_arbitrage。
"""

from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.enums import MarketType, OrderSide, OrderType, TradingMode
from alphalynx_shared.types import HUNDRED, ONE, ZERO
from pydantic import BaseModel, Field, model_validator

from alphalynx_engine.core.events import BarEvent, FundingEvent
from alphalynx_engine.core.strategy import BaseStrategy, StrategyMetadata


def _step_down(value: Decimal, step: Decimal) -> Decimal:
    if step <= ZERO:
        return value
    return ((value // step) * step).quantize(step.normalize())


# ======================================================================
# 1. spot_grid 现货网格
# ======================================================================
class SpotGridParams(BaseModel):
    """现货网格策略参数 Schema（支持等差/等比、区间外策略与无限网格）。"""

    grid_mode: Literal["arithmetic", "geometric"] = Field(
        default="arithmetic", description="网格划分方式：arithmetic 等差 / geometric 等比"
    )
    lower_price: Decimal = Field(default=Decimal("45000"), gt=ZERO, description="网格下边界价格")
    upper_price: Decimal = Field(default=Decimal("95000"), gt=ZERO, description="网格上边界价格")
    grid_count: int = Field(default=12, ge=2, le=200, description="网格数量")
    order_qty: Decimal = Field(default=Decimal("0.002"), gt=ZERO, description="每格买入/卖出数量")
    out_of_range_policy: Literal["stop", "shift_up", "infinite"] = Field(
        default="stop",
        description="区间外处理：stop 暂停挂单 / shift_up 上移区间 / infinite 无限网格",
    )
    infinite_step_pct: Decimal = Field(
        default=Decimal("1.5"), ge=Decimal("0.2"), le=Decimal("15"), description="无限网格等比步长%"
    )
    grid_range_pct: Decimal | None = Field(
        default=None, ge=Decimal("1"), le=Decimal("80"), description="可选自动网格宽度%"
    )
    order_usdt: Decimal | None = Field(
        default=None, gt=ZERO, description="每格固定下单金额 USDT（优先按实时价格自动折算数量）"
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="下单数量步长")
    stop_loss_price: Decimal | None = Field(
        default=None, gt=ZERO, description="可选整体底部保护止损价"
    )

    @model_validator(mode="after")
    def _validate_bounds(self) -> "SpotGridParams":
        if self.out_of_range_policy != "infinite" and self.lower_price >= self.upper_price:
            raise ValueError("lower_price 必须严格小于 upper_price")
        return self


class SpotGridStrategy(BaseStrategy[SpotGridParams]):
    """spot_grid 现货网格策略（等差/等比/区间外处理/无限网格）。"""

    params_model = SpotGridParams
    metadata = StrategyMetadata(
        key="spot_grid",
        name="现货智能网格",
        category="grid",
        supported_markets=(MarketType.SPOT,),
        risk_level="low",
        min_capital_usdt=Decimal("200"),
        suitable_regimes=("ranging", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        principle_zh="在预设价格区间内按等差或等比切分价位格线，价格下穿买一格、上穿卖一格循环捕获震荡价差；无限网格模式取消上限约束，随上涨等比追踪。",
        applicable_market_zh="震荡横盘、温和缓慢上行行情（现货长持）。",
        risk_warning_zh="单边深跌超过下边界会导致浮亏与资金占用，建议结合整体止损价或区间外策略控制敞口。",
        capital_advice_zh="建议资金 ≥ 500 USDT，单格资金控制在总分配资金的 5%-10%。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "steady",
            "strategy_params": SpotGridParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: dict[str, Any] | SpotGridParams | None = None) -> None:
        raw_keys = set(params.keys()) if isinstance(params, dict) else set()
        super().__init__(params)
        self._active_lower = self.params.lower_price
        self._active_upper = self.params.upper_price
        self._needs_auto_bounds = (
            "lower_price" not in raw_keys and "upper_price" not in raw_keys
        )
        self._needs_auto_qty = (
            self.params.order_usdt is not None
            or ("order_qty" not in raw_keys and self._needs_auto_bounds)
        )
        self._last_level: int | None = None
        self._infinite_anchor: Decimal | None = None
        self._stopped_out = False

    def _compute_levels(self) -> list[Decimal]:
        n = self.params.grid_count
        lo = self._active_lower
        hi = self._active_upper
        if self.params.grid_mode == "arithmetic":
            step = (hi - lo) / Decimal(n)
            return [lo + (step * Decimal(i)) for i in range(n + 1)]
        ratio = Decimal(str((float(hi / lo)) ** (1.0 / n)))
        levels = [lo]
        cur = lo
        for _ in range(n):
            cur = cur * ratio
            levels.append(cur)
        return levels

    def _locate_level(self, price: Decimal) -> int:
        levels = self._compute_levels()
        for idx, lvl in enumerate(levels):
            if price < lvl:
                return max(0, idx - 1)
        return len(levels) - 1

    async def on_bar(self, event: BarEvent) -> None:
        if self._stopped_out:
            return
        if self._needs_auto_bounds and event.close > ZERO:
            half_pct = (self.params.grid_range_pct or Decimal("8")) / Decimal("200")
            self._active_lower = (event.close * (ONE - half_pct)).quantize(Decimal("0.0001"))
            self._active_upper = (event.close * (ONE + half_pct)).quantize(Decimal("0.0001"))
            self._needs_auto_bounds = False

        if self.params.stop_loss_price is not None and event.close <= self.params.stop_loss_price:
            await self.ctx.close_position(event.symbol)
            self._stopped_out = True
            return

        raw_qty = self.params.order_qty
        if self.params.order_usdt is not None and event.close > ZERO:
            raw_qty = self.params.order_usdt / event.close
        elif self._needs_auto_qty and event.close > ZERO:
            per_grid_usdt = max(
                Decimal("10"),
                self.ctx.equity_usdt / Decimal(max(self.params.grid_count, 2)),
            )
            raw_qty = per_grid_usdt / event.close
        qty = _step_down(raw_qty, self.params.qty_step)
        if qty <= ZERO:
            return

        if self.params.out_of_range_policy == "infinite":
            if self._infinite_anchor is None:
                self._infinite_anchor = event.close
                return
            step_ratio = self.params.infinite_step_pct / HUNDRED
            if event.close <= self._infinite_anchor * (ONE - step_ratio):
                self._infinite_anchor = event.close
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=event.close,
                    stop_loss_price=self.params.stop_loss_price or (event.close * Decimal("0.75")),
                )
            elif event.close >= self._infinite_anchor * (ONE + step_ratio):
                pos = self.ctx.get_position(event.symbol)
                if pos > ZERO:
                    sell_qty = min(pos, qty)
                    self._infinite_anchor = event.close
                    await self.ctx.submit_order(
                        symbol=event.symbol,
                        side=OrderSide.SELL,
                        order_type=OrderType.MARKET,
                        quantity=sell_qty,
                        reference_price=event.close,
                        reduce_only=True,
                    )
            return

        if event.close < self._active_lower:
            return
        if event.close > self._active_upper:
            if self.params.out_of_range_policy == "shift_up":
                span = self._active_upper - self._active_lower
                shift = span * Decimal("0.5")
                self._active_lower += shift
                self._active_upper += shift
                self._last_level = self._locate_level(event.close)
            return

        lvl = self._locate_level(event.close)
        if self._last_level is None:
            self._last_level = lvl
            return

        if lvl < self._last_level:
            sl = self.params.stop_loss_price or (self._active_lower * Decimal("0.9"))
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=event.close,
                stop_loss_price=sl,
            )
        elif lvl > self._last_level:
            pos = self.ctx.get_position(event.symbol)
            if pos > ZERO:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=min(pos, qty),
                    reference_price=event.close,
                    reduce_only=True,
                )
        self._last_level = lvl

    def save_state(self) -> dict[str, Any]:
        return {
            "active_lower": str(self._active_lower),
            "active_upper": str(self._active_upper),
            "last_level": self._last_level,
            "infinite_anchor": str(self._infinite_anchor) if self._infinite_anchor else None,
            "stopped_out": self._stopped_out,
        }

    def load_state(self, state: dict[str, Any]) -> None:
        if state.get("active_lower"):
            self._active_lower = Decimal(str(state["active_lower"]))
        if state.get("active_upper"):
            self._active_upper = Decimal(str(state["active_upper"]))
        self._last_level = state.get("last_level")
        self._infinite_anchor = (
            Decimal(str(state["infinite_anchor"])) if state.get("infinite_anchor") else None
        )
        self._stopped_out = bool(state.get("stopped_out", False))


# ======================================================================
# 2. futures_grid 合约网格（做多 / 做空 / 中性，强制区间外止损）
# ======================================================================
class FuturesGridParams(BaseModel):
    """合约网格参数 Schema（必须配置区间外硬止损）。"""

    direction: Literal["long", "short", "neutral"] = Field(
        default="neutral", description="网格方向：long 做多 / short 做空 / neutral 中性"
    )
    grid_mode: Literal["arithmetic", "geometric"] = Field(
        default="arithmetic", description="网格类型"
    )
    lower_price: Decimal = Field(default=Decimal("50000"), gt=ZERO, description="网格下限")
    upper_price: Decimal = Field(default=Decimal("85000"), gt=ZERO, description="网格上限")
    grid_count: int = Field(default=10, ge=2, le=150, description="网格格数")
    order_qty: Decimal = Field(default=Decimal("0.002"), gt=ZERO, description="每格合约数量")
    leverage: Decimal = Field(
        default=Decimal("3"), ge=ONE, le=Decimal("20"), description="合约杠杆"
    )
    stop_loss_lower: Decimal = Field(
        default=Decimal("46000"), gt=ZERO, description="区间下方强制止损价（必须低于 lower_price）"
    )
    stop_loss_upper: Decimal = Field(
        default=Decimal("90000"), gt=ZERO, description="区间上方强制止损价（必须高于 upper_price）"
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="合约数量步长")

    @model_validator(mode="after")
    def _validate_stop_losses(self) -> "FuturesGridParams":
        if self.lower_price >= self.upper_price:
            raise ValueError("lower_price 必须严格小于 upper_price")
        if self.direction in {"long", "neutral"} and self.stop_loss_lower >= self.lower_price:
            raise ValueError("合约网格必须配置有效下方区间外止损 stop_loss_lower < lower_price")
        if self.direction in {"short", "neutral"} and self.stop_loss_upper <= self.upper_price:
            raise ValueError("合约网格必须配置有效上方区间外止损 stop_loss_upper > upper_price")
        return self


class FuturesGridStrategy(BaseStrategy[FuturesGridParams]):
    """futures_grid 合约网格（三方向支持 + 强制区间外硬止损）。"""

    params_model = FuturesGridParams
    metadata = StrategyMetadata(
        key="futures_grid",
        name="合约杠杆网格",
        category="grid",
        supported_markets=(MarketType.LINEAR_PERP, MarketType.INVERSE_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("300"),
        suitable_regimes=("ranging", "trending"),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.EXTREME,
            TradingMode.CUSTOM,
        ),
        principle_zh="支持做多、做空、中性三种方向在合约市场执行网格低吸高抛并加杠杆放大资金效率，同时强制配置区间外止损。",
        applicable_market_zh="带方向偏好的宽幅震荡或震荡筑底/筑顶永续合约市场。",
        risk_warning_zh="杠杆网格若遭遇突破单边行情将快速放大亏损甚至爆仓，必须严守区间外止损线。",
        capital_advice_zh="建议资金 ≥ 500 USDT，杠杆建议 2x-5x，预留充足强平缓冲保证金。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "balanced",
            "leverage": "3",
            "strategy_params": FuturesGridParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: dict[str, Any] | FuturesGridParams | None = None) -> None:
        super().__init__(params)
        self._last_level: int | None = None
        self._stopped_by_sl = False

    def _level(self, price: Decimal) -> int:
        if price <= self.params.lower_price:
            return 0
        if price >= self.params.upper_price:
            return self.params.grid_count
        step = (self.params.upper_price - self.params.lower_price) / Decimal(self.params.grid_count)
        return int((price - self.params.lower_price) // step)

    async def on_bar(self, event: BarEvent) -> None:
        if self._stopped_by_sl:
            return
        # 强制区间外硬止损检查
        if (
            self.params.direction in {"long", "neutral"}
            and event.close <= self.params.stop_loss_lower
        ) or (
            self.params.direction in {"short", "neutral"}
            and event.close >= self.params.stop_loss_upper
        ):
            await self.ctx.close_position(event.symbol)
            self._stopped_by_sl = True
            return

        if not self.params.lower_price <= event.close <= self.params.upper_price:
            return

        lvl = self._level(event.close)
        if self._last_level is None:
            self._last_level = lvl
            return

        qty = _step_down(self.params.order_qty, self.params.qty_step)
        if qty <= ZERO:
            return

        pos = self.ctx.get_position(event.symbol)
        if lvl < self._last_level:
            if self.params.direction in {"long", "neutral"}:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=event.close,
                    stop_loss_price=self.params.stop_loss_lower,
                )
            elif pos < ZERO:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=min(abs(pos), qty),
                    reference_price=event.close,
                    reduce_only=True,
                )
        elif lvl > self._last_level:
            if self.params.direction in {"short", "neutral"}:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=event.close,
                    stop_loss_price=self.params.stop_loss_upper,
                )
            elif pos > ZERO:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=min(pos, qty),
                    reference_price=event.close,
                    reduce_only=True,
                )
        self._last_level = lvl

    def save_state(self) -> dict[str, Any]:
        return {"last_level": self._last_level, "stopped_by_sl": self._stopped_by_sl}

    def load_state(self, state: dict[str, Any]) -> None:
        self._last_level = state.get("last_level")
        self._stopped_by_sl = bool(state.get("stopped_by_sl", False))


# ======================================================================
# 3. smart_dca 智能定投
# ======================================================================
class SmartDcaParams(BaseModel):
    """智能定投参数 Schema（按时间 + 按跌幅 + 按 RSI 加码 + 止盈循环）。"""

    base_amount_usdt: Decimal = Field(
        default=Decimal("20"), gt=ZERO, description="每期基础定投金额 (USDT)"
    )
    amount_per_order_usdt: Decimal | None = Field(
        default=None, gt=ZERO, description="每期定投金额别名 (USDT)"
    )
    interval_bars: int = Field(default=12, ge=1, le=720, description="定时定投间隔 K 线根数")
    interval_hours: Decimal | None = Field(
        default=None, gt=ZERO, description="定投周期（小时，自动换算 K 线间隔）"
    )
    dip_threshold_pct: Decimal = Field(
        default=Decimal("5"), ge=Decimal("1"), le=Decimal("50"), description="触发加码的回撤跌幅%"
    )
    dip_multiplier: Decimal = Field(
        default=Decimal("2"), ge=ONE, le=Decimal("5"), description="跌幅加码倍数"
    )
    rsi_threshold: Decimal = Field(
        default=Decimal("32"), ge=Decimal("10"), le=Decimal("50"), description="RSI 超卖加码阈值"
    )
    rsi_multiplier: Decimal = Field(
        default=Decimal("1.5"), ge=ONE, le=Decimal("4"), description="RSI 超卖加码倍数"
    )
    take_profit_pct: Decimal = Field(
        default=Decimal("12"), ge=Decimal("1"), le=Decimal("200"), description="本轮止盈目标%"
    )
    cycle_after_tp: bool = Field(default=True, description="止盈全部卖出后是否自动开启下一轮定投")
    max_cycle_budget_usdt: Decimal = Field(
        default=Decimal("2000"), gt=ZERO, description="单轮定投最大累计预算上限 (USDT)"
    )
    stop_loss_pct: Decimal = Field(
        default=Decimal("12"), ge=Decimal("2"), le=Decimal("80"), description="单笔风控保护止损%"
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="数量步长")


class SmartDcaStrategy(BaseStrategy[SmartDcaParams]):
    """smart_dca 智能定投策略（时间/跌幅/RSI三维加码 + 止盈后自动循环）。"""

    params_model = SmartDcaParams
    metadata = StrategyMetadata(
        key="smart_dca",
        name="灵犀智能定投",
        category="multi_factor",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="low",
        min_capital_usdt=Decimal("200"),
        suitable_regimes=("all", "ranging", "trending"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "结合固定时间周期定投、相对阶段高点跌幅加码与 RSI 超卖共振加倍买入，"
            "摊低平均持仓成本；达到预设收益率一键止盈并进入下一轮循环。"
        ),
        applicable_market_zh="主流价值币（BTC/ETH）长期定投、先抑后扬或震荡周期行情。",
        risk_warning_zh=(
            "极端长期熊市若不控制单轮预算上限会导致资金耗尽，须配置 max_cycle_budget_usdt。"
        ),
        capital_advice_zh="建议资金 ≥ 1000 USDT，将资金分为 15-30 份定投额度。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "ETH/USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "steady",
            "strategy_params": SmartDcaParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: dict[str, Any] | SmartDcaParams | None = None) -> None:
        super().__init__(params)
        self._bar_count = 0
        self._cycle_spent_usdt = ZERO
        self._anchor_high: Decimal | None = None
        self._cycle_completed = False

    async def on_bar(self, event: BarEvent) -> None:
        if self._cycle_completed and not self.params.cycle_after_tp:
            return
        self._bar_count += 1
        self._anchor_high = max(self._anchor_high or event.high, event.high)

        pos = self.ctx.get_position(event.symbol)
        avg_entry = self.ctx.get_avg_entry_price(event.symbol)
        if pos > ZERO and avg_entry > ZERO:
            pnl_pct = ((event.close - avg_entry) / avg_entry) * HUNDRED
            if pnl_pct >= self.params.take_profit_pct:
                await self.ctx.close_position(event.symbol)
                self._cycle_spent_usdt = ZERO
                self._anchor_high = event.close
                if not self.params.cycle_after_tp:
                    self._cycle_completed = True
                return

        eff_interval = self.params.interval_bars
        if self.params.interval_hours is not None:
            eff_interval = max(1, int(float(self.params.interval_hours)))
        if (self._bar_count - 1) % eff_interval != 0:
            return
        if self._cycle_spent_usdt >= self.params.max_cycle_budget_usdt:
            return

        mult = ONE
        if self._anchor_high is not None and self._anchor_high > ZERO:
            dip_pct = ((self._anchor_high - event.close) / self._anchor_high) * HUNDRED
            if dip_pct >= self.params.dip_threshold_pct:
                mult = max(mult, self.params.dip_multiplier)

        rsi_val = self.ctx.get_indicators(event.symbol).get("rsi")
        if isinstance(rsi_val, Decimal) and rsi_val <= self.params.rsi_threshold:
            mult = max(mult, self.params.rsi_multiplier)

        budget_left = self.params.max_cycle_budget_usdt - self._cycle_spent_usdt
        base_amt = self.params.amount_per_order_usdt or self.params.base_amount_usdt
        order_usdt = min(budget_left, base_amt * mult)
        qty = _step_down(order_usdt / event.close, self.params.qty_step)
        if qty <= ZERO:
            return

        sl = event.close * (ONE - (self.params.stop_loss_pct / HUNDRED))
        self._cycle_spent_usdt += qty * event.close
        await self.ctx.submit_order(
            symbol=event.symbol,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=qty,
            reference_price=event.close,
            stop_loss_price=sl,
        )

    def save_state(self) -> dict[str, Any]:
        return {
            "bar_count": self._bar_count,
            "cycle_spent_usdt": str(self._cycle_spent_usdt),
            "anchor_high": str(self._anchor_high) if self._anchor_high else None,
            "cycle_completed": self._cycle_completed,
        }

    def load_state(self, state: dict[str, Any]) -> None:
        self._bar_count = int(state.get("bar_count", 0))
        self._cycle_spent_usdt = Decimal(str(state.get("cycle_spent_usdt", "0")))
        self._anchor_high = Decimal(str(state["anchor_high"])) if state.get("anchor_high") else None
        self._cycle_completed = bool(state.get("cycle_completed", False))


# ======================================================================
# 4. trend_following 趋势跟踪（EMA交叉/Supertrend/唐奇安 + ATR止损 + 移动止盈）
# ======================================================================
class TrendFollowingParams(BaseModel):
    """趋势跟踪策略参数 Schema。"""

    entry_mode: Literal["ema_cross", "supertrend", "donchian"] = Field(
        default="ema_cross", description="入场信号引擎：ema_cross / supertrend / donchian"
    )
    fast_ema: int = Field(default=9, ge=2, le=100, description="EMA 快线周期")
    slow_ema: int = Field(default=21, ge=5, le=200, description="EMA 慢线周期")
    atr_stop_mult: Decimal = Field(
        default=Decimal("2.0"), ge=Decimal("0.5"), le=Decimal("8"), description="ATR 初始止损倍数"
    )
    trailing_stop_pct: Decimal = Field(
        default=Decimal("3.5"), ge=Decimal("0.5"), le=Decimal("25"), description="移动止盈回撤%"
    )
    position_pct: Decimal = Field(
        default=Decimal("10"), ge=Decimal("1"), le=Decimal("100"), description="开仓资金占比%"
    )
    allow_short: bool = Field(default=True, description="合约市场是否允许趋势做空")
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="下单步长")

    @model_validator(mode="after")
    def _check_ema(self) -> "TrendFollowingParams":
        if self.fast_ema >= self.slow_ema:
            raise ValueError("fast_ema 必须小于 slow_ema")
        return self


class TrendFollowingStrategy(BaseStrategy[TrendFollowingParams]):
    """trend_following 趋势跟踪（三信号入场 + ATR 硬止损 + 移动止盈棘轮）。"""

    params_model = TrendFollowingParams
    metadata = StrategyMetadata(
        key="trend_following",
        name="多引擎趋势跟踪",
        category="trend",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP, MarketType.INVERSE_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("200"),
        suitable_regimes=("trending",),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.EXTREME,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "提供 EMA 均线交叉、Supertrend 超级趋势与唐奇安通道突破三种入场方式，"
            "入场强制绑定 ATR 止损并通过棘轮移动止盈保护趋势浮盈。"
        ),
        applicable_market_zh="明显单边突破或持续性强的趋势行情（BTC/ETH 主流交易对）。",
        risk_warning_zh=(
            "窄幅震荡市易遭遇连续假突破小额止损（磨损胜率），建议配合 Lynx Shield 连续亏损熔断。"
        ),
        capital_advice_zh="建议资金 ≥ 500 USDT，单笔止损敞口不超过模式上限 1%-3%。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "balanced",
            "leverage": "3",
            "strategy_params": TrendFollowingParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: dict[str, Any] | TrendFollowingParams | None = None) -> None:
        super().__init__(params)
        self._fast: Decimal | None = None
        self._slow: Decimal | None = None
        self._prev_diff: Decimal | None = None
        self._prev_st_dir: int | None = None
        self._prev_dc_upper: Decimal | None = None
        self._prev_dc_lower: Decimal | None = None
        self._bars_seen = 0
        self._trailing_hwm: Decimal | None = None
        self._trailing_lwm: Decimal | None = None

    @staticmethod
    def _ema_step(prev: Decimal | None, px: Decimal, period: int) -> Decimal:
        if prev is None:
            return px
        alpha = Decimal("2") / Decimal(period + 1)
        return (px * alpha) + (prev * (ONE - alpha))

    async def on_bar(self, event: BarEvent) -> None:
        self._bars_seen += 1
        self._fast = self._ema_step(self._fast, event.close, self.params.fast_ema)
        self._slow = self._ema_step(self._slow, event.close, self.params.slow_ema)
        inds = self.ctx.get_indicators(event.symbol)
        atr = inds.get("atr")
        atr_val = atr if isinstance(atr, Decimal) and atr > ZERO else event.close * Decimal("0.015")

        pos = self.ctx.get_position(event.symbol)
        # 1. 移动止盈跟踪保护
        trail_ratio = self.params.trailing_stop_pct / HUNDRED
        if pos > ZERO:
            self._trailing_hwm = max(self._trailing_hwm or event.close, event.close)
            if event.close <= self._trailing_hwm * (ONE - trail_ratio):
                await self.ctx.close_position(event.symbol)
                self._trailing_hwm = None
                return
        elif pos < ZERO:
            self._trailing_lwm = min(self._trailing_lwm or event.close, event.close)
            if event.close >= self._trailing_lwm * (ONE + trail_ratio):
                await self.ctx.close_position(event.symbol)
                self._trailing_lwm = None
                return
        else:
            self._trailing_hwm = None
            self._trailing_lwm = None

        # 2. 计算入场信号 (+1 多 / -1 空 / 0 无信号)
        signal = 0
        if self.params.entry_mode == "ema_cross":
            diff = self._fast - self._slow
            prev = self._prev_diff
            self._prev_diff = diff
            if self._bars_seen >= self.params.slow_ema and prev is not None:
                if prev <= ZERO and diff > ZERO:
                    signal = 1
                elif prev >= ZERO and diff < ZERO:
                    signal = -1
        elif self.params.entry_mode == "supertrend":
            st = inds.get("supertrend")
            if st is not None and hasattr(st, "direction"):
                cur_dir = int(st.direction)
                if self._prev_st_dir is not None and cur_dir != self._prev_st_dir:
                    signal = 1 if cur_dir > 0 else -1
                self._prev_st_dir = cur_dir
        else:
            dc = inds.get("donchian")
            if dc is not None and hasattr(dc, "upper") and hasattr(dc, "lower"):
                if self._prev_dc_upper is not None and event.close > self._prev_dc_upper:
                    signal = 1
                elif self._prev_dc_lower is not None and event.close < self._prev_dc_lower:
                    signal = -1
                self._prev_dc_upper = dc.upper
                self._prev_dc_lower = dc.lower

        if signal == 1:
            if pos < ZERO:
                await self.ctx.close_position(event.symbol)
            if pos <= ZERO:
                alloc = (self.ctx.equity_usdt * self.params.position_pct) / HUNDRED
                qty = _step_down(alloc / event.close, self.params.qty_step)
                if qty > ZERO:
                    sl = max(Decimal("0.01"), event.close - (atr_val * self.params.atr_stop_mult))
                    self._trailing_hwm = event.close
                    await self.ctx.submit_order(
                        symbol=event.symbol,
                        side=OrderSide.BUY,
                        order_type=OrderType.MARKET,
                        quantity=qty,
                        reference_price=event.close,
                        stop_loss_price=sl,
                    )
        elif signal == -1:
            if pos > ZERO:
                await self.ctx.close_position(event.symbol)
            if pos >= ZERO and self.params.allow_short and self.ctx.market_type != MarketType.SPOT:
                alloc = (self.ctx.equity_usdt * self.params.position_pct) / HUNDRED
                qty = _step_down(alloc / event.close, self.params.qty_step)
                if qty > ZERO:
                    sl = event.close + (atr_val * self.params.atr_stop_mult)
                    self._trailing_lwm = event.close
                    await self.ctx.submit_order(
                        symbol=event.symbol,
                        side=OrderSide.SELL,
                        order_type=OrderType.MARKET,
                        quantity=qty,
                        reference_price=event.close,
                        stop_loss_price=sl,
                    )


# ======================================================================
# 5. funding_arbitrage 资金费率套利（多币种扫描 + 现货多永续空 + Delta中性 + 保证金管理）
# ======================================================================
class FundingArbitrageParams(BaseModel):
    """期现资金费率套利参数 Schema。"""

    candidate_symbols: list[str] = Field(
        default_factory=lambda: ["BTC/USDT:USDT", "ETH/USDT:USDT"],
        min_length=1,
        description="扫描的永续合约交易对列表",
    )
    min_funding_rate: Decimal = Field(
        default=Decimal("0.0002"), ge=ZERO, description="开仓最低单期正资金费率阈值（如 0.02%）"
    )
    exit_funding_rate: Decimal = Field(
        default=Decimal("0"), description="资金费率跌破该阈值时平仓离场（默认 <= 0 转负）"
    )
    max_basis_pct: Decimal = Field(
        default=Decimal("1.5"), gt=ZERO, description="期现基差异常保护阈值%"
    )
    delta_rebalance_tolerance_pct: Decimal = Field(
        default=Decimal("2"), ge=Decimal("0.1"), description="双腿 Delta 偏离自动补齐阈值%"
    )
    leg_notional_usdt: Decimal = Field(
        default=Decimal("500"), gt=ZERO, description="单腿名义规模 (USDT)"
    )
    margin_reserve_ratio: Decimal = Field(
        default=Decimal("0.35"),
        ge=Decimal("0.1"),
        le=Decimal("0.7"),
        description="双腿留存的永续保证金安全缓冲比例",
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="双腿对齐步长")


class FundingArbitrageStrategy(BaseStrategy[FundingArbitrageParams]):
    """funding_arbitrage 资金费率套利（多币种扫描 + Delta中性 + 保证金与基差风控）。"""

    params_model = FundingArbitrageParams
    metadata = StrategyMetadata(
        key="funding_arbitrage",
        name="期现资金费率套利",
        category="arbitrage",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="low",
        min_capital_usdt=Decimal("1000"),
        suitable_regimes=("all", "ranging", "trending"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "实时扫描多币种永续资金费率与期现基差，在正费率高位同步现货做多+永续等量做空"
            "锁住 Delta 中性收益；费率转负或基差剧烈偏离时自动双腿平仓，并实时预留永续腿保证金。"
        ),
        applicable_market_zh="牛市及高多头情绪周期下长期正资金费率环境。",
        risk_warning_zh=(
            "极端插针可能导致永续腿保证金紧张及双腿滑点成本；"
            "需严格控制杠杆并预留 margin_reserve_ratio。"
        ),
        capital_advice_zh="建议资金 ≥ 1000 USDT（两腿按现货与永续保证金合理分配）。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "conservative",
            "strategy_params": FundingArbitrageParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: dict[str, Any] | FundingArbitrageParams | None = None) -> None:
        super().__init__(params)
        self._funding_rates: dict[str, Decimal] = {}
        self._mark_prices: dict[str, Decimal] = {}
        self._spot_prices: dict[str, Decimal] = {}
        self._active_perp_symbol: str | None = None

    @staticmethod
    def _to_spot_symbol(perp_symbol: str) -> str:
        return perp_symbol.split(":")[0]

    async def on_funding(self, event: FundingEvent) -> None:
        self._funding_rates[event.symbol] = event.funding_rate
        if event.mark_price is not None and event.mark_price > ZERO:
            self._mark_prices[event.symbol] = event.mark_price

    async def on_bar(self, event: BarEvent) -> None:
        if ":" in event.symbol:
            self._mark_prices[event.symbol] = event.close
        else:
            self._spot_prices[event.symbol] = event.close

        aux_rates = self.ctx.get_auxiliary_data("funding_rates")
        if isinstance(aux_rates, dict):
            for k, v in aux_rates.items():
                self._funding_rates[str(k)] = Decimal(str(v))

        # 若已有套利持仓，优先检查平仓条件与双腿 Delta 中性校对
        if self._active_perp_symbol is not None:
            perp_sym = self._active_perp_symbol
            spot_sym = self._to_spot_symbol(perp_sym)
            rate = self._funding_rates.get(perp_sym, ZERO)
            perp_px = self._mark_prices.get(perp_sym, event.close)
            spot_px = self._spot_prices.get(spot_sym, perp_px)
            basis_pct = ((perp_px - spot_px) / spot_px) * HUNDRED if spot_px > ZERO else ZERO

            spot_qty = self.ctx.get_position(spot_sym)
            perp_qty = self.ctx.get_position(perp_sym)

            if rate <= self.params.exit_funding_rate or abs(basis_pct) > self.params.max_basis_pct:
                if spot_qty != ZERO:
                    await self.ctx.close_position(spot_sym)
                if perp_qty != ZERO:
                    await self.ctx.close_position(perp_sym)
                self._active_perp_symbol = None
                return

            # Delta 中性微调补齐
            net_delta = spot_qty + perp_qty
            ref_qty = max(abs(spot_qty), abs(perp_qty))
            if ref_qty > ZERO:
                drift_pct = (abs(net_delta) / ref_qty) * HUNDRED
                if drift_pct > self.params.delta_rebalance_tolerance_pct:
                    rebal_qty = _step_down(abs(net_delta), self.params.qty_step)
                    if rebal_qty > ZERO:
                        if net_delta > ZERO:
                            await self.ctx.submit_order(
                                symbol=perp_sym,
                                side=OrderSide.SELL,
                                order_type=OrderType.MARKET,
                                quantity=rebal_qty,
                                reference_price=perp_px,
                                stop_loss_price=perp_px * Decimal("1.35"),
                                market_type_override=MarketType.LINEAR_PERP,
                            )
                        else:
                            await self.ctx.submit_order(
                                symbol=spot_sym,
                                side=OrderSide.BUY,
                                order_type=OrderType.MARKET,
                                quantity=rebal_qty,
                                reference_price=spot_px,
                                stop_loss_price=spot_px * Decimal("0.65"),
                                market_type_override=MarketType.SPOT,
                            )
            return

        # 多币种扫描筛选最高正资金费率且基差正常的标的
        best_sym: str | None = None
        best_rate = self.params.min_funding_rate
        for cand in self.params.candidate_symbols:
            r = self._funding_rates.get(cand, ZERO)
            if r >= best_rate:
                best_rate = r
                best_sym = cand
        if best_sym is None:
            return

        spot_sym = self._to_spot_symbol(best_sym)
        perp_px = self._mark_prices.get(best_sym, event.close)
        spot_px = self._spot_prices.get(spot_sym, perp_px)
        basis_pct = ((perp_px - spot_px) / spot_px) * HUNDRED if spot_px > ZERO else ZERO
        if abs(basis_pct) > self.params.max_basis_pct:
            return

        # 保证金管理：扣除永续腿安全预留资金后计算可开单腿名义规模
        deployable = self.ctx.equity_usdt * (ONE - self.params.margin_reserve_ratio)
        max_leg_usdt = min(self.params.leg_notional_usdt, deployable / Decimal("2"))
        qty = _step_down(max_leg_usdt / perp_px, self.params.qty_step)
        if qty <= ZERO:
            return

        self._active_perp_symbol = best_sym
        await self.ctx.submit_order(
            symbol=spot_sym,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=qty,
            reference_price=spot_px,
            stop_loss_price=spot_px * Decimal("0.7"),
            market_type_override=MarketType.SPOT,
            metadata={"leg": "spot_long", "funding_rate": format(best_rate, "f")},
        )
        await self.ctx.submit_order(
            symbol=best_sym,
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=qty,
            reference_price=perp_px,
            stop_loss_price=perp_px * Decimal("1.3"),
            market_type_override=MarketType.LINEAR_PERP,
            metadata={
                "leg": "perp_short",
                "margin_reserve_ratio": str(self.params.margin_reserve_ratio),
            },
        )
