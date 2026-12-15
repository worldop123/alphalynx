"""Gate.io（API v4）适配器：支持现货 / 永续与交割测试网 / 期权与手续费率探测。"""

import hashlib
import hmac
import json
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx
from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.types import HUNDRED, ZERO, from_utc_ms, utc_now

from alphalynx_engine.exchanges.ccxt_adapter import CcxtAdapter, _to_dec, _to_dec_req
from alphalynx_engine.exchanges.exceptions import ExchangeAuthError, map_exchange_exception
from alphalynx_engine.exchanges.types import (
    ApiPermissionsResult,
    OptionContractInfo,
    OptionGreeks,
    UnifiedMarginSnapshot,
)


class GateAdapter(CcxtAdapter):
    """Gate.io API v4 适配器（覆盖 Testnet 合约、期权链及个人费率探测）。"""

    def __init__(
        self,
        *,
        env: AccountEnvironment | str = AccountEnvironment.TESTNET,
        api_key: str | None = None,
        api_secret: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        **kwargs: Any,
    ) -> None:
        norm_env = env if isinstance(env, AccountEnvironment) else AccountEnvironment(env.lower())
        if norm_env not in {AccountEnvironment.LIVE, AccountEnvironment.TESTNET}:
            raise ValidationError("Gate.io 仅支持 live 与 testnet 环境")
        super().__init__(
            exchange="gate",
            env=norm_env,
            api_key=api_key,
            api_secret=api_secret,
            **kwargs,
        )
        self._owns_http_client = http_client is None
        self._http_client = http_client or httpx.AsyncClient(
            base_url=self._endpoint.rest_url,
            timeout=self._timeout_seconds,
        )

    def _sign_v4(
        self, method: str, full_path: str, query_str: str, body_str: str, ts_sec: str
    ) -> str:
        if not self._api_secret:
            raise ExchangeAuthError("缺少 Gate.io api_secret", exchange="gate")
        body_hash = hashlib.sha512(body_str.encode("utf-8")).hexdigest()
        payload = f"{method.upper()}\n{full_path}\n{query_str}\n{body_hash}\n{ts_sec}"
        return hmac.new(
            self._api_secret.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha512,
        ).hexdigest()

    async def _gate_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        signed: bool = True,
    ) -> Any:
        query_str = urlencode(params) if params else ""
        body_str = json.dumps(json_body, separators=(",", ":")) if json_body else ""
        full_path = f"/api/v4{path}"
        headers: dict[str, str] = {"Content-Type": "application/json", "Accept": "application/json"}
        if signed:
            if not self._api_key or not self._api_secret:
                raise ExchangeAuthError("Gate.io 私有接口需要 KEY 与 Secret", exchange="gate")
            ts_sec = str(int(utc_now().timestamp()))
            headers["KEY"] = self._api_key
            headers["Timestamp"] = ts_sec
            headers["SIGN"] = self._sign_v4(method, full_path, query_str, body_str, ts_sec)

        url = f"{path}?{query_str}" if query_str else path

        async def _call() -> Any:
            resp = await self._http_client.request(
                method=method.upper(),
                url=url,
                content=body_str if body_str else None,
                headers=headers,
            )
            if resp.status_code >= 400:
                raise map_exchange_exception(
                    RuntimeError(resp.text),
                    exchange="gate",
                    raw_code=str(resp.status_code),
                    raw_message=resp.text,
                )
            return resp.json()

        return await self._execute(f"gate:{method}:{path}", _call)

    async def check_api_permissions(self) -> ApiPermissionsResult:
        # Gate.io 通过 /wallet/fee 或合约账户校验连通；实盘若无法核实无提现则保守拦截
        res = await self._gate_request("GET", "/wallet/fee", signed=True)
        info = res if isinstance(res, dict) else {}
        if self.env == AccountEnvironment.TESTNET:
            return ApiPermissionsResult(
                read=True,
                trade=True,
                withdraw=False,
                raw=dict(info),
            )
        has_withdraw = bool(info.get("withdraw_enabled", True))
        return ApiPermissionsResult(
            read=True,
            trade=True,
            withdraw=has_withdraw,
            raw=dict(info),
        )

    async def fetch_unified_margin_snapshot(self) -> UnifiedMarginSnapshot:
        """查询 Gate.io Futures/Unified 账户保证金快照。"""
        res = await self._gate_request("GET", "/futures/usdt/accounts", signed=True)
        acct = res if isinstance(res, dict) else {}
        total = _to_dec_req(acct.get("total"), ZERO)
        avail = _to_dec_req(acct.get("available"), ZERO)
        init_m = _to_dec_req(acct.get("order_margin"), ZERO) + _to_dec_req(
            acct.get("position_margin"), ZERO
        )
        maint_m = _to_dec_req(acct.get("position_margin"), ZERO) * Decimal("0.5")
        mm_pct = ((maint_m / total) * HUNDRED) if total > ZERO else ZERO
        liq_dist = max(ZERO, HUNDRED - mm_pct) if total > ZERO else None
        return UnifiedMarginSnapshot(
            exchange="gate",
            env=self.env,
            account_mode="futures_cross" if not acct.get("in_dual_mode") else "futures_hedge",
            portfolio_margin_enabled=False,
            total_equity_usdt=total,
            available_margin_usdt=avail,
            initial_margin_usdt=init_m,
            maintenance_margin_usdt=maint_m.quantize(Decimal("0.0001")),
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
        uly = underlying.split("/")[0].upper()
        if "_" not in uly:
            uly = f"{uly}_USDT"
        rows = await self._gate_request(
            "GET",
            "/options/contracts",
            params={"underlying": uly},
            signed=False,
        )
        contracts: list[OptionContractInfo] = []
        for row in rows if isinstance(rows, list) else []:
            name = str(row.get("name") or "")
            if expiry and expiry not in name:
                continue
            exp_dt = from_utc_ms(int(row.get("expiration_time", 0)) * 1000)
            contracts.append(
                OptionContractInfo(
                    symbol=name,
                    underlying=uly.split("_")[0],
                    strike=_to_dec_req(row.get("strike_price"), ZERO),
                    expiry=exp_dt,
                    option_type="call" if bool(row.get("is_call")) else "put",
                    mark_price=_to_dec(row.get("mark_price")),
                    bid=None,
                    ask=None,
                    open_interest=_to_dec(row.get("position_limit")),
                    greeks=OptionGreeks(
                        delta=None,
                        gamma=None,
                        theta=None,
                        vega=None,
                        implied_volatility=None,
                    ),
                    timestamp=utc_now(),
                )
            )
        return contracts
