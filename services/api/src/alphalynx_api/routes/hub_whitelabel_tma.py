"""Lynx Hub 社区跟单与大赛、白标多租户主题/独立后台、PWA Web Push 与 Telegram Mini App 路由。"""

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import parse_qsl

from alphalynx_engine.hub import (
    CopyTradingEngine,
    LeaderTradeSignal,
    compute_verified_bot_metrics,
)
from alphalynx_engine.risk.models import AccountRiskSnapshot, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_shared.db.base import set_rls_context
from alphalynx_shared.db.models import (
    Bot,
    BotFill,
    BrokerRebateRecord,
    CompetitionEntry,
    CopyFollowConfig,
    EquitySnapshot,
    ExchangeAccount,
    HubAntiCheatFlag,
    HubReview,
    HubStrategyListing,
    HubStrategySubscription,
    PaymentOrder,
    TelegramBinding,
    Tenant,
    TradingCompetition,
    TradingModeProfile,
    User,
    WebPushSubscription,
)
from alphalynx_shared.enums import AccountEnvironment, OrderSide, RoleCode, TradingMode
from alphalynx_shared.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import ZERO, to_decimal, utc_now
from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_api_settings,
    get_current_user,
    get_public_db_session,
    get_rls_session,
)
from alphalynx_api.rate_limit import rate_limit_dependency
from alphalynx_api.rbac import require_roles
from alphalynx_api.security.tokens import JwtTokenManager

hub_v2_router = APIRouter(prefix="/api/v1/hub/v2", tags=["lynx-hub-v2"])
hub_admin_router = APIRouter(
    prefix="/api/admin/v1/hub",
    tags=["admin-hub"],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)
whitelabel_router = APIRouter(prefix="/api/v1/tenant", tags=["whitelabel"])
tenant_admin_router = APIRouter(
    prefix="/api/tenant-admin/v1",
    tags=["tenant-admin"],
)
platform_tenants_router = APIRouter(
    prefix="/api/admin/v1/tenants",
    tags=["admin-tenants"],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN))],
)
pwa_tma_router = APIRouter(prefix="/api/v1", tags=["pwa-tma"])

_HUNDRED = Decimal("100")


def _get_shield(request: Request) -> LynxShield:
    shield: LynxShield | None = getattr(request.app.state, "lynx_shield", None)
    if shield is None:
        secret = get_api_settings(request).jwt_secret_key.get_secret_value()
        if len(secret.encode("utf-8")) < 16:
            secret = f"{secret}-lynx-shield-padding-2026"
        shield = LynxShield(signing_secret=secret)
        request.app.state.lynx_shield = shield
    return shield


# --- Lynx Hub 策略市场、实盘跟单与模拟大赛 ---


class PublishListingRequest(BaseModel):
    bot_id: uuid.UUID
    title: str = Field(min_length=2, max_length=120)
    summary: str = ""
    hide_params: bool = True
    monthly_price_usdt: str = "29"


def _listing_to_dict(row: HubStrategyListing) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "creator_user_id": str(row.creator_user_id),
        "bot_id": str(row.bot_id),
        "strategy_code": row.strategy_code,
        "title": row.title,
        "summary": row.summary,
        "hide_params": row.hide_params,
        "monthly_price_usdt": format(row.monthly_price_usdt, "f"),
        "creator_share_pct": format(row.creator_share_pct, "f"),
        "verified_env": row.verified_env,
        "is_simulated": row.verified_env != AccountEnvironment.LIVE.value,
        "verified_roi_pct": format(row.verified_roi_pct, "f"),
        "verified_sharpe": format(row.verified_sharpe, "f"),
        "verified_max_drawdown_pct": format(row.verified_max_drawdown_pct, "f"),
        "verified_running_days": row.verified_running_days,
        "followers_count": row.followers_count,
        "avg_rating": format(row.avg_rating, "f"),
        "status": row.status,
    }


@hub_v2_router.post(
    "/listings", response_model=ApiResponse[dict[str, Any]], status_code=status.HTTP_201_CREATED
)
async def publish_hub_listing(
    body: PublishListingRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """创作者发布策略到 Lynx Hub：系统强制从真实运行流水计算业绩，禁止手工填报。"""
    bot = await session.scalar(select(Bot).where(Bot.id == body.bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("未找到要发布的机器人")

    snaps = (
        await session.scalars(select(EquitySnapshot).where(EquitySnapshot.bot_id == bot.id))
    ).all()
    fills_count = int(
        (await session.scalar(select(func.count(BotFill.id)).where(BotFill.bot_id == bot.id))) or 0
    )
    stats = compute_verified_bot_metrics(bot, list(snaps), fills_count)

    listing = HubStrategyListing(
        tenant_id=ctx.tenant_id,
        creator_user_id=ctx.user_id,
        bot_id=bot.id,
        strategy_code=bot.strategy_code,
        title=body.title.strip(),
        summary=body.summary.strip(),
        hide_params=body.hide_params,
        monthly_price_usdt=to_decimal(body.monthly_price_usdt),
        verified_env=stats.verified_env,
        verified_roi_pct=stats.roi_pct,
        verified_sharpe=stats.sharpe_ratio,
        verified_max_drawdown_pct=stats.max_drawdown_pct,
        verified_running_days=stats.running_days,
        status="active",
    )
    session.add(listing)
    await session.flush()
    return success_response(_listing_to_dict(listing))


@hub_v2_router.get("/listings", response_model=ApiResponse[list[dict[str, Any]]])
async def list_hub_listings(
    env: str | None = Query(default=None),
    sort_by: Literal["roi", "sharpe", "drawdown"] = Query(default="roi"),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    stmt = select(HubStrategyListing).where(HubStrategyListing.status == "active")
    if env:
        stmt = stmt.where(HubStrategyListing.verified_env == env)
    if sort_by == "sharpe":
        stmt = stmt.order_by(HubStrategyListing.verified_sharpe.desc())
    elif sort_by == "drawdown":
        stmt = stmt.order_by(HubStrategyListing.verified_max_drawdown_pct.asc())
    else:
        stmt = stmt.order_by(HubStrategyListing.verified_roi_pct.desc())
    rows = (await session.scalars(stmt.limit(100))).all()
    return success_response([_listing_to_dict(r) for r in rows])


@hub_v2_router.post("/listings/{listing_id}/subscribe", response_model=ApiResponse[dict[str, Any]])
async def subscribe_hub_listing(
    listing_id: uuid.UUID,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    listing = await session.scalar(
        select(HubStrategyListing).where(HubStrategyListing.id == listing_id)
    )
    if listing is None:
        raise NotFoundError("策略商品不存在")
    if listing.creator_user_id != ctx.user_id:
        sub = await session.scalar(
            select(HubStrategySubscription).where(
                HubStrategySubscription.listing_id == listing.id,
                HubStrategySubscription.user_id == ctx.user_id,
                HubStrategySubscription.status == "active",
            )
        )
        if sub is None:
            raise ValidationError("仅已订阅该策略的用户才可发表评分与评论")
    dup = await session.scalar(
        select(HubReview).where(
            HubReview.listing_id == listing.id,
            HubReview.user_id == ctx.user_id,
        )
    )
    if dup is not None:
        raise ConflictError("您已评价过该策略商品，请勿重复评分")
    price = listing.monthly_price_usdt
    creator_payout = (price * listing.creator_share_pct / _HUNDRED).quantize(Decimal("0.01"))
    platform_fee = (price - creator_payout).quantize(Decimal("0.01"))

    sub = HubStrategySubscription(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        listing_id=listing.id,
        price_paid_usdt=price,
        creator_payout_usdt=creator_payout,
        platform_fee_usdt=platform_fee,
        status="active",
        expires_at=utc_now() + timedelta(days=30),
    )
    session.add(sub)
    listing.followers_count += 1
    await session.flush()
    return success_response(
        {
            "subscription_id": str(sub.id),
            "listing_id": str(listing.id),
            "price_paid_usdt": format(price, "f"),
            "creator_payout_usdt": format(creator_payout, "f"),
            "platform_fee_usdt": format(platform_fee, "f"),
        }
    )


class FollowLeaderRequest(BaseModel):
    exchange_account_id: uuid.UUID
    copy_ratio: str = "0.5"
    max_per_trade_usdt: str = "500"
    max_drawdown_pct: str = "10"


@hub_v2_router.post("/listings/{listing_id}/follow", response_model=ApiResponse[dict[str, Any]])
async def follow_leader_strategy(
    listing_id: uuid.UUID,
    body: FollowLeaderRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    listing = await session.scalar(
        select(HubStrategyListing).where(HubStrategyListing.id == listing_id)
    )
    if listing is None:
        raise NotFoundError("策略商品不存在")
    acc = await session.scalar(
        select(ExchangeAccount).where(
            ExchangeAccount.id == body.exchange_account_id,
            ExchangeAccount.user_id == ctx.user_id,
        )
    )
    if acc is None:
        raise NotFoundError("未找到用于跟单的交易所账户")
    if listing.creator_user_id == ctx.user_id:
        session.add(
            HubAntiCheatFlag(
                target_user_id=ctx.user_id,
                flag_type="self_follow_same_user",
                severity="critical",
                evidence_json={"listing_id": str(listing.id)},
            )
        )
        await session.flush()
        raise ValidationError("防作弊拦截：禁止自己跟单自己的策略")

    cfg = CopyFollowConfig(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        listing_id=listing.id,
        leader_user_id=listing.creator_user_id,
        exchange_account_id=acc.id,
        copy_ratio=to_decimal(body.copy_ratio),
        max_per_trade_usdt=to_decimal(body.max_per_trade_usdt),
        max_drawdown_pct=to_decimal(body.max_drawdown_pct),
        status="active",
    )
    session.add(cfg)
    await session.flush()
    return success_response({"follow_config_id": str(cfg.id), "status": cfg.status})


class FanoutCopySignalRequest(BaseModel):
    listing_id: uuid.UUID
    symbol: str = "BTC/USDT:USDT"
    side: Literal["buy", "sell"] = "buy"
    notional_usdt: str = "500"
    reference_price: str = "90000"
    stop_loss_price: str = "87500"


@hub_v2_router.post("/follow/fanout-preview", response_model=ApiResponse[list[dict[str, Any]]])
async def fanout_copy_trade_preview(
    body: FanoutCopySignalRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """实时同步带单信号给所有活跃跟单者，逐个经由跟单者自己的 LynxShield 审查。"""
    cfgs = (
        await session.scalars(
            select(CopyFollowConfig).where(
                CopyFollowConfig.listing_id == body.listing_id,
                CopyFollowConfig.leader_user_id == ctx.user_id,
            )
        )
    ).all()
    engine = CopyTradingEngine(shield=_get_shield(request))
    followers_payload: list[tuple[CopyFollowConfig, RiskPolicy, AccountRiskSnapshot]] = []
    for cfg_item in cfgs:
        mode_row = await session.scalar(
            select(TradingModeProfile)
            .where(
                TradingModeProfile.user_id == cfg_item.user_id,
                TradingModeProfile.is_default.is_(True),
            )
            .limit(1)
        )
        mode_enum = TradingMode(mode_row.mode) if mode_row is not None else TradingMode.STEADY
        f_policy = RiskPolicy.from_mode(mode_enum, allowed_strategies=("copy_trading",))
        eq_now = max(
            ZERO,
            cfg_item.peak_equity_usdt * (Decimal("1") - cfg_item.current_drawdown_pct / _HUNDRED),
        )
        f_acct = AccountRiskSnapshot(
            current_equity_usdt=eq_now,
            peak_equity_usdt=cfg_item.peak_equity_usdt,
            daily_start_equity_usdt=eq_now,
            daily_pnl_usdt=ZERO,
        )
        followers_payload.append((cfg_item, f_policy, f_acct))
    outcomes = engine.fanout_leader_trade(
        LeaderTradeSignal(
            leader_user_id=str(ctx.user_id),
            exchange="okx",
            symbol=body.symbol,
            side=OrderSide(body.side),
            notional_usdt=to_decimal(body.notional_usdt),
            reference_price=to_decimal(body.reference_price),
            stop_loss_price=to_decimal(body.stop_loss_price),
        ),
        followers=followers_payload,
    )
    await session.flush()
    return success_response(
        [
            {
                "follower_user_id": o.follower_user_id,
                "executed": o.executed,
                "paused_by_drawdown": o.paused_by_drawdown,
                "risk_decision": o.risk_decision,
                "quantity": format(o.quantity, "f"),
                "reason": o.reason,
            }
            for o in outcomes
        ]
    )


class ReviewListingRequest(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=500)


@hub_v2_router.post("/listings/{listing_id}/reviews", response_model=ApiResponse[dict[str, Any]])
async def post_hub_review(
    listing_id: uuid.UUID,
    body: ReviewListingRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    listing = await session.scalar(
        select(HubStrategyListing).where(HubStrategyListing.id == listing_id)
    )
    if listing is None:
        raise NotFoundError("策略商品不存在")
    if listing.creator_user_id != ctx.user_id:
        sub = await session.scalar(
            select(HubStrategySubscription).where(
                HubStrategySubscription.listing_id == listing.id,
                HubStrategySubscription.user_id == ctx.user_id,
                HubStrategySubscription.status == "active",
            )
        )
        if sub is None:
            raise ValidationError("仅已订阅该策略的用户才可发表评分与评论")
    dup = await session.scalar(
        select(HubReview).where(
            HubReview.listing_id == listing.id,
            HubReview.user_id == ctx.user_id,
        )
    )
    if dup is not None:
        raise ConflictError("您已评价过该策略商品，请勿重复评分")
    rev = HubReview(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        listing_id=listing.id,
        rating=body.rating,
        comment=body.comment.strip(),
    )
    session.add(rev)
    await session.flush()
    avg_val = await session.scalar(
        select(func.avg(HubReview.rating)).where(HubReview.listing_id == listing.id)
    )
    listing.avg_rating = Decimal(str(round(float(avg_val or body.rating), 2)))
    await session.flush()
    return success_response(
        {"review_id": str(rev.id), "avg_rating": format(listing.avg_rating, "f")}
    )


@hub_v2_router.get("/leaderboard", response_model=ApiResponse[dict[str, Any]])
async def get_hub_leaderboard(
    env: Literal["live", "demo"] = Query(default="live"),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """区分实盘 (live) 与模拟盘 (demo/testnet) 的系统核验排行榜。"""
    stmt = select(HubStrategyListing).where(HubStrategyListing.status == "active")
    if env == "live":
        stmt = stmt.where(HubStrategyListing.verified_env == "live")
    else:
        stmt = stmt.where(HubStrategyListing.verified_env.in_(["demo", "testnet", "paper"]))
    rows = (
        await session.scalars(stmt.order_by(HubStrategyListing.verified_roi_pct.desc()).limit(50))
    ).all()
    return success_response({"env": env, "leaders": [_listing_to_dict(r) for r in rows]})


class CreateCompetitionRequest(BaseModel):
    title: str = Field(min_length=2, max_length=160)
    description: str = ""
    rules: dict[str, Any] = Field(default_factory=dict)
    prizes: list[dict[str, Any]] = Field(default_factory=list)
    start_at: datetime
    end_at: datetime


@hub_admin_router.post(
    "/competitions", response_model=ApiResponse[dict[str, Any]], status_code=status.HTTP_201_CREATED
)
async def admin_create_competition(
    body: CreateCompetitionRequest,
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    comp = TradingCompetition(
        title=body.title.strip(),
        description=body.description.strip(),
        rules_json=body.rules,
        prizes_json=body.prizes,
        start_at=body.start_at,
        end_at=body.end_at,
        status="active",
    )
    session.add(comp)
    await session.flush()
    return success_response({"id": str(comp.id), "title": comp.title})


@hub_v2_router.get("/competitions", response_model=ApiResponse[list[dict[str, Any]]])
async def list_competitions(
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(TradingCompetition).order_by(TradingCompetition.start_at.desc())
        )
    ).all()
    return success_response(
        [
            {
                "id": str(c.id),
                "title": c.title,
                "description": c.description,
                "rules": c.rules_json,
                "prizes": c.prizes_json,
                "start_at": c.start_at.isoformat(),
                "end_at": c.end_at.isoformat(),
                "status": c.status,
            }
            for c in rows
        ]
    )


class JoinCompetitionRequest(BaseModel):
    exchange_account_id: uuid.UUID
    initial_equity_usdt: str = "10000"


@hub_v2_router.post("/competitions/{comp_id}/join", response_model=ApiResponse[dict[str, Any]])
async def join_competition(
    comp_id: uuid.UUID,
    body: JoinCompetitionRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    comp = await session.scalar(select(TradingCompetition).where(TradingCompetition.id == comp_id))
    if comp is None:
        raise NotFoundError("模拟交易大赛不存在")
    acc = await session.scalar(
        select(ExchangeAccount).where(
            ExchangeAccount.id == body.exchange_account_id,
            ExchangeAccount.user_id == ctx.user_id,
        )
    )
    if acc is None:
        raise NotFoundError("未找到参赛模拟盘账户")
    if acc.env not in {AccountEnvironment.DEMO.value, AccountEnvironment.TESTNET.value}:
        raise ValidationError("模拟交易大赛仅允许使用交易所官方模拟盘 (demo/testnet) 账户参赛")

    init_eq = to_decimal(body.initial_equity_usdt)
    entry = CompetitionEntry(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        competition_id=comp.id,
        exchange_account_id=acc.id,
        initial_equity_usdt=init_eq,
        current_equity_usdt=init_eq,
    )
    session.add(entry)
    await session.flush()
    return success_response({"entry_id": str(entry.id), "competition_id": str(comp.id)})


@hub_v2_router.get(
    "/competitions/{comp_id}/leaderboard", response_model=ApiResponse[list[dict[str, Any]]]
)
async def get_competition_leaderboard(
    comp_id: uuid.UUID,
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    await set_rls_context(
        session,
        tenant_id=uuid.UUID(int=0),
        user_id=uuid.UUID(int=0),
        role=RoleCode.SUPER_ADMIN.value,
    )
    entries = (
        await session.scalars(
            select(CompetitionEntry)
            .where(
                CompetitionEntry.competition_id == comp_id, CompetitionEntry.disqualified.is_(False)
            )
            .order_by(CompetitionEntry.roi_pct.desc())
        )
    ).all()
    return success_response(
        [
            {
                "rank": idx + 1,
                "user_id": str(e.user_id),
                "roi_pct": format(e.roi_pct, "f"),
                "current_equity_usdt": format(e.current_equity_usdt, "f"),
                "max_drawdown_pct": format(e.max_drawdown_pct, "f"),
            }
            for idx, e in enumerate(entries)
        ]
    )


@hub_admin_router.get("/anti-cheat/flags", response_model=ApiResponse[list[dict[str, Any]]])
async def admin_list_anti_cheat_flags(
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(HubAntiCheatFlag).order_by(HubAntiCheatFlag.created_at.desc()).limit(100)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(f.id),
                "target_user_id": str(f.target_user_id),
                "flag_type": f.flag_type,
                "severity": f.severity,
                "evidence": f.evidence_json,
                "resolved": f.resolved,
            }
            for f in rows
        ]
    )


# --- 白标多租户（域名解析、动态 CSS 主题、租户后台、平台超级结算） ---


@whitelabel_router.get("/theme", response_model=ApiResponse[dict[str, Any]])
async def resolve_tenant_theme(
    request: Request,
    domain: str | None = Query(default=None),
    slug: str | None = Query(default=None),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """根据请求域名/Host 或 slug 解析白标租户品牌、主题色、落地页文案与定制套餐。"""
    host = (
        (domain or request.headers.get("x-forwarded-host") or request.headers.get("host") or "")
        .split(":")[0]
        .strip()
        .lower()
    )

    tenant: Tenant | None = None
    try:
        if host:
            tenant = await session.scalar(
                select(Tenant).where(Tenant.custom_domain == host, Tenant.is_active.is_(True))
            )
        if tenant is None and slug:
            tenant = await session.scalar(
                select(Tenant).where(
                    Tenant.slug == slug.strip().lower(), Tenant.is_active.is_(True)
                )
            )
    except Exception:
        # 若首次启动未建表或无数据库，优雅降级返回平台默认主题而非抛 500
        tenant = None
    if tenant is None:
        return success_response(
            {
                "is_whitelabel": False,
                "brand_name": "AlphaLynx · 灵犀",
                "logo_url": None,
                "theme": {
                    "primary": "#00E5FF",
                    "secondary": "#7C3AED",
                    "background": "#0A0B0F",
                    "accent": "#16C784",
                },
                "landing_copy": {
                    "hero_title": "洞见先机，纪律执行",
                    "hero_subtitle": "See the Alpha. Trade with Discipline.",
                },
                "support_url": "/docs",
                "custom_plans": {},
            }
        )
    return success_response(
        {
            "is_whitelabel": True,
            "tenant_id": str(tenant.id),
            "slug": tenant.slug,
            "custom_domain": tenant.custom_domain,
            "ssl_auto_issued": tenant.ssl_auto_issued,
            "brand_name": tenant.brand_name or tenant.name,
            "logo_url": tenant.logo_url,
            "theme": tenant.theme_config_json
            or {
                "primary": "#00E5FF",
                "secondary": "#7C3AED",
                "background": "#0A0B0F",
                "accent": "#16C784",
            },
            "landing_copy": tenant.landing_copy_json,
            "telegram_bot_username": tenant.telegram_bot_username,
            "support_url": tenant.support_url,
            "custom_plans": tenant.custom_plans_json,
        }
    )


_TENANT_ADMIN_GUARD = require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR, RoleCode.AGENT)


@tenant_admin_router.get("/overview", response_model=ApiResponse[dict[str, Any]])
async def tenant_admin_overview(
    ctx: TenantUserContext = Depends(_TENANT_ADMIN_GUARD),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """租户管理员后台：受 PostgreSQL RLS 隔离，仅返回本租户的用户、收入与经纪商返佣归属。"""
    tenant = await session.scalar(select(Tenant).where(Tenant.id == ctx.tenant_id))
    user_count = int(
        (await session.scalar(select(func.count(User.id)).where(User.tenant_id == ctx.tenant_id)))
        or 0
    )
    paid_orders = (
        await session.scalars(
            select(PaymentOrder).where(
                PaymentOrder.tenant_id == ctx.tenant_id, PaymentOrder.status == "paid"
            )
        )
    ).all()
    gross_rev = sum((o.amount_usdt for o in paid_orders), ZERO)
    rebates = (
        await session.scalars(
            select(BrokerRebateRecord).where(BrokerRebateRecord.tenant_id == ctx.tenant_id)
        )
    ).all()
    total_rebate = sum((r.estimated_rebate_usdt for r in rebates), ZERO)
    return success_response(
        {
            "tenant_id": str(ctx.tenant_id),
            "brand_name": tenant.brand_name if tenant else "",
            "users_count": user_count,
            "gross_revenue_usdt": format(gross_rev, "f"),
            "broker_rebate_usdt": format(total_rebate, "f"),
            "custom_plans": tenant.custom_plans_json if tenant else {},
        }
    )


class CreateWhiteLabelTenantRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    slug: str = Field(min_length=2, max_length=80)
    custom_domain: str | None = None
    brand_name: str | None = None
    logo_url: str | None = None
    theme_config: dict[str, Any] = Field(default_factory=dict)
    landing_copy: dict[str, Any] = Field(default_factory=dict)
    support_url: str | None = None
    custom_plans: dict[str, Any] = Field(default_factory=dict)
    revenue_share_pct: str = "20"


@platform_tenants_router.post(
    "", response_model=ApiResponse[dict[str, Any]], status_code=status.HTTP_201_CREATED
)
async def platform_create_tenant(
    body: CreateWhiteLabelTenantRequest,
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    t = Tenant(
        name=body.name.strip(),
        slug=body.slug.strip().lower(),
        custom_domain=body.custom_domain.strip().lower() if body.custom_domain else None,
        ssl_auto_issued=bool(body.custom_domain),
        brand_name=body.brand_name or body.name.strip(),
        logo_url=body.logo_url,
        theme_config_json=body.theme_config,
        landing_copy_json=body.landing_copy,
        support_url=body.support_url,
        custom_plans_json=body.custom_plans,
        revenue_share_pct=to_decimal(body.revenue_share_pct),
        is_active=True,
    )
    session.add(t)
    await session.flush()
    return success_response(
        {
            "id": str(t.id),
            "slug": t.slug,
            "custom_domain": t.custom_domain,
            "ssl_auto_issued": t.ssl_auto_issued,
            "revenue_share_pct": format(t.revenue_share_pct, "f"),
        }
    )


@platform_tenants_router.get("/{tenant_id}/settlement", response_model=ApiResponse[dict[str, Any]])
async def platform_tenant_settlement(
    tenant_id: uuid.UUID,
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """平台超级后台：按租户汇总订阅收入、经纪商返佣及平台分成结算。"""
    t = await session.scalar(select(Tenant).where(Tenant.id == tenant_id))
    if t is None:
        raise NotFoundError("租户不存在")
    paid_orders = (
        await session.scalars(
            select(PaymentOrder).where(
                PaymentOrder.tenant_id == tenant_id, PaymentOrder.status == "paid"
            )
        )
    ).all()
    gross = sum((o.amount_usdt for o in paid_orders), ZERO)
    platform_cut = (gross * t.revenue_share_pct / _HUNDRED).quantize(Decimal("0.01"))
    tenant_net = (gross - platform_cut).quantize(Decimal("0.01"))
    rebates = (
        await session.scalars(
            select(BrokerRebateRecord).where(BrokerRebateRecord.tenant_id == tenant_id)
        )
    ).all()
    rebate_sum = sum((r.estimated_rebate_usdt for r in rebates), ZERO)
    return success_response(
        {
            "tenant_id": str(tenant_id),
            "gross_revenue_usdt": format(gross, "f"),
            "revenue_share_pct": format(t.revenue_share_pct, "f"),
            "platform_fee_usdt": format(platform_cut, "f"),
            "tenant_net_usdt": format(tenant_net, "f"),
            "broker_rebate_usdt": format(rebate_sum, "f"),
        }
    )


# --- PWA Web Push & Telegram Mini App (initData 验签) ---


@pwa_tma_router.get("/pwa/vapid-public-key", response_model=ApiResponse[dict[str, str]])
async def get_pwa_vapid_public_key(request: Request) -> ApiResponse[dict[str, str]]:
    pubkey = getattr(request.app.state, "vapid_public_key", None) or (
        "BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8U"
    )
    return success_response({"vapid_public_key": pubkey})


class WebPushSubscribeRequest(BaseModel):
    endpoint: str = Field(min_length=10, max_length=600)
    p256dh: str = Field(min_length=10, max_length=256)
    auth: str = Field(min_length=6, max_length=128)


@pwa_tma_router.post("/pwa/subscribe", response_model=ApiResponse[dict[str, str]])
async def subscribe_web_push(
    body: WebPushSubscribeRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, str]]:
    existing = await session.scalar(
        select(WebPushSubscription).where(WebPushSubscription.endpoint == body.endpoint)
    )
    if existing is None:
        existing = WebPushSubscription(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            endpoint=body.endpoint,
            p256dh=body.p256dh,
            auth=body.auth,
            user_agent=request.headers.get("user-agent", "")[:250],
        )
        session.add(existing)
    else:
        existing.p256dh = body.p256dh
        existing.auth = body.auth
    await session.flush()
    return success_response({"subscription_id": str(existing.id), "status": "subscribed"})


def verify_telegram_webapp_init_data(init_data: str, bot_token: str) -> dict[str, Any]:
    """按 Telegram WebApp 官方规范使用 HMAC-SHA256 验证 initData 签名。"""
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", "")
    if not received_hash:
        raise AuthenticationError("缺少 Telegram initData hash 签名")
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected_hash, received_hash):
        raise AuthenticationError("Telegram initData 签名校验失败")
    user_raw = parsed.get("user")
    user_obj = json.loads(user_raw) if user_raw else {}
    return {"user": user_obj, "auth_date": parsed.get("auth_date")}


class TmaAuthRequest(BaseModel):
    init_data: str = Field(min_length=10)


@pwa_tma_router.post(
    "/tma/auth",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(rate_limit_dependency(scope="auth:tma", limit=30, window_seconds=60))],
)
async def telegram_mini_app_auth(
    body: TmaAuthRequest,
    request: Request,
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """Telegram Mini App 验签登录（已绑定直接签发平台 Access JWT，未绑定引导绑定）。"""
    settings = get_api_settings(request)
    bot_token = getattr(request.app.state, "telegram_bot_token", None) or (
        settings.telegram_bot_token.get_secret_value().strip()
        if hasattr(settings, "telegram_bot_token") and settings.telegram_bot_token
        else ""
    )
    if not bot_token:
        raise AuthenticationError("系统未配置 Telegram Bot Token，无法验证 Mini App 签名")
    verified = verify_telegram_webapp_init_data(body.init_data, bot_token)
    tg_user = verified.get("user") or {}
    tg_chat_id = str(tg_user.get("id") or "")
    if not tg_chat_id:
        raise ValidationError("Telegram initData 中缺少用户信息")

    await set_rls_context(
        session,
        tenant_id=uuid.UUID(int=0),
        user_id=uuid.UUID(int=0),
        role=RoleCode.SUPER_ADMIN.value,
    )
    binding = await session.scalar(
        select(TelegramBinding).where(
            TelegramBinding.chat_id == tg_chat_id,
            TelegramBinding.is_verified.is_(True),
        )
    )
    if binding is None:
        return success_response(
            {
                "bound": False,
                "telegram_user_id": tg_chat_id,
                "telegram_username": tg_user.get("username"),
            }
        )

    user = await session.scalar(select(User).where(User.id == binding.user_id))
    if user is None or not user.is_active:
        raise AuthenticationError("绑定用户不存在或已禁用")
    tm = JwtTokenManager(
        secret_key=settings.jwt_secret_key.get_secret_value(),
        access_expire_minutes=settings.jwt_access_token_expire_minutes,
        refresh_expire_days=settings.jwt_refresh_token_expire_days,
    )
    pair = tm.issue_token_pair(
        user_id=user.id,
        tenant_id=user.tenant_id,
        roles=[RoleCode.USER.value],
        permissions=[],
    )
    return success_response(
        {
            "bound": True,
            "telegram_user_id": tg_chat_id,
            "access_token": pair.access_token,
            "user_id": str(user.id),
        }
    )
