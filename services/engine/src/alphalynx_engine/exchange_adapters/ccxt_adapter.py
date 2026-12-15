"""基于 CCXT / CCXT Pro 的多交易所统一适配实现。"""

import importlib
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

from alphalynx_shared.crypto.envelope import ExchangeSecretPayload
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderStatus,
    OrderType,
)
from alphalynx_shared.exceptions import ExternalServiceError
from alphalynx_shared.logging import get_logger
from alphalynx_shared.resilience import (
    AsyncCircuitBreaker,
    RetryPolicy,
    execute_with_resilience,
)
from alphalynx_shared.types import ONE, ZERO, to_utc_ms, utc_now

from alphalynx_engine.exchange_adapters.base import ExchangeAdapter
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
    OrderbookLevel,
    parse_exchange_decimal,
)
from alphalynx_engine.exchange_adapters.registry import get_exchange_capability

logger = get_logger(__name__)

_ORDER_STATUS_MAP: dict[str, OrderStatus] = {
    "open": OrderStatus.OPEN,
    "closed": OrderStatus.FILLED,
    "filled": OrderStatus.FILLED,
    "canceled": OrderStatus.CANCELED,
    "cancelled": OrderStatus.CANCELED,
    "rejected": OrderStatus.REJECTED_BY_EXCHANGE,
    "partially_filled": OrderStatus.PARTIALLY_FILLED,
}

_ORDER_TYPE_MAP: dict[str, OrderType] = {
    "market": OrderType.MARKET,
    "limit": OrderType.LIMIT,
    "post_only": OrderType.POST_ONLY,
    "stop_market": OrderType.STOP_MARKET,
    "take_profit_market": OrderType.TAKE_PROFIT_MARKET,
    "conditional": OrderType.CONDITIONAL,
}


def _classify_market_type(market: dict[str, Any]) -> MarketType:
    """将 CCXT market 字典映射为平台 5 类标准化 MarketType。"""
    mtype = str(market.get("type", "")).lower()
    if mtype == "spot" or market.get("spot") is True:
        return MarketType.SPOT
    if mtype == "option" or market.get("option") is True:
        return MarketType.OPTION
    if mtype == "future" or market.get("future") is True:
        return MarketType.DELIVERY
    if market.get("inverse") is True:
        return MarketType.INVERSE_PERP
    return MarketType.LINEAR_PERP


def _extract_step_from_precision(precision_val: object, default: Decimal) -> Decimal:
    """兼容 CCXT tickSize（小数步长）与整数小数位（如 2 -> 0.01）。"""
    if precision_val is None:
        return default
    if isinstance(precision_val, int):
        if precision_val < 0:
            return default
        return Decimal(10) ** (-precision_val)
    parsed = parse_exchange_decimal(precision_val, default=default)
    if parsed >= ONE and parsed == parsed.to_integral_value():
        return Decimal(10) ** (-int(parsed))
    return parsed if parsed > ZERO else default


class CCXTExchangeAdapter(ExchangeAdapter):
    """CCXT Pro 异步交易所适配器（内置超时、重试、熔断与防提现权限探测）。"""

    def __init__(
        self,
        exchange_id: ExchangeId,
        *,
        environment: AccountEnvironment = AccountEnvironment.DEMO,
        credentials: ExchangeSecretPayload | None = None,
        timeout_seconds: float = 10.0,
        max_retries: int = 2,
        ccxt_client: Any = None,
    ) -> None:
        self.exchange_id = exchange_id
        self.environment = environment
        self.capability = get_exchange_capability(exchange_id)
        if environment not in self.capability.supported_environments:
            raise ValueError(f"交易所 {exchange_id.value} 暂不支持环境 {environment.value}")

        self._credentials = credentials
        self._timeout_seconds = timeout_seconds
        self._retry_policy = RetryPolicy(max_retries=max_retries, base_delay_seconds=0.25)
        self._breaker = AsyncCircuitBreaker(
            f"ccxt-{exchange_id.value}-{environment.value}",
            failure_threshold=5,
            recovery_timeout_seconds=30.0,
        )
        self._client: Any = ccxt_client

    def _get_client(self) -> Any:
        """延迟构造 CCXT Pro 异步客户端（绝不在日志中输出凭证明文）。"""
        if self._client is not None:
            return self._client

        ccxt_pro = importlib.import_module("ccxt.pro")
        exchange_cls = getattr(ccxt_pro, self.capability.ccxt_id, None)
        if exchange_cls is None:
            raise ExternalServiceError(f"CCXT Pro 不支持交易所: {self.capability.ccxt_id}")

        config: dict[str, Any] = {
            "enableRateLimit": True,
            "timeout": int(self._timeout_seconds * 1000),
            "options": {"defaultType": "swap"},
        }
        if self._credentials is not None:
            config["apiKey"] = self._credentials.api_key
            config["secret"] = self._credentials.api_secret
            if self._credentials.passphrase and self.capability.supports_passphrase:
                config["password"] = self._credentials.passphrase

        client = exchange_cls(config)
        # shadow 模式公共行情走实盘；demo / testnet 切换官方模拟/测试网
        if self.environment in (AccountEnvironment.DEMO, AccountEnvironment.TESTNET):
            if hasattr(client, "set_sandbox_mode"):
                client.set_sandbox_mode(True)
            if self.exchange_id == ExchangeId.OKX:
                headers = dict(getattr(client, "headers", {}) or {})
                headers["x-simulated-trading"] = "1"
                client.headers = headers

        self._client = client
        return client

    async def _call_exchange[T](self, op_name: str, coro_factory: Callable[[], Awaitable[T]]) -> T:
        """使用超时、指数退避与熔断器包装单次交易所 REST 调用。"""
        try:
            result: T = await execute_with_resilience(
                coro_factory,
                timeout_seconds=self._timeout_seconds,
                retry_policy=self._retry_policy,
                circuit_breaker=self._breaker,
                retry_exceptions=(
                    TimeoutError,
                    OSError,
                    ConnectionError,
                    RuntimeError,
                ),
            )
            return result
        except ExternalServiceError:
            raise
        except Exception as exc:
            logger.warning(
                "exchange_call_failed",
                exchange=self.exchange_id.value,
                environment=self.environment.value,
                operation=op_name,
                error_type=type(exc).__name__,
            )
            raise ExternalServiceError(
                f"交易所 {self.exchange_id.value} 调用 {op_name} 失败 ({type(exc).__name__})"
            ) from exc

    async def close(self) -> None:
        if self._client is not None and hasattr(self._client, "close"):
            await self._client.close()

    async def inspect_api_permissions(self) -> ApiPermissionReport:
        """探测交易所 API Key 权限，确保无提现权限（Fail-Closed）。"""
        if self._credentials is None:
            raise PermissionError("未提供交易所 API 凭证，无法执行权限探测")

        client = self._get_client()

        if self.exchange_id == ExchangeId.OKX:
            raw: Any = await self._call_exchange(
                "okx_account_config",
                lambda: client.privateGetAccountConfig(),
            )
            rows = raw.get("data", []) if isinstance(raw, dict) else []
            first = rows[0] if rows else {}
            perm_str = str(first.get("perm", "")).lower()
            tokens = {p.strip() for p in perm_str.split(",") if p.strip()}
            can_read = "read_only" in tokens or "trade" in tokens or bool(tokens)
            can_trade = "trade" in tokens
            can_withdraw = "withdraw" in tokens
            report = ApiPermissionReport(
                exchange=self.exchange_id,
                environment=self.environment,
                can_read=can_read,
                can_trade=can_trade,
                can_withdraw=can_withdraw,
                raw_flags={t: True for t in tokens},
            )
            report.ensure_safe_to_bind()
            return report

        if self.exchange_id == ExchangeId.BINANCE:
            if self.environment == AccountEnvironment.TESTNET:
                # Binance Testnet 不开放 /sapi 权限查询接口，校验账户连通性与只读/交易能力即可
                await self._call_exchange("binance_testnet_balance", lambda: client.fetch_balance())
                return ApiPermissionReport(
                    exchange=self.exchange_id,
                    environment=self.environment,
                    can_read=True,
                    can_trade=True,
                    can_withdraw=False,
                    raw_flags={"testnet_virtual": True},
                )

            raw_bn: Any = await self._call_exchange(
                "binance_api_restrictions",
                lambda: client.sapiGetAccountApiRestrictions(),
            )
            if not isinstance(raw_bn, dict):
                raise ExternalServiceError("Binance API 权限响应格式无效")
            can_read = bool(raw_bn.get("enableReading", False))
            can_trade = bool(
                raw_bn.get("enableSpotAndMarginTrading", False)
                or raw_bn.get("enableFutures", False)
            )
            # Fail-Closed：若响应缺少 enableWithdrawals 字段，保守视作不允许或显式报错
            if "enableWithdrawals" not in raw_bn:
                raise ExternalServiceError("Binance 权限响应缺少提现权限字段，已拒绝绑定")
            can_withdraw = bool(raw_bn["enableWithdrawals"])
            report = ApiPermissionReport(
                exchange=self.exchange_id,
                environment=self.environment,
                can_read=can_read,
                can_trade=can_trade,
                can_withdraw=can_withdraw,
                raw_flags={
                    "enableReading": can_read,
                    "enableSpotAndMarginTrading": bool(
                        raw_bn.get("enableSpotAndMarginTrading", False)
                    ),
                    "enableFutures": bool(raw_bn.get("enableFutures", False)),
                    "enableWithdrawals": can_withdraw,
                },
            )
            report.ensure_safe_to_bind()
            return report

        # 其余通过 CCXT 扩展的交易所：优先尝试 fetch_permissions，缺失时安全探测
        if hasattr(client, "fetch_permissions"):
            perms: Any = await self._call_exchange(
                "fetch_permissions", lambda: client.fetch_permissions()
            )
            can_withdraw = bool(
                isinstance(perms, dict)
                and (perms.get("withdraw") or perms.get("enableWithdrawals"))
            )
            can_read = bool(isinstance(perms, dict) and perms.get("read", True))
            can_trade = bool(isinstance(perms, dict) and perms.get("trade", True))
            report = ApiPermissionReport(
                exchange=self.exchange_id,
                environment=self.environment,
                can_read=can_read,
                can_trade=can_trade,
                can_withdraw=can_withdraw,
            )
            report.ensure_safe_to_bind()
            return report

        raise ExternalServiceError(
            f"交易所 {self.exchange_id.value} 尚未实现权限自检接口，安全策略禁止自动放行"
        )

    async def load_instruments(
        self, *, market_type: MarketType | None = None
    ) -> list[InstrumentInfo]:
        client = self._get_client()
        markets: Any = await self._call_exchange(
            "load_markets",
            lambda: client.load_markets(True),
        )
        items: list[InstrumentInfo] = []
        for symbol, raw in (markets or {}).items():
            if not isinstance(raw, dict):
                continue
            classified = _classify_market_type(raw)
            if market_type is not None and classified != market_type:
                continue
            precision = raw.get("precision") or {}
            limits = raw.get("limits") or {}
            cost_limits = limits.get("cost") or {}
            amount_limits = limits.get("amount") or {}
            leverage_limits = limits.get("leverage") or {}

            tick_size = _extract_step_from_precision(precision.get("price"), Decimal("0.0001"))
            lot_size = _extract_step_from_precision(
                precision.get("amount") or amount_limits.get("min"),
                Decimal("0.001"),
            )
            min_notional = parse_exchange_decimal(cost_limits.get("min"), default=Decimal("5"))
            contract_size = parse_exchange_decimal(raw.get("contractSize"), default=ONE)
            max_lev = parse_exchange_decimal(leverage_limits.get("max"), default=Decimal("20"))

            items.append(
                InstrumentInfo(
                    exchange=self.exchange_id,
                    symbol=str(symbol),
                    raw_symbol=str(raw.get("id", symbol)),
                    market_type=classified,
                    base=str(raw.get("base", "")),
                    quote=str(raw.get("quote", "")),
                    settle=str(raw["settle"]) if raw.get("settle") else None,
                    tick_size=tick_size,
                    lot_size=lot_size,
                    min_notional=min_notional,
                    contract_size=contract_size,
                    max_leverage=max_lev,
                    is_active=bool(raw.get("active", True)),
                )
            )
        return items

    def _normalize_ticker(self, symbol: str, raw: dict[str, Any]) -> NormalizedTicker:
        raw_info = raw.get("info")
        info: dict[str, Any] = raw_info if isinstance(raw_info, dict) else {}
        ts_ms = int(raw.get("timestamp") or to_utc_ms(utc_now()))
        market_type = MarketType.LINEAR_PERP if ":" in symbol else MarketType.SPOT
        return NormalizedTicker(
            exchange=self.exchange_id,
            environment=self.environment,
            market_type=market_type,
            symbol=symbol,
            last_price=parse_exchange_decimal(raw.get("last") or raw.get("close"), default=ZERO),
            bid_price=(parse_exchange_decimal(raw["bid"]) if raw.get("bid") is not None else None),
            ask_price=(parse_exchange_decimal(raw["ask"]) if raw.get("ask") is not None else None),
            volume_24h=parse_exchange_decimal(
                raw.get("quoteVolume") or raw.get("baseVolume"), default=ZERO
            ),
            funding_rate=(
                parse_exchange_decimal(info["fundingRate"])
                if info and info.get("fundingRate") is not None
                else None
            ),
            mark_price=(
                parse_exchange_decimal(raw.get("markPrice") or info.get("markPx"))
                if (raw.get("markPrice") is not None or (info and info.get("markPx") is not None))
                else None
            ),
            index_price=(
                parse_exchange_decimal(raw.get("indexPrice") or info.get("idxPx"))
                if (raw.get("indexPrice") is not None or (info and info.get("idxPx") is not None))
                else None
            ),
            event_ts_ms=ts_ms,
        )

    def _normalize_klines(
        self, symbol: str, timeframe: str, rows: list[list[Any]]
    ) -> list[NormalizedKline]:
        market_type = MarketType.LINEAR_PERP if ":" in symbol else MarketType.SPOT
        klines: list[NormalizedKline] = []
        for row in rows:
            if len(row) < 6:
                continue
            klines.append(
                NormalizedKline(
                    exchange=self.exchange_id,
                    environment=self.environment,
                    market_type=market_type,
                    symbol=symbol,
                    timeframe=timeframe,
                    open_time_ms=int(row[0]),
                    open=parse_exchange_decimal(row[1]),
                    high=parse_exchange_decimal(row[2]),
                    low=parse_exchange_decimal(row[3]),
                    close=parse_exchange_decimal(row[4]),
                    volume=parse_exchange_decimal(row[5], default=ZERO),
                    is_closed=False,
                )
            )
        return klines

    def _normalize_orderbook(self, symbol: str, raw: dict[str, Any]) -> NormalizedOrderbook:
        market_type = MarketType.LINEAR_PERP if ":" in symbol else MarketType.SPOT
        bids = tuple(
            OrderbookLevel(
                price=parse_exchange_decimal(lvl[0]),
                quantity=parse_exchange_decimal(lvl[1]),
            )
            for lvl in (raw.get("bids") or [])
            if len(lvl) >= 2
        )
        asks = tuple(
            OrderbookLevel(
                price=parse_exchange_decimal(lvl[0]),
                quantity=parse_exchange_decimal(lvl[1]),
            )
            for lvl in (raw.get("asks") or [])
            if len(lvl) >= 2
        )
        ts_ms = int(raw.get("timestamp") or to_utc_ms(utc_now()))
        nonce = raw.get("nonce")
        return NormalizedOrderbook(
            exchange=self.exchange_id,
            environment=self.environment,
            market_type=market_type,
            symbol=symbol,
            bids=bids,
            asks=asks,
            event_ts_ms=ts_ms,
            checksum=int(nonce) if isinstance(nonce, int) else None,
        )

    def _normalize_balances(self, raw: dict[str, Any]) -> list[NormalizedBalance]:
        ts_ms = int(raw.get("timestamp") or to_utc_ms(utc_now()))
        free_map = raw.get("free") or {}
        used_map = raw.get("used") or {}
        total_map = raw.get("total") or {}
        assets = set(total_map.keys()) | set(free_map.keys()) | set(used_map.keys())
        balances: list[NormalizedBalance] = []
        for asset in sorted(assets):
            free_v = parse_exchange_decimal(free_map.get(asset), default=ZERO)
            used_v = parse_exchange_decimal(used_map.get(asset), default=ZERO)
            total_v = parse_exchange_decimal(total_map.get(asset), default=free_v + used_v)
            if total_v == ZERO and free_v == ZERO and used_v == ZERO:
                continue
            balances.append(
                NormalizedBalance(
                    exchange=self.exchange_id,
                    environment=self.environment,
                    asset=str(asset),
                    free=free_v,
                    used=used_v,
                    total=total_v,
                    event_ts_ms=ts_ms,
                )
            )
        return balances

    def _normalize_positions(self, rows: list[dict[str, Any]]) -> list[NormalizedPosition]:
        now_ms = to_utc_ms(utc_now())
        positions: list[NormalizedPosition] = []
        for row in rows:
            qty = parse_exchange_decimal(row.get("contracts") or row.get("size"), default=ZERO)
            if qty == ZERO:
                continue
            side_raw = str(row.get("side", "long")).lower()
            side = OrderSide.BUY if side_raw in ("long", "buy") else OrderSide.SELL
            liq = row.get("liquidationPrice")
            positions.append(
                NormalizedPosition(
                    exchange=self.exchange_id,
                    environment=self.environment,
                    market_type=MarketType.LINEAR_PERP,
                    symbol=str(row.get("symbol", "")),
                    side=side,
                    quantity=abs(qty),
                    entry_price=parse_exchange_decimal(row.get("entryPrice"), default=ZERO),
                    mark_price=parse_exchange_decimal(row.get("markPrice"), default=ZERO),
                    liquidation_price=(
                        parse_exchange_decimal(liq) if liq not in (None, "", 0, "0") else None
                    ),
                    leverage=parse_exchange_decimal(row.get("leverage"), default=ONE),
                    unrealized_pnl=parse_exchange_decimal(row.get("unrealizedPnl"), default=ZERO),
                    margin_used=parse_exchange_decimal(
                        row.get("initialMargin") or row.get("collateral"), default=ZERO
                    ),
                    event_ts_ms=int(row.get("timestamp") or now_ms),
                )
            )
        return positions

    def _normalize_orders(self, rows: list[dict[str, Any]]) -> list[NormalizedOrder]:
        now_ms = to_utc_ms(utc_now())
        orders: list[NormalizedOrder] = []
        for row in rows:
            symbol = str(row.get("symbol", ""))
            side_str = str(row.get("side", "buy")).lower()
            side = OrderSide.BUY if side_str == "buy" else OrderSide.SELL
            type_str = str(row.get("type", "limit")).lower()
            order_type = _ORDER_TYPE_MAP.get(type_str, OrderType.LIMIT)
            status_str = str(row.get("status", "open")).lower()
            status = _ORDER_STATUS_MAP.get(status_str, OrderStatus.OPEN)
            raw_fee = row.get("fee")
            fee_info: dict[str, Any] = raw_fee if isinstance(raw_fee, dict) else {}

            orders.append(
                NormalizedOrder(
                    exchange=self.exchange_id,
                    environment=self.environment,
                    market_type=MarketType.LINEAR_PERP if ":" in symbol else MarketType.SPOT,
                    symbol=symbol,
                    client_order_id=(
                        str(row["clientOrderId"]) if row.get("clientOrderId") else None
                    ),
                    exchange_order_id=str(row.get("id", "")),
                    side=side,
                    order_type=order_type,
                    status=status,
                    price=(
                        parse_exchange_decimal(row["price"])
                        if row.get("price") is not None
                        else None
                    ),
                    quantity=parse_exchange_decimal(row.get("amount"), default=ZERO),
                    filled_quantity=parse_exchange_decimal(row.get("filled"), default=ZERO),
                    avg_fill_price=(
                        parse_exchange_decimal(row["average"])
                        if row.get("average") is not None
                        else None
                    ),
                    fee_amount=parse_exchange_decimal(fee_info.get("cost"), default=ZERO),
                    fee_currency=(str(fee_info["currency"]) if fee_info.get("currency") else None),
                    event_ts_ms=int(row.get("timestamp") or now_ms),
                )
            )
        return orders

    async def fetch_ticker(self, symbol: str) -> NormalizedTicker:
        client = self._get_client()
        raw: Any = await self._call_exchange("fetch_ticker", lambda: client.fetch_ticker(symbol))
        return self._normalize_ticker(symbol, raw)

    async def fetch_ohlcv(
        self, symbol: str, timeframe: str, *, limit: int = 200
    ) -> list[NormalizedKline]:
        client = self._get_client()
        rows: Any = await self._call_exchange(
            "fetch_ohlcv", lambda: client.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
        )
        return self._normalize_klines(symbol, timeframe, rows)

    async def fetch_orderbook(self, symbol: str, *, limit: int = 20) -> NormalizedOrderbook:
        client = self._get_client()
        raw: Any = await self._call_exchange(
            "fetch_order_book", lambda: client.fetch_order_book(symbol, limit=limit)
        )
        return self._normalize_orderbook(symbol, raw)

    async def fetch_balances(self) -> list[NormalizedBalance]:
        client = self._get_client()
        raw: Any = await self._call_exchange("fetch_balance", lambda: client.fetch_balance())
        return self._normalize_balances(raw)

    async def fetch_positions(self) -> list[NormalizedPosition]:
        client = self._get_client()
        rows: Any = await self._call_exchange("fetch_positions", lambda: client.fetch_positions())
        return self._normalize_positions(rows)

    async def fetch_open_orders(self, symbol: str | None = None) -> list[NormalizedOrder]:
        client = self._get_client()
        rows: Any = await self._call_exchange(
            "fetch_open_orders", lambda: client.fetch_open_orders(symbol)
        )
        return self._normalize_orders(rows)

    async def fetch_recent_trades(
        self, symbol: str | None = None, *, since_ms: int | None = None
    ) -> list[NormalizedOrder]:
        client = self._get_client()
        rows: Any = await self._call_exchange(
            "fetch_orders", lambda: client.fetch_orders(symbol, since=since_ms)
        )
        return self._normalize_orders(rows)

    async def watch_ticker(self, symbol: str) -> NormalizedTicker:
        client = self._get_client()
        raw = await client.watch_ticker(symbol)
        return self._normalize_ticker(symbol, raw)

    async def watch_ohlcv(self, symbol: str, timeframe: str) -> list[NormalizedKline]:
        client = self._get_client()
        rows = await client.watch_ohlcv(symbol, timeframe=timeframe)
        return self._normalize_klines(symbol, timeframe, rows)

    async def watch_orderbook(self, symbol: str, *, limit: int = 20) -> NormalizedOrderbook:
        client = self._get_client()
        raw = await client.watch_order_book(symbol, limit=limit)
        return self._normalize_orderbook(symbol, raw)

    async def watch_trades(self, symbol: str) -> list[NormalizedTrade]:
        client = self._get_client()
        rows = await client.watch_trades(symbol)
        now_ms = to_utc_ms(utc_now())
        market_type = MarketType.LINEAR_PERP if ":" in symbol else MarketType.SPOT
        return [
            NormalizedTrade(
                exchange=self.exchange_id,
                environment=self.environment,
                market_type=market_type,
                symbol=symbol,
                trade_id=str(t.get("id", "")),
                side=(
                    OrderSide.BUY if str(t.get("side", "buy")).lower() == "buy" else OrderSide.SELL
                ),
                price=parse_exchange_decimal(t.get("price"), default=ZERO),
                quantity=parse_exchange_decimal(t.get("amount"), default=ZERO),
                event_ts_ms=int(t.get("timestamp") or now_ms),
            )
            for t in (rows or [])
        ]

    async def watch_balances(self) -> list[NormalizedBalance]:
        client = self._get_client()
        raw = await client.watch_balance()
        return self._normalize_balances(raw)

    async def watch_positions(self) -> list[NormalizedPosition]:
        client = self._get_client()
        rows = await client.watch_positions()
        return self._normalize_positions(rows)

    async def watch_orders(self, symbol: str | None = None) -> list[NormalizedOrder]:
        client = self._get_client()
        rows = await client.watch_orders(symbol)
        return self._normalize_orders(rows)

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
        """向交易所提交委托（开启防自成交 STP 保护，Decimal 转字符串精度传输）。"""
        client = self._get_client()
        params: dict[str, Any] = {}
        if client_order_id:
            params["clientOrderId"] = client_order_id
        if reduce_only:
            params["reduceOnly"] = True
        if self.capability.supports_stp:
            if self.exchange_id == ExchangeId.BINANCE:
                params["selfTradePreventionMode"] = "EXPIRE_TAKER"
            elif self.exchange_id == ExchangeId.OKX:
                params["stpMode"] = "cancel_taker"

        ccxt_type = "limit" if order_type == OrderType.POST_ONLY else order_type.value
        if order_type == OrderType.POST_ONLY:
            params["postOnly"] = True

        qty_val = format(quantity, "f")
        price_val = format(price, "f") if price is not None else None
        raw: Any = await self._call_exchange(
            "create_order",
            lambda: client.create_order(symbol, ccxt_type, side.value, qty_val, price_val, params),
        )
        return self._normalize_orders([raw])[0]

    async def cancel_order(self, *, symbol: str, order_id: str) -> bool:
        client = self._get_client()
        await self._call_exchange("cancel_order", lambda: client.cancel_order(order_id, symbol))
        return True
