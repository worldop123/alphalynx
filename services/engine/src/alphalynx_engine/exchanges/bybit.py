"""Bybit（API v5 统一交易账户 UTA）适配器：支持现货/永续/交割/期权及 Live/Demo/Testnet。"""

import hashlib
import hmac
import json
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx
from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.types import HUNDRED, ZERO, from_utc_ms, to_utc_ms, utc_now

from alphalynx_engine.exchanges.ccxt_adapter import CcxtAdapter, _to_dec, _to_dec_req
from alphalynx_engine.exchanges.exceptions import ExchangeAuthError, map_exchange_exception
from alphalynx_engine.exchanges.types import (
    ApiPermissionsResult,
    OptionContractInfo,
    OptionGreeks,
    UnifiedMarginSnapshot,
)


class BybitAdapter(CcxtAdapter):
    """Bybit V5 统一交易账户（UTA）适配器，覆盖 Demo Trading / Testnet 与原生期权/保证金查询。"""

    def __init__(
        self,
        *,
        env: AccountEnvironment | str = AccountEnvironment.DEMO,
        api_key: str | None = None,
        api_secret: str | None = None,
        recv_window_ms: int = 5000,
        http_client: httpx.AsyncClient | None = None,
        **kwargs: Any,
    ) -> None:
        norm_env = env if isinstance(env, AccountEnvironment) else AccountEnvironment(env.lower())
        if norm_env not in {
            AccountEnvironment.LIVE,
            AccountEnvironment.DEMO,
            AccountEnvironment.TESTNET,
        }:
            raise ValidationError("Bybit 仅支持 live / demo / testnet 环境")
        super().__init__(
            exchange="bybit",
            env=norm_env,
            api_key=api_key,
            api_secret=api_secret,
            **kwargs,
        )
        self._recv_window_ms = recv_window_ms
        self._owns_http_client = http_client is None
        self._http_client = http_client or httpx.AsyncClient(
            base_url=self._endpoint.rest_url,
            timeout=self._timeout_seconds,
        )

    def _sign_v5(
        self, ts_ms: str, payload_str: str
    ) -> str:
        if not self._api_key or not self._api_secret:
            raise ExchangeAuthError("缺少 Bybit API Key / Secret", exchange="bybit")
        raw = f"{ts_ms}{self._api_key}{self._recv_window_ms}{payload_str}"
        return hmac.new(
            self._api_secret.encode("utf-8"),
            raw.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    async def _bybit_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        signed: bool = True,
    ) -> dict[str, Any]:
        query_str = urlencode(params) if params else ""
        body_str = json.dumps(json_body, separators=(",", ":")) if json_body else ""
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if signed:
            if not self._api_key or not self._api_secret:
                raise ExchangeAuthError(
                    "Bybit 私有接口需要完整 API Key 与 Secret", exchange="bybit"
                )
            ts_ms = str(to_utc_ms(utc_now()))
            payload_str = body_str if method.upper() == "POST" else query_str
            headers["X-BAPI-API-KEY"] = self._api_key
            headers["X-BAPI-TIMESTAMP"] = ts_ms
            headers["X-BAPI-RECV-WINDOW"] = str(self._recv_window_ms)
            headers["X-BAPI-SIGN"] = self._sign_v5(ts_ms, payload_str)

        url = f"{path}?{query_str}" if query_str else path

        async def _call() -> dict[str, Any]:
            resp = await self._http_client.request(
                method=method.upper(),
                url=url,
                content=body_str if body_str else None,
                headers=headers,
            )
            if resp.status_code >= 400:
                raise map_exchange_exception(
                    RuntimeError(resp.text),
                    exchange="bybit",
                    raw_code=str(resp.status_code),
                    raw_message=resp.text,
                )
            data = resp.json()
            if int(data.get("retCode", 0)) != 0:
                msg = str(data.get("retMsg") or "Bybit 接口返回错误")
                raise map_exchange_exception(
                    RuntimeError(msg),
                    exchange="bybit",
                    raw_code=str(data.get("retCode")),
                    raw_message=msg,
                )
            return dict(data.get("result") or {})

        return await self._execute(f"bybit:{method}:{path}", _call)

    async def check_api_permissions(self) -> ApiPermissionsResult:
        res = await self._bybit_request("GET", "/v5/user/query-api", signed=True)
        perms = res.get("permissions") if isinstance(res, dict) else {}
        wallet_perms = (
            [str(x).lower() for x in (perms.get("Wallet") or [])]
            if isinstance(perms, dict)
            else []
        )
        trade_perms = (
            list(perms.get("Spot") or [])
            + list(perms.get("ContractTrade") or [])
            + list(perms.get("Derivatives") or [])
            + list(perms.get("Options") or [])
            if isinstance(perms, dict)
            else []
        )
        raw_ro = str(res.get("readOnly", "0"))
        read_only = bool(int(raw_ro)) if raw_ro.isdigit() else False
        ips = tuple(str(x) for x in (res.get("ips") or []) if str(x).strip())
        return ApiPermissionsResult(
            read=True,
            trade=(not read_only) and bool(trade_perms),
            withdraw=any("withdraw" in w for w in wallet_perms),
            ip_restricted=bool(ips),
            ips=ips,
            raw=res,
        )

    async def fetch_unified_margin_snapshot(self) -> UnifiedMarginSnapshot:
        """查询 Bybit V5 UTA 统一交易账户实时可用保证金与强平距离。"""
        res = await self._bybit_request(
            "GET",
            "/v5/account/wallet-balance",
            params={"accountType": "UNIFIED"},
            signed=True,
        )
        items = res.get("list") or []
        acct = items[0] if items else {}
        total_eq = _to_dec_req(acct.get("totalEquity"), ZERO)
        avail = _to_dec_req(acct.get("totalAvailableBalance"), ZERO)
        init_m = _to_dec_req(acct.get("totalInitialMargin"), ZERO)
        maint_m = _to_dec_req(acct.get("totalMaintenanceMargin"), ZERO)
        mm_rate_raw = _to_dec(acct.get("accountMMRate"))
        mm_pct = (
            (mm_rate_raw * HUNDRED)
            if mm_rate_raw is not None
            else ((maint_m / total_eq) * HUNDRED if total_eq > ZERO else ZERO)
        )
        liq_dist = max(ZERO, HUNDRED - mm_pct) if total_eq > ZERO else None
        return UnifiedMarginSnapshot(
            exchange="bybit",
            env=self.env,
            account_mode="unified_uta",
            portfolio_margin_enabled=(str(acct.get("accountType", "")).upper() == "UNIFIED"),
            total_equity_usdt=total_eq,
            available_margin_usdt=avail,
            initial_margin_usdt=init_m,
            maintenance_margin_usdt=maint_m,
            margin_ratio_pct=mm_pct.quantize(Decimal("0.0001")),
            liquidation_distance_pct=(
                liq_dist.quantize(Decimal("0.0001")) if liq_dist is not None else None
            ),
            timestamp=utc_now(),
            raw=dict(acct),
        )

    async def fetch_option_chain(
        self,
        underlying: str,
        *,
        expiry: str | None = None,
    ) -> list[OptionContractInfo]:
        base_coin = underlying.split("/")[0].split("-")[0].upper()
        res = await self._bybit_request(
            "GET",
            "/v5/market/tickers",
            params={"category": "option", "baseCoin": base_coin},
            signed=False,
        )
        rows = res.get("list") or []
        contracts: list[OptionContractInfo] = []
        for row in rows:
            sym = str(row.get("symbol") or "")
            if expiry and expiry not in sym:
                continue
            parts = sym.split("-")
            if len(parts) < 4:
                continue
            strike = _to_dec_req(parts[2], ZERO)
            opt_type = "call" if parts[3].upper() == "C" else "put"
            try:
                exp_dt = from_utc_ms(int(row.get("deliveryTime") or to_utc_ms(utc_now())))
            except Exception:
                exp_dt = utc_now()
            contracts.append(
                OptionContractInfo(
                    symbol=sym,
                    underlying=base_coin,
                    strike=strike,
                    expiry=exp_dt,
                    option_type=opt_type,
                    mark_price=_to_dec(row.get("markPrice")),
                    bid=_to_dec(row.get("bid1Price")),
                    ask=_to_dec(row.get("ask1Price")),
                    open_interest=_to_dec(row.get("openInterest")),
                    greeks=OptionGreeks(
                        delta=_to_dec(row.get("delta")),
                        gamma=_to_dec(row.get("gamma")),
                        theta=_to_dec(row.get("theta")),
                        vega=_to_dec(row.get("vega")),
                        implied_volatility=_to_dec(row.get("markIv")),
                    ),
                    timestamp=utc_now(),
                )
            )
        return contracts
