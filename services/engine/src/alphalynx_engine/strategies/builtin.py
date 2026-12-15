"""内置高精度 Decimal 量化策略库（双均线趋势、RSI 均值回归、中性网格）。"""

from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import OrderSide, OrderType
from alphalynx_shared.types import HUNDRED, ONE, ZERO, quantize_decimal, to_decimal

from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.risk.models import OrderIntent
from alphalynx_engine.strategies.base import EventDrivenStrategy, StrategyContext


class EmaCrossStrategy(EventDrivenStrategy):
    """双 EMA 趋势交叉策略（纯 Decimal 计算）。"""

    code = "trend_ema"
    name_zh = "双均线趋势策略"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self.fast_period = int(self.params.get("fast_period", 9))
        self.slow_period = int(self.params.get("slow_period", 21))
        if self.fast_period < 2 or self.slow_period <= self.fast_period:
            raise ValueError("fast_period 必须 >= 2 且 slow_period > fast_period")
        self.risk_pct = to_decimal(self.params.get("position_pct", "10"))
        self.stop_loss_pct = to_decimal(self.params.get("stop_loss_pct", "2"))
        self.qty_step = to_decimal(self.params.get("qty_step", "0.0001"))

        self._fast_ema: Decimal | None = None
        self._slow_ema: Decimal | None = None
        self._prev_diff: Decimal | None = None
        self._bar_count = 0

    @staticmethod
    def _next_ema(prev: Decimal | None, price: Decimal, period: int) -> Decimal:
        if prev is None:
            return price
        k = Decimal("2") / Decimal(period + 1)
        return (price * k) + (prev * (ONE - k))

    def on_bar(self, ctx: StrategyContext, bar: NormalizedKline) -> list[OrderIntent]:
        self._bar_count += 1
        self._fast_ema = self._next_ema(self._fast_ema, bar.close, self.fast_period)
        self._slow_ema = self._next_ema(self._slow_ema, bar.close, self.slow_period)

        diff = self._fast_ema - self._slow_ema
        prev_diff = self._prev_diff
        self._prev_diff = diff

        if self._bar_count < self.slow_period or prev_diff is None:
            return []

        intents: list[OrderIntent] = []
        # 金叉：做多（若当前为空头先平仓）
        if prev_diff <= ZERO and diff > ZERO:
            if ctx.position_qty < ZERO:
                intents.append(
                    ctx.build_intent(
                        side=OrderSide.BUY,
                        order_type=OrderType.MARKET,
                        quantity=abs(ctx.position_qty),
                        reference_price=bar.close,
                        reduce_only=True,
                    )
                )
            if ctx.position_qty <= ZERO:
                alloc = (ctx.equity_usdt * self.risk_pct) / HUNDRED
                qty = quantize_decimal(alloc / bar.close, self.qty_step)
                if qty > ZERO:
                    sl = bar.close * (ONE - (self.stop_loss_pct / HUNDRED))
                    intents.append(
                        ctx.build_intent(
                            side=OrderSide.BUY,
                            order_type=OrderType.MARKET,
                            quantity=qty,
                            reference_price=bar.close,
                            stop_loss_price=sl,
                        )
                    )
        # 死叉：平多（或反手做空）
        elif prev_diff >= ZERO and diff < ZERO and ctx.position_qty > ZERO:
            intents.append(
                ctx.build_intent(
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=ctx.position_qty,
                    reference_price=bar.close,
                    reduce_only=True,
                )
            )
        return intents


class RsiMeanReversionStrategy(EventDrivenStrategy):
    """RSI 均值回归策略（纯 Decimal Wilder 平滑计算）。"""

    code = "mean_reversion_rsi"
    name_zh = "RSI 均值回归策略"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self.period = int(self.params.get("period", 14))
        self.oversold = to_decimal(self.params.get("oversold", "30"))
        self.overbought = to_decimal(self.params.get("overbought", "70"))
        self.position_pct = to_decimal(self.params.get("position_pct", "10"))
        self.qty_step = to_decimal(self.params.get("qty_step", "0.0001"))

        self._prev_close: Decimal | None = None
        self._avg_gain: Decimal | None = None
        self._avg_loss: Decimal | None = None
        self._gains: list[Decimal] = []
        self._losses: list[Decimal] = []

    def _update_rsi(self, close: Decimal) -> Decimal | None:
        if self._prev_close is None:
            self._prev_close = close
            return None
        delta = close - self._prev_close
        self._prev_close = close
        gain = delta if delta > ZERO else ZERO
        loss = abs(delta) if delta < ZERO else ZERO

        if self._avg_gain is None or self._avg_loss is None:
            self._gains.append(gain)
            self._losses.append(loss)
            if len(self._gains) < self.period:
                return None
            p_dec = Decimal(self.period)
            self._avg_gain = sum(self._gains, ZERO) / p_dec
            self._avg_loss = sum(self._losses, ZERO) / p_dec
        else:
            p_dec = Decimal(self.period)
            p_minus_1 = Decimal(self.period - 1)
            self._avg_gain = ((self._avg_gain * p_minus_1) + gain) / p_dec
            self._avg_loss = ((self._avg_loss * p_minus_1) + loss) / p_dec

        if self._avg_loss == ZERO:
            return HUNDRED
        rs = self._avg_gain / self._avg_loss
        return HUNDRED - (HUNDRED / (ONE + rs))

    def on_bar(self, ctx: StrategyContext, bar: NormalizedKline) -> list[OrderIntent]:
        rsi = self._update_rsi(bar.close)
        if rsi is None:
            return []

        if rsi <= self.oversold and ctx.position_qty == ZERO:
            alloc = (ctx.equity_usdt * self.position_pct) / HUNDRED
            qty = quantize_decimal(alloc / bar.close, self.qty_step)
            if qty > ZERO:
                return [
                    ctx.build_intent(
                        side=OrderSide.BUY,
                        order_type=OrderType.MARKET,
                        quantity=qty,
                        reference_price=bar.close,
                    )
                ]
        elif rsi >= self.overbought and ctx.position_qty > ZERO:
            return [
                ctx.build_intent(
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=ctx.position_qty,
                    reference_price=bar.close,
                    reduce_only=True,
                )
            ]
        return []


class GridNeutralStrategy(EventDrivenStrategy):
    """区间等差网格策略（纯 Decimal 计算）。"""

    code = "grid_neutral"
    name_zh = "区间等差网格策略"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self.lower_price = to_decimal(self.params.get("lower_price", "80000"))
        self.upper_price = to_decimal(self.params.get("upper_price", "110000"))
        self.grid_count = int(self.params.get("grid_count", 10))
        self.order_usdt = to_decimal(self.params.get("order_usdt", "100"))
        self.qty_step = to_decimal(self.params.get("qty_step", "0.0001"))
        if self.upper_price <= self.lower_price or self.grid_count < 2:
            raise ValueError("网格上下限与格数配置无效")
        self._step = (self.upper_price - self.lower_price) / Decimal(self.grid_count)
        self._last_level: int | None = None

    def _price_level(self, price: Decimal) -> int:
        if price <= self.lower_price:
            return 0
        if price >= self.upper_price:
            return self.grid_count
        return int((price - self.lower_price) // self._step)

    def on_bar(self, ctx: StrategyContext, bar: NormalizedKline) -> list[OrderIntent]:
        level = self._price_level(bar.close)
        if self._last_level is None:
            self._last_level = level
            return []

        intents: list[OrderIntent] = []
        if level < self._last_level:
            qty = quantize_decimal(self.order_usdt / bar.close, self.qty_step)
            if qty > ZERO:
                intents.append(
                    ctx.build_intent(
                        side=OrderSide.BUY,
                        order_type=OrderType.MARKET,
                        quantity=qty,
                        reference_price=bar.close,
                    )
                )
        elif level > self._last_level and ctx.position_qty > ZERO:
            sell_qty = min(
                ctx.position_qty,
                quantize_decimal(self.order_usdt / bar.close, self.qty_step),
            )
            if sell_qty > ZERO:
                intents.append(
                    ctx.build_intent(
                        side=OrderSide.SELL,
                        order_type=OrderType.MARKET,
                        quantity=sell_qty,
                        reference_price=bar.close,
                        reduce_only=True,
                    )
                )
        self._last_level = level
        return intents


STRATEGY_REGISTRY: dict[str, type[EventDrivenStrategy]] = {
    EmaCrossStrategy.code: EmaCrossStrategy,
    RsiMeanReversionStrategy.code: RsiMeanReversionStrategy,
    GridNeutralStrategy.code: GridNeutralStrategy,
}


def create_strategy(
    strategy_code: str, params: dict[str, Any] | None = None
) -> EventDrivenStrategy:
    """根据策略标识实例化事件驱动策略对象。"""
    cls = STRATEGY_REGISTRY.get(strategy_code)
    if cls is None:
        raise ValueError(f"未注册的策略编码: {strategy_code}")
    return cls(params)
