"""核心策略事件定义（回测、模拟盘、本地影子盘与实盘统一事件驱动接口）。"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import OrderSide


@dataclass(frozen=True, slots=True)
class BarEvent:
    """K 线闭合或增量更新事件。"""

    exchange: str
    symbol: str
    timeframe: str
    open_time_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    is_closed: bool = True


@dataclass(frozen=True, slots=True)
class TickEvent:
    """逐笔/Ticker 最新价格事件。"""

    exchange: str
    symbol: str
    last: Decimal
    bid: Decimal | None = None
    ask: Decimal | None = None
    volume_24h: Decimal | None = None
    ts_ms: int = 0


@dataclass(frozen=True, slots=True)
class OrderBookEvent:
    """盘口深度快照/更新事件。"""

    exchange: str
    symbol: str
    bids: tuple[tuple[Decimal, Decimal], ...]
    asks: tuple[tuple[Decimal, Decimal], ...]
    ts_ms: int = 0


@dataclass(frozen=True, slots=True)
class FundingEvent:
    """永续合约资金费率与标记价格结算事件。"""

    exchange: str
    symbol: str
    funding_rate: Decimal
    mark_price: Decimal | None = None
    next_funding_ts_ms: int | None = None
    ts_ms: int = 0


@dataclass(frozen=True, slots=True)
class OrderUpdateEvent:
    """订单状态更新事件（来自交易所私有 WS 或本地影子撮合）。"""

    order_id: str
    client_order_id: str | None
    symbol: str
    side: OrderSide
    order_type: str
    status: str
    amount: Decimal
    filled: Decimal
    price: Decimal | None = None
    average_price: Decimal | None = None
    ts_ms: int = 0


@dataclass(frozen=True, slots=True)
class FillEvent:
    """逐笔成交回报事件（来自交易所私有 WS 或本地影子撮合）。"""

    trade_id: str
    order_id: str
    client_order_id: str | None
    symbol: str
    side: OrderSide
    price: Decimal
    amount: Decimal
    fee: Decimal
    fee_currency: str | None
    realized_pnl: Decimal
    ts_ms: int = 0


@dataclass(frozen=True, slots=True)
class TimerEvent:
    """定时驱动事件（如定期调仓、状态快照或风控巡检）。"""

    timer_id: str
    interval_seconds: int
    fired_at_ms: int


@dataclass(frozen=True, slots=True)
class AISignalEvent:
    """来自 Lynx Council AI 多专家委员会的分析辅助信号事件。"""

    signal_id: str
    symbol: str
    stance: str  # bullish | bearish | neutral
    confidence: Decimal
    suggested_action: str
    reason: str
    metadata: dict[str, Any] = field(default_factory=dict)
    ts_ms: int = 0


StrategyEvent = (
    BarEvent
    | TickEvent
    | OrderBookEvent
    | FundingEvent
    | OrderUpdateEvent
    | FillEvent
    | TimerEvent
    | AISignalEvent
)
