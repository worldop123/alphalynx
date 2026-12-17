"""策略基类 BaseStrategy、策略上下文 CoreStrategyContext 与参数/元数据声明。

严格遵循安全架构约束：
- 策略仅通过 self.ctx 访问行情、指标、持仓、余额及下单接口；
- 所有下单请求自动生成 OrderIntent 进入 Lynx Shield 风控引擎审核，策略无法绕过风控直连交易所。
"""

import uuid
from abc import ABC
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, ClassVar

from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    TradingMode,
)
from alphalynx_shared.types import ONE, ZERO, from_utc_ms
from pydantic import BaseModel

from alphalynx_engine.core.events import (
    AISignalEvent,
    BarEvent,
    FillEvent,
    FundingEvent,
    OrderBookEvent,
    OrderUpdateEvent,
    TickEvent,
    TimerEvent,
)
from alphalynx_engine.exchanges.types import OhlcvCandle
from alphalynx_engine.market_data.indicators import IncrementalIndicatorEngine
from alphalynx_engine.risk.models import OrderIntent


@dataclass(frozen=True, slots=True)
class StrategyMetadata:
    """策略元数据（用于策略注册中心、交易模式联动与前端 Lynx Hub 展示）。"""

    key: str
    name: str
    category: str  # trend | mean_reversion | grid | arbitrage | options | market_making | ai
    supported_markets: tuple[MarketType, ...]
    risk_level: str  # low | medium | high
    min_capital_usdt: Decimal
    suitable_regimes: tuple[str, ...]  # trending | ranging | high_volatility | low_volatility | all
    description: str = ""
    version: str = "1.0.0"
    allowed_trading_modes: tuple[TradingMode, ...] = (
        TradingMode.STEADY,
        TradingMode.BALANCED,
        TradingMode.AGGRESSIVE,
        TradingMode.CUSTOM,
    )
    allowed_earn_tiers: tuple[str, ...] = ()
    is_pro: bool = False
    principle_zh: str = ""
    applicable_market_zh: str = ""
    risk_warning_zh: str = ""
    capital_advice_zh: str = ""
    default_backtest_config: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """转为 JSON 安全的元数据字典（含中文四维说明、允许模式及 BTC/ETH 2年默认回测配置）。"""
        return {
            "key": self.key,
            "name": self.name,
            "category": self.category,
            "supported_markets": [m.value for m in self.supported_markets],
            "risk_level": self.risk_level,
            "min_capital_usdt": format(self.min_capital_usdt, "f"),
            "suitable_regimes": list(self.suitable_regimes),
            "description": self.description,
            "version": self.version,
            "allowed_trading_modes": [m.value for m in self.allowed_trading_modes],
            "allowed_earn_tiers": list(self.allowed_earn_tiers),
            "is_pro": self.is_pro,
            "guide_zh": {
                "principle": self.principle_zh or self.description,
                "applicable_market": self.applicable_market_zh,
                "risk": self.risk_warning_zh,
                "capital_advice": self.capital_advice_zh or f"建议资金 ≥ {self.min_capital_usdt}U",
            },
            "default_backtest_config": dict(self.default_backtest_config),
        }


OrderSubmitFn = Callable[[OrderIntent], Awaitable[Any]]
CancelAllFn = Callable[[str | None], Awaitable[Any]]


class CoreStrategyContext:
    """策略运行时只读账本/行情与风控受控下单上下文。"""

    def __init__(
        self,
        *,
        tenant_id: str,
        user_id: str,
        bot_id: str,
        credential_id: str,
        exchange: ExchangeId,
        environment: AccountEnvironment,
        market_type: MarketType,
        symbols: list[str],
        strategy_key: str,
        allocated_capital: Decimal,
        leverage: Decimal = ONE,
        submit_order_fn: OrderSubmitFn | None = None,
        cancel_all_fn: CancelAllFn | None = None,
    ) -> None:
        self.tenant_id = tenant_id
        self.user_id = user_id
        self.bot_id = bot_id
        self.credential_id = credential_id
        self.exchange = exchange
        self.environment = environment
        self.market_type = market_type
        self.symbols = list(symbols)
        self.strategy_key = strategy_key
        self.leverage = leverage

        self._submit_order_fn = submit_order_fn
        self._cancel_all_fn = cancel_all_fn

        self._equity_usdt: Decimal = allocated_capital
        self._balances: dict[str, Decimal] = {"USDT": allocated_capital}
        self._positions: dict[str, Decimal] = {}  # symbol -> signed qty (>0 long, <0 short)
        self._avg_entry_prices: dict[str, Decimal] = {}
        self._ticks: dict[str, TickEvent] = {}
        self._orderbooks: dict[str, OrderBookEvent] = {}
        self._funding: dict[str, FundingEvent] = {}
        self._klines: dict[str, list[BarEvent]] = {}
        self._klines_by_tf: dict[tuple[str, str], list[BarEvent]] = {}
        self._active_tf_by_symbol: dict[str, str] = {}
        self._last_ind_bar_ms: dict[str, int] = {}
        self._last_ind_bar_ms_by_tf: dict[tuple[str, str], int] = {}
        self._indicator_engines: dict[str, IncrementalIndicatorEngine] = {}
        self._indicator_engines_by_tf: dict[tuple[str, str], IncrementalIndicatorEngine] = {}
        self._latest_indicators: dict[str, dict[str, Any]] = {}
        self._latest_indicators_by_tf: dict[tuple[str, str], dict[str, Any]] = {}
        self._submitted_intents: list[OrderIntent] = []
        self._open_orders_by_symbol: dict[str, list[dict[str, Any]]] = {}
        self._aux_state: dict[str, Any] = {}

    # ------------------------------------------------------------------
    # 运行时内部喂数接口（由 BotRunner / 回测引擎驱动）
    # ------------------------------------------------------------------
    def ingest_bar(self, bar: BarEvent) -> dict[str, Any]:
        """更新 K 线缓存并 O(1) 增量刷新对应交易对+周期全套技术指标（按 timeframe 严格隔离不混线）。"""
        tf_key = (bar.symbol, str(bar.timeframe or "1h").strip().lower())
        self._active_tf_by_symbol[bar.symbol] = tf_key[1]
        history = self._klines_by_tf.setdefault(tf_key, [])
        self._klines[bar.symbol] = history
        last_ind_ts = self._last_ind_bar_ms_by_tf.get(tf_key, -1)
        if history and history[-1].open_time_ms == bar.open_time_ms:
            history[-1] = bar
            if not bar.is_closed or bar.open_time_ms <= last_ind_ts:
                self._ticks[bar.symbol] = TickEvent(
                    exchange=bar.exchange,
                    symbol=bar.symbol,
                    last=bar.close,
                    ts_ms=bar.open_time_ms,
                )
                snap_cur = dict(self._latest_indicators_by_tf.get(tf_key, {}))
                self._latest_indicators[bar.symbol] = snap_cur
                return snap_cur
        elif history and bar.open_time_ms < history[-1].open_time_ms:
            snap_cur = dict(self._latest_indicators_by_tf.get(tf_key, {}))
            self._latest_indicators[bar.symbol] = snap_cur
            return snap_cur
        else:
            history.append(bar)
            if len(history) > 500:
                del history[:-500]
        engine = self._indicator_engines_by_tf.setdefault(tf_key, IncrementalIndicatorEngine())
        self._indicator_engines[bar.symbol] = engine
        candle = OhlcvCandle(
            timestamp=from_utc_ms(bar.open_time_ms),
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=bar.volume,
        )
        snap = engine.update(candle)
        new_ind_ts = max(last_ind_ts, bar.open_time_ms)
        self._last_ind_bar_ms_by_tf[tf_key] = new_ind_ts
        self._last_ind_bar_ms[bar.symbol] = new_ind_ts
        self._latest_indicators_by_tf[tf_key] = snap
        self._latest_indicators[bar.symbol] = snap
        self._ticks[bar.symbol] = TickEvent(
            exchange=bar.exchange,
            symbol=bar.symbol,
            last=bar.close,
            ts_ms=bar.open_time_ms,
        )
        return snap

    def ingest_tick(self, tick: TickEvent) -> None:
        self._ticks[tick.symbol] = tick

    def ingest_orderbook(self, book: OrderBookEvent) -> None:
        self._orderbooks[book.symbol] = book

    def ingest_funding(self, funding: FundingEvent) -> None:
        self._funding[funding.symbol] = funding

    def sync_account_state(
        self,
        *,
        equity_usdt: Decimal | None = None,
        balances: dict[str, Decimal] | None = None,
        positions: dict[str, Decimal] | None = None,
        avg_entry_prices: dict[str, Decimal] | None = None,
    ) -> None:
        """同步最新账户余额与持仓快照到策略只读视图。"""
        if equity_usdt is not None:
            self._equity_usdt = equity_usdt
        if balances is not None:
            self._balances = dict(balances)
        if positions is not None:
            self._positions = dict(positions)
        if avg_entry_prices is not None:
            self._avg_entry_prices = dict(avg_entry_prices)

    # ------------------------------------------------------------------
    # 供策略读取的行情 / 指标 / 持仓 / 余额接口
    # ------------------------------------------------------------------
    @property
    def equity_usdt(self) -> Decimal:
        return self._equity_usdt

    def get_tick(self, symbol: str) -> TickEvent | None:
        return self._ticks.get(symbol)

    def get_orderbook(self, symbol: str) -> OrderBookEvent | None:
        return self._orderbooks.get(symbol)

    def get_funding(self, symbol: str) -> FundingEvent | None:
        return self._funding.get(symbol)

    def get_klines(self, symbol: str, limit: int = 100, *, timeframe: str | None = None) -> list[BarEvent]:
        tf = (timeframe or self._active_tf_by_symbol.get(symbol) or "").strip().lower()
        if tf and (symbol, tf) in self._klines_by_tf:
            return list(self._klines_by_tf[(symbol, tf)][-limit:])
        return list(self._klines.get(symbol, [])[-limit:])

    def get_active_timeframe(self, symbol: str) -> str | None:
        return self._active_tf_by_symbol.get(symbol)

    def get_indicators(self, symbol: str) -> dict[str, Any]:
        return dict(self._latest_indicators.get(symbol, {}))

    def get_position(self, symbol: str) -> Decimal:
        """返回指定标的净持仓数量（正数为多，负数为空，0 为空仓）。"""
        return self._positions.get(symbol, ZERO)

    def get_avg_entry_price(self, symbol: str) -> Decimal:
        return self._avg_entry_prices.get(symbol, ZERO)

    def get_all_positions(self) -> dict[str, Decimal]:
        return {k: v for k, v in self._positions.items() if v != ZERO}

    def get_balance(self, currency: str = "USDT") -> Decimal:
        return self._balances.get(currency.upper(), ZERO)

    def set_open_orders_snapshot(self, orders: list[Any]) -> None:
        """同步交易所当前真实未成交挂单快照，供策略防止重复挂单。"""
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in orders:
            sym = getattr(item, "symbol", None) or (
                item.get("symbol") if isinstance(item, dict) else None
            )
            if not sym:
                continue
            side_val = getattr(item, "side", None)
            if hasattr(side_val, "value"):
                side_val = side_val.value
            grouped.setdefault(str(sym), []).append(
                {
                    "order_id": getattr(item, "order_id", None)
                    or (item.get("order_id") if isinstance(item, dict) else None),
                    "symbol": str(sym),
                    "side": str(side_val or ""),
                    "reduce_only": bool(
                        getattr(item, "reduce_only", False)
                        if not isinstance(item, dict)
                        else item.get("reduce_only", False)
                    ),
                }
            )
        self._open_orders_by_symbol = grouped

    def has_open_order(self, symbol: str | None = None) -> bool:
        """返回指定标的（或任意标的）当前是否存在未成交挂单。"""
        if symbol is None:
            return any(bool(v) for v in self._open_orders_by_symbol.values())
        return bool(self._open_orders_by_symbol.get(symbol))

    def get_open_order_symbols(self) -> set[str]:
        """返回当前存在未成交挂单的标的集合。"""
        return {k for k, v in self._open_orders_by_symbol.items() if v}

    def set_auxiliary_data(self, key: str, value: Any) -> None:
        """由运行时或回测注入跨交易所报价、期权链 Greeks、绑定交易所列表等只读视图。"""
        self._aux_state[key] = value

    def get_auxiliary_data(self, key: str, default: Any = None) -> Any:
        return self._aux_state.get(key, default)

    def drain_submitted_intents(self) -> list[OrderIntent]:
        """提取并清空本步中未通过异步路由提交的待审下单意图（供回测与同步测试使用）。"""
        items = list(self._submitted_intents)
        self._submitted_intents.clear()
        return items

    # ------------------------------------------------------------------
    # 受风控网关控制的下单接口（绝不直连交易所）
    # ------------------------------------------------------------------
    async def submit_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        order_type: OrderType,
        quantity: Decimal,
        price: Decimal | None = None,
        reference_price: Decimal | None = None,
        stop_loss_price: Decimal | None = None,
        reduce_only: bool = False,
        position_side: str | None = None,
        ai_assisted: bool = False,
        leverage: Decimal | None = None,
        exchange_override: ExchangeId | None = None,
        market_type_override: MarketType | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        """生成标准化 OrderIntent 并提交给风控 + 执行网关。"""
        ref = reference_price
        if ref is None:
            if price is not None:
                ref = price
            elif symbol in self._ticks:
                ref = self._ticks[symbol].last
            else:
                ref = ZERO

        eff_lev = leverage if (leverage is not None and leverage >= ONE) else self.leverage
        intent = OrderIntent(
            intent_id=uuid.uuid4().hex,
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            bot_id=self.bot_id,
            credential_id=self.credential_id,
            exchange=exchange_override or self.exchange,
            environment=self.environment,
            market_type=market_type_override or self.market_type,
            symbol=symbol,
            side=side,
            order_type=order_type,
            quantity=quantity,
            price=price,
            reference_price=ref,
            leverage=eff_lev,
            stop_loss_price=stop_loss_price,
            reduce_only=reduce_only,
            position_side=position_side,
            strategy_code=self.strategy_key,
            ai_assisted=ai_assisted,
            metadata=dict(metadata or {}),
        )
        if self._submit_order_fn is not None:
            return await self._submit_order_fn(intent)
        self._submitted_intents.append(intent)
        return intent

    async def close_position(
        self,
        symbol: str,
        *,
        urgent: bool = False,
        reason: str | None = None,
    ) -> Any:
        """市价全平指定交易对当前持仓（强制 reduce_only=True 并走风控网关）。"""
        qty = self.get_position(symbol)
        if qty == ZERO:
            return None
        close_side = OrderSide.SELL if qty > ZERO else OrderSide.BUY
        meta: dict[str, Any] = {}
        if urgent:
            meta["urgent"] = True
        if reason:
            meta["reason"] = reason
        return await self.submit_order(
            symbol=symbol,
            side=close_side,
            order_type=OrderType.MARKET,
            quantity=abs(qty),
            reduce_only=True,
            metadata=meta or None,
        )

    async def cancel_all(self, symbol: str | None = None) -> Any:
        """撤销指定交易对（或全部）挂单。"""
        if self._cancel_all_fn is not None:
            return await self._cancel_all_fn(symbol)
        return []


class DefaultStrategyParams(BaseModel):
    """默认空策略参数模型。"""


class BaseStrategy[TParams: BaseModel](ABC):
    """事件驱动量化策略统一抽象基类（回测/模拟盘/影子盘/实盘通用）。"""

    params_model: ClassVar[type[BaseModel]] = DefaultStrategyParams
    metadata: ClassVar[StrategyMetadata]

    def __init__(self, params: dict[str, Any] | TParams | None = None) -> None:
        if isinstance(params, BaseModel):
            validated = self.params_model.model_validate(params.model_dump())
        else:
            validated = self.params_model.model_validate(params or {})
        self.params: TParams = validated  # type: ignore[assignment]
        self._ctx: CoreStrategyContext | None = None

    @property
    def ctx(self) -> CoreStrategyContext:
        """获取策略运行上下文（未挂载时抛出明确错误）。"""
        if self._ctx is None:
            raise RuntimeError("策略尚未绑定 CoreStrategyContext")
        return self._ctx

    def bind_context(self, ctx: CoreStrategyContext) -> None:
        """由 BotRunner 或回测引擎在启动前注入上下文。"""
        self._ctx = ctx

    def update_params(self, new_params: dict[str, Any]) -> None:
        """运行时热更新并校验策略参数。"""
        merged = self.params.model_dump()
        merged.update(new_params)
        self.params = self.params_model.model_validate(merged)  # type: ignore[assignment]

    # ------------------------------------------------------------------
    # 策略生命周期钩子
    # ------------------------------------------------------------------
    async def on_init(self) -> None:  # noqa: B027
        """初始化生命周期（上下文绑定完成后调用）。"""

    async def on_start(self) -> None:  # noqa: B027
        """策略启动进入运行态时调用。"""

    async def on_bar(self, event: BarEvent) -> None:
        """K 线到达事件处理。"""
        _ = event

    async def on_tick(self, event: TickEvent) -> None:
        """实时 Tick 行情事件处理。"""
        _ = event

    async def on_orderbook(self, event: OrderBookEvent) -> None:
        """盘口深度快照/更新处理。"""
        _ = event

    async def on_funding(self, event: FundingEvent) -> None:
        """资金费率事件处理。"""
        _ = event

    async def on_order_update(self, event: OrderUpdateEvent) -> None:
        """订单状态变化回调。"""
        _ = event

    async def on_fill(self, event: FillEvent) -> None:
        """成交回报回调。"""
        _ = event

    async def on_timer(self, event: TimerEvent) -> None:
        """定时器回调。"""
        _ = event

    async def on_ai_signal(self, event: AISignalEvent) -> None:
        """AI 委员会信号辅助回调。"""
        _ = event

    async def on_stop(self) -> None:  # noqa: B027
        """策略停止或暂停前清理回调。"""

    # ------------------------------------------------------------------
    # 策略状态持久化与恢复
    # ------------------------------------------------------------------
    def save_state(self) -> dict[str, Any]:
        """导出需持久化至数据库的可序列化内部状态。"""
        return {}

    def load_state(self, state: dict[str, Any]) -> None:
        """从数据库恢复策略内部状态。"""
        _ = state
