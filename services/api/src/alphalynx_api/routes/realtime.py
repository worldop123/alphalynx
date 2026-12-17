"""Centrifugo 实时连接/频道订阅 JWT 鉴权令牌与全频道快照恢复接口。"""

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from alphalynx_shared.centrifugo import CentrifugoTokenService
from alphalynx_shared.db.base import create_session_factory, set_rls_context
from alphalynx_shared.db.models import (
    Bot,
    EquitySnapshot,
    ExchangeAccount,
    RadarOpportunity,
    Tenant,
)
from alphalynx_shared.exceptions import AuthorizationError, ValidationError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import to_utc_ms, utc_now
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_centrifugo_token_service,
    get_current_user,
    get_db_engine,
)

router = APIRouter(prefix="/api/v1/realtime", tags=["realtime"])

_RADAR_TIER_RANK = {
    "free": 0,
    "basic": 0,
    "pro": 1,
    "elite": 2,
    "vip": 2,
    "enterprise": 3,
}


class RealtimeTokenRequest(BaseModel):
    """申请实时频道订阅令牌请求体。"""

    channels: list[str] = Field(default_factory=list, max_length=50)


class RealtimeTokenResponse(BaseModel):
    """返回给浏览器端 centrifuge-js 的连接 JWT 与频道订阅 JWT 映射。"""

    connection_token: str
    subscription_tokens: dict[str, str]
    expires_in_seconds: int = 3600


class ChannelSnapshotResponse(BaseModel):
    """全频道统一首屏与序列号断档恢复快照响应。"""

    channel: str
    seq: int = 0
    ts_ms: int
    snapshot: dict[str, Any]


def _required_radar_tier(channel: str) -> str:
    if channel.startswith(("radar:elite", "radar:vip", "radar:enterprise")):
        return "elite"
    if channel.startswith("radar:pro"):
        return "pro"
    return "free"


@asynccontextmanager
async def _optional_rls_session(
    request: Request, ctx: TenantUserContext
) -> AsyncIterator[AsyncSession]:
    override = getattr(request.app.state, "public_session_factory", None)
    factory = override if override is not None else create_session_factory(get_db_engine(request))
    async with factory() as session, session.begin():
        await set_rls_context(
            session,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            role=ctx.primary_role,
        )
        yield session


async def _authorize_channel(
    channel: str,
    ctx: TenantUserContext,
    request: Request,
    *,
    session_override: AsyncSession | None = None,
) -> None:
    """严格校验用户只能订阅自有 user/bot 频道、套餐允许的 radar 频道与角色允许的 admin 频道。"""
    if channel.startswith("public:"):
        return

    if channel.startswith("user:"):
        if channel != f"user:{ctx.user_id}":
            raise AuthorizationError(f"无权访问其他用户的私有频道: {channel}")
        return

    if channel.startswith("bot:"):
        raw_bot_id = channel.removeprefix("bot:").strip()
        try:
            bot_uuid = uuid.UUID(raw_bot_id)
        except ValueError as exc:
            raise ValidationError(f"非法的机器人频道标识: {channel}") from exc

        async def _check_bot(sess: AsyncSession) -> None:
            bot = await sess.scalar(
                select(Bot).where(
                    Bot.id == bot_uuid,
                    Bot.tenant_id == ctx.tenant_id,
                    Bot.user_id == ctx.user_id,
                )
            )
            if bot is None:
                raise AuthorizationError(f"无权订阅非本人拥有的机器人频道: {channel}")

        if session_override is not None:
            await _check_bot(session_override)
        else:
            async with _optional_rls_session(request, ctx) as sess:
                await _check_bot(sess)
        return

    if channel.startswith("radar:"):
        needed = _required_radar_tier(channel)
        if needed == "free":
            return

        async def _check_tier(sess: AsyncSession) -> None:
            tenant = await sess.scalar(select(Tenant).where(Tenant.id == ctx.tenant_id))
            user_tier = (tenant.plan_tier if tenant is not None else "free").strip().lower()
            if _RADAR_TIER_RANK.get(user_tier, 0) < _RADAR_TIER_RANK.get(needed, 0):
                raise AuthorizationError(
                    f"当前套餐 [{user_tier}] 无权订阅 [{channel}]，需升级至 [{needed}] 套餐"
                )

        if session_override is not None:
            await _check_tier(session_override)
        else:
            async with _optional_rls_session(request, ctx) as sess:
                await _check_tier(sess)
        return

    if channel.startswith("admin:"):
        if not any(r in {"super_admin", "operator"} for r in ctx.roles):
            raise AuthorizationError(f"仅管理员/运营角色可订阅管理频道: {channel}")
        return

    raise AuthorizationError(f"未知的实时频道命名空间: {channel}")


async def _redis_get_json(kv_store: Any, key: str) -> dict[str, Any] | None:
    if kv_store is None:
        return None
    raw = await kv_store.get(key)
    if raw is None:
        return None
    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
    loaded = json.loads(text)
    return loaded if isinstance(loaded, dict) else None


@router.get("/public-radar-preview", response_model=ApiResponse[dict[str, Any]])
async def get_public_radar_preview(
    request: Request,
    token_svc: CentrifugoTokenService = Depends(get_centrifugo_token_service),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """供落地页免登录预览 Free 级别（最多 10 条）机会雷达与真实市场热力图快照。"""
    import importlib

    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    now_ms = to_utc_ms(utc_now())
    free_cached = await _redis_get_json(kv, "realtime:snapshot:radar:free")
    cached: dict[str, Any] | None = None
    opportunities: list[dict[str, Any]] = []
    if free_cached is not None:
        channel = "radar:free"
        cached = free_cached
        raw_data = dict(cached.get("data") or {})
        opportunities = list(raw_data.get("opportunities") or [])[:10]
    else:
        channel = "radar:opportunities"
        cached = await _redis_get_json(kv, f"realtime:snapshot:{channel}")
        if cached is not None:
            pro_opps = list(cached.get("data", {}).get("opportunities") or [])
            fallback_ts = int(cached.get("ts_ms") or now_ms)
            cutoff_ms = now_ms - 300_000
            opportunities = [
                o for o in pro_opps if int(o.get("detected_at_ms") or fallback_ts) <= cutoff_ms
            ][:10]
        if not opportunities and kv is not None:
            raw_live = await kv.get("radar:latest:live_opportunities")
            if raw_live is not None:
                parsed = json.loads(raw_live.decode() if isinstance(raw_live, bytes) else str(raw_live))
                if isinstance(parsed, list):
                    opportunities = parsed[:10]
        if not opportunities and cached is None:
            live_feed = importlib.import_module("alphalynx_engine.market_data.live_feed")
            res = await live_feed.scan_live_radar_opportunities()
            opportunities = list(res.get("opportunities") or [])[:10]
            if kv is not None and opportunities and hasattr(kv, "set_ex"):
                await kv.set_ex(
                    "radar:latest:live_opportunities",
                    json.dumps(list(res.get("opportunities") or []), separators=(",", ":")),
                    15,
                )

    quotes_cache = await _redis_get_json(kv, "market:latest:quotes_summary")
    treemap_nodes = [
        {
            "symbol": str(q.get("symbol", "")).replace(":USDT", ""),
            "volumeUsdt": float(q.get("volumeUsdt") or 0),
            "changePct": float(q.get("change24h") or 0),
        }
        for q in (quotes_cache or {}).get("quotes", [])[:12]
    ]

    guest_id = "guest-radar-preview"
    conn_token = token_svc.issue_connection_token(
        user_id=guest_id,
        tenant_id="public",
        ttl_seconds=600,
    )
    sub_token = token_svc.issue_subscription_token(
        user_id=guest_id,
        channel=channel,
        ttl_seconds=600,
    )
    return success_response(
        {
            "channel": channel,
            "plan_tier": "free",
            "delayed_minutes": 5,
            "seq": int(cached.get("seq") or 0) if cached else 0,
            "ts_ms": int(cached.get("ts_ms") or now_ms) if cached else now_ms,
            "connection_token": conn_token,
            "subscription_token": sub_token,
            "opportunities": opportunities,
            "treemap_nodes": treemap_nodes,
        }
    )


@router.post("/token", response_model=ApiResponse[RealtimeTokenResponse])
async def issue_realtime_tokens(
    body: RealtimeTokenRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    token_svc: CentrifugoTokenService = Depends(get_centrifugo_token_service),  # noqa: B008
) -> ApiResponse[RealtimeTokenResponse]:
    """签发 Centrifugo 连接令牌及经细粒度权限校验的频道订阅令牌。"""
    sub_tokens: dict[str, str] = {}
    for ch in body.channels:
        await _authorize_channel(ch, ctx, request)
        sub_tokens[ch] = token_svc.issue_subscription_token(
            user_id=str(ctx.user_id),
            channel=ch,
        )

    conn_token = token_svc.issue_connection_token(
        user_id=str(ctx.user_id),
        tenant_id=str(ctx.tenant_id),
    )
    return success_response(
        RealtimeTokenResponse(
            connection_token=conn_token,
            subscription_tokens=sub_tokens,
        )
    )


@router.get("/snapshot", response_model=ApiResponse[ChannelSnapshotResponse])
async def get_channel_snapshot(
    request: Request,
    channel: str = Query(..., min_length=3),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
) -> ApiResponse[ChannelSnapshotResponse]:
    """为 public / radar / user / bot / admin 各频道提供首屏加载与 seq 断档恢复快照。"""
    await _authorize_channel(channel, ctx, request)
    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    now_ms = to_utc_ms(utc_now())

    # 1. 优先读取 Redis 频道快照（含单调递增 seq；user: 频道始终聚合全账户实时快照）
    if not channel.startswith("user:"):
        cached = await _redis_get_json(kv, f"realtime:snapshot:{channel}")
        if cached is not None:
            return success_response(
                ChannelSnapshotResponse(
                    channel=channel,
                    seq=int(cached.get("seq") or 0),
                    ts_ms=int(cached.get("ts_ms") or now_ms),
                    snapshot=dict(cached.get("data") or {}),
                )
            )

    # 2. 按频道命名空间回退构建结构化快照
    if channel.startswith("user:"):
        async with _optional_rls_session(request, ctx) as session:
            accounts = (
                await session.scalars(
                    select(ExchangeAccount).where(
                        ExchangeAccount.tenant_id == ctx.tenant_id,
                        ExchangeAccount.user_id == ctx.user_id,
                    )
                )
            ).all()
        account_snaps: list[dict[str, Any]] = []
        for acc in accounts:
            acc_id = str(acc.id)
            bal = await _redis_get_json(kv, f"account:snapshot:{acc_id}:balances")
            pos = await _redis_get_json(kv, f"account:snapshot:{acc_id}:positions")
            orders = await _redis_get_json(kv, f"account:snapshot:{acc_id}:open_orders")
            pnl = await _redis_get_json(kv, f"account:snapshot:{acc_id}:pnl")
            raw_positions = pos.get("data") if pos else []
            enriched_positions = []
            if isinstance(raw_positions, list):
                from decimal import Decimal
                from alphalynx_engine.execution.dynamic_harvest import FeeAwareNetPnlCalculator
                from alphalynx_shared.enums import OrderSide

                for row in raw_positions:
                    if not isinstance(row, dict):
                        continue
                    item = dict(row)
                    qty_d = Decimal(str(item.get("size") or item.get("contracts") or "0"))
                    entry_d = Decimal(str(item.get("entry_price") or "0"))
                    mark_d = Decimal(str(item.get("mark_price") or entry_d or "0"))
                    lev_d = Decimal(str(item.get("leverage") or "1"))
                    side_s = str(item.get("side") or "LONG").upper()
                    side_e = OrderSide.SELL if side_s in ("SHORT", "SELL") else OrderSide.BUY
                    if qty_d > 0 and entry_d > 0 and mark_d > 0:
                        val = FeeAwareNetPnlCalculator.evaluate_position(
                            side=side_e,
                            quantity=qty_d,
                            entry_price=entry_d,
                            mark_price=mark_d,
                            leverage=lev_d,
                            cumulative_funding_usdt=Decimal(str(item.get("total_funding_usdt") or "0")),
                        )
                        item["gross_unrealized_pnl_usdt"] = format(val.gross_unrealized_pnl_usdt, "f")
                        item["net_pnl_usdt"] = format(val.net_pnl_usdt, "f")
                        item["est_close_net_usdt"] = format(val.estimated_close_net_usdt, "f")
                        item["true_breakeven_price"] = format(val.true_breakeven_price, "f")
                        item["protected_breakeven_price"] = format(val.protected_breakeven_price, "f")
                        item["est_exit_fee_usdt"] = format(val.estimated_exit_fee_usdt, "f")
                    enriched_positions.append(item)
            account_snaps.append(
                {
                    "account_id": acc_id,
                    "exchange": acc.exchange,
                    "env": acc.env,
                    "is_simulated": acc.env != "live",
                    "balances": bal.get("data") if bal else {},
                    "positions": enriched_positions,
                    "open_orders": orders.get("data") if orders else [],
                    "pnl": pnl.get("data") if pnl else None,
                }
            )
        return success_response(
            ChannelSnapshotResponse(
                channel=channel,
                seq=0,
                ts_ms=now_ms,
                snapshot={"accounts": account_snaps},
            )
        )

    if channel.startswith("bot:"):
        bot_uuid = uuid.UUID(channel.removeprefix("bot:").strip())
        async with _optional_rls_session(request, ctx) as session:
            bot = await session.scalar(select(Bot).where(Bot.id == bot_uuid))
            latest_eq = await session.scalar(
                select(EquitySnapshot)
                .where(EquitySnapshot.bot_id == bot_uuid)
                .order_by(EquitySnapshot.snapshot_at.desc())
                .limit(1)
            )
        bot_eq = (
            str(latest_eq.equity_usdt)
            if latest_eq is not None
            else (
                str(bot.current_equity_usdt)
                if bot is not None and bot.current_equity_usdt is not None
                else "0"
            )
        )
        bot_upnl = (
            str(latest_eq.unrealized_pnl_usdt)
            if latest_eq is not None
            else (
                str(bot.unrealized_pnl_usdt)
                if bot is not None and bot.unrealized_pnl_usdt is not None
                else "0"
            )
        )
        return success_response(
            ChannelSnapshotResponse(
                channel=channel,
                seq=0,
                ts_ms=now_ms,
                snapshot={
                    "bot_id": str(bot_uuid),
                    "status": bot.status if bot else "unknown",
                    "symbol": bot.symbol if bot else "",
                    "allocated_equity_usdt": (
                        str(bot.allocated_equity_usdt)
                        if bot is not None and bot.allocated_equity_usdt is not None
                        else "0"
                    ),
                    "equity_usdt": bot_eq,
                    "realized_pnl_usdt": (
                        str(bot.realized_pnl_usdt)
                        if bot is not None and bot.realized_pnl_usdt is not None
                        else "0"
                    ),
                    "unrealized_pnl_usdt": bot_upnl,
                },
            )
        )

    if channel.startswith("radar:"):
        from datetime import timedelta

        async with _optional_rls_session(request, ctx) as session:
            tenant = await session.scalar(select(Tenant).where(Tenant.id == ctx.tenant_id))
            user_tier = (tenant.plan_tier if tenant is not None else "free").strip().lower()
            stmt = select(RadarOpportunity).where(RadarOpportunity.tenant_id == ctx.tenant_id)
            if _RADAR_TIER_RANK.get(user_tier, 0) < _RADAR_TIER_RANK["pro"]:
                cutoff = utc_now() - timedelta(minutes=5)
                stmt = stmt.where(RadarOpportunity.detected_at <= cutoff)
                limit_n = 10
            else:
                limit_n = 50
            opps = (
                await session.scalars(
                    stmt.order_by(
                        RadarOpportunity.score.desc(), RadarOpportunity.detected_at.desc()
                    ).limit(limit_n)
                )
            ).all()
        return success_response(
            ChannelSnapshotResponse(
                channel=channel,
                seq=0,
                ts_ms=now_ms,
                snapshot={
                    "plan_tier": user_tier,
                    "delayed_minutes": 5 if limit_n == 10 else 0,
                    "opportunities": [
                        {
                            "id": str(o.id),
                            "exchange": o.exchange,
                            "symbol": o.symbol,
                            "opportunity_type": o.opportunity_type,
                            "score": str(o.score),
                            "ai_summary": o.ai_summary,
                        }
                        for o in opps
                    ],
                },
            )
        )

    # public:* 或 admin:* 回退查询 Redis 最新公共行情 key（如 public:market.quotes / public:trades.okx.BTC-USDT）
    if channel.startswith("public:") and kv is not None:
        if channel == "public:market.quotes":
            q_snap = await _redis_get_json(kv, "market:latest:quotes_summary")
            if q_snap is not None:
                return success_response(
                    ChannelSnapshotResponse(
                        channel=channel,
                        seq=0,
                        ts_ms=int(q_snap.get("updated_at_ms") or now_ms),
                        snapshot=q_snap,
                    )
                )
        suffix = channel.removeprefix("public:")
        segments = suffix.split(".")
        if len(segments) >= 3:
            raw_t = segments[0]
            d_type = (
                "trade"
                if raw_t == "trades"
                else ("orderbook" if raw_t == "depth" else ("kline" if raw_t == "kline" else raw_t))
            )
            ex_name = segments[1]
            sym_part = segments[2]
            tf_part = segments[3] if len(segments) >= 4 else None
            latest_key = (
                f"market:latest:{d_type}:{ex_name}:{sym_part}:{tf_part}"
                if tf_part
                else f"market:latest:{d_type}:{ex_name}:{sym_part}"
            )
            pub_data = await _redis_get_json(kv, latest_key)
            if pub_data is not None:
                return success_response(
                    ChannelSnapshotResponse(
                        channel=channel,
                        seq=0,
                        ts_ms=now_ms,
                        snapshot=pub_data,
                    )
                )

    return success_response(
        ChannelSnapshotResponse(channel=channel, seq=0, ts_ms=now_ms, snapshot={})
    )
