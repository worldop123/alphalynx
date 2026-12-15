"""订单管理系统 (OMS)：本地状态机、client_order_id 幂等防重、WS 同步+REST 兜底与执行质量统计。"""

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any

from alphalynx_shared.db.models import BotFill, BotOrder
from alphalynx_shared.enums import AccountEnvironment, OrderSide, OrderType
from alphalynx_shared.logging import bind_log_context, get_logger
from alphalynx_shared.types import HUNDRED, ZERO, to_utc_ms, utc_now
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alphalynx_engine.core.events import FillEvent, OrderUpdateEvent
from alphalynx_engine.exchange_adapters.models import NormalizedOrder, NormalizedPosition
from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.exceptions import (
    InvalidPrecisionError,
    MinNotionalError,
    OrderNotFoundError,
)
from alphalynx_engine.exchanges.precision import validate_and_format_order
from alphalynx_engine.exchanges.types import (
    OrderInfo,
    OrderRequest,
    OrderTriggerType,
    PositionItem,
    TimeInForce,
    TradeFill,
)
from alphalynx_engine.execution.failure_handler import (
    ExecutionFailureClassifier,
    FailureAction,
)
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker, channel_for_user
from alphalynx_engine.risk.models import OrderIntent, RiskApprovalToken
from alphalynx_engine.risk.shield import LynxShield

logger = get_logger(__name__)

AlertCallback = Callable[[str, str, dict[str, Any]], Awaitable[None]]


class OmsOrderStatus(StrEnum):
    """OMS 本地标准化订单生命周期 7 态状态机。"""

    PENDING = "pending"
    NEW = "new"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"


TERMINAL_OMS_STATUSES: frozenset[OmsOrderStatus] = frozenset(
    {
        OmsOrderStatus.FILLED,
        OmsOrderStatus.CANCELED,
        OmsOrderStatus.REJECTED,
        OmsOrderStatus.EXPIRED,
    }
)

VALID_OMS_TRANSITIONS: dict[OmsOrderStatus, frozenset[OmsOrderStatus]] = {
    OmsOrderStatus.PENDING: frozenset(
        {
            OmsOrderStatus.NEW,
            OmsOrderStatus.PARTIALLY_FILLED,
            OmsOrderStatus.FILLED,
            OmsOrderStatus.CANCELED,
            OmsOrderStatus.REJECTED,
            OmsOrderStatus.EXPIRED,
        }
    ),
    OmsOrderStatus.NEW: frozenset(
        {
            OmsOrderStatus.PARTIALLY_FILLED,
            OmsOrderStatus.FILLED,
            OmsOrderStatus.CANCELED,
            OmsOrderStatus.REJECTED,
            OmsOrderStatus.EXPIRED,
        }
    ),
    OmsOrderStatus.PARTIALLY_FILLED: frozenset(
        {
            OmsOrderStatus.PARTIALLY_FILLED,
            OmsOrderStatus.FILLED,
            OmsOrderStatus.CANCELED,
            OmsOrderStatus.EXPIRED,
        }
    ),
    OmsOrderStatus.FILLED: frozenset({OmsOrderStatus.FILLED}),
    OmsOrderStatus.CANCELED: frozenset({OmsOrderStatus.CANCELED}),
    OmsOrderStatus.REJECTED: frozenset({OmsOrderStatus.REJECTED}),
    OmsOrderStatus.EXPIRED: frozenset({OmsOrderStatus.EXPIRED}),
}


class InvalidOmsTransitionError(ValueError):
    """非法 OMS 订单状态跃迁异常（如终态逆转为活跃态）。"""


def normalize_exchange_order_status(raw_status: str) -> OmsOrderStatus:
    """将各交易所及 CCXT 的订单状态字符串归一映射为 OMS 7 态状态。"""
    s = raw_status.strip().lower()
    mapping = {
        "pending": OmsOrderStatus.PENDING,
        "pending_risk": OmsOrderStatus.PENDING,
        "submitting": OmsOrderStatus.PENDING,
        "new": OmsOrderStatus.NEW,
        "open": OmsOrderStatus.NEW,
        "live": OmsOrderStatus.NEW,
        "submitted": OmsOrderStatus.NEW,
        "partially_filled": OmsOrderStatus.PARTIALLY_FILLED,
        "partial": OmsOrderStatus.PARTIALLY_FILLED,
        "filled": OmsOrderStatus.FILLED,
        "closed": OmsOrderStatus.FILLED,
        "canceled": OmsOrderStatus.CANCELED,
        "cancelled": OmsOrderStatus.CANCELED,
        "rejected": OmsOrderStatus.REJECTED,
        "rejected_by_risk": OmsOrderStatus.REJECTED,
        "rejected_by_exchange": OmsOrderStatus.REJECTED,
        "expired": OmsOrderStatus.EXPIRED,
    }
    return mapping.get(s, OmsOrderStatus.NEW)


@dataclass(frozen=True, slots=True)
class ExecutionQualityMetrics:
    """单笔订单执行质量指标（预期价格 vs 实际成交价、滑点与各阶段耗时）。"""

    expected_price: Decimal | None
    actual_avg_price: Decimal | None
    slippage_pct: Decimal | None  # 正值表示不利滑点（买贵/卖便宜），负值表示价格改善
    slippage_bps: Decimal | None
    fill_ratio: Decimal
    submit_to_ack_ms: int | None
    submit_to_first_fill_ms: int | None
    submit_to_complete_ms: int | None


@dataclass(slots=True)
class OmsOrderRecord:
    """OMS 托管的完整订单生命周期档案。"""

    client_order_id: str
    tenant_id: str
    user_id: str
    bot_id: str
    exchange: str
    env: str
    symbol: str
    side: OrderSide
    order_type: str
    amount: Decimal
    expected_price: Decimal | None
    price: Decimal | None = None
    stop_price: Decimal | None = None
    reduce_only: bool = False
    post_only: bool = False
    time_in_force: TimeInForce = TimeInForce.GTC
    exchange_order_id: str | None = None
    status: OmsOrderStatus = OmsOrderStatus.PENDING
    filled: Decimal = ZERO
    remaining: Decimal = ZERO
    avg_price: Decimal | None = None
    fee: Decimal = ZERO
    fee_currency: str | None = None
    created_ts_ms: int = field(default_factory=lambda: to_utc_ms(utc_now()))
    submitted_ts_ms: int | None = None
    first_ack_ts_ms: int | None = None
    first_fill_ts_ms: int | None = None
    terminal_ts_ms: int | None = None
    last_error: str | None = None
    fills: list[FillEvent] = field(default_factory=list)
    seen_trade_ids: set[str] = field(default_factory=set)
    state_history: list[tuple[OmsOrderStatus, str, int]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.remaining == ZERO and self.filled < self.amount:
            self.remaining = max(ZERO, self.amount - self.filled)
        if not self.state_history:
            self.state_history.append((self.status, "created", self.created_ts_ms))

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_OMS_STATUSES

    def transition(self, target: OmsOrderStatus, *, source: str, ts_ms: int | None = None) -> None:
        """执行严格状态机流转并记录里程碑时间戳。"""
        now_ms = ts_ms if ts_ms is not None and ts_ms > 0 else to_utc_ms(utc_now())
        if self.status == target:
            return
        allowed = VALID_OMS_TRANSITIONS[self.status]
        if target not in allowed:
            raise InvalidOmsTransitionError(
                f"非法订单状态转换: {self.status.value} -> {target.value} "
                f"(client_order_id={self.client_order_id})"
            )
        self.status = target
        self.state_history.append((target, source, now_ms))
        if target == OmsOrderStatus.NEW and self.first_ack_ts_ms is None:
            self.first_ack_ts_ms = now_ms
        if (
            target in {OmsOrderStatus.PARTIALLY_FILLED, OmsOrderStatus.FILLED}
            and self.first_fill_ts_ms is None
        ):
            self.first_fill_ts_ms = now_ms
        if target in TERMINAL_OMS_STATUSES and self.terminal_ts_ms is None:
            self.terminal_ts_ms = now_ms

    def compute_execution_quality(self) -> ExecutionQualityMetrics:
        """实时计算预期价 vs 成交均价、滑点(%/bps)及关键阶段毫秒耗时。"""
        exp = self.expected_price
        act = self.avg_price
        slip_pct: Decimal | None = None
        slip_bps: Decimal | None = None
        if exp is not None and exp > ZERO and act is not None and act > ZERO:
            if self.side == OrderSide.BUY:
                slip_pct = ((act - exp) / exp) * HUNDRED
            else:
                slip_pct = ((exp - act) / exp) * HUNDRED
            slip_bps = slip_pct * HUNDRED

        fill_ratio = (self.filled / self.amount) if self.amount > ZERO else ZERO
        base_ts = self.submitted_ts_ms or self.created_ts_ms
        ack_ms = (
            max(0, self.first_ack_ts_ms - base_ts) if self.first_ack_ts_ms is not None else None
        )
        first_fill_ms = (
            max(0, self.first_fill_ts_ms - base_ts) if self.first_fill_ts_ms is not None else None
        )
        complete_ms = (
            max(0, self.terminal_ts_ms - base_ts) if self.terminal_ts_ms is not None else None
        )
        return ExecutionQualityMetrics(
            expected_price=exp,
            actual_avg_price=act,
            slippage_pct=slip_pct,
            slippage_bps=slip_bps,
            fill_ratio=fill_ratio,
            submit_to_ack_ms=ack_ms,
            submit_to_first_fill_ms=first_fill_ms,
            submit_to_complete_ms=complete_ms,
        )


def _to_trigger_type(order_type: OrderType | str) -> OrderTriggerType:
    val = order_type.value if isinstance(order_type, OrderType) else str(order_type).lower()
    mapping = {
        "limit": OrderTriggerType.LIMIT,
        "post_only": OrderTriggerType.LIMIT,
        "market": OrderTriggerType.MARKET,
        "stop_loss": OrderTriggerType.STOP_LOSS,
        "stop_market": OrderTriggerType.STOP_LOSS,
        "take_profit": OrderTriggerType.TAKE_PROFIT,
        "take_profit_market": OrderTriggerType.TAKE_PROFIT,
        "conditional": OrderTriggerType.CONDITIONAL,
    }
    return mapping.get(val, OrderTriggerType.LIMIT)


def _safe_uuid(val: str) -> uuid.UUID:
    try:
        return uuid.UUID(val)
    except ValueError:
        return uuid.uuid5(uuid.NAMESPACE_DNS, val)


def _safe_opt_uuid(val: str | None) -> uuid.UUID | None:
    if not val:
        return None
    try:
        return uuid.UUID(val)
    except ValueError:
        return None


class OrderManager:
    """生产级 OMS：client_order_id 幂等防重、WS/REST 状态融合、失败处置与执行质量记录。"""

    def __init__(
        self,
        *,
        shield: LynxShield,
        failure_classifier: ExecutionFailureClassifier | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        bus: RedisEventBus | None = None,
        seq_tracker: ChannelSequenceTracker | None = None,
        alert_callback: AlertCallback | None = None,
        stale_order_ms: int = 15_000,
    ) -> None:
        self._shield = shield
        self._classifier = failure_classifier or ExecutionFailureClassifier()
        self._session_factory = session_factory
        self._bus = bus
        self._seq_tracker = seq_tracker or ChannelSequenceTracker()
        self._alert_callback = alert_callback
        self._stale_order_ms = stale_order_ms

        self._orders_by_cid: dict[str, OmsOrderRecord] = {}
        self._cid_by_exid: dict[str, str] = {}
        self._inflight_locks: dict[str, asyncio.Lock] = {}
        self._positions_cache: dict[str, Decimal] = {}

    def get_order(self, client_order_id: str) -> OmsOrderRecord | None:
        return self._orders_by_cid.get(client_order_id)

    def get_order_by_exchange_id(self, exchange_order_id: str) -> OmsOrderRecord | None:
        cid = self._cid_by_exid.get(exchange_order_id)
        return self._orders_by_cid.get(cid) if cid else None

    def list_active_orders(self, symbol: str | None = None) -> list[OmsOrderRecord]:
        return [
            o
            for o in self._orders_by_cid.values()
            if not o.is_terminal and (symbol is None or o.symbol == symbol)
        ]

    def list_all_orders(self) -> list[OmsOrderRecord]:
        return list(self._orders_by_cid.values())

    def get_cached_position(self, symbol: str) -> Decimal:
        return self._positions_cache.get(symbol, ZERO)

    def _get_lock(self, client_order_id: str) -> asyncio.Lock:
        return self._inflight_locks.setdefault(client_order_id, asyncio.Lock())

    async def _emit_alert(
        self,
        *,
        severity: str,
        user_id: str,
        environment: AccountEnvironment,
        title: str,
        details: dict[str, Any],
    ) -> None:
        if self._alert_callback is not None:
            await self._alert_callback(severity, title, details)
        if self._bus is not None:
            await self._bus.publish(
                await self._seq_tracker.build_envelope(
                    channel=channel_for_user(user_id),
                    event_type="execution_alert",
                    environment=environment,
                    event_ts_ms=to_utc_ms(utc_now()),
                    payload={"severity": severity, "title": title, **details},
                )
            )

    async def _persist_order_record(self, rec: OmsOrderRecord) -> None:
        if self._session_factory is None:
            return
        quality = rec.compute_execution_quality()
        q_dict = {
            "expected_price": (
                format(quality.expected_price, "f") if quality.expected_price is not None else None
            ),
            "actual_avg_price": (
                format(quality.actual_avg_price, "f")
                if quality.actual_avg_price is not None
                else None
            ),
            "slippage_pct": (
                format(quality.slippage_pct, "f") if quality.slippage_pct is not None else None
            ),
            "slippage_bps": (
                format(quality.slippage_bps, "f") if quality.slippage_bps is not None else None
            ),
            "submit_to_ack_ms": quality.submit_to_ack_ms,
            "submit_to_first_fill_ms": quality.submit_to_first_fill_ms,
            "submit_to_complete_ms": quality.submit_to_complete_ms,
        }
        async with self._session_factory() as session, session.begin():
            existing = await session.scalar(
                select(BotOrder).where(BotOrder.client_order_id == rec.client_order_id)
            )
            if existing is None:
                row = BotOrder(
                    tenant_id=_safe_uuid(rec.tenant_id),
                    user_id=_safe_uuid(rec.user_id),
                    bot_id=_safe_opt_uuid(rec.bot_id),
                    client_order_id=rec.client_order_id,
                    exchange_order_id=rec.exchange_order_id,
                    exchange=rec.exchange,
                    env=rec.env,
                    symbol=rec.symbol,
                    side=rec.side.value,
                    order_type=rec.order_type,
                    status=rec.status.value,
                    amount=rec.amount,
                    filled=rec.filled,
                    price=rec.price,
                    avg_price=rec.avg_price,
                    fee=rec.fee,
                    fee_currency=rec.fee_currency,
                    reduce_only=rec.reduce_only,
                    post_only=rec.post_only,
                    risk_approved=True,
                    raw_json={"execution_quality": q_dict},
                )
                session.add(row)
            else:
                existing.exchange_order_id = rec.exchange_order_id or existing.exchange_order_id
                existing.status = rec.status.value
                existing.filled = rec.filled
                existing.avg_price = rec.avg_price
                existing.fee = rec.fee
                existing.fee_currency = rec.fee_currency
                raw = dict(existing.raw_json or {})
                raw["execution_quality"] = q_dict
                existing.raw_json = raw

    async def _persist_fill(self, rec: OmsOrderRecord, fill: FillEvent) -> None:
        if self._session_factory is None:
            return
        async with self._session_factory() as session, session.begin():
            dup = await session.scalar(
                select(BotFill).where(
                    BotFill.exchange_trade_id == fill.trade_id,
                    BotFill.exchange == rec.exchange,
                )
            )
            if dup is not None:
                return
            row = BotFill(
                tenant_id=_safe_uuid(rec.tenant_id),
                user_id=_safe_uuid(rec.user_id),
                bot_id=_safe_opt_uuid(rec.bot_id),
                exchange_trade_id=fill.trade_id,
                exchange=rec.exchange,
                symbol=rec.symbol,
                side=fill.side.value,
                price=fill.price,
                amount=fill.amount,
                fee=fill.fee,
                fee_currency=fill.fee_currency,
                realized_pnl=fill.realized_pnl,
                funding_fee=ZERO,
                executed_at=utc_now(),
            )
            session.add(row)

    async def _lookup_existing_on_exchange(
        self,
        adapter: ExchangeAdapter,
        *,
        client_order_id: str,
        symbol: str,
        exchange_order_id: str | None = None,
    ) -> OrderInfo | None:
        """重试前通过 client_order_id 反查交易所挂单或订单，防止重复下单。"""
        with contextlib.suppress(OrderNotFoundError, Exception):
            if exchange_order_id:
                return await adapter.fetch_order(
                    exchange_order_id, symbol, client_order_id=client_order_id
                )
        with contextlib.suppress(OrderNotFoundError, Exception):
            return await adapter.fetch_order("", symbol, client_order_id=client_order_id)
        with contextlib.suppress(Exception):
            for o in await adapter.fetch_open_orders(symbol):
                if o.client_order_id == client_order_id:
                    return o
        return None

    async def submit_idempotent(
        self,
        intent: OrderIntent,
        *,
        risk_token: RiskApprovalToken | None,
        adapter: ExchangeAdapter,
        time_in_force: TimeInForce = TimeInForce.GTC,
        expected_price: Decimal | None = None,
        extra_params: dict[str, Any] | None = None,
        allow_post_only_degrade: bool = True,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> OmsOrderRecord:
        """强制验证 LynxShield 令牌后通过 client_order_id 幂等提交订单（带重试/降级/告警）。"""
        self._shield.verify_token(risk_token, intent)
        cid = intent.intent_id
        async with self._get_lock(cid):
            existing = self._orders_by_cid.get(cid)
            if existing is not None:
                if existing.status != OmsOrderStatus.PENDING:
                    return existing
                found = await self._lookup_existing_on_exchange(
                    adapter,
                    client_order_id=cid,
                    symbol=intent.symbol,
                    exchange_order_id=existing.exchange_order_id,
                )
                if found is not None:
                    await self._apply_exchange_order_info(
                        existing, found, source="idempotent_probe"
                    )
                    return existing

            exp_px = (
                expected_price
                if expected_price is not None
                else (intent.price if intent.price is not None else intent.reference_price)
            )
            now_ms = to_utc_ms(utc_now())
            rec = existing or OmsOrderRecord(
                client_order_id=cid,
                tenant_id=intent.tenant_id,
                user_id=intent.user_id,
                bot_id=intent.bot_id,
                exchange=intent.exchange.value,
                env=intent.environment.value,
                symbol=intent.symbol,
                side=intent.side,
                order_type=intent.order_type.value,
                amount=intent.quantity,
                expected_price=exp_px,
                price=intent.price,
                stop_price=intent.stop_loss_price,
                reduce_only=intent.reduce_only,
                post_only=(intent.order_type == OrderType.POST_ONLY),
                time_in_force=time_in_force,
                created_ts_ms=now_ms,
                submitted_ts_ms=now_ms,
            )
            self._orders_by_cid[cid] = rec
            await self._persist_order_record(rec)

            req = OrderRequest(
                symbol=intent.symbol,
                side=intent.side,
                order_type=_to_trigger_type(intent.order_type),
                amount=intent.quantity,
                price=intent.price,
                stop_price=intent.stop_loss_price,
                time_in_force=time_in_force,
                post_only=(intent.order_type == OrderType.POST_ONLY),
                reduce_only=intent.reduce_only,
                client_order_id=cid,
                params=dict(extra_params or {}),
            )

            attempt = 0
            degrade_attempts = 0
            while True:
                if rec.submitted_ts_ms is None:
                    rec.submitted_ts_ms = to_utc_ms(utc_now())
                try:
                    info = await adapter.create_order(req)
                    await self._apply_exchange_order_info(rec, info, source="rest_submit")
                    return rec
                except Exception as exc:  # noqa: BLE001
                    decision = self._classifier.classify(
                        exc,
                        attempt=attempt,
                        allow_post_only_degrade=allow_post_only_degrade,
                    )
                    if decision.action == FailureAction.RETRY:
                        if decision.check_idempotency_before_retry:
                            probed = await self._lookup_existing_on_exchange(
                                adapter, client_order_id=cid, symbol=intent.symbol
                            )
                            if probed is not None:
                                await self._apply_exchange_order_info(
                                    rec, probed, source="retry_idempotent_probe"
                                )
                                return rec
                        if decision.backoff_seconds > 0:
                            await sleep_fn(decision.backoff_seconds)
                        attempt += 1
                        continue

                    if decision.action == FailureAction.DEGRADE:
                        if (
                            isinstance(exc, InvalidPrecisionError)
                            or decision.degrade_strategy == "realign_precision"
                        ) and degrade_attempts < 1:
                            degrade_attempts += 1
                            try:
                                markets = await adapter.load_markets()
                                mkt = markets.get(req.symbol)
                                if mkt is not None:
                                    adj_amt, adj_px, _ = validate_and_format_order(
                                        req, mkt, exchange=adapter.exchange
                                    )
                                    req = OrderRequest(
                                        symbol=req.symbol,
                                        side=req.side,
                                        order_type=req.order_type,
                                        amount=adj_amt,
                                        price=adj_px,
                                        stop_price=req.stop_price,
                                        time_in_force=req.time_in_force,
                                        post_only=req.post_only,
                                        reduce_only=req.reduce_only,
                                        client_order_id=req.client_order_id,
                                        params=req.params,
                                    )
                                    rec.amount = adj_amt
                                    rec.price = adj_px
                                    rec.remaining = max(ZERO, rec.amount - rec.filled)
                                    attempt += 1
                                    continue
                            except (InvalidPrecisionError, MinNotionalError, Exception) as deg_exc:  # noqa: BLE001
                                decision = self._classifier.classify(
                                    deg_exc,
                                    attempt=attempt,
                                    allow_post_only_degrade=False,
                                )
                        if decision.degrade_strategy == "fallback_to_ioc_or_limit":
                            req = OrderRequest(
                                symbol=req.symbol,
                                side=req.side,
                                order_type=OrderTriggerType.LIMIT,
                                amount=req.amount,
                                price=req.price,
                                stop_price=req.stop_price,
                                time_in_force=TimeInForce.IOC,
                                post_only=False,
                                reduce_only=req.reduce_only,
                                client_order_id=req.client_order_id,
                                params=req.params,
                            )
                            rec.post_only = False
                            rec.time_in_force = TimeInForce.IOC
                            allow_post_only_degrade = False
                            attempt += 1
                            continue

                    rec.last_error = decision.reason
                    if not rec.is_terminal:
                        rec.transition(OmsOrderStatus.REJECTED, source="failure_abort")
                    await self._persist_order_record(rec)
                    with bind_log_context(user_id=intent.user_id, bot_id=intent.bot_id):
                        logger.error(
                            "oms_order_aborted",
                            client_order_id=cid,
                            symbol=intent.symbol,
                            error_type=decision.error_type,
                            reason=decision.reason,
                        )
                    await self._emit_alert(
                        severity=decision.alert_severity,
                        user_id=intent.user_id,
                        environment=intent.environment,
                        title="订单执行失败并已中止",
                        details={
                            "client_order_id": cid,
                            "symbol": intent.symbol,
                            "error_type": decision.error_type,
                            "reason": decision.reason,
                        },
                    )
                    return rec

    async def _apply_exchange_order_info(
        self, rec: OmsOrderRecord, info: OrderInfo, *, source: str
    ) -> OmsOrderRecord:
        if info.order_id:
            rec.exchange_order_id = info.order_id
            self._cid_by_exid[info.order_id] = rec.client_order_id

        target = normalize_exchange_order_status(info.status)
        if info.filled > rec.filled:
            rec.filled = min(rec.amount, info.filled)
            rec.remaining = max(ZERO, rec.amount - rec.filled)
            if rec.filled >= rec.amount and rec.amount > ZERO:
                target = OmsOrderStatus.FILLED
            elif rec.filled > ZERO and target in {OmsOrderStatus.PENDING, OmsOrderStatus.NEW}:
                target = OmsOrderStatus.PARTIALLY_FILLED

        if info.average_price is not None and info.average_price > ZERO:
            rec.avg_price = info.average_price
        elif info.price is not None and info.price > ZERO and rec.filled > ZERO:
            rec.avg_price = info.price
        if info.fee > ZERO:
            rec.fee = max(rec.fee, info.fee)
        if info.fee_currency:
            rec.fee_currency = info.fee_currency

        ts_ms = to_utc_ms(info.updated_at)
        if not rec.is_terminal or target == rec.status:
            rec.transition(target, source=source, ts_ms=ts_ms)
        await self._persist_order_record(rec)
        return rec

    def _resolve_record(
        self, *, client_order_id: str | None, exchange_order_id: str | None
    ) -> OmsOrderRecord | None:
        if client_order_id and client_order_id in self._orders_by_cid:
            return self._orders_by_cid[client_order_id]
        if exchange_order_id and exchange_order_id in self._cid_by_exid:
            return self._orders_by_cid.get(self._cid_by_exid[exchange_order_id])
        return None

    async def ingest_ws_order_update(
        self, event: OrderUpdateEvent | NormalizedOrder
    ) -> OmsOrderRecord | None:
        """接收 WebSocket 私有频道订单更新推送并驱动本地状态机推进。"""
        if isinstance(event, NormalizedOrder):
            ex_id = event.exchange_order_id
            cid = event.client_order_id
            raw_status = event.status.value
            filled = event.filled_quantity
            avg_px = event.avg_fill_price
            fee = event.fee_amount
            fee_ccy = event.fee_currency
            ts_ms = event.event_ts_ms
        else:
            ex_id = event.order_id
            cid = event.client_order_id
            raw_status = event.status
            filled = event.filled
            avg_px = event.average_price
            fee = ZERO
            fee_ccy = None
            ts_ms = event.ts_ms

        rec = self._resolve_record(client_order_id=cid, exchange_order_id=ex_id)
        if rec is None:
            return None

        if ex_id:
            rec.exchange_order_id = ex_id
            self._cid_by_exid[ex_id] = rec.client_order_id

        target = normalize_exchange_order_status(raw_status)
        if filled > rec.filled:
            rec.filled = min(rec.amount, filled)
            rec.remaining = max(ZERO, rec.amount - rec.filled)
        if avg_px is not None and avg_px > ZERO:
            rec.avg_price = avg_px
        if fee > ZERO:
            rec.fee = max(rec.fee, fee)
        if fee_ccy:
            rec.fee_currency = fee_ccy

        if rec.filled >= rec.amount and rec.amount > ZERO:
            target = OmsOrderStatus.FILLED
        elif rec.filled > ZERO and target in {OmsOrderStatus.PENDING, OmsOrderStatus.NEW}:
            target = OmsOrderStatus.PARTIALLY_FILLED

        if not rec.is_terminal or target == rec.status:
            rec.transition(target, source="ws_order_push", ts_ms=ts_ms)
        await self._persist_order_record(rec)
        return rec

    async def ingest_ws_fill(self, event: FillEvent | TradeFill) -> OmsOrderRecord | None:
        """接收 WebSocket 逐笔成交推送（按 trade_id 去重并动态计算成交均价）。"""
        if isinstance(event, TradeFill):
            fill = FillEvent(
                trade_id=event.trade_id,
                order_id=event.order_id,
                client_order_id=None,
                symbol=event.symbol,
                side=event.side,
                price=event.price,
                amount=event.amount,
                fee=event.fee,
                fee_currency=event.fee_currency,
                realized_pnl=ZERO,
                ts_ms=to_utc_ms(event.timestamp),
            )
        else:
            fill = event

        rec = self._resolve_record(
            client_order_id=fill.client_order_id, exchange_order_id=fill.order_id
        )
        if rec is None:
            return None
        if fill.trade_id in rec.seen_trade_ids:
            return rec

        rec.seen_trade_ids.add(fill.trade_id)
        rec.fills.append(fill)

        fills_qty = sum((f.amount for f in rec.fills), ZERO)
        fills_cost = sum((f.price * f.amount for f in rec.fills), ZERO)
        if fills_qty > ZERO:
            rec.avg_price = fills_cost / fills_qty
        rec.filled = min(rec.amount, max(rec.filled, fills_qty))
        rec.remaining = max(ZERO, rec.amount - rec.filled)
        fills_fee = sum((f.fee for f in rec.fills), ZERO)
        rec.fee = max(rec.fee, fills_fee)
        if fill.fee_currency:
            rec.fee_currency = fill.fee_currency

        target = (
            OmsOrderStatus.FILLED
            if rec.filled >= rec.amount and rec.amount > ZERO
            else OmsOrderStatus.PARTIALLY_FILLED
        )
        if not rec.is_terminal:
            rec.transition(target, source="ws_fill_push", ts_ms=fill.ts_ms)
        await self._persist_fill(rec, fill)
        await self._persist_order_record(rec)
        return rec

    async def ingest_ws_position(self, pos: NormalizedPosition | PositionItem) -> Decimal:
        """接收 WebSocket 持仓推送更新本地实时仓位缓存（正数多单，负数空单）。"""
        if isinstance(pos, NormalizedPosition):
            signed = pos.quantity if pos.side == OrderSide.BUY else -pos.quantity
            sym = pos.symbol
        else:
            sym = pos.symbol
            signed = pos.contracts if pos.side.lower() in {"long", "buy"} else -pos.contracts
        self._positions_cache[sym] = signed
        return signed

    async def poll_rest_fallback(
        self,
        adapter: ExchangeAdapter,
        *,
        symbols: list[str] | None = None,
    ) -> dict[str, int]:
        """定期 REST 轮询兜底：补偿未收到 WS 推送的活动挂单、成交及持仓。"""
        active = self.list_active_orders()
        open_orders = await adapter.fetch_open_orders()
        open_by_cid = {o.client_order_id: o for o in open_orders if o.client_order_id}
        open_by_exid = {o.order_id: o for o in open_orders}

        orders_reconciled = 0
        for rec in active:
            if symbols and rec.symbol not in symbols:
                continue
            matched = open_by_cid.get(rec.client_order_id) or (
                open_by_exid.get(rec.exchange_order_id) if rec.exchange_order_id else None
            )
            if matched is not None:
                await self._apply_exchange_order_info(rec, matched, source="rest_open_poll")
                orders_reconciled += 1
                continue

            # 若不在活跃挂单列表里，查询订单详情确认是否已全部成交/撤单/过期
            with contextlib.suppress(OrderNotFoundError, Exception):
                detail = await adapter.fetch_order(
                    rec.exchange_order_id or "",
                    rec.symbol,
                    client_order_id=rec.client_order_id,
                )
                await self._apply_exchange_order_info(rec, detail, source="rest_order_poll")
                orders_reconciled += 1

        fills_reconciled = 0
        target_symbols = symbols or sorted({o.symbol for o in self._orders_by_cid.values()})
        for sym in target_symbols:
            with contextlib.suppress(Exception):
                trades = await adapter.fetch_my_trades(sym, limit=50)
                for tr in trades:
                    rec_tr = self.get_order_by_exchange_id(tr.order_id)
                    if rec_tr is not None and tr.trade_id in rec_tr.seen_trade_ids:
                        continue
                    updated = await self.ingest_ws_fill(tr)
                    if updated is not None:
                        fills_reconciled += 1

        positions_reconciled = 0
        with contextlib.suppress(Exception):
            pos_list = await adapter.fetch_positions(symbols)
            for p in pos_list:
                await self.ingest_ws_position(p)
                positions_reconciled += 1

        return {
            "orders_reconciled": orders_reconciled,
            "fills_reconciled": fills_reconciled,
            "positions_reconciled": positions_reconciled,
        }

    async def run_reconcile_loop(
        self,
        adapter: ExchangeAdapter,
        *,
        interval_seconds: float = 10.0,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """定期运行 REST 轮询校对兜底循环（当 WS 偶发丢消息时保证最终一致）。"""
        stopper = stop_event or asyncio.Event()
        while not stopper.is_set():
            try:
                await self.poll_rest_fallback(adapter)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("oms_rest_reconcile_error", error_type=type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stopper.wait(), timeout=interval_seconds)
