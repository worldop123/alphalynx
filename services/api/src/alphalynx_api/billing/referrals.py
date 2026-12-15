"""多级邀请返佣：层级比例配置、佣金记账与冻结期解锁、USDT 提现申请与后台审核。"""

import uuid
from datetime import timedelta
from decimal import Decimal

from alphalynx_shared.db.models import (
    CommissionWithdrawal,
    PaymentOrder,
    ReferralCommission,
    ReferralConfig,
    User,
)
from alphalynx_shared.enums import CommissionStatus, WithdrawalStatus
from alphalynx_shared.exceptions import NotFoundError, ValidationError
from alphalynx_shared.types import HUNDRED, ZERO, quantize_decimal, utc_now
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

DEFAULT_REFERRAL_TIERS: tuple[tuple[int, Decimal, int], ...] = (
    (1, Decimal("20"), 7),
    (2, Decimal("8"), 7),
    (3, Decimal("3"), 7),
)


async def ensure_referral_configs_seeded(session: AsyncSession) -> list[ReferralConfig]:
    """幂等初始化三级默认邀请返佣规则（可由后台管理调整）。"""
    existing = {c.level: c for c in (await session.scalars(select(ReferralConfig))).all()}
    for lvl, rate, freeze_days in DEFAULT_REFERRAL_TIERS:
        if lvl in existing:
            continue
        cfg = ReferralConfig(
            level=lvl,
            rate_pct=rate,
            freeze_days=freeze_days,
            min_withdraw_usdt=Decimal("20"),
            is_active=True,
        )
        session.add(cfg)
        existing[lvl] = cfg
    await session.flush()
    return sorted(existing.values(), key=lambda c: c.level)


async def distribute_order_commissions(
    session: AsyncSession, order: PaymentOrder
) -> list[ReferralCommission]:
    """当支付订单成交时，沿邀请关系链向上分发多级佣金（默认进入冻结期）。"""
    configs = [c for c in await ensure_referral_configs_seeded(session) if c.is_active]
    payer = await session.scalar(select(User).where(User.id == order.user_id))
    if payer is None:
        return []

    created: list[ReferralCommission] = []
    curr_user: User | None = payer
    now = utc_now()

    for cfg in configs:
        if curr_user is None or curr_user.inviter_user_id is None:
            break
        beneficiary = await session.scalar(select(User).where(User.id == curr_user.inviter_user_id))
        if beneficiary is None:
            break
        existing = await session.scalar(
            select(ReferralCommission).where(
                ReferralCommission.order_id == order.id,
                ReferralCommission.beneficiary_user_id == beneficiary.id,
                ReferralCommission.level == cfg.level,
            )
        )
        if existing is None and cfg.rate_pct > ZERO:
            comm_amt = quantize_decimal(
                order.amount_usdt * cfg.rate_pct / HUNDRED, Decimal("0.0001")
            )
            rec = ReferralCommission(
                tenant_id=beneficiary.tenant_id,
                user_id=beneficiary.id,
                beneficiary_user_id=beneficiary.id,
                source_user_id=payer.id,
                order_id=order.id,
                level=cfg.level,
                commission_rate_pct=cfg.rate_pct,
                amount_usdt=comm_amt,
                status=CommissionStatus.FROZEN.value,
                unlock_at=now + timedelta(days=cfg.freeze_days),
            )
            session.add(rec)
            created.append(rec)
        curr_user = beneficiary

    await session.flush()
    return created


async def unlock_matured_commissions(session: AsyncSession) -> int:
    """将已过冻结期的佣金从 frozen 转为可提现 available。"""
    now = utc_now()
    rows = (
        await session.scalars(
            select(ReferralCommission).where(
                ReferralCommission.status == CommissionStatus.FROZEN.value,
                ReferralCommission.unlock_at <= now,
            )
        )
    ).all()
    for row in rows:
        row.status = CommissionStatus.AVAILABLE.value
    await session.flush()
    return len(rows)


async def request_commission_withdrawal(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    amount_usdt: Decimal,
    network: str,
    wallet_address: str,
) -> CommissionWithdrawal:
    """申请将已解冻可提现佣金提取为 USDT，并锁定对应可提现余额。"""
    await unlock_matured_commissions(session)
    if amount_usdt <= ZERO:
        raise ValidationError("提现金额必须大于 0")

    configs = await ensure_referral_configs_seeded(session)
    min_wd = configs[0].min_withdraw_usdt if configs else Decimal("20")
    if amount_usdt < min_wd:
        raise ValidationError(f"最低提现金额为 {min_wd} USDT")

    avail_rows = (
        await session.scalars(
            select(ReferralCommission)
            .where(
                ReferralCommission.beneficiary_user_id == user_id,
                ReferralCommission.status == CommissionStatus.AVAILABLE.value,
            )
            .order_by(ReferralCommission.created_at.asc())
        )
    ).all()
    available_total = sum((r.amount_usdt for r in avail_rows), ZERO)
    if amount_usdt > available_total:
        raise ValidationError(f"可提现佣金余额不足（当前可用 {available_total} USDT）")

    # 按 FIFO 将对应金额标记为已申领，防止重复提现
    remaining = amount_usdt
    for r in avail_rows:
        if remaining <= ZERO:
            break
        if r.amount_usdt <= remaining:
            r.status = CommissionStatus.WITHDRAWN.value
            remaining -= r.amount_usdt
        else:
            # 拆分一条已提现 + 保留余量
            leftover = r.amount_usdt - remaining
            r.amount_usdt = remaining
            r.status = CommissionStatus.WITHDRAWN.value
            split_rem = ReferralCommission(
                tenant_id=r.tenant_id,
                user_id=r.user_id,
                beneficiary_user_id=r.beneficiary_user_id,
                source_user_id=r.source_user_id,
                order_id=r.order_id,
                level=r.level + 100,  # 保证 uq_comm_order_user_lvl 唯一键不冲突
                commission_rate_pct=r.commission_rate_pct,
                amount_usdt=leftover,
                status=CommissionStatus.AVAILABLE.value,
                unlock_at=r.unlock_at,
            )
            session.add(split_rem)
            remaining = ZERO

    wd = CommissionWithdrawal(
        tenant_id=tenant_id,
        user_id=user_id,
        amount_usdt=amount_usdt,
        network=network.upper(),
        wallet_address=wallet_address.strip(),
        status=WithdrawalStatus.PENDING.value,
    )
    session.add(wd)
    await session.flush()
    return wd


async def review_commission_withdrawal(
    session: AsyncSession,
    *,
    withdrawal_id: uuid.UUID,
    reviewer_id: uuid.UUID,
    approved: bool,
    tx_hash: str | None = None,
    reject_reason: str | None = None,
) -> CommissionWithdrawal:
    """管理端审核佣金提现申请（通过则记入链上 tx_hash，拒绝则记入原因）。"""
    wd = await session.scalar(
        select(CommissionWithdrawal).where(CommissionWithdrawal.id == withdrawal_id)
    )
    if wd is None:
        raise NotFoundError("提现申请不存在")
    if wd.status != WithdrawalStatus.PENDING.value:
        raise ValidationError(f"该提现申请当前状态 [{wd.status}] 不可重复审核")

    wd.reviewed_by = reviewer_id
    wd.reviewed_at = utc_now()
    if approved:
        wd.status = WithdrawalStatus.PAID.value if tx_hash else WithdrawalStatus.APPROVED.value
        wd.tx_hash = tx_hash
    else:
        wd.status = WithdrawalStatus.REJECTED.value
        wd.reject_reason = reject_reason or "审核未通过"
    await session.flush()
    return wd
