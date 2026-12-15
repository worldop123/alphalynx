"""多渠道通知分发器：按用户事件/渠道偏好过滤、冷却窗口限流以及同类通知合并。"""

import uuid
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from alphalynx_shared.db.models import (
    NotificationPreference,
    NotificationRecord,
    TelegramBinding,
    User,
)
from alphalynx_shared.enums import NotificationChannel
from alphalynx_shared.types import utc_now
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.notifications.channels import (
    NotificationChannelSender,
    NotificationPayload,
)

_CRITICAL_EVENTS = frozenset(
    {
        "risk_circuit_breaker",
        "order_rejected",
        "anomalous_login",
        "liquidation_warning",
        "bot_error",
        "stop_loss_triggered",
    }
)


def is_in_quiet_hours(
    now_utc: datetime, start_hhmm: str, end_hhmm: str, tz_name: str = "Asia/Shanghai"
) -> bool:
    """判断给定 UTC 时间在用户本地时区是否处于免打扰时间段（支持 23:00-08:00 跨日区间）。"""
    tz: tzinfo
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = UTC
    local_dt = (now_utc if now_utc.tzinfo else now_utc.replace(tzinfo=UTC)).astimezone(tz)
    cur_min = local_dt.hour * 60 + local_dt.minute
    try:
        sh, sm = (int(x) for x in start_hhmm.split(":"))
        eh, em = (int(x) for x in end_hhmm.split(":"))
    except ValueError:
        return False
    start_min = sh * 60 + sm
    end_min = eh * 60 + em
    if start_min == end_min:
        return False
    if start_min < end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


class NotificationDispatcher:
    """统一通知调度器：支持智能汇总降噪、夜间免打扰（高危事件突破）与多渠道合并。"""

    def __init__(self, *, senders: dict[str, NotificationChannelSender] | None = None) -> None:
        self._senders = senders or {}

    async def dispatch(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        event_type: str,
        title: str,
        body: str,
        dedup_key: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> list[NotificationRecord]:
        """根据用户配置发送至已开启的渠道，窗口内同 dedup_key 自动合并而不刷屏。"""
        prefs = (
            await session.scalars(
                select(NotificationPreference).where(
                    NotificationPreference.user_id == user_id,
                    NotificationPreference.event_type == event_type,
                )
            )
        ).all()

        # 若用户尚未针对该事件显式配置偏好，默认开启站内信，若已绑定 Telegram 也纳入推送
        channel_plans: list[tuple[str, dict[str, Any], int]] = []
        if not prefs:
            channel_plans.append((NotificationChannel.IN_APP.value, {}, 60))
            tg = await session.scalar(
                select(TelegramBinding).where(
                    TelegramBinding.user_id == user_id,
                    TelegramBinding.is_verified.is_(True),
                )
            )
            if tg is not None and tg.chat_id:
                channel_plans.append(
                    (NotificationChannel.TELEGRAM.value, {"chat_id": tg.chat_id}, 60)
                )
        else:
            for p in prefs:
                if p.enabled:
                    cfg = dict(p.target_config_json or {})
                    if p.channel == NotificationChannel.TELEGRAM.value and "chat_id" not in cfg:
                        tg = await session.scalar(
                            select(TelegramBinding).where(
                                TelegramBinding.user_id == user_id,
                                TelegramBinding.is_verified.is_(True),
                            )
                        )
                        if tg is not None and tg.chat_id:
                            cfg["chat_id"] = tg.chat_id
                    channel_plans.append((p.channel, cfg, max(0, int(p.cooldown_seconds))))

        now = utc_now()
        user_row = await session.scalar(select(User).where(User.id == user_id))
        is_critical = event_type in _CRITICAL_EVENTS or bool((metadata or {}).get("critical"))
        quiet_active = bool(
            not is_critical
            and user_row is not None
            and getattr(user_row, "quiet_hours_enabled", False)
            and is_in_quiet_hours(
                now,
                getattr(user_row, "quiet_hours_start", "23:00"),
                getattr(user_row, "quiet_hours_end", "08:00"),
                getattr(user_row, "quiet_hours_tz", "Asia/Shanghai"),
            )
        )
        notif_mode = str((metadata or {}).get("notification_mode") or "smart_summary")

        results: list[NotificationRecord] = []
        payload = NotificationPayload(
            event_type=event_type,
            title=title,
            body=body,
            dedup_key=dedup_key,
            metadata=metadata or {},
        )

        for channel, target_cfg, cooldown in channel_plans:
            effective_key = dedup_key.strip() or f"{event_type}:{channel}"
            is_summary_fill = notif_mode == "smart_summary" and event_type == "trade_fill"
            eff_cooldown = (
                0 if is_critical else (max(cooldown, 3600) if is_summary_fill else cooldown)
            )
            if eff_cooldown > 0:
                cutoff = now - timedelta(seconds=eff_cooldown)
                recent = await session.scalar(
                    select(NotificationRecord)
                    .where(
                        NotificationRecord.user_id == user_id,
                        NotificationRecord.channel == channel,
                        NotificationRecord.dedup_key == effective_key,
                    )
                    .order_by(NotificationRecord.sent_at.desc())
                    .limit(1)
                )
                if recent is not None:
                    sent_ts = (
                        recent.sent_at.replace(tzinfo=UTC)
                        if recent.sent_at.tzinfo is None
                        else recent.sent_at
                    )
                    if sent_ts >= cutoff:
                        recent.merged_count += 1
                        recent.body = (
                            f"{body}（智能汇总：近期同类变动已合并 {recent.merged_count} 笔）"
                        )
                        recent.sent_at = now
                        results.append(recent)
                        continue

            status_str = "sent"
            if quiet_active and channel != NotificationChannel.IN_APP.value:
                status_str = "suppressed_quiet_hours"
            elif channel != NotificationChannel.IN_APP.value:
                sender = self._senders.get(channel)
                if sender is not None:
                    ok = await sender.send(target_config=target_cfg, payload=payload)
                    status_str = "sent" if ok else "failed"
                else:
                    status_str = "queued"

            rec = NotificationRecord(
                tenant_id=tenant_id,
                user_id=user_id,
                event_type=event_type,
                channel=channel,
                title=title,
                body=body,
                dedup_key=effective_key,
                merged_count=1,
                status=status_str,
                is_read=False,
                sent_at=now,
            )
            session.add(rec)
            results.append(rec)

        await session.flush()
        return results
