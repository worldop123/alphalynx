"""Lynx Terminal 智能交易终端、Lynx Guard 仓位守护与 IF->THEN 自动化引擎路由。"""

import inspect
import json
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from alphalynx_engine.automation import (
    AUTOMATION_TEMPLATES,
    AutomationEvalSnapshot,
    ConditionAutomationEngine,
    compute_macro_countdown_minutes,
)
from alphalynx_engine.guard import (
    GuardEvalContext,
    GuardPositionSnapshot,
    LynxGuardEngine,
)
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_shared.config import get_settings
from alphalynx_shared.db.models import (
    AuditLog,
    AutomationLog,
    AutomationRule,
    EquitySnapshot,
    ExchangeAccount,
    GuardEvent,
    GuardRule,
    MacroEvent,
    Tenant,
    TerminalOrderRecord,
    TradingModeProfile,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
    RoleCode,
    TradingMode,
)
from alphalynx_shared.exceptions import NotFoundError, ValidationError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import ONE, ZERO, to_decimal, to_utc_ms, utc_now
from fastapi import APIRouter, Depends, Request, status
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
from alphalynx_api.rate_limit import get_client_ip
from alphalynx_api.rbac import require_admin_totp, require_roles

terminal_router = APIRouter(prefix="/api/v1/terminal", tags=["lynx-terminal"])
guard_router = APIRouter(prefix="/api/v1/guard", tags=["lynx-guard"])
automation_router = APIRouter(prefix="/api/v1/automation", tags=["automation"])
macro_admin_router = APIRouter(
    prefix="/api/admin/v1/macro-events",
    tags=["admin-macro-calendar"],
    dependencies=[
        Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)),
        Depends(require_admin_totp),
    ],
)


async def _resolve_user_risk_context(
    session: AsyncSession,
    request: Request,
    *,
    user_id: uuid.UUID,
    account_id: uuid.UUID | None = None,
    requested_mode: TradingMode | None = None,
    allowed_strategies: tuple[str, ...] = ("lynx_terminal", "trend_following"),
    fallback_equity: Decimal = Decimal("10000"),
) -> tuple[RiskPolicy, AccountRiskSnapshot]:
    """从真实账户快照/DB 查询用户最新权益与交易模式配置，禁止写死或盲信客户端入参。"""
    mode_row: TradingModeProfile | None = None
    if requested_mode is not None:
        mode_row = await session.scalar(
            select(TradingModeProfile)
            .where(
                TradingModeProfile.user_id == user_id,
                TradingModeProfile.mode == requested_mode.value,
            )
            .limit(1)
        )
    if mode_row is None:
        mode_row = await session.scalar(
            select(TradingModeProfile)
            .where(
                TradingModeProfile.user_id == user_id,
                TradingModeProfile.is_default.is_(True),
            )
            .limit(1)
        )
    eff_mode = requested_mode or (
        TradingMode(mode_row.mode) if mode_row is not None else TradingMode.STEADY
    )
    ack = (
        bool(getattr(mode_row, "extreme_risk_acknowledged", False))
        if mode_row is not None
        else False
    )
    policy = RiskPolicy.from_mode(
        eff_mode,
        allowed_strategies=allowed_strategies,
        extreme_mode_enabled=ack,
        extreme_risk_acknowledged=ack,
    )

    real_equity: Decimal | None = None
    redis_client = getattr(request.app.state, "kv_store", None) or getattr(
        request.app.state, "redis", None
    )
    if account_id is not None and redis_client is not None and hasattr(redis_client, "get"):
        raw = await redis_client.get(f"account:snapshot:{account_id}:pnl")
        if raw:
            try:
                parsed = json.loads(raw.decode() if isinstance(raw, bytes) else str(raw))
                eq_val = parsed.get("equity_usdt") or parsed.get("data", {}).get("equity_usdt")
                if eq_val is not None:
                    real_equity = to_decimal(eq_val)
            except Exception:
                real_equity = None

    if real_equity is None:
        snap_row = await session.scalar(
            select(EquitySnapshot)
            .where(EquitySnapshot.user_id == user_id)
            .order_by(EquitySnapshot.snapshot_at.desc())
            .limit(1)
        )
        if snap_row is not None:
            real_equity = snap_row.equity_usdt

    eq_val = real_equity if real_equity is not None and real_equity > ZERO else fallback_equity
    return policy, AccountRiskSnapshot(
        current_equity_usdt=eq_val,
        peak_equity_usdt=eq_val,
        daily_start_equity_usdt=eq_val,
        daily_pnl_usdt=ZERO,
    )


async def _dispatch_terminal_command(
    request: Request, *, action: str, payload: dict[str, Any]
) -> None:
    """将风控核准后的终端指令投递到引擎 Redis Streams，由 OrderManager 真实执行。"""
    redis_client = (
        getattr(request.app.state, "bot_command_redis", None)
        or getattr(request.app.state, "kv_store", None)
        or getattr(request.app.state, "redis", None)
    )
    if redis_client is not None and hasattr(redis_client, "xadd"):
        cmd = {
            "command_id": uuid.uuid4().hex,
            "action": action,
            "payload": payload,
            "issued_at_ms": to_utc_ms(utc_now()),
        }
        params = inspect.signature(redis_client.xadd).parameters
        if "maxlen" in params:
            await redis_client.xadd(
                "alphalynx:bot:commands",
                {"command": json.dumps(cmd, separators=(",", ":"))},
                maxlen=get_settings().redis_stream_maxlen,
                approximate=True,
            )
        else:
            await redis_client.xadd(
                "alphalynx:bot:commands",
                {"command": json.dumps(cmd, separators=(",", ":"))},
            )


_HUNDRED = Decimal("100")


def _get_shield(request: Request) -> LynxShield:
    shield: LynxShield | None = getattr(request.app.state, "lynx_shield", None)
    if shield is None:
        settings = get_api_settings(request)
        secret = settings.jwt_secret_key.get_secret_value()
        if len(secret.encode("utf-8")) < 16:
            secret = f"{secret}-lynx-shield-padding-2026"
        shield = LynxShield(signing_secret=secret)
        request.app.state.lynx_shield = shield
    return shield


def _compute_order_metrics(
    *,
    side: OrderSide,
    entry_price: Decimal,
    quantity: Decimal,
    leverage: Decimal,
    sl_price: Decimal | None,
) -> tuple[Decimal, Decimal, Decimal | None]:
    """按纯 Decimal 预估保证金、最大亏损与预估强平价。"""
    notional = (entry_price * quantity).quantize(Decimal("0.01"))
    lev = max(ONE, leverage)
    margin = (notional / lev).quantize(Decimal("0.01"))
    maint = Decimal("0.005")
    if lev <= ONE:
        liq_px: Decimal | None = None
    elif side == OrderSide.BUY:
        liq_px = max(ZERO, entry_price * (ONE - (ONE / lev) + maint)).quantize(Decimal("0.01"))
    else:
        liq_px = (entry_price * (ONE + (ONE / lev) - maint)).quantize(Decimal("0.01"))

    if sl_price is not None and sl_price > ZERO:
        max_loss = (abs(entry_price - sl_price) * quantity).quantize(Decimal("0.01"))
    else:
        max_loss = margin
    return margin, max_loss, liq_px


class TerminalPreviewRequest(BaseModel):
    side: Literal["buy", "sell"] = "buy"
    entry_price: str
    quantity: str | None = None
    risk_usdt: str | None = None
    equity_usdt: str = "10000"
    leverage: str = "3"
    sl_price: str | None = None
    sl_pct: str | None = None
    tp1_price: str | None = None
    tp1_pct: str | None = None


@terminal_router.post("/preview", response_model=ApiResponse[dict[str, Any]])
async def preview_terminal_order(
    body: TerminalPreviewRequest,
    _ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """下单前实时计算按风险金额反推仓位、预估强平价、保证金与最大亏损。"""
    entry = to_decimal(body.entry_price)
    if entry <= ZERO:
        raise ValidationError("入场参考价必须大于 0")
    lev = max(ONE, to_decimal(body.leverage))
    side = OrderSide(body.side)

    sl_px: Decimal | None = to_decimal(body.sl_price) if body.sl_price else None
    if sl_px is None and body.sl_pct:
        pct = to_decimal(body.sl_pct) / _HUNDRED
        sl_px = (entry * (ONE - pct) if side == OrderSide.BUY else entry * (ONE + pct)).quantize(
            Decimal("0.01")
        )

    qty = to_decimal(body.quantity) if body.quantity else ZERO
    if qty <= ZERO and body.risk_usdt and sl_px is not None:
        dist = abs(entry - sl_px)
        if dist <= ZERO:
            raise ValidationError("按风险金额计算仓位时止损价不能等于入场价")
        qty = (to_decimal(body.risk_usdt) / dist).quantize(Decimal("0.0001"))
    if qty <= ZERO:
        raise ValidationError("下单数量必须大于 0")

    tp1_px: Decimal | None = to_decimal(body.tp1_price) if body.tp1_price else None
    if tp1_px is None and body.tp1_pct:
        pct = to_decimal(body.tp1_pct) / _HUNDRED
        tp1_px = (entry * (ONE + pct) if side == OrderSide.BUY else entry * (ONE - pct)).quantize(
            Decimal("0.01")
        )

    margin, max_loss, liq_px = _compute_order_metrics(
        side=side, entry_price=entry, quantity=qty, leverage=lev, sl_price=sl_px
    )
    return success_response(
        {
            "computed_quantity": format(qty, "f"),
            "notional_usdt": format((entry * qty).quantize(Decimal("0.01")), "f"),
            "estimated_margin_usdt": format(margin, "f"),
            "max_loss_usdt": format(max_loss, "f"),
            "estimated_liq_price": format(liq_px, "f") if liq_px is not None else None,
            "sl_price": format(sl_px, "f") if sl_px is not None else None,
            "tp1_price": format(tp1_px, "f") if tp1_px is not None else None,
        }
    )


class AccountRatioLeg(BaseModel):
    exchange_account_id: uuid.UUID
    ratio_pct: str = "100"


class TerminalPlaceOrderRequest(BaseModel):
    accounts: list[AccountRatioLeg] = Field(min_length=1, max_length=20)
    market_type: MarketType = MarketType.LINEAR_PERP
    symbol: str = Field(min_length=3, max_length=64)
    side: Literal["buy", "sell"]
    order_type: Literal["limit", "market", "conditional"] = "limit"
    quantity: str
    price: str | None = None
    reference_price: str
    stop_price: str | None = None
    leverage: str = "2"
    sl_price: str | None = None
    tp1_price: str | None = None
    tp1_ratio_pct: str = "50"
    tp2_price: str | None = None
    tp2_ratio_pct: str = "30"
    trailing_stop_pct: str | None = None
    account_equity_usdt: str = "10000"
    trading_mode: TradingMode = TradingMode.STEADY


def _terminal_order_to_dict(row: TerminalOrderRecord) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "exchange_account_id": str(row.exchange_account_id),
        "split_group_id": row.split_group_id,
        "client_order_id": row.client_order_id,
        "exchange": row.exchange,
        "env": row.env,
        "is_simulated": row.env != AccountEnvironment.LIVE.value,
        "market_type": row.market_type,
        "symbol": row.symbol,
        "side": row.side,
        "order_type": row.order_type,
        "quantity": format(row.quantity, "f"),
        "price": format(row.price, "f") if row.price is not None else None,
        "stop_price": format(row.stop_price, "f") if row.stop_price is not None else None,
        "tp1_price": format(row.tp1_price, "f") if row.tp1_price is not None else None,
        "tp1_ratio_pct": format(row.tp1_ratio_pct, "f"),
        "tp2_price": format(row.tp2_price, "f") if row.tp2_price is not None else None,
        "tp2_ratio_pct": format(row.tp2_ratio_pct, "f"),
        "trailing_stop_pct": (
            format(row.trailing_stop_pct, "f") if row.trailing_stop_pct is not None else None
        ),
        "sl_price": format(row.sl_price, "f") if row.sl_price is not None else None,
        "estimated_liq_price": (
            format(row.estimated_liq_price, "f") if row.estimated_liq_price is not None else None
        ),
        "estimated_margin_usdt": format(row.estimated_margin_usdt, "f"),
        "max_loss_usdt": format(row.max_loss_usdt, "f"),
        "leverage": format(row.leverage, "f"),
        "status": row.status,
        "risk_decision": row.risk_decision,
        "risk_reason": row.risk_reason,
        "created_at": row.created_at.isoformat(),
    }


@terminal_router.post(
    "/orders", response_model=ApiResponse[dict[str, Any]], status_code=status.HTTP_201_CREATED
)
async def place_terminal_orders(
    body: TerminalPlaceOrderRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """智能终端下单：支持多账户按比例同步拆单、分批止盈与移动止损，全部经由 LynxShield 审核。"""
    total_ratio = sum((to_decimal(leg.ratio_pct) for leg in body.accounts), ZERO)
    if total_ratio <= ZERO:
        raise ValidationError("多账户分摊比例之和必须大于 0")

    tp1_r = to_decimal(body.tp1_ratio_pct)
    tp2_r = to_decimal(body.tp2_ratio_pct)
    if tp1_r + tp2_r > _HUNDRED:
        raise ValidationError("分批止盈比例之和不能超过 100%")

    total_qty = to_decimal(body.quantity)
    ref_px = to_decimal(body.reference_price)
    px = to_decimal(body.price) if body.price else None
    stop_px = to_decimal(body.stop_price) if body.stop_price else None
    sl_px = to_decimal(body.sl_price) if body.sl_price else None
    tp1_px = to_decimal(body.tp1_price) if body.tp1_price else None
    tp2_px = to_decimal(body.tp2_price) if body.tp2_price else None
    trail_pct = to_decimal(body.trailing_stop_pct) if body.trailing_stop_pct else None
    lev = max(ONE, to_decimal(body.leverage))
    eq_usdt = to_decimal(body.account_equity_usdt)
    side = OrderSide(body.side)
    otype = (
        OrderType.CONDITIONAL if body.order_type == "conditional" else OrderType(body.order_type)
    )

    shield = _get_shield(request)
    split_group = uuid.uuid4().hex if len(body.accounts) > 1 else None
    created_orders: list[dict[str, Any]] = []

    for leg in body.accounts:
        acc = await session.scalar(
            select(ExchangeAccount).where(
                ExchangeAccount.id == leg.exchange_account_id,
                ExchangeAccount.user_id == ctx.user_id,
            )
        )
        if acc is None:
            raise NotFoundError(f"未找到交易所账户 {leg.exchange_account_id}")

        policy, acct_snap = await _resolve_user_risk_context(
            session,
            request,
            user_id=ctx.user_id,
            account_id=acc.id,
            requested_mode=body.trading_mode,
            allowed_strategies=("lynx_terminal", "trend_following"),
            fallback_equity=eq_usdt,
        )
        ratio = to_decimal(leg.ratio_pct) / total_ratio
        leg_qty = (total_qty * ratio).quantize(Decimal("0.0001"))
        if leg_qty <= ZERO:
            continue

        from alphalynx_engine.ssot import build_terminal_client_order_id

        cid = build_terminal_client_order_id(str(acc.id))
        intent = OrderIntent(
            intent_id=cid,
            tenant_id=str(ctx.tenant_id),
            user_id=str(ctx.user_id),
            bot_id=f"terminal:{acc.id}",
            credential_id=str(acc.id),
            exchange=ExchangeId(acc.exchange),
            environment=AccountEnvironment(acc.env),
            market_type=body.market_type,
            symbol=body.symbol,
            side=side,
            order_type=otype,
            quantity=leg_qty,
            price=px,
            reference_price=ref_px,
            leverage=lev,
            stop_loss_price=sl_px,
            strategy_code="lynx_terminal",
        )
        verdict = shield.evaluate(intent, policy=policy, account=acct_snap)
        if verdict.decision != RiskDecision.APPROVED:
            raise ValidationError(f"LynxShield 风控拦截 ({acc.label}): {verdict.reason}")

        final_qty = verdict.adjusted_intent.quantity if verdict.adjusted_intent else leg_qty
        entry_ref = px or ref_px
        margin, max_loss, liq_px = _compute_order_metrics(
            side=side, entry_price=entry_ref, quantity=final_qty, leverage=lev, sl_price=sl_px
        )
        rec = TerminalOrderRecord(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            exchange_account_id=acc.id,
            split_group_id=split_group,
            client_order_id=cid,
            exchange_order_id=None,
            exchange=acc.exchange,
            env=acc.env,
            market_type=body.market_type.value,
            symbol=body.symbol,
            side=side.value,
            order_type=body.order_type,
            quantity=final_qty,
            price=px,
            stop_price=stop_px,
            tp1_price=tp1_px,
            tp1_ratio_pct=tp1_r,
            tp2_price=tp2_px,
            tp2_ratio_pct=tp2_r,
            trailing_stop_pct=trail_pct,
            sl_price=sl_px,
            estimated_liq_price=liq_px,
            estimated_margin_usdt=margin,
            max_loss_usdt=max_loss,
            leverage=lev,
            status="open",
            risk_decision=verdict.decision.value,
            risk_reason=verdict.reason,
        )
        session.add(rec)
        await session.flush()
        await _dispatch_terminal_command(
            request,
            action="terminal_place_order",
            payload={
                "order_id": str(rec.id),
                "client_order_id": cid,
                "exchange_account_id": str(acc.id),
                "symbol": body.symbol,
                "side": side.value,
                "order_type": body.order_type,
                "quantity": format(final_qty, "f"),
                "price": format(px, "f") if px is not None else None,
                "sl_price": format(sl_px, "f") if sl_px is not None else None,
                "tp1_price": format(tp1_px, "f") if tp1_px is not None else None,
            },
        )
        created_orders.append(_terminal_order_to_dict(rec))

    return success_response({"split_group_id": split_group, "orders": created_orders})


class AmendTpSlRequest(BaseModel):
    tp1_price: str | None = None
    sl_price: str | None = None


@terminal_router.patch("/orders/{order_id}/tpsl", response_model=ApiResponse[dict[str, Any]])
async def drag_amend_order_tpsl(
    order_id: uuid.UUID,
    body: AmendTpSlRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """K 线图拖拽止盈止损线后同步校验并修改订单保护价。"""
    rec = await session.scalar(
        select(TerminalOrderRecord).where(
            TerminalOrderRecord.id == order_id, TerminalOrderRecord.user_id == ctx.user_id
        )
    )
    if rec is None:
        raise NotFoundError("终端订单不存在")

    new_sl = to_decimal(body.sl_price) if body.sl_price is not None else rec.sl_price
    new_tp1 = to_decimal(body.tp1_price) if body.tp1_price is not None else rec.tp1_price

    # 经由 LynxShield 重验修改后的止损保护价
    ref_px = rec.price or Decimal("95000")
    shield = _get_shield(request)
    intent = OrderIntent(
        intent_id=f"amend-{rec.client_order_id}",
        tenant_id=str(ctx.tenant_id),
        user_id=str(ctx.user_id),
        bot_id=f"terminal:{rec.exchange_account_id}",
        credential_id=str(rec.exchange_account_id),
        exchange=ExchangeId(rec.exchange),
        environment=AccountEnvironment(rec.env),
        market_type=MarketType(rec.market_type),
        symbol=rec.symbol,
        side=OrderSide(rec.side),
        order_type=OrderType.LIMIT,
        quantity=rec.quantity,
        price=rec.price,
        reference_price=ref_px,
        leverage=rec.leverage,
        stop_loss_price=new_sl,
        strategy_code="lynx_terminal",
    )
    policy, acct_snap = await _resolve_user_risk_context(
        session,
        request,
        user_id=ctx.user_id,
        account_id=rec.exchange_account_id,
        allowed_strategies=("lynx_terminal",),
    )
    verdict = shield.evaluate(intent, policy=policy, account=acct_snap)
    if verdict.decision != RiskDecision.APPROVED:
        raise ValidationError(f"修改止盈止损未通过风控: {verdict.reason}")

    rec.sl_price = new_sl
    rec.tp1_price = new_tp1
    if new_sl is not None:
        rec.max_loss_usdt = (abs(ref_px - new_sl) * rec.quantity).quantize(Decimal("0.01"))
    await session.flush()
    await _dispatch_terminal_command(
        request,
        action="terminal_amend_tpsl",
        payload={
            "order_id": str(rec.id),
            "client_order_id": rec.client_order_id,
            "sl_price": format(new_sl, "f") if new_sl is not None else None,
            "tp1_price": format(new_tp1, "f") if new_tp1 is not None else None,
        },
    )
    return success_response(_terminal_order_to_dict(rec))


class CancelAllOrdersRequest(BaseModel):
    confirmed: bool = False


@terminal_router.post("/orders/cancel-all", response_model=ApiResponse[dict[str, Any]])
async def cancel_all_terminal_orders(
    body: CancelAllOrdersRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """Esc 一键撤销全部活跃挂单（强制二次确认）。"""
    if not body.confirmed:
        raise ValidationError("批量撤单需要确认 confirmed=true")
    rows = (
        await session.scalars(
            select(TerminalOrderRecord).where(
                TerminalOrderRecord.user_id == ctx.user_id,
                TerminalOrderRecord.status == "open",
            )
        )
    ).all()
    for r in rows:
        r.status = "canceled"
    await session.flush()
    return success_response({"canceled_count": len(rows)})


@terminal_router.get("/orders", response_model=ApiResponse[list[dict[str, Any]]])
async def list_terminal_orders(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询用户在智能终端提交的委托列表。"""
    rows = (
        await session.scalars(
            select(TerminalOrderRecord)
            .where(TerminalOrderRecord.user_id == ctx.user_id)
            .order_by(TerminalOrderRecord.created_at.desc())
            .limit(100)
        )
    ).all()
    return success_response([_terminal_order_to_dict(r) for r in rows])


@terminal_router.get("/workspace", response_model=ApiResponse[dict[str, Any]])
async def get_terminal_workspace(
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """返回交易所真实持仓、全部挂单（自动区分 🤖 机器人与 👤 外部手动）及多钱包同步健康度。"""
    rows = (
        await session.scalars(
            select(TerminalOrderRecord)
            .where(TerminalOrderRecord.user_id == ctx.user_id)
            .order_by(TerminalOrderRecord.created_at.desc())
            .limit(100)
        )
    ).all()
    db_items = [_terminal_order_to_dict(r) for r in rows]

    accounts = (
        await session.scalars(
            select(ExchangeAccount).where(
                ExchangeAccount.user_id == ctx.user_id,
                ExchangeAccount.status == "active",
            )
        )
    ).all()

    from alphalynx_shared.db.models import Bot, BotOrder

    active_bots = (
        await session.scalars(
            select(Bot).where(
                Bot.user_id == ctx.user_id,
                Bot.status.in_(["running", "paper"]),
            )
        )
    ).all()
    bot_ids = [b.id for b in active_bots]
    bot_order_pairs: set[tuple[str, str]] = set()
    if bot_ids:
        ord_rows = (
            await session.execute(
                select(BotOrder.bot_id, BotOrder.symbol).where(BotOrder.bot_id.in_(bot_ids))
            )
        ).all()
        for b_id, sym in ord_rows:
            norm_sym = str(sym or "").upper().replace("-", "/").split(":")[0]
            bot_order_pairs.add((str(b_id), norm_sym))

    kv = getattr(request.app.state, "kv_store", None) or getattr(request.app.state, "redis", None)
    exchange_open_orders: list[dict[str, Any]] = []
    exchange_positions: list[dict[str, Any]] = []
    balances_by_account: list[dict[str, Any]] = []
    all_wallets: list[dict[str, Any]] = []
    account_health: list[dict[str, Any]] = []
    seen_order_keys: set[str] = set()

    async def _load_snap(acc_id: uuid.UUID, sec: str) -> dict[str, Any] | None:
        if kv is None or not hasattr(kv, "get"):
            return None
        raw = await kv.get(f"account:snapshot:{acc_id}:{sec}")
        if raw is None:
            return None
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        doc = json.loads(text)
        return doc if isinstance(doc, dict) else None

    for acc in accounts:
        bal_doc = await _load_snap(acc.id, "balances")
        wal_doc = await _load_snap(acc.id, "all_wallets")
        pos_doc = await _load_snap(acc.id, "positions")
        ord_doc = await _load_snap(acc.id, "open_orders")
        health_doc = await _load_snap(acc.id, "health")

        h_data = (
            health_doc.get("data")
            if isinstance(health_doc, dict) and isinstance(health_doc.get("data"), dict)
            else dict((acc.permissions or {}).get("sync_health") or {})
        )
        account_health.append(
            {
                "account_id": str(acc.id),
                "exchange": acc.exchange,
                "env": acc.env,
                "label": acc.label,
                "ws_status": h_data.get("ws_status") or acc.status,
                "last_msg_ts_ms": h_data.get("last_msg_ts_ms") or 0,
                "last_reconcile_ts_ms": h_data.get("last_reconcile_ts_ms") or 0,
                "last_error": h_data.get("last_error"),
            }
        )
        if bal_doc and bal_doc.get("data"):
            balances_by_account.append(
                {
                    "account_id": str(acc.id),
                    "exchange": acc.exchange,
                    "env": acc.env,
                    "label": acc.label,
                    "balances": bal_doc.get("data"),
                    "updated_at_ms": bal_doc.get("updated_at_ms"),
                }
            )
        if wal_doc and isinstance(wal_doc.get("data"), list):
            for w in wal_doc["data"]:
                if isinstance(w, dict):
                    all_wallets.append(
                        {"account_id": str(acc.id), "exchange": acc.exchange, "env": acc.env, **w}
                    )
        if pos_doc and isinstance(pos_doc.get("data"), list):
            for p in pos_doc["data"]:
                if not isinstance(p, dict):
                    continue
                qty_val = p.get("contracts") or p.get("size") or "0"
                try:
                    if Decimal(str(qty_val)) == ZERO:
                        continue
                except Exception:
                    continue
                matched_bot = None
                if not p.get("bot_id"):
                    pos_norm_sym = (
                        str(p.get("symbol") or "").upper().replace("-", "/").split(":")[0]
                    )
                    for ab in active_bots:
                        if ab.exchange == acc.exchange and ab.environment == acc.env:
                            if (str(ab.id), pos_norm_sym) in bot_order_pairs:
                                matched_bot = ab
                                break
                is_manual = (
                    False
                    if matched_bot is not None
                    else bool(p.get("is_manual", not bool(p.get("bot_id"))))
                )
                exchange_positions.append(
                    {
                        "id": f"{acc.id}:{p.get('symbol')}:{p.get('side')}",
                        "account_id": str(acc.id),
                        "exchange": acc.exchange,
                        "env": acc.env,
                        "label": acc.label,
                        **p,
                        **({"bot_id": str(matched_bot.id)} if matched_bot is not None else {}),
                        "size": str(qty_val),
                        "is_manual": is_manual,
                        "source": (
                            f"🤖 机器人 · {matched_bot.name}"
                            if matched_bot is not None
                            else (p.get("source") or ("👤 外部手动" if is_manual else "🤖 机器人执行"))
                        ),
                        "data_source": p.get("data_source") or f"{acc.exchange}_{acc.env}",
                        "synced_at_ms": p.get("synced_at_ms") or pos_doc.get("updated_at_ms"),
                    }
                )
        if ord_doc and isinstance(ord_doc.get("data"), list):
            for o in ord_doc["data"]:
                if not isinstance(o, dict):
                    continue
                oid = str(o.get("order_id") or "")
                cid = str(o.get("client_order_id") or "")
                if oid:
                    seen_order_keys.add(oid)
                if cid:
                    seen_order_keys.add(cid)
                is_manual = bool(o.get("is_manual", True))
                exchange_open_orders.append(
                    {
                        "id": oid or cid or str(uuid.uuid4()),
                        "order_id": oid,
                        "exchange_account_id": str(acc.id),
                        "exchange": acc.exchange,
                        "env": acc.env,
                        "label": acc.label,
                        **o,
                        "quantity": str(o.get("amount") or o.get("quantity") or "0"),
                        "is_manual": is_manual,
                        "source_label": o.get("source_label")
                        or ("👤 外部手动" if is_manual else "🤖 机器人"),
                        "data_source": o.get("data_source") or f"{acc.exchange}_{acc.env}",
                        "synced_at_ms": o.get("synced_at_ms") or ord_doc.get("updated_at_ms"),
                    }
                )

    merged_open = list(exchange_open_orders)
    for local_ord in db_items:
        if local_ord["status"] != "open":
            continue
        if (
            local_ord.get("client_order_id") in seen_order_keys
            or local_ord.get("exchange_order_id") in seen_order_keys
        ):
            continue
        # 仅保留尚未被交易所同步覆盖的本地影子单或排队中指令
        merged_open.append(
            {
                **local_ord,
                "is_manual": False,
                "source_label": "🏠 本地影子盘"
                if local_ord.get("env") == "shadow"
                else "⚡ 交易终端(待同步)",
            }
        )

    return success_response(
        {
            "open_orders": merged_open,
            "positions": exchange_positions,
            "balances": balances_by_account,
            "all_wallets": all_wallets,
            "account_health": account_health,
            "order_history": db_items,
        }
    )


# --- Lynx Guard 仓位守护 ---


class CreateGuardRuleRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    exchange: str | None = None
    symbol: str | None = None
    direction: Literal["long", "short", "both"] = "both"
    is_default: bool = False
    sl_mode: Literal["fixed_pct", "atr", "max_loss_usdt"] = "fixed_pct"
    sl_value: str = "3"
    tp_pct: str | None = None
    trailing_tp_pct: str | None = None
    breakeven_trigger_pct: str | None = None
    liq_alert_pct: str = "8"
    liq_auto_reduce_pct: str = "0"


def _guard_rule_to_dict(r: GuardRule) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "name": r.name,
        "exchange": r.exchange,
        "symbol": r.symbol,
        "direction": r.direction,
        "is_default": r.is_default,
        "sl_mode": r.sl_mode,
        "sl_value": format(r.sl_value, "f"),
        "tp_pct": format(r.tp_pct, "f") if r.tp_pct is not None else None,
        "trailing_tp_pct": (
            format(r.trailing_tp_pct, "f") if r.trailing_tp_pct is not None else None
        ),
        "breakeven_trigger_pct": (
            format(r.breakeven_trigger_pct, "f") if r.breakeven_trigger_pct is not None else None
        ),
        "liq_alert_pct": format(r.liq_alert_pct, "f"),
        "liq_auto_reduce_pct": format(r.liq_auto_reduce_pct, "f"),
        "enabled": r.enabled,
    }


@guard_router.get("/rules", response_model=ApiResponse[list[dict[str, Any]]])
async def list_guard_rules(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(GuardRule)
            .where(GuardRule.user_id == ctx.user_id)
            .order_by(GuardRule.created_at.desc())
        )
    ).all()
    return success_response([_guard_rule_to_dict(r) for r in rows])


@guard_router.post(
    "/rules", response_model=ApiResponse[dict[str, Any]], status_code=status.HTTP_201_CREATED
)
async def create_guard_rule(
    body: CreateGuardRuleRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    row = GuardRule(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        name=body.name.strip(),
        exchange=body.exchange.strip().lower() if body.exchange else None,
        symbol=body.symbol.strip().upper() if body.symbol else None,
        direction=body.direction,
        is_default=body.is_default,
        sl_mode=body.sl_mode,
        sl_value=to_decimal(body.sl_value),
        tp_pct=to_decimal(body.tp_pct) if body.tp_pct else None,
        trailing_tp_pct=to_decimal(body.trailing_tp_pct) if body.trailing_tp_pct else None,
        breakeven_trigger_pct=(
            to_decimal(body.breakeven_trigger_pct) if body.breakeven_trigger_pct else None
        ),
        liq_alert_pct=to_decimal(body.liq_alert_pct),
        liq_auto_reduce_pct=to_decimal(body.liq_auto_reduce_pct),
        enabled=True,
    )
    session.add(row)
    await session.flush()
    return success_response(_guard_rule_to_dict(row))


class EvaluateGuardPositionRequest(BaseModel):
    exchange_account_id: uuid.UUID
    exchange: str = "okx"
    environment: AccountEnvironment = AccountEnvironment.DEMO
    symbol: str = "BTC/USDT:USDT"
    direction: Literal["long", "short"] = "long"
    quantity: str
    entry_price: str
    mark_price: str
    liquidation_price: str | None = None
    leverage: str = "3"


@guard_router.post("/evaluate", response_model=ApiResponse[dict[str, Any]])
async def evaluate_manual_position_guard(
    body: EvaluateGuardPositionRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """实时评估 App 手动开仓并按套餐等级（Free 免费基础止损 / Pro 完整守护）写日志。"""
    tenant = await session.scalar(select(Tenant).where(Tenant.id == ctx.tenant_id))
    plan_tier = tenant.plan_tier if tenant is not None else "free"
    rules = (await session.scalars(select(GuardRule).where(GuardRule.user_id == ctx.user_id))).all()
    guard = LynxGuardEngine(shield=_get_shield(request))
    pos = GuardPositionSnapshot(
        exchange_account_id=str(body.exchange_account_id),
        exchange=body.exchange,
        environment=body.environment,
        symbol=body.symbol,
        direction=body.direction,
        quantity=to_decimal(body.quantity),
        entry_price=to_decimal(body.entry_price),
        mark_price=to_decimal(body.mark_price),
        liquidation_price=to_decimal(body.liquidation_price) if body.liquidation_price else None,
        leverage=max(ONE, to_decimal(body.leverage)),
    )
    policy, acct_snap = await _resolve_user_risk_context(
        session,
        request,
        user_id=ctx.user_id,
        account_id=body.exchange_account_id,
        allowed_strategies=("lynx_guard",),
    )
    plan = guard.evaluate_position(
        pos,
        rules=list(rules),
        ctx=GuardEvalContext(
            tenant_id=str(ctx.tenant_id),
            user_id=str(ctx.user_id),
            plan_tier=plan_tier,
            policy=policy,
            account=acct_snap,
        ),
    )
    for act in plan.actions:
        session.add(
            GuardEvent(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                rule_id=uuid.UUID(plan.matched_rule_id) if plan.matched_rule_id else None,
                exchange_account_id=body.exchange_account_id,
                exchange=body.exchange,
                symbol=body.symbol,
                direction=body.direction,
                action_type=str(act["action"]),
                severity="warning" if "liquidation" in str(act["action"]) else "info",
                details_json=act,
            )
        )
    await session.flush()
    return success_response(
        {
            "plan_tier": plan_tier,
            "matched_rule_id": plan.matched_rule_id,
            "rule_name": plan.rule_name,
            "sl_price": format(plan.sl_price, "f") if plan.sl_price is not None else None,
            "tp_price": format(plan.tp_price, "f") if plan.tp_price is not None else None,
            "breakeven_triggered": plan.breakeven_triggered,
            "liquidation_distance_pct": (
                format(plan.liquidation_distance_pct, "f")
                if plan.liquidation_distance_pct is not None
                else None
            ),
            "liquidation_alert_triggered": plan.liquidation_alert_triggered,
            "auto_reduce_qty": format(plan.auto_reduce_qty, "f"),
            "actions": plan.actions,
        }
    )


@guard_router.get("/events", response_model=ApiResponse[list[dict[str, Any]]])
async def list_guard_events(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(GuardEvent)
            .where(GuardEvent.user_id == ctx.user_id)
            .order_by(GuardEvent.triggered_at.desc())
            .limit(100)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "exchange": r.exchange,
                "symbol": r.symbol,
                "direction": r.direction,
                "action_type": r.action_type,
                "severity": r.severity,
                "details": r.details_json,
                "triggered_at": r.triggered_at.isoformat(),
            }
            for r in rows
        ]
    )


# --- IF -> THEN 条件自动化引擎 & 宏观事件日历 ---


@automation_router.get("/templates", response_model=ApiResponse[list[dict[str, Any]]])
async def list_automation_templates() -> ApiResponse[list[dict[str, Any]]]:
    return success_response(AUTOMATION_TEMPLATES)


class CreateAutomationRuleRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    condition_tree: dict[str, Any]
    action_type: str
    action_params: dict[str, Any] = Field(default_factory=dict)
    cooldown_seconds: int = Field(default=300, ge=10, le=86400)


def _auto_rule_to_dict(r: AutomationRule) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "name": r.name,
        "description": r.description,
        "condition_tree": r.condition_tree_json,
        "action_type": r.action_type,
        "action_params": r.action_params_json,
        "cooldown_seconds": r.cooldown_seconds,
        "last_triggered_at": r.last_triggered_at.isoformat() if r.last_triggered_at else None,
        "enabled": r.enabled,
    }


@automation_router.get("/rules", response_model=ApiResponse[list[dict[str, Any]]])
async def list_automation_rules(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(AutomationRule)
            .where(AutomationRule.user_id == ctx.user_id)
            .order_by(AutomationRule.created_at.desc())
        )
    ).all()
    return success_response([_auto_rule_to_dict(r) for r in rows])


@automation_router.post(
    "/rules", response_model=ApiResponse[dict[str, Any]], status_code=status.HTTP_201_CREATED
)
async def create_automation_rule(
    body: CreateAutomationRuleRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    row = AutomationRule(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        name=body.name.strip(),
        description=body.description.strip(),
        condition_tree_json=body.condition_tree,
        action_type=body.action_type.strip(),
        action_params_json=body.action_params,
        cooldown_seconds=body.cooldown_seconds,
        enabled=True,
    )
    session.add(row)
    await session.flush()
    return success_response(_auto_rule_to_dict(row))


class EvaluateAutomationRequest(BaseModel):
    prices: dict[str, str] = Field(default_factory=dict)
    change_pcts: dict[str, str] = Field(default_factory=dict)
    funding_rates: dict[str, str] = Field(default_factory=dict)
    radar_score: str = "0"
    radar_type: str = ""
    drawdown_pct: str = "0"
    account_equity_usdt: str = "10000"


@automation_router.post("/evaluate", response_model=ApiResponse[list[dict[str, Any]]])
async def evaluate_user_automation_rules(
    body: EvaluateAutomationRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    now = utc_now()
    macro_rows = (
        await session.scalars(select(MacroEvent).where(MacroEvent.is_active.is_(True)))
    ).all()
    countdowns = compute_macro_countdown_minutes(list(macro_rows), now=now)

    snap = AutomationEvalSnapshot(
        prices={k: to_decimal(v) for k, v in body.prices.items()},
        change_pcts={k: to_decimal(v) for k, v in body.change_pcts.items()},
        funding_rates={k: to_decimal(v) for k, v in body.funding_rates.items()},
        radar_score=to_decimal(body.radar_score),
        radar_type=body.radar_type,
        drawdown_pct=to_decimal(body.drawdown_pct),
        account_equity_usdt=to_decimal(body.account_equity_usdt),
        macro_countdown_min=countdowns,
        now_utc=now,
    )
    rules = (
        await session.scalars(
            select(AutomationRule).where(
                AutomationRule.user_id == ctx.user_id,
                AutomationRule.enabled.is_(True),
            )
        )
    ).all()
    engine = ConditionAutomationEngine(shield=_get_shield(request))
    policy, acct = await _resolve_user_risk_context(
        session,
        request,
        user_id=ctx.user_id,
        allowed_strategies=("automation_engine",),
        fallback_equity=snap.account_equity_usdt,
    )
    outcomes: list[dict[str, Any]] = []
    for r in rules:
        out = engine.evaluate_rule(
            r,
            snap,
            tenant_id=str(ctx.tenant_id),
            user_id=str(ctx.user_id),
            policy=policy,
            account=acct,
        )
        if out.status == "triggered":
            r.last_triggered_at = now
        if out.matched:
            session.add(
                AutomationLog(
                    tenant_id=ctx.tenant_id,
                    user_id=ctx.user_id,
                    rule_id=r.id,
                    status=out.status,
                    risk_decision=out.risk_decision,
                    matched_snapshot_json={
                        "prices": body.prices,
                        "drawdown_pct": body.drawdown_pct,
                        "macro_countdown_min": {k: str(v) for k, v in countdowns.items()},
                    },
                    action_result_json=out.action_result,
                    executed_at=now,
                )
            )
        outcomes.append(
            {
                "rule_id": out.rule_id,
                "rule_name": out.rule_name,
                "status": out.status,
                "risk_decision": out.risk_decision,
                "action_type": out.action_type,
                "action_result": out.action_result,
            }
        )
    await session.flush()
    return success_response(outcomes)


@automation_router.get("/logs", response_model=ApiResponse[list[dict[str, Any]]])
async def list_automation_logs(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(AutomationLog)
            .where(AutomationLog.user_id == ctx.user_id)
            .order_by(AutomationLog.executed_at.desc())
            .limit(100)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "rule_id": str(r.rule_id),
                "status": r.status,
                "risk_decision": r.risk_decision,
                "action_result": r.action_result_json,
                "executed_at": r.executed_at.isoformat(),
            }
            for r in rows
        ]
    )


@automation_router.get("/macro-events", response_model=ApiResponse[list[dict[str, Any]]])
async def list_macro_events(
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(MacroEvent)
            .where(MacroEvent.is_active.is_(True))
            .order_by(MacroEvent.event_time_utc.asc())
        )
    ).all()
    now = utc_now()
    return success_response(
        [
            {
                "id": str(r.id),
                "code": r.code,
                "title": r.title,
                "country": r.country,
                "impact_level": r.impact_level,
                "event_time_utc": r.event_time_utc.isoformat(),
                "countdown_minutes": round((r.event_time_utc - now).total_seconds() / 60.0, 1)
                if r.event_time_utc.tzinfo
                else round(
                    (r.event_time_utc.replace(tzinfo=now.tzinfo) - now).total_seconds() / 60.0, 1
                ),
                "forecast": r.forecast,
                "previous": r.previous,
                "actual": r.actual,
            }
            for r in rows
        ]
    )


class CreateMacroEventRequest(BaseModel):
    code: str = Field(min_length=2, max_length=48)
    title: str = Field(min_length=2, max_length=160)
    country: str = "US"
    impact_level: Literal["low", "medium", "high"] = "high"
    event_time_utc: datetime
    forecast: str | None = None
    previous: str | None = None


@macro_admin_router.post(
    "", response_model=ApiResponse[dict[str, Any]], status_code=status.HTTP_201_CREATED
)
async def admin_create_macro_event(
    body: CreateMacroEventRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    ev = MacroEvent(
        code=body.code.strip().upper(),
        title=body.title.strip(),
        country=body.country.strip().upper(),
        impact_level=body.impact_level,
        event_time_utc=body.event_time_utc,
        forecast=body.forecast,
        previous=body.previous,
        source="admin",
        is_active=True,
    )
    session.add(ev)
    await session.flush()
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="admin.macro_event.create",
            resource_type="macro_event",
            resource_id=str(ev.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"before": None, "after": {"code": ev.code, "title": ev.title}},
        )
    )
    return success_response({"id": str(ev.id), "code": ev.code, "title": ev.title})
