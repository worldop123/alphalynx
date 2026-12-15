"""本地影子盘（Shadow Paper Trading）高精度 Decimal 撮合引擎。

使用实盘真实行情在本地撮合与核算资金、滑点、手续费和强平状态，
避免交易所测试网流动性/K 线失真对策略评估造成误导。
"""

import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from alphalynx_shared.enums import OrderSide, OrderStatus, OrderType
from alphalynx_shared.types import ONE, ZERO, to_decimal

from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    OrderIntent,
    RestingOrderRef,
)


@dataclass(slots=True)
class ShadowPosition:
    """影子盘单标的持仓状态（quantity > 0 为多头，< 0 为空头）。"""

    symbol: str
    quantity: Decimal = ZERO
    avg_entry_price: Decimal = ZERO
    leverage: Decimal = ONE

    def unrealized_pnl(self, mark_price: Decimal) -> Decimal:
        if self.quantity == ZERO:
            return ZERO
        return (mark_price - self.avg_entry_price) * self.quantity


@dataclass(frozen=True, slots=True)
class ShadowFill:
    """影子盘逐笔成交记录。"""

    fill_id: str
    order_id: str
    intent_id: str
    symbol: str
    side: OrderSide
    price: Decimal
    quantity: Decimal
    fee_usdt: Decimal
    realized_pnl_usdt: Decimal
    executed_at_ms: int


@dataclass(slots=True)
class ShadowRestingOrder:
    """影子盘挂单队列条目。"""

    order_id: str
    intent: OrderIntent
    created_at_ms: int
    status: OrderStatus = OrderStatus.OPEN


@dataclass(slots=True)
class ShadowMatchingEngine:
    """基于实盘行情的本地撮合账本引擎（全量 Decimal，零 float）。"""

    initial_capital_usdt: Decimal = Decimal("10000")
    maker_fee_rate: Decimal = Decimal("0.0002")  # 0.02%
    taker_fee_rate: Decimal = Decimal("0.0005")  # 0.05%
    slippage_rate: Decimal = Decimal("0.0003")  # 0.03%

    cash_usdt: Decimal = field(init=False)
    realized_pnl_usdt: Decimal = field(default=ZERO, init=False)
    total_fees_usdt: Decimal = field(default=ZERO, init=False)
    peak_equity_usdt: Decimal = field(init=False)
    daily_start_equity_usdt: Decimal = field(init=False)
    positions: dict[str, ShadowPosition] = field(default_factory=dict, init=False)
    resting_orders: list[ShadowRestingOrder] = field(default_factory=list, init=False)
    fills: list[ShadowFill] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        self.initial_capital_usdt = to_decimal(self.initial_capital_usdt)
        self.cash_usdt = self.initial_capital_usdt
        self.peak_equity_usdt = self.initial_capital_usdt
        self.daily_start_equity_usdt = self.initial_capital_usdt

    def get_resting_refs(self) -> tuple[RestingOrderRef, ...]:
        """返回当前活跃挂单摘要，供 Lynx Shield 反自成交检查。"""
        return tuple(
            RestingOrderRef(
                order_id=o.order_id,
                credential_id=o.intent.credential_id,
                symbol=o.intent.symbol,
                side=o.intent.side,
                order_type=o.intent.order_type,
                price=o.intent.price,
            )
            for o in self.resting_orders
        )

    def _apply_fill(
        self,
        *,
        order_id: str,
        intent: OrderIntent,
        fill_price: Decimal,
        is_taker: bool,
        ts_ms: int,
    ) -> ShadowFill:
        qty = intent.quantity
        signed_delta = qty if intent.side == OrderSide.BUY else -qty
        fee_rate = self.taker_fee_rate if is_taker else self.maker_fee_rate
        fee_usdt = fill_price * qty * fee_rate

        pos = self.positions.get(intent.symbol)
        if pos is None:
            pos = ShadowPosition(symbol=intent.symbol, leverage=intent.leverage)
            self.positions[intent.symbol] = pos
        else:
            pos.leverage = intent.leverage

        realized = ZERO
        if (
            pos.quantity == ZERO
            or (pos.quantity > ZERO and signed_delta > ZERO)
            or (pos.quantity < ZERO and signed_delta < ZERO)
        ):
            # 开仓或同向加仓：加权平均开仓价
            total_abs = abs(pos.quantity) + abs(signed_delta)
            new_avg = (
                (abs(pos.quantity) * pos.avg_entry_price) + (abs(signed_delta) * fill_price)
            ) / total_abs
            pos.quantity += signed_delta
            pos.avg_entry_price = new_avg
        else:
            # 反向平仓或反手
            closing_qty = min(abs(pos.quantity), abs(signed_delta))
            if pos.quantity > ZERO:
                realized = (fill_price - pos.avg_entry_price) * closing_qty
            else:
                realized = (pos.avg_entry_price - fill_price) * closing_qty

            remaining_signed = pos.quantity + signed_delta
            if remaining_signed == ZERO:
                pos.quantity = ZERO
                pos.avg_entry_price = ZERO
            elif (pos.quantity > ZERO and remaining_signed > ZERO) or (
                pos.quantity < ZERO and remaining_signed < ZERO
            ):
                pos.quantity = remaining_signed
            else:
                # 反向穿透开新仓
                pos.quantity = remaining_signed
                pos.avg_entry_price = fill_price

        self.realized_pnl_usdt += realized
        self.total_fees_usdt += fee_usdt
        self.cash_usdt += realized - fee_usdt

        fill = ShadowFill(
            fill_id=uuid.uuid4().hex,
            order_id=order_id,
            intent_id=intent.intent_id,
            symbol=intent.symbol,
            side=intent.side,
            price=fill_price,
            quantity=qty,
            fee_usdt=fee_usdt,
            realized_pnl_usdt=realized,
            executed_at_ms=ts_ms,
        )
        self.fills.append(fill)
        return fill

    def submit_order(
        self,
        intent: OrderIntent,
        *,
        best_bid: Decimal,
        best_ask: Decimal,
        ts_ms: int,
    ) -> tuple[OrderStatus, ShadowFill | None, str]:
        """提交订单至本地影子撮合引擎，返回 (订单状态, 成交明细或None, order_id)。"""
        order_id = f"shadow-{uuid.uuid4().hex[:16]}"
        if intent.order_type == OrderType.MARKET:
            fill_price = (
                best_ask * (ONE + self.slippage_rate)
                if intent.side == OrderSide.BUY
                else best_bid * (ONE - self.slippage_rate)
            )
            fill = self._apply_fill(
                order_id=order_id,
                intent=intent,
                fill_price=fill_price,
                is_taker=True,
                ts_ms=ts_ms,
            )
            self._update_peak(intent.symbol, fill_price)
            return OrderStatus.FILLED, fill, order_id

        # 限价单：若可直接吃单则立即按盘口价成交，否则挂单等待
        limit_price = intent.price if intent.price is not None else best_ask
        if intent.side == OrderSide.BUY and limit_price >= best_ask:
            if intent.order_type == OrderType.POST_ONLY:
                return OrderStatus.CANCELED, None, order_id
            fill = self._apply_fill(
                order_id=order_id,
                intent=intent,
                fill_price=best_ask,
                is_taker=True,
                ts_ms=ts_ms,
            )
            self._update_peak(intent.symbol, best_ask)
            return OrderStatus.FILLED, fill, order_id

        if intent.side == OrderSide.SELL and limit_price <= best_bid:
            if intent.order_type == OrderType.POST_ONLY:
                return OrderStatus.CANCELED, None, order_id
            fill = self._apply_fill(
                order_id=order_id,
                intent=intent,
                fill_price=best_bid,
                is_taker=True,
                ts_ms=ts_ms,
            )
            self._update_peak(intent.symbol, best_bid)
            return OrderStatus.FILLED, fill, order_id

        self.resting_orders.append(
            ShadowRestingOrder(order_id=order_id, intent=intent, created_at_ms=ts_ms)
        )
        return OrderStatus.OPEN, None, order_id

    def on_kline_bar(self, bar: NormalizedKline) -> list[ShadowFill]:
        """基于实盘 K 线高低价撮合影子盘挂单。"""
        triggered: list[ShadowFill] = []
        remaining: list[ShadowRestingOrder] = []
        for resting in self.resting_orders:
            if resting.intent.symbol != bar.symbol or resting.intent.price is None:
                remaining.append(resting)
                continue
            limit_px = resting.intent.price
            matched = (resting.intent.side == OrderSide.BUY and bar.low <= limit_px) or (
                resting.intent.side == OrderSide.SELL and bar.high >= limit_px
            )
            if matched:
                triggered.append(
                    self._apply_fill(
                        order_id=resting.order_id,
                        intent=resting.intent,
                        fill_price=limit_px,
                        is_taker=False,
                        ts_ms=bar.open_time_ms,
                    )
                )
            else:
                remaining.append(resting)
        self.resting_orders = remaining
        self._update_peak(bar.symbol, bar.close)
        return triggered

    def equity_usdt(self, mark_prices: dict[str, Decimal]) -> Decimal:
        """计算当前影子盘总权益（现金 + 未实现盈亏）。"""
        unrealized = ZERO
        for sym, pos in self.positions.items():
            if pos.quantity != ZERO and sym in mark_prices:
                unrealized += pos.unrealized_pnl(mark_prices[sym])
        return self.cash_usdt + unrealized

    def _update_peak(self, symbol: str, mark_price: Decimal) -> None:
        eq = self.equity_usdt({symbol: mark_price})
        if eq > self.peak_equity_usdt:
            self.peak_equity_usdt = eq

    def reset_daily_baseline(self, mark_prices: dict[str, Decimal]) -> None:
        self.daily_start_equity_usdt = self.equity_usdt(mark_prices)

    def to_risk_snapshot(self, mark_prices: dict[str, Decimal]) -> AccountRiskSnapshot:
        eq = self.equity_usdt(mark_prices)
        if eq > self.peak_equity_usdt:
            self.peak_equity_usdt = eq
        daily_pnl = eq - self.daily_start_equity_usdt
        return AccountRiskSnapshot(
            current_equity_usdt=eq,
            peak_equity_usdt=self.peak_equity_usdt,
            daily_start_equity_usdt=self.daily_start_equity_usdt,
            daily_pnl_usdt=daily_pnl,
        )
