"""内置核心事件驱动策略实现（基于 BaseStrategy + Pydantic 参数模型 + 自动注册）。"""

from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import MarketType, OrderSide, OrderType
from alphalynx_shared.types import HUNDRED, ONE, ZERO, quantize_decimal
from pydantic import BaseModel, Field, model_validator

from alphalynx_engine.core.events import BarEvent, FillEvent
from alphalynx_engine.core.strategy import BaseStrategy, StrategyMetadata


class EmaTrendParams(BaseModel):
    """双 EMA 趋势跟随策略参数定义。"""

    fast_period: int = Field(default=9, ge=2, le=100, description="快速 EMA 均线周期")
    slow_period: int = Field(default=21, ge=5, le=300, description="慢速 EMA 均线周期")
    position_pct: Decimal = Field(
        default=Decimal("10"), ge=Decimal("1"), le=Decimal("100"), description="单次开仓权益占比%"
    )
    stop_loss_pct: Decimal = Field(
        default=Decimal("2"), ge=Decimal("0.2"), le=Decimal("30"), description="默认止损百分比%"
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="最小下单数量步长")

    @model_validator(mode="after")
    def _validate_periods(self) -> "EmaTrendParams":
        if self.fast_period >= self.slow_period:
            raise ValueError("fast_period 必须严格小于 slow_period")
        return self


class EmaTrendStrategy(BaseStrategy[EmaTrendParams]):
    """双 EMA 趋势交叉策略（全事件驱动与状态持久化）。"""

    params_model = EmaTrendParams
    metadata = StrategyMetadata(
        key="ema_trend",
        name="双均线趋势策略",
        category="trend",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP, MarketType.INVERSE_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("100"),
        suitable_regimes=("trending",),
        description="快慢 EMA 金叉做多、死叉平仓，配合固定百分比止损与 Lynx Shield 风控。",
    )

    def __init__(self, params: dict[str, Any] | EmaTrendParams | None = None) -> None:
        super().__init__(params)
        self._fast_ema: Decimal | None = None
        self._slow_ema: Decimal | None = None
        self._prev_diff: Decimal | None = None
        self._bar_count = 0

    @staticmethod
    def _next_ema(prev: Decimal | None, price: Decimal, period: int) -> Decimal:
        if prev is None:
            return price
        alpha = Decimal("2") / Decimal(period + 1)
        return (price * alpha) + (prev * (ONE - alpha))

    async def on_bar(self, event: BarEvent) -> None:
        self._bar_count += 1
        self._fast_ema = self._next_ema(self._fast_ema, event.close, self.params.fast_period)
        self._slow_ema = self._next_ema(self._slow_ema, event.close, self.params.slow_period)

        diff = self._fast_ema - self._slow_ema
        prev_diff = self._prev_diff
        self._prev_diff = diff

        if self._bar_count < self.params.slow_period or prev_diff is None:
            return

        pos = self.ctx.get_position(event.symbol)
        if prev_diff <= ZERO and diff > ZERO:
            if pos < ZERO:
                await self.ctx.close_position(event.symbol)
            if pos <= ZERO:
                alloc = (self.ctx.equity_usdt * self.params.position_pct) / HUNDRED
                qty = quantize_decimal(alloc / event.close, self.params.qty_step)
                if qty > ZERO:
                    sl = event.close * (ONE - (self.params.stop_loss_pct / HUNDRED))
                    await self.ctx.submit_order(
                        symbol=event.symbol,
                        side=OrderSide.BUY,
                        order_type=OrderType.MARKET,
                        quantity=qty,
                        reference_price=event.close,
                        stop_loss_price=sl,
                    )
        elif prev_diff >= ZERO and diff < ZERO and pos > ZERO:
            await self.ctx.close_position(event.symbol)

    def save_state(self) -> dict[str, Any]:
        return {
            "fast_ema": str(self._fast_ema) if self._fast_ema is not None else None,
            "slow_ema": str(self._slow_ema) if self._slow_ema is not None else None,
            "prev_diff": str(self._prev_diff) if self._prev_diff is not None else None,
            "bar_count": self._bar_count,
        }

    def load_state(self, state: dict[str, Any]) -> None:
        self._fast_ema = Decimal(state["fast_ema"]) if state.get("fast_ema") else None
        self._slow_ema = Decimal(state["slow_ema"]) if state.get("slow_ema") else None
        self._prev_diff = Decimal(state["prev_diff"]) if state.get("prev_diff") else None
        self._bar_count = int(state.get("bar_count") or 0)


class RsiReversionParams(BaseModel):
    """RSI 均值回归策略参数定义。"""

    rsi_period: int = Field(default=14, ge=3, le=60, description="RSI 计算周期")
    oversold: Decimal = Field(
        default=Decimal("30"), ge=Decimal("5"), le=Decimal("45"), description="超卖买入阈值"
    )
    overbought: Decimal = Field(
        default=Decimal("70"), ge=Decimal("55"), le=Decimal("95"), description="超买卖出阈值"
    )
    position_pct: Decimal = Field(
        default=Decimal("10"), ge=Decimal("1"), le=Decimal("100"), description="单次建仓权益占比%"
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="下单步长")


class RsiReversionStrategy(BaseStrategy[RsiReversionParams]):
    """RSI 超买超卖均值回归策略。"""

    params_model = RsiReversionParams
    metadata = StrategyMetadata(
        key="rsi_reversion",
        name="RSI 均值回归策略",
        category="mean_reversion",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("100"),
        suitable_regimes=("ranging",),
        description="基于策略上下文内置增量 RSI 指标在震荡区间低吸高抛。",
    )

    async def on_bar(self, event: BarEvent) -> None:
        indicators = self.ctx.get_indicators(event.symbol)
        rsi_val = indicators.get("rsi")
        if rsi_val is None or not isinstance(rsi_val, Decimal):
            return

        pos = self.ctx.get_position(event.symbol)
        if rsi_val <= self.params.oversold and pos <= ZERO:
            alloc = (self.ctx.equity_usdt * self.params.position_pct) / HUNDRED
            qty = quantize_decimal(alloc / event.close, self.params.qty_step)
            if qty > ZERO:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=event.close,
                )
        elif rsi_val >= self.params.overbought and pos > ZERO:
            await self.ctx.close_position(event.symbol)


class GridNeutralParams(BaseModel):
    """震荡网格策略参数定义。"""

    lower_price: Decimal = Field(default=Decimal("50000"), gt=ZERO, description="网格下边界价格")
    upper_price: Decimal = Field(default=Decimal("80000"), gt=ZERO, description="网格上边界价格")
    grid_count: int = Field(default=10, ge=2, le=100, description="网格数量")
    order_qty: Decimal = Field(default=Decimal("0.01"), gt=ZERO, description="每格挂单数量")


class GridNeutralStrategy(BaseStrategy[GridNeutralParams]):
    """等差区间震荡网格策略。"""

    params_model = GridNeutralParams
    metadata = StrategyMetadata(
        key="grid_neutral",
        name="区间震荡网格策略",
        category="grid",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="low",
        min_capital_usdt=Decimal("200"),
        suitable_regimes=("ranging",),
        description="在预设价格区间内等间距布置买卖网格并滚动捕获震荡价差。",
    )

    def __init__(self, params: dict[str, Any] | GridNeutralParams | None = None) -> None:
        super().__init__(params)
        self._initialized_grid = False
        self._fill_count = 0

    async def on_bar(self, event: BarEvent) -> None:
        if self._initialized_grid:
            return
        if not self.params.lower_price <= event.close <= self.params.upper_price:
            return
        self._initialized_grid = True
        step = (self.params.upper_price - self.params.lower_price) / Decimal(self.params.grid_count)
        buy_px = quantize_decimal(event.close - step, Decimal("0.1"))
        if buy_px > ZERO:
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=self.params.order_qty,
                price=buy_px,
                reference_price=event.close,
            )

    async def on_fill(self, event: FillEvent) -> None:
        self._fill_count += 1

    def save_state(self) -> dict[str, Any]:
        return {
            "initialized_grid": self._initialized_grid,
            "fill_count": self._fill_count,
        }

    def load_state(self, state: dict[str, Any]) -> None:
        self._initialized_grid = bool(state.get("initialized_grid", False))
        self._fill_count = int(state.get("fill_count") or 0)
