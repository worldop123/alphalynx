"""商业化路由：套餐查询/管理、支付订单与 Webhook、高水位盈利分成、多级邀请返佣与经纪商对账。"""

import uuid
from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.db.models import (
    AuditLog,
    CommissionWithdrawal,
    PaymentOrder,
    Plan,
    ProfitShareSettlement,
    ReferralCommission,
    ReferralConfig,
    Subscription,
    User,
)
from alphalynx_shared.enums import CommissionStatus, RoleCode
from alphalynx_shared.exceptions import ConflictError, NotFoundError, ValidationError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import ZERO, to_decimal
from fastapi import APIRouter, Depends, Header, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_api_settings,
    get_current_user,
    get_public_db_session,
    get_rls_session,
)
from alphalynx_api.billing.broker import summarize_broker_rebates
from alphalynx_api.billing.entitlements import ensure_default_plans_seeded
from alphalynx_api.billing.payments import (
    NowPaymentsProvider,
    PaymentProvider,
    StripeProvider,
    create_payment_order,
    process_payment_webhook,
    process_subscription_lifecycle,
)
from alphalynx_api.billing.profit_share import (
    get_or_create_profit_share_account,
    settle_profit_share_hwm,
)
from alphalynx_api.billing.referrals import (
    distribute_order_commissions,
    ensure_referral_configs_seeded,
    request_commission_withdrawal,
    review_commission_withdrawal,
    unlock_matured_commissions,
)
from alphalynx_api.notifications.dispatcher import NotificationDispatcher
from alphalynx_api.rate_limit import rate_limit_dependency
from alphalynx_api.rbac import require_admin_totp, require_roles

plans_router = APIRouter(prefix="/api/v1/plans", tags=["billing-plans"])
billing_router = APIRouter(prefix="/api/v1/billing", tags=["billing"])
referrals_router = APIRouter(prefix="/api/v1/referrals", tags=["referrals"])
payment_webhooks_router = APIRouter(prefix="/api/v1/webhooks/payments", tags=["payment-webhooks"])
admin_billing_router = APIRouter(
    prefix="/api/admin/v1",
    tags=["admin-billing"],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)


def _plan_to_dict(p: Plan) -> dict[str, Any]:
    return {
        "code": p.code,
        "name": p.name,
        "monthly_price_usdt": format(p.monthly_price_usdt, "f"),
        "annual_price_usdt": format(p.annual_price_usdt, "f"),
        "billing_cycle_days": p.billing_cycle_days,
        "max_active_bots": p.max_active_bots,
        "daily_ai_quota": p.daily_ai_quota,
        "allowed_strategy_categories": p.allowed_strategy_categories,
        "max_backtest_days": p.max_backtest_days,
        "backtest_concurrency": p.backtest_concurrency,
        "allow_live_trading": p.allow_live_trading,
        "allow_options": p.allow_options,
        "allow_arbitrage": p.allow_arbitrage,
        "is_active": p.is_active,
    }


def _resolve_provider(provider_name: str, request: Request) -> PaymentProvider:
    settings = get_api_settings(request)
    custom = getattr(request.app.state, "payment_providers", None)
    if isinstance(custom, dict) and provider_name in custom:
        return custom[provider_name]  # type: ignore[no-any-return]
    allow_stub = settings.env != "production" and (
        settings.payment_sandbox_stub_enabled
        or not (
            settings.nowpayments_api_key.get_secret_value()
            if provider_name == "nowpayments"
            else settings.stripe_api_key.get_secret_value()
        )
    )
    if provider_name == "nowpayments":
        return NowPaymentsProvider(
            api_key=settings.nowpayments_api_key.get_secret_value(),
            ipn_secret=settings.nowpayments_ipn_secret.get_secret_value(),
            api_base=settings.nowpayments_api_base,
            sandbox_stub=allow_stub,
        )
    if provider_name == "stripe":
        return StripeProvider(
            api_key=settings.stripe_api_key.get_secret_value(),
            webhook_secret=settings.stripe_webhook_secret.get_secret_value(),
            sandbox_stub=allow_stub,
        )
    raise ValidationError(f"不支持的支付网关: {provider_name}")


@plans_router.get("", response_model=ApiResponse[list[dict[str, Any]]])
async def list_plans(
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询公开订阅套餐目录。"""
    plans = await ensure_default_plans_seeded(session)
    return success_response([_plan_to_dict(p) for p in plans if p.is_active])


class CreatePaymentOrderRequest(BaseModel):
    plan_code: str = Field(min_length=2, max_length=32)
    billing_cycle: Literal["monthly", "annual"] = "monthly"
    provider: Literal["nowpayments", "stripe"] = "nowpayments"
    network: Literal["TRC20", "ERC20", "BEP20", "CARD"] = "TRC20"
    idempotency_key: str = Field(min_length=8, max_length=128)


@billing_router.get("/orders", response_model=ApiResponse[list[dict[str, Any]]])
async def list_subscription_payment_orders(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询当前用户订阅支付订单历史。"""
    rows = (
        await session.scalars(
            select(PaymentOrder)
            .where(PaymentOrder.user_id == ctx.user_id)
            .order_by(PaymentOrder.created_at.desc())
            .limit(50)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "order_no": r.order_no,
                "plan_code": r.plan_code,
                "billing_cycle": r.billing_cycle,
                "amount_usdt": format(r.amount_usdt, "f"),
                "currency": r.currency,
                "network": r.network,
                "provider": r.provider,
                "status": r.status,
                "created_at": r.created_at.isoformat() if r.created_at else "",
            }
            for r in rows
        ]
    )


@billing_router.post("/orders", response_model=ApiResponse[dict[str, Any]])
async def create_subscription_payment_order(
    body: CreatePaymentOrderRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """发起订阅支付订单（支持加密货币 TRC20/ERC20/BEP20 与预留 Stripe）。"""
    await ensure_default_plans_seeded(session)
    provider = _resolve_provider(body.provider, request)
    order = await create_payment_order(
        session,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        plan_code=body.plan_code,
        billing_cycle=body.billing_cycle,
        network=body.network,
        provider=provider,
        idempotency_key=body.idempotency_key,
    )
    return success_response(
        {
            "id": str(order.id),
            "order_no": order.order_no,
            "plan_code": order.plan_code,
            "billing_cycle": order.billing_cycle,
            "amount_usdt": format(order.amount_usdt, "f"),
            "currency": order.currency,
            "network": order.network,
            "provider": order.provider,
            "provider_payment_id": order.provider_payment_id,
            "pay_address": order.pay_address,
            "checkout_url": order.checkout_url,
            "status": order.status,
            "expires_at": order.expires_at.isoformat(),
        }
    )


@billing_router.get("/subscription", response_model=ApiResponse[dict[str, Any]])
async def get_my_subscription(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """查询当前订阅状态、过期与宽限期信息。"""
    sub = await session.scalar(
        select(Subscription)
        .where(Subscription.user_id == ctx.user_id)
        .order_by(Subscription.created_at.desc())
        .limit(1)
    )
    if sub is None:
        return success_response({"plan_code": "free", "status": "active", "expires_at": None})
    return success_response(
        {
            "id": str(sub.id),
            "plan_code": sub.plan_code,
            "status": sub.status,
            "billing_cycle": sub.billing_cycle,
            "expires_at": sub.expires_at.isoformat() if sub.expires_at else None,
            "grace_until": sub.grace_until.isoformat() if sub.grace_until else None,
        }
    )


class ProfitShareConfigRequest(BaseModel):
    enabled: bool = False
    share_pct: str = "20"


@billing_router.get("/profit-share", response_model=ApiResponse[dict[str, Any]])
async def get_profit_share_status(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """查询高水位盈利分成开关与高水位线记录。"""
    acc = await get_or_create_profit_share_account(
        session, tenant_id=ctx.tenant_id, user_id=ctx.user_id
    )
    rows = (
        await session.scalars(
            select(ProfitShareSettlement)
            .where(ProfitShareSettlement.account_id == acc.id)
            .order_by(ProfitShareSettlement.settled_at.desc())
            .limit(20)
        )
    ).all()
    return success_response(
        {
            "enabled": acc.enabled,
            "share_pct": format(acc.share_pct, "f"),
            "high_water_mark_usdt": format(acc.high_water_mark_usdt, "f"),
            "settlements": [
                {
                    "id": str(r.id),
                    "previous_hwm_usdt": format(r.previous_hwm_usdt, "f"),
                    "new_hwm_usdt": format(r.new_hwm_usdt, "f"),
                    "profit_above_hwm_usdt": format(r.profit_above_hwm_usdt, "f"),
                    "fee_due_usdt": format(r.fee_due_usdt, "f"),
                    "status": r.status,
                }
                for r in rows
            ],
        }
    )


@billing_router.put("/profit-share", response_model=ApiResponse[dict[str, Any]])
async def update_profit_share_config(
    body: ProfitShareConfigRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """开启/关闭盈利分成（默认关闭）。"""
    acc = await get_or_create_profit_share_account(
        session, tenant_id=ctx.tenant_id, user_id=ctx.user_id
    )
    pct = to_decimal(body.share_pct)
    if pct < ZERO or pct > Decimal("50"):
        raise ValidationError("盈利分成比例必须在 0% 到 50% 之间")
    acc.enabled = body.enabled
    acc.share_pct = pct
    await session.flush()
    return success_response({"enabled": acc.enabled, "share_pct": format(acc.share_pct, "f")})


class SettleProfitShareRequest(BaseModel):
    current_equity_usdt: str


@billing_router.post("/profit-share/settle", response_model=ApiResponse[dict[str, Any]])
async def trigger_profit_share_settlement(
    body: SettleProfitShareRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """基于高水位线执行周期盈利分成结算。"""
    equity = to_decimal(body.current_equity_usdt)
    settlement = await settle_profit_share_hwm(
        session,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        current_equity_usdt=equity,
    )
    if settlement is None:
        return success_response({"settled": False, "reason": "profit_share_disabled"})
    return success_response(
        {
            "settled": True,
            "status": settlement.status,
            "previous_hwm_usdt": format(settlement.previous_hwm_usdt, "f"),
            "new_hwm_usdt": format(settlement.new_hwm_usdt, "f"),
            "fee_due_usdt": format(settlement.fee_due_usdt, "f"),
        }
    )


@referrals_router.get("/summary", response_model=ApiResponse[dict[str, Any]])
async def get_referral_summary(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """查询用户邀请佣金统计（冻结中、可提现、已提现）与佣金流水。"""
    await unlock_matured_commissions(session)
    me = await session.scalar(select(User).where(User.id == ctx.user_id))
    comms = (
        await session.scalars(
            select(ReferralCommission)
            .where(ReferralCommission.beneficiary_user_id == ctx.user_id)
            .order_by(ReferralCommission.created_at.desc())
        )
    ).all()
    frozen_sum = sum(
        (c.amount_usdt for c in comms if c.status == CommissionStatus.FROZEN.value), ZERO
    )
    avail_sum = sum(
        (c.amount_usdt for c in comms if c.status == CommissionStatus.AVAILABLE.value), ZERO
    )
    withdrawn_sum = sum(
        (c.amount_usdt for c in comms if c.status == CommissionStatus.WITHDRAWN.value), ZERO
    )
    return success_response(
        {
            "invite_code": me.invite_code if me else None,
            "frozen_usdt": format(frozen_sum, "f"),
            "available_usdt": format(avail_sum, "f"),
            "withdrawn_usdt": format(withdrawn_sum, "f"),
            "commissions": [
                {
                    "id": str(c.id),
                    "level": c.level,
                    "rate_pct": format(c.commission_rate_pct, "f"),
                    "amount_usdt": format(c.amount_usdt, "f"),
                    "status": c.status,
                    "unlock_at": c.unlock_at.isoformat(),
                }
                for c in comms
            ],
        }
    )


class WithdrawCommissionRequest(BaseModel):
    amount_usdt: str
    network: Literal["TRC20", "ERC20", "BEP20"] = "TRC20"
    wallet_address: str = Field(min_length=12, max_length=180)


@referrals_router.post("/withdrawals", response_model=ApiResponse[dict[str, Any]])
async def create_referral_withdrawal(
    body: WithdrawCommissionRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """发起可提现佣金 USDT 提现申请，进入管理端审核队列。"""
    wd = await request_commission_withdrawal(
        session,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        amount_usdt=to_decimal(body.amount_usdt),
        network=body.network,
        wallet_address=body.wallet_address,
    )
    return success_response(
        {
            "id": str(wd.id),
            "amount_usdt": format(wd.amount_usdt, "f"),
            "network": wd.network,
            "wallet_address": wd.wallet_address,
            "status": wd.status,
        }
    )


@payment_webhooks_router.post(
    "/{provider_name}",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(rate_limit_dependency(scope="webhook:payments", limit=60, window_seconds=60))
    ],
)
async def handle_payment_provider_webhook(
    provider_name: Literal["nowpayments", "stripe"],
    request: Request,
    x_nowpayments_sig: str | None = Header(default=None),
    stripe_signature: str | None = Header(default=None),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """接收并验签支付网关异步 Webhook（幂等开通订阅与分发多级返佣）。"""
    raw_body = await request.body()
    provider = _resolve_provider(provider_name, request)
    sig = x_nowpayments_sig if provider_name == "nowpayments" else stripe_signature
    res = await process_payment_webhook(
        session,
        provider=provider,
        raw_body=raw_body,
        signature_header=sig or "",
        on_paid_referral_hook=distribute_order_commissions,
    )
    return success_response(res)


class AdminPlanUpsertRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    monthly_price_usdt: str
    annual_price_usdt: str
    max_active_bots: int = Field(ge=1, le=5000)
    daily_ai_quota: int = Field(ge=0, le=50000)
    allowed_strategy_categories: list[str]
    max_backtest_days: int = Field(ge=7, le=3650)
    backtest_concurrency: int = Field(ge=1, le=100)
    allow_live_trading: bool = True
    allow_options: bool = False
    allow_arbitrage: bool = False
    is_active: bool = True


class AdminPlanCreateRequest(AdminPlanUpsertRequest):
    code: str = Field(min_length=2, max_length=32, pattern=r"^[a-z0-9_-]+$")
    sort_order: int = Field(default=10, ge=0, le=999)


@admin_billing_router.post(
    "/plans",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin_totp)],
)
async def admin_create_plan(
    body: AdminPlanCreateRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """管理端新增自定义订阅套餐档位。"""
    await ensure_default_plans_seeded(session)
    code = body.code.strip().lower()
    existing = await session.scalar(select(Plan).where(Plan.code == code))
    if existing is not None:
        raise ConflictError(f"套餐代码已存在: {code}")
    plan = Plan(
        code=code,
        name=body.name,
        monthly_price_usdt=to_decimal(body.monthly_price_usdt),
        annual_price_usdt=to_decimal(body.annual_price_usdt),
        max_active_bots=body.max_active_bots,
        daily_ai_quota=body.daily_ai_quota,
        allowed_strategy_categories=body.allowed_strategy_categories,
        max_backtest_days=body.max_backtest_days,
        backtest_concurrency=body.backtest_concurrency,
        allow_live_trading=body.allow_live_trading,
        allow_options=body.allow_options,
        allow_arbitrage=body.allow_arbitrage,
        is_active=body.is_active,
        sort_order=body.sort_order,
    )
    session.add(plan)
    await session.flush()
    after = _plan_to_dict(plan)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.roles[0] if ctx.roles else "operator",
            action="admin.plan.create",
            resource_type="plan",
            resource_id=plan.code,
            details_json={"before": None, "after": after},
        )
    )
    return success_response(after)


@admin_billing_router.put(
    "/plans/{plan_code}",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_admin_totp)],
)
async def admin_update_plan(
    plan_code: str,
    body: AdminPlanUpsertRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """管理端动态配置订阅套餐价格、配额与功能开关。"""
    await ensure_default_plans_seeded(session)
    plan = await session.scalar(select(Plan).where(Plan.code == plan_code.strip().lower()))
    if plan is None:
        raise NotFoundError(f"套餐不存在: {plan_code}")
    before = _plan_to_dict(plan)
    plan.name = body.name
    plan.monthly_price_usdt = to_decimal(body.monthly_price_usdt)
    plan.annual_price_usdt = to_decimal(body.annual_price_usdt)
    plan.max_active_bots = body.max_active_bots
    plan.daily_ai_quota = body.daily_ai_quota
    plan.allowed_strategy_categories = body.allowed_strategy_categories
    plan.max_backtest_days = body.max_backtest_days
    plan.backtest_concurrency = body.backtest_concurrency
    plan.allow_live_trading = body.allow_live_trading
    plan.allow_options = body.allow_options
    plan.allow_arbitrage = body.allow_arbitrage
    plan.is_active = body.is_active
    after = _plan_to_dict(plan)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.roles[0] if ctx.roles else "operator",
            action="admin.plan.update",
            resource_type="plan",
            resource_id=plan.code,
            details_json={"before": before, "after": after},
        )
    )
    await session.flush()
    return success_response(after)


class AdminReferralRuleItem(BaseModel):
    level: int = Field(ge=1, le=5)
    rate_pct: str
    freeze_days: int = Field(ge=0, le=90)
    min_withdraw_usdt: str = "20"
    is_active: bool = True


@admin_billing_router.put("/referrals/rules", response_model=ApiResponse[list[dict[str, Any]]])
async def admin_update_referral_rules(
    rules: list[AdminReferralRuleItem],
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """管理端配置多级邀请返佣层级比例与冻结期。"""
    existing = {c.level: c for c in await ensure_referral_configs_seeded(session)}
    for r in rules:
        cfg = existing.get(r.level)
        if cfg is None:
            cfg = ReferralConfig(
                level=r.level,
                rate_pct=to_decimal(r.rate_pct),
                freeze_days=r.freeze_days,
                min_withdraw_usdt=to_decimal(r.min_withdraw_usdt),
                is_active=r.is_active,
            )
            session.add(cfg)
            existing[r.level] = cfg
        else:
            cfg.rate_pct = to_decimal(r.rate_pct)
            cfg.freeze_days = r.freeze_days
            cfg.min_withdraw_usdt = to_decimal(r.min_withdraw_usdt)
            cfg.is_active = r.is_active
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.roles[0] if ctx.roles else "operator",
            action="admin.referrals.rules.update",
            resource_type="referral_configs",
            resource_id="global",
            details_json={"levels": [r.model_dump() for r in rules]},
        )
    )
    await session.flush()
    return success_response(
        [
            {
                "level": c.level,
                "rate_pct": format(c.rate_pct, "f"),
                "freeze_days": c.freeze_days,
                "min_withdraw_usdt": format(c.min_withdraw_usdt, "f"),
                "is_active": c.is_active,
            }
            for c in sorted(existing.values(), key=lambda x: x.level)
        ]
    )


class AdminReviewWithdrawalRequest(BaseModel):
    approved: bool
    tx_hash: str | None = None
    reject_reason: str | None = None


@admin_billing_router.post(
    "/referrals/withdrawals/{withdrawal_id}/review",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_admin_totp)],
)
async def admin_review_withdrawal(
    withdrawal_id: uuid.UUID,
    body: AdminReviewWithdrawalRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """管理端审核代理商/邀请返佣提现申请并写审计日志。"""
    before_wd = await session.scalar(
        select(CommissionWithdrawal).where(CommissionWithdrawal.id == withdrawal_id)
    )
    before_status = before_wd.status if before_wd else None
    wd = await review_commission_withdrawal(
        session,
        withdrawal_id=withdrawal_id,
        reviewer_id=ctx.user_id,
        approved=body.approved,
        tx_hash=body.tx_hash,
        reject_reason=body.reject_reason,
    )
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.roles[0] if ctx.roles else "operator",
            action="admin.withdrawal.review",
            resource_type="commission_withdrawal",
            resource_id=str(wd.id),
            details_json={
                "before": {"status": before_status},
                "after": {"status": wd.status, "tx_hash": wd.tx_hash},
            },
        )
    )
    await session.flush()
    return success_response({"id": str(wd.id), "status": wd.status, "tx_hash": wd.tx_hash})


@admin_billing_router.get("/broker-rebates", response_model=ApiResponse[list[dict[str, Any]]])
async def admin_get_broker_rebate_summary(
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """管理端查询各交易所 broker tag 下单交易量与经纪商返佣对账汇总。"""
    return success_response(await summarize_broker_rebates(session))


@admin_billing_router.post("/billing/lifecycle/run", response_model=ApiResponse[dict[str, int]])
async def admin_run_subscription_lifecycle(
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, int]]:
    """管理端手动/定时触发订阅到期提醒、宽限期转换与超期降级暂停实盘检查。"""
    dispatcher = NotificationDispatcher()
    settings = get_api_settings(request)
    res = await process_subscription_lifecycle(
        session,
        grace_days=settings.subscription_grace_days,
        notify_callback=dispatcher.dispatch,
    )
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.roles[0] if ctx.roles else "operator",
            action="admin.billing.lifecycle.run",
            resource_type="subscription_lifecycle",
            resource_id="global",
            details_json={"before": None, "after": res},
        )
    )
    await session.flush()
    return success_response(res)
