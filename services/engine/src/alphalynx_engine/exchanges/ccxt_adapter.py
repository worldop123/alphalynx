"""基于 CCXT Async 的通用交易所适配器实现。

集成双维度令牌桶限流、超时与指数退避重试、熔断器、Decimal 自动精度取整、
最小名义价值校验以及统一异常映射。
"""

import asyncio
import functools
import hashlib
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import ccxt.async_support as ccxt_async  # type: ignore[import-untyped]
from alphalynx_shared.enums import AccountEnvironment, MarketType, OrderSide
from alphalynx_shared.logging import get_logger
from alphalynx_shared.resilience import (
    AsyncCircuitBreaker,
    RetryPolicy,
    execute_with_resilience,
)
from alphalynx_shared.types import ONE, ZERO, from_utc_ms, to_utc_ms, utc_now

from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.endpoints import ExchangeEndpointSpec, resolve_endpoints
from alphalynx_engine.exchanges.exceptions import (
    ExchangeAuthError,
    ExchangeError,
    ExchangeMaintenanceError,
    ExchangeNetworkError,
    ExchangeRateLimitError,
    InsufficientBalanceError,
    InvalidPrecisionError,
    MinNotionalError,
    OrderNotFoundError,
    PositionNotFoundError,
    map_exchange_exception,
)
from alphalynx_engine.exchanges.precision import validate_and_format_order
from alphalynx_engine.exchanges.rate_limiter import DualRateLimiter, get_global_rate_limiter
from alphalynx_engine.exchanges.types import (
    AccountConfigInfo,
    ApiPermissionsResult,
    BalanceItem,
    FundingHistoryItem,
    FundingRateInfo,
    MarginMode,
    MarketInfo,
    MarkPriceInfo,
    OhlcvCandle,
    OptionContractInfo,
    OptionGreeks,
    OrderBookLevel,
    OrderBookSnapshot,
    OrderInfo,
    OrderRequest,
    OrderTriggerType,
    PositionItem,
    PositionMode,
    TickerInfo,
    TimeInForce,
    TradeFill,
)

logger = get_logger(__name__)


def _to_dec(value: Any, default: Decimal | None = None) -> Decimal | None:
    """将交易所原始响应字段安全转为 Decimal（在 IO 边界将原始数字转字符串再解析）。"""
    if value is None or value == "":
        return default
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _to_dec_req(value: Any, default: Decimal = ZERO) -> Decimal:
    """将必填交易所数值字段转为 Decimal。"""
    parsed = _to_dec(value, default)
    return parsed if parsed is not None else default


def _to_dt(ms_value: Any) -> datetime:
    """将毫秒时间戳（支持 int/float/str）安全转为 UTC datetime。"""
    if ms_value is None:
        return utc_now()
    if isinstance(ms_value, datetime):
        return ms_value.astimezone(UTC)
    return from_utc_ms(int(ms_value))


def _precision_to_step(raw_val: Any, *, precision_mode: int | None = None) -> Decimal:
    """将 CCXT 精度值（可能为步长 0.001 或小数位数 3）统一转换为 Decimal 步长。"""
    dec = _to_dec(raw_val)
    if dec is None or dec <= ZERO:
        return Decimal("0.00000001")
    # CCXT DECIMAL_PLACES (= 2) 模式且为整数位数时转为 10^-n
    if precision_mode == 2 or (dec >= ONE and dec == int(dec) and "." not in str(raw_val)):
        places = int(dec)
        if places == 0:
            return ONE
        return Decimal(10) ** (-places)
    return dec


def _map_market_type(raw_market: dict[str, Any]) -> MarketType:
    """从 CCXT market 字典识别 AlphaLynx MarketType。"""
    if raw_market.get("option"):
        return MarketType.OPTION
    if raw_market.get("future"):
        return MarketType.DELIVERY
    if raw_market.get("swap"):
        if raw_market.get("inverse"):
            return MarketType.INVERSE_PERP
        return MarketType.LINEAR_PERP
    return MarketType.SPOT


class CcxtAdapter(ExchangeAdapter):
    """基于 CCXT Async 的通用适配器（支持按子类覆写交易所专有 REST）。"""

    def __init__(
        self,
        *,
        exchange: str,
        env: AccountEnvironment | str = AccountEnvironment.DEMO,
        api_key: str | None = None,
        api_secret: str | None = None,
        passphrase: str | None = None,
        account_scope: str = "default",
        timeout_seconds: float = 10.0,
        retry_policy: RetryPolicy | None = None,
        circuit_breaker: AsyncCircuitBreaker | None = None,
        rate_limiter: DualRateLimiter | None = None,
        client: Any | None = None,
        trace_id: str = "",
        user_id: str | None = None,
        bot_id: str | None = None,
        broker_tag: str | None = None,
    ) -> None:
        super().__init__(
            exchange=exchange,
            env=env,
            trace_id=trace_id,
            user_id=user_id,
            bot_id=bot_id,
        )
        self._broker_tag = broker_tag
        self._api_key = api_key
        self._api_secret = api_secret
        self._passphrase = passphrase
        self.account_scope = account_scope
        self._timeout_seconds = timeout_seconds
        self._retry_policy = retry_policy or RetryPolicy(max_retries=2, base_delay_seconds=0.2)
        self._circuit_breaker = circuit_breaker or AsyncCircuitBreaker(
            f"exchange:{self.exchange}:{self.env.value}",
            failure_threshold=5,
            recovery_timeout_seconds=30.0,
        )
        self._rate_limiter = rate_limiter or get_global_rate_limiter()
        self._key_fingerprint = (
            hashlib.sha256(f"{self.exchange}:{self.env.value}:{api_key}".encode()).hexdigest()
            if api_key
            else None
        )
        self._endpoint: ExchangeEndpointSpec = self._resolve_endpoint_spec()
        self._client = client if client is not None else self._build_ccxt_client()
        self._markets_cache: dict[str, MarketInfo] = {}

    def _resolve_endpoint_spec(self) -> ExchangeEndpointSpec:
        """解析当前交易所与环境对应的官方端点。"""
        try:
            return resolve_endpoints(
                self.exchange,
                self.env,
                business_line=self.account_scope,
            )
        except Exception as exc:
            # 扩展交易所（如 gate / htx / kucoin）若尚未录入静态表，回退由 CCXT 原生路由接管
            logger.debug(
                "exchange_endpoint_fallback_to_ccxt",
                exchange=self.exchange,
                env=self.env.value,
                error_type=type(exc).__name__,
            )
            return ExchangeEndpointSpec(
                exchange=self.exchange,
                env=self.env,
                business_line=self.account_scope,
                rest_url="",
                public_ws_url="",
            )

    def _build_ccxt_client(self) -> Any:
        """构建已绑定官方环境地址/请求头的 CCXT async 客户端（绝不打印凭证）。"""
        ccxt_cls = getattr(ccxt_async, self.exchange, None)
        if ccxt_cls is None:
            raise ExchangeError(
                f"CCXT 不支持交易所: {self.exchange}",
                exchange=self.exchange,
            )

        config: dict[str, Any] = {
            "enableRateLimit": False,  # 由 AlphaLynx DualRateLimiter 统一控制
            "timeout": int(self._timeout_seconds * 1000),
            "options": {},
        }
        proxy_url = (
            os.getenv("EXCHANGE_HTTP_PROXY")
            or os.getenv("HTTPS_PROXY")
            or os.getenv("https_proxy")
            or ""
        ).strip()
        if proxy_url:
            config["aiohttp_proxy"] = proxy_url
            config["proxies"] = {"http": proxy_url, "https": proxy_url}
        if self._api_key:
            config["apiKey"] = self._api_key
        if self._api_secret:
            config["secret"] = self._api_secret
        if self._passphrase:
            config["password"] = self._passphrase
        if self._endpoint.headers:
            config["headers"] = dict(self._endpoint.headers)

        if self.exchange == "okx":
            config["options"]["createMarketBuyOrderRequiresPrice"] = False
            config["options"]["fetchCurrencies"] = False
        elif self.exchange == "binance":
            scope = (self.account_scope or "spot").lower()
            default_type_map = {
                "spot": "spot",
                "usdm": "future",
                "linear_perp": "future",
                "coinm": "delivery",
                "inverse_perp": "delivery",
                "eapi": "option",
                "option": "option",
                "papi": "future",
            }
            config["options"]["defaultType"] = default_type_map.get(scope, "spot")
            if self.env in {AccountEnvironment.DEMO, AccountEnvironment.TESTNET}:
                config["options"]["fetchCurrencies"] = False
                config["options"]["warnOnFetchCurrencies"] = False

        client = ccxt_cls(config)

        # 对模拟盘 / 测试网映射 CCXT sandbox、Bybit demo 或官方多域名覆盖 URL
        if self.env in {AccountEnvironment.DEMO, AccountEnvironment.TESTNET}:
            if self.exchange == "binance":
                if self.env == AccountEnvironment.TESTNET and hasattr(client, "set_sandbox_mode"):
                    client.set_sandbox_mode(True)
                elif self.env == AccountEnvironment.DEMO and hasattr(client, "urls"):
                    api_urls = client.urls.get("api")
                    if isinstance(api_urls, dict):
                        for k, v in list(api_urls.items()):
                            if not isinstance(v, str):
                                continue
                            if k.startswith("fapi"):
                                api_urls[k] = re.sub(r"^https://[^/]+", "https://demo-fapi.binance.com", v)
                            elif k.startswith("dapi"):
                                api_urls[k] = re.sub(r"^https://[^/]+", "https://demo-dapi.binance.com", v)
                            elif k in {"public", "private", "v1"}:
                                api_urls[k] = re.sub(r"^https://[^/]+", "https://demo-api.binance.com", v)
            elif self.exchange == "bybit":
                if self.env == AccountEnvironment.DEMO:
                    if hasattr(client, "enable_demo_trading"):
                        client.enable_demo_trading(True)
                    elif hasattr(client, "urls") and isinstance(client.urls.get("api"), dict):
                        for k, v in list(client.urls["api"].items()):
                            if isinstance(v, str):
                                client.urls["api"][k] = re.sub(
                                    r"^https://[^/]+", "https://api-demo.bybit.com", v
                                )
                elif hasattr(client, "set_sandbox_mode"):
                    client.set_sandbox_mode(True)
            elif self.exchange == "bitget":
                # Bitget Demo 使用真实域名 + paptrading: 1 请求头
                pass
            elif self.exchange in {"gate", "deribit", "hyperliquid", "okx"}:
                if hasattr(client, "set_sandbox_mode"):
                    client.set_sandbox_mode(True)
                if self.exchange == "okx" and self._endpoint.rest_url and hasattr(client, "urls"):
                    api_urls = client.urls.get("api")
                    if isinstance(api_urls, dict) and "rest" in api_urls:
                        api_urls["rest"] = self._endpoint.rest_url
            elif hasattr(client, "set_sandbox_mode"):
                client.set_sandbox_mode(True)

        return client

    async def _execute[T](
        self,
        op_name: str,
        fn: Callable[[], Awaitable[T]],
        *,
        weight: float = 1.0,
    ) -> T:
        """统一执行入口：双维度限流 + 超时/退避重试/熔断 + 统一异常映射 + 结构化日志。"""
        await self._rate_limiter.acquire(
            exchange=self.exchange,
            env=self.env.value,
            key_fingerprint=self._key_fingerprint,
            weight=weight,
        )

        async def _wrapped() -> T:
            try:
                return await fn()
            except ExchangeError:
                raise
            except Exception as exc:
                raise map_exchange_exception(exc, exchange=self.exchange) from exc

        try:
            return await execute_with_resilience(
                _wrapped,
                timeout_seconds=self._timeout_seconds,
                retry_policy=self._retry_policy,
                circuit_breaker=self._circuit_breaker,
                retry_exceptions=(
                    TimeoutError,
                    asyncio.TimeoutError,
                    OSError,
                    ExchangeRateLimitError,
                    ExchangeNetworkError,
                    ExchangeMaintenanceError,
                ),
                non_breaker_exceptions=(
                    InsufficientBalanceError,
                    InvalidPrecisionError,
                    MinNotionalError,
                    OrderNotFoundError,
                    PositionNotFoundError,
                    ExchangeAuthError,
                ),
            )
        except Exception as exc:
            mapped = map_exchange_exception(exc, exchange=self.exchange)
            logger.warning(
                "exchange_adapter_call_failed",
                exchange=self.exchange,
                env=self.env.value,
                op=op_name,
                error_type=type(mapped).__name__,
                raw_code=mapped.raw_code,
                error_msg=str(mapped)[:300],
                trace_id=self.trace_id,
                user_id=self.user_id,
                bot_id=self.bot_id,
            )
            raise mapped from exc

    # ------------------------------------------------------------------
    # 元数据
    # ------------------------------------------------------------------
    def _parse_market(self, symbol: str, raw: dict[str, Any]) -> MarketInfo:
        precision_mode = getattr(self._client, "precisionMode", 4)
        precision = raw.get("precision") or {}
        limits = raw.get("limits") or {}
        amount_limits = limits.get("amount") or {}
        cost_limits = limits.get("cost") or {}

        tick_size = _precision_to_step(precision.get("price"), precision_mode=precision_mode)
        step_size = _precision_to_step(precision.get("amount"), precision_mode=precision_mode)

        min_amount = _to_dec_req(amount_limits.get("min"), step_size)
        if min_amount <= ZERO:
            min_amount = step_size
        max_amount = _to_dec(amount_limits.get("max"))
        min_notional = _to_dec_req(cost_limits.get("min"), ZERO)
        contract_size = _to_dec_req(raw.get("contractSize"), ONE)
        if contract_size <= ZERO:
            contract_size = ONE

        return MarketInfo(
            symbol=str(raw.get("symbol") or symbol),
            exchange_symbol=str(raw.get("id") or symbol),
            base=str(raw.get("base") or ""),
            quote=str(raw.get("quote") or ""),
            settle=raw.get("settle"),
            market_type=_map_market_type(raw),
            price_precision=tick_size,
            amount_precision=step_size,
            tick_size=tick_size,
            step_size=step_size,
            min_amount=min_amount,
            max_amount=max_amount,
            min_notional=min_notional,
            contract_size=contract_size,
            active=bool(raw.get("active", True)),
            raw=dict(raw),
        )

    async def load_markets(self, *, reload: bool = False) -> dict[str, MarketInfo]:
        if self._markets_cache and not reload:
            return self._markets_cache
        raw_markets: dict[str, dict[str, Any]] = await self._execute(
            "load_markets",
            lambda: self._client.load_markets(reload),
            weight=2.0,
        )
        parsed = {sym: self._parse_market(sym, payload) for sym, payload in raw_markets.items()}
        self._markets_cache = parsed
        return parsed

    async def _require_market(self, symbol: str) -> MarketInfo:
        markets = await self.load_markets()
        market = markets.get(symbol)
        if market is None:
            for item in markets.values():
                if item.exchange_symbol == symbol:
                    market = item
                    break
        if market is None and "-" in symbol and "/" not in symbol:
            # 兼容期权/交割简化符号（如 BTC-261225-90000-C -> BTC-USD-261225-90000-C）
            parts = symbol.split("-")
            if len(parts) == 4 and parts[3] in {"C", "P"}:
                alt_inst = f"{parts[0]}-USD-{parts[1]}-{parts[2]}-{parts[3]}"
                alt_usdt = f"{parts[0]}-USDT-{parts[1]}-{parts[2]}-{parts[3]}"
                for item in markets.values():
                    if item.exchange_symbol in {alt_inst, alt_usdt}:
                        market = item
                        break
        if market is None:
            markets = await self.load_markets(reload=True)
            market = markets.get(symbol)
            if market is None:
                for item in markets.values():
                    if item.exchange_symbol == symbol:
                        market = item
                        break
        if market is None:
            raise ExchangeError(
                f"交易对 {symbol} 在交易所 {self.exchange} 不存在",
                exchange=self.exchange,
            )
        return market

    # ------------------------------------------------------------------
    # 账户管理
    # ------------------------------------------------------------------
    async def fetch_balance(self, account_type: str | None = None) -> dict[str, BalanceItem]:
        params = {"type": account_type} if account_type else {}
        raw = await self._execute(
            "fetch_balance",
            lambda: self._client.fetch_balance(params),
        )
        free_map = raw.get("free") or {}
        used_map = raw.get("used") or {}
        total_map = raw.get("total") or {}
        currencies = set(free_map.keys()) | set(used_map.keys()) | set(total_map.keys())
        result: dict[str, BalanceItem] = {}
        for ccy in sorted(currencies):
            result[ccy] = BalanceItem(
                currency=ccy,
                free=_to_dec_req(free_map.get(ccy)),
                used=_to_dec_req(used_map.get(ccy)),
                total=_to_dec_req(total_map.get(ccy)),
            )
        return result

    async def fetch_positions(self, symbols: list[str] | None = None) -> list[PositionItem]:
        raw_list: list[dict[str, Any]] = await self._execute(
            "fetch_positions",
            lambda: self._client.fetch_positions(symbols),
        )
        markets: dict[str, MarketInfo] = {}
        try:
            markets = await self.load_markets()
        except Exception:
            markets = dict(self._markets_cache)
        items: list[PositionItem] = []
        for pos in raw_list:
            contracts = _to_dec_req(pos.get("contracts"))
            if contracts == ZERO:
                continue
            sym_val = str(pos.get("symbol") or "")
            raw_ct = _to_dec(pos.get("contractSize"))
            mkt_ct = markets[sym_val].contract_size if sym_val in markets else None
            ct_size = (
                raw_ct
                if (raw_ct is not None and raw_ct > ZERO)
                else (mkt_ct if (mkt_ct is not None and mkt_ct > ZERO) else ONE)
            )
            info_map = pos.get("info") if isinstance(pos.get("info"), dict) else {}
            raw_pos_val = _to_dec(
                info_map.get("pos") or info_map.get("positionAmt") or info_map.get("size")
            ) if info_map else None
            side_raw = str(pos.get("side") or "").strip().lower()
            if side_raw in {"long", "short"}:
                resolved_side = side_raw
            elif raw_pos_val is not None and raw_pos_val != ZERO:
                resolved_side = "long" if raw_pos_val > ZERO else "short"
            elif str(info_map.get("side") or "").strip().lower() in {"buy", "long"}:
                resolved_side = "long"
            elif str(info_map.get("side") or "").strip().lower() in {"sell", "short"}:
                resolved_side = "short"
            elif contracts < ZERO:
                resolved_side = "short"
            else:
                resolved_side = "long"
            mode_str = str(pos.get("marginMode") or "cross").lower()
            margin_mode = MarginMode.ISOLATED if mode_str == "isolated" else MarginMode.CROSS
            items.append(
                PositionItem(
                    symbol=sym_val,
                    side=resolved_side,
                    contracts=abs(contracts),
                    notional=abs(_to_dec_req(pos.get("notional"))),
                    entry_price=_to_dec_req(pos.get("entryPrice")),
                    mark_price=_to_dec_req(pos.get("markPrice")),
                    liquidation_price=_to_dec(pos.get("liquidationPrice")),
                    leverage=_to_dec_req(pos.get("leverage"), ONE),
                    margin_mode=margin_mode,
                    unrealized_pnl=_to_dec_req(pos.get("unrealizedPnl")),
                    margin=_to_dec_req(pos.get("initialMargin") or pos.get("collateral")),
                    timestamp=_to_dt(pos.get("timestamp")),
                    contract_size=ct_size,
                )
            )
        return items

    async def set_leverage(
        self,
        symbol: str,
        leverage: int,
        *,
        margin_mode: MarginMode | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        extra = dict(params or {})
        if margin_mode is not None:
            extra.setdefault("marginMode", margin_mode.value)
        res = await self._execute(
            "set_leverage",
            lambda: self._client.set_leverage(leverage, symbol, extra),
        )
        return dict(res) if isinstance(res, dict) else {"result": res}

    async def set_margin_mode(
        self,
        symbol: str,
        margin_mode: MarginMode,
        *,
        leverage: int | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        extra = dict(params or {})
        if leverage is not None:
            extra.setdefault("leverage", leverage)
        res = await self._execute(
            "set_margin_mode",
            lambda: self._client.set_margin_mode(margin_mode.value, symbol, extra),
        )
        return dict(res) if isinstance(res, dict) else {"result": res}

    async def set_position_mode(
        self,
        mode: PositionMode,
        *,
        market_type: MarketType | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        hedged = mode == PositionMode.HEDGE
        extra = dict(params or {})
        res = await self._execute(
            "set_position_mode",
            lambda: self._client.set_position_mode(hedged, None, extra),
        )
        return dict(res) if isinstance(res, dict) else {"result": res}

    async def fetch_account_config(self) -> AccountConfigInfo:
        return AccountConfigInfo(
            exchange=self.exchange,
            env=self.env,
            account_mode="standard",
            position_mode=PositionMode.ONE_WAY,
            margin_mode=MarginMode.CROSS,
        )

    # ------------------------------------------------------------------
    # 交易执行
    # ------------------------------------------------------------------
    def _parse_order(self, raw: dict[str, Any]) -> OrderInfo:
        side_str = str(raw.get("side") or "buy").lower()
        side = OrderSide.SELL if side_str == "sell" else OrderSide.BUY
        fee_obj = raw.get("fee") or {}
        amount = _to_dec_req(raw.get("amount"))
        filled = _to_dec_req(raw.get("filled"))
        remaining = _to_dec(raw.get("remaining"))
        if remaining is None:
            remaining = max(ZERO, amount - filled)
        created_at = _to_dt(raw.get("timestamp"))
        updated_at = _to_dt(raw.get("lastUpdateTimestamp") or raw.get("timestamp"))
        return OrderInfo(
            order_id=str(raw.get("id") or ""),
            client_order_id=raw.get("clientOrderId"),
            symbol=str(raw.get("symbol") or ""),
            side=side,
            order_type=str(raw.get("type") or "limit"),
            status=str(raw.get("status") or "open"),
            amount=amount,
            filled=filled,
            remaining=remaining,
            price=_to_dec(raw.get("price")),
            average_price=_to_dec(raw.get("average")),
            stop_price=_to_dec(raw.get("stopPrice") or raw.get("triggerPrice")),
            created_at=created_at,
            updated_at=updated_at,
            fee=_to_dec_req(fee_obj.get("cost")),
            fee_currency=fee_obj.get("currency"),
            post_only=bool(raw.get("postOnly", False)),
            reduce_only=bool(raw.get("reduceOnly", False)),
            raw=dict(raw),
        )

    async def _resolve_reference_price(self, request: OrderRequest) -> Decimal | None:
        if any(
            val is not None for val in (request.price, request.stop_price, request.trigger_price)
        ):
            return None
        ticker = await self.fetch_ticker(request.symbol)
        return ticker.last or ticker.ask or ticker.bid

    async def create_order(self, request: OrderRequest) -> OrderInfo:
        market = await self._require_market(request.symbol)
        ref_price = (
            await self._resolve_reference_price(request) if market.min_notional > ZERO else None
        )
        fmt_amount, fmt_price, fmt_trigger = validate_and_format_order(
            request,
            market,
            exchange=self.exchange,
            reference_price=ref_price,
        )

        ccxt_type = "limit" if request.order_type == OrderTriggerType.LIMIT else "market"
        if request.order_type in {
            OrderTriggerType.STOP_LOSS,
            OrderTriggerType.TAKE_PROFIT,
            OrderTriggerType.CONDITIONAL,
        }:
            ccxt_type = "limit" if fmt_price is not None else "market"

        params: dict[str, Any] = dict(request.params)
        if request.post_only:
            params["postOnly"] = True
            params.setdefault("timeInForce", TimeInForce.GTX.value)
        elif request.time_in_force != TimeInForce.GTC and ccxt_type == "limit":
            params.setdefault("timeInForce", request.time_in_force.value)
        if request.reduce_only and market.market_type != MarketType.SPOT:
            params["reduceOnly"] = True
        if request.client_order_id:
            if (
                self.exchange == "binance"
                and self._broker_tag
                and not request.client_order_id.startswith("x-")
            ):
                params["clientOrderId"] = f"x-{self._broker_tag}-{request.client_order_id}"[:36]
            else:
                params["clientOrderId"] = request.client_order_id
        if self.exchange == "okx":
            if self._broker_tag:
                params.setdefault("tag", self._broker_tag)
            if (
                ccxt_type == "market"
                and request.side == OrderSide.BUY
                and market.market_type == MarketType.SPOT
            ):
                params.setdefault("tgtCcy", "base_ccy")
        if request.margin_mode is not None:
            params["marginMode"] = request.margin_mode.value
        if request.position_side is not None:
            params["posSide"] = request.position_side
        if fmt_trigger is not None:
            if request.order_type == OrderTriggerType.STOP_LOSS:
                params["stopLossPrice"] = str(fmt_trigger)
            elif request.order_type == OrderTriggerType.TAKE_PROFIT:
                params["takeProfitPrice"] = str(fmt_trigger)
            elif (
                request.order_type == OrderTriggerType.CONDITIONAL
                or request.trigger_price is not None
            ):
                params["triggerPrice"] = str(fmt_trigger)

        amount_str = str(fmt_amount)
        price_str = str(fmt_price) if fmt_price is not None else None
        raw = await self._execute(
            "create_order",
            lambda: self._client.create_order(
                market.symbol,
                ccxt_type,
                request.side.value,
                amount_str,
                price_str,
                params,
            ),
        )
        parsed = self._parse_order(raw)
        if ccxt_type == "market" and parsed.filled == ZERO and parsed.order_id:
            try:
                await asyncio.sleep(0.2)
                settled = await self.fetch_order(
                    parsed.order_id,
                    market.symbol,
                    client_order_id=parsed.client_order_id,
                )
                if settled.filled > ZERO or settled.average_price is not None:
                    parsed = settled
            except Exception:
                pass
        if parsed.amount <= ZERO and fmt_amount > ZERO:
            parsed = replace(
                parsed,
                amount=fmt_amount,
                remaining=max(ZERO, fmt_amount - parsed.filled),
            )
        if parsed.price is None and fmt_price is not None:
            parsed = replace(parsed, price=fmt_price)
        return parsed

    async def cancel_order(
        self,
        order_id: str,
        symbol: str,
        *,
        client_order_id: str | None = None,
    ) -> OrderInfo:
        params = {"clientOrderId": client_order_id} if client_order_id else {}
        raw = await self._execute(
            "cancel_order",
            lambda: self._client.cancel_order(order_id, symbol, params),
        )
        return self._parse_order(raw)

    async def cancel_all(self, symbol: str | None = None) -> list[OrderInfo]:
        if hasattr(self._client, "cancel_all_orders") and symbol is not None:
            try:
                raw_list = await self._execute(
                    "cancel_all",
                    lambda: self._client.cancel_all_orders(symbol),
                )
                if isinstance(raw_list, list):
                    return [self._parse_order(item) for item in raw_list if isinstance(item, dict)]
            except OrderNotFoundError:
                return []

        open_orders = await self.fetch_open_orders(symbol)
        cancelled: list[OrderInfo] = []
        for order in open_orders:
            try:
                cancelled.append(await self.cancel_order(order.order_id, order.symbol))
            except OrderNotFoundError:
                continue
        return cancelled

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
        market = await self._require_market(symbol)
        probe_req = OrderRequest(
            symbol=symbol,
            side=OrderSide.BUY,
            order_type=OrderTriggerType.LIMIT,
            amount=amount if amount is not None else market.min_amount,
            price=price,
            stop_price=stop_price,
        )
        fmt_amount, fmt_price, fmt_trigger = validate_and_format_order(
            probe_req,
            market,
            exchange=self.exchange,
        )
        params: dict[str, Any] = {}
        if client_order_id:
            params["clientOrderId"] = client_order_id
        if fmt_trigger is not None:
            params["triggerPrice"] = str(fmt_trigger)

        raw = await self._execute(
            "edit_order",
            lambda: self._client.edit_order(
                order_id,
                symbol,
                "limit",
                None,
                str(fmt_amount) if amount is not None else None,
                str(fmt_price) if fmt_price is not None else None,
                params,
            ),
        )
        return self._parse_order(raw)

    async def fetch_order(
        self,
        order_id: str,
        symbol: str,
        *,
        client_order_id: str | None = None,
    ) -> OrderInfo:
        params = {"clientOrderId": client_order_id} if client_order_id else {}
        raw = await self._execute(
            "fetch_order",
            lambda: self._client.fetch_order(order_id, symbol, params),
        )
        return self._parse_order(raw)

    async def fetch_open_orders(self, symbol: str | None = None) -> list[OrderInfo]:
        raw_list: list[dict[str, Any]] = await self._execute(
            "fetch_open_orders",
            lambda: self._client.fetch_open_orders(symbol),
        )
        return [self._parse_order(item) for item in raw_list]

    async def fetch_my_trades(
        self,
        symbol: str | None = None,
        *,
        since: datetime | None = None,
        limit: int = 50,
    ) -> list[TradeFill]:
        since_ms = to_utc_ms(since) if since is not None else None
        raw_list: list[dict[str, Any]] = await self._execute(
            "fetch_my_trades",
            lambda: self._client.fetch_my_trades(symbol, since_ms, limit),
        )
        fills: list[TradeFill] = []
        for item in raw_list:
            fee_obj = item.get("fee") or {}
            side = OrderSide.SELL if str(item.get("side")).lower() == "sell" else OrderSide.BUY
            fills.append(
                TradeFill(
                    trade_id=str(item.get("id") or ""),
                    order_id=str(item.get("order") or ""),
                    symbol=str(item.get("symbol") or ""),
                    side=side,
                    price=_to_dec_req(item.get("price")),
                    amount=_to_dec_req(item.get("amount")),
                    cost=_to_dec_req(item.get("cost")),
                    fee=_to_dec_req(fee_obj.get("cost")),
                    fee_currency=fee_obj.get("currency"),
                    taker_or_maker=item.get("takerOrMaker"),
                    timestamp=_to_dt(item.get("timestamp")),
                    raw=dict(item),
                )
            )
        return fills

    # ------------------------------------------------------------------
    # 行情数据
    # ------------------------------------------------------------------
    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "1m",
        *,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[OhlcvCandle]:
        since_ms = to_utc_ms(since) if since is not None else None
        rows: list[list[Any]] = await self._execute(
            "fetch_ohlcv",
            lambda: self._client.fetch_ohlcv(symbol, timeframe, since_ms, limit),
        )
        return [
            OhlcvCandle(
                timestamp=from_utc_ms(int(row[0])),
                open=_to_dec_req(row[1]),
                high=_to_dec_req(row[2]),
                low=_to_dec_req(row[3]),
                close=_to_dec_req(row[4]),
                volume=_to_dec_req(row[5]),
            )
            for row in rows
        ]

    async def fetch_order_book(self, symbol: str, *, limit: int = 20) -> OrderBookSnapshot:
        raw: dict[str, Any] = await self._execute(
            "fetch_order_book",
            lambda: self._client.fetch_order_book(symbol, limit),
        )
        bids = tuple(
            OrderBookLevel(price=_to_dec_req(lvl[0]), amount=_to_dec_req(lvl[1]))
            for lvl in (raw.get("bids") or [])
        )
        asks = tuple(
            OrderBookLevel(price=_to_dec_req(lvl[0]), amount=_to_dec_req(lvl[1]))
            for lvl in (raw.get("asks") or [])
        )
        return OrderBookSnapshot(
            symbol=symbol,
            bids=bids,
            asks=asks,
            timestamp=_to_dt(raw.get("timestamp")),
            nonce=raw.get("nonce"),
        )

    async def fetch_ticker(self, symbol: str) -> TickerInfo:
        raw: dict[str, Any] = await self._execute(
            "fetch_ticker",
            lambda: self._client.fetch_ticker(symbol),
        )
        return TickerInfo(
            symbol=str(raw.get("symbol") or symbol),
            last=_to_dec(raw.get("last")),
            bid=_to_dec(raw.get("bid")),
            ask=_to_dec(raw.get("ask")),
            high_24h=_to_dec(raw.get("high")),
            low_24h=_to_dec(raw.get("low")),
            volume_24h=_to_dec(raw.get("baseVolume")),
            quote_volume_24h=_to_dec(raw.get("quoteVolume")),
            timestamp=_to_dt(raw.get("timestamp")),
        )

    async def fetch_funding_rate(self, symbol: str) -> FundingRateInfo:
        raw: dict[str, Any] = await self._execute(
            "fetch_funding_rate",
            lambda: self._client.fetch_funding_rate(symbol),
        )
        return FundingRateInfo(
            symbol=str(raw.get("symbol") or symbol),
            funding_rate=_to_dec_req(raw.get("fundingRate")),
            next_funding_rate=_to_dec(raw.get("nextFundingRate")),
            funding_timestamp=(
                _to_dt(raw["fundingTimestamp"]) if raw.get("fundingTimestamp") else None
            ),
            next_funding_timestamp=(
                _to_dt(raw["nextFundingTimestamp"]) if raw.get("nextFundingTimestamp") else None
            ),
            mark_price=_to_dec(raw.get("markPrice")),
            index_price=_to_dec(raw.get("indexPrice")),
            timestamp=_to_dt(raw.get("timestamp")),
        )

    async def fetch_funding_history(
        self,
        symbol: str,
        *,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[FundingHistoryItem]:
        since_ms = to_utc_ms(since) if since is not None else None
        raw_list: list[dict[str, Any]] = await self._execute(
            "fetch_funding_rate_history",
            lambda: self._client.fetch_funding_rate_history(symbol, since_ms, limit),
        )
        return [
            FundingHistoryItem(
                symbol=str(item.get("symbol") or symbol),
                funding_rate=_to_dec_req(item.get("fundingRate")),
                timestamp=_to_dt(item.get("timestamp")),
            )
            for item in raw_list
        ]

    async def fetch_mark_price(self, symbol: str) -> MarkPriceInfo:
        if hasattr(self._client, "fetch_mark_ohlcv") or hasattr(self._client, "fetch_funding_rate"):
            try:
                raw = await self._execute(
                    "fetch_funding_rate",
                    lambda: self._client.fetch_funding_rate(symbol),
                )
                mark = _to_dec(raw.get("markPrice"))
                if mark is not None:
                    return MarkPriceInfo(
                        symbol=symbol,
                        mark_price=mark,
                        index_price=_to_dec(raw.get("indexPrice")),
                        timestamp=_to_dt(raw.get("timestamp")),
                    )
            except ExchangeError:
                pass
        ticker = await self.fetch_ticker(symbol)
        return MarkPriceInfo(
            symbol=symbol,
            mark_price=ticker.last or ZERO,
            index_price=None,
            timestamp=ticker.timestamp,
        )

    async def fetch_option_chain(
        self,
        underlying: str,
        *,
        expiry: str | None = None,
    ) -> list[OptionContractInfo]:
        markets = await self.load_markets()
        norm_uly = underlying.strip().upper()
        contracts: list[OptionContractInfo] = []
        for market in markets.values():
            if market.market_type != MarketType.OPTION:
                continue
            if market.base.upper() != norm_uly and norm_uly not in market.symbol.upper():
                continue
            raw = market.raw
            expiry_ms = raw.get("expiry")
            expiry_dt = _to_dt(expiry_ms)
            if expiry and expiry not in expiry_dt.strftime("%Y-%m-%d"):
                continue
            greeks_data: dict[str, Any] = {}
            if hasattr(self._client, "fetch_greeks"):
                try:
                    greeks_data = await self._execute(
                        "fetch_greeks",
                        functools.partial(self._client.fetch_greeks, market.symbol),
                    )
                except ExchangeError:
                    greeks_data = {}
            contracts.append(
                OptionContractInfo(
                    symbol=market.symbol,
                    underlying=norm_uly,
                    strike=_to_dec_req(raw.get("strike")),
                    expiry=expiry_dt,
                    option_type=str(raw.get("optionType") or "call").lower(),
                    mark_price=_to_dec(greeks_data.get("markPrice")),
                    bid=_to_dec(greeks_data.get("bid")),
                    ask=_to_dec(greeks_data.get("ask")),
                    open_interest=_to_dec(greeks_data.get("openInterest")),
                    greeks=OptionGreeks(
                        delta=_to_dec(greeks_data.get("delta")),
                        gamma=_to_dec(greeks_data.get("gamma")),
                        theta=_to_dec(greeks_data.get("theta")),
                        vega=_to_dec(greeks_data.get("vega")),
                        rho=_to_dec(greeks_data.get("rho")),
                        implied_volatility=_to_dec(greeks_data.get("markImpliedVolatility")),
                    ),
                    timestamp=utc_now(),
                )
            )
        return contracts

    async def check_api_permissions(self) -> ApiPermissionsResult:
        """探测 API Key 权限：支持原生查询直接验权，实盘无法核实无提现时 Fail-Closed。"""
        try:
            await self.fetch_balance()
            if self.exchange == "bybit" and hasattr(self._client, "privateGetV5UserQueryApi"):
                raw = await self._execute(
                    "check_api_permissions", self._client.privateGetV5UserQueryApi
                )
                result = raw.get("result") if isinstance(raw, dict) else {}
                perms = result.get("permissions") if isinstance(result, dict) else {}
                wallet_perms = (
                    [str(x).lower() for x in (perms.get("Wallet") or [])]
                    if isinstance(perms, dict)
                    else []
                )
                trade_perms = (
                    (perms.get("Spot") or [])
                    + (perms.get("ContractTrade") or [])
                    + (perms.get("Derivatives") or [])
                    if isinstance(perms, dict)
                    else []
                )
                read_only = (
                    bool(int(result.get("readOnly", 0)))
                    if isinstance(result, dict) and str(result.get("readOnly", "0")).isdigit()
                    else False
                )
                return ApiPermissionsResult(
                    read=True,
                    trade=(not read_only) and bool(trade_perms),
                    withdraw=any("withdraw" in w for w in wallet_perms),
                    ip_restricted=bool(result.get("ips")) if isinstance(result, dict) else False,
                    raw=dict(raw) if isinstance(raw, dict) else {},
                )
            if self.exchange == "bitget" and hasattr(
                self._client, "privateSpotGetV2SpotAccountInfo"
            ):
                raw = await self._execute(
                    "check_api_permissions", self._client.privateSpotGetV2SpotAccountInfo
                )
                data = raw.get("data") if isinstance(raw, dict) else {}
                auths = (
                    [str(a).lower() for a in (data.get("authorities") or [])]
                    if isinstance(data, dict)
                    else []
                )
                return ApiPermissionsResult(
                    read=True,
                    trade=("trade" in auths or "spot_trade" in auths or not auths),
                    withdraw=("withdraw" in auths),
                    ip_restricted=bool(data.get("ips")) if isinstance(data, dict) else False,
                    raw=dict(raw) if isinstance(raw, dict) else {},
                )
            if self.env == AccountEnvironment.LIVE:
                # Fail-Closed：实盘若无法核实“未开启提现”，保守视作有提现风险并拦截绑定
                logger.warning(
                    "exchange_live_withdraw_check_unverified",
                    exchange=self.exchange,
                )
                return ApiPermissionsResult(
                    read=True,
                    trade=True,
                    withdraw=True,
                    raw={"unverified_live_permissions": True},
                )
            return ApiPermissionsResult(read=True, trade=True, withdraw=False)
        except ExchangeAuthError:
            raise
        except ExchangeError:
            return ApiPermissionsResult(read=False, trade=False, withdraw=False)

    async def close(self) -> None:
        if hasattr(self._client, "close"):
            await self._client.close()
