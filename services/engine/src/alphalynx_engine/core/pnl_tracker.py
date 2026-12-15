"""机器人盈亏统计与订单/成交/定时快照持久化管理器。"""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from alphalynx_shared.db.models import Bot, BotFill, BotOrder, PositionsSnapshot
from alphalynx_shared.enums import OrderSide
from alphalynx_shared.types import HUNDRED, ONE, ZERO, from_utc_ms, utc_now
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_engine.core.events import FillEvent, OrderUpdateEvent
from alphalynx_engine.ssot import normalize_fee_to_usdt


@dataclass(slots=True)
class BotPositionBook:
    """单标的净持仓成本账本（纯 Decimal）。"""

    symbol: str
    signed_qty: Decimal = ZERO
    avg_entry_price: Decimal = ZERO
    mark_price: Decimal = ZERO
    leverage: Decimal = ONE


class BotPnlTracker:
    """维护机器人已实现/未实现盈亏、手续费、资金费、收益率、最大回撤并落库明细。"""

    def __init__(
        self,
        *,
        bot_id: str,
        tenant_id: str,
        user_id: str,
        exchange: str,
        env: str,
        allocated_capital: Decimal,
        exchange_account_id: str | None = None,
    ) -> None:
        self.bot_id = bot_id
        self.tenant_id = tenant_id
        self.user_id = user_id
        self.exchange = exchange
        self.env = env
        self.exchange_account_id = exchange_account_id
        self.allocated_capital = allocated_capital

        self.realized_pnl: Decimal = ZERO
        self.total_fees: Decimal = ZERO
        self.total_funding: Decimal = ZERO
        self.peak_equity: Decimal = allocated_capital
        self.max_drawdown_pct: Decimal = ZERO
        self.positions: dict[str, BotPositionBook] = {}
        self.asset_prices_usdt: dict[str, Decimal] = {}
        self._seen_trade_ids: set[str] = set()
        self._seen_bill_ids: set[str] = set()

    def on_mark_price(self, symbol: str, mark_price: Decimal) -> None:
        pos = self.positions.get(symbol)
        if pos is not None:
            pos.mark_price = mark_price
            self._refresh_drawdown()

    def on_funding_fee(self, funding_fee: Decimal) -> None:
        """累计资金费率支出（正数为支出，负数为收入）。"""
        self.total_funding += funding_fee
        self._refresh_drawdown()

    def apply_ledger_bill(
        self,
        *,
        bill_id: str,
        bill_type: str,
        amount: Decimal,
        currency: str = "USDT",
    ) -> bool:
        """幂等记入交易所真实账单流水（资金费、清算、ADL、交割、返佣）。"""
        if bill_id and bill_id in self._seen_bill_ids:
            return False
        if bill_id:
            self._seen_bill_ids.add(bill_id)
        usdt_amt = normalize_fee_to_usdt(abs(amount), currency, self.asset_prices_usdt)
        signed_usdt = usdt_amt if amount >= ZERO else -usdt_amt
        if bill_type == "funding_fee":
            # 交易所账单中负数为支付资金费（支出），正数为收取资金费（收入）
            self.total_funding -= signed_usdt
        elif bill_type in {"liquidation", "adl", "settlement"}:
            self.realized_pnl += signed_usdt
        elif bill_type == "rebate":
            self.total_fees = max(ZERO, self.total_fees - abs(signed_usdt))
        self._refresh_drawdown()
        return True

    def apply_fill(self, fill: FillEvent) -> Decimal:
        """按交易所逐笔成交回报幂等更新持仓成本、已实现盈亏与折 U 手续费。"""
        if fill.trade_id and fill.trade_id in self._seen_trade_ids:
            return ZERO
        # 若此前同一 order_id 已有交易所同步回包产生的确定性临时占位 ordfill:{order_id}，
        # 当真实 trade_id 到达时跳过重复加仓（仅更新映射关系防止双倍计数）
        provisional_key = f"ordfill:{fill.order_id}"
        if (
            fill.trade_id
            and not fill.trade_id.startswith("ordfill:")
            and provisional_key in self._seen_trade_ids
        ):
            self._seen_trade_ids.add(fill.trade_id)
            return ZERO
        if fill.trade_id:
            self._seen_trade_ids.add(fill.trade_id)

        book = self.positions.setdefault(fill.symbol, BotPositionBook(symbol=fill.symbol))
        effective_amt = fill.amount
        # 现货买入若以基础币扣除手续费（如 OKX/Binance Spot 扣 ETH/SOL），需扣减到账净数量以免平仓余额不足
        if (
            fill.side == OrderSide.BUY
            and fill.fee > ZERO
            and fill.fee_currency
            and ":" not in fill.symbol
        ):
            base_ccy = fill.symbol.split("/", 1)[0].split("-", 1)[0].strip().upper()
            if fill.fee_currency.strip().upper() == base_ccy and effective_amt > abs(fill.fee):
                effective_amt = effective_amt - abs(fill.fee)
        delta = effective_amt if fill.side == OrderSide.BUY else -effective_amt
        prev_qty = book.signed_qty
        realized = fill.realized_pnl

        if (
            prev_qty == ZERO
            or (prev_qty > ZERO and delta > ZERO)
            or (prev_qty < ZERO and delta < ZERO)
        ):
            new_abs = abs(prev_qty) + abs(delta)
            total_cost = (abs(prev_qty) * book.avg_entry_price) + (abs(delta) * fill.price)
            book.signed_qty = prev_qty + delta
            book.avg_entry_price = (total_cost / new_abs) if new_abs > ZERO else ZERO
        else:
            closed_qty = min(abs(prev_qty), abs(delta))
            if realized == ZERO:
                if prev_qty > ZERO:
                    realized = (fill.price - book.avg_entry_price) * closed_qty
                else:
                    realized = (book.avg_entry_price - fill.price) * closed_qty
            new_qty = prev_qty + delta
            book.signed_qty = new_qty
            if new_qty == ZERO:
                book.avg_entry_price = ZERO
            elif (prev_qty > ZERO and new_qty < ZERO) or (prev_qty < ZERO and new_qty > ZERO):
                book.avg_entry_price = fill.price

        book.mark_price = fill.price
        self.realized_pnl += realized
        fee_usdt = normalize_fee_to_usdt(
            fill.fee,
            fill.fee_currency,
            self.asset_prices_usdt,
            fallback_trade_price=fill.price,
            symbol=fill.symbol,
        )
        self.total_fees += fee_usdt
        self._refresh_drawdown()
        return realized

    @property
    def unrealized_pnl(self) -> Decimal:
        total = ZERO
        for pos in self.positions.values():
            if pos.signed_qty == ZERO or pos.mark_price <= ZERO:
                continue
            total += (pos.mark_price - pos.avg_entry_price) * pos.signed_qty
        return total

    @property
    def equity_usdt(self) -> Decimal:
        return (
            self.allocated_capital
            + self.realized_pnl
            + self.unrealized_pnl
            - self.total_fees
            - self.total_funding
        )

    @property
    def return_pct(self) -> Decimal:
        if self.allocated_capital <= ZERO:
            return ZERO
        return ((self.equity_usdt - self.allocated_capital) / self.allocated_capital) * HUNDRED

    def _refresh_drawdown(self) -> None:
        eq = self.equity_usdt
        if eq > self.peak_equity:
            self.peak_equity = eq
        if self.peak_equity > ZERO:
            dd = ((self.peak_equity - eq) / self.peak_equity) * HUNDRED
            if dd > self.max_drawdown_pct:
                self.max_drawdown_pct = dd

    async def persist_order(
        self,
        session: AsyncSession,
        event: OrderUpdateEvent,
        *,
        risk_approved: bool = True,
    ) -> BotOrder:
        """幂等保存或更新订单记录至 orders 表。"""
        cid = event.client_order_id or f"ord-{event.order_id}"
        existing = await session.scalar(select(BotOrder).where(BotOrder.client_order_id == cid))
        if existing is None:
            record = BotOrder(
                tenant_id=uuid.UUID(self.tenant_id),
                user_id=uuid.UUID(self.user_id),
                bot_id=uuid.UUID(self.bot_id),
                exchange_account_id=(
                    uuid.UUID(self.exchange_account_id) if self.exchange_account_id else None
                ),
                client_order_id=cid,
                exchange_order_id=event.order_id,
                exchange=self.exchange,
                env=self.env,
                symbol=event.symbol,
                side=event.side.value,
                order_type=event.order_type,
                status=event.status,
                amount=event.amount,
                filled=event.filled,
                price=event.price,
                avg_price=event.average_price,
                risk_approved=risk_approved,
            )
            session.add(record)
            await session.flush()
            return record

        existing.exchange_order_id = event.order_id
        existing.status = event.status
        existing.filled = event.filled
        existing.avg_price = event.average_price
        await session.flush()
        return existing

    async def persist_fill(
        self,
        session: AsyncSession,
        fill: FillEvent,
        *,
        order_db_id: uuid.UUID | None = None,
    ) -> BotFill:
        """幂等持久化真实成交明细至 fills 表（按 exchange_trade_id 去重）。"""
        if fill.trade_id:
            existing = await session.scalar(
                select(BotFill).where(
                    BotFill.bot_id == uuid.UUID(self.bot_id),
                    BotFill.exchange_trade_id == fill.trade_id,
                )
            )
            if existing is not None:
                return existing
        row = BotFill(
            tenant_id=uuid.UUID(self.tenant_id),
            user_id=uuid.UUID(self.user_id),
            order_id=order_db_id,
            bot_id=uuid.UUID(self.bot_id),
            exchange_trade_id=fill.trade_id,
            exchange=self.exchange,
            symbol=fill.symbol,
            side=fill.side.value,
            price=fill.price,
            amount=fill.amount,
            fee=fill.fee,
            fee_currency=fill.fee_currency,
            realized_pnl=fill.realized_pnl,
            funding_fee=ZERO,
            executed_at=from_utc_ms(fill.ts_ms) if fill.ts_ms > 0 else utc_now(),
        )
        session.add(row)
        await session.flush()
        return row

    async def persist_snapshot_and_bot_stats(
        self, session: AsyncSession
    ) -> list[PositionsSnapshot]:
        """落库 positions_snapshots 收益曲线快照，并同步更新 bots 表统计字段。"""
        self._refresh_drawdown()
        bot_uuid = uuid.UUID(self.bot_id)
        bot = await session.scalar(select(Bot).where(Bot.id == bot_uuid))
        if bot is not None:
            bot.current_equity_usdt = self.equity_usdt
            bot.peak_equity_usdt = self.peak_equity
            bot.realized_pnl_usdt = self.realized_pnl
            bot.unrealized_pnl_usdt = self.unrealized_pnl
            bot.total_fees_usdt = self.total_fees
            bot.total_funding_usdt = self.total_funding
            bot.total_return_pct = self.return_pct
            bot.max_drawdown_pct = self.max_drawdown_pct

        now = utc_now()
        snaps: list[PositionsSnapshot] = []
        active_positions = [p for p in self.positions.values() if p.signed_qty != ZERO]
        if not active_positions:
            snaps.append(
                PositionsSnapshot(
                    tenant_id=uuid.UUID(self.tenant_id),
                    user_id=uuid.UUID(self.user_id),
                    bot_id=bot_uuid,
                    exchange_account_id=(
                        uuid.UUID(self.exchange_account_id) if self.exchange_account_id else None
                    ),
                    exchange=self.exchange,
                    symbol="",
                    side="flat",
                    contracts=ZERO,
                    entry_price=ZERO,
                    mark_price=ZERO,
                    leverage=ONE,
                    unrealized_pnl=ZERO,
                    realized_pnl=self.realized_pnl,
                    total_fees=self.total_fees,
                    total_funding=self.total_funding,
                    equity_usdt=self.equity_usdt,
                    return_pct=self.return_pct,
                    max_drawdown_pct=self.max_drawdown_pct,
                    snapshot_at=now,
                )
            )
        else:
            for pos in active_positions:
                upnl = (
                    (pos.mark_price - pos.avg_entry_price) * pos.signed_qty
                    if pos.mark_price > ZERO
                    else ZERO
                )
                snaps.append(
                    PositionsSnapshot(
                        tenant_id=uuid.UUID(self.tenant_id),
                        user_id=uuid.UUID(self.user_id),
                        bot_id=bot_uuid,
                        exchange_account_id=(
                            uuid.UUID(self.exchange_account_id)
                            if self.exchange_account_id
                            else None
                        ),
                        exchange=self.exchange,
                        symbol=pos.symbol,
                        side="long" if pos.signed_qty > ZERO else "short",
                        contracts=abs(pos.signed_qty),
                        entry_price=pos.avg_entry_price,
                        mark_price=pos.mark_price,
                        leverage=pos.leverage,
                        unrealized_pnl=upnl,
                        realized_pnl=self.realized_pnl,
                        total_fees=self.total_fees,
                        total_funding=self.total_funding,
                        equity_usdt=self.equity_usdt,
                        return_pct=self.return_pct,
                        max_drawdown_pct=self.max_drawdown_pct,
                        snapshot_at=now,
                    )
                )

        session.add_all(snaps)
        await session.flush()
        return snaps
