"""用户端个人信息、登录日志与邀请返佣关系路由（/api/v1/users, /api/v1/invitations）。"""

from typing import Any, Literal

from alphalynx_shared.db.models import (
    AuditLog,
    Bot,
    Invitation,
    LoginLog,
    RefreshTokenRecord,
    User,
    UserProfile,
)
from alphalynx_shared.enums import BotStatus
from alphalynx_shared.exceptions import AuthenticationError, NotFoundError, ValidationError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import utc_now
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.rate_limit import get_client_ip
from alphalynx_api.security.passwords import verify_password

users_router = APIRouter(prefix="/api/v1/users", tags=["users"])
invitations_router = APIRouter(prefix="/api/v1/invitations", tags=["invitations"])


@users_router.get("/me", response_model=ApiResponse[dict[str, Any]])
async def get_my_profile(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """获取当前认证用户的档案、角色、2FA 状态与合规协议签署记录。"""
    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    if user is None:
        raise NotFoundError("用户不存在")
    profile = await session.scalar(select(UserProfile).where(UserProfile.user_id == ctx.user_id))
    return success_response(
        {
            "id": str(user.id),
            "tenant_id": str(user.tenant_id),
            "email": user.email,
            "display_name": user.display_name,
            "timezone": user.timezone,
            "locale": user.locale,
            "roles": list(ctx.roles),
            "totp_enabled": user.totp_enabled,
            "invite_code": user.invite_code,
            "inviter_user_id": str(user.inviter_user_id) if user.inviter_user_id else None,
            "consents": (
                {
                    "terms_version": profile.terms_version,
                    "terms_accepted_at": profile.terms_accepted_at.isoformat(),
                    "privacy_version": profile.privacy_version,
                    "privacy_accepted_at": profile.privacy_accepted_at.isoformat(),
                    "risk_disclosure_version": profile.risk_disclosure_version,
                    "risk_disclosure_accepted_at": (
                        profile.risk_disclosure_accepted_at.isoformat()
                    ),
                }
                if profile is not None
                else None
            ),
        }
    )


@users_router.get("/me/login-logs", response_model=ApiResponse[list[dict[str, Any]]])
async def list_my_login_logs(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询本人近期登录记录与异地登录提醒标识。"""
    rows = (
        await session.scalars(
            select(LoginLog)
            .where(LoginLog.user_id == ctx.user_id)
            .order_by(LoginLog.occurred_at.desc())
            .limit(50)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "ip_address": r.ip_address,
                "geo_country": r.geo_country,
                "login_method": r.login_method,
                "success": r.success,
                "is_anomalous_location": r.is_anomalous_location,
                "occurred_at": r.occurred_at.isoformat(),
            }
            for r in rows
        ]
    )


@invitations_router.get("/me", response_model=ApiResponse[dict[str, Any]])
async def get_my_invitations(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """查询本人邀请码及已邀请的下级关系链路。"""
    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    if user is None:
        raise NotFoundError("用户不存在")
    records = (
        await session.scalars(
            select(Invitation)
            .where(Invitation.inviter_user_id == ctx.user_id)
            .order_by(Invitation.created_at.desc())
        )
    ).all()
    return success_response(
        {
            "invite_code": user.invite_code,
            "inviter_user_id": str(user.inviter_user_id) if user.inviter_user_id else None,
            "invites": [
                {
                    "id": str(inv.id),
                    "invitee_user_id": str(inv.invitee_user_id) if inv.invitee_user_id else None,
                    "status": inv.status,
                    "level": inv.level,
                    "parent_chain": inv.parent_chain_json,
                    "accepted_at": inv.accepted_at.isoformat() if inv.accepted_at else None,
                }
                for inv in records
            ],
        }
    )


class UpdatePreferencesRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    timezone: str | None = Field(default=None, min_length=2, max_length=64)
    locale: Literal["zh-CN", "en", "zh-TW"] | None = None


@users_router.patch("/me/preferences", response_model=ApiResponse[dict[str, Any]])
async def update_my_preferences(
    body: UpdatePreferencesRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """更新用户昵称、显示时区与界面语言偏好。"""
    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    if user is None:
        raise NotFoundError("用户不存在")
    if body.display_name is not None:
        user.display_name = body.display_name.strip()
    if body.timezone is not None:
        user.timezone = body.timezone.strip()
    if body.locale is not None:
        user.locale = body.locale
    await session.flush()
    return success_response(
        {
            "id": str(user.id),
            "display_name": user.display_name,
            "timezone": user.timezone,
            "locale": user.locale,
        }
    )


class DeleteAccountRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    confirm_text: str = Field(min_length=4, max_length=32)


@users_router.delete("/me", response_model=ApiResponse[dict[str, str]])
async def deactivate_my_account(
    body: DeleteAccountRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, str]]:
    """注销当前账号：验证密码与确认词，停止全部运行中机器人并吊销会话。"""
    if body.confirm_text.strip().upper() != "DELETE":
        raise ValidationError("请输入 DELETE 以确认注销账户")
    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    if user is None:
        raise NotFoundError("用户不存在")
    if not verify_password(body.password, user.password_hash):
        raise AuthenticationError("密码校验失败，无法注销账号")

    user.is_active = False
    running_bots = (
        await session.scalars(
            select(Bot).where(Bot.user_id == ctx.user_id, Bot.status == BotStatus.RUNNING.value)
        )
    ).all()
    for bot in running_bots:
        bot.status = BotStatus.STOPPED.value

    now = utc_now()
    active_tokens = (
        await session.scalars(
            select(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == ctx.user_id,
                RefreshTokenRecord.revoked_at.is_(None),
            )
        )
    ).all()
    for tok in active_tokens:
        tok.revoked_at = now

    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="account_deactivated",
            resource_type="user",
            resource_id=str(ctx.user_id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
        )
    )
    await session.flush()
    return success_response({"status": "account_deactivated"})
