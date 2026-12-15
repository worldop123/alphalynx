"""AlphaLynx · 灵犀 交易所统一异步抽象基类 (ExchangeAdapter)。

定义账户管理、交易执行、市场行情、期权链 Greeks、合约元数据与 API Key 权限检测的标准接口。
"""

from abc import ABC, abstractmethod
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import AccountEnvironment, MarketType

from alphalynx_engine.exchanges.types import (
    AccountConfigInfo,
    AccountLedgerItem,
    ApiPermissionsResult,
    BalanceItem,
    FundingHistoryItem,
    FundingRateInfo,
    MarginMode,
    MarketInfo,
    MarkPriceInfo,
    OhlcvCandle,
    OptionContractInfo,
    OrderBookSnapshot,
    OrderInfo,
    OrderRequest,
    PositionItem,
    PositionMode,
    TickerInfo,
    TradeFill,
    WalletBalanceItem,
)


class ExchangeAdapter(ABC):
    """全异步交易所适配器抽象基类。"""

    exchange: str
    env: AccountEnvironment

    def __init__(
        self,
        *,
        exchange: str,
        env: AccountEnvironment | str = AccountEnvironment.DEMO,
        trace_id: str = "",
        user_id: str | None = None,
        bot_id: str | None = None,
    ) -> None:
        self.exchange = exchange.strip().lower()
        self.env = env if isinstance(env, AccountEnvironment) else AccountEnvironment(env.lower())
        self.trace_id = trace_id
        self.user_id = user_id
        self.bot_id = bot_id

    # ------------------------------------------------------------------
    # 账户管理
    # ------------------------------------------------------------------
    @abstractmethod
    async def fetch_balance(self, account_type: str | None = None) -> dict[str, BalanceItem]:
        """获取账户各币种余额（free / used / total / equity）。"""

    async def fetch_all_wallet_balances(self) -> list[WalletBalanceItem]:
        """扫描全钱包余额（交易/资金/合约/现货/理财等），解决资金账户充提盲区。"""
        balances = await self.fetch_balance()
        return [
            WalletBalanceItem(
                wallet_type="trading",
                currency=ccy,
                free=item.free,
                used=item.used,
                total=item.total,
                usd_value=item.equity,
            )
            for ccy, item in balances.items()
        ]

    async def fetch_all_open_orders(self, symbol: str | None = None) -> list[OrderInfo]:
        """拉取全部活跃挂单（含限价单与止盈止损/策略条件单）。"""
        return await self.fetch_open_orders(symbol)

    async def fetch_account_bills(
        self,
        *,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[AccountLedgerItem]:
        """拉取交易所账户流水（资金费/清算/ADL/交割/返佣/充提划转）。"""
        _ = (since, limit)
        return []

    @abstractmethod
    async def fetch_positions(self, symbols: list[str] | None = None) -> list[PositionItem]:
        """获取合约/期权当前持仓列表。"""

    @abstractmethod
    async def set_leverage(
        self,
        symbol: str,
        leverage: int,
        *,
        margin_mode: MarginMode | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """设置指定交易对杠杆倍数。"""

    @abstractmethod
    async def set_margin_mode(
        self,
        symbol: str,
        margin_mode: MarginMode,
        *,
        leverage: int | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """设置保证金模式（逐仓 isolated / 全仓 cross）。"""

    @abstractmethod
    async def set_position_mode(
        self,
        mode: PositionMode,
        *,
        market_type: MarketType | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """设置持仓模式（单向持仓 one_way / 双向持仓 hedge）。"""

    @abstractmethod
    async def fetch_account_config(self) -> AccountConfigInfo:
        """获取账户模式、持仓模式、保证金模式等配置。"""

    # ------------------------------------------------------------------
    # 交易执行
    # ------------------------------------------------------------------
    @abstractmethod
    async def create_order(self, request: OrderRequest) -> OrderInfo:
        """创建订单（限价/市价/止损/止盈/条件单，支持 post_only/reduce_only/client_order_id）。"""

    @abstractmethod
    async def cancel_order(
        self,
        order_id: str,
        symbol: str,
        *,
        client_order_id: str | None = None,
    ) -> OrderInfo:
        """撤销单个未成交订单。"""

    @abstractmethod
    async def cancel_all(self, symbol: str | None = None) -> list[OrderInfo]:
        """撤销指定交易对（或全部交易对）下的挂单。"""

    @abstractmethod
    async def amend_order(
        self,
        order_id: str,
        symbol: str,
        *,
        amount: Decimal | None = None,
        price: Decimal | None = None,
        stop_price: Decimal | None = None,
        client_order_id: str | None = None,
    ) -> OrderInfo:
        """修改现有挂单的数量或价格。"""

    @abstractmethod
    async def fetch_order(
        self,
        order_id: str,
        symbol: str,
        *,
        client_order_id: str | None = None,
    ) -> OrderInfo:
        """查询单个订单最新状态。"""

    @abstractmethod
    async def fetch_open_orders(self, symbol: str | None = None) -> list[OrderInfo]:
        """查询当前活跃挂单列表。"""

    @abstractmethod
    async def fetch_my_trades(
        self,
        symbol: str | None = None,
        *,
        since: datetime | None = None,
        limit: int = 50,
    ) -> list[TradeFill]:
        """查询个人历史成交记录。"""

    # ------------------------------------------------------------------
    # 行情数据
    # ------------------------------------------------------------------
    @abstractmethod
    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "1m",
        *,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[OhlcvCandle]:
        """获取历史 K 线 OHLCV。"""

    @abstractmethod
    async def fetch_order_book(self, symbol: str, *, limit: int = 20) -> OrderBookSnapshot:
        """获取买卖盘口深度快照。"""

    @abstractmethod
    async def fetch_ticker(self, symbol: str) -> TickerInfo:
        """获取最新 24h Ticker 行情。"""

    @abstractmethod
    async def fetch_funding_rate(self, symbol: str) -> FundingRateInfo:
        """获取永续合约当前资金费率。"""

    @abstractmethod
    async def fetch_funding_history(
        self,
        symbol: str,
        *,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[FundingHistoryItem]:
        """获取历史资金费率序列。"""

    @abstractmethod
    async def fetch_mark_price(self, symbol: str) -> MarkPriceInfo:
        """获取标记价格与指数价格。"""

    @abstractmethod
    async def fetch_option_chain(
        self,
        underlying: str,
        *,
        expiry: str | None = None,
    ) -> list[OptionContractInfo]:
        """获取期权链合约列表及 Greeks（Delta/Gamma/Theta/Vega/IV）。"""

    # ------------------------------------------------------------------
    # 元数据与权限校验
    # ------------------------------------------------------------------
    @abstractmethod
    async def load_markets(self, *, reload: bool = False) -> dict[str, MarketInfo]:
        """加载并标准化全部交易对精度与最小下单限制。"""

    @abstractmethod
    async def check_api_permissions(self) -> ApiPermissionsResult:
        """检测 API Key 的读 / 交易 / 提现权限：{read, trade, withdraw}。"""

    @abstractmethod
    async def close(self) -> None:
        """释放底层连接池与资源。"""
