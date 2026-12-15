"""高级执行算法：限价追单(LimitChase)、TWAP、冰山单(Iceberg)与滑点保护市价单(IOC)。

所有子订单均强制经过 LynxShield 审核签发令牌后交由 OrderManager 幂等提交，绝不绕过风控。
"""

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal

from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType, OrderSide, OrderType
from alphalynx_shared.types import HUNDRED, ONE, ZERO, to_utc_ms, utc_now

from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.types import TimeInForce
from alphalynx_engine.execution.oms import OmsOrderRecord, OmsOrderStatus, OrderManager
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    OrderIntent,
    RiskEvaluationContext,
    RiskPolicy,
)
from alphalynx_engine.risk.shield import LynxShield


def _align_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= ZERO:
        return value
    return ((value // step) * step).quantize(step.normalize())


@dataclass(frozen=True, slots=True)
class AlgoExecutionReport:
    """执行算法汇总报告（含总成交量、VWAP 均价、滑点与总耗时）。"""

    algo_type: str
    symbol: str
    side: OrderSide
    requested_quantity: Decimal
    filled_quantity: Decimal
    expected_price: Decimal | None
    avg_fill_price: Decimal | None
    slippage_pct: Decimal | None
    duration_ms: int
    child_orders: tuple[OmsOrderRecord, ...] = ()
    chases_count: int = 0
    fallback_triggered: bool = False
    stopped_reason: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AlgoContext:
    """算法执行所需的账户、策略与风控上下文。"""

    tenant_id: str
    user_id: str
    bot_id: str
    credential_id: str
    exchange: ExchangeId
    environment: AccountEnvironment
    market_type: MarketType
    symbol: str
    strategy_code: str
    policy: RiskPolicy
    account: AccountRiskSnapshot
    leverage: Decimal = ONE
    stop_loss_price: Decimal | None = None
    reduce_only: bool = False
    tick_size: Decimal = Decimal("0.01")
    step_size: Decimal = Decimal("0.0001")
    risk_context: RiskEvaluationContext | None = None


async def _submit_shielded_child_order(
    *,
    ctx: AlgoContext,
    shield: LynxShield,
    oms: OrderManager,
    adapter: ExchangeAdapter,
    side: OrderSide,
    order_type: OrderType,
    quantity: Decimal,
    price: Decimal | None,
    reference_price: Decimal,
    expected_price: Decimal,
    time_in_force: TimeInForce = TimeInForce.GTC,
    client_tag: str = "algo",
    allow_post_only_degrade: bool = False,
) -> tuple[OmsOrderRecord | None, str | None]:
    intent = OrderIntent(
        intent_id=f"{client_tag}-{uuid.uuid4().hex[:12]}",
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        bot_id=ctx.bot_id,
        credential_id=ctx.credential_id,
        exchange=ctx.exchange,
        environment=ctx.environment,
        market_type=ctx.market_type,
        symbol=ctx.symbol,
        side=side,
        order_type=order_type,
        quantity=quantity,
        price=price,
        reference_price=reference_price,
        leverage=ctx.leverage,
        stop_loss_price=ctx.stop_loss_price,
        reduce_only=ctx.reduce_only,
        strategy_code=ctx.strategy_code,
    )
    risk_res = await shield.evaluate_and_audit(
        intent,
        policy=ctx.policy,
        account=ctx.account,
        context=ctx.risk_context,
    )
    if not risk_res.approved or risk_res.token is None:
        return None, f"风控拒绝子订单 ({risk_res.rule_code}): {risk_res.reason}"

    effective = risk_res.adjusted_intent or intent
    rec = await oms.submit_idempotent(
        effective,
        risk_token=risk_res.token,
        adapter=adapter,
        time_in_force=time_in_force,
        expected_price=expected_price,
        extra_params=dict(risk_res.stp_params),
        allow_post_only_degrade=allow_post_only_degrade,
    )
    return rec, None


def _aggregate_report(
    *,
    algo_type: str,
    ctx: AlgoContext,
    side: OrderSide,
    requested_qty: Decimal,
    expected_px: Decimal | None,
    start_ms: int,
    children: list[OmsOrderRecord],
    chases_count: int = 0,
    fallback_triggered: bool = False,
    stopped_reason: str | None = None,
) -> AlgoExecutionReport:
    filled_total = sum((c.filled for c in children), ZERO)
    cost_total = sum(((c.avg_price or ZERO) * c.filled for c in children if c.filled > ZERO), ZERO)
    avg_px = (cost_total / filled_total) if filled_total > ZERO else None

    slip_pct: Decimal | None = None
    if expected_px is not None and expected_px > ZERO and avg_px is not None and avg_px > ZERO:
        if side == OrderSide.BUY:
            slip_pct = ((avg_px - expected_px) / expected_px) * HUNDRED
        else:
            slip_pct = ((expected_px - avg_px) / expected_px) * HUNDRED

    duration_ms = max(0, to_utc_ms(utc_now()) - start_ms)
    return AlgoExecutionReport(
        algo_type=algo_type,
        symbol=ctx.symbol,
        side=side,
        requested_quantity=requested_qty,
        filled_quantity=filled_total,
        expected_price=expected_px,
        avg_fill_price=avg_px,
        slippage_pct=slip_pct,
        duration_ms=duration_ms,
        child_orders=tuple(children),
        chases_count=chases_count,
        fallback_triggered=fallback_triggered,
        stopped_reason=stopped_reason,
    )


class SlippageProtectedMarketExecutor:
    """滑点保护的市价单：使用带最大滑点封顶的 IOC 限价单模拟市价成交。"""

    def __init__(
        self,
        *,
        shield: LynxShield,
        oms: OrderManager,
        adapter: ExchangeAdapter,
    ) -> None:
        self._shield = shield
        self._oms = oms
        self._adapter = adapter

    async def execute(
        self,
        *,
        ctx: AlgoContext,
        side: OrderSide,
        quantity: Decimal,
        max_slippage_pct: Decimal = Decimal("0.5"),
        reference_price: Decimal | None = None,
    ) -> AlgoExecutionReport:
        start_ms = to_utc_ms(utc_now())
        ticker = await self._adapter.fetch_ticker(ctx.symbol)
        anchor = (
            (ticker.ask if side == OrderSide.BUY else ticker.bid) or ticker.last or reference_price
        )
        if anchor is None or anchor <= ZERO:
            raise ValueError(f"无法获取 {ctx.symbol} 有效实时行情用于计算滑点保护价格")

        qty = _align_step(quantity, ctx.step_size)
        if side == OrderSide.BUY:
            raw_cap = anchor * (ONE + (max_slippage_pct / HUNDRED))
        else:
            raw_cap = anchor * max(ZERO, ONE - (max_slippage_pct / HUNDRED))
        cap_price = _align_step(raw_cap, ctx.tick_size)

        rec, veto_msg = await _submit_shielded_child_order(
            ctx=ctx,
            shield=self._shield,
            oms=self._oms,
            adapter=self._adapter,
            side=side,
            order_type=OrderType.LIMIT,
            quantity=qty,
            price=cap_price,
            reference_price=anchor,
            expected_price=anchor,
            time_in_force=TimeInForce.IOC,
            client_tag="iocmkt",
        )
        children = [rec] if rec is not None else []
        if rec is not None and not rec.is_terminal:
            with contextlib.suppress(Exception):
                latest = await self._adapter.fetch_order(
                    rec.exchange_order_id or "",
                    ctx.symbol,
                    client_order_id=rec.client_order_id,
                )
                await self._oms._apply_exchange_order_info(rec, latest, source="ioc_post_check")
        return _aggregate_report(
            algo_type="slippage_protected_market",
            ctx=ctx,
            side=side,
            requested_qty=qty,
            expected_px=anchor,
            start_ms=start_ms,
            children=children,
            stopped_reason=veto_msg,
        )


class LimitChaseExecutor:
    """限价追单：挂 Post-Only 挂单，价格偏离后撤单重挂，超时/超次后转 IOC/市价。"""

    def __init__(
        self,
        *,
        shield: LynxShield,
        oms: OrderManager,
        adapter: ExchangeAdapter,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._shield = shield
        self._oms = oms
        self._adapter = adapter
        self._sleep = sleep_fn
        self._ioc_executor = SlippageProtectedMarketExecutor(
            shield=shield, oms=oms, adapter=adapter
        )

    async def execute(
        self,
        *,
        ctx: AlgoContext,
        side: OrderSide,
        quantity: Decimal,
        chase_deviation_pct: Decimal = Decimal("0.05"),
        max_chases: int = 5,
        timeout_seconds: float = 30.0,
        poll_interval_seconds: float = 0.25,
        max_slippage_pct: Decimal = Decimal("0.5"),
        fallback_to_ioc: bool = True,
    ) -> AlgoExecutionReport:
        start_ms = to_utc_ms(utc_now())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds

        qty_total = _align_step(quantity, ctx.step_size)
        remaining = qty_total
        children: list[OmsOrderRecord] = []
        chases = 0
        fallback_triggered = False
        stopped_reason: str | None = None

        init_ticker = await self._adapter.fetch_ticker(ctx.symbol)
        expected_px = (
            init_ticker.bid if side == OrderSide.BUY else init_ticker.ask
        ) or init_ticker.last
        if expected_px is None or expected_px <= ZERO:
            raise ValueError(f"无法获取 {ctx.symbol} 初始盘口价格")

        while remaining > ZERO:
            ticker = await self._adapter.fetch_ticker(ctx.symbol)
            quote_px = (
                (ticker.bid if side == OrderSide.BUY else ticker.ask) or ticker.last or expected_px
            )
            quote_px = _align_step(quote_px, ctx.tick_size)

            rec, veto_msg = await _submit_shielded_child_order(
                ctx=ctx,
                shield=self._shield,
                oms=self._oms,
                adapter=self._adapter,
                side=side,
                order_type=OrderType.POST_ONLY,
                quantity=remaining,
                price=quote_px,
                reference_price=quote_px,
                expected_price=expected_px,
                time_in_force=TimeInForce.GTX,
                client_tag=f"chase{chases}",
                allow_post_only_degrade=False,
            )
            if rec is None:
                stopped_reason = veto_msg
                break
            children.append(rec)

            # 持续观察挂单成交或盘口偏离
            while not rec.is_terminal:
                with contextlib.suppress(Exception):
                    latest = await self._adapter.fetch_order(
                        rec.exchange_order_id or "",
                        ctx.symbol,
                        client_order_id=rec.client_order_id,
                    )
                    await self._oms._apply_exchange_order_info(rec, latest, source="chase_poll")
                if rec.is_terminal:
                    break

                if loop.time() >= deadline:
                    stopped_reason = "chase_timeout"
                    break

                cur_ticker = await self._adapter.fetch_ticker(ctx.symbol)
                cur_quote = (
                    cur_ticker.bid if side == OrderSide.BUY else cur_ticker.ask
                ) or cur_ticker.last
                if cur_quote is not None and quote_px > ZERO:
                    dev_pct = (abs(cur_quote - quote_px) / quote_px) * HUNDRED
                    if dev_pct >= chase_deviation_pct:
                        break
                await self._sleep(poll_interval_seconds)

            if not rec.is_terminal:
                with contextlib.suppress(Exception):
                    canceled = await self._adapter.cancel_order(
                        rec.exchange_order_id or "",
                        ctx.symbol,
                        client_order_id=rec.client_order_id,
                    )
                    await self._oms._apply_exchange_order_info(rec, canceled, source="chase_cancel")
                if not rec.is_terminal:
                    rec.transition(OmsOrderStatus.CANCELED, source="chase_local_cancel")

            remaining = max(ZERO, qty_total - sum((c.filled for c in children), ZERO))
            remaining = _align_step(remaining, ctx.step_size)
            if remaining <= ZERO:
                break

            if chases >= max_chases or loop.time() >= deadline:
                if fallback_to_ioc:
                    fallback_triggered = True
                    ioc_rep = await self._ioc_executor.execute(
                        ctx=ctx,
                        side=side,
                        quantity=remaining,
                        max_slippage_pct=max_slippage_pct,
                        reference_price=expected_px,
                    )
                    children.extend(ioc_rep.child_orders)
                    if ioc_rep.stopped_reason:
                        stopped_reason = ioc_rep.stopped_reason
                else:
                    stopped_reason = stopped_reason or "max_chases_reached"
                break

            chases += 1

        return _aggregate_report(
            algo_type="limit_chase",
            ctx=ctx,
            side=side,
            requested_qty=qty_total,
            expected_px=expected_px,
            start_ms=start_ms,
            children=children,
            chases_count=chases,
            fallback_triggered=fallback_triggered,
            stopped_reason=stopped_reason,
        )


class TwapExecutor:
    """TWAP 时间加权平均拆单执行器：在指定时长内均匀拆分多个滑点受保护子单。"""

    def __init__(
        self,
        *,
        shield: LynxShield,
        oms: OrderManager,
        adapter: ExchangeAdapter,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._shield = shield
        self._oms = oms
        self._adapter = adapter
        self._sleep = sleep_fn
        self._ioc_executor = SlippageProtectedMarketExecutor(
            shield=shield, oms=oms, adapter=adapter
        )

    async def execute(
        self,
        *,
        ctx: AlgoContext,
        side: OrderSide,
        total_quantity: Decimal,
        slices: int = 5,
        duration_seconds: float = 10.0,
        max_slippage_pct: Decimal = Decimal("0.5"),
        stop_event: asyncio.Event | None = None,
    ) -> AlgoExecutionReport:
        if slices < 1:
            raise ValueError("TWAP 拆单切片数 slices 必须 >= 1")
        start_ms = to_utc_ms(utc_now())
        qty_total = _align_step(total_quantity, ctx.step_size)

        init_ticker = await self._adapter.fetch_ticker(ctx.symbol)
        expected_px = (
            init_ticker.ask if side == OrderSide.BUY else init_ticker.bid
        ) or init_ticker.last
        if expected_px is None or expected_px <= ZERO:
            raise ValueError(f"无法获取 {ctx.symbol} 初始行情基准价")

        base_slice = _align_step(
            (qty_total / Decimal(slices)).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN),
            ctx.step_size,
        )
        interval = duration_seconds / slices if slices > 1 else 0.0

        children: list[OmsOrderRecord] = []
        allocated = ZERO
        stopped_reason: str | None = None

        for idx in range(slices):
            if stop_event is not None and stop_event.is_set():
                stopped_reason = "twap_cancelled"
                break
            slice_qty = (
                _align_step(qty_total - allocated, ctx.step_size)
                if idx == slices - 1
                else base_slice
            )
            if slice_qty <= ZERO:
                continue
            allocated += slice_qty

            rep = await self._ioc_executor.execute(
                ctx=ctx,
                side=side,
                quantity=slice_qty,
                max_slippage_pct=max_slippage_pct,
                reference_price=expected_px,
            )
            children.extend(rep.child_orders)
            if rep.stopped_reason:
                stopped_reason = rep.stopped_reason
                break

            if idx < slices - 1 and interval > 0:
                await self._sleep(interval)

        return _aggregate_report(
            algo_type="twap",
            ctx=ctx,
            side=side,
            requested_qty=qty_total,
            expected_px=expected_px,
            start_ms=start_ms,
            children=children,
            stopped_reason=stopped_reason,
        )


class IcebergExecutor:
    """冰山单执行器：每次仅向盘口暴露 display_quantity，分批循环补单。"""

    def __init__(
        self,
        *,
        shield: LynxShield,
        oms: OrderManager,
        adapter: ExchangeAdapter,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._shield = shield
        self._oms = oms
        self._adapter = adapter
        self._sleep = sleep_fn

    async def execute(
        self,
        *,
        ctx: AlgoContext,
        side: OrderSide,
        total_quantity: Decimal,
        display_quantity: Decimal,
        limit_price: Decimal,
        poll_interval_seconds: float = 0.2,
        timeout_seconds: float = 60.0,
        max_cycles: int = 100,
        stop_event: asyncio.Event | None = None,
    ) -> AlgoExecutionReport:
        if display_quantity <= ZERO:
            raise ValueError("冰山单单次展示数量 display_quantity 必须大于 0")
        start_ms = to_utc_ms(utc_now())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds

        qty_total = _align_step(total_quantity, ctx.step_size)
        disp_step = _align_step(display_quantity, ctx.step_size)
        px = _align_step(limit_price, ctx.tick_size)

        remaining = qty_total
        children: list[OmsOrderRecord] = []
        stopped_reason: str | None = None
        cycle = 0

        while remaining > ZERO and cycle < max_cycles:
            if stop_event is not None and stop_event.is_set():
                stopped_reason = "iceberg_cancelled"
                break
            if loop.time() >= deadline:
                stopped_reason = "iceberg_timeout"
                break

            visible_qty = min(disp_step, remaining)
            if visible_qty <= ZERO:
                break

            rec, veto_msg = await _submit_shielded_child_order(
                ctx=ctx,
                shield=self._shield,
                oms=self._oms,
                adapter=self._adapter,
                side=side,
                order_type=OrderType.LIMIT,
                quantity=visible_qty,
                price=px,
                reference_price=px,
                expected_price=px,
                time_in_force=TimeInForce.GTC,
                client_tag=f"ice{cycle}",
            )
            if rec is None:
                stopped_reason = veto_msg
                break
            children.append(rec)

            while not rec.is_terminal:
                with contextlib.suppress(Exception):
                    latest = await self._adapter.fetch_order(
                        rec.exchange_order_id or "",
                        ctx.symbol,
                        client_order_id=rec.client_order_id,
                    )
                    await self._oms._apply_exchange_order_info(rec, latest, source="iceberg_poll")
                if rec.is_terminal:
                    break
                if (stop_event is not None and stop_event.is_set()) or loop.time() >= deadline:
                    with contextlib.suppress(Exception):
                        canceled = await self._adapter.cancel_order(
                            rec.exchange_order_id or "",
                            ctx.symbol,
                            client_order_id=rec.client_order_id,
                        )
                        await self._oms._apply_exchange_order_info(
                            rec, canceled, source="iceberg_cancel"
                        )
                    stopped_reason = "iceberg_timeout_or_cancelled"
                    break
                await self._sleep(poll_interval_seconds)

            terminal_fail = {
                OmsOrderStatus.REJECTED,
                OmsOrderStatus.CANCELED,
                OmsOrderStatus.EXPIRED,
            }
            if rec.status in terminal_fail and rec.filled == ZERO:
                stopped_reason = stopped_reason or f"child_{rec.status.value}"
                break

            remaining = _align_step(
                max(ZERO, qty_total - sum((c.filled for c in children), ZERO)),
                ctx.step_size,
            )
            cycle += 1

        return _aggregate_report(
            algo_type="iceberg",
            ctx=ctx,
            side=side,
            requested_qty=qty_total,
            expected_px=px,
            start_ms=start_ms,
            children=children,
            stopped_reason=stopped_reason,
        )
