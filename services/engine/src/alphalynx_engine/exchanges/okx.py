"""OKX (API v5 统一账户) 交易所适配器。

补充并覆盖 CCXT 对 OKX 统一账户配置、权限检测、双向持仓、改单/批量撤单、
期权链与 Greeks (`/api/v5/public/opt-summary`) 以及模拟盘请求头 (`x-simulated-trading: 1`) 的支持。
"""

import asyncio
import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx
from alphalynx_shared.enums import AccountEnvironment, MarketType, OrderSide
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.types import HUNDRED, ONE, ZERO, from_utc_ms, utc_now

from alphalynx_engine.exchanges.ccxt_adapter import CcxtAdapter, _to_dec, _to_dec_req, _to_dt
from alphalynx_engine.exchanges.exceptions import (
    ExchangeAuthError,
    map_exchange_exception,
)
from alphalynx_engine.exchanges.precision import validate_and_format_order
from alphalynx_engine.exchanges.types import (
    AccountConfigInfo,
    AccountLedgerItem,
    ApiPermissionsResult,
    MarginMode,
    OptionContractInfo,
    OptionGreeks,
    OrderInfo,
    OrderRequest,
    OrderTriggerType,
    PositionMode,
    TradeFill,
    UnifiedMarginSnapshot,
    WalletBalanceItem,
)

_OKX_ACCT_LEVEL_MAP = {
    "1": "simple",
    "2": "single_currency_margin",
    "3": "multi_currency_margin",
    "4": "portfolio_margin",
}


class OkxAdapter(CcxtAdapter):
    """OKX V5 统一账户适配器（支持 live 与 demo 模拟盘）。"""

    def __init__(
        self,
        *,
        env: AccountEnvironment | str = AccountEnvironment.DEMO,
        api_key: str | None = None,
        api_secret: str | None = None,
        passphrase: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        **kwargs: Any,
    ) -> None:
        norm_env = env if isinstance(env, AccountEnvironment) else AccountEnvironment(env.lower())
        if norm_env not in {AccountEnvironment.LIVE, AccountEnvironment.DEMO}:
            raise ValidationError("OKX 仅支持 live 与 demo 模拟环境，请使用 demo")
        super().__init__(
            exchange="okx",
            env=norm_env,
            api_key=api_key,
            api_secret=api_secret,
            passphrase=passphrase,
            **kwargs,
        )
        self._owns_http_client = http_client is None
        self._http_client = http_client or httpx.AsyncClient(
            base_url=self._endpoint.rest_url,
            timeout=self._timeout_seconds,
        )

    def _okx_timestamp(self) -> str:
        return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def _sign_okx(self, timestamp: str, method: str, request_path: str, body: str) -> str:
        if not self._api_secret:
            raise ExchangeAuthError("缺少 OKX api_secret，无法生成签名", exchange="okx")
        prehash = f"{timestamp}{method.upper()}{request_path}{body}"
        digest = hmac.new(
            self._api_secret.encode("utf-8"),
            prehash.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        return base64.b64encode(digest).decode("ascii")

    async def _okx_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | list[dict[str, Any]] | None = None,
        signed: bool = True,
    ) -> Any:
        query_str = f"?{urlencode(params)}" if params else ""
        request_path = f"{path}{query_str}"
        body_str = json.dumps(json_body, separators=(",", ":")) if json_body is not None else ""
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.env == AccountEnvironment.DEMO:
            headers["x-simulated-trading"] = "1"

        if signed:
            if not self._api_key or not self._passphrase:
                raise ExchangeAuthError(
                    "OKX 私有接口需要完整 API Key、Secret 与 Passphrase",
                    exchange="okx",
                )
            ts = self._okx_timestamp()
            headers["OK-ACCESS-KEY"] = self._api_key
            headers["OK-ACCESS-TIMESTAMP"] = ts
            headers["OK-ACCESS-PASSPHRASE"] = self._passphrase
            headers["OK-ACCESS-SIGN"] = self._sign_okx(ts, method, request_path, body_str)

        async def _call() -> Any:
            resp = await self._http_client.request(
                method=method.upper(),
                url=request_path,
                content=body_str if body_str else None,
                headers=headers,
            )
            if resp.status_code >= 400:
                raise map_exchange_exception(
                    RuntimeError(resp.text),
                    exchange="okx",
                    raw_code=str(resp.status_code),
                    raw_message=resp.text,
                )
            payload = resp.json()
            code = str(payload.get("code", "0"))
            if code != "0":
                msg = str(payload.get("msg") or "OKX 接口返回错误")
                data = payload.get("data")
                if isinstance(data, list) and data and isinstance(data[0], dict):
                    sub_code = str(data[0].get("sCode") or code)
                    sub_msg = str(data[0].get("sMsg") or msg)
                    raise map_exchange_exception(
                        RuntimeError(sub_msg),
                        exchange="okx",
                        raw_code=sub_code,
                        raw_message=sub_msg,
                    )
                raise map_exchange_exception(
                    RuntimeError(msg),
                    exchange="okx",
                    raw_code=code,
                    raw_message=msg,
                )
            return payload.get("data") or []

        return await self._execute(f"okx:{method}:{path}", _call)

    async def _resolve_inst_id(self, symbol: str) -> str:
        """将统一交易对（如 BTC/USDT:USDT 或期权/交割合约）映射为 OKX instId。"""
        if symbol in self._markets_cache:
            return self._markets_cache[symbol].exchange_symbol
        if "/" not in symbol and "-" in symbol:
            parts = symbol.split("-")
            if len(parts) == 4 and parts[3] in {"C", "P"}:
                return f"{parts[0]}-USD-{parts[1]}-{parts[2]}-{parts[3]}"
            return symbol
        markets = await self.load_markets()
        if symbol in markets:
            return markets[symbol].exchange_symbol
        if ":" in symbol and "-" in symbol.split(":", 1)[1]:
            # 期权或交割合约如 BTC/USD:BTC-261225-90000-C -> BTC-USD-261225-90000-C
            base_part = symbol.split(":", 1)[0].replace("/", "-")
            tail = symbol.split(":", 1)[1]
            if "-" in tail:
                _, rest = tail.split("-", 1)
                return f"{base_part}-{rest}"
        base_part = symbol.split(":")[0].replace("/", "-")
        return f"{base_part}-SWAP" if ":" in symbol else base_part

    # ------------------------------------------------------------------
    # OKX 原生账户与权限接口
    # ------------------------------------------------------------------
    async def fetch_account_config(self) -> AccountConfigInfo:
        rows = await self._okx_request("GET", "/api/v5/account/config", signed=True)
        cfg = rows[0] if rows else {}
        acct_lv = str(cfg.get("acctLv") or "2")
        pos_mode_raw = str(cfg.get("posMode") or "net_mode")
        iso_mode = str(cfg.get("ctIsoMode") or "automatic")
        margin_mode = MarginMode.ISOLATED if iso_mode == "isolated" else MarginMode.CROSS
        return AccountConfigInfo(
            exchange="okx",
            env=self.env,
            account_mode=_OKX_ACCT_LEVEL_MAP.get(acct_lv, f"acct_lv_{acct_lv}"),
            position_mode=(
                PositionMode.HEDGE if pos_mode_raw == "long_short_mode" else PositionMode.ONE_WAY
            ),
            margin_mode=margin_mode,
            raw=dict(cfg),
        )

    async def check_api_permissions(self) -> ApiPermissionsResult:
        rows = await self._okx_request("GET", "/api/v5/account/config", signed=True)
        cfg = rows[0] if rows else {}
        perm_tokens = {
            token.strip().lower()
            for token in str(cfg.get("perm") or "").split(",")
            if token.strip()
        }
        ip_raw = str(cfg.get("ip") or "").strip()
        ips = tuple(item.strip() for item in ip_raw.split(",") if item.strip())
        return ApiPermissionsResult(
            read=("read_only" in perm_tokens or "trade" in perm_tokens or bool(cfg.get("uid"))),
            trade=("trade" in perm_tokens),
            withdraw=("withdraw" in perm_tokens),
            ip_restricted=bool(ips),
            ips=ips,
            raw=dict(cfg),
        )

    async def set_position_mode(
        self,
        mode: PositionMode,
        *,
        market_type: MarketType | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _ = market_type
        pos_mode = "long_short_mode" if mode == PositionMode.HEDGE else "net_mode"
        body = {"posMode": pos_mode}
        if params:
            body.update(params)
        rows = await self._okx_request(
            "POST",
            "/api/v5/account/set-position-mode",
            json_body=body,
            signed=True,
        )
        return rows[0] if rows else {"posMode": pos_mode}

    async def set_leverage(
        self,
        symbol: str,
        leverage: int,
        *,
        margin_mode: MarginMode | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        inst_id = await self._resolve_inst_id(symbol)
        body: dict[str, Any] = {
            "instId": inst_id,
            "lever": str(leverage),
            "mgnMode": (margin_mode or MarginMode.CROSS).value,
        }
        if params:
            body.update(params)
        rows = await self._okx_request(
            "POST",
            "/api/v5/account/set-leverage",
            json_body=body,
            signed=True,
        )
        return rows[0] if rows else body

    # ------------------------------------------------------------------
    # OKX 原生改单与批量撤单
    # ------------------------------------------------------------------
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
        _ = stop_price
        market = await self._require_market(symbol)
        probe_req = OrderRequest(
            symbol=symbol,
            side=OrderSide.BUY,
            order_type=OrderTriggerType.LIMIT,
            amount=amount if amount is not None else market.min_amount,
            price=price,
        )
        fmt_amount, fmt_price, _ = validate_and_format_order(
            probe_req,
            market,
            exchange="okx",
        )
        body: dict[str, Any] = {"instId": market.exchange_symbol, "ordId": order_id}
        if client_order_id:
            body["clOrdId"] = client_order_id
        if amount is not None:
            body["newSz"] = str(fmt_amount)
        if fmt_price is not None:
            body["newPx"] = str(fmt_price)

        rows = await self._okx_request(
            "POST",
            "/api/v5/trade/amend-order",
            json_body=body,
            signed=True,
        )
        row = rows[0] if rows else {}
        now = utc_now()
        return OrderInfo(
            order_id=str(row.get("ordId") or order_id),
            client_order_id=row.get("clOrdId") or client_order_id,
            symbol=symbol,
            side=OrderSide.BUY,
            order_type="limit",
            status="open",
            amount=fmt_amount if amount is not None else ZERO,
            filled=ZERO,
            remaining=fmt_amount if amount is not None else ZERO,
            price=fmt_price,
            average_price=None,
            stop_price=None,
            created_at=now,
            updated_at=now,
            raw=dict(row),
        )

    async def cancel_all(self, symbol: str | None = None) -> list[OrderInfo]:
        open_orders = await self.fetch_open_orders(symbol)
        if not open_orders:
            return []

        cancelled: list[OrderInfo] = []
        batch_payload: list[dict[str, Any]] = []
        for order in open_orders:
            inst_id = await self._resolve_inst_id(order.symbol)
            batch_payload.append({"instId": inst_id, "ordId": order.order_id})

        for idx in range(0, len(batch_payload), 20):
            chunk = batch_payload[idx : idx + 20]
            rows = await self._okx_request(
                "POST",
                "/api/v5/trade/cancel-batch-orders",
                json_body=chunk,
                signed=True,
            )
            now = utc_now()
            for idx_item, row in enumerate(rows):
                orig = open_orders[idx + idx_item]
                cancelled.append(
                    OrderInfo(
                        order_id=str(row.get("ordId") or orig.order_id),
                        client_order_id=row.get("clOrdId") or orig.client_order_id,
                        symbol=orig.symbol,
                        side=orig.side,
                        order_type=orig.order_type,
                        status="canceled",
                        amount=orig.amount,
                        filled=orig.filled,
                        remaining=orig.remaining,
                        price=orig.price,
                        average_price=orig.average_price,
                        stop_price=orig.stop_price,
                        created_at=orig.created_at,
                        updated_at=now,
                        raw=dict(row),
                    )
                )
        return cancelled

    # ------------------------------------------------------------------
    # OKX 原生期权链与 Greeks
    # ------------------------------------------------------------------
    async def fetch_option_chain(
        self,
        underlying: str,
        *,
        expiry: str | None = None,
    ) -> list[OptionContractInfo]:
        uly = underlying.strip().upper()
        if "-" not in uly:
            uly = f"{uly}-USD"

        instruments = await self._okx_request(
            "GET",
            "/api/v5/public/instruments",
            params={"instType": "OPTION", "uly": uly},
            signed=False,
        )
        summaries = await self._okx_request(
            "GET",
            "/api/v5/public/opt-summary",
            params={"uly": uly},
            signed=False,
        )
        summary_by_id: dict[str, dict[str, Any]] = {
            str(item.get("instId")): item for item in summaries if item.get("instId")
        }

        contracts: list[OptionContractInfo] = []
        for inst in instruments:
            inst_id = str(inst.get("instId") or "")
            exp_dt = (
                from_utc_ms(int(inst.get("expTime") or 0)) if inst.get("expTime") else utc_now()
            )
            if expiry and expiry not in exp_dt.strftime("%Y-%m-%d"):
                continue
            greeks_raw = summary_by_id.get(inst_id, {})
            opt_type = "call" if str(inst.get("optType") or "C").upper() == "C" else "put"
            contracts.append(
                OptionContractInfo(
                    symbol=inst_id,
                    underlying=uly,
                    strike=_to_dec_req(inst.get("stk"), ONE),
                    expiry=exp_dt,
                    option_type=opt_type,
                    mark_price=_to_dec(greeks_raw.get("markPx")),
                    bid=_to_dec(greeks_raw.get("bidPx")),
                    ask=_to_dec(greeks_raw.get("askPx")),
                    open_interest=_to_dec(greeks_raw.get("oi")),
                    greeks=OptionGreeks(
                        delta=_to_dec(greeks_raw.get("delta")),
                        gamma=_to_dec(greeks_raw.get("gamma")),
                        theta=_to_dec(greeks_raw.get("theta")),
                        vega=_to_dec(greeks_raw.get("vega")),
                        implied_volatility=_to_dec(greeks_raw.get("markVol")),
                    ),
                    timestamp=_to_dt(greeks_raw.get("ts")),
                )
            )
        return contracts

    async def fetch_unified_margin_snapshot(self) -> UnifiedMarginSnapshot:
        """获取 OKX 统一账户保证金比率、维持保证金与预估强平距离。"""
        rows = await self._okx_request("GET", "/api/v5/account/balance", signed=True)
        row = rows[0] if rows else {}
        acct_cfg = await self.fetch_account_config()
        eq = _to_dec_req(row.get("totalEq"), ZERO)
        avail = _to_dec_req(row.get("availEq") or row.get("adjEq"), ZERO)
        init_m = _to_dec_req(row.get("imr"), ZERO)
        maint_m = _to_dec_req(row.get("mmr"), ZERO)
        raw_ratio = _to_dec(row.get("mgnRatio"))
        mm_pct = ((maint_m / eq) * HUNDRED) if eq > ZERO else ZERO
        if raw_ratio is not None and raw_ratio > ZERO:
            liq_dist = max(ZERO, ((raw_ratio - ONE) / raw_ratio) * HUNDRED)
        elif eq > ZERO:
            liq_dist = max(ZERO, HUNDRED - mm_pct)
        else:
            liq_dist = None
        return UnifiedMarginSnapshot(
            exchange="okx",
            env=self.env,
            account_mode=acct_cfg.account_mode,
            portfolio_margin_enabled=(acct_cfg.account_mode == "portfolio_margin"),
            total_equity_usdt=eq,
            available_margin_usdt=avail,
            initial_margin_usdt=init_m,
            maintenance_margin_usdt=maint_m,
            margin_ratio_pct=mm_pct.quantize(Decimal("0.0001")),
            liquidation_distance_pct=(
                liq_dist.quantize(Decimal("0.0001")) if liq_dist is not None else None
            ),
            timestamp=_to_dt(row.get("uTime")),
            raw=dict(row),
        )

    async def fetch_all_wallet_balances(self) -> list[WalletBalanceItem]:
        """全钱包扫描：统一交易账户 + 资金账户 (/asset/balances) + 简单赚币。"""
        items: list[WalletBalanceItem] = []
        trading_bals = await self.fetch_balance()
        for ccy, item in trading_bals.items():
            items.append(
                WalletBalanceItem(
                    wallet_type="trading",
                    currency=ccy,
                    free=item.free,
                    used=item.used,
                    total=item.total,
                    usd_value=item.equity,
                    updated_at=item.timestamp,
                )
            )
        try:
            funding_rows = await self._okx_request("GET", "/api/v5/asset/balances", signed=True)
            for row in funding_rows:
                ccy = str(row.get("ccy") or "").upper()
                bal = _to_dec_req(row.get("bal"), ZERO)
                avail = _to_dec_req(row.get("availBal"), bal)
                frozen = _to_dec_req(row.get("frozenBal"), max(ZERO, bal - avail))
                if ccy and bal > ZERO:
                    items.append(
                        WalletBalanceItem(
                            wallet_type="funding",
                            currency=ccy,
                            free=avail,
                            used=frozen,
                            total=bal,
                            updated_at=utc_now(),
                        )
                    )
        except Exception:
            pass
        return items

    async def fetch_all_open_orders(self, symbol: str | None = None) -> list[OrderInfo]:
        """同时拉取普通挂单 + OKX 策略/条件/止盈止损挂单 (`orders-algo-pending`)。"""
        regular = await self.fetch_open_orders(symbol)
        seen_ids = {o.order_id for o in regular}
        inst_id = await self._resolve_inst_id(symbol) if symbol else None
        for ord_type in ("conditional", "oco", "trigger", "move_order_stop"):
            params: dict[str, Any] = {"ordType": ord_type}
            if inst_id:
                params["instId"] = inst_id
            try:
                rows = await self._okx_request(
                    "GET", "/api/v5/trade/orders-algo-pending", params=params, signed=True
                )
            except Exception:
                continue
            for row in rows:
                aid = str(row.get("algoId") or "")
                if not aid or aid in seen_ids:
                    continue
                seen_ids.add(aid)
                raw_inst = str(row.get("instId") or "")
                sym_val = symbol or (
                    f"{raw_inst[:-5].replace('-', '/')}:USDT"
                    if raw_inst.endswith("-SWAP")
                    else raw_inst.replace("-", "/")
                )
                side_raw = str(row.get("side") or "buy").lower()
                side_val = OrderSide.SELL if side_raw == "sell" else OrderSide.BUY
                sz_d = _to_dec_req(row.get("sz"), ZERO)
                trig_d = _to_dec(
                    row.get("tpTriggerPx") or row.get("slTriggerPx") or row.get("triggerPx")
                )
                px_d = _to_dec(row.get("tpOrdPx") or row.get("slOrdPx") or row.get("ordPx"))
                ts_dt = _to_dt(row.get("uTime") or row.get("cTime"))
                regular.append(
                    OrderInfo(
                        order_id=aid,
                        client_order_id=row.get("algoClOrdId") or None,
                        symbol=sym_val,
                        side=side_val,
                        order_type=str(row.get("ordType") or ord_type).lower(),
                        status="open",
                        amount=sz_d,
                        filled=ZERO,
                        remaining=sz_d,
                        price=px_d,
                        average_price=None,
                        stop_price=trig_d,
                        created_at=ts_dt,
                        updated_at=ts_dt,
                        reduce_only=bool(row.get("reduceOnly")),
                        raw={**dict(row), "is_algo": True},
                    )
                )
        return regular

    async def fetch_my_trades(
        self,
        symbol: str | None = None,
        *,
        since: datetime | None = None,
        limit: int = 50,
    ) -> list[TradeFill]:
        """覆盖 CCXT 默认仅查 SPOT 的行为：无 symbol 时并查 SWAP + SPOT 真实成交明细。"""
        if symbol is not None:
            return await super().fetch_my_trades(symbol, since=since, limit=limit)
        since_ms = int(since.timestamp() * 1000) if since is not None else None

        async def _fetch_inst(inst_type: str) -> list[dict[str, Any]]:
            return await self._execute(
                "fetch_my_trades",
                lambda: self._client.fetch_my_trades(None, since_ms, limit, {"instType": inst_type}),
            )

        batches = await asyncio.gather(
            _fetch_inst("SWAP"),
            _fetch_inst("SPOT"),
            return_exceptions=True,
        )
        merged: list[TradeFill] = []
        seen_ids: set[str] = set()
        for batch in batches:
            if not isinstance(batch, list):
                continue
            for item in batch:
                if not isinstance(item, dict):
                    continue
                fill = self._parse_trade_fill(item)
                dedup_k = fill.trade_id or f"{fill.order_id}:{fill.timestamp.isoformat()}:{fill.amount}"
                if dedup_k in seen_ids:
                    continue
                seen_ids.add(dedup_k)
                merged.append(fill)
        merged.sort(key=lambda x: x.timestamp, reverse=True)
        return merged[:limit] if len(merged) > limit else merged

    async def fetch_account_bills(
        self,
        *,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[AccountLedgerItem]:
        """拉取 OKX 账单流水（资金费、强平清算、ADL、交割、返佣、充提划转）。"""
        params: dict[str, Any] = {"limit": str(max(1, min(limit, 100)))}
        if since is not None:
            params["begin"] = str(int(since.timestamp() * 1000))
        rows = await self._okx_request("GET", "/api/v5/account/bills", params=params, signed=True)
        type_map = {
            "8": "funding_fee",
            "1": "transfer",
            "2": "trade",
            "3": "settlement",
            "4": "liquidation",
            "5": "liquidation",
            "6": "liquidation",
            "7": "fee",
            "14": "adl",
            "15": "adl",
            "20": "rebate",
        }
        items: list[AccountLedgerItem] = []
        for row in rows:
            bill_id = str(row.get("billId") or "")
            if not bill_id:
                continue
            raw_type = str(row.get("type") or "")
            bill_type = type_map.get(raw_type, f"okx_type_{raw_type}" if raw_type else "other")
            pnl_d = _to_dec_req(row.get("pnl"), ZERO)
            fee_d = _to_dec_req(row.get("fee"), ZERO)
            bal_chg = _to_dec_req(row.get("balChg"), ZERO)
            amt = bal_chg if bal_chg != ZERO else (pnl_d + fee_d)
            inst_id = str(row.get("instId") or "")
            sym = (
                f"{inst_id[:-5].replace('-', '/')}:USDT"
                if inst_id.endswith("-SWAP")
                else (inst_id.replace("-", "/") if inst_id else None)
            )
            items.append(
                AccountLedgerItem(
                    bill_id=bill_id,
                    bill_type=bill_type,
                    currency=str(row.get("ccy") or "USDT").upper(),
                    amount=amt,
                    symbol=sym,
                    order_id=str(row.get("ordId")) if row.get("ordId") else None,
                    timestamp=_to_dt(row.get("ts")),
                    raw=dict(row),
                )
            )
        return items

    async def close(self) -> None:
        if self._owns_http_client:
            await self._http_client.aclose()
        await super().close()
