"""Hyperliquid 链上永续 DEX 适配器（仅接受 Agent/API Wallet 授权，严禁索取助记词/主私钥）。"""

from decimal import Decimal
from typing import Any

import httpx
from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.types import HUNDRED, ZERO, utc_now

from alphalynx_engine.exchanges.ccxt_adapter import CcxtAdapter, _to_dec_req
from alphalynx_engine.exchanges.exceptions import ExchangeAuthError, map_exchange_exception
from alphalynx_engine.exchanges.types import ApiPermissionsResult, UnifiedMarginSnapshot


def validate_hyperliquid_agent_credentials(
    *,
    wallet_address: str | None,
    agent_private_key: str | None,
) -> None:
    """安全红线校验：确认不使用主钱包助记词且仅传只交易 Agent/API Wallet 凭证。"""
    if agent_private_key:
        words = [w for w in agent_private_key.strip().split() if w]
        if len(words) >= 12:
            raise ValidationError(
                "安全红线拦截：Hyperliquid 严禁提交主钱包助记词，"
                "请仅使用交易所批准的独立只交易 Agent/API Wallet"
            )
    if wallet_address and not wallet_address.strip().startswith("0x"):
        raise ValidationError("Hyperliquid 主钱包地址必须为 0x 开头的公开地址")


class HyperliquidAdapter(CcxtAdapter):
    """Hyperliquid 链上永续 DEX 适配器（支持 Live 与 Testnet 及 Agent Wallet 授权校验）。"""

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
            raise ValidationError("Hyperliquid 仅支持 live 与 testnet 环境")
        validate_hyperliquid_agent_credentials(
            wallet_address=api_key,
            agent_private_key=api_secret,
        )
        super().__init__(
            exchange="hyperliquid",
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

    async def _post_info(self, payload: dict[str, Any]) -> Any:
        async def _call() -> Any:
            resp = await self._http_client.post("/info", json=payload)
            if resp.status_code >= 400:
                raise map_exchange_exception(
                    RuntimeError(resp.text),
                    exchange="hyperliquid",
                    raw_code=str(resp.status_code),
                    raw_message=resp.text,
                )
            return resp.json()

        return await self._execute(f"hyperliquid:info:{payload.get('type', 'unknown')}", _call)

    async def check_api_permissions(self) -> ApiPermissionsResult:
        """校验 Hyperliquid Agent Wallet 授权状态；协议层 Agent Wallet 天然不具备提现权限。"""
        validate_hyperliquid_agent_credentials(
            wallet_address=self._api_key,
            agent_private_key=self._api_secret,
        )
        if not self._api_key:
            raise ExchangeAuthError("缺少 Hyperliquid 钱包公开地址", exchange="hyperliquid")
        agents = await self._post_info({"type": "extraAgents", "user": self._api_key})
        agent_list = agents if isinstance(agents, list) else []
        state = await self._post_info({"type": "clearinghouseState", "user": self._api_key})
        has_clearinghouse = isinstance(state, dict) and "marginSummary" in state
        return ApiPermissionsResult(
            read=bool(has_clearinghouse or agent_list),
            trade=bool(self._api_secret),
            withdraw=False,  # Hyperliquid approveAgent 协议层禁止提现操作
            ip_restricted=False,
            raw={"extra_agents_count": len(agent_list), "has_state": has_clearinghouse},
        )

    async def fetch_unified_margin_snapshot(self) -> UnifiedMarginSnapshot:
        """查询 Hyperliquid clearinghouseState 全仓净值与强平缓冲距离。"""
        if not self._api_key:
            raise ExchangeAuthError("缺少 Hyperliquid 钱包地址", exchange="hyperliquid")
        state = await self._post_info({"type": "clearinghouseState", "user": self._api_key})
        margin_summary = (
            state.get("crossMarginSummary") or state.get("marginSummary") or {}
            if isinstance(state, dict)
            else {}
        )
        account_val = _to_dec_req(margin_summary.get("accountValue"), ZERO)
        total_margin_used = _to_dec_req(margin_summary.get("totalMarginUsed"), ZERO)
        withdrawable = _to_dec_req(
            state.get("withdrawable") if isinstance(state, dict) else ZERO, ZERO
        )
        maint_used = _to_dec_req(
            state.get("crossMaintenanceMarginUsed") if isinstance(state, dict) else ZERO, ZERO
        )
        mm_pct = ((maint_used / account_val) * HUNDRED) if account_val > ZERO else ZERO
        liq_dist = max(ZERO, HUNDRED - mm_pct) if account_val > ZERO else None
        return UnifiedMarginSnapshot(
            exchange="hyperliquid",
            env=self.env,
            account_mode="dex_cross_margin",
            portfolio_margin_enabled=False,
            total_equity_usdt=account_val,
            available_margin_usdt=withdrawable,
            initial_margin_usdt=total_margin_used,
            maintenance_margin_usdt=maint_used,
            margin_ratio_pct=mm_pct.quantize(Decimal("0.0001")),
            liquidation_distance_pct=(
                liq_dist.quantize(Decimal("0.0001")) if liq_dist is not None else None
            ),
            timestamp=utc_now(),
            raw=dict(state) if isinstance(state, dict) else {},
        )
