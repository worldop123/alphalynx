"""Deribit（API v2 JSON-RPC）专业期权与组合保证金（Portfolio Margin）适配器。"""

from decimal import Decimal
from typing import Any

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


class DeribitAdapter(CcxtAdapter):
    """Deribit V2 JSON-RPC 2.0 适配器（完整期权链 Greeks + Portfolio Margin + 组合模拟）。"""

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
            raise ValidationError("Deribit 仅支持 live 与 testnet 环境")
        super().__init__(
            exchange="deribit",
            env=norm_env,
            api_key=api_key,
            api_secret=api_secret,
            **kwargs,
        )
        self._access_token: str | None = None
        self._owns_http_client = http_client is None
        self._http_client = http_client or httpx.AsyncClient(
            base_url=self._endpoint.rest_url,
            timeout=self._timeout_seconds,
        )

    async def _rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        private: bool = False,
    ) -> Any:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if private:
            if not self._access_token:
                await self._authenticate_oauth()
            headers["Authorization"] = f"Bearer {self._access_token}"

        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}

        async def _call() -> Any:
            resp = await self._http_client.post("", json=payload, headers=headers)
            if resp.status_code >= 400:
                raise map_exchange_exception(
                    RuntimeError(resp.text),
                    exchange="deribit",
                    raw_code=str(resp.status_code),
                    raw_message=resp.text,
                )
            body = resp.json()
            if "error" in body and body["error"] is not None:
                err = body["error"]
                raise map_exchange_exception(
                    RuntimeError(str(err.get("message") or "Deribit JSON-RPC 错误")),
                    exchange="deribit",
                    raw_code=str(err.get("code")),
                    raw_message=str(err.get("message")),
                )
            return body.get("result")

        return await self._execute(f"deribit:{method}", _call)

    async def _authenticate_oauth(self) -> None:
        if not self._api_key or not self._api_secret:
            raise ExchangeAuthError(
                "Deribit 私有接口需要 client_id 与 client_secret", exchange="deribit"
            )
        res = await self._rpc(
            "public/auth",
            {
                "grant_type": "client_credentials",
                "client_id": self._api_key,
                "client_secret": self._api_secret,
            },
            private=False,
        )
        token = (res or {}).get("access_token") if isinstance(res, dict) else None
        if not token:
            raise ExchangeAuthError("Deribit OAuth 鉴权失败", exchange="deribit")
        self._access_token = str(token)

    async def check_api_permissions(self) -> ApiPermissionsResult:
        res = await self._rpc("public/auth", {
            "grant_type": "client_credentials",
            "client_id": self._api_key or "",
            "client_secret": self._api_secret or "",
        }, private=False)
        scope_str = str((res or {}).get("scope") or "").lower()
        return ApiPermissionsResult(
            read=("account:read" in scope_str or "read" in scope_str or bool(res)),
            trade=(
                "trade:read_write" in scope_str
                or "trade:write" in scope_str
                or "trade" in scope_str
            ),
            withdraw=("wallet:read_write" in scope_str or "withdraw" in scope_str),
            raw=dict(res or {}),
        )

    async def fetch_unified_margin_snapshot(
        self, currency: str = "BTC"
    ) -> UnifiedMarginSnapshot:
        """查询 Deribit Portfolio Margin（S:PM / X:PM）组合保证金与实时维持比例。"""
        res = await self._rpc(
            "private/get_account_summary",
            {"currency": currency.upper(), "extended": True},
            private=True,
        )
        acct = res if isinstance(res, dict) else {}
        eq = _to_dec_req(acct.get("equity") or acct.get("margin_balance"), ZERO)
        avail = _to_dec_req(acct.get("available_funds"), ZERO)
        init_m = _to_dec_req(acct.get("initial_margin"), ZERO)
        maint_m = _to_dec_req(acct.get("maintenance_margin"), ZERO)
        mm_pct = ((maint_m / eq) * HUNDRED) if eq > ZERO else ZERO
        liq_dist = max(ZERO, HUNDRED - mm_pct) if eq > ZERO else None
        acct_mode = (
            "portfolio_margin" if acct.get("portfolio_margining_enabled") else "standard_margin"
        )
        return UnifiedMarginSnapshot(
            exchange="deribit",
            env=self.env,
            account_mode=acct_mode,
            portfolio_margin_enabled=bool(acct.get("portfolio_margining_enabled", False)),
            total_equity_usdt=eq,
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

    async def simulate_portfolio_margin(
        self,
        *,
        currency: str = "BTC",
        simulated_positions: dict[str, Decimal],
        add_positions: bool = True,
    ) -> dict[str, Any]:
        """调用 Deribit private/simulate_portfolio 压力试算新腿对组合保证金的真实影响。"""
        res = await self._rpc(
            "private/simulate_portfolio",
            {
                "currency": currency.upper(),
                "add_positions": add_positions,
                "simulated_positions": {k: float(v) for k, v in simulated_positions.items()},
            },
            private=True,
        )
        return dict(res or {})

    async def fetch_option_chain(
        self,
        underlying: str,
        *,
        expiry: str | None = None,
    ) -> list[OptionContractInfo]:
        ccy = underlying.split("/")[0].split("-")[0].upper()
        summaries = await self._rpc(
            "public/get_book_summary_by_currency",
            {"currency": ccy, "kind": "option"},
            private=False,
        )
        contracts: list[OptionContractInfo] = []
        for row in summaries if isinstance(summaries, list) else []:
            name = str(row.get("instrument_name") or "")
            if expiry and expiry not in name:
                continue
            parts = name.split("-")
            if len(parts) < 4:
                continue
            strike = _to_dec_req(parts[2], ZERO)
            opt_type = "call" if parts[3].upper() == "C" else "put"
            greeks = row.get("greeks") if isinstance(row.get("greeks"), dict) else {}
            exp_dt = from_utc_ms(int(row.get("creation_timestamp") or 0))
            contracts.append(
                OptionContractInfo(
                    symbol=name,
                    underlying=ccy,
                    strike=strike,
                    expiry=exp_dt,
                    option_type=opt_type,
                    mark_price=_to_dec(row.get("mark_price")),
                    bid=_to_dec(row.get("bid_price")),
                    ask=_to_dec(row.get("ask_price")),
                    open_interest=_to_dec(row.get("open_interest")),
                    greeks=OptionGreeks(
                        delta=_to_dec(greeks.get("delta")),
                        gamma=_to_dec(greeks.get("gamma")),
                        theta=_to_dec(greeks.get("theta")),
                        vega=_to_dec(greeks.get("vega")),
                        implied_volatility=_to_dec(
                            row.get("mark_iv") or row.get("implied_volatility")
                        ),
                    ),
                    timestamp=utc_now(),
                )
            )
        return contracts
