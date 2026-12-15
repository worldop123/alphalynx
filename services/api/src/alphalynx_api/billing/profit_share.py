"""高水位线 (High-Water Mark) 可选盈利分成结算服务（默认关闭）。"""

import uuid
from decimal import Decimal

from alphalynx_shared.db.models import ProfitShareAccount, ProfitShareSettlement
from alphalynx_shared.types import HUNDRED, ZERO, quantize_decimal, utc_now
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def get_or_create_profit_share_account(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
) -> ProfitShareAccount:
    """获取或初始化用户的盈利分成配置（默认 enabled=False）。"""
    acc = await session.scalar(
        select(ProfitShareAccount).where(ProfitShareAccount.user_id == user_id)
    )
    if acc is None:
        acc = ProfitShareAccount(
            tenant_id=tenant_id,
            user_id=user_id,
            enabled=False,
            share_pct=Decimal("20"),
            high_water_mark_usdt=ZERO,
        )
        session.add(acc)
        await session.flush()
    return acc


async def settle_profit_share_hwm(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    current_equity_usdt: Decimal,
) -> ProfitShareSettlement | None:
    """仅当盈利分成启用且当前净值突破高水位线时计提分成并刷新高水位线（Decimal 精确计算）。"""
    acc = await get_or_create_profit_share_account(session, tenant_id=tenant_id, user_id=user_id)
    if not acc.enabled:
        return None

    prev_hwm = acc.high_water_mark_usdt
    if current_equity_usdt <= prev_hwm:
        settlement = ProfitShareSettlement(
            tenant_id=tenant_id,
            user_id=user_id,
            account_id=acc.id,
            previous_hwm_usdt=prev_hwm,
            new_hwm_usdt=prev_hwm,
            equity_snapshot_usdt=current_equity_usdt,
            profit_above_hwm_usdt=ZERO,
            share_pct=acc.share_pct,
            fee_due_usdt=ZERO,
            status="no_new_high",
        )
        session.add(settlement)
        await session.flush()
        return settlement

    profit_above = current_equity_usdt - prev_hwm
    fee_due = quantize_decimal(profit_above * acc.share_pct / HUNDRED, Decimal("0.0001"))
    acc.high_water_mark_usdt = current_equity_usdt
    acc.last_settled_at = utc_now()

    settlement = ProfitShareSettlement(
        tenant_id=tenant_id,
        user_id=user_id,
        account_id=acc.id,
        previous_hwm_usdt=prev_hwm,
        new_hwm_usdt=current_equity_usdt,
        equity_snapshot_usdt=current_equity_usdt,
        profit_above_hwm_usdt=profit_above,
        share_pct=acc.share_pct,
        fee_due_usdt=fee_due,
        status="settled",
    )
    session.add(settlement)
    await session.flush()
    return settlement
