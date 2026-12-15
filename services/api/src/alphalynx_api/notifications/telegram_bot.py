"""Telegram Bot 绑定与指令控制器（/start、/status、/pause、/stop，控制指令强制二次确认）。"""

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from alphalynx_shared.db.models import AuditLog, Bot, TelegramBinding
from alphalynx_shared.enums import BotStatus
from alphalynx_shared.types import utc_now
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def ensure_telegram_bind_code(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
) -> TelegramBinding:
    """生成或查询用户绑定的 Telegram 一次性绑定码。"""
    binding = await session.scalar(
        select(TelegramBinding).where(TelegramBinding.user_id == user_id)
    )
    if binding is None:
        binding = TelegramBinding(
            tenant_id=tenant_id,
            user_id=user_id,
            bind_code=f"LYNX-{secrets.token_hex(4).upper()}",
            is_verified=False,
        )
        session.add(binding)
        await session.flush()
    return binding


async def handle_telegram_command(
    session: AsyncSession,
    *,
    chat_id: str,
    username: str | None,
    text: str,
) -> dict[str, Any]:
    """处理 Telegram Bot Webhook 消息命令，/pause 与 /stop 必须经过 /confirm <token> 二次确认。"""
    clean = text.strip()
    if not clean:
        return {"reply": "请输入 /status、/pause <bot> 或 /stop <bot>"}

    parts = clean.split()
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    # 1. /start <bind_code> 绑定账户
    if cmd == "/start" and arg:
        binding = await session.scalar(
            select(TelegramBinding).where(TelegramBinding.bind_code == arg)
        )
        if binding is None:
            return {"reply": "无效的绑定码，请在 AlphaLynx 控制台重新获取。"}
        binding.chat_id = chat_id
        binding.username = username
        binding.is_verified = True
        await session.flush()
        return {
            "reply": "绑定成功！已关联 AlphaLynx 账户，当前可使用 /status、/pause、/stop 指令。"
        }

    binding = await session.scalar(
        select(TelegramBinding).where(
            TelegramBinding.chat_id == chat_id,
            TelegramBinding.is_verified.is_(True),
        )
    )
    if binding is None:
        return {"reply": "当前 Telegram 尚未绑定 AlphaLynx 账号，请使用 /start <绑定码> 完成绑定。"}

    # 2. /status 查询个人机器人实时状态
    if cmd == "/status":
        bots = (await session.scalars(select(Bot).where(Bot.user_id == binding.user_id))).all()
        if not bots:
            return {"reply": "您当前名下暂无交易机器人。"}
        lines = ["当前机器人运行状态："]
        for b in bots:
            env_tag = "实盘" if b.environment == "live" else f"模拟:{b.environment}"
            lines.append(
                f"• {b.name} [{env_tag}] ({b.symbol}) — {b.status}"
                f" | 今日盈亏 {b.daily_pnl_usdt} USDT"
            )
        return {"reply": "\n".join(lines), "bots_count": len(bots)}

    # 3. /pause 或 /stop -> 发起二次确认令牌
    if cmd in {"/pause", "/stop"}:
        if not arg:
            return {"reply": f"请指定机器人名称或 ID，例如：{cmd} Trend-BTC"}
        bots = (await session.scalars(select(Bot).where(Bot.user_id == binding.user_id))).all()
        target = next(
            (b for b in bots if str(b.id) == arg or b.name.lower() == arg.lower()),
            None,
        )
        if target is None:
            return {"reply": f"未找到属于您的机器人：{arg}"}

        action = "pause" if cmd == "/pause" else "stop"
        confirm_token = secrets.token_hex(3).upper()
        expires_at = (utc_now() + timedelta(minutes=3)).isoformat()
        binding.pending_confirm_cmd = {
            "action": action,
            "bot_id": str(target.id),
            "bot_name": target.name,
            "token": confirm_token,
            "expires_at": expires_at,
        }
        await session.flush()
        return {
            "requires_confirmation": True,
            "confirm_token": confirm_token,
            "reply": (
                f"⚠️ 二次确认：您正请求 [{action.upper()}] 机器人「{target.name}」。\n"
                f"请在 3 分钟内回复 `/confirm {confirm_token}` 确认执行。"
            ),
        }

    # 4. /confirm <token> 执行并写入审计日志
    if cmd == "/confirm":
        pending = binding.pending_confirm_cmd
        if not isinstance(pending, dict) or not arg:
            return {"reply": "当前没有待确认的控制指令，或缺少确认口令。"}
        if arg.upper() != str(pending.get("token") or "").upper():
            return {"reply": "确认口令不匹配，操作已取消。"}
        exp_raw = str(pending.get("expires_at") or "")
        try:
            exp_dt = datetime.fromisoformat(exp_raw)
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=UTC)
            if utc_now() > exp_dt:
                binding.pending_confirm_cmd = None
                await session.flush()
                return {"reply": "确认口令已过期，请重新发送 /pause 或 /stop。"}
        except ValueError:
            return {"reply": "确认状态异常，请重新发起指令。"}

        bot_id = uuid.UUID(str(pending["bot_id"]))
        bot = await session.scalar(
            select(Bot).where(Bot.id == bot_id, Bot.user_id == binding.user_id)
        )
        binding.pending_confirm_cmd = None
        if bot is None:
            await session.flush()
            return {"reply": "目标机器人已不存在。"}

        action = str(pending["action"])
        prev_status = bot.status
        bot.status = BotStatus.PAUSED.value if action == "pause" else BotStatus.STOPPED.value
        session.add(
            AuditLog(
                tenant_id=binding.tenant_id,
                user_id=binding.user_id,
                actor_role="user",
                action=f"telegram.bot.{action}",
                resource_type="bot",
                resource_id=str(bot.id),
                details_json={
                    "prev_status": prev_status,
                    "new_status": bot.status,
                    "chat_id": chat_id,
                },
            )
        )
        await session.flush()
        return {
            "executed": True,
            "bot_id": str(bot.id),
            "new_status": bot.status,
            "reply": f"✅ 已执行 {action.upper()}：机器人「{bot.name}」当前状态为 {bot.status}。",
        }

    return {"reply": "支持的指令：/status、/pause <bot>、/stop <bot>、/confirm <token>"}
