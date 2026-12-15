"""Binance 交易所适配器（Spot / USD-M / COIN-M / 欧式期权 /eapi / 统一账户 /papi）。

使用原生签名 REST 补齐 CCXT 在 Binance 统一账户 Portfolio Margin (`/papi`)、
欧式期权 (`/eapi` 与 `/eapi/v1/mark` Greeks)、API 权限检测 (`/sapi/v1/account/apiRestrictions`)
及 live / demo / testnet 官方多环境路由上的缺口。
"""

import hashlib
import hmac
import os
import time
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx
from alphalynx_shared.enums import AccountEnvironment, MarketType, OrderSide
from alphalynx_shared.types import HUNDRED, ONE, ZERO, from_utc_ms, utc_now

from alphalynx_engine.exchanges.ccxt_adapter import CcxtAdapter, _to_dec, _to_dec_req, _to_dt
from alphalynx_engine.exchanges.endpoints import resolve_endpoints
from alphalynx_engine.exchanges.exceptions import ExchangeAuthError, map_exchange_exception
from alphalynx_engine.exchanges.precision import validate_and_format_order
from alphalynx_engine.exchanges.types import (
    AccountConfigInfo,
    AccountLedgerItem,
    ApiPermissionsResult,
    BalanceItem,
    MarginMode,
    MarketInfo,
    OptionContractInfo,
    OptionGreeks,
    OrderInfo,
    OrderRequest,
    OrderTriggerType,
    PositionItem,
    PositionMode,
    UnifiedMarginSnapshot,
    WalletBalanceItem,
)


class BinanceAdapter(CcxtAdapter):
    """Binance 全业务线适配器（spot / usdm / coinm / eapi / papi 与多环境）。"""

    _SPOT_UNAVAILABLE_ENVS: set[str] = set()

    def __init__(
        self,
        *,
        env: AccountEnvironment | str = AccountEnvironment.TESTNET,
        account_scope: str = "spot",
        use_papi: bool = False,
        api_key: str | None = None,
        api_secret: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        **kwargs: Any,
    ) -> None:
        effective_scope = "papi" if use_papi else account_scope.strip().lower()
        super().__init__(
            exchange="binance",
            env=env,
            api_key=api_key,
            api_secret=api_secret,
            account_scope=effective_scope,
            **kwargs,
        )
        self.use_papi = use_papi or effective_scope == "papi"
        self._recv_window = int(kwargs.get("recv_window", 5000))
        self._time_offset_ms = 0
        self._spot_unavailable = self.env.value in self._SPOT_UNAVAILABLE_ENVS
        self._owns_http_client = http_client is None
        proxy_url = (
            os.getenv("EXCHANGE_HTTP_PROXY")
            or os.getenv("HTTPS_PROXY")
            or os.getenv("https_proxy")
            or ""
        ).strip()
        self._http_client = http_client or httpx.AsyncClient(
            timeout=self._timeout_seconds,
            **({"proxy": proxy_url} if proxy_url else {}),
        )

    def _sign_query(self, params: dict[str, Any]) -> str:
        if not self._api_secret:
            raise ExchangeAuthError(
                "缺少 Binance api_secret，无法生成 HMAC 签名", exchange="binance"
            )
        signed_params = dict(params)
        signed_params.setdefault("recvWindow", self._recv_window)
        signed_params.setdefault("timestamp", int(time.time() * 1000) + self._time_offset_ms)
        query = urlencode(signed_params)
        signature = hmac.new(
            self._api_secret.encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"{query}&signature={signature}"

    async def sync_server_time(self, business_line: str = "spot") -> int:
        """同步 Binance 服务器时间偏移，防止本地时钟漂移导致 -1021 签名拒单。"""
        time_path = "/fapi/v1/time" if business_line in {"usdm", "papi"} else "/api/v3/time"
        if business_line == "coinm":
            time_path = "/dapi/v1/time"
        endpoint = resolve_endpoints("binance", self.env, business_line=business_line)
        resp = await self._http_client.request("GET", f"{endpoint.rest_url}{time_path}")
        if resp.status_code == 200:
            payload = resp.json()
            server_ms = int(payload.get("serverTime") or 0)
            if server_ms > 0:
                self._time_offset_ms = server_ms - int(time.time() * 1000)
        return self._time_offset_ms

    async def _binance_request(
        self,
        business_line: str,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        signed: bool = True,
    ) -> Any:
        endpoint = resolve_endpoints("binance", self.env, business_line=business_line)
        query_params = dict(params or {})
        headers: dict[str, str] = {}
        if signed:
            if not self._api_key:
                raise ExchangeAuthError("Binance 私有接口需要提供 API Key", exchange="binance")
            headers["X-MBX-APIKEY"] = self._api_key
            query_str = self._sign_query(query_params)
        else:
            query_str = urlencode(query_params)

        url = f"{endpoint.rest_url}{path}"
        if query_str:
            url = f"{url}?{query_str}"

        async def _call() -> Any:
            req_url = url
            resp = await self._http_client.request(
                method=method.upper(),
                url=req_url,
                headers=headers,
            )
            payload: Any = resp.json() if resp.text else {}
            if signed and isinstance(payload, dict) and str(payload.get("code")) == "-1021":
                await self.sync_server_time(business_line)
                resigned = self._sign_query(query_params)
                resp = await self._http_client.request(
                    method=method.upper(),
                    url=f"{endpoint.rest_url}{path}?{resigned}",
                    headers=headers,
                )
                payload = resp.json() if resp.text else {}
            if resp.status_code >= 400:
                code = (
                    str(payload.get("code")) if isinstance(payload, dict) else str(resp.status_code)
                )
                msg = str(payload.get("msg")) if isinstance(payload, dict) else resp.text
                raise map_exchange_exception(
                    RuntimeError(msg),
                    exchange="binance",
                    raw_code=code,
                    raw_message=msg,
                )
            if (
                isinstance(payload, dict)
                and isinstance(payload.get("code"), int)
                and payload["code"] < 0
            ):
                raise map_exchange_exception(
                    RuntimeError(str(payload.get("msg") or "Binance 接口错误")),
                    exchange="binance",
                    raw_code=str(payload["code"]),
                    raw_message=str(payload.get("msg") or ""),
                )
            return payload

        return await self._execute(f"binance:{business_line}:{method}:{path}", _call)

    async def _load_usdm_markets(self) -> dict[str, MarketInfo]:
        """Spot 域不可达时，直接从 USD-M `/fapi/v1/exchangeInfo` 解析永续合约市场精度。"""
        info = await self._binance_request("usdm", "GET", "/fapi/v1/exchangeInfo", signed=False)
        parsed: dict[str, MarketInfo] = {}
        for sym_row in info.get("symbols", []) if isinstance(info, dict) else []:
            if sym_row.get("contractType") != "PERPETUAL":
                continue
            base = str(sym_row.get("baseAsset") or "").upper()
            quote = str(sym_row.get("quoteAsset") or "").upper()
            margin = str(sym_row.get("marginAsset") or quote).upper()
            if not base or not quote:
                continue
            unified = f"{base}/{quote}:{margin}"
            tick = Decimal("0.01")
            step = Decimal("0.001")
            min_qty = Decimal("0.001")
            max_qty: Decimal | None = None
            min_notional = Decimal("5")
            for f in sym_row.get("filters") or []:
                ftype = f.get("filterType")
                if ftype == "PRICE_FILTER" and f.get("tickSize"):
                    tick = Decimal(str(f["tickSize"]))
                elif ftype == "LOT_SIZE":
                    if f.get("stepSize"):
                        step = Decimal(str(f["stepSize"]))
                    if f.get("minQty"):
                        min_qty = Decimal(str(f["minQty"]))
                    if f.get("maxQty"):
                        max_qty = Decimal(str(f["maxQty"]))
                elif ftype == "MIN_NOTIONAL" and f.get("notional"):
                    min_notional = Decimal(str(f["notional"]))
            parsed[unified] = MarketInfo(
                symbol=unified,
                exchange_symbol=str(sym_row.get("symbol") or f"{base}{quote}"),
                base=base,
                quote=quote,
                settle=margin,
                market_type=MarketType.LINEAR_PERP,
                price_precision=tick,
                amount_precision=step,
                tick_size=tick,
                step_size=step,
                min_amount=min_qty,
                max_amount=max_qty,
                min_notional=min_notional,
                contract_size=ONE,
                active=str(sym_row.get("status") or "TRADING").upper() == "TRADING",
                raw=dict(sym_row),
            )
        return parsed

    def _is_spot_unavailable(self) -> bool:
        return self._spot_unavailable or self.env.value in self._SPOT_UNAVAILABLE_ENVS

    async def _handle_spot_fallback(self, exc: Exception) -> None:
        """Spot 域不可达（如 451 地区限制）时缓存状态并重置共享熔断器，避免连累 USD-M。"""
        self._spot_unavailable = True
        msg = str(exc).lower()
        if "451" in msg or "restricted location" in msg or "maintenance" in msg or type(exc).__name__ == "ExchangeMaintenanceError":
            self._SPOT_UNAVAILABLE_ENVS.add(self.env.value)
        await self._circuit_breaker.record_success()

    async def load_markets(self, *, reload: bool = False) -> dict[str, MarketInfo]:
        if self._markets_cache and not reload:
            return self._markets_cache
        if not self._is_spot_unavailable():
            try:
                markets = await super().load_markets(reload=reload)
                self._spot_unavailable = False
                return markets
            except Exception as spot_exc:
                if self.account_scope not in {"spot", "default", "usdm"}:
                    raise
                await self._handle_spot_fallback(spot_exc)
                try:
                    usdm_markets = await self._load_usdm_markets()
                    self._markets_cache = usdm_markets
                    return usdm_markets
                except Exception:
                    raise spot_exc
        usdm_markets = await self._load_usdm_markets()
        self._markets_cache = usdm_markets
        return usdm_markets

    def _to_binance_symbol(self, symbol: str) -> str:
        return symbol.split(":")[0].replace("/", "").upper()

    # ------------------------------------------------------------------
    # 权限检测与账户配置 (含 SAPI 与 PAPI 统一账户)
    # ------------------------------------------------------------------
    async def check_api_permissions(self) -> ApiPermissionsResult:
        if self.env == AccountEnvironment.LIVE:
            data = await self._binance_request(
                "spot",
                "GET",
                "/sapi/v1/account/apiRestrictions",
                signed=True,
            )
            can_read = bool(data.get("enableReading", False))
            can_trade = bool(
                data.get("enableSpotAndMarginTrading")
                or data.get("enableFutures")
                or data.get("enableMargin")
            )
            can_withdraw = bool(data.get("enableWithdrawals", False))
            return ApiPermissionsResult(
                read=can_read,
                trade=can_trade,
                withdraw=can_withdraw,
                ip_restricted=bool(data.get("ipRestrict", False)),
                raw=dict(data),
            )

        # Demo / Testnet 无 /sapi/v1/account/apiRestrictions，改用账户接口校验连通与交易权限
        if self.account_scope in {"usdm", "papi"} or self._is_spot_unavailable():
            data = await self._binance_request("usdm", "GET", "/fapi/v2/account", signed=True)
            can_trade = bool(data.get("canTrade", True))
        else:
            try:
                data = await self._binance_request("spot", "GET", "/api/v3/account", signed=True)
                can_trade = bool(data.get("canTrade", True))
            except Exception as spot_exc:
                # 部分地区 Spot 域名受限(451)时，回退校验 USD-M 合约账户接口
                await self._handle_spot_fallback(spot_exc)
                data = await self._binance_request("usdm", "GET", "/fapi/v2/account", signed=True)
                can_trade = bool(data.get("canTrade", True))
        return ApiPermissionsResult(
            read=True,
            trade=can_trade,
            withdraw=False,
            ip_restricted=False,
            raw=dict(data),
        )

    async def fetch_account_config(self) -> AccountConfigInfo:
        if self.use_papi:
            acct = await self._binance_request("papi", "GET", "/papi/v1/account", signed=True)
            dual = await self._binance_request(
                "papi", "GET", "/papi/v1/um/positionSide/dual", signed=True
            )
            pos_mode = (
                PositionMode.HEDGE if bool(dual.get("dualSidePosition")) else PositionMode.ONE_WAY
            )
            return AccountConfigInfo(
                exchange="binance",
                env=self.env,
                account_mode="portfolio_margin",
                position_mode=pos_mode,
                margin_mode=MarginMode.CROSS,
                raw=dict(acct),
            )

        if self.account_scope == "usdm":
            dual = await self._binance_request(
                "usdm", "GET", "/fapi/v1/positionSide/dual", signed=True
            )
            pos_mode = (
                PositionMode.HEDGE if bool(dual.get("dualSidePosition")) else PositionMode.ONE_WAY
            )
            return AccountConfigInfo(
                exchange="binance",
                env=self.env,
                account_mode="usdm_futures",
                position_mode=pos_mode,
                margin_mode=MarginMode.CROSS,
                raw=dict(dual),
            )

        return AccountConfigInfo(
            exchange="binance",
            env=self.env,
            account_mode=self.account_scope,
            position_mode=PositionMode.ONE_WAY,
            margin_mode=MarginMode.CROSS,
        )

    async def fetch_balance(self, account_type: str | None = None) -> dict[str, BalanceItem]:
        if not self.use_papi and account_type != "papi":
            balances: dict[str, BalanceItem] = {}
            spot_exc: Exception | None = None
            if not self._is_spot_unavailable():
                try:
                    balances = await super().fetch_balance(account_type)
                except Exception as exc:
                    spot_exc = exc
                    await self._handle_spot_fallback(exc)
            usdm_ok = False
            if self.account_scope in {"spot", "default"} and account_type in {None, "spot", "default"}:
                try:
                    f_rows = await self._binance_request("usdm", "GET", "/fapi/v2/balance", signed=True)
                    usdm_ok = True
                    if isinstance(f_rows, list):
                        for row in f_rows:
                            ccy = str(row.get("asset") or "").upper()
                            bal = _to_dec_req(row.get("balance"), ZERO)
                            avail = _to_dec_req(row.get("availableBalance"), bal)
                            upnl = _to_dec_req(row.get("crossUnPnl"), ZERO)
                            if not ccy or (bal <= ZERO and upnl == ZERO):
                                continue
                            used = max(ZERO, bal - avail)
                            eq = bal + upnl
                            existing = balances.get(ccy)
                            if existing is not None:
                                balances[ccy] = BalanceItem(
                                    currency=ccy,
                                    free=existing.free + avail,
                                    used=existing.used + used,
                                    total=existing.total + bal,
                                    equity=(existing.equity or existing.total) + eq,
                                    unrealized_pnl=existing.unrealized_pnl + upnl,
                                )
                            else:
                                balances[ccy] = BalanceItem(
                                    currency=ccy,
                                    free=avail,
                                    used=used,
                                    total=bal,
                                    equity=eq,
                                    unrealized_pnl=upnl,
                                )
                except Exception:
                    pass
            if spot_exc is not None and not usdm_ok:
                raise spot_exc
            return balances

        rows = await self._binance_request("papi", "GET", "/papi/v1/balance", signed=True)
        result: dict[str, BalanceItem] = {}
        for row in rows:
            ccy = str(row.get("asset") or "")
            if not ccy:
                continue
            free = _to_dec_req(row.get("crossMarginFree") or row.get("totalWalletBalance"))
            used = _to_dec_req(row.get("crossMarginLocked"))
            total = _to_dec_req(row.get("totalWalletBalance"), free + used)
            upnl = _to_dec_req(row.get("umUnrealizedPNL")) + _to_dec_req(row.get("cmUnrealizedPNL"))
            result[ccy] = BalanceItem(
                currency=ccy,
                free=free,
                used=used,
                total=total,
                equity=total + upnl,
                unrealized_pnl=upnl,
            )
        return result

    async def set_leverage(
        self,
        symbol: str,
        leverage: int,
        *,
        margin_mode: MarginMode | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _ = margin_mode
        if not self.use_papi and self.account_scope not in {"usdm", "coinm"}:
            return await super().set_leverage(
                symbol, leverage, margin_mode=margin_mode, params=params
            )

        line = "papi" if self.use_papi else self.account_scope
        path = (
            "/papi/v1/um/leverage"
            if self.use_papi
            else ("/dapi/v1/leverage" if self.account_scope == "coinm" else "/fapi/v1/leverage")
        )
        req_params: dict[str, Any] = {
            "symbol": self._to_binance_symbol(symbol),
            "leverage": leverage,
        }
        if params:
            req_params.update(params)
        res = await self._binance_request(line, "POST", path, params=req_params, signed=True)
        return dict(res) if isinstance(res, dict) else {"result": res}

    async def set_margin_mode(
        self,
        symbol: str,
        margin_mode: MarginMode,
        *,
        leverage: int | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _ = leverage
        if self.account_scope in {"usdm", "coinm"}:
            path = "/dapi/v1/marginType" if self.account_scope == "coinm" else "/fapi/v1/marginType"
            req_params: dict[str, Any] = {
                "symbol": self._to_binance_symbol(symbol),
                "marginType": "ISOLATED" if margin_mode == MarginMode.ISOLATED else "CROSSED",
            }
            if params:
                req_params.update(params)
            res = await self._binance_request(
                self.account_scope, "POST", path, params=req_params, signed=True
            )
            return dict(res) if isinstance(res, dict) else {"result": res}
        return await super().set_margin_mode(symbol, margin_mode, leverage=leverage, params=params)

    async def set_position_mode(
        self,
        mode: PositionMode,
        *,
        market_type: MarketType | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _ = market_type
        dual = "true" if mode == PositionMode.HEDGE else "false"
        line = "papi" if self.use_papi else "usdm"
        path = "/papi/v1/um/positionSide/dual" if self.use_papi else "/fapi/v1/positionSide/dual"
        req_params: dict[str, Any] = {"dualSidePosition": dual}
        if params:
            req_params.update(params)
        res = await self._binance_request(line, "POST", path, params=req_params, signed=True)
        return dict(res) if isinstance(res, dict) else {"dualSidePosition": dual}

    # ------------------------------------------------------------------
    # PAPI / EAPI 下单与持仓扩展
    # ------------------------------------------------------------------
    async def fetch_positions(self, symbols: list[str] | None = None) -> list[PositionItem]:
        if self.account_scope == "eapi":
            rows = await self._binance_request("eapi", "GET", "/eapi/v1/position", signed=True)
            items: list[PositionItem] = []
            for pos in rows:
                qty = _to_dec_req(pos.get("quantity"))
                if qty == ZERO:
                    continue
                sym = str(pos.get("symbol") or "")
                if symbols and sym not in symbols:
                    continue
                items.append(
                    PositionItem(
                        symbol=sym,
                        side="long" if str(pos.get("side") or "").upper() == "LONG" else "short",
                        contracts=abs(qty),
                        notional=abs(qty * _to_dec_req(pos.get("markValue"))),
                        entry_price=_to_dec_req(pos.get("entryPrice")),
                        mark_price=_to_dec_req(pos.get("markPrice")),
                        liquidation_price=None,
                        leverage=ONE,
                        margin_mode=MarginMode.CROSS,
                        unrealized_pnl=_to_dec_req(pos.get("unrealizedPNL")),
                        timestamp=utc_now(),
                    )
                )
            return items
        if self.account_scope in {"spot", "default"}:
            # Spot 默认账户同时同步 USD-M Futures 真实持仓，避免单一 Key 绑定漏掉永续仓位
            items: list[PositionItem] = []
            try:
                f_rows = await self._binance_request("usdm", "GET", "/fapi/v2/positionRisk", signed=True)
                for pos in f_rows if isinstance(f_rows, list) else []:
                    amt = _to_dec_req(pos.get("positionAmt"), ZERO)
                    if amt == ZERO:
                        continue
                    raw_sym = str(pos.get("symbol") or "")
                    sym = (
                        f"{raw_sym[:-4]}/USDT:USDT"
                        if raw_sym.endswith("USDT")
                        else (f"{raw_sym[:-4]}/USDC:USDC" if raw_sym.endswith("USDC") else raw_sym)
                    )
                    if symbols and sym not in symbols:
                        continue
                    pos_side = str(pos.get("positionSide") or "BOTH").upper()
                    resolved_side = (
                        pos_side.lower()
                        if pos_side in {"LONG", "SHORT"}
                        else ("long" if amt > ZERO else "short")
                    )
                    items.append(
                        PositionItem(
                            symbol=sym,
                            side=resolved_side,
                            contracts=abs(amt),
                            notional=abs(_to_dec_req(pos.get("notional"))),
                            entry_price=_to_dec_req(pos.get("entryPrice")),
                            mark_price=_to_dec_req(pos.get("markPrice")),
                            liquidation_price=_to_dec(pos.get("liquidationPrice")),
                            leverage=_to_dec_req(pos.get("leverage"), ONE),
                            margin_mode=(
                                MarginMode.ISOLATED
                                if str(pos.get("marginType") or "").lower() == "isolated"
                                else MarginMode.CROSS
                            ),
                            unrealized_pnl=_to_dec_req(pos.get("unRealizedProfit")),
                            margin=_to_dec_req(pos.get("isolatedMargin")),
                            timestamp=_to_dt(pos.get("updateTime")),
                        )
                    )
            except Exception:
                pass
            return items
        return await super().fetch_positions(symbols)

    async def fetch_all_open_orders(self, symbol: str | None = None) -> list[OrderInfo]:
        """聚合查询 Binance Spot 与 USD-M Futures 真实未成交挂单。"""
        orders: list[OrderInfo] = []
        spot_exc: Exception | None = None
        if not self._is_spot_unavailable():
            try:
                orders = await self.fetch_open_orders(symbol)
            except Exception as exc:
                spot_exc = exc
                await self._handle_spot_fallback(exc)
        seen_ids = {o.order_id for o in orders}
        usdm_ok = False
        if self.account_scope in {"spot", "default"}:
            try:
                params = {"symbol": self._to_binance_symbol(symbol)} if symbol else {}
                f_rows = await self._binance_request("usdm", "GET", "/fapi/v1/openOrders", params=params, signed=True)
                usdm_ok = True
                for row in f_rows if isinstance(f_rows, list) else []:
                    oid = str(row.get("orderId") or "")
                    if not oid or oid in seen_ids:
                        continue
                    seen_ids.add(oid)
                    raw_sym = str(row.get("symbol") or "")
                    sym = f"{raw_sym[:-4]}/USDT:USDT" if raw_sym.endswith("USDT") else raw_sym
                    orig_qty = _to_dec_req(row.get("origQty"), ZERO)
                    exec_qty = _to_dec_req(row.get("executedQty"), ZERO)
                    orders.append(
                        OrderInfo(
                            order_id=oid,
                            client_order_id=row.get("clientOrderId"),
                            symbol=sym,
                            side=OrderSide.SELL if str(row.get("side") or "").upper() == "SELL" else OrderSide.BUY,
                            order_type=str(row.get("type") or "limit").lower(),
                            status="open",
                            amount=orig_qty,
                            filled=exec_qty,
                            remaining=max(ZERO, orig_qty - exec_qty),
                            price=_to_dec(row.get("price")),
                            average_price=_to_dec(row.get("avgPrice")),
                            stop_price=_to_dec(row.get("stopPrice")),
                            created_at=_to_dt(row.get("time")),
                            updated_at=_to_dt(row.get("updateTime")),
                            reduce_only=bool(row.get("reduceOnly")),
                            raw=dict(row),
                        )
                    )
            except Exception:
                pass
        if spot_exc is not None and not usdm_ok:
            raise spot_exc
        return orders

    async def fetch_my_trades(
        self,
        symbol: str | None = None,
        *,
        since: datetime | None = None,
        limit: int = 50,
    ) -> list[Any]:
        spot_exc: Exception | None = None
        if not self._is_spot_unavailable():
            try:
                return await super().fetch_my_trades(symbol, since=since, limit=limit)
            except Exception as exc:
                spot_exc = exc
                await self._handle_spot_fallback(exc)
        if not symbol:
            return []
        try:
            from alphalynx_engine.exchanges.types import TradeFill

            params: dict[str, Any] = {
                "symbol": self._to_binance_symbol(symbol),
                "limit": max(1, min(limit, 1000)),
            }
            if since is not None:
                params["startTime"] = int(since.timestamp() * 1000)
            rows = await self._binance_request("usdm", "GET", "/fapi/v1/userTrades", params=params, signed=True)
            fills: list[TradeFill] = []
            for item in rows if isinstance(rows, list) else []:
                px = _to_dec_req(item.get("price"), ZERO)
                qty = _to_dec_req(item.get("qty"), ZERO)
                fills.append(
                    TradeFill(
                        trade_id=str(item.get("id") or ""),
                        order_id=str(item.get("orderId") or ""),
                        symbol=symbol,
                        side=OrderSide.SELL if str(item.get("side") or "").upper() == "SELL" else OrderSide.BUY,
                        price=px,
                        amount=qty,
                        cost=px * qty,
                        fee=_to_dec_req(item.get("commission"), ZERO),
                        fee_currency=item.get("commissionAsset"),
                        taker_or_maker="maker" if item.get("maker") else "taker",
                        timestamp=_to_dt(item.get("time")),
                        raw=dict(item),
                    )
                )
            return fills
        except Exception:
            if spot_exc is not None:
                raise spot_exc
            raise

    def _parse_direct_order(self, symbol: str, raw: dict[str, Any]) -> OrderInfo:
        now = utc_now()
        orig_qty = _to_dec_req(raw.get("origQty"))
        exec_qty = _to_dec_req(raw.get("executedQty"))
        return OrderInfo(
            order_id=str(raw.get("orderId") or ""),
            client_order_id=raw.get("clientOrderId"),
            symbol=symbol,
            side=OrderSide.SELL if str(raw.get("side") or "").upper() == "SELL" else OrderSide.BUY,
            order_type=str(raw.get("type") or "limit").lower(),
            status=str(raw.get("status") or "NEW").lower(),
            amount=orig_qty,
            filled=exec_qty,
            remaining=max(ZERO, orig_qty - exec_qty),
            price=_to_dec(raw.get("price")),
            average_price=_to_dec(raw.get("avgPrice")),
            stop_price=_to_dec(raw.get("stopPrice")),
            created_at=_to_dt(raw.get("time") or raw.get("updateTime")) if (raw.get("time") or raw.get("updateTime")) else now,
            updated_at=now,
            reduce_only=bool(raw.get("reduceOnly")),
            raw=dict(raw),
        )

    async def create_order(self, request: OrderRequest) -> OrderInfo:
        is_usdm_direct = self._spot_unavailable and ":" in request.symbol
        if not self.use_papi and self.account_scope != "eapi" and not is_usdm_direct:
            try:
                return await super().create_order(request)
            except Exception:
                if ":" not in request.symbol or self.account_scope not in {"spot", "default", "usdm"}:
                    raise

        market = await self._require_market(request.symbol)
        fmt_amount, fmt_price, fmt_trigger = validate_and_format_order(
            request,
            market,
            exchange="binance",
        )
        if self.account_scope == "eapi":
            line = "eapi"
            path = "/eapi/v1/order"
        elif self.use_papi:
            line = "papi"
            path = (
                "/papi/v1/cm/order"
                if market.market_type == MarketType.INVERSE_PERP
                else "/papi/v1/um/order"
            )
        else:
            line = "usdm"
            path = "/fapi/v1/order"

        ord_type = "LIMIT" if request.order_type == OrderTriggerType.LIMIT else "MARKET"
        if request.order_type == OrderTriggerType.STOP_LOSS:
            ord_type = "STOP" if fmt_price is not None else "STOP_MARKET"
        elif request.order_type == OrderTriggerType.TAKE_PROFIT:
            ord_type = "TAKE_PROFIT" if fmt_price is not None else "TAKE_PROFIT_MARKET"

        params: dict[str, Any] = {
            "symbol": market.exchange_symbol,
            "side": request.side.value.upper(),
            "type": ord_type,
            "quantity": str(fmt_amount),
        }
        if fmt_price is not None:
            params["price"] = str(fmt_price)
            params["timeInForce"] = "GTX" if request.post_only else request.time_in_force.value
        if fmt_trigger is not None:
            params["stopPrice"] = str(fmt_trigger)
        if request.reduce_only and line != "eapi" and market.market_type != MarketType.SPOT:
            params["reduceOnly"] = "true"
        if request.client_order_id:
            cid = (
                f"x-{self._broker_tag}-{request.client_order_id}"[:36]
                if self._broker_tag and not request.client_order_id.startswith("x-")
                else request.client_order_id
            )
            params["newClientOrderId" if line != "eapi" else "clientOrderId"] = cid

        raw = await self._binance_request(line, "POST", path, params=params, signed=True)
        parsed = self._parse_direct_order(request.symbol, raw if isinstance(raw, dict) else {})
        return OrderInfo(
            order_id=parsed.order_id,
            client_order_id=parsed.client_order_id,
            symbol=request.symbol,
            side=request.side,
            order_type=ord_type.lower(),
            status=parsed.status,
            amount=fmt_amount,
            filled=parsed.filled,
            remaining=max(ZERO, fmt_amount - parsed.filled),
            price=fmt_price,
            average_price=parsed.average_price,
            stop_price=fmt_trigger,
            created_at=parsed.created_at,
            updated_at=parsed.updated_at,
            post_only=request.post_only,
            reduce_only=request.reduce_only,
            raw=parsed.raw,
        )

    async def fetch_order(
        self,
        order_id: str,
        symbol: str,
        *,
        client_order_id: str | None = None,
    ) -> OrderInfo:
        if self._spot_unavailable and ":" in symbol:
            params: dict[str, Any] = {"symbol": self._to_binance_symbol(symbol), "orderId": order_id}
            if client_order_id:
                params["origClientOrderId"] = client_order_id
            raw = await self._binance_request("usdm", "GET", "/fapi/v1/order", params=params, signed=True)
            return self._parse_direct_order(symbol, raw if isinstance(raw, dict) else {})
        return await super().fetch_order(order_id, symbol, client_order_id=client_order_id)

    async def cancel_order(
        self,
        order_id: str,
        symbol: str,
        *,
        client_order_id: str | None = None,
    ) -> OrderInfo:
        if self._spot_unavailable and ":" in symbol:
            params: dict[str, Any] = {"symbol": self._to_binance_symbol(symbol), "orderId": order_id}
            if client_order_id:
                params["origClientOrderId"] = client_order_id
            raw = await self._binance_request("usdm", "DELETE", "/fapi/v1/order", params=params, signed=True)
            return self._parse_direct_order(symbol, raw if isinstance(raw, dict) else {})
        return await super().cancel_order(order_id, symbol, client_order_id=client_order_id)

    async def cancel_all(self, symbol: str | None = None) -> list[OrderInfo]:
        if symbol is None:
            return await super().cancel_all(None)

        norm_sym = self._to_binance_symbol(symbol)
        if self.use_papi:
            await self._binance_request(
                "papi",
                "DELETE",
                "/papi/v1/um/allOpenOrders",
                params={"symbol": norm_sym},
                signed=True,
            )
            return []
        if self.account_scope == "eapi":
            await self._binance_request(
                "eapi",
                "DELETE",
                "/eapi/v1/allOpenOrders",
                params={"symbol": norm_sym},
                signed=True,
            )
            return []
        return await super().cancel_all(symbol)

    # ------------------------------------------------------------------
    # Binance 欧式期权链与 Greeks (`/eapi/v1/exchangeInfo` + `/eapi/v1/mark`)
    # ------------------------------------------------------------------
    async def fetch_option_chain(
        self,
        underlying: str,
        *,
        expiry: str | None = None,
    ) -> list[OptionContractInfo]:
        norm_uly = underlying.strip().upper()
        if not norm_uly.endswith("USDT"):
            norm_uly = f"{norm_uly}USDT"

        info = await self._binance_request("eapi", "GET", "/eapi/v1/exchangeInfo", signed=False)
        marks = await self._binance_request("eapi", "GET", "/eapi/v1/mark", signed=False)
        mark_map: dict[str, dict[str, Any]] = {
            str(m.get("symbol")): m for m in marks if m.get("symbol")
        }

        contracts: list[OptionContractInfo] = []
        for sym_obj in info.get("optionSymbols") or []:
            if str(sym_obj.get("underlying") or "").upper() != norm_uly:
                continue
            sym = str(sym_obj.get("symbol") or "")
            exp_ms = int(sym_obj.get("expiryDate") or 0)
            exp_dt = from_utc_ms(exp_ms) if exp_ms > 0 else utc_now()
            if expiry and expiry not in exp_dt.strftime("%Y-%m-%d"):
                continue

            m_data = mark_map.get(sym, {})
            opt_side = "call" if str(sym_obj.get("side") or "CALL").upper() == "CALL" else "put"
            contracts.append(
                OptionContractInfo(
                    symbol=sym,
                    underlying=norm_uly,
                    strike=_to_dec_req(sym_obj.get("strikePrice"), ONE),
                    expiry=exp_dt,
                    option_type=opt_side,
                    mark_price=_to_dec(m_data.get("markPrice")),
                    bid=_to_dec(m_data.get("buyPrice")),
                    ask=_to_dec(m_data.get("sellPrice")),
                    open_interest=None,
                    greeks=OptionGreeks(
                        delta=_to_dec(m_data.get("delta")),
                        gamma=_to_dec(m_data.get("gamma")),
                        theta=_to_dec(m_data.get("theta")),
                        vega=_to_dec(m_data.get("vega")),
                        implied_volatility=_to_dec(m_data.get("markIV")),
                    ),
                    timestamp=utc_now(),
                )
            )
        return contracts

    async def fetch_unified_margin_snapshot(self) -> UnifiedMarginSnapshot:
        """获取 Binance PAPI 统一账户 / USD-M 合约实时保证金率与强平距离。"""
        if self.use_papi:
            acct = await self._binance_request("papi", "GET", "/papi/v1/account", signed=True)
            eq = _to_dec_req(acct.get("accountEquity"), ZERO)
            avail = _to_dec_req(acct.get("virtualMaxWithdrawAmount"), eq)
            init_m = _to_dec_req(acct.get("accountInitialMargin"), ZERO)
            maint_m = _to_dec_req(acct.get("accountMaintMargin"), ZERO)
            uni_mmr = _to_dec(acct.get("uniMMR"))
            mm_pct = ((maint_m / eq) * HUNDRED) if eq > ZERO else ZERO
            if uni_mmr is not None and uni_mmr > ZERO:
                liq_dist = max(ZERO, ((uni_mmr - ONE) / uni_mmr) * HUNDRED)
            elif eq > ZERO:
                liq_dist = max(ZERO, HUNDRED - mm_pct)
            else:
                liq_dist = None
            return UnifiedMarginSnapshot(
                exchange="binance",
                env=self.env,
                account_mode="portfolio_margin",
                portfolio_margin_enabled=True,
                total_equity_usdt=eq,
                available_margin_usdt=avail,
                initial_margin_usdt=init_m,
                maintenance_margin_usdt=maint_m,
                margin_ratio_pct=mm_pct.quantize(Decimal("0.0001")),
                liquidation_distance_pct=(
                    liq_dist.quantize(Decimal("0.0001")) if liq_dist is not None else None
                ),
                timestamp=_to_dt(acct.get("updateTime")),
                raw=dict(acct),
            )

        if self.account_scope == "usdm":
            acct = await self._binance_request("usdm", "GET", "/fapi/v2/account", signed=True)
            eq = _to_dec_req(acct.get("totalMarginBalance"), ZERO)
            avail = _to_dec_req(acct.get("availableBalance"), ZERO)
            init_m = _to_dec_req(acct.get("totalInitialMargin"), ZERO)
            maint_m = _to_dec_req(acct.get("totalMaintMargin"), ZERO)
            mm_pct = ((maint_m / eq) * HUNDRED) if eq > ZERO else ZERO
            liq_dist = max(ZERO, HUNDRED - mm_pct) if eq > ZERO else None
            return UnifiedMarginSnapshot(
                exchange="binance",
                env=self.env,
                account_mode="usdm_futures",
                portfolio_margin_enabled=False,
                total_equity_usdt=eq,
                available_margin_usdt=avail,
                initial_margin_usdt=init_m,
                maintenance_margin_usdt=maint_m,
                margin_ratio_pct=mm_pct.quantize(Decimal("0.0001")),
                liquidation_distance_pct=(
                    liq_dist.quantize(Decimal("0.0001")) if liq_dist is not None else None
                ),
                timestamp=_to_dt(acct.get("updateTime")),
                raw=dict(acct),
            )

        bals = await self.fetch_balance()
        usdt = bals.get("USDT")
        eq = usdt.equity if (usdt and usdt.equity is not None) else (usdt.total if usdt else ZERO)
        avail = usdt.free if usdt else ZERO
        return UnifiedMarginSnapshot(
            exchange="binance",
            env=self.env,
            account_mode="spot",
            portfolio_margin_enabled=False,
            total_equity_usdt=eq,
            available_margin_usdt=avail,
            initial_margin_usdt=ZERO,
            maintenance_margin_usdt=ZERO,
            margin_ratio_pct=ZERO,
            liquidation_distance_pct=None,
            timestamp=utc_now(),
            raw={},
        )

    async def fetch_all_wallet_balances(self) -> list[WalletBalanceItem]:
        """全钱包扫描：Spot / USD-M Futures / Funding Wallet。"""
        items: list[WalletBalanceItem] = []
        trading_bals = await self.fetch_balance()
        wallet_label = self.account_scope or "spot"
        for ccy, item in trading_bals.items():
            items.append(
                WalletBalanceItem(
                    wallet_type=wallet_label,
                    currency=ccy,
                    free=item.free,
                    used=item.used,
                    total=item.total,
                    usd_value=item.equity,
                    updated_at=item.timestamp,
                )
            )
        # 补充 Futures / Spot 交叉查询与资金账户（若环境支持）
        if self.account_scope != "usdm":
            try:
                f_rows = await self._binance_request("usdm", "GET", "/fapi/v2/balance", signed=True)
                for row in f_rows:
                    ccy = str(row.get("asset") or "").upper()
                    bal = _to_dec_req(row.get("balance"), ZERO)
                    avail = _to_dec_req(row.get("availableBalance"), bal)
                    if ccy and bal > ZERO:
                        items.append(
                            WalletBalanceItem(
                                wallet_type="usdm",
                                currency=ccy,
                                free=avail,
                                used=max(ZERO, bal - avail),
                                total=bal,
                                updated_at=utc_now(),
                            )
                        )
            except Exception:
                pass
        if self.env == AccountEnvironment.LIVE:
            try:
                fund_rows = await self._binance_request(
                    "spot", "POST", "/sapi/v1/asset/get-funding-asset", signed=True
                )
                for row in fund_rows:
                    ccy = str(row.get("asset") or "").upper()
                    free = _to_dec_req(row.get("free"), ZERO)
                    locked = _to_dec_req(row.get("locked") or row.get("freeze"), ZERO)
                    total = free + locked
                    if ccy and total > ZERO:
                        items.append(
                            WalletBalanceItem(
                                wallet_type="funding",
                                currency=ccy,
                                free=free,
                                used=locked,
                                total=total,
                                updated_at=utc_now(),
                            )
                        )
            except Exception:
                pass
        return items

    async def fetch_account_bills(
        self,
        *,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[AccountLedgerItem]:
        """拉取 Binance 合约收益/资金费流水 (/fapi/v1/income) 及实盘充提记录。"""
        items: list[AccountLedgerItem] = []
        params: dict[str, Any] = {"limit": max(1, min(limit, 1000))}
        if since is not None:
            params["startTime"] = int(since.timestamp() * 1000)
        income_type_map = {
            "FUNDING_FEE": "funding_fee",
            "REALIZED_PNL": "realized_pnl",
            "COMMISSION": "fee",
            "COMMISSION_REBATE": "rebate",
            "INSURANCE_CLEAR": "liquidation",
            "TRANSFER": "transfer",
        }
        try:
            rows = await self._binance_request(
                "usdm", "GET", "/fapi/v1/income", params=params, signed=True
            )
            for idx, row in enumerate(rows):
                tran_id = str(row.get("tranId") or row.get("time") or idx)
                raw_type = str(row.get("incomeType") or "").upper()
                bill_type = income_type_map.get(raw_type, raw_type.lower() or "other")
                raw_sym = str(row.get("symbol") or "")
                sym = f"{raw_sym[:-4]}/USDT:USDT" if raw_sym.endswith("USDT") else (raw_sym or None)
                items.append(
                    AccountLedgerItem(
                        bill_id=f"bn-{tran_id}-{raw_type}",
                        bill_type=bill_type,
                        currency=str(row.get("asset") or "USDT").upper(),
                        amount=_to_dec_req(row.get("income"), ZERO),
                        symbol=sym,
                        timestamp=_to_dt(row.get("time")),
                        raw=dict(row),
                    )
                )
        except Exception:
            pass
        return items

    async def close(self) -> None:
        if self._owns_http_client:
            await self._http_client.aclose()
        await super().close()
