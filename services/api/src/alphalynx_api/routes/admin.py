"""管理端 RBAC 专属接口（/api/admin/v1/...，与用户端路由严格隔离）。"""

import importlib
import inspect
import json
import uuid
from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.crypto.envelope import ExchangeSecretPayload
from alphalynx_shared.db.models import (
    AiCallRecord,
    AiPromptTemplate,
    AuditLog,
    Bot,
    BrokerRebateRecord,
    CommissionWithdrawal,
    ExchangeAccount,
    Invitation,
    LoginLog,
    MacroEvent,
    Market,
    PaymentOrder,
    Plan,
    RadarEventRecord,
    RadarOpportunity,
    RiskEvent,
    Role,
    Subscription,
    Tenant,
    TradingModeConfig,
    User,
    UserRole,
)
from alphalynx_shared.enums import AccountEnvironment, BotStatus, CircuitBreakerAction, RoleCode
from alphalynx_shared.exceptions import ConflictError, NotFoundError, ValidationError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import ZERO, to_decimal, to_utc_ms, utc_now
from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_api_settings,
    get_current_user,
    get_envelope_cipher,
    get_rls_session,
)
from alphalynx_api.billing.entitlements import ensure_default_plans_seeded
from alphalynx_api.billing.referrals import ensure_referral_configs_seeded
from alphalynx_api.rate_limit import get_client_ip
from alphalynx_api.rbac import (
    ensure_system_roles_seeded,
    require_admin_totp,
    require_permissions,
    require_roles,
)
from alphalynx_api.routes.trading import (
    ensure_trading_modes_seeded,
    trading_mode_config_to_dict,
)
from alphalynx_api.security.passwords import hash_password
from alphalynx_api.security.totp import decrypt_totp_secret, verify_totp_code

router = APIRouter(
    prefix="/api/admin/v1",
    tags=["admin"],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR, RoleCode.SUPPORT))
    ],
)


class AssignRoleRequest(BaseModel):
    role_code: RoleCode


class AdminUnlock2faRequest(BaseModel):
    totp_code: str = Field(min_length=6, max_length=12)


class AdminCreateUserRequest(BaseModel):
    email: str = Field(min_length=3, max_length=160)
    password: str = Field(min_length=6, max_length=128)
    display_name: str = Field(default="", max_length=100)
    role_code: RoleCode = RoleCode.USER
    plan_code: Literal["free", "pro", "elite", "team"] = "free"


class AdminUpdateUserRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=100)
    is_active: bool | None = None
    notes: str | None = Field(default=None, max_length=1000)
    role_code: RoleCode | None = None
    plan_code: Literal["free", "pro", "elite", "team"] | None = None


@router.post(
    "/2fa/unlock",
    response_model=ApiResponse[dict[str, Any]],
)
async def admin_unlock_2fa_session(
    body: AdminUnlock2faRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """会话级解锁 2FA（验证一次后在 TTL 窗口内免重复输入）。"""
    settings = get_api_settings(request)
    ttl = int(getattr(settings, "admin_2fa_session_ttl_seconds", 7200))
    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    if user is not None and user.totp_enabled and user.totp_secret_encrypted:
        from alphalynx_shared.crypto.envelope import EncryptedEnvelope

        cipher = get_envelope_cipher(request)
        secret = await decrypt_totp_secret(
            cipher,
            envelope=EncryptedEnvelope.model_validate(user.totp_secret_encrypted),
            tenant_id=str(user.tenant_id),
            user_id=str(user.id),
        )
        if not verify_totp_code(secret=secret, code=body.totp_code.strip()):
            raise ValidationError("TOTP 动态验证码无效或已过期")
    kv = getattr(request.app.state, "redis", None) or getattr(request.app.state, "kv_store", None)
    if kv is not None and hasattr(kv, "set"):
        await kv.set(f"admin:2fa_session:{ctx.user_id}", "1", ex=ttl)
    return success_response({"unlocked": True, "ttl_seconds": ttl})


@router.get(
    "/users",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[Depends(require_permissions("admin:users:read"))],
)
async def admin_list_users(
    request: Request,
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """管理端查询平台用户清单（包含角色、套餐、机器人与账户计数及备注）。"""
    rows = (await session.scalars(select(User).order_by(User.created_at.desc()).limit(200))).all()
    role_rows = (
        await session.execute(
            select(UserRole.user_id, Role.code).join(Role, UserRole.role_id == Role.id)
        )
    ).all()
    roles_by_user: dict[uuid.UUID, list[str]] = {}
    for uid, rcode in role_rows:
        roles_by_user.setdefault(uid, []).append(str(rcode))

    subs = (
        await session.scalars(select(Subscription).order_by(Subscription.created_at.desc()))
    ).all()
    plan_by_user: dict[uuid.UUID, str] = {}
    for s in subs:
        if s.user_id not in plan_by_user:
            plan_by_user[s.user_id] = s.plan_code

    bot_rows = (
        await session.execute(select(Bot.user_id, func.count(Bot.id)).group_by(Bot.user_id))
    ).all()
    bot_counts: dict[uuid.UUID, int] = {uid: int(cnt) for uid, cnt in bot_rows}
    acc_rows = (
        await session.execute(
            select(ExchangeAccount.user_id, func.count(ExchangeAccount.id)).group_by(
                ExchangeAccount.user_id
            )
        )
    ).all()
    acc_counts: dict[uuid.UUID, int] = {uid: int(cnt) for uid, cnt in acc_rows}
    notes_map = await _load_admin_json(request, "admin:users:notes", "admin_user_notes", {})

    return success_response(
        [
            {
                "id": str(u.id),
                "tenant_id": str(u.tenant_id),
                "email": u.email,
                "display_name": u.display_name,
                "is_active": u.is_active,
                "totp_enabled": u.totp_enabled,
                "roles": roles_by_user.get(u.id, [RoleCode.USER.value]),
                "plan_code": plan_by_user.get(u.id, "free"),
                "bots_count": int(bot_counts.get(u.id, 0)),
                "exchange_accounts_count": int(acc_counts.get(u.id, 0)),
                "notes": str(notes_map.get(str(u.id), "")),
                "created_at": u.created_at.isoformat(),
            }
            for u in rows
        ]
    )


@router.post(
    "/users",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_create_user(
    body: AdminCreateUserRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """管理员直接在后台创建新用户或管理员账号。"""
    email = body.email.strip().lower()
    existing = await session.scalar(select(User).where(User.email == email))
    if existing is not None:
        raise ConflictError("该邮箱已被注册")

    tenant = Tenant(name=body.display_name.strip() or email.split("@")[0])
    session.add(tenant)
    await session.flush()

    user = User(
        tenant_id=tenant.id,
        email=email,
        password_hash=hash_password(body.password),
        display_name=body.display_name.strip() or email.split("@")[0],
        is_active=True,
        email_verified=True,
    )
    session.add(user)
    await session.flush()

    role_map = await ensure_system_roles_seeded(session)
    role = role_map[body.role_code]
    session.add(
        UserRole(
            tenant_id=tenant.id,
            user_id=user.id,
            role_id=role.id,
            assigned_by=ctx.user_id,
        )
    )
    session.add(
        Subscription(
            tenant_id=tenant.id,
            user_id=user.id,
            plan_code=body.plan_code,
            status="active",
            billing_cycle="monthly",
            starts_at=utc_now(),
        )
    )
    session.add(
        AuditLog(
            tenant_id=tenant.id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="user_created_by_admin",
            resource_type="user",
            resource_id=str(user.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={
                "before": None,
                "after": {
                    "email": email,
                    "role": body.role_code.value,
                    "plan": body.plan_code,
                },
            },
        )
    )
    await session.flush()
    return success_response(
        {
            "id": str(user.id),
            "email": user.email,
            "display_name": user.display_name,
            "role_code": body.role_code.value,
            "plan_code": body.plan_code,
        }
    )


@router.patch(
    "/users/{target_user_id}",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_update_user(
    target_user_id: uuid.UUID,
    body: AdminUpdateUserRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """管理员综合编辑用户资料、启用状态、角色、套餐与备注。"""
    target = await session.scalar(select(User).where(User.id == target_user_id))
    if target is None:
        raise NotFoundError("目标用户不存在")
    before: dict[str, Any] = {"display_name": target.display_name, "is_active": target.is_active}
    if body.display_name is not None:
        target.display_name = body.display_name.strip()
    if body.is_active is not None:
        target.is_active = body.is_active
    if body.notes is not None:
        notes_map = await _load_admin_json(request, "admin:users:notes", "admin_user_notes", {})
        notes_map[str(target.id)] = body.notes
        await _save_admin_json(request, "admin:users:notes", "admin_user_notes", notes_map)
    if body.role_code is not None:
        role_map = await ensure_system_roles_seeded(session)
        old_links = (
            await session.scalars(select(UserRole).where(UserRole.user_id == target.id))
        ).all()
        for link in old_links:
            await session.delete(link)
        await session.flush()
        session.add(
            UserRole(
                tenant_id=target.tenant_id,
                user_id=target.id,
                role_id=role_map[body.role_code].id,
                assigned_by=ctx.user_id,
            )
        )
    if body.plan_code is not None:
        sub = await session.scalar(
            select(Subscription)
            .where(Subscription.user_id == target.id)
            .order_by(Subscription.created_at.desc())
            .limit(1)
        )
        if sub is None:
            session.add(
                Subscription(
                    tenant_id=target.tenant_id,
                    user_id=target.id,
                    plan_code=body.plan_code,
                    status="active",
                    billing_cycle="monthly",
                    starts_at=utc_now(),
                )
            )
        else:
            sub.plan_code = body.plan_code
            sub.status = "active"
    after = body.model_dump(exclude_none=True)
    session.add(
        AuditLog(
            tenant_id=target.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="user_updated",
            resource_type="user",
            resource_id=str(target.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": after},
        )
    )
    await session.flush()
    return success_response({"id": str(target.id), **after})


@router.post(
    "/users/{target_user_id}/roles",
    response_model=ApiResponse[dict[str, str]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_assign_user_role(
    target_user_id: uuid.UUID,
    body: AssignRoleRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, str]]:
    """为目标用户授予指定 RBAC 角色（如 agent 代理商、operator 运营等）并写审计日志。"""
    target = await session.scalar(select(User).where(User.id == target_user_id))
    if target is None:
        raise NotFoundError("目标用户不存在")

    role_map = await ensure_system_roles_seeded(session)
    role: Role = role_map[body.role_code]

    existing = await session.scalar(
        select(UserRole).where(
            UserRole.tenant_id == target.tenant_id,
            UserRole.user_id == target.id,
            UserRole.role_id == role.id,
        )
    )
    if existing is None:
        session.add(
            UserRole(
                tenant_id=target.tenant_id,
                user_id=target.id,
                role_id=role.id,
                assigned_by=ctx.user_id,
            )
        )

    session.add(
        AuditLog(
            tenant_id=target.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="role_assigned",
            resource_type="user",
            resource_id=str(target.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": None, "after": {"role_code": body.role_code.value}},
        )
    )
    return success_response({"user_id": str(target.id), "role_code": body.role_code.value})


@router.get(
    "/audit-logs",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[Depends(require_permissions("admin:audit:read"))],
)
async def admin_list_audit_logs(
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """管理端查询平台安全审计日志。"""
    rows = (
        await session.scalars(select(AuditLog).order_by(AuditLog.occurred_at.desc()).limit(100))
    ).all()
    return success_response(
        [
            {
                "id": str(a.id),
                "tenant_id": str(a.tenant_id),
                "user_id": str(a.user_id),
                "actor_role": a.actor_role,
                "action": a.action,
                "resource_type": a.resource_type,
                "resource_id": a.resource_id,
                "details": a.details_json,
                "occurred_at": a.occurred_at.isoformat(),
            }
            for a in rows
        ]
    )


@router.get(
    "/login-logs",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[Depends(require_permissions("admin:login_logs:read"))],
)
async def admin_list_login_logs(
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """管理端查询登录日志与异地异常登录告警记录。"""
    rows = (
        await session.scalars(select(LoginLog).order_by(LoginLog.occurred_at.desc()).limit(100))
    ).all()
    return success_response(
        [
            {
                "id": str(row.id),
                "email": row.email,
                "ip_address": row.ip_address,
                "geo_country": row.geo_country,
                "success": row.success,
                "is_anomalous_location": row.is_anomalous_location,
                "occurred_at": row.occurred_at.isoformat(),
            }
            for row in rows
        ]
    )


class UpdateTradingModeRequest(BaseModel):
    max_leverage: Decimal | None = None
    risk_per_trade_pct: Decimal | None = None
    daily_loss_limit_pct: Decimal | None = None
    max_drawdown_limit_pct: Decimal | None = None
    allowed_strategies: list[str] | None = None
    circuit_breaker_action: CircuitBreakerAction | None = None
    is_circuit_breaker_enabled: bool = True
    enabled_by_default: bool | None = None
    max_equity_usdt: Decimal | None = None
    description: str | None = None


class EmergencyStopRequest(BaseModel):
    enabled: bool
    reason: str = Field(default="后台管理员触发全局紧急停止", min_length=1, max_length=256)


class ExchangePauseRequest(BaseModel):
    paused: bool
    reason: str = Field(default="交易所异常暂停", min_length=1, max_length=256)


class ExtremeMarketUpdateRequest(BaseModel):
    btc_5m_change_pct: Decimal
    extreme_market_threshold_pct: Decimal | None = None


_PLATFORM_RISK_KEY = "risk:platform:state"


async def _get_platform_state(request: Request) -> dict[str, Any]:
    redis_client = getattr(request.app.state, "redis", None)
    if redis_client is not None:
        raw = await redis_client.get(_PLATFORM_RISK_KEY)
        if raw:
            text = raw.decode() if isinstance(raw, bytes) else str(raw)
            parsed: dict[str, Any] = json.loads(text)
            request.app.state.platform_risk_state = parsed
            return parsed
    state: dict[str, Any] = getattr(
        request.app.state,
        "platform_risk_state",
        {
            "global_emergency_stop": False,
            "paused_exchanges": [],
            "btc_5m_change_pct": "0",
            "extreme_market_threshold_pct": "5",
            "emergency_stop_reason": "正常",
        },
    )
    request.app.state.platform_risk_state = state
    return state


async def _save_platform_state(request: Request, state: dict[str, Any]) -> dict[str, Any]:
    request.app.state.platform_risk_state = state
    redis_client = getattr(request.app.state, "redis", None)
    if redis_client is not None:
        await redis_client.set(_PLATFORM_RISK_KEY, json.dumps(state))
    return state


@router.get(
    "/trading-modes",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[Depends(require_permissions("admin:risk:read"))],
)
async def admin_list_trading_modes(
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """后台查看平台级 trading_modes 配置表。"""
    rows = await ensure_trading_modes_seeded(session)
    return success_response([trading_mode_config_to_dict(r) for r in rows])


@router.patch(
    "/trading-modes/{mode}",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_update_trading_mode(
    mode: str,
    body: UpdateTradingModeRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """动态调整交易模式风控参数（严禁关闭日亏损/总回撤熔断，极限权益上限 <= 200U）。"""
    if not body.is_circuit_breaker_enabled:
        raise ValidationError("日亏损熔断和总回撤熔断在任何模式下均不可关闭")

    await ensure_trading_modes_seeded(session)
    row = await session.scalar(select(TradingModeConfig).where(TradingModeConfig.mode == mode))
    if row is None:
        raise NotFoundError(f"交易模式 {mode} 不存在")
    before_snap = trading_mode_config_to_dict(row)

    if body.max_leverage is not None:
        lev = to_decimal(body.max_leverage)
        if lev < Decimal("1") or lev > Decimal("20"):
            raise ValidationError("最大杠杆必须在 1x 到 20x 安全上限之间")
        row.max_leverage = lev
    if body.risk_per_trade_pct is not None:
        rp = to_decimal(body.risk_per_trade_pct)
        if rp <= ZERO or rp > Decimal("10"):
            raise ValidationError("单笔风险比例必须在 (0, 10%] 之间")
        row.risk_per_trade_pct = rp
    if body.daily_loss_limit_pct is not None:
        dl = to_decimal(body.daily_loss_limit_pct)
        if dl <= ZERO:
            raise ValidationError("日亏损熔断%必须大于 0")
        row.daily_loss_limit_pct = dl
    if body.max_drawdown_limit_pct is not None:
        dd = to_decimal(body.max_drawdown_limit_pct)
        if dd <= ZERO:
            raise ValidationError("总回撤熔断%必须大于 0")
        row.max_drawdown_limit_pct = dd
    if body.allowed_strategies is not None:
        row.allowed_strategies = list(body.allowed_strategies)
    if body.circuit_breaker_action is not None:
        row.circuit_breaker_action = body.circuit_breaker_action.value
    if body.enabled_by_default is not None:
        row.enabled_by_default = body.enabled_by_default
    if body.max_equity_usdt is not None:
        eq = to_decimal(body.max_equity_usdt)
        if eq <= ZERO:
            raise ValidationError("账户权益上限必须大于 0")
        if mode == "extreme" and eq > Decimal("200"):
            raise ValidationError("极限模式账户权益上限严禁超过 200 USDT")
        row.max_equity_usdt = eq
    if body.description is not None:
        row.description = body.description

    after_snap = trading_mode_config_to_dict(row)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="trading_mode_updated",
            resource_type="trading_mode",
            resource_id=row.mode,
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before_snap, "after": after_snap},
        )
    )
    await session.flush()
    return success_response(after_snap)


@router.get(
    "/risk/platform-status",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_permissions("admin:risk:read"))],
)
async def admin_get_platform_risk_status(
    request: Request,
) -> ApiResponse[dict[str, Any]]:
    """后台查看平台全局紧急停止开关、暂停交易所列表与极端行情状态。"""
    return success_response(await _get_platform_state(request))


@router.post(
    "/risk/emergency-stop",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_toggle_emergency_stop(
    body: EmergencyStopRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台开启或关闭全平台全局紧急停止开关并记录审计日志。"""
    before_state = dict(await _get_platform_state(request))
    state = dict(before_state)
    state["global_emergency_stop"] = body.enabled
    state["emergency_stop_reason"] = body.reason if body.enabled else "正常"
    await _save_platform_state(request, state)

    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="platform_emergency_stop_toggled",
            resource_type="platform_risk",
            resource_id="global_emergency_stop",
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={
                "before": {"global_emergency_stop": before_state.get("global_emergency_stop")},
                "after": {"enabled": body.enabled, "reason": body.reason},
            },
        )
    )
    return success_response(state)


@router.post(
    "/risk/exchanges/{exchange}/pause",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_pause_exchange(
    exchange: str,
    body: ExchangePauseRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台标记或解除指定交易所异常暂停状态。"""
    before_state = dict(await _get_platform_state(request))
    state = dict(before_state)
    paused = set(str(x) for x in state.get("paused_exchanges", []))
    key = exchange.lower().strip()
    if body.paused:
        paused.add(key)
    else:
        paused.discard(key)
    state["paused_exchanges"] = sorted(paused)
    await _save_platform_state(request, state)

    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="platform_exchange_pause_toggled",
            resource_type="exchange",
            resource_id=key,
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={
                "before": {
                    "paused": key in set(str(x) for x in before_state.get("paused_exchanges", []))
                },
                "after": {"paused": body.paused, "reason": body.reason},
            },
        )
    )
    return success_response(state)


@router.post(
    "/risk/extreme-market",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_update_extreme_market(
    body: ExtremeMarketUpdateRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台更新 BTC 5 分钟涨跌幅与全平台极端行情熔断阈值。"""
    before_state = dict(await _get_platform_state(request))
    state = dict(before_state)
    state["btc_5m_change_pct"] = format(to_decimal(body.btc_5m_change_pct), "f")
    if body.extreme_market_threshold_pct is not None:
        thresh = to_decimal(body.extreme_market_threshold_pct)
        if thresh <= ZERO:
            raise ValidationError("极端行情熔断阈值必须大于 0")
        state["extreme_market_threshold_pct"] = format(thresh, "f")
    await _save_platform_state(request, state)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="platform_extreme_market_updated",
            resource_type="platform_risk",
            resource_id="extreme_market",
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before_state, "after": state},
        )
    )
    return success_response(state)


@router.get(
    "/risk/events",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[Depends(require_permissions("admin:risk:read"))],
)
async def admin_list_risk_events(
    decision: str | None = None,
    limit: int = 100,
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """后台管理端审计查询全平台 risk_events 风控决策日志。"""
    stmt = select(RiskEvent).order_by(RiskEvent.occurred_at.desc()).limit(max(1, min(limit, 500)))
    if decision is not None:
        stmt = stmt.where(RiskEvent.decision == decision)
    rows = (await session.scalars(stmt)).all()
    return success_response(
        [
            {
                "id": str(ev.id),
                "tenant_id": str(ev.tenant_id),
                "user_id": str(ev.user_id),
                "bot_id": str(ev.bot_id) if ev.bot_id else None,
                "symbol": ev.symbol,
                "rule_code": ev.rule_code,
                "decision": ev.decision,
                "action": ev.action,
                "severity": ev.severity,
                "reason": ev.reason,
                "notified": ev.notified,
                "occurred_at": ev.occurred_at.isoformat(),
            }
            for ev in rows
        ]
    )


class AdminRadarQualityConfigRequest(BaseModel):
    min_volume_24h_usdt: str = "500000"
    max_spread_pct: str = "0.5"
    min_depth_2pct_usdt: str = "20000"
    min_listing_days: int = Field(default=3, ge=0, le=365)
    max_spike_5m_pct: str = "25"
    delisting_symbols: list[str] = Field(default_factory=list)
    watchlist_symbols: list[str] = Field(default_factory=list)
    platform_blacklist: list[str] = Field(default_factory=list)


class AdminRadarWeightsRequest(BaseModel):
    momentum_weight: str = "0.22"
    volume_surge_weight: str = "0.15"
    breakout_weight: str = "0.15"
    relative_btc_weight: str = "0.10"
    volatility_weight: str = "0.08"
    funding_arb_weight: str = "0.10"
    orderbook_micro_weight: str = "0.10"
    liquidation_anomaly_weight: str = "0.05"
    spread_basis_weight: str = "0.05"


@router.put(
    "/radar/quality-filter",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_update_radar_quality_filter(
    body: AdminRadarQualityConfigRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台动态配置雷达质量过滤阈值及黑名单，并同步至平台风控禁止列表。"""
    before_cfg = dict(getattr(request.app.state, "radar_quality_config", {}) or {})
    delisting_list = sorted({s.upper() for s in body.delisting_symbols})
    watchlist_list = sorted({s.upper() for s in body.watchlist_symbols})
    blacklist_list = sorted({s.upper() for s in body.platform_blacklist})
    cfg: dict[str, Any] = {
        "min_volume_24h_usdt": format(to_decimal(body.min_volume_24h_usdt), "f"),
        "max_spread_pct": format(to_decimal(body.max_spread_pct), "f"),
        "min_depth_2pct_usdt": format(to_decimal(body.min_depth_2pct_usdt), "f"),
        "min_listing_days": body.min_listing_days,
        "max_spike_5m_pct": format(to_decimal(body.max_spike_5m_pct), "f"),
        "delisting_symbols": delisting_list,
        "watchlist_symbols": watchlist_list,
        "platform_blacklist": blacklist_list,
    }
    request.app.state.radar_quality_config = cfg
    risk_state = dict(await _get_platform_state(request))
    risk_state["forbidden_symbols"] = sorted(set(delisting_list) | set(blacklist_list))
    await _save_platform_state(request, risk_state)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="radar_quality_filter_updated",
            resource_type="radar_config",
            resource_id="quality_filter",
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before_cfg, "after": cfg},
        )
    )
    return success_response(cfg)


@router.put(
    "/radar/scoring-weights",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_update_radar_scoring_weights(
    body: AdminRadarWeightsRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台动态调整 Lynx Radar 各因子评分权重。"""
    before_w = dict(getattr(request.app.state, "radar_scoring_weights", {}) or {})
    weights = {k: format(to_decimal(v), "f") for k, v in body.model_dump().items()}
    request.app.state.radar_scoring_weights = weights
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="radar_scoring_weights_updated",
            resource_type="radar_config",
            resource_id="scoring_weights",
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before_w, "after": weights},
        )
    )
    return success_response(weights)


class AdminAiProviderRequest(BaseModel):
    provider: Literal[
        "deepseek",
        "qwen",
        "openai",
        "claude",
        "gemini",
        "glm",
        "kimi",
        "minimax",
        "siliconflow",
        "hunyuan",
        "baidu",
        "mimo",
        "agnes",
        "nvidia",
        "cohere",
        "together",
        "local",
    ] = "deepseek"
    base_url: str | None = None
    chat_model: str | None = None
    reasoner_model: str | None = None
    api_key: str = ""
    timeout_seconds: float = Field(default=20.0, ge=2.0, le=120.0)


class AdminAiQuotasRequest(BaseModel):
    free: int = Field(ge=0, le=100000)
    pro: int = Field(ge=0, le=100000)
    elite: int = Field(ge=0, le=100000)
    team: int = Field(ge=0, le=1000000)


class AdminPromptTemplateRequest(BaseModel):
    agent_role: str = Field(min_length=2, max_length=48)
    version: str = Field(min_length=1, max_length=32)
    system_prompt: str = Field(min_length=5)
    description: str = ""
    activate: bool = True


@router.put(
    "/ai/provider",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_switch_ai_provider(
    body: AdminAiProviderRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台动态切换全局 AI 模型提供商（DeepSeek / Qwen / GPT / Claude / 本地模型）。"""
    from alphalynx_engine.ai.client import PROVIDER_PRESETS

    prev = dict(getattr(request.app.state, "ai_provider_config", {}) or {})
    prev_safe = {k: v for k, v in prev.items() if k not in {"api_key", "api_key_encrypted"}}
    preset = PROVIDER_PRESETS[body.provider]
    cfg: dict[str, Any] = {
        "provider": body.provider,
        "base_url": body.base_url or preset["base_url"],
        "chat_model": body.chat_model or preset["chat_model"],
        "reasoner_model": body.reasoner_model or preset["reasoner_model"],
        "timeout_seconds": body.timeout_seconds,
        "api_key_configured": bool(body.api_key.strip()) or bool(prev.get("api_key_configured")),
        "api_key_masked": (
            f"****{body.api_key.strip()[-4:]}"
            if len(body.api_key.strip()) >= 4
            else prev.get("api_key_masked", "")
        ),
    }
    stored_cfg = dict(cfg)
    if body.api_key.strip():
        cipher = get_envelope_cipher(request)
        encrypted = await cipher.encrypt_secret(
            ExchangeSecretPayload(api_key=body.api_key.strip(), api_secret=""),
            aad=b"admin:ai_provider",
        )
        stored_cfg["api_key_encrypted"] = encrypted.model_dump()
    elif prev.get("api_key_encrypted"):
        stored_cfg["api_key_encrypted"] = prev["api_key_encrypted"]
    await _save_admin_json(request, "admin:ai:provider_config", "ai_provider_config", stored_cfg)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="ai_provider_switched",
            resource_type="ai_provider",
            resource_id=body.provider,
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": prev_safe, "after": cfg},
        )
    )
    return success_response(cfg)


@router.post(
    "/ai/prompts",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_upsert_ai_prompt_template(
    body: AdminPromptTemplateRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """新增或激活指定专家角色的新版本 Prompt 模板（支持版本对比与 A/B 回测）。"""
    if body.activate:
        existing_active = (
            await session.scalars(
                select(AiPromptTemplate).where(
                    AiPromptTemplate.agent_role == body.agent_role,
                    AiPromptTemplate.is_active.is_(True),
                )
            )
        ).all()
        for item in existing_active:
            item.is_active = False

    tpl = await session.scalar(
        select(AiPromptTemplate).where(
            AiPromptTemplate.agent_role == body.agent_role,
            AiPromptTemplate.version == body.version,
        )
    )
    before_tpl = {"version": tpl.version, "is_active": tpl.is_active} if tpl is not None else None
    if tpl is None:
        tpl = AiPromptTemplate(
            agent_role=body.agent_role,
            version=body.version,
            system_prompt=body.system_prompt,
            description=body.description,
            is_active=body.activate,
        )
        session.add(tpl)
    else:
        tpl.system_prompt = body.system_prompt
        tpl.description = body.description
        tpl.is_active = body.activate
    await session.flush()
    after_tpl = {
        "id": str(tpl.id),
        "agent_role": tpl.agent_role,
        "version": tpl.version,
        "is_active": tpl.is_active,
    }
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="ai_prompt_upserted",
            resource_type="ai_prompt_template",
            resource_id=str(tpl.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before_tpl, "after": after_tpl},
        )
    )
    return success_response(after_tpl)


@router.get(
    "/ai/prompts",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)
async def admin_list_ai_prompts_and_performance(
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """查询各专家 Prompt 模板版本及对应决策事后胜率/盈亏表现。"""
    from alphalynx_engine.ai.orchestrator import (
        AiDecisionOrchestrator,
        PromptTemplateRegistry,
    )

    await PromptTemplateRegistry.ensure_defaults_seeded(session)
    rows = (
        await session.scalars(
            select(AiPromptTemplate).order_by(
                AiPromptTemplate.agent_role.asc(), AiPromptTemplate.created_at.desc()
            )
        )
    ).all()
    perf = await AiDecisionOrchestrator.evaluate_prompt_performance(session)
    return success_response(
        {
            "templates": [
                {
                    "id": str(r.id),
                    "agent_role": r.agent_role,
                    "version": r.version,
                    "system_prompt": r.system_prompt,
                    "is_active": r.is_active,
                    "description": r.description,
                }
                for r in rows
            ],
            "prompt_performance": perf,
        }
    )


@router.delete(
    "/ai/prompts/{prompt_id}",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_delete_ai_prompt(
    prompt_id: uuid.UUID,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """删除指定的 Prompt 模板版本。"""
    tpl = await session.scalar(select(AiPromptTemplate).where(AiPromptTemplate.id == prompt_id))
    if tpl is None:
        raise NotFoundError("Prompt 模板不存在")
    before = {"agent_role": tpl.agent_role, "version": tpl.version}
    await session.delete(tpl)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="ai_prompt_deleted",
            resource_type="ai_prompt_template",
            resource_id=str(prompt_id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": None},
        )
    )
    return success_response({"deleted": True, "id": str(prompt_id)})


@router.get(
    "/ai/quotas",
    response_model=ApiResponse[dict[str, int]],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)
async def admin_get_ai_quotas(
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, int]]:
    """读取各套餐每日 AI 调用配额。"""
    await ensure_default_plans_seeded(session)
    plans = (await session.scalars(select(Plan))).all()
    quotas = {"free": 5, "pro": 120, "elite": 600, "team": 5000}
    for p in plans:
        if p.code in quotas:
            quotas[p.code] = int(p.daily_ai_quota)
    return success_response(quotas)


@router.put(
    "/ai/quotas",
    response_model=ApiResponse[dict[str, int]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_update_ai_quotas(
    body: AdminAiQuotasRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, int]]:
    """更新各套餐每日 AI 配额并写入 Plan 表与审计日志。"""
    await ensure_default_plans_seeded(session)
    plans = {p.code: p for p in (await session.scalars(select(Plan))).all()}
    before = {
        k: int(plans[k].daily_ai_quota)
        for k in ("free", "pro", "elite", "team")
        if k in plans
    }
    after = body.model_dump()
    for k, val in after.items():
        if k in plans:
            plans[k].daily_ai_quota = val
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="ai_quotas_updated",
            resource_type="plan_ai_quotas",
            resource_id="global",
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": after},
        )
    )
    await session.flush()
    return success_response(after)


@router.get(
    "/ai/usage",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)
async def admin_get_ai_usage_costs(
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """统计 ai_calls 表中的 Token 消耗、缓存命中率与美元成本。"""
    rows = (await session.scalars(select(AiCallRecord))).all()
    total_tok = sum(r.total_tokens for r in rows)
    total_cost = sum((r.cost_usd for r in rows), ZERO)
    cache_hits = sum(1 for r in rows if r.cache_hit)
    return success_response(
        {
            "total_calls": len(rows),
            "cache_hits": cache_hits,
            "total_tokens": total_tok,
            "total_cost_usd": format(total_cost, "f"),
        }
    )


async def _load_admin_json(
    request: Request, redis_key: str, state_attr: str, default: dict[str, Any]
) -> dict[str, Any]:
    redis_client = getattr(request.app.state, "redis", None) or getattr(
        request.app.state, "kv_store", None
    )
    if redis_client is not None and hasattr(redis_client, "get"):
        raw = await redis_client.get(redis_key)
        if raw:
            text = raw.decode() if isinstance(raw, bytes) else str(raw)
            parsed: dict[str, Any] = json.loads(text)
            setattr(request.app.state, state_attr, parsed)
            return parsed
    current = getattr(request.app.state, state_attr, None)
    if isinstance(current, dict):
        return current
    return dict(default)


async def _save_admin_json(
    request: Request, redis_key: str, state_attr: str, value: dict[str, Any]
) -> dict[str, Any]:
    setattr(request.app.state, state_attr, value)
    redis_client = getattr(request.app.state, "redis", None) or getattr(
        request.app.state, "kv_store", None
    )
    if redis_client is not None and hasattr(redis_client, "set"):
        await redis_client.set(redis_key, json.dumps(value))
    return value


@router.get(
    "/dashboard",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_permissions("admin:audit:read"))],
)
async def admin_get_dashboard_overview(
    request: Request,
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """运营实时监控总览：统计用户、实盘/模拟盘机器人、订阅 MRR/ARR、私有流与风险状态。"""
    total_users = int((await session.scalar(select(func.count(User.id)))) or 0)
    active_users = int(
        (await session.scalar(select(func.count(User.id)).where(User.is_active.is_(True)))) or 0
    )
    bots = (await session.scalars(select(Bot))).all()
    live_running = sum(
        1
        for b in bots
        if b.environment == AccountEnvironment.LIVE.value and b.status == BotStatus.RUNNING.value
    )
    demo_running = sum(
        1
        for b in bots
        if b.environment != AccountEnvironment.LIVE.value and b.status == BotStatus.RUNNING.value
    )
    abnormal_bots = sum(
        1 for b in bots if b.status in {BotStatus.ERROR.value, BotStatus.CIRCUIT_BROKEN.value}
    )
    subs = (
        await session.scalars(select(Subscription).where(Subscription.status == "active"))
    ).all()
    plans = {p.code: p for p in (await session.scalars(select(Plan))).all()}
    mrr_usdt = ZERO
    for sub in subs:
        plan = plans.get(sub.plan_code)
        if plan is not None:
            if sub.billing_cycle == "annual":
                mrr_usdt += plan.annual_price_usdt / Decimal("12")
            else:
                mrr_usdt += plan.monthly_price_usdt

    accounts_count = int(
        (
            await session.scalar(
                select(func.count(ExchangeAccount.id)).where(ExchangeAccount.status == "active")
            )
        )
        or 0
    )
    markets_count = int(
        (await session.scalar(select(func.count(Market.id)).where(Market.active.is_(True)))) or 0
    )
    ai_calls = (await session.scalars(select(AiCallRecord))).all()
    ai_cost = sum((c.cost_usd for c in ai_calls), ZERO)
    recent_risks = (
        await session.scalars(select(RiskEvent).order_by(RiskEvent.created_at.desc()).limit(20))
    ).all()
    platform_risk = await _get_platform_state(request)

    return success_response(
        {
            "total_users": total_users,
            "active_users": active_users,
            "paid_subscriptions": sum(1 for s in subs if s.plan_code != "free"),
            "mrr_usdt": format(mrr_usdt.quantize(Decimal("0.01")), "f"),
            "arr_usdt": format((mrr_usdt * Decimal("12")).quantize(Decimal("0.01")), "f"),
            "total_bots": len(bots),
            "live_running_bots": live_running,
            "demo_running_bots": demo_running,
            "abnormal_bots": abnormal_bots,
            "active_private_streams": accounts_count,
            "radar_markets_covered": markets_count,
            "ai_calls_count": len(ai_calls),
            "ai_cost_usd": format(ai_cost, "f"),
            "platform_risk": platform_risk,
            "recent_risk_events": [
                {
                    "id": str(ev.id),
                    "severity": ev.severity,
                    "rule_name": ev.rule_code,
                    "decision": ev.decision,
                    "symbol": ev.symbol,
                    "reason": ev.reason,
                    "created_at": ev.occurred_at.isoformat(),
                }
                for ev in recent_risks
            ],
        }
    )


@router.get(
    "/users/{target_user_id}",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_permissions("admin:users:read"))],
)
async def admin_get_user_detail(
    target_user_id: uuid.UUID,
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """查询用户详情：基础资料、脱敏交易所账户、机器人、订阅、登录日志与邀请树。"""
    target = await session.scalar(select(User).where(User.id == target_user_id))
    if target is None:
        raise NotFoundError("目标用户不存在")
    role_rows = (
        await session.scalars(
            select(Role.code)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == target.id)
        )
    ).all()
    accounts = (
        await session.scalars(select(ExchangeAccount).where(ExchangeAccount.user_id == target.id))
    ).all()
    bots = (await session.scalars(select(Bot).where(Bot.user_id == target.id))).all()
    sub = await session.scalar(
        select(Subscription)
        .where(Subscription.user_id == target.id)
        .order_by(Subscription.created_at.desc())
        .limit(1)
    )
    login_logs = (
        await session.scalars(
            select(LoginLog)
            .where(LoginLog.user_id == target.id)
            .order_by(LoginLog.occurred_at.desc())
            .limit(20)
        )
    ).all()
    invites = (
        await session.scalars(select(Invitation).where(Invitation.inviter_user_id == target.id))
    ).all()
    return success_response(
        {
            "user": {
                "id": str(target.id),
                "tenant_id": str(target.tenant_id),
                "email": target.email,
                "display_name": target.display_name,
                "is_active": target.is_active,
                "totp_enabled": target.totp_enabled,
                "roles": list(role_rows),
                "invite_code": target.invite_code,
                "created_at": target.created_at.isoformat(),
            },
            "exchange_accounts": [
                {
                    "id": str(a.id),
                    "exchange": a.exchange,
                    "env": a.env,
                    "label": a.label,
                    "masked_api_key": a.masked_api_key,
                    "status": a.status,
                }
                for a in accounts
            ],
            "bots": [
                {
                    "id": str(b.id),
                    "name": b.name,
                    "symbol": b.symbol,
                    "environment": b.environment,
                    "strategy_code": b.strategy_code,
                    "status": b.status,
                }
                for b in bots
            ],
            "subscription": (
                {
                    "id": str(sub.id),
                    "plan_code": sub.plan_code,
                    "status": sub.status,
                    "billing_cycle": sub.billing_cycle,
                    "expires_at": sub.expires_at.isoformat() if sub.expires_at else None,
                }
                if sub is not None
                else None
            ),
            "login_logs": [
                {
                    "id": str(log.id),
                    "ip_address": log.ip_address,
                    "geo_country": log.geo_country,
                    "success": log.success,
                    "is_anomalous_location": log.is_anomalous_location,
                    "occurred_at": log.occurred_at.isoformat(),
                }
                for log in login_logs
            ],
            "invites": [
                {
                    "id": str(inv.id),
                    "invitee_user_id": str(inv.invitee_user_id) if inv.invitee_user_id else None,
                    "status": inv.status,
                    "level": inv.level,
                }
                for inv in invites
            ],
        }
    )


class AdminBanUserRequest(BaseModel):
    is_active: bool
    reason: str = Field(default="管理员风控处置", min_length=1, max_length=255)


@router.post(
    "/users/{target_user_id}/ban",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_set_user_active(
    target_user_id: uuid.UUID,
    body: AdminBanUserRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """封禁或解封用户账号（写 before/after 审计日志并停用运行中机器人）。"""
    target = await session.scalar(select(User).where(User.id == target_user_id))
    if target is None:
        raise NotFoundError("目标用户不存在")
    before = {"is_active": target.is_active}
    target.is_active = body.is_active
    if not body.is_active:
        bots = (
            await session.scalars(
                select(Bot).where(Bot.user_id == target.id, Bot.status == BotStatus.RUNNING.value)
            )
        ).all()
        for b in bots:
            b.status = BotStatus.PAUSED.value
    after = {"is_active": target.is_active, "reason": body.reason}
    session.add(
        AuditLog(
            tenant_id=target.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="user_ban" if not body.is_active else "user_unban",
            resource_type="user",
            resource_id=str(target.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": after},
        )
    )
    return success_response({"user_id": str(target.id), "is_active": target.is_active})


class AdminAssignPlanRequest(BaseModel):
    plan_code: Literal["free", "pro", "elite", "team"]
    billing_cycle: Literal["monthly", "annual"] = "monthly"


@router.post(
    "/users/{target_user_id}/plan",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_adjust_user_plan(
    target_user_id: uuid.UUID,
    body: AdminAssignPlanRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """调整目标用户的套餐订阅等级并记录审计变更。"""
    target = await session.scalar(select(User).where(User.id == target_user_id))
    if target is None:
        raise NotFoundError("目标用户不存在")
    sub = await session.scalar(
        select(Subscription)
        .where(Subscription.user_id == target.id)
        .order_by(Subscription.created_at.desc())
        .limit(1)
    )
    before = {
        "plan_code": sub.plan_code if sub else "free",
        "status": sub.status if sub else "none",
    }
    if sub is None:
        sub = Subscription(
            tenant_id=target.tenant_id,
            user_id=target.id,
            plan_code=body.plan_code,
            status="active",
            billing_cycle=body.billing_cycle,
            starts_at=utc_now(),
        )
        session.add(sub)
    else:
        sub.plan_code = body.plan_code
        sub.billing_cycle = body.billing_cycle
        sub.status = "active"
    await session.flush()
    after = {"plan_code": sub.plan_code, "billing_cycle": sub.billing_cycle, "status": sub.status}
    session.add(
        AuditLog(
            tenant_id=target.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="user_plan_adjusted",
            resource_type="subscription",
            resource_id=str(sub.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": after},
        )
    )
    return success_response({"user_id": str(target.id), **after})


@router.post(
    "/users/{target_user_id}/reset-2fa",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.SUPPORT)),
        Depends(require_admin_totp),
    ],
)
async def admin_reset_user_2fa(
    target_user_id: uuid.UUID,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """客服/超级管理员在核验工单后重置用户 2FA（禁用 TOTP 并清空旧密钥）。"""
    target = await session.scalar(select(User).where(User.id == target_user_id))
    if target is None:
        raise NotFoundError("目标用户不存在")
    before = {"totp_enabled": target.totp_enabled}
    target.totp_enabled = False
    target.totp_secret_encrypted = None
    target.totp_recovery_codes_hash = []
    session.add(
        AuditLog(
            tenant_id=target.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="user_2fa_reset",
            resource_type="user",
            resource_id=str(target.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": {"totp_enabled": False}},
        )
    )
    return success_response({"user_id": str(target.id), "totp_enabled": False})


@router.get(
    "/bots",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR, RoleCode.SUPPORT))
    ],
)
async def admin_list_all_bots(
    status_filter: str | None = Query(default=None, alias="status"),
    exchange: str | None = Query(default=None),
    strategy_code: str | None = Query(default=None),
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """全局机器人监控列表（支持按状态、交易所与策略筛选）。"""
    stmt = select(Bot).order_by(Bot.updated_at.desc()).limit(200)
    if status_filter:
        stmt = stmt.where(Bot.status == status_filter)
    if exchange:
        stmt = stmt.where(Bot.exchange == exchange)
    if strategy_code:
        stmt = stmt.where(Bot.strategy_code == strategy_code)
    rows = (await session.scalars(stmt)).all()
    user_ids = list({b.user_id for b in rows})
    user_emails: dict[uuid.UUID, str] = {}
    if user_ids:
        u_rows = (
            await session.execute(select(User.id, User.email).where(User.id.in_(user_ids)))
        ).all()
        user_emails = {uid: str(email) for uid, email in u_rows}
    return success_response(
        [
            {
                "id": str(b.id),
                "user_id": str(b.user_id),
                "user_email": user_emails.get(b.user_id, str(b.user_id)),
                "name": b.name,
                "exchange": b.exchange,
                "environment": b.environment,
                "symbol": b.symbol,
                "strategy_code": b.strategy_code,
                "trading_mode": b.trading_mode,
                "status": b.status,
                "allocated_equity_usdt": format(b.allocated_equity_usdt, "f"),
                "current_equity_usdt": format(b.current_equity_usdt, "f"),
                "realized_pnl_usdt": format(b.realized_pnl_usdt, "f"),
                "unrealized_pnl_usdt": format(b.unrealized_pnl_usdt, "f"),
                "total_pnl_usdt": format(b.realized_pnl_usdt + b.unrealized_pnl_usdt, "f"),
                "daily_pnl_usdt": format(b.daily_pnl_usdt, "f"),
                "max_drawdown_pct": format(b.max_drawdown_pct, "f"),
                "updated_at": b.updated_at.isoformat() if b.updated_at else None,
            }
            for b in rows
        ]
    )


class AdminForceBotRequest(BaseModel):
    action: Literal["pause", "stop"]
    reason: str = Field(default="管理员强制管控", min_length=1, max_length=255)


@router.post(
    "/bots/{bot_id}/force-control",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_force_control_bot(
    bot_id: uuid.UUID,
    body: AdminForceBotRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台强制暂停或停止任意异常机器人，并向执行队列广播指令。"""
    bot = await session.scalar(select(Bot).where(Bot.id == bot_id))
    if bot is None:
        raise NotFoundError("机器人不存在")
    before = {"status": bot.status}
    bot.status = BotStatus.PAUSED.value if body.action == "pause" else BotStatus.STOPPED.value
    after = {"status": bot.status, "reason": body.reason}

    redis_client = getattr(request.app.state, "bot_command_redis", None) or getattr(
        request.app.state, "kv_store", None
    )
    if redis_client is not None and hasattr(redis_client, "xadd"):
        cmd = {
            "command_id": uuid.uuid4().hex,
            "bot_id": str(bot.id),
            "action": body.action,
            "params": {},
            "reason": f"admin_force:{body.reason}",
            "issued_at_ms": to_utc_ms(utc_now()),
        }
        sig_params = inspect.signature(redis_client.xadd).parameters
        if "maxlen" in sig_params:
            await redis_client.xadd(
                "alphalynx:bot:commands",
                {"command": json.dumps(cmd, separators=(",", ":"))},
                maxlen=get_api_settings(request).redis_stream_maxlen,
                approximate=True,
            )
        else:
            await redis_client.xadd(
                "alphalynx:bot:commands",
                {"command": json.dumps(cmd, separators=(",", ":"))},
            )

    session.add(
        AuditLog(
            tenant_id=bot.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action=f"bot_force_{body.action}",
            resource_type="bot",
            resource_id=str(bot.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": after},
        )
    )
    return success_response({"id": str(bot.id), "status": bot.status})


class AdminStrategyPatchRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    default_params: dict[str, Any] | None = None
    enabled: bool | None = None
    allowed_plans: list[str] | None = None
    allowed_modes: list[str] | None = None
    sort_order: int | None = None


@router.get(
    "/strategies",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)
async def admin_list_strategies(request: Request) -> ApiResponse[list[dict[str, Any]]]:
    """查询全量已注册策略、自定义策略及后台上下架/套餐/排序覆写配置。"""
    reg = importlib.import_module("alphalynx_engine.core.registry").get_strategy_registry()
    items: list[dict[str, Any]] = reg.list_strategies()
    overrides = await _load_admin_json(
        request, "admin:strategies:overrides", "admin_strategy_overrides", {}
    )
    custom_map = await _load_admin_json(
        request, "admin:strategies:custom", "admin_strategy_custom", {}
    )
    seen_codes: set[str] = set()
    merged: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        code = str(item.get("strategy_key") or item.get("code") or "")
        seen_codes.add(code)
        ov = dict(overrides.get(code, {}))
        desc_fallback = (
            ov.get("description")
            or item.get("description")
            or item.get("summary")
            or f"{item.get('category', 'quant')} · {', '.join(item.get('suitable_regimes', []) or ['all'])}"
        )
        merged.append(
            {
                **item,
                "is_custom": False,
                "name": ov.get("name", item.get("name", code)),
                "description": desc_fallback,
                "default_params": ov.get("default_params", item.get("default_params", {})),
                "enabled": ov.get("enabled", True),
                "allowed_plans": ov.get("allowed_plans", ["free", "pro", "elite", "team"]),
                "allowed_modes": ov.get(
                    "allowed_modes", item.get("allowed_modes", ["steady", "balanced", "aggressive"])
                ),
                "sort_order": ov.get("sort_order", idx + 1),
            }
        )
    for code, raw in custom_map.items():
        if code in seen_codes or not isinstance(raw, dict):
            continue
        ov = dict(overrides.get(code, {}))
        merged.append(
            {
                "strategy_key": code,
                "code": code,
                "category": raw.get("category", "custom"),
                "is_custom": True,
                "name": ov.get("name", raw.get("name", code)),
                "description": ov.get("description", raw.get("description", "")),
                "default_params": ov.get("default_params", raw.get("default_params", {})),
                "enabled": ov.get("enabled", raw.get("enabled", True)),
                "allowed_plans": ov.get("allowed_plans", raw.get("allowed_plans", ["free", "pro", "elite", "team"])),
                "allowed_modes": ov.get("allowed_modes", raw.get("allowed_modes", ["steady", "balanced", "aggressive"])),
                "sort_order": ov.get("sort_order", raw.get("sort_order", 100)),
            }
        )
    merged.sort(key=lambda x: int(x.get("sort_order", 999)))
    return success_response(merged)


class AdminCreateStrategyRequest(BaseModel):
    strategy_key: str = Field(min_length=2, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    category: str = Field(default="custom", max_length=48)
    default_params: dict[str, Any] = Field(default_factory=dict)
    allowed_plans: list[str] = Field(default_factory=lambda: ["free", "pro", "elite", "team"])
    allowed_modes: list[str] = Field(default_factory=lambda: ["steady", "balanced", "aggressive"])
    sort_order: int = Field(default=100, ge=1, le=9999)
    enabled: bool = True


@router.post(
    "/strategies",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_create_strategy(
    body: AdminCreateStrategyRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台新增自定义策略模板配置（可随时上下架与编辑参数）。"""
    code = body.strategy_key.strip().lower()
    reg = importlib.import_module("alphalynx_engine.core.registry").get_strategy_registry()
    builtin_codes = {str(s.get("strategy_key") or s.get("code") or "") for s in reg.list_strategies()}
    custom_map = await _load_admin_json(
        request, "admin:strategies:custom", "admin_strategy_custom", {}
    )
    if code in builtin_codes or code in custom_map:
        raise ConflictError(f"策略代码已存在: {code}")
    entry = {
        "strategy_key": code,
        "code": code,
        "name": body.name.strip(),
        "description": body.description.strip(),
        "category": body.category.strip(),
        "default_params": body.default_params,
        "allowed_plans": body.allowed_plans,
        "allowed_modes": body.allowed_modes,
        "sort_order": body.sort_order,
        "enabled": body.enabled,
        "is_custom": True,
    }
    custom_map[code] = entry
    await _save_admin_json(request, "admin:strategies:custom", "admin_strategy_custom", custom_map)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="strategy_created",
            resource_type="strategy",
            resource_id=code,
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": None, "after": entry},
        )
    )
    return success_response(entry)


@router.delete(
    "/strategies/{strategy_code}",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_delete_custom_strategy(
    strategy_code: str,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """删除后台自定义添加的策略模板（内置策略不可删除，仅可下架）。"""
    code = strategy_code.strip().lower()
    custom_map = await _load_admin_json(
        request, "admin:strategies:custom", "admin_strategy_custom", {}
    )
    if code not in custom_map:
        raise NotFoundError("仅支持删除自定义策略，内置策略请使用下架")
    before = custom_map.pop(code)
    await _save_admin_json(request, "admin:strategies:custom", "admin_strategy_custom", custom_map)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="strategy_deleted",
            resource_type="strategy",
            resource_id=code,
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": None},
        )
    )
    return success_response({"deleted": True, "strategy_code": code})


@router.patch(
    "/strategies/{strategy_code}",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_patch_strategy(
    strategy_code: str,
    body: AdminStrategyPatchRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台管理策略上下架、名称文案、默认参数、可用套餐、允许模式与排序权重。"""
    overrides = await _load_admin_json(
        request, "admin:strategies:overrides", "admin_strategy_overrides", {}
    )
    before = dict(
        overrides.get(
            strategy_code, {"enabled": True, "allowed_plans": ["free", "pro", "elite", "team"]}
        )
    )
    after = dict(before)
    if body.name is not None:
        after["name"] = body.name
    if body.description is not None:
        after["description"] = body.description
    if body.default_params is not None:
        after["default_params"] = body.default_params
    if body.enabled is not None:
        after["enabled"] = body.enabled
    if body.allowed_plans is not None:
        after["allowed_plans"] = body.allowed_plans
    if body.allowed_modes is not None:
        after["allowed_modes"] = body.allowed_modes
    if body.sort_order is not None:
        after["sort_order"] = body.sort_order
    overrides[strategy_code] = after
    await _save_admin_json(
        request, "admin:strategies:overrides", "admin_strategy_overrides", overrides
    )
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="strategy_config_updated",
            resource_type="strategy",
            resource_id=strategy_code,
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": after},
        )
    )
    return success_response({"strategy_code": strategy_code, **after})


@router.get(
    "/radar/config",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)
async def admin_get_radar_config(
    request: Request,
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """读取雷达质量过滤阈值、因子权重、黑名单及近期信号数量统计。"""
    quality = dict(
        getattr(request.app.state, "radar_quality_config", None)
        or {
            "min_volume_24h_usdt": "2000000",
            "max_spread_pct": "0.25",
            "min_depth_2pct_usdt": "25000",
            "min_listing_days": 14,
            "max_spike_5m_pct": "12",
            "delisting_symbols": [],
            "watchlist_symbols": [],
            "platform_blacklist": [],
        }
    )
    weights = dict(
        getattr(request.app.state, "radar_scoring_weights", None)
        or {
            "momentum_weight": "0.25",
            "volume_anomaly_weight": "0.20",
            "breakout_weight": "0.15",
            "volatility_weight": "0.10",
            "funding_arb_weight": "0.10",
            "orderbook_micro_weight": "0.10",
            "liquidation_anomaly_weight": "0.05",
            "spread_basis_weight": "0.05",
        }
    )
    opps_count = int((await session.scalar(select(func.count(RadarOpportunity.id)))) or 0)
    events_count = int((await session.scalar(select(func.count(RadarEventRecord.id)))) or 0)
    tier_visibility = await _load_admin_json(
        request,
        "admin:radar:tier_visibility",
        "radar_tier_visibility",
        {
            "free_delay_min": 5,
            "free_top_n": 10,
            "pro_realtime": True,
            "elite_custom_filters": True,
        },
    )
    return success_response(
        {
            "quality_filter": quality,
            "scoring_weights": weights,
            "tier_visibility": tier_visibility,
            "opportunities_count": opps_count,
            "events_count": events_count,
        }
    )


class AdminRadarTierVisibilityRequest(BaseModel):
    free_delay_min: int = Field(ge=0, le=60)
    free_top_n: int = Field(ge=1, le=200)
    pro_realtime: bool = True
    elite_custom_filters: bool = True


@router.put(
    "/radar/tier-visibility",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_update_radar_tier_visibility(
    body: AdminRadarTierVisibilityRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """保存雷达各订阅等级可见范围与延迟配置。"""
    before = await _load_admin_json(
        request, "admin:radar:tier_visibility", "radar_tier_visibility", {}
    )
    after = body.model_dump()
    await _save_admin_json(request, "admin:radar:tier_visibility", "radar_tier_visibility", after)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="radar_tier_visibility_updated",
            resource_type="radar_config",
            resource_id="tier_visibility",
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": after},
        )
    )
    return success_response(after)


@router.get(
    "/ai/config",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)
async def admin_get_ai_provider_config(request: Request) -> ApiResponse[dict[str, Any]]:
    """读取当前 AI 模型提供商脱敏配置（绝不返回明文 API Key）。"""
    cfg = await _load_admin_json(
        request,
        "admin:ai:provider_config",
        "ai_provider_config",
        {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "chat_model": "deepseek-chat",
            "reasoner_model": "deepseek-reasoner",
            "timeout_seconds": 20.0,
            "api_key_configured": bool(get_api_settings(request).deepseek_api_key),
            "api_key_masked": "****env" if get_api_settings(request).deepseek_api_key else "",
        },
    )
    return success_response(
        {k: v for k, v in cfg.items() if k not in {"api_key", "api_key_encrypted"}}
    )


@router.get(
    "/finance/overview",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)
async def admin_get_finance_overview(
    request: Request,
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """财务管理总览：套餐列表、近期订单、提现审核队列、经纪商返佣与优惠码。"""
    plans = (await session.scalars(select(Plan).order_by(Plan.sort_order.asc()))).all()
    orders = (
        await session.scalars(
            select(PaymentOrder).order_by(PaymentOrder.created_at.desc()).limit(50)
        )
    ).all()
    withdrawals = (
        await session.scalars(
            select(CommissionWithdrawal).order_by(CommissionWithdrawal.created_at.desc()).limit(50)
        )
    ).all()
    rebates = (
        await session.scalars(
            select(BrokerRebateRecord).order_by(BrokerRebateRecord.executed_at.desc()).limit(50)
        )
    ).all()
    promos = await _load_admin_json(request, "admin:finance:promos", "admin_promos", {"items": []})
    referral_configs = await ensure_referral_configs_seeded(session)
    return success_response(
        {
            "plans": [
                {
                    "code": p.code,
                    "name": p.name,
                    "monthly_price_usdt": format(p.monthly_price_usdt, "f"),
                    "annual_price_usdt": format(p.annual_price_usdt, "f"),
                    "max_active_bots": p.max_active_bots,
                    "daily_ai_quota": p.daily_ai_quota,
                    "max_backtest_days": p.max_backtest_days,
                    "backtest_concurrency": p.backtest_concurrency,
                    "allow_live_trading": p.allow_live_trading,
                    "allow_options": p.allow_options,
                    "allow_arbitrage": p.allow_arbitrage,
                    "is_active": p.is_active,
                }
                for p in plans
            ],
            "referral_rules": [
                {
                    "level": c.level,
                    "rate_pct": format(c.rate_pct, "f"),
                    "freeze_days": c.freeze_days,
                    "min_withdraw_usdt": format(c.min_withdraw_usdt, "f"),
                    "is_active": c.is_active,
                }
                for c in sorted(referral_configs, key=lambda x: x.level)
            ],
            "orders": [
                {
                    "id": str(o.id),
                    "order_no": o.order_no,
                    "plan_code": o.plan_code,
                    "amount_usdt": format(o.amount_usdt, "f"),
                    "network": o.network,
                    "provider": o.provider,
                    "status": o.status,
                    "created_at": o.created_at.isoformat(),
                }
                for o in orders
            ],
            "withdrawals": [
                {
                    "id": str(w.id),
                    "user_id": str(w.user_id),
                    "amount_usdt": format(w.amount_usdt, "f"),
                    "network": w.network,
                    "address": w.wallet_address,
                    "status": w.status,
                    "created_at": w.created_at.isoformat(),
                }
                for w in withdrawals
            ],
            "broker_rebates": [
                {
                    "id": str(r.id),
                    "exchange": r.exchange,
                    "broker_tag": r.broker_tag,
                    "symbol": r.symbol,
                    "volume_usdt": format(r.notional_usdt, "f"),
                    "fee_usdt": format(r.fee_usdt, "f"),
                    "rebate_usdt": format(r.estimated_rebate_usdt, "f"),
                }
                for r in rebates
            ],
            "promos": promos.get("items", []),
        }
    )


class AdminPromoRequest(BaseModel):
    code: str = Field(min_length=3, max_length=32)
    discount_pct: int = Field(ge=1, le=90)
    max_uses: int = Field(default=100, ge=1, le=100000)
    is_active: bool = True


@router.post(
    "/finance/promos",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_upsert_promo(
    body: AdminPromoRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """创建或更新套餐优惠码并写入审计日志。"""
    state = await _load_admin_json(request, "admin:finance:promos", "admin_promos", {"items": []})
    items = list(state.get("items", []))
    before = [p for p in items if p.get("code") == body.code.upper()]
    items = [p for p in items if p.get("code") != body.code.upper()]
    entry = {
        "code": body.code.strip().upper(),
        "discount_pct": body.discount_pct,
        "max_uses": body.max_uses,
        "is_active": body.is_active,
    }
    items.insert(0, entry)
    await _save_admin_json(request, "admin:finance:promos", "admin_promos", {"items": items})
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="promo_upserted",
            resource_type="promo_code",
            resource_id=entry["code"],
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before[0] if before else None, "after": entry},
        )
    )
    return success_response(items)


@router.delete(
    "/finance/promos/{promo_code}",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_delete_promo(
    promo_code: str,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """删除指定优惠码并写审计日志。"""
    target_code = promo_code.strip().upper()
    state = await _load_admin_json(request, "admin:finance:promos", "admin_promos", {"items": []})
    items = [p for p in state.get("items", []) if p.get("code") != target_code]
    await _save_admin_json(request, "admin:finance:promos", "admin_promos", {"items": items})
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="promo_deleted",
            resource_type="promo_code",
            resource_id=target_code,
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": {"code": target_code}, "after": None},
        )
    )
    return success_response(items)


_DEFAULT_CONTENT: dict[str, Any] = {
    "announcements": [
        {
            "id": "ann-001",
            "title": "OKX 模拟盘 & Binance Testnet 全链路实时流上线",
            "level": "info",
            "published": True,
            "pinned": True,
            "date": "2026-12-14",
            "content": "支持多交易所模拟盘零门槛体验与 7x24 自动纪律执行。",
        }
    ],
    "landing_stats": {
        "covered_pairs": "5,000+",
        "push_latency_p95": "< 500ms",
        "exchanges_connected": "OKX / Binance + 7 CCXT",
        "banner_text": "AlphaLynx · 灵犀 1.0 全实时量化控制台已上线",
        "hero_title": "洞见先机，纪律执行",
        "hero_subtitle": "AI 多专家智囊团 + 全市场机会雷达 + Lynx Shield 硬核风控一票否决",
    },
    "legal_versions": {
        "terms": "v1.0",
        "privacy": "v1.0",
        "risk_disclosure": "v1.0",
    },
    "faqs": [
        {
            "id": "faq-1",
            "question": "AlphaLynx 是否托管用户资金？",
            "answer": "绝不托管。所有交易所 API Key 仅授予读取与交易权限，强制禁用提现权限并采用 AES-256-GCM 信封加密存储。",
        },
        {
            "id": "faq-2",
            "question": "新手如何零风险开始？",
            "answer": "支持绑定 OKX / Binance / Bybit 官方模拟盘，使用免费版即可零门槛验证策略表现。",
        },
    ],
}


@router.get(
    "/content",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR, RoleCode.SUPPORT))
    ],
)
async def admin_get_content(request: Request) -> ApiResponse[dict[str, Any]]:
    """读取平台公告、落地页可配置数据、FAQ 与法律文本版本号。"""
    loaded = await _load_admin_json(
        request, "admin:content:state", "admin_content_state", _DEFAULT_CONTENT
    )
    return success_response(
        {
            **_DEFAULT_CONTENT,
            **loaded,
            "landing_stats": {
                **_DEFAULT_CONTENT["landing_stats"],
                **(loaded.get("landing_stats") or {}),
            },
            "legal_versions": {
                **_DEFAULT_CONTENT["legal_versions"],
                **(loaded.get("legal_versions") or {}),
            },
        }
    )


class AdminContentUpdateRequest(BaseModel):
    announcements: list[dict[str, Any]]
    landing_stats: dict[str, str]
    legal_versions: dict[str, str]
    faqs: list[dict[str, Any]] = Field(default_factory=list)


@router.put(
    "/content",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_update_content(
    body: AdminContentUpdateRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """更新平台公告、落地页区块与合规法律文本版本并写审计日志。"""
    before = await _load_admin_json(
        request, "admin:content:state", "admin_content_state", _DEFAULT_CONTENT
    )
    after = body.model_dump()
    await _save_admin_json(request, "admin:content:state", "admin_content_state", after)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="content_updated",
            resource_type="cms_content",
            resource_id="global",
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": after},
        )
    )
    return success_response(after)


@router.get(
    "/ai/providers",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)
async def admin_list_ai_providers(request: Request) -> ApiResponse[list[dict[str, Any]]]:
    """列出全部支持的 AI 提供商及其 Key 配置状态（脱敏展示）。"""
    from alphalynx_engine.ai.client import PROVIDER_PRESETS

    s = get_api_settings(request)
    key_map = {
        "deepseek": s.deepseek_api_key,
        "qwen": s.qwen_api_key,
        "glm": s.glm_api_key,
        "kimi": s.kimi_api_key,
        "minimax": s.minimax_api_key,
        "siliconflow": s.siliconflow_api_key,
        "hunyuan": s.hunyuan_secret_key,
        "baidu": s.baidu_api_key,
        "mimo": s.mimo_api_key,
        "agnes": s.agnes_api_key,
        "nvidia": s.nvidia_api_key,
        "openai": s.openai_api_key,
        "claude": s.anthropic_api_key,
        "gemini": s.gemini_api_key,
        "cohere": s.cohere_api_key,
        "together": s.together_api_key,
        "local": s.ollama_base_url,
    }
    custom_overrides = await _load_admin_json(
        request, "admin:ai:provider_overrides", "admin_ai_provider_overrides", {}
    )
    out: list[dict[str, Any]] = []
    for pid, preset in PROVIDER_PRESETS.items():
        raw = key_map.get(pid)
        val = raw.get_secret_value() if hasattr(raw, "get_secret_value") else str(raw or "")
        ov = custom_overrides.get(pid) or {}
        has_key = bool(val.strip()) or bool(ov.get("api_key_configured"))
        masked = ov.get("api_key_masked") or (f"****{val.strip()[-4:]}" if len(val.strip()) >= 4 else "")
        out.append(
            {
                "provider": pid,
                "base_url": ov.get("base_url") or preset.get("base_url", ""),
                "chat_model": ov.get("chat_model") or preset.get("chat_model", ""),
                "reasoner_model": ov.get("reasoner_model") or preset.get("reasoner_model", ""),
                "api_key_configured": has_key,
                "api_key_masked": masked,
                "is_active": pid == s.ai_provider,
            }
        )
    return success_response(out)


@router.get(
    "/system/overview",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_permissions("admin:audit:read"))],
)
async def admin_get_system_overview(
    request: Request,
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """系统运维状态总览：出口 IP 白名单、安全策略、RBAC 角色与可调系统参数。"""
    settings = get_api_settings(request)
    roles = (await session.scalars(select(Role))).all()
    defaults = {
        "max_orders_per_minute": 120,
        "reconcile_interval_seconds": int(settings.private_reconcile_interval_seconds),
        "centrifugo_batch_ms": 150,
        "maintenance_mode": False,
        "admin_require_2fa": bool(getattr(settings, "admin_require_2fa", False)),
        "allow_public_registration": True,
        "require_invite_code": False,
        "login_max_failed_attempts": int(settings.login_max_failed_attempts),
        "login_lockout_minutes": int(settings.login_lockout_minutes),
        "jwt_access_token_expire_minutes": int(settings.jwt_access_token_expire_minutes),
        "exchange_http_timeout_seconds": float(settings.exchange_http_timeout_seconds),
        "exchange_max_retries": int(settings.exchange_max_retries),
        "circuit_breaker_failure_threshold": int(settings.circuit_breaker_failure_threshold),
        "circuit_breaker_recovery_seconds": float(settings.circuit_breaker_recovery_seconds),
        "default_locale": "zh-CN",
        "brand_name": "AlphaLynx · 灵犀",
        "brand_slogan": "洞见先机，纪律执行 / See the Alpha. Trade with Discipline.",
    }
    loaded_params = await _load_admin_json(
        request, "admin:system:params", "admin_system_params", defaults
    )
    params = {**defaults, **loaded_params}
    egress_ips = params.get("egress_ips") or list(settings.platform_egress_ips)
    allowlist = params.get("admin_ip_allowlist")
    if allowlist is None:
        allowlist = list(settings.admin_ip_allowlist)
    return success_response(
        {
            "environment": settings.env,
            "egress_ips": list(egress_ips),
            "admin_ip_allowlist": list(allowlist),
            "admin_require_2fa": bool(
                params.get("admin_require_2fa", getattr(settings, "admin_require_2fa", False))
            ),
            "roles": [{"code": r.code, "name": r.name} for r in roles],
            "params": params,
        }
    )


@router.get(
    "/system/integrations",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_permissions("admin:audit:read"))],
)
async def admin_get_system_integrations(request: Request) -> ApiResponse[dict[str, Any]]:
    """展示当前系统接入的模型、数据源、通知通道、R2 存储与隧道状态（脱敏展示并支持编辑）。"""
    s = get_api_settings(request)

    def _has_secret(val: Any) -> bool:
        if hasattr(val, "get_secret_value"):
            return bool(str(val.get_secret_value()).strip())
        return bool(str(val or "").strip())

    def _mask_secret(val: Any) -> str:
        raw = val.get_secret_value() if hasattr(val, "get_secret_value") else str(val or "")
        raw = raw.strip()
        return f"****{raw[-4:]}" if len(raw) >= 4 else ("已配置" if raw else "")

    return success_response(
        {
            "kms_provider": s.kms_provider,
            "vault_addr": s.vault_addr,
            "r2_storage": {
                "configured": bool(s.datahub_s3_bucket and s.datahub_s3_endpoint),
                "bucket": s.datahub_s3_bucket,
                "endpoint": s.datahub_s3_endpoint,
                "access_key_masked": _mask_secret(s.datahub_s3_access_key),
                "secret_key_configured": _has_secret(s.datahub_s3_secret_key),
            },
            "cloudflare_tunnel": {
                "configured": bool(s.cloudflare_account_id and _has_secret(s.cloudflare_api_token)),
                "account_id": s.cloudflare_account_id,
                "domain": s.cloudflare_tunnel_domain,
                "api_token_masked": _mask_secret(s.cloudflare_api_token),
            },
            "notifications": {
                "smtp_163": bool(s.smtp_host and s.smtp_username and _has_secret(s.smtp_password)),
                "smtp_host": s.smtp_host,
                "smtp_port": s.smtp_port,
                "smtp_username": s.smtp_username,
                "smtp_from": s.smtp_username or s.email_from,
                "smtp_password_masked": _mask_secret(s.smtp_password),
                "feishu_webhook": bool(s.feishu_webhook_url),
                "feishu_webhook_url": s.feishu_webhook_url,
                "feishu_app": bool(s.feishu_app_id and _has_secret(s.feishu_app_secret)),
                "feishu_app_id": s.feishu_app_id,
                "telegram_bot": _has_secret(s.telegram_bot_token),
                "telegram_bot_masked": _mask_secret(s.telegram_bot_token),
                "telegram_chat_id": s.telegram_chat_id,
                "telegram_group_id": s.telegram_group_id,
            },
            "payments": {
                "nowpayments_configured": _has_secret(s.nowpayments_api_key),
                "nowpayments_masked": _mask_secret(s.nowpayments_api_key),
                "stripe_configured": _has_secret(s.stripe_api_key),
                "stripe_masked": _mask_secret(s.stripe_api_key),
                "sandbox_stub_enabled": bool(s.payment_sandbox_stub_enabled),
            },
            "oauth_and_brokers": {
                "google_oauth_client_id": s.google_oauth_client_id,
                "google_oauth_secret_configured": _has_secret(s.google_oauth_client_secret),
                "google_oauth_redirect_uri": s.google_oauth_redirect_uri,
                "okx_broker_tag": s.okx_broker_tag,
                "binance_broker_id": s.binance_broker_id,
            },
            "ai_providers": {
                "deepseek": _has_secret(s.deepseek_api_key),
                "qwen": _has_secret(s.qwen_api_key),
                "glm": _has_secret(s.glm_api_key),
                "kimi": _has_secret(s.kimi_api_key),
                "minimax": _has_secret(s.minimax_api_key),
                "siliconflow": _has_secret(s.siliconflow_api_key),
                "hunyuan": bool(s.hunyuan_secret_id and _has_secret(s.hunyuan_secret_key)),
                "baidu": _has_secret(s.baidu_api_key),
                "mimo": _has_secret(s.mimo_api_key),
                "agnes": _has_secret(s.agnes_api_key),
                "nvidia": _has_secret(s.nvidia_api_key),
                "openai": _has_secret(s.openai_api_key),
                "claude": _has_secret(s.anthropic_api_key),
                "gemini": _has_secret(s.gemini_api_key),
                "cohere": _has_secret(s.cohere_api_key),
                "together": _has_secret(s.together_api_key),
                "ollama": bool(s.ollama_base_url),
            },
            "datahub_sources": {
                "coingecko": _has_secret(s.coingecko_api_key),
                "coinmarketcap": _has_secret(s.coinmarketcap_api_key),
                "coinglass": _has_secret(s.coinglass_api_key),
                "etherscan": _has_secret(s.etherscan_api_key),
                "solscan": _has_secret(s.solscan_api_key),
                "oklink": _has_secret(s.oklink_api_key),
                "dune": _has_secret(s.dune_api_key),
                "alphavantage": _has_secret(s.alphavantage_api_key),
                "finnhub": _has_secret(s.finnhub_api_key),
                "polygon": _has_secret(s.polygon_api_key),
                "twelvedata": _has_secret(s.twelvedata_api_key),
                "fred": _has_secret(s.fred_api_key),
                "alpaca_paper": bool(
                    _has_secret(s.alpaca_api_key) and _has_secret(s.alpaca_api_secret)
                ),
            },
        }
    )


class AdminIntegrationsUpdateRequest(BaseModel):
    datahub_s3_bucket: str | None = None
    datahub_s3_endpoint: str | None = None
    datahub_s3_access_key: str | None = None
    datahub_s3_secret_key: str | None = None
    cloudflare_account_id: str | None = None
    cloudflare_api_token: str | None = None
    cloudflare_tunnel_domain: str | None = None
    smtp_host: str | None = None
    smtp_port: int | None = Field(default=None, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: str | None = None
    email_from: str | None = None
    feishu_webhook_url: str | None = None
    feishu_app_id: str | None = None
    feishu_app_secret: str | None = None
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    telegram_group_id: str | None = None
    google_oauth_client_id: str | None = None
    google_oauth_client_secret: str | None = None
    google_oauth_redirect_uri: str | None = None
    okx_broker_tag: str | None = None
    binance_broker_id: str | None = None
    nowpayments_api_key: str | None = None
    nowpayments_ipn_secret: str | None = None
    stripe_api_key: str | None = None
    stripe_webhook_secret: str | None = None
    payment_sandbox_stub_enabled: bool | None = None
    datahub_keys: dict[str, str] | None = None
    ai_keys: dict[str, str] | None = None


@router.put(
    "/system/integrations",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN)),
        Depends(require_admin_totp),
    ],
)
async def admin_update_system_integrations(
    body: AdminIntegrationsUpdateRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """超级管理员在线编辑与添加存储、通知、支付、OAuth、数据源与 AI 密钥集成配置。"""
    s = get_api_settings(request)
    updated_fields: list[str] = []

    plain_fields = (
        "datahub_s3_bucket",
        "datahub_s3_endpoint",
        "cloudflare_account_id",
        "cloudflare_tunnel_domain",
        "smtp_host",
        "smtp_port",
        "smtp_username",
        "email_from",
        "feishu_webhook_url",
        "feishu_app_id",
        "telegram_chat_id",
        "telegram_group_id",
        "google_oauth_client_id",
        "google_oauth_redirect_uri",
        "okx_broker_tag",
        "binance_broker_id",
        "payment_sandbox_stub_enabled",
    )
    for fname in plain_fields:
        val = getattr(body, fname)
        if val is not None:
            setattr(s, fname, val.strip() if isinstance(val, str) else val)
            updated_fields.append(fname)

    secret_fields = (
        "datahub_s3_access_key",
        "datahub_s3_secret_key",
        "cloudflare_api_token",
        "smtp_password",
        "feishu_app_secret",
        "telegram_bot_token",
        "google_oauth_client_secret",
        "nowpayments_api_key",
        "nowpayments_ipn_secret",
        "stripe_api_key",
        "stripe_webhook_secret",
    )
    for fname in secret_fields:
        val = getattr(body, fname)
        if val is not None and val.strip():
            setattr(s, fname, SecretStr(val.strip()))
            updated_fields.append(f"{fname}:[REDACTED]")

    datahub_attr_map = {
        "coingecko": "coingecko_api_key",
        "coinmarketcap": "coinmarketcap_api_key",
        "coinglass": "coinglass_api_key",
        "etherscan": "etherscan_api_key",
        "solscan": "solscan_api_key",
        "oklink": "oklink_api_key",
        "dune": "dune_api_key",
        "alphavantage": "alphavantage_api_key",
        "finnhub": "finnhub_api_key",
        "polygon": "polygon_api_key",
        "twelvedata": "twelvedata_api_key",
        "fred": "fred_api_key",
        "alpaca_key": "alpaca_api_key",
        "alpaca_secret": "alpaca_api_secret",
    }
    if body.datahub_keys:
        for k, v in body.datahub_keys.items():
            attr = datahub_attr_map.get(k.strip().lower())
            if attr and v and v.strip():
                setattr(s, attr, SecretStr(v.strip()))
                updated_fields.append(f"datahub:{k}:[REDACTED]")

    ai_attr_map = {
        "deepseek": "deepseek_api_key",
        "qwen": "qwen_api_key",
        "glm": "glm_api_key",
        "kimi": "kimi_api_key",
        "minimax": "minimax_api_key",
        "siliconflow": "siliconflow_api_key",
        "hunyuan": "hunyuan_secret_key",
        "baidu": "baidu_api_key",
        "mimo": "mimo_api_key",
        "agnes": "agnes_api_key",
        "nvidia": "nvidia_api_key",
        "openai": "openai_api_key",
        "claude": "anthropic_api_key",
        "gemini": "gemini_api_key",
        "cohere": "cohere_api_key",
        "together": "together_api_key",
    }
    if body.ai_keys:
        for k, v in body.ai_keys.items():
            attr = ai_attr_map.get(k.strip().lower())
            if attr and v and v.strip():
                setattr(s, attr, SecretStr(v.strip()))
                updated_fields.append(f"ai:{k}:[REDACTED]")

    stored = await _load_admin_json(
        request, "admin:system:integrations_meta", "admin_system_integrations_meta", {}
    )
    stored["last_updated_fields"] = updated_fields
    stored["last_updated_at"] = utc_now().isoformat()
    await _save_admin_json(
        request, "admin:system:integrations_meta", "admin_system_integrations_meta", stored
    )
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="system_integrations_updated",
            resource_type="system_integrations",
            resource_id="global",
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": None, "after": {"updated_fields": updated_fields}},
        )
    )
    return success_response({"updated_fields": updated_fields})


class AdminSystemParamsRequest(BaseModel):
    max_orders_per_minute: int = Field(ge=10, le=2000)
    reconcile_interval_seconds: int = Field(ge=15, le=600)
    centrifugo_batch_ms: int = Field(ge=50, le=1000)
    maintenance_mode: bool = False
    egress_ips: list[str] | None = None
    admin_require_2fa: bool | None = None
    admin_ip_allowlist: list[str] | None = None
    allow_public_registration: bool | None = None
    require_invite_code: bool | None = None
    login_max_failed_attempts: int | None = Field(default=None, ge=1, le=50)
    login_lockout_minutes: int | None = Field(default=None, ge=1, le=1440)
    jwt_access_token_expire_minutes: int | None = Field(default=None, ge=5, le=1440)
    exchange_http_timeout_seconds: float | None = Field(default=None, ge=1.0, le=60.0)
    exchange_max_retries: int | None = Field(default=None, ge=0, le=10)
    circuit_breaker_failure_threshold: int | None = Field(default=None, ge=1, le=50)
    circuit_breaker_recovery_seconds: float | None = Field(default=None, ge=5.0, le=600.0)
    default_locale: str | None = None
    brand_name: str | None = None
    brand_slogan: str | None = None


@router.put(
    "/system/params",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN)),
        Depends(require_admin_totp),
    ],
)
async def admin_update_system_params(
    body: AdminSystemParamsRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """超级管理员修改系统级运行参数与安全策略。"""
    before = await _load_admin_json(request, "admin:system:params", "admin_system_params", {})
    after = body.model_dump(exclude_none=True)
    merged = {**before, **after}
    await _save_admin_json(request, "admin:system:params", "admin_system_params", merged)
    settings = get_api_settings(request)
    if body.admin_require_2fa is not None:
        settings.admin_require_2fa = body.admin_require_2fa
    if body.egress_ips is not None:
        settings.platform_egress_ips = body.egress_ips
    if body.admin_ip_allowlist is not None:
        settings.admin_ip_allowlist = body.admin_ip_allowlist
    if body.login_max_failed_attempts is not None:
        settings.login_max_failed_attempts = body.login_max_failed_attempts
    if body.login_lockout_minutes is not None:
        settings.login_lockout_minutes = body.login_lockout_minutes
    if body.jwt_access_token_expire_minutes is not None:
        settings.jwt_access_token_expire_minutes = body.jwt_access_token_expire_minutes
    if body.exchange_http_timeout_seconds is not None:
        settings.exchange_http_timeout_seconds = body.exchange_http_timeout_seconds
    if body.exchange_max_retries is not None:
        settings.exchange_max_retries = body.exchange_max_retries
    if body.circuit_breaker_failure_threshold is not None:
        settings.circuit_breaker_failure_threshold = body.circuit_breaker_failure_threshold
    if body.circuit_breaker_recovery_seconds is not None:
        settings.circuit_breaker_recovery_seconds = body.circuit_breaker_recovery_seconds
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="system_params_updated",
            resource_type="system_config",
            resource_id="runtime_params",
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": merged},
        )
    )
    return success_response(merged)


@router.get(
    "/tenants",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)
async def admin_list_tenants(
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询全部租户与白标品牌配置列表。"""
    rows = (await session.scalars(select(Tenant).order_by(Tenant.created_at.desc()).limit(200))).all()
    return success_response(
        [
            {
                "id": str(t.id),
                "name": t.name,
                "slug": t.slug,
                "brand_name": t.brand_name,
                "custom_domain": t.custom_domain,
                "plan_tier": t.plan_tier,
                "revenue_share_pct": format(t.revenue_share_pct, "f"),
                "is_active": t.is_active,
                "created_at": t.created_at.isoformat(),
            }
            for t in rows
        ]
    )


class AdminUpdateTenantRequest(BaseModel):
    brand_name: str | None = Field(default=None, max_length=120)
    custom_domain: str | None = Field(default=None, max_length=160)
    plan_tier: Literal["free", "pro", "elite", "team"] | None = None
    revenue_share_pct: str | None = None
    is_active: bool | None = None


@router.patch(
    "/tenants/{tenant_id}",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN)),
        Depends(require_admin_totp),
    ],
)
async def admin_update_tenant(
    tenant_id: uuid.UUID,
    body: AdminUpdateTenantRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """编辑白标租户品牌、域名、分成比例与启停状态。"""
    t = await session.scalar(select(Tenant).where(Tenant.id == tenant_id))
    if t is None:
        raise NotFoundError("租户不存在")
    before = {
        "brand_name": t.brand_name,
        "custom_domain": t.custom_domain,
        "plan_tier": t.plan_tier,
        "revenue_share_pct": format(t.revenue_share_pct, "f"),
        "is_active": t.is_active,
    }
    if body.brand_name is not None:
        t.brand_name = body.brand_name.strip()
    if body.custom_domain is not None:
        t.custom_domain = body.custom_domain.strip().lower() or None
    if body.plan_tier is not None:
        t.plan_tier = body.plan_tier
    if body.revenue_share_pct is not None:
        t.revenue_share_pct = to_decimal(body.revenue_share_pct)
    if body.is_active is not None:
        t.is_active = body.is_active
    after = {
        "brand_name": t.brand_name,
        "custom_domain": t.custom_domain,
        "plan_tier": t.plan_tier,
        "revenue_share_pct": format(t.revenue_share_pct, "f"),
        "is_active": t.is_active,
    }
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="tenant_updated",
            resource_type="tenant",
            resource_id=str(t.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": after},
        )
    )
    return success_response({"id": str(t.id), "slug": t.slug, **after})


@router.get(
    "/macro-events",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))],
)
async def admin_list_macro_events(
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """管理端查询全部宏观经济事件。"""
    rows = (
        await session.scalars(
            select(MacroEvent).order_by(MacroEvent.event_time_utc.desc()).limit(100)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "code": r.code,
                "title": r.title,
                "country": r.country,
                "impact_level": r.impact_level,
                "event_time_utc": r.event_time_utc.isoformat(),
                "is_active": r.is_active,
            }
            for r in rows
        ]
    )


@router.delete(
    "/macro-events/{event_id}",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)
async def admin_delete_macro_event(
    event_id: uuid.UUID,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """删除或下线指定宏观事件节点并记录审计。"""
    ev = await session.scalar(select(MacroEvent).where(MacroEvent.id == event_id))
    if ev is None:
        raise NotFoundError("宏观事件不存在")
    before = {"code": ev.code, "title": ev.title}
    await session.delete(ev)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="macro_event_deleted",
            resource_type="macro_event",
            resource_id=str(event_id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": before, "after": None},
        )
    )
    return success_response({"deleted": True, "id": str(event_id)})
