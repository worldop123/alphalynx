"""交易所适配层统一类型与数据结构（全部金额/价格/数量/Greeks 强制使用 Decimal）。"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from alphalynx_shared.enums import AccountEnvironment, MarketType, OrderSide
from alphalynx_shared.types import ONE, ZERO


class MarginMode(StrEnum):
    """保证金模式：逐仓 / 全仓。"""

    ISOLATED = "isolated"
    CROSS = "cross"


class PositionMode(StrEnum):
    """持仓模式：单向持仓 / 双向持仓。"""

    ONE_WAY = "one_way"
    HEDGE = "hedge"


class TimeInForce(StrEnum):
    """订单有效方式。"""

    GTC = "GTC"
    IOC = "IOC"
    FOK = "FOK"
    GTX = "GTX"


class OrderTriggerType(StrEnum):
    """适配器统一订单类型（涵盖限价、市价、止损、止盈、条件单）。"""

    LIMIT = "limit"
    MARKET = "market"
    STOP_LOSS = "stop_loss"
    TAKE_PROFIT = "take_profit"
    CONDITIONAL = "conditional"


@dataclass(slots=True, frozen=True)
class MarketInfo:
    """统一交易对元数据（精度、最小数量、最小名义价值、合约面值、tick/step size）。"""

    symbol: str
    exchange_symbol: str
    base: str
    quote: str
    settle: str | None
    market_type: MarketType
    price_precision: Decimal
    amount_precision: Decimal
    tick_size: Decimal
    step_size: Decimal
    min_amount: Decimal
    max_amount: Decimal | None
    min_notional: Decimal
    contract_size: Decimal
    active: bool = True
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class ApiPermissionsResult:
    """API Key 权限检测结果。"""

    read: bool
    trade: bool
    withdraw: bool
    ip_restricted: bool = False
    ips: tuple[str, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, bool]:
        """返回标准 {read, trade, withdraw} 布尔字典。"""
        return {
            "read": self.read,
            "trade": self.trade,
            "withdraw": self.withdraw,
        }


@dataclass(slots=True, frozen=True)
class BalanceItem:
    """单币种余额条目。"""

    currency: str
    free: Decimal
    used: Decimal
    total: Decimal
    equity: Decimal | None = None
    unrealized_pnl: Decimal = ZERO


@dataclass(slots=True, frozen=True)
class PositionItem:
    """统一持仓条目。"""

    symbol: str
    side: str
    contracts: Decimal
    notional: Decimal
    entry_price: Decimal
    mark_price: Decimal
    liquidation_price: Decimal | None
    leverage: Decimal
    margin_mode: MarginMode
    unrealized_pnl: Decimal
    timestamp: datetime
    margin: Decimal = ZERO
    contract_size: Decimal = ONE


@dataclass(slots=True, frozen=True)
class AccountConfigInfo:
    """交易所账户级别配置信息。"""

    exchange: str
    env: AccountEnvironment
    account_mode: str
    position_mode: PositionMode
    margin_mode: MarginMode
    max_leverage: Decimal | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class OrderRequest:
    """统一下单请求。"""

    symbol: str
    side: OrderSide
    order_type: OrderTriggerType
    amount: Decimal
    price: Decimal | None = None
    stop_price: Decimal | None = None
    trigger_price: Decimal | None = None
    time_in_force: TimeInForce = TimeInForce.GTC
    post_only: bool = False
    reduce_only: bool = False
    client_order_id: str | None = None
    margin_mode: MarginMode | None = None
    position_side: str | None = None
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class OrderInfo:
    """统一订单状态响应。"""

    order_id: str
    client_order_id: str | None
    symbol: str
    side: OrderSide
    order_type: str
    status: str
    amount: Decimal
    filled: Decimal
    remaining: Decimal
    price: Decimal | None
    average_price: Decimal | None
    stop_price: Decimal | None
    created_at: datetime
    updated_at: datetime
    fee: Decimal = ZERO
    fee_currency: str | None = None
    post_only: bool = False
    reduce_only: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class TradeFill:
    """统一个人成交记录条目。"""

    trade_id: str
    order_id: str
    symbol: str
    side: OrderSide
    price: Decimal
    amount: Decimal
    cost: Decimal
    fee: Decimal
    fee_currency: str | None
    taker_or_maker: str | None
    timestamp: datetime
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class OhlcvCandle:
    """统一 K 线数据条目。"""

    timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


@dataclass(slots=True, frozen=True)
class OrderBookLevel:
    """盘口深度单档报价。"""

    price: Decimal
    amount: Decimal


@dataclass(slots=True, frozen=True)
class OrderBookSnapshot:
    """盘口深度快照。"""

    symbol: str
    bids: tuple[OrderBookLevel, ...]
    asks: tuple[OrderBookLevel, ...]
    timestamp: datetime
    nonce: int | None = None


@dataclass(slots=True, frozen=True)
class TickerInfo:
    """统一 Ticker 行情。"""

    symbol: str
    last: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    high_24h: Decimal | None
    low_24h: Decimal | None
    volume_24h: Decimal | None
    quote_volume_24h: Decimal | None
    timestamp: datetime


@dataclass(slots=True, frozen=True)
class FundingRateInfo:
    """当前资金费率信息。"""

    symbol: str
    funding_rate: Decimal
    next_funding_rate: Decimal | None
    funding_timestamp: datetime | None
    next_funding_timestamp: datetime | None
    mark_price: Decimal | None
    index_price: Decimal | None
    timestamp: datetime


@dataclass(slots=True, frozen=True)
class FundingHistoryItem:
    """历史资金费率条目。"""

    symbol: str
    funding_rate: Decimal
    timestamp: datetime


@dataclass(slots=True, frozen=True)
class MarkPriceInfo:
    """标记价格与指数价格。"""

    symbol: str
    mark_price: Decimal
    index_price: Decimal | None
    timestamp: datetime


@dataclass(slots=True, frozen=True)
class OptionGreeks:
    """期权希腊字母风险指标。"""

    delta: Decimal | None
    gamma: Decimal | None
    theta: Decimal | None
    vega: Decimal | None
    rho: Decimal | None = None
    implied_volatility: Decimal | None = None


@dataclass(slots=True, frozen=True)
class OptionContractInfo:
    """期权合约链条目（含 Greeks 与隐含波动率）。"""

    symbol: str
    underlying: str
    strike: Decimal
    expiry: datetime
    option_type: str
    mark_price: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    open_interest: Decimal | None
    greeks: OptionGreeks
    timestamp: datetime


@dataclass(slots=True, frozen=True)
class UnifiedMarginSnapshot:
    """统一账户 / 组合保证金精确可用保证金与强平距离快照（Decimal）。"""

    exchange: str
    env: AccountEnvironment
    account_mode: str  # simple | unified_uta | portfolio_margin | cross_margin
    portfolio_margin_enabled: bool
    total_equity_usdt: Decimal
    available_margin_usdt: Decimal
    initial_margin_usdt: Decimal
    maintenance_margin_usdt: Decimal
    margin_ratio_pct: Decimal
    liquidation_distance_pct: Decimal | None
    timestamp: datetime
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class WalletBalanceItem:
    """全钱包扫描分账户资产明细（spot / trading / funding / usdm / coinm / margin / earn）。"""

    wallet_type: str
    currency: str
    free: Decimal
    used: Decimal
    total: Decimal
    usd_value: Decimal | None = None
    updated_at: datetime | None = None


@dataclass(slots=True, frozen=True)
class AccountLedgerItem:
    """交易所非交易流水与资金变动明细（资金费/清算/ADL/交割/返佣/充提/划转）。"""

    bill_id: str
    bill_type: str  # funding_fee | liquidation | adl | settlement | rebate | fee | deposit | withdraw | transfer
    currency: str
    amount: Decimal
    symbol: str | None = None
    order_id: str | None = None
    timestamp: datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)
