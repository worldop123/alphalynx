"""策略注册中心 Schema 接口 (/api/v1/strategies) 与机器人运行时控制/曲线/日志接口。"""

import importlib
import inspect
import json
import uuid
from typing import Any

from alphalynx_shared.config import get_settings
from alphalynx_shared.db.models import (
    Bot,
    BotEvent,
    BotFill,
    BotLog,
    BotOrder,
    PositionsSnapshot,
)
from alphalynx_shared.exceptions import NotFoundError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import to_utc_ms, utc_now
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session

strategies_router = APIRouter(prefix="/api/v1/strategies", tags=["strategies"])
bot_runtime_router = APIRouter(prefix="/api/v1/bots", tags=["bots-runtime"])


def _get_registry() -> Any:
    mod = importlib.import_module("alphalynx_engine.core.registry")
    return mod.get_strategy_registry()


@strategies_router.get("", response_model=ApiResponse[list[dict[str, Any]]])
async def list_strategies() -> ApiResponse[list[dict[str, Any]]]:
    """获取全部已自动扫描注册的策略元数据与 Pydantic JSON Schema 表单定义。"""
    registry = _get_registry()
    items: list[dict[str, Any]] = registry.list_strategies()
    return success_response(items)


@strategies_router.get("/{strategy_key}/schema", response_model=ApiResponse[dict[str, Any]])
async def get_strategy_schema(strategy_key: str) -> ApiResponse[dict[str, Any]]:
    """获取指定策略的参数 JSON Schema（供前端自动生成配置表单）。"""
    registry = _get_registry()
    schema: dict[str, Any] = registry.get_strategy_schema(strategy_key)
    return success_response(schema)


class BotCommandRequest(BaseModel):
    """下发至 BotRunner 的控制指令请求体。"""

    action: str = Field(pattern="^(start|pause|stop|update_params|emergency_close)$")
    params: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(default="user_control", min_length=1, max_length=255)


async def _require_owned_bot(
    session: AsyncSession,
    ctx: TenantUserContext,
    bot_id: uuid.UUID,
) -> Bot:
    bot = await session.scalar(
        select(Bot).where(
            Bot.id == bot_id,
            Bot.tenant_id == ctx.tenant_id,
            Bot.user_id == ctx.user_id,
        )
    )
    if bot is None:
        raise NotFoundError("未找到该量化机器人")
    return bot


@bot_runtime_router.post("/{bot_id}/commands", response_model=ApiResponse[dict[str, Any]])
async def send_bot_command(
    bot_id: uuid.UUID,
    body: BotCommandRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """通过 Redis Streams 下发启动/暂停/停止/热改参数/紧急平仓指令。"""
    bot = await _require_owned_bot(session, ctx, bot_id)
    cmd_payload = {
        "command_id": uuid.uuid4().hex,
        "bot_id": str(bot.id),
        "action": body.action,
        "params": body.params,
        "reason": body.reason,
        "issued_at_ms": to_utc_ms(utc_now()),
    }
    redis_client = getattr(request.app.state, "bot_command_redis", None) or getattr(
        request.app.state, "kv_store", None
    )
    entry_id = "local-queued"
    if redis_client is not None and hasattr(redis_client, "xadd"):
        params = inspect.signature(redis_client.xadd).parameters
        if "maxlen" in params:
            raw_id = await redis_client.xadd(
                "alphalynx:bot:commands",
                {"command": json.dumps(cmd_payload, separators=(",", ":"))},
                maxlen=get_settings().redis_stream_maxlen,
                approximate=True,
            )
        else:
            raw_id = await redis_client.xadd(
                "alphalynx:bot:commands",
                {"command": json.dumps(cmd_payload, separators=(",", ":"))},
            )
        entry_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)

    return success_response(
        {"command_id": cmd_payload["command_id"], "stream_entry_id": entry_id},
        message=f"控制指令 {body.action} 已投递至机器人运行队列",
    )


@bot_runtime_router.get("/{bot_id}/curve", response_model=ApiResponse[list[dict[str, Any]]])
async def get_bot_equity_curve(
    bot_id: uuid.UUID,
    limit: int = Query(default=200, ge=1, le=2000),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询机器人定时持仓与收益曲线快照序列。"""
    await _require_owned_bot(session, ctx, bot_id)
    rows = (
        await session.scalars(
            select(PositionsSnapshot)
            .where(PositionsSnapshot.bot_id == bot_id)
            .order_by(PositionsSnapshot.snapshot_at.desc())
            .limit(limit)
        )
    ).all()
    return success_response(
        [
            {
                "symbol": r.symbol,
                "side": r.side,
                "contracts": format(r.contracts, "f"),
                "equity_usdt": format(r.equity_usdt, "f"),
                "realized_pnl": format(r.realized_pnl, "f"),
                "unrealized_pnl": format(r.unrealized_pnl, "f"),
                "total_fees": format(r.total_fees, "f"),
                "total_funding": format(r.total_funding, "f"),
                "return_pct": format(r.return_pct, "f"),
                "max_drawdown_pct": format(r.max_drawdown_pct, "f"),
                "snapshot_at": r.snapshot_at.isoformat(),
            }
            for r in reversed(rows)
        ]
    )


@bot_runtime_router.get("/{bot_id}/orders", response_model=ApiResponse[list[dict[str, Any]]])
async def get_bot_orders(
    bot_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=500),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    await _require_owned_bot(session, ctx, bot_id)
    rows = (
        await session.scalars(
            select(BotOrder)
            .where(BotOrder.bot_id == bot_id)
            .order_by(BotOrder.created_at.desc())
            .limit(limit)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(o.id),
                "client_order_id": o.client_order_id,
                "exchange_order_id": o.exchange_order_id,
                "symbol": o.symbol,
                "side": o.side,
                "order_type": o.order_type,
                "status": o.status,
                "amount": format(o.amount, "f"),
                "filled": format(o.filled, "f"),
                "price": format(o.price, "f") if o.price is not None else None,
                "avg_price": format(o.avg_price, "f") if o.avg_price is not None else None,
            }
            for o in rows
        ]
    )


@bot_runtime_router.get("/{bot_id}/fills", response_model=ApiResponse[list[dict[str, Any]]])
async def get_bot_fills(
    bot_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=500),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    await _require_owned_bot(session, ctx, bot_id)
    rows = (
        await session.scalars(
            select(BotFill)
            .where(BotFill.bot_id == bot_id)
            .order_by(BotFill.executed_at.desc())
            .limit(limit)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(f.id),
                "exchange_trade_id": f.exchange_trade_id,
                "symbol": f.symbol,
                "side": f.side,
                "price": format(f.price, "f"),
                "amount": format(f.amount, "f"),
                "fee": format(f.fee, "f"),
                "realized_pnl": format(f.realized_pnl, "f"),
                "executed_at": f.executed_at.isoformat(),
            }
            for f in rows
        ]
    )


@bot_runtime_router.get("/{bot_id}/events", response_model=ApiResponse[list[dict[str, Any]]])
async def get_bot_events(
    bot_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=500),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    await _require_owned_bot(session, ctx, bot_id)
    rows = (
        await session.scalars(
            select(BotEvent)
            .where(BotEvent.bot_id == bot_id)
            .order_by(BotEvent.occurred_at.desc())
            .limit(limit)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(e.id),
                "event_type": e.event_type,
                "from_status": e.from_status,
                "to_status": e.to_status,
                "reason": e.reason,
                "payload": e.payload_json,
                "occurred_at": e.occurred_at.isoformat(),
            }
            for e in rows
        ]
    )


@bot_runtime_router.get("/{bot_id}/logs", response_model=ApiResponse[list[dict[str, Any]]])
async def get_bot_logs(
    bot_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=500),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    await _require_owned_bot(session, ctx, bot_id)
    rows = (
        await session.scalars(
            select(BotLog)
            .where(BotLog.bot_id == bot_id)
            .order_by(BotLog.logged_at.desc())
            .limit(limit)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(log.id),
                "level": log.level,
                "logger": log.logger_name,
                "message": log.message,
                "context": log.context_json,
                "logged_at": log.logged_at.isoformat(),
            }
            for log in rows
        ]
    )
