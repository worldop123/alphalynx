"""经纪商返佣记账与平台对账服务（记录 OKX broker tag / Binance broker id 下单流水）。"""

import uuid
from decimal import Decimal

from alphalynx_shared.db.models import BrokerRebateRecord
from alphalynx_shared.types import ZERO, quantize_decimal
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def record_broker_rebate_fill(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    exchange: str,
    broker_tag: str,
    bot_id: uuid.UUID | None,
    order_id: str,
    client_order_id: str | None,
    symbol: str,
    notional_usdt: Decimal,
    fee_usdt: Decimal,
    rebate_share_rate: Decimal = Decimal("0.20"),
) -> BrokerRebateRecord:
    """记录每笔附带平台经纪商标识成交的手续费与预估返佣，供财务对账。"""
    est_rebate = quantize_decimal(abs(fee_usdt) * rebate_share_rate, Decimal("0.000001"))
    rec = BrokerRebateRecord(
        tenant_id=tenant_id,
        user_id=user_id,
        exchange=exchange.lower(),
        broker_tag=broker_tag,
        bot_id=bot_id,
        order_id=order_id,
        client_order_id=client_order_id,
        symbol=symbol,
        notional_usdt=notional_usdt,
        fee_usdt=fee_usdt,
        estimated_rebate_usdt=est_rebate,
    )
    session.add(rec)
    await session.flush()
    return rec


async def summarize_broker_rebates(session: AsyncSession) -> list[dict[str, str | int]]:
    """按交易所与 broker_tag 汇总成交名义价值、手续费与预估经纪商返佣。"""
    rows = (await session.scalars(select(BrokerRebateRecord))).all()
    grouped: dict[tuple[str, str], dict[str, Decimal | int]] = {}
    for r in rows:
        key = (r.exchange, r.broker_tag)
        bucket = grouped.setdefault(
            key,
            {
                "trades_count": 0,
                "notional_usdt": ZERO,
                "fee_usdt": ZERO,
                "estimated_rebate_usdt": ZERO,
            },
        )
        bucket["trades_count"] = int(bucket["trades_count"]) + 1
        bucket["notional_usdt"] = Decimal(bucket["notional_usdt"]) + r.notional_usdt
        bucket["fee_usdt"] = Decimal(bucket["fee_usdt"]) + r.fee_usdt
        bucket["estimated_rebate_usdt"] = (
            Decimal(bucket["estimated_rebate_usdt"]) + r.estimated_rebate_usdt
        )
    return [
        {
            "exchange": ex,
            "broker_tag": tag,
            "trades_count": int(vals["trades_count"]),
            "notional_usdt": format(Decimal(vals["notional_usdt"]), "f"),
            "fee_usdt": format(Decimal(vals["fee_usdt"]), "f"),
            "estimated_rebate_usdt": format(Decimal(vals["estimated_rebate_usdt"]), "f"),
        }
        for (ex, tag), vals in sorted(grouped.items())
    ]
