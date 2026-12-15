"""Bitget（API v2）适配器：支持现货 / 永续及 Live / Demo（paptrading: 1 请求头与 Simple Earn）。"""

import base64
import hashlib
import hmac
import json
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx
from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.types import HUNDRED, ZERO, to_utc_ms, utc_now

from alphalynx_engine.exchanges.ccxt_adapter import CcxtAdapter, _to_dec_req
from alphalynx_engine.exchanges.exceptions import ExchangeAuthError, map_exchange_exception
from alphalynx_engine.exchanges.types import ApiPermissionsResult, UnifiedMarginSnapshot


class BitgetAdapter(CcxtAdapter):
    """Bitget V2 适配器（自动处理模拟盘 paptrading: 1 请求头与独立模拟 WS 地址）。"""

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
            raise ValidationError("Bitget 仅支持 live 与 demo 模拟环境")
        super().__init__(
            exchange="bitget",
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

    def _sign_v2(self, ts_ms: str, method: str, request_path: str, body: str) -> str:
        if not self._api_secret:
            raise ExchangeAuthError("缺少 Bitget api_secret", exchange="bitget")
        prehash = f"{ts_ms}{method.upper()}{request_path}{body}"
        digest = hmac.new(
            self._api_secret.encode("utf-8"),
            prehash.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        return base64.b64encode(digest).decode("ascii")

    async def _bitget_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        signed: bool = True,
    ) -> Any:
        query_str = f"?{urlencode(params)}" if params else ""
        req_path = f"{path}{query_str}"
        body_str = json.dumps(json_body, separators=(",", ":")) if json_body else ""
        headers: dict[str, str] = {"Content-Type": "application/json", "locale": "zh-CN"}
        if self.env == AccountEnvironment.DEMO:
            headers["paptrading"] = "1"
        if signed:
            if not self._api_key or not self._api_secret or not self._passphrase:
                raise ExchangeAuthError(
                    "Bitget 私有接口需要完整 API Key / Secret / Passphrase",
                    exchange="bitget",
                )
            ts_ms = str(to_utc_ms(utc_now()))
            headers["ACCESS-KEY"] = self._api_key
            headers["ACCESS-TIMESTAMP"] = ts_ms
            headers["ACCESS-PASSPHRASE"] = self._passphrase
            headers["ACCESS-SIGN"] = self._sign_v2(ts_ms, method, req_path, body_str)

        async def _call() -> Any:
            resp = await self._http_client.request(
                method=method.upper(),
                url=req_path,
                content=body_str if body_str else None,
                headers=headers,
            )
            if resp.status_code >= 400:
                raise map_exchange_exception(
                    RuntimeError(resp.text),
                    exchange="bitget",
                    raw_code=str(resp.status_code),
                    raw_message=resp.text,
                )
            payload = resp.json()
            if str(payload.get("code", "00000")) != "00000":
                msg = str(payload.get("msg") or "Bitget 接口返回错误")
                raise map_exchange_exception(
                    RuntimeError(msg),
                    exchange="bitget",
                    raw_code=str(payload.get("code")),
                    raw_message=msg,
                )
            return payload.get("data")

        return await self._execute(f"bitget:{method}:{path}", _call)

    async def check_api_permissions(self) -> ApiPermissionsResult:
        data = await self._bitget_request("GET", "/api/v2/spot/account/info", signed=True)
        info = data if isinstance(data, dict) else {}
        auths = [str(a).lower() for a in (info.get("authorities") or [])]
        ips = tuple(str(x) for x in (info.get("ips") or []) if str(x).strip())
        return ApiPermissionsResult(
            read=True,
            trade=(
                "trade" in auths
                or "spot_trade" in auths
                or "futures_trade" in auths
                or not auths
            ),
            withdraw=("withdraw" in auths),
            ip_restricted=bool(ips),
            ips=ips,
            raw=dict(info),
        )

    async def fetch_unified_margin_snapshot(self) -> UnifiedMarginSnapshot:
        """查询 Bitget V2 合约/统一账户保证金状态。"""
        data = await self._bitget_request(
            "GET",
            "/api/v2/mix/account/accounts",
            params={"productType": "USDT-FUTURES"},
            signed=True,
        )
        rows = data if isinstance(data, list) else []
        acct = rows[0] if rows else {}
        eq = _to_dec_req(acct.get("accountEquity") or acct.get("usdtEquity"), ZERO)
        avail = _to_dec_req(acct.get("available") or acct.get("crossedMaxAvailable"), ZERO)
        locked = _to_dec_req(acct.get("locked"), ZERO)
        maint_rate = _to_dec_req(acct.get("crossedMarginRate"), ZERO) * HUNDRED
        liq_dist = max(ZERO, HUNDRED - maint_rate) if eq > ZERO else None
        return UnifiedMarginSnapshot(
            exchange="bitget",
            env=self.env,
            account_mode="cross_margin",
            portfolio_margin_enabled=False,
            total_equity_usdt=eq,
            available_margin_usdt=avail,
            initial_margin_usdt=locked,
            maintenance_margin_usdt=(eq * maint_rate / HUNDRED).quantize(Decimal("0.0001")),
            margin_ratio_pct=maint_rate.quantize(Decimal("0.0001")),
            liquidation_distance_pct=(
                liq_dist.quantize(Decimal("0.0001")) if liq_dist is not None else None
            ),
            timestamp=utc_now(),
            raw=dict(acct),
        )
