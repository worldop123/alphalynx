"""通知中心、多渠道偏好订阅、Telegram Bot 绑定与交互 Webhook 路由。"""

import hmac
from typing import Any

from alphalynx_shared.db.base import set_rls_context
from alphalynx_shared.db.models import (
    NotificationPreference,
    NotificationRecord,
    TelegramBinding,
    User,
)
from alphalynx_shared.enums import NotificationChannel, NotificationEventType, RoleCode
from alphalynx_shared.exceptions import AuthenticationError
from alphalynx_shared.schemas import ApiResponse, success_response
from fastapi import APIRouter, Depends, Header, Request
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
from alphalynx_api.notifications.telegram_bot import (
    ensure_telegram_bind_code,
    handle_telegram_command,
)
from alphalynx_api.rate_limit import rate_limit_dependency
from alphalynx_api.security.url_guard import validate_outbound_webhook_url

notifications_router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])
telegram_webhook_router = APIRouter(prefix="/api/v1/webhooks/telegram", tags=["telegram-webhook"])


@notifications_router.get("", response_model=ApiResponse[list[dict[str, Any]]])
async def list_my_notifications(
    limit: int = 50,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询用户站内信与多渠道通知送达历史（含合并计数）。"""
    rows = (
        await session.scalars(
            select(NotificationRecord)
            .where(NotificationRecord.user_id == ctx.user_id)
            .order_by(NotificationRecord.sent_at.desc())
            .limit(max(1, min(limit, 200)))
        )
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "event_type": r.event_type,
                "channel": r.channel,
                "title": r.title,
                "body": r.body,
                "merged_count": r.merged_count,
                "status": r.status,
                "is_read": r.is_read,
                "sent_at": r.sent_at.isoformat(),
            }
            for r in rows
        ]
    )


@notifications_router.post("/read-all", response_model=ApiResponse[dict[str, int]])
async def mark_all_notifications_read(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, int]]:
    """将全部未读通知标记为已读。"""
    rows = (
        await session.scalars(
            select(NotificationRecord).where(
                NotificationRecord.user_id == ctx.user_id,
                NotificationRecord.is_read.is_(False),
            )
        )
    ).all()
    for r in rows:
        r.is_read = True
    await session.flush()
    return success_response({"marked_count": len(rows)})


class NotificationPrefItem(BaseModel):
    event_type: NotificationEventType
    channel: NotificationChannel
    enabled: bool = True
    target_config_json: dict[str, Any] = Field(default_factory=dict)
    cooldown_seconds: int = Field(default=60, ge=0, le=86400)


@notifications_router.get("/preferences", response_model=ApiResponse[list[dict[str, Any]]])
async def get_notification_preferences(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询用户按事件和渠道的通知订阅配置。"""
    rows = (
        await session.scalars(
            select(NotificationPreference).where(NotificationPreference.user_id == ctx.user_id)
        )
    ).all()
    return success_response(
        [
            {
                "event_type": r.event_type,
                "channel": r.channel,
                "enabled": r.enabled,
                "cooldown_seconds": r.cooldown_seconds,
            }
            for r in rows
        ]
    )


@notifications_router.put("/preferences", response_model=ApiResponse[list[dict[str, Any]]])
async def upsert_notification_preferences(
    items: list[NotificationPrefItem],
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """批量配置各事件对应的通知渠道开关与冷却合并窗口。"""
    saved: list[NotificationPreference] = []
    for item in items:
        target_cfg = dict(item.target_config_json)
        if item.channel in {
            NotificationChannel.WECOM,
            NotificationChannel.FEISHU,
            NotificationChannel.DINGTALK,
            NotificationChannel.CUSTOM_WEBHOOK,
        }:
            raw_webhook = str(target_cfg.get("webhook_url") or "").strip()
            if raw_webhook:
                target_cfg["webhook_url"] = validate_outbound_webhook_url(
                    raw_webhook, channel=item.channel.value
                )
        existing = await session.scalar(
            select(NotificationPreference).where(
                NotificationPreference.user_id == ctx.user_id,
                NotificationPreference.event_type == item.event_type.value,
                NotificationPreference.channel == item.channel.value,
            )
        )
        if existing is None:
            existing = NotificationPreference(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                event_type=item.event_type.value,
                channel=item.channel.value,
                enabled=item.enabled,
                target_config_json=target_cfg,
                cooldown_seconds=item.cooldown_seconds,
            )
            session.add(existing)
        else:
            existing.enabled = item.enabled
            existing.target_config_json = target_cfg
            existing.cooldown_seconds = item.cooldown_seconds
        saved.append(existing)
    await session.flush()
    return success_response(
        [
            {
                "event_type": s.event_type,
                "channel": s.channel,
                "enabled": s.enabled,
                "cooldown_seconds": s.cooldown_seconds,
            }
            for s in saved
        ]
    )


class QuietHoursConfig(BaseModel):
    quiet_hours_enabled: bool = False
    quiet_hours_start: str = Field(default="23:00", pattern=r"^\d{2}:\d{2}$")
    quiet_hours_end: str = Field(default="08:00", pattern=r"^\d{2}:\d{2}$")
    quiet_hours_tz: str = Field(default="Asia/Shanghai", min_length=2, max_length=64)


@notifications_router.get("/quiet-hours", response_model=ApiResponse[dict[str, Any]])
async def get_quiet_hours(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """读取当前用户的夜间免打扰防骚扰设置。"""
    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    return success_response(
        {
            "quiet_hours_enabled": bool(user.quiet_hours_enabled) if user else False,
            "quiet_hours_start": user.quiet_hours_start if user else "23:00",
            "quiet_hours_end": user.quiet_hours_end if user else "08:00",
            "quiet_hours_tz": user.quiet_hours_tz if user else "Asia/Shanghai",
        }
    )


@notifications_router.put("/quiet-hours", response_model=ApiResponse[dict[str, Any]])
async def update_quiet_hours(
    body: QuietHoursConfig,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """保存夜间免打扰时段配置（紧急熔断与爆仓预警始终突破免打扰限制）。"""
    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    if user is not None:
        user.quiet_hours_enabled = body.quiet_hours_enabled
        user.quiet_hours_start = body.quiet_hours_start
        user.quiet_hours_end = body.quiet_hours_end
        user.quiet_hours_tz = body.quiet_hours_tz
        await session.flush()
    return success_response(body.model_dump(), message="免打扰时段设置已保存")


@notifications_router.post("/telegram/bind", response_model=ApiResponse[dict[str, Any]])
async def generate_telegram_bind_code(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """生成或查询 Telegram Bot 一次性绑定口令。"""
    binding = await ensure_telegram_bind_code(session, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    return success_response(
        {
            "bind_code": binding.bind_code,
            "is_verified": binding.is_verified,
            "chat_id": binding.chat_id,
        }
    )


@telegram_webhook_router.post(
    "",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(rate_limit_dependency(scope="webhook:telegram", limit=60, window_seconds=60))
    ],
)
async def receive_telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """接收 Telegram Bot Webhook 更新，强制校验 Secret Token 并注入用户 RLS 上下文后处理指令。"""
    settings = get_api_settings(request)
    expected_secret = (
        getattr(request.app.state, "telegram_webhook_secret", None)
        or settings.telegram_webhook_secret.get_secret_value().strip()
    )
    if not expected_secret:
        raise AuthenticationError("系统未配置 Telegram Webhook Secret Token，已拒绝请求")
    provided = (x_telegram_bot_api_secret_token or "").strip()
    if not provided or not hmac.compare_digest(expected_secret, provided):
        raise AuthenticationError("Telegram Webhook Secret Token 校验失败")
    payload = await request.json()
    msg = dict(payload.get("message") or {})
    chat = dict(msg.get("chat") or {})
    chat_id = str(chat.get("id") or "")
    username = chat.get("username")
    text = str(msg.get("text") or "")
    if chat_id:
        binding = await session.scalar(
            select(TelegramBinding).where(TelegramBinding.chat_id == chat_id)
        )
        if binding is not None:
            await set_rls_context(
                session,
                tenant_id=binding.tenant_id,
                user_id=binding.user_id,
                role=RoleCode.USER.value,
            )
    result = await handle_telegram_command(
        session,
        chat_id=chat_id,
        username=str(username) if username else None,
        text=text,
    )
    return success_response(result)
