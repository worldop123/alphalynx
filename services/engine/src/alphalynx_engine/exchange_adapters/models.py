"""交易所标准化领域模型（全量采用 Decimal 与 UTC 毫秒时间戳）。"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderStatus,
    OrderType,
)
from alphalynx_shared.exceptions import WithdrawPermissionForbiddenError
from alphalynx_shared.types import ZERO


def parse_exchange_decimal(raw: object, *, default: Decimal | None = None) -> Decimal:
    """在交易所外部 JSON 边界安全解析数值为 Decimal，禁止内部使用 float 参与运算。"""
    if raw is None or raw == "":
        if default is not None:
            return default
        raise ValueError("交易所返回数值字段为空")
    if isinstance(raw, Decimal):
        val = raw
    elif isinstance(raw, (int, str, float)):
        try:
            # 对外部接口传回的 float 先用 str() 转十进制文本表示，避免二进制浮点污染后续算术
            val = Decimal(str(raw))
        except InvalidOperation as exc:
            raise ValueError(f"无法解析交易所数值: {raw!r}") from exc
    else:
        raise TypeError(f"不支持解析为 Decimal 的外部字段类型: {type(raw).__name__}")

    if not val.is_finite():
        raise ValueError(f"交易所数值必须为有限实数: {val!r}")
    return val


@dataclass(frozen=True, slots=True)
class ApiPermissionReport:
    """交易所 API Key 权限探测报告。"""

    exchange: ExchangeId
    environment: AccountEnvironment
    can_read: bool
    can_trade: bool
    can_withdraw: bool
    raw_flags: dict[str, bool] = field(default_factory=dict)

    def ensure_safe_to_bind(self) -> None:
        """强制校验：严禁绑定带提现权限的 Key，且必须具备读取/交易权限。"""
        if self.can_withdraw:
            raise WithdrawPermissionForbiddenError(
                f"{self.exchange.value} API Key 包含提现权限，平台非托管安全策略已拒绝绑定"
            )
        if not self.can_read:
            raise PermissionError(f"{self.exchange.value} API Key 缺少只读权限")


@dataclass(frozen=True, slots=True)
class InstrumentInfo:
    """标准化交易对元数据（覆盖现货/U本位永续/币本位/交割/期权）。"""

    exchange: ExchangeId
    symbol: str
    raw_symbol: str
    market_type: MarketType
    base: str
    quote: str
    settle: str | None
    tick_size: Decimal
    lot_size: Decimal
    min_notional: Decimal
    contract_size: Decimal = Decimal("1")
    max_leverage: Decimal = Decimal("1")
    is_active: bool = True


@dataclass(frozen=True, slots=True)
class OrderbookLevel:
    """盘口深度单档位。"""

    price: Decimal
    quantity: Decimal


@dataclass(frozen=True, slots=True)
class NormalizedTicker:
    """标准化实时行情事件。"""

    exchange: ExchangeId
    environment: AccountEnvironment
    market_type: MarketType
    symbol: str
    last_price: Decimal
    bid_price: Decimal | None
    ask_price: Decimal | None
    volume_24h: Decimal
    funding_rate: Decimal | None
    mark_price: Decimal | None
    index_price: Decimal | None
    event_ts_ms: int


@dataclass(frozen=True, slots=True)
class NormalizedKline:
    """标准化 K 线事件。"""

    exchange: ExchangeId
    environment: AccountEnvironment
    market_type: MarketType
    symbol: str
    timeframe: str
    open_time_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    is_closed: bool


@dataclass(frozen=True, slots=True)
class NormalizedOrderbook:
    """标准化盘口深度事件。"""

    exchange: ExchangeId
    environment: AccountEnvironment
    market_type: MarketType
    symbol: str
    bids: tuple[OrderbookLevel, ...]
    asks: tuple[OrderbookLevel, ...]
    event_ts_ms: int
    checksum: int | None = None


@dataclass(frozen=True, slots=True)
class NormalizedTrade:
    """标准化逐笔成交事件。"""

    exchange: ExchangeId
    environment: AccountEnvironment
    market_type: MarketType
    symbol: str
    trade_id: str
    side: OrderSide
    price: Decimal
    quantity: Decimal
    event_ts_ms: int


@dataclass(frozen=True, slots=True)
class NormalizedBalance:
    """标准化账户资产余额。"""

    exchange: ExchangeId
    environment: AccountEnvironment
    asset: str
    free: Decimal
    used: Decimal
    total: Decimal
    event_ts_ms: int


@dataclass(frozen=True, slots=True)
class NormalizedPosition:
    """标准化合约/期权持仓（含未实现盈亏与强平价）。"""

    exchange: ExchangeId
    environment: AccountEnvironment
    market_type: MarketType
    symbol: str
    side: OrderSide
    quantity: Decimal
    entry_price: Decimal
    mark_price: Decimal
    liquidation_price: Decimal | None
    leverage: Decimal
    unrealized_pnl: Decimal
    margin_used: Decimal
    event_ts_ms: int


@dataclass(frozen=True, slots=True)
class NormalizedOrder:
    """标准化委托与成交状态。"""

    exchange: ExchangeId
    environment: AccountEnvironment
    market_type: MarketType
    symbol: str
    client_order_id: str | None
    exchange_order_id: str
    side: OrderSide
    order_type: OrderType
    status: OrderStatus
    price: Decimal | None
    quantity: Decimal
    filled_quantity: Decimal
    avg_fill_price: Decimal | None
    fee_amount: Decimal = ZERO
    fee_currency: str | None = None
    event_ts_ms: int = 0
