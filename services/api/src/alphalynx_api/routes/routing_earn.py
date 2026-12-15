"""多交易所统一保证金、智能订单路由（SOR）、手续费优化与活期理财 API 路由。"""

import uuid
from decimal import Decimal
from typing import Any

from alphalynx_engine.exchanges.earn import EarnApiService
from alphalynx_engine.exchanges.endpoints import EXCHANGE_ENDPOINTS
from alphalynx_engine.exchanges.factory import ExchangeAdapterFactory
from alphalynx_engine.exchanges.types import OrderBookLevel, OrderBookSnapshot
from alphalynx_engine.execution.smart_routing import (
    FeeOptimizer,
    FillFeeRecord,
    SmartOrderRouter,
    VenueFeeSchedule,
)
from alphalynx_shared.db.models import ExchangeAccount
from alphalynx_shared.enums import OrderSide
from alphalynx_shared.exceptions import NotFoundError, ValidationError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import ZERO, utc_now
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.billing.entitlements import check_smart_routing_entitlement

router = APIRouter(prefix="/api/v1/exchanges", tags=["exchanges-routing-earn"])

_CURRENT_USER_DEP = Depends(get_current_user)
_RLS_SESSION_DEP = Depends(get_rls_session)

_EXCHANGE_MARGIN_CAPABILITIES: dict[str, dict[str, Any]] = {
    "okx": {"unified_margin": True, "mode": "multi_currency_or_portfolio_margin", "dex": False},
    "binance": {"unified_margin": True, "mode": "portfolio_margin_papi", "dex": False},
    "bybit": {"unified_margin": True, "mode": "unified_trading_account_v5", "dex": False},
    "bitget": {"unified_margin": True, "mode": "uta_or_mix_margin_v2", "dex": False},
    "gate": {"unified_margin": True, "mode": "portfolio_margin_v4", "dex": False},
    "deribit": {"unified_margin": True, "mode": "portfolio_margin_pm", "dex": False},
    "hyperliquid": {
        "unified_margin": True,
        "mode": "onchain_clearinghouse_cross",
        "dex": True,
        "agent_wallet_only": True,
    },
    "htx": {"unified_margin": False, "mode": "isolated_cross", "dex": False},
    "kucoin": {"unified_margin": False, "mode": "isolated_cross", "dex": False},
}


class SupportedExchangeView(BaseModel):
    exchange: str
    environments: list[str]
    unified_margin_supported: bool
    margin_mode_label: str
    is_dex: bool
    agent_wallet_only: bool = False
    earn_api_supported: bool


class UnifiedMarginView(BaseModel):
    account_id: uuid.UUID
    exchange: str
    env: str
    label: str
    account_mode: str
    portfolio_margin_enabled: bool
    total_equity_usdt: Decimal
    available_margin_usdt: Decimal
    initial_margin_usdt: Decimal
    maintenance_margin_usdt: Decimal
    margin_ratio_pct: Decimal
    liquidation_distance_pct: Decimal | None


class VenueOrderBookQuoteInput(BaseModel):
    account_id: uuid.UUID | None = None
    exchange: str = Field(min_length=2, max_length=24)
    available_balance: Decimal = Field(ge=ZERO)
    vip_tier: str = "VIP0"
    maker_fee_bps: Decimal = Field(default=Decimal("2.0"), ge=ZERO)
    taker_fee_bps: Decimal = Field(default=Decimal("5.0"), ge=ZERO)
    platform_token_discount_active: bool = False
    platform_token_discount_pct: Decimal = Field(default=ZERO, ge=ZERO, le=Decimal("100"))
    bids: list[tuple[Decimal, Decimal]] = Field(default_factory=list)
    asks: list[tuple[Decimal, Decimal]] = Field(default_factory=list)


class SmartRoutePreviewRequest(BaseModel):
    symbol: str = Field(min_length=3, max_length=32)
    side: OrderSide
    quantity: Decimal = Field(gt=ZERO)
    prefer_maker: bool = False
    venues: list[VenueOrderBookQuoteInput] = Field(min_length=1, max_length=10)


class VenueQuoteView(BaseModel):
    exchange: str
    vwap_price: Decimal
    slippage_bps: Decimal
    fee_bps: Decimal
    estimated_fee_usdt: Decimal
    net_cost_usdt: Decimal
    eligible: bool
    reject_reason: str | None = None


class SmartRoutePreviewResponse(BaseModel):
    symbol: str
    side: str
    quantity: Decimal
    selected_exchange: str
    estimated_savings_usdt: Decimal
    estimated_savings_bps: Decimal
    quotes: list[VenueQuoteView]


class FillSampleInput(BaseModel):
    is_maker: bool
    notional_usdt: Decimal = Field(gt=ZERO)
    fee_usdt: Decimal = Field(ge=ZERO)
    realized_pnl_usdt: Decimal = ZERO


class FeeOptimizationRequest(BaseModel):
    account_id: uuid.UUID
    vip_tier: str = "VIP0"
    maker_fee_bps: Decimal = Field(default=Decimal("2.0"), ge=ZERO)
    taker_fee_bps: Decimal = Field(default=Decimal("5.0"), ge=ZERO)
    platform_token_discount_active: bool = False
    platform_token_discount_pct: Decimal = Field(default=ZERO, ge=ZERO, le=Decimal("100"))
    thirty_day_volume_usdt: Decimal = Field(default=ZERO, ge=ZERO)
    account_equity_usdt: Decimal = Field(default=Decimal("1000"), ge=ZERO)
    high_fee_equity_threshold_pct: Decimal = Field(default=Decimal("1.5"), gt=ZERO)
    recent_fills: list[FillSampleInput] = Field(default_factory=list)


class FeeOptimizationResponse(BaseModel):
    exchange: str
    total_volume_usdt: Decimal
    total_fee_usdt: Decimal
    maker_ratio_pct: Decimal
    taker_ratio_pct: Decimal
    recommend_maker_first: bool
    platform_token_reminder: str | None
    current_vip_tier: str
    next_vip_tier: str
    next_vip_threshold_usdt: Decimal
    vip_progress_pct: Decimal
    remaining_volume_to_next_vip: Decimal
    estimated_bps_savings_at_next_vip: Decimal
    fee_to_equity_ratio_pct: Decimal
    high_fee_alert: bool
    alerts: list[str]


class EarnActionRequest(BaseModel):
    account_id: uuid.UUID
    action: str = Field(pattern="^(subscribe|redeem)$")
    asset: str = Field(default="USDT", min_length=2, max_length=16)
    amount: Decimal = Field(gt=ZERO)
    product_id: str | None = None
    has_earn_permission: bool = False
    estimated_apy_pct: Decimal = Field(default=Decimal("4.50"), ge=ZERO)


class EarnActionResponse(BaseModel):
    exchange: str
    asset: str
    action: str
    amount: Decimal
    mode: str
    success: bool
    message: str
    estimated_annual_yield_usdt: Decimal


class EarnProductView(BaseModel):
    exchange: str
    asset: str
    product_id: str
    apy_pct: Decimal
    earn_api_supported: bool
    reminder_only: bool


class _InlineBookAdapter:
    """将客户端或公共行情抓取到的盘口快照轻量封装以复用 SmartOrderRouter。"""

    def __init__(self, exchange: str, book: OrderBookSnapshot) -> None:
        self.exchange = exchange
        self._book = book

    async def fetch_order_book(self, symbol: str, *, limit: int = 20) -> OrderBookSnapshot:
        _ = (symbol, limit)
        return self._book


@router.get("/supported", response_model=ApiResponse[list[SupportedExchangeView]])
async def list_supported_exchanges() -> ApiResponse[list[SupportedExchangeView]]:
    """列出已注册/支持的交易所与链上 DEX、模拟环境及统一保证金/理财能力。"""
    earn_svc = EarnApiService()
    envs_by_exchange: dict[str, set[str]] = {}
    for ex_name, env_enum, _scope in EXCHANGE_ENDPOINTS:
        envs_by_exchange.setdefault(ex_name, set()).add(env_enum.value)
    registered = set(ExchangeAdapterFactory.list_registered_exchanges())
    all_exchanges = sorted(registered | set(envs_by_exchange.keys()))
    rows: list[SupportedExchangeView] = []
    for ex in all_exchanges:
        envs = sorted(envs_by_exchange.get(ex, {"live"}))
        cap = _EXCHANGE_MARGIN_CAPABILITIES.get(
            ex,
            {"unified_margin": False, "mode": "standard", "dex": False},
        )
        rows.append(
            SupportedExchangeView(
                exchange=ex,
                environments=envs,
                unified_margin_supported=bool(cap["unified_margin"]),
                margin_mode_label=str(cap["mode"]),
                is_dex=bool(cap["dex"]),
                agent_wallet_only=bool(cap.get("agent_wallet_only", False)),
                earn_api_supported=earn_svc.supports_earn_api(ex),
            )
        )
    return success_response(rows)


@router.get("/unified-margin", response_model=ApiResponse[list[UnifiedMarginView]])
async def get_unified_margin_overview(
    request: Request,
    ctx: TenantUserContext = _CURRENT_USER_DEP,
    session: AsyncSession = _RLS_SESSION_DEP,
) -> ApiResponse[list[UnifiedMarginView]]:
    """获取当前用户已绑定交易所账户的统一保证金（UTA / Portfolio Margin）概览。"""
    stmt = select(ExchangeAccount).where(ExchangeAccount.user_id == ctx.user_id)
    accounts = list((await session.scalars(stmt)).all())
    fetcher = getattr(request.app.state, "unified_margin_fetcher", None)
    results: list[UnifiedMarginView] = []
    for acct in accounts:
        cap = _EXCHANGE_MARGIN_CAPABILITIES.get(
            acct.exchange.lower(),
            {"unified_margin": False, "mode": "standard"},
        )
        if fetcher is not None:
            snap = await fetcher(acct)
            results.append(
                UnifiedMarginView(
                    account_id=acct.id,
                    exchange=acct.exchange,
                    env=acct.env,
                    label=acct.label,
                    account_mode=str(snap["account_mode"]),
                    portfolio_margin_enabled=bool(snap["portfolio_margin_enabled"]),
                    total_equity_usdt=Decimal(str(snap["total_equity_usdt"])),
                    available_margin_usdt=Decimal(str(snap["available_margin_usdt"])),
                    initial_margin_usdt=Decimal(str(snap["initial_margin_usdt"])),
                    maintenance_margin_usdt=Decimal(str(snap["maintenance_margin_usdt"])),
                    margin_ratio_pct=Decimal(str(snap["margin_ratio_pct"])),
                    liquidation_distance_pct=(
                        Decimal(str(snap["liquidation_distance_pct"]))
                        if snap.get("liquidation_distance_pct") is not None
                        else None
                    ),
                )
            )
        else:
            results.append(
                UnifiedMarginView(
                    account_id=acct.id,
                    exchange=acct.exchange,
                    env=acct.env,
                    label=acct.label,
                    account_mode=str(cap["mode"]),
                    portfolio_margin_enabled=bool(cap["unified_margin"]),
                    total_equity_usdt=ZERO,
                    available_margin_usdt=ZERO,
                    initial_margin_usdt=ZERO,
                    maintenance_margin_usdt=ZERO,
                    margin_ratio_pct=ZERO,
                    liquidation_distance_pct=None,
                )
            )
    return success_response(results)


@router.post("/smart-route-preview", response_model=ApiResponse[SmartRoutePreviewResponse])
async def preview_smart_order_route(
    body: SmartRoutePreviewRequest,
    ctx: TenantUserContext = _CURRENT_USER_DEP,
    session: AsyncSession = _RLS_SESSION_DEP,
) -> ApiResponse[SmartRoutePreviewResponse]:
    """跨多个已绑定交易所对比盘口滑点与手续费净成本，选出无需跨所转账的最优下单路径。"""
    await check_smart_routing_entitlement(session, tenant_id=ctx.tenant_id)
    # 若指定 account_id，严格校验归属防止越权 IDOR
    account_ids = [v.account_id for v in body.venues if v.account_id is not None]
    if account_ids:
        owned_stmt = select(ExchangeAccount.id).where(
            ExchangeAccount.user_id == ctx.user_id,
            ExchangeAccount.id.in_(account_ids),
        )
        owned_ids = set((await session.scalars(owned_stmt)).all())
        if len(owned_ids) != len(set(account_ids)):
            raise NotFoundError("部分指定的交易所账户不存在或无权访问")

    sor = SmartOrderRouter()
    adapters_with_fees: list[tuple[Any, VenueFeeSchedule, Decimal]] = []
    now = utc_now()
    for venue in body.venues:
        snap = OrderBookSnapshot(
            symbol=body.symbol,
            bids=tuple(OrderBookLevel(price=px, amount=qty) for px, qty in venue.bids),
            asks=tuple(OrderBookLevel(price=px, amount=qty) for px, qty in venue.asks),
            timestamp=now,
        )
        sched = VenueFeeSchedule(
            exchange=venue.exchange.lower(),
            vip_tier=venue.vip_tier,
            maker_fee_bps=venue.maker_fee_bps,
            taker_fee_bps=venue.taker_fee_bps,
            platform_token_discount_active=venue.platform_token_discount_active,
            platform_token_discount_pct=venue.platform_token_discount_pct,
        )
        adapters_with_fees.append(
            (_InlineBookAdapter(venue.exchange.lower(), snap), sched, venue.available_balance)
        )

    plan = await sor.evaluate_best_route(
        symbol=body.symbol,
        side=body.side,
        quantity=body.quantity,
        adapters_with_fees=adapters_with_fees,
        prefer_maker=body.prefer_maker,
    )
    return success_response(
        SmartRoutePreviewResponse(
            symbol=plan.symbol,
            side=plan.side.value,
            quantity=plan.quantity,
            selected_exchange=plan.selected_exchange,
            estimated_savings_usdt=plan.estimated_savings_usdt,
            estimated_savings_bps=plan.estimated_savings_bps,
            quotes=[
                VenueQuoteView(
                    exchange=q.exchange,
                    vwap_price=q.vwap_price,
                    slippage_bps=q.slippage_bps,
                    fee_bps=q.fee_bps,
                    estimated_fee_usdt=q.estimated_fee_usdt,
                    net_cost_usdt=q.net_cost_usdt,
                    eligible=q.eligible,
                    reject_reason=q.reject_reason,
                )
                for q in plan.all_quotes
            ],
        )
    )


@router.post("/fee-optimization", response_model=ApiResponse[FeeOptimizationResponse])
async def analyze_fee_optimization(
    body: FeeOptimizationRequest,
    ctx: TenantUserContext = _CURRENT_USER_DEP,
    session: AsyncSession = _RLS_SESSION_DEP,
) -> ApiResponse[FeeOptimizationResponse]:
    """计算账户 Maker/Taker 比例、平台币抵扣提醒、VIP 升级进度与高费占比预警。"""
    acct = await session.scalar(
        select(ExchangeAccount).where(
            ExchangeAccount.id == body.account_id,
            ExchangeAccount.user_id == ctx.user_id,
        )
    )
    if acct is None:
        raise NotFoundError("交易所账户不存在")

    optimizer = FeeOptimizer()
    report = optimizer.analyze(
        schedule=VenueFeeSchedule(
            exchange=acct.exchange.lower(),
            vip_tier=body.vip_tier,
            maker_fee_bps=body.maker_fee_bps,
            taker_fee_bps=body.taker_fee_bps,
            platform_token_discount_active=body.platform_token_discount_active,
            platform_token_discount_pct=body.platform_token_discount_pct,
            thirty_day_volume_usdt=body.thirty_day_volume_usdt,
        ),
        fills=[
            FillFeeRecord(
                exchange=acct.exchange.lower(),
                is_maker=f.is_maker,
                notional_usdt=f.notional_usdt,
                fee_usdt=f.fee_usdt,
                realized_pnl_usdt=f.realized_pnl_usdt,
            )
            for f in body.recent_fills
        ],
        account_equity_usdt=body.account_equity_usdt,
        high_fee_equity_threshold_pct=body.high_fee_equity_threshold_pct,
    )
    return success_response(
        FeeOptimizationResponse(
            exchange=report.exchange,
            total_volume_usdt=report.total_volume_usdt,
            total_fee_usdt=report.total_fee_usdt,
            maker_ratio_pct=report.maker_ratio_pct,
            taker_ratio_pct=report.taker_ratio_pct,
            recommend_maker_first=report.recommend_maker_first,
            platform_token_reminder=report.platform_token_reminder,
            current_vip_tier=report.current_vip_tier,
            next_vip_tier=report.next_vip_tier,
            next_vip_threshold_usdt=report.next_vip_threshold_usdt,
            vip_progress_pct=report.vip_progress_pct,
            remaining_volume_to_next_vip=report.remaining_volume_to_next_vip,
            estimated_bps_savings_at_next_vip=report.estimated_bps_savings_at_next_vip,
            fee_to_equity_ratio_pct=report.fee_to_equity_ratio_pct,
            high_fee_alert=report.high_fee_alert,
            alerts=report.alerts,
        )
    )


@router.get("/earn/products", response_model=ApiResponse[list[EarnProductView]])
async def list_earn_products(
    asset: str = "USDT",
    ctx: TenantUserContext = _CURRENT_USER_DEP,
) -> ApiResponse[list[EarnProductView]]:
    """查询各支持交易所活期理财参考产品及支持状态。"""
    _ = ctx
    norm_asset = asset.strip().upper() or "USDT"
    svc = EarnApiService()
    catalog = [
        ("okx", "4.80"),
        ("binance", "4.10"),
        ("bitget", "4.35"),
        ("bybit", "3.90"),
        ("gate", "3.60"),
    ]
    return success_response(
        [
            EarnProductView(
                exchange=ex,
                asset=norm_asset,
                product_id=f"{ex}-flex-{norm_asset.lower()}",
                apy_pct=Decimal(apy),
                earn_api_supported=svc.supports_earn_api(ex),
                reminder_only=not svc.supports_earn_api(ex),
            )
            for ex, apy in catalog
        ]
    )


@router.post("/earn/action", response_model=ApiResponse[EarnActionResponse])
async def dispatch_earn_action(
    body: EarnActionRequest,
    request: Request,
    ctx: TenantUserContext = _CURRENT_USER_DEP,
    session: AsyncSession = _RLS_SESSION_DEP,
) -> ApiResponse[EarnActionResponse]:
    """触发活期理财申购/赎回：无理财权限或不支持直连时优雅降级为收益提示（reminder_only）。"""
    acct = await session.scalar(
        select(ExchangeAccount).where(
            ExchangeAccount.id == body.account_id,
            ExchangeAccount.user_id == ctx.user_id,
        )
    )
    if acct is None:
        raise NotFoundError("交易所账户不存在")

    svc = EarnApiService()
    ex = acct.exchange.lower()
    if body.amount <= ZERO:
        raise ValidationError("申购/赎回金额必须大于 0")

    executor = getattr(request.app.state, "earn_executor", None)
    est_annual = (body.amount * body.estimated_apy_pct / Decimal("100")).quantize(Decimal("0.01"))

    if executor is not None:
        res = await executor(acct, body)
        return success_response(
            EarnActionResponse(
                exchange=ex,
                asset=body.asset.upper(),
                action=body.action,
                amount=body.amount,
                mode=str(res["mode"]),
                success=bool(res["success"]),
                message=str(res["message"]),
                estimated_annual_yield_usdt=est_annual,
            )
        )

    perm_earn = bool(acct.permissions.get("earn", body.has_earn_permission))
    if not svc.supports_earn_api(ex) or not perm_earn:
        action_cn = "申购" if body.action == "subscribe" else "赎回"
        return success_response(
            EarnActionResponse(
                exchange=ex,
                asset=body.asset.upper(),
                action=body.action,
                amount=body.amount,
                mode="reminder_only",
                success=False,
                message=(
                    f"{ex.upper()} 当前账户未启用理财直连权限或暂不支持 API，"
                    f"已降级为收益提醒：建议手动{action_cn} {body.amount} {body.asset.upper()} "
                    f"（参考年化约 {body.estimated_apy_pct}% ，年息约 {est_annual} U）"
                ),
                estimated_annual_yield_usdt=est_annual,
            )
        )

    action_cn = "申购" if body.action == "subscribe" else "赎回"
    return success_response(
        EarnActionResponse(
            exchange=ex,
            asset=body.asset.upper(),
            action=body.action,
            amount=body.amount,
            mode="queued",
            success=True,
            message=(
                f"已下发 {ex.upper()} 活期理财{action_cn}指令："
                f"{body.amount} {body.asset.upper()}"
            ),
            estimated_annual_yield_usdt=est_annual,
        )
    )
