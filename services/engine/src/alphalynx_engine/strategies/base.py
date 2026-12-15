"""事件驱动策略抽象基类与上下文模型（回测/影子盘/实盘严格同构）。"""

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
)
from alphalynx_shared.types import ONE, ZERO

from alphalynx_engine.exchange_adapters.models import (
    NormalizedKline,
    NormalizedOrderbook,
    NormalizedTicker,
)
from alphalynx_engine.risk.models import OrderIntent


@dataclass(frozen=True, slots=True)
class StrategyFillEvent:
    """策略收到的成交回报事件（来自交易所私有 WS 或本地影子撮合）。"""

    order_id: str
    symbol: str
    side: OrderSide
    price: Decimal
    quantity: Decimal
    fee_amount: Decimal
    realized_pnl: Decimal
    executed_at_ms: int


@dataclass(slots=True)
class StrategyContext:
    """策略运行时只读/意图生成上下文，不持有任何交易所下单客户端。"""

    tenant_id: str
    user_id: str
    bot_id: str
    credential_id: str
    exchange: ExchangeId
    environment: AccountEnvironment
    market_type: MarketType
    symbol: str
    strategy_code: str
    equity_usdt: Decimal
    available_usdt: Decimal
    position_qty: Decimal = ZERO  # 正数为多头，负数为空头
    avg_entry_price: Decimal = ZERO
    leverage: Decimal = ONE
    params: dict[str, Any] = field(default_factory=dict)

    def build_intent(
        self,
        *,
        side: OrderSide,
        order_type: OrderType,
        quantity: Decimal,
        reference_price: Decimal,
        price: Decimal | None = None,
        stop_loss_price: Decimal | None = None,
        reduce_only: bool = False,
        ai_assisted: bool = False,
    ) -> OrderIntent:
        """构建标准化 OrderIntent（必须先交由 Lynx Shield 审核）。"""
        return OrderIntent(
            intent_id=uuid.uuid4().hex,
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            bot_id=self.bot_id,
            credential_id=self.credential_id,
            exchange=self.exchange,
            environment=self.environment,
            market_type=self.market_type,
            symbol=self.symbol,
            side=side,
            order_type=order_type,
            quantity=quantity,
            price=price,
            reference_price=reference_price,
            leverage=self.leverage,
            stop_loss_price=stop_loss_price,
            reduce_only=reduce_only,
            strategy_code=self.strategy_code,
            ai_assisted=ai_assisted,
        )


class EventDrivenStrategy(ABC):
    """回测与实盘共用同一套事件驱动策略接口。"""

    code: str
    name_zh: str

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        self.params: dict[str, Any] = dict(params or {})

    def on_start(self, ctx: StrategyContext) -> None:
        """策略启动生命周期钩子。"""
        _ = ctx

    @abstractmethod
    def on_bar(self, ctx: StrategyContext, bar: NormalizedKline) -> list[OrderIntent]:
        """K 线闭合或更新事件回调，返回 0..N 个标准化下单意图。"""

    def on_tick(self, ctx: StrategyContext, tick: NormalizedTicker) -> list[OrderIntent]:
        """实时逐笔/Ticker 事件回调（默认空实现，高频策略可重写）。"""
        _ = (ctx, tick)
        return []

    def on_orderbook(self, ctx: StrategyContext, book: NormalizedOrderbook) -> list[OrderIntent]:
        """盘口深度变化回调（默认空实现）。"""
        _ = (ctx, book)
        return []

    def on_fill(self, ctx: StrategyContext, fill: StrategyFillEvent) -> None:
        """成交回报回调。"""
        _ = (ctx, fill)

    def on_stop(self, ctx: StrategyContext) -> None:
        """策略停止生命周期钩子。"""
        _ = ctx
