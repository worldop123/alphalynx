"""交易所适配器抽象接口（REST 快照/校对 + WebSocket 实时流）。"""

from abc import ABC, abstractmethod
from decimal import Decimal

from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
)

from alphalynx_engine.exchange_adapters.models import (
    ApiPermissionReport,
    InstrumentInfo,
    NormalizedBalance,
    NormalizedKline,
    NormalizedOrder,
    NormalizedOrderbook,
    NormalizedPosition,
    NormalizedTicker,
    NormalizedTrade,
)


class ExchangeAdapter(ABC):
    """统一交易所适配器契约，屏蔽不同交易所接口与环境差异。"""

    exchange_id: ExchangeId
    environment: AccountEnvironment

    @abstractmethod
    async def close(self) -> None:
        """关闭底层 HTTP 与 WebSocket 连接池。"""

    @abstractmethod
    async def inspect_api_permissions(self) -> ApiPermissionReport:
        """探测 API Key 权限（只读/交易/提现），用于绑定拦截。"""

    @abstractmethod
    async def load_instruments(
        self, *, market_type: MarketType | None = None
    ) -> list[InstrumentInfo]:
        """加载并标准化交易所交易对（现货/永续/交割/期权）。"""

    # --- REST 初始快照与定时校对接口 ---
    @abstractmethod
    async def fetch_ticker(self, symbol: str) -> NormalizedTicker:
        """REST 获取单交易对初始行情快照。"""

    @abstractmethod
    async def fetch_ohlcv(
        self, symbol: str, timeframe: str, *, limit: int = 200
    ) -> list[NormalizedKline]:
        """REST 获取历史 K 线快照。"""

    @abstractmethod
    async def fetch_orderbook(self, symbol: str, *, limit: int = 20) -> NormalizedOrderbook:
        """REST 获取盘口深度快照。"""

    @abstractmethod
    async def fetch_balances(self) -> list[NormalizedBalance]:
        """REST 获取账户初始资产余额快照。"""

    @abstractmethod
    async def fetch_positions(self) -> list[NormalizedPosition]:
        """REST 获取账户初始持仓快照。"""

    @abstractmethod
    async def fetch_open_orders(self, symbol: str | None = None) -> list[NormalizedOrder]:
        """REST 获取当前挂单快照。"""

    @abstractmethod
    async def fetch_recent_trades(
        self, symbol: str | None = None, *, since_ms: int | None = None
    ) -> list[NormalizedOrder]:
        """REST 获取近期账户委托/成交校对记录。"""

    # --- WebSocket 实时订阅接口（主数据链路）---
    @abstractmethod
    async def watch_ticker(self, symbol: str) -> NormalizedTicker:
        """WS 监听实时 Ticker。"""

    @abstractmethod
    async def watch_ohlcv(self, symbol: str, timeframe: str) -> list[NormalizedKline]:
        """WS 监听实时 K 线更新。"""

    @abstractmethod
    async def watch_orderbook(self, symbol: str, *, limit: int = 20) -> NormalizedOrderbook:
        """WS 监听实时盘口深度。"""

    @abstractmethod
    async def watch_trades(self, symbol: str) -> list[NormalizedTrade]:
        """WS 监听公共逐笔成交。"""

    @abstractmethod
    async def watch_balances(self) -> list[NormalizedBalance]:
        """私有 WS 监听账户资产余额变化。"""

    @abstractmethod
    async def watch_positions(self) -> list[NormalizedPosition]:
        """私有 WS 监听仓位与未实现盈亏变化。"""

    @abstractmethod
    async def watch_orders(self, symbol: str | None = None) -> list[NormalizedOrder]:
        """私有 WS 监听委托与成交（含用户在交易所 App 的手动下单）。"""

    # --- 下单与撤单接口（仅限通过 Lynx Shield 校验后的 ExecutionRouter 调用）---
    @abstractmethod
    async def place_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        order_type: OrderType,
        quantity: Decimal,
        price: Decimal | None = None,
        client_order_id: str | None = None,
        reduce_only: bool = False,
    ) -> NormalizedOrder:
        """向交易所提交委托订单。"""

    @abstractmethod
    async def cancel_order(self, *, symbol: str, order_id: str) -> bool:
        """撤销交易所挂单。"""
