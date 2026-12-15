"""机器人严格状态机：约束合法状态跃迁并记录每次变更原因至 bot_events。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from alphalynx_shared.db.models import Bot, BotEvent
from alphalynx_shared.enums import BotStatus
from alphalynx_shared.exceptions import ConflictError
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import utc_now
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

# 严格定义允许的机器人状态转换有向图
ALLOWED_BOT_TRANSITIONS: dict[BotStatus, frozenset[BotStatus]] = {
    BotStatus.DRAFT: frozenset(
        {
            BotStatus.CREATED,
            BotStatus.BACKTESTING,
            BotStatus.PAPER,
            BotStatus.RUNNING,
            BotStatus.STOPPED,
            BotStatus.ERROR,
        }
    ),
    BotStatus.CREATED: frozenset(
        {
            BotStatus.BACKTESTING,
            BotStatus.PAPER,
            BotStatus.RUNNING,
            BotStatus.STOPPED,
            BotStatus.ERROR,
        }
    ),
    BotStatus.BACKTESTING: frozenset(
        {
            BotStatus.CREATED,
            BotStatus.PAPER,
            BotStatus.RUNNING,
            BotStatus.STOPPED,
            BotStatus.ERROR,
        }
    ),
    BotStatus.PAPER: frozenset(
        {
            BotStatus.RUNNING,
            BotStatus.PAUSED,
            BotStatus.STOPPED,
            BotStatus.CIRCUIT_BROKEN,
            BotStatus.ERROR,
        }
    ),
    BotStatus.RUNNING: frozenset(
        {
            BotStatus.PAUSED,
            BotStatus.STOPPED,
            BotStatus.CIRCUIT_BROKEN,
            BotStatus.ERROR,
        }
    ),
    BotStatus.PAUSED: frozenset(
        {
            BotStatus.RUNNING,
            BotStatus.PAPER,
            BotStatus.STOPPED,
            BotStatus.CIRCUIT_BROKEN,
            BotStatus.ERROR,
        }
    ),
    BotStatus.STOPPED: frozenset(
        {
            BotStatus.BACKTESTING,
            BotStatus.PAPER,
            BotStatus.RUNNING,
            BotStatus.CREATED,
        }
    ),
    BotStatus.ERROR: frozenset(
        {
            BotStatus.STOPPED,
            BotStatus.PAPER,
            BotStatus.RUNNING,
        }
    ),
    BotStatus.CIRCUIT_BROKEN: frozenset(
        {
            # 触发风控熔断后禁止直接回到 RUNNING，必须先 STOPPED 人工复核解除
            BotStatus.STOPPED,
        }
    ),
}


class InvalidBotTransitionError(ConflictError):
    """尝试执行未授权或非法的机器人状态转换时抛出的异常。"""

    default_message = "非法机器人状态转换"


@dataclass(frozen=True, slots=True)
class StateTransitionRecord:
    """状态转换审计记录。"""

    bot_id: str
    from_status: BotStatus
    to_status: BotStatus
    reason: str
    occurred_at: datetime


class BotStateMachine:
    """机器人状态机校验与事件审计持久器。"""

    @staticmethod
    def can_transition(from_status: BotStatus | str, to_status: BotStatus | str) -> bool:
        src = from_status if isinstance(from_status, BotStatus) else BotStatus(from_status)
        dst = to_status if isinstance(to_status, BotStatus) else BotStatus(to_status)
        if src == dst:
            return True
        return dst in ALLOWED_BOT_TRANSITIONS.get(src, frozenset())

    @classmethod
    async def transition(
        cls,
        bot: Bot,
        to_status: BotStatus | str,
        *,
        reason: str,
        session: AsyncSession | None = None,
        extra_payload: dict[str, Any] | None = None,
    ) -> StateTransitionRecord:
        """校验并执行状态转换，更新 Bot.status 并在 bot_events 记录变更原因。"""
        if not reason.strip():
            raise InvalidBotTransitionError("每次机器人状态转换必须填写明确原因 reason")

        src = BotStatus(bot.status)
        dst = to_status if isinstance(to_status, BotStatus) else BotStatus(to_status)
        if src != dst and not cls.can_transition(src, dst):
            raise InvalidBotTransitionError(
                f"禁止从状态 {src.value} 直接跃迁至 {dst.value} (reason={reason})"
            )

        now = utc_now()
        bot.status = dst.value
        if session is not None:
            session.add(
                BotEvent(
                    tenant_id=bot.tenant_id,
                    user_id=bot.user_id,
                    bot_id=bot.id,
                    event_type="state_transition",
                    from_status=src.value,
                    to_status=dst.value,
                    reason=reason.strip(),
                    payload_json=dict(extra_payload or {}),
                    occurred_at=now,
                )
            )
            await session.flush()

        logger.info(
            "bot_state_transitioned",
            bot_id=str(bot.id),
            from_status=src.value,
            to_status=dst.value,
            reason=reason.strip(),
        )
        return StateTransitionRecord(
            bot_id=str(bot.id),
            from_status=src,
            to_status=dst,
            reason=reason.strip(),
            occurred_at=now,
        )
