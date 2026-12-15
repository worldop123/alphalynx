"""实时盈亏计算服务 (services/engine/pnl)：250ms 节流推送 + 每分钟落库权益快照。"""

import asyncio
import contextlib
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import EquitySnapshot
from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.types import HUNDRED, ONE, ZERO, to_utc_ms, utc_now
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alphalynx_engine.realtime.events import channel_for_bot, channel_for_user
from alphalynx_engine.realtime.normalizer import EventNormalizer, StandardRealtimeEvent


def _d(val: Any, default: Decimal = ZERO) -> Decimal:
    if val is None or val == "":
        return default
    if isinstance(val, Decimal):
        return val
    return Decimal(str(val))


def _d_opt(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    if isinstance(val, Decimal):
        return val
    return Decimal(str(val))


@dataclass(slots=True)
class TrackedPosition:
    """引擎内存中维护的单持仓实时计算状态（全 Decimal）。"""

    account_id: str
    user_id: str
    tenant_id: str
    exchange: str
    env: AccountEnvironment
    symbol: str
    side: str  # long | short | buy | sell | net
    contracts: Decimal
    entry_price: Decimal
    mark_price: Decimal
    liquidation_price: Decimal | None
    leverage: Decimal = ONE
    margin: Decimal = ZERO
    bot_id: str | None = None
    contract_size: Decimal = ONE


@dataclass(frozen=True, slots=True)
class PositionPnlView:
    """单持仓实时盈亏与风险计算结果。"""

    symbol: str
    side: str
    contracts: Decimal
    entry_price: Decimal
    mark_price: Decimal
    unrealized_pnl_usdt: Decimal
    margin_used_usdt: Decimal
    roe_pct: Decimal
    liquidation_distance_pct: Decimal | None


@dataclass(frozen=True, slots=True)
class AggregatedPnlSummary:
    """按仓位/机器人/账户/用户聚合的实时权益与盈亏快照。"""

    scope: str  # account | bot | user
    scope_id: str
    user_id: str
    tenant_id: str
    account_id: str | None
    bot_id: str | None
    exchange: str
    env: AccountEnvironment
    wallet_balance_usdt: Decimal
    unrealized_pnl_usdt: Decimal
    equity_usdt: Decimal
    daily_pnl_usdt: Decimal
    margin_ratio_pct: Decimal
    min_liq_distance_pct: Decimal | None
    positions: tuple[PositionPnlView, ...] = ()
    computed_at_ms: int = 0


@dataclass(slots=True)
class _AccountState:
    account_id: str
    tenant_id: str
    user_id: str
    exchange: str
    env: AccountEnvironment
    wallet_balance_usdt: Decimal = ZERO
    daily_start_equity_usdt: Decimal | None = None
    day_key_utc: str = ""
    realized_pnl_today_usdt: Decimal = ZERO
    total_fees_today_usdt: Decimal = ZERO
    total_funding_today_usdt: Decimal = ZERO
    last_sync_at_ms: int = 0
    data_source: str = "exchange"
    positions: dict[str, TrackedPosition] = field(default_factory=dict)
    seen_trade_ids: set[str] = field(default_factory=set)
    seen_bill_ids: set[str] = field(default_factory=set)


class RealtimePnlService:
    """实时订阅标记价格与持仓变动，250ms 节流推送 PnL 并每分钟落库权益快照。"""

    def __init__(
        self,
        *,
        normalizer: EventNormalizer,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        throttle_ms: int = 250,
        snapshot_interval_seconds: float = 60.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._normalizer = normalizer
        self._session_factory = session_factory
        self._throttle_seconds = max(0.05, throttle_ms / 1000.0)
        self._snapshot_interval = snapshot_interval_seconds
        self._clock = clock or time.monotonic

        self._accounts: dict[str, _AccountState] = {}
        self._mark_prices: dict[tuple[str, str], Decimal] = {}
        self._dirty_accounts: set[str] = set()
        self._last_flush_at: dict[str, float] = {}
        self._last_db_persist_at: float = 0.0

    def register_account_balance(
        self,
        *,
        account_id: str,
        tenant_id: str,
        user_id: str,
        exchange: str,
        env: AccountEnvironment | str,
        wallet_balance_usdt: Decimal,
        now: datetime | None = None,
    ) -> None:
        """更新账户钱包余额与当日零点基准权益。"""
        norm_env = (
            env if isinstance(env, AccountEnvironment) else AccountEnvironment(env.strip().lower())
        )
        utc_dt = (now or utc_now()).astimezone(UTC)
        day_str = utc_dt.strftime("%Y-%m-%d")

        state = self._accounts.get(account_id)
        if state is None:
            state = _AccountState(
                account_id=account_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange=exchange.strip().lower(),
                env=norm_env,
                wallet_balance_usdt=wallet_balance_usdt,
                daily_start_equity_usdt=wallet_balance_usdt,
                day_key_utc=day_str,
            )
            self._accounts[account_id] = state
        else:
            state.wallet_balance_usdt = wallet_balance_usdt
            if state.day_key_utc != day_str or state.daily_start_equity_usdt is None:
                state.day_key_utc = day_str
                state.daily_start_equity_usdt = wallet_balance_usdt

        self._dirty_accounts.add(account_id)

    def update_positions(
        self,
        *,
        account_id: str,
        tenant_id: str,
        user_id: str,
        exchange: str,
        env: AccountEnvironment | str,
        positions: list[dict[str, Any]],
    ) -> None:
        """根据账户私有持仓推送刷新内存持仓账本。"""
        norm_env = (
            env if isinstance(env, AccountEnvironment) else AccountEnvironment(env.strip().lower())
        )
        state = self._accounts.get(account_id)
        if state is None:
            state = _AccountState(
                account_id=account_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange=exchange.strip().lower(),
                env=norm_env,
                day_key_utc=utc_now().strftime("%Y-%m-%d"),
            )
            self._accounts[account_id] = state

        next_positions: dict[str, TrackedPosition] = {}
        for p in positions:
            contracts = abs(_d(p.get("contracts")))
            if contracts <= ZERO:
                continue
            sym = str(p.get("symbol") or "")
            cached_mark = self._mark_prices.get((exchange.lower(), sym))
            raw_mark = _d(p.get("mark_price"))
            mark = cached_mark if cached_mark is not None else raw_mark
            if mark <= ZERO:
                mark = _d(p.get("entry_price"))
            side = str(p.get("side") or "long").lower()
            pos_key = f"{sym}:{side}"
            next_positions[pos_key] = TrackedPosition(
                account_id=account_id,
                user_id=user_id,
                tenant_id=tenant_id,
                exchange=exchange.lower(),
                env=norm_env,
                symbol=sym,
                side=side,
                contracts=contracts,
                entry_price=_d(p.get("entry_price")),
                mark_price=mark,
                liquidation_price=_d_opt(p.get("liquidation_price")),
                leverage=max(ONE, _d(p.get("leverage"), ONE)),
                margin=_d(p.get("margin")),
                bot_id=str(p["bot_id"]) if p.get("bot_id") else None,
                contract_size=(lambda ct: ct if ct > ZERO else ONE)(_d(p.get("contract_size"), ONE)),
            )
        state.positions = next_positions
        self._dirty_accounts.add(account_id)

    def update_mark_price(self, exchange: str, symbol: str, mark_price: Decimal) -> list[str]:
        """收到新标记价格时重算关联账户持仓未实现盈亏并标记 dirty。"""
        norm_ex = exchange.strip().lower()
        self._mark_prices[(norm_ex, symbol)] = mark_price
        affected: list[str] = []
        for acc_id, state in self._accounts.items():
            if state.exchange != norm_ex:
                continue
            touched = False
            for pos in state.positions.values():
                if pos.symbol == symbol:
                    pos.mark_price = mark_price
                    touched = True
            if touched:
                self._dirty_accounts.add(acc_id)
                affected.append(acc_id)
        return affected

    async def handle_event(self, event: StandardRealtimeEvent, *, tenant_id: str = "") -> None:
        """统一消费标准化事件（mark_price / ticker / position_* / balance_*）。"""
        if event.type in {"mark_price", "ticker"}:
            sym = event.symbol or str(event.payload.get("symbol") or "")
            px = _d(event.payload.get("mark_price") or event.payload.get("last"))
            if sym and px > ZERO:
                self.update_mark_price(event.exchange, sym, px)
            return

        if not event.account_id or not event.user_id:
            return
        if event.type in {
            "balance_snapshot",
            "balance_update",
            "balance_reconciled",
            "wallet_transfer_detected",
        }:
            bals = event.payload.get("balances")
            usdt_total = ZERO
            if isinstance(bals, dict):
                for stable_k in ("USDT", "USDC", "USD", "FDUSD"):
                    entry = bals.get(stable_k)
                    if isinstance(entry, dict):
                        usdt_total += _d(entry.get("total"))
            elif isinstance(bals, list):
                for item in bals:
                    if str(item.get("currency") or "").upper() in {"USDT", "USDC", "USD", "FDUSD"}:
                        usdt_total += _d(item.get("total"))
            self.register_account_balance(
                account_id=event.account_id,
                tenant_id=tenant_id or event.user_id,
                user_id=event.user_id,
                exchange=event.exchange,
                env=event.env,
                wallet_balance_usdt=usdt_total,
            )
            st = self._accounts.get(event.account_id)
            if st is not None:
                st.last_sync_at_ms = event.recv_ts
                st.data_source = str(event.payload.get("data_source") or f"{event.exchange}_{event.env}")
        elif event.type in {"position_snapshot", "position_update", "position_reconciled"}:
            pos_rows = event.payload.get("positions") or []
            if isinstance(pos_rows, list):
                self.update_positions(
                    account_id=event.account_id,
                    tenant_id=tenant_id or event.user_id,
                    user_id=event.user_id,
                    exchange=event.exchange,
                    env=event.env,
                    positions=pos_rows,
                )
                st = self._accounts.get(event.account_id)
                if st is not None:
                    st.last_sync_at_ms = event.recv_ts
                    st.data_source = str(
                        event.payload.get("data_source") or f"{event.exchange}_{event.env}"
                    )
        elif event.type == "trade_fill":
            st = self._accounts.get(event.account_id)
            if st is not None:
                tid = str(event.payload.get("trade_id") or "")
                if not tid or tid not in st.seen_trade_ids:
                    if tid:
                        st.seen_trade_ids.add(tid)
                    st.realized_pnl_today_usdt += _d(event.payload.get("realized_pnl"))
                    st.total_fees_today_usdt += abs(_d(event.payload.get("fee")))
                    st.last_sync_at_ms = event.recv_ts
                    self._dirty_accounts.add(event.account_id)
        elif event.type == "account_bills_synced":
            st = self._accounts.get(event.account_id)
            if st is not None:
                for bill in event.payload.get("bills") or []:
                    if not isinstance(bill, dict):
                        continue
                    bid = str(bill.get("bill_id") or "")
                    if bid and bid in st.seen_bill_ids:
                        continue
                    if bid:
                        st.seen_bill_ids.add(bid)
                    btype = str(bill.get("bill_type") or "")
                    amt = _d(bill.get("amount"))
                    if btype == "funding_fee":
                        st.total_funding_today_usdt -= amt
                    elif btype in {"liquidation", "adl", "settlement", "realized_pnl"}:
                        st.realized_pnl_today_usdt += amt
                st.last_sync_at_ms = event.recv_ts
                self._dirty_accounts.add(event.account_id)

    @staticmethod
    def evaluate_position(pos: TrackedPosition) -> PositionPnlView:
        """纯 Decimal 计算单持仓未实现盈亏、占用保证金、ROE 与强平距离百分比。"""
        is_long = pos.side in {"long", "buy"}
        price_diff = (
            (pos.mark_price - pos.entry_price) if is_long else (pos.entry_price - pos.mark_price)
        )
        upnl = price_diff * pos.contracts * pos.contract_size

        margin = pos.margin
        if margin <= ZERO and pos.entry_price > ZERO and pos.leverage > ZERO:
            margin = (pos.entry_price * pos.contracts * pos.contract_size) / pos.leverage

        roe = (upnl / margin) * HUNDRED if margin > ZERO else ZERO
        liq_dist: Decimal | None = None
        if (
            pos.liquidation_price is not None
            and pos.liquidation_price > ZERO
            and pos.mark_price > ZERO
        ):
            liq_dist = (abs(pos.mark_price - pos.liquidation_price) / pos.mark_price) * HUNDRED

        return PositionPnlView(
            symbol=pos.symbol,
            side=pos.side,
            contracts=pos.contracts,
            entry_price=pos.entry_price,
            mark_price=pos.mark_price,
            unrealized_pnl_usdt=upnl,
            margin_used_usdt=margin,
            roe_pct=roe,
            liquidation_distance_pct=liq_dist,
        )

    def compute_account_summary(self, account_id: str) -> AggregatedPnlSummary | None:
        """计算单个账户实时权益、保证金率、今日盈亏与强平距离。"""
        state = self._accounts.get(account_id)
        if state is None:
            return None
        views = [self.evaluate_position(p) for p in state.positions.values()]
        total_upnl = sum((v.unrealized_pnl_usdt for v in views), ZERO)
        total_margin = sum((v.margin_used_usdt for v in views), ZERO)
        equity = state.wallet_balance_usdt + total_upnl
        baseline = (
            state.daily_start_equity_usdt
            if state.daily_start_equity_usdt is not None
            else state.wallet_balance_usdt
        )
        daily_pnl = equity - baseline
        margin_ratio = (total_margin / equity) * HUNDRED if equity > ZERO else ZERO
        liq_dists = [
            v.liquidation_distance_pct for v in views if v.liquidation_distance_pct is not None
        ]
        min_liq = min(liq_dists) if liq_dists else None

        return AggregatedPnlSummary(
            scope="account",
            scope_id=account_id,
            user_id=state.user_id,
            tenant_id=state.tenant_id,
            account_id=account_id,
            bot_id=None,
            exchange=state.exchange,
            env=state.env,
            wallet_balance_usdt=state.wallet_balance_usdt,
            unrealized_pnl_usdt=total_upnl,
            equity_usdt=equity,
            daily_pnl_usdt=daily_pnl,
            margin_ratio_pct=margin_ratio,
            min_liq_distance_pct=min_liq,
            positions=tuple(views),
            computed_at_ms=to_utc_ms(utc_now()),
        )

    def compute_bot_summaries(self, account_id: str) -> list[AggregatedPnlSummary]:
        """按机器人聚合账户下属持仓实时盈亏。"""
        state = self._accounts.get(account_id)
        if state is None:
            return []
        by_bot: dict[str, list[TrackedPosition]] = {}
        for pos in state.positions.values():
            if pos.bot_id:
                by_bot.setdefault(pos.bot_id, []).append(pos)

        now_ms = to_utc_ms(utc_now())
        summaries: list[AggregatedPnlSummary] = []
        for bot_id, pos_list in by_bot.items():
            views = [self.evaluate_position(p) for p in pos_list]
            upnl = sum((v.unrealized_pnl_usdt for v in views), ZERO)
            margin = sum((v.margin_used_usdt for v in views), ZERO)
            liq_dists = [
                v.liquidation_distance_pct for v in views if v.liquidation_distance_pct is not None
            ]
            summaries.append(
                AggregatedPnlSummary(
                    scope="bot",
                    scope_id=bot_id,
                    user_id=state.user_id,
                    tenant_id=state.tenant_id,
                    account_id=account_id,
                    bot_id=bot_id,
                    exchange=state.exchange,
                    env=state.env,
                    wallet_balance_usdt=state.wallet_balance_usdt,
                    unrealized_pnl_usdt=upnl,
                    equity_usdt=state.wallet_balance_usdt + upnl,
                    daily_pnl_usdt=upnl,
                    margin_ratio_pct=(margin / (state.wallet_balance_usdt + upnl)) * HUNDRED
                    if (state.wallet_balance_usdt + upnl) > ZERO
                    else ZERO,
                    min_liq_distance_pct=min(liq_dists) if liq_dists else None,
                    positions=tuple(views),
                    computed_at_ms=now_ms,
                )
            )
        return summaries

    def compute_user_summary(self, user_id: str) -> AggregatedPnlSummary | None:
        """跨全部交易所账户汇总单个用户的总权益与今日盈亏。"""
        acc_summaries = [
            s
            for acc_id, st in self._accounts.items()
            if st.user_id == user_id
            for s in [self.compute_account_summary(acc_id)]
            if s is not None
        ]
        if not acc_summaries:
            return None
        total_wallet = sum((s.wallet_balance_usdt for s in acc_summaries), ZERO)
        total_upnl = sum((s.unrealized_pnl_usdt for s in acc_summaries), ZERO)
        total_equity = sum((s.equity_usdt for s in acc_summaries), ZERO)
        total_daily = sum((s.daily_pnl_usdt for s in acc_summaries), ZERO)
        liq_dists = [
            s.min_liq_distance_pct for s in acc_summaries if s.min_liq_distance_pct is not None
        ]
        first = acc_summaries[0]
        return AggregatedPnlSummary(
            scope="user",
            scope_id=user_id,
            user_id=user_id,
            tenant_id=first.tenant_id,
            account_id=None,
            bot_id=None,
            exchange="aggregated",
            env=first.env,
            wallet_balance_usdt=total_wallet,
            unrealized_pnl_usdt=total_upnl,
            equity_usdt=total_equity,
            daily_pnl_usdt=total_daily,
            margin_ratio_pct=(
                sum((s.margin_ratio_pct for s in acc_summaries), ZERO) / Decimal(len(acc_summaries))
            ),
            min_liq_distance_pct=min(liq_dists) if liq_dists else None,
            positions=tuple(v for s in acc_summaries for v in s.positions),
            computed_at_ms=to_utc_ms(utc_now()),
        )

    async def flush_throttled(self, *, force: bool = False) -> int:
        """按 250ms 节流窗口发布脏账户、机器人及用户级实时盈亏事件。"""
        now_mono = self._clock()
        published_count = 0
        flushed_users: set[str] = set()

        for acc_id in list(self._dirty_accounts):
            last_at = self._last_flush_at.get(acc_id, -999.0)
            if not force and (now_mono - last_at) < self._throttle_seconds:
                continue

            summary = self.compute_account_summary(acc_id)
            if summary is None:
                self._dirty_accounts.discard(acc_id)
                continue

            await self._normalizer.emit(
                event_type="pnl_update",
                exchange=summary.exchange,
                env=summary.env,
                channel=channel_for_user(summary.user_id),
                payload=summary,
                exchange_ts=summary.computed_at_ms,
                account_id=acc_id,
                user_id=summary.user_id,
                snapshot_section="pnl",
                snapshot_data=summary,
            )
            published_count += 1
            flushed_users.add(summary.user_id)

            for bot_sum in self.compute_bot_summaries(acc_id):
                assert bot_sum.bot_id is not None
                await self._normalizer.emit(
                    event_type="bot_pnl_update",
                    exchange=bot_sum.exchange,
                    env=bot_sum.env,
                    channel=channel_for_bot(bot_sum.bot_id),
                    payload=bot_sum,
                    exchange_ts=bot_sum.computed_at_ms,
                    account_id=acc_id,
                    user_id=bot_sum.user_id,
                    bot_id=bot_sum.bot_id,
                )
                published_count += 1

            self._last_flush_at[acc_id] = now_mono
            self._dirty_accounts.discard(acc_id)

        for uid in flushed_users:
            user_sum = self.compute_user_summary(uid)
            if user_sum is not None:
                await self._normalizer.emit(
                    event_type="user_equity_update",
                    exchange=user_sum.exchange,
                    env=user_sum.env,
                    channel=channel_for_user(uid),
                    payload=user_sum,
                    exchange_ts=user_sum.computed_at_ms,
                    user_id=uid,
                )
                published_count += 1

        return published_count

    async def persist_minute_snapshots(self, *, force: bool = False) -> int:
        """每分钟将账户/机器人/用户实时权益快照持久化至 equity_snapshots 表。"""
        if self._session_factory is None:
            return 0
        now_mono = self._clock()
        if not force and (now_mono - self._last_db_persist_at) < self._snapshot_interval:
            return 0

        self._last_db_persist_at = now_mono
        now_dt = utc_now()
        rows: list[EquitySnapshot] = []
        seen_users: set[str] = set()

        for acc_id, st in self._accounts.items():
            summary = self.compute_account_summary(acc_id)
            if summary is None:
                continue
            rows.append(
                EquitySnapshot(
                    tenant_id=uuid.UUID(st.tenant_id),
                    user_id=uuid.UUID(st.user_id),
                    scope="account",
                    account_id=uuid.UUID(acc_id),
                    bot_id=None,
                    equity_usdt=summary.equity_usdt,
                    unrealized_pnl_usdt=summary.unrealized_pnl_usdt,
                    daily_pnl_usdt=summary.daily_pnl_usdt,
                    margin_ratio_pct=summary.margin_ratio_pct,
                    min_liq_distance_pct=summary.min_liq_distance_pct,
                    snapshot_at=now_dt,
                )
            )
            for bot_sum in self.compute_bot_summaries(acc_id):
                if bot_sum.bot_id:
                    rows.append(
                        EquitySnapshot(
                            tenant_id=uuid.UUID(st.tenant_id),
                            user_id=uuid.UUID(st.user_id),
                            scope="bot",
                            account_id=uuid.UUID(acc_id),
                            bot_id=uuid.UUID(bot_sum.bot_id),
                            equity_usdt=bot_sum.equity_usdt,
                            unrealized_pnl_usdt=bot_sum.unrealized_pnl_usdt,
                            daily_pnl_usdt=bot_sum.daily_pnl_usdt,
                            margin_ratio_pct=bot_sum.margin_ratio_pct,
                            min_liq_distance_pct=bot_sum.min_liq_distance_pct,
                            snapshot_at=now_dt,
                        )
                    )
            if st.user_id not in seen_users:
                seen_users.add(st.user_id)
                user_sum = self.compute_user_summary(st.user_id)
                if user_sum is not None:
                    rows.append(
                        EquitySnapshot(
                            tenant_id=uuid.UUID(st.tenant_id),
                            user_id=uuid.UUID(st.user_id),
                            scope="user",
                            account_id=None,
                            bot_id=None,
                            equity_usdt=user_sum.equity_usdt,
                            unrealized_pnl_usdt=user_sum.unrealized_pnl_usdt,
                            daily_pnl_usdt=user_sum.daily_pnl_usdt,
                            margin_ratio_pct=user_sum.margin_ratio_pct,
                            min_liq_distance_pct=user_sum.min_liq_distance_pct,
                            snapshot_at=now_dt,
                        )
                    )

        if not rows:
            return 0
        async with self._session_factory() as session, session.begin():
            session.add_all(rows)
        return len(rows)

    async def run(self, stop_event: asyncio.Event) -> None:
        """持续运行 250ms 节流推送与 60s 权益曲线落库循环。"""
        while not stop_event.is_set():
            await self.flush_throttled(force=False)
            await self.persist_minute_snapshots(force=False)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=0.05)
