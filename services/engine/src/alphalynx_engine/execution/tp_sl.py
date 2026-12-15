"""止盈止损与移动止损管理器（优先交易所原生条件单，失败或不支持时无缝降级本地实时监控）。"""

import contextlib
import uuid
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType, OrderSide, OrderType
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import HUNDRED, ONE, ZERO

from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.exceptions import ExchangeError
from alphalynx_engine.exchanges.types import OrderRequest, OrderTriggerType, TimeInForce
from alphalynx_engine.execution.oms import OmsOrderRecord, OrderManager
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield

logger = get_logger(__name__)


def _align_tick(value: Decimal, tick_size: Decimal) -> Decimal:
    if tick_size <= ZERO:
        return value
    return ((value // tick_size) * tick_size).quantize(tick_size.normalize())


class ConditionalKind(StrEnum):
    """条件单类型：止损 / 止盈 / 移动止损。"""

    STOP_LOSS = "stop_loss"
    TAKE_PROFIT = "take_profit"
    TRAILING_STOP = "trailing_stop"


class ConditionalStatus(StrEnum):
    """条件单生命周期状态。"""

    ACTIVE = "active"
    TRIGGERED = "triggered"
    CANCELED = "canceled"


@dataclass(slots=True)
class ConditionalProtectionRule:
    """止盈/止损/移动止损守护规则（支持原生条件单与本地兜底双模式）。"""

    rule_id: str
    tenant_id: str
    user_id: str
    bot_id: str
    credential_id: str
    exchange: ExchangeId
    environment: AccountEnvironment
    market_type: MarketType
    symbol: str
    position_side: OrderSide  # 持仓方向：BUY 多仓 / SELL 空仓
    quantity: Decimal
    kind: ConditionalKind
    trigger_price: Decimal
    mode: str  # exchange_native | local_fallback
    status: ConditionalStatus = ConditionalStatus.ACTIVE
    tick_size: Decimal = Decimal("0.01")
    native_order_id: str | None = None
    native_client_order_id: str | None = None
    trailing_callback_pct: Decimal | None = None
    activation_price: Decimal | None = None
    watermark_price: Decimal | None = None
    last_synced_trigger: Decimal | None = None
    amend_min_step_pct: Decimal = Decimal("0.2")
    strategy_code: str = "tp_sl_guard"
    triggered_oms_order: OmsOrderRecord | None = None

    @property
    def close_side(self) -> OrderSide:
        return OrderSide.SELL if self.position_side == OrderSide.BUY else OrderSide.BUY

    def should_trigger(self, mark_price: Decimal) -> bool:
        """判断当前行情价是否触发条件单。"""
        if self.status != ConditionalStatus.ACTIVE or mark_price <= ZERO:
            return False
        if self.kind in {ConditionalKind.STOP_LOSS, ConditionalKind.TRAILING_STOP}:
            if self.position_side == OrderSide.BUY:
                return mark_price <= self.trigger_price
            return mark_price >= self.trigger_price
        # TAKE_PROFIT
        if self.position_side == OrderSide.BUY:
            return mark_price >= self.trigger_price
        return mark_price <= self.trigger_price


def _build_native_conditional_request(
    *,
    exchange: ExchangeId,
    symbol: str,
    close_side: OrderSide,
    kind: ConditionalKind,
    quantity: Decimal,
    trigger_price: Decimal,
    client_order_id: str,
) -> OrderRequest:
    """构造交易所原生止盈止损条件单请求（OKX algo conditional / Binance STOP_MARKET）。"""
    if exchange == ExchangeId.OKX:
        if kind == ConditionalKind.TAKE_PROFIT:
            params: dict[str, Any] = {
                "ordType": "conditional",
                "tpTriggerPx": format(trigger_price, "f"),
                "tpOrdPx": "-1",
            }
            trig_type = OrderTriggerType.TAKE_PROFIT
        else:
            params = {
                "ordType": "conditional",
                "slTriggerPx": format(trigger_price, "f"),
                "slOrdPx": "-1",
            }
            trig_type = OrderTriggerType.STOP_LOSS
        return OrderRequest(
            symbol=symbol,
            side=close_side,
            order_type=trig_type,
            amount=quantity,
            stop_price=trigger_price,
            trigger_price=trigger_price,
            reduce_only=True,
            client_order_id=client_order_id,
            params=params,
        )

    # Binance 及其他 CCXT 交易所：映射 STOP_MARKET / TAKE_PROFIT_MARKET
    trig_type = (
        OrderTriggerType.TAKE_PROFIT
        if kind == ConditionalKind.TAKE_PROFIT
        else OrderTriggerType.STOP_LOSS
    )
    return OrderRequest(
        symbol=symbol,
        side=close_side,
        order_type=trig_type,
        amount=quantity,
        stop_price=trigger_price,
        trigger_price=trigger_price,
        reduce_only=True,
        client_order_id=client_order_id,
        params={"workingType": "MARK_PRICE"} if exchange == ExchangeId.BINANCE else {},
    )


class TpSlManager:
    """止盈/止损与移动止损全生命周期控制器（原生优先 + 本地监控兜底）。"""

    def __init__(
        self,
        *,
        shield: LynxShield,
        oms: OrderManager,
        prefer_native: bool = True,
    ) -> None:
        self._shield = shield
        self._oms = oms
        self._prefer_native = prefer_native
        self._rules: dict[str, ConditionalProtectionRule] = {}

    def get_rule(self, rule_id: str) -> ConditionalProtectionRule | None:
        return self._rules.get(rule_id)

    def list_active_rules(self, symbol: str | None = None) -> list[ConditionalProtectionRule]:
        return [
            r
            for r in self._rules.values()
            if r.status == ConditionalStatus.ACTIVE and (symbol is None or r.symbol == symbol)
        ]

    async def attach_rule(
        self,
        *,
        adapter: ExchangeAdapter | None,
        policy: RiskPolicy,
        account: AccountRiskSnapshot,
        tenant_id: str,
        user_id: str,
        bot_id: str,
        credential_id: str,
        exchange: ExchangeId,
        environment: AccountEnvironment,
        market_type: MarketType,
        symbol: str,
        position_side: OrderSide,
        quantity: Decimal,
        kind: ConditionalKind,
        trigger_price: Decimal,
        tick_size: Decimal = Decimal("0.01"),
        trailing_callback_pct: Decimal | None = None,
        activation_price: Decimal | None = None,
        initial_mark_price: Decimal | None = None,
    ) -> ConditionalProtectionRule:
        """为持仓挂载止盈/止损/移动止损：优先尝试交易所原生条件单，不支持时降级本地监控。"""
        aligned_trigger = _align_tick(trigger_price, tick_size)
        if kind == ConditionalKind.TRAILING_STOP and (
            trailing_callback_pct is None or trailing_callback_pct <= ZERO
        ):
            raise ValueError("移动止损必须设置大于 0 的回调比例 trailing_callback_pct")

        rule_id = f"tpsl-{uuid.uuid4().hex[:12]}"
        cid = f"cond-{uuid.uuid4().hex[:12]}"
        close_side = OrderSide.SELL if position_side == OrderSide.BUY else OrderSide.BUY

        mode = "local_fallback"
        native_oid: str | None = None
        native_cid: str | None = None

        if self._prefer_native and adapter is not None:
            intent = OrderIntent(
                intent_id=cid,
                tenant_id=tenant_id,
                user_id=user_id,
                bot_id=bot_id,
                credential_id=credential_id,
                exchange=exchange,
                environment=environment,
                market_type=market_type,
                symbol=symbol,
                side=close_side,
                order_type=(
                    OrderType.TAKE_PROFIT_MARKET
                    if kind == ConditionalKind.TAKE_PROFIT
                    else OrderType.STOP_MARKET
                ),
                quantity=quantity,
                price=None,
                reference_price=aligned_trigger,
                stop_loss_price=aligned_trigger,
                reduce_only=True,
                strategy_code="tp_sl_guard",
            )
            risk_res = await self._shield.evaluate_and_audit(intent, policy=policy, account=account)
            if not risk_res.approved or risk_res.token is None:
                raise PermissionError(f"风控拒绝挂载条件单: {risk_res.reason}")

            req = _build_native_conditional_request(
                exchange=exchange,
                symbol=symbol,
                close_side=close_side,
                kind=kind,
                quantity=quantity,
                trigger_price=aligned_trigger,
                client_order_id=cid,
            )
            try:
                created = await adapter.create_order(req)
                mode = "exchange_native"
                native_oid = created.order_id
                native_cid = created.client_order_id or cid
            except (NotImplementedError, ExchangeError) as exc:
                logger.warning(
                    "tp_sl_native_fallback_to_local",
                    exchange=exchange.value,
                    symbol=symbol,
                    kind=kind.value,
                    error_type=type(exc).__name__,
                )

        rule = ConditionalProtectionRule(
            rule_id=rule_id,
            tenant_id=tenant_id,
            user_id=user_id,
            bot_id=bot_id,
            credential_id=credential_id,
            exchange=exchange,
            environment=environment,
            market_type=market_type,
            symbol=symbol,
            position_side=position_side,
            quantity=quantity,
            kind=kind,
            trigger_price=aligned_trigger,
            mode=mode,
            tick_size=tick_size,
            native_order_id=native_oid,
            native_client_order_id=native_cid,
            trailing_callback_pct=trailing_callback_pct,
            activation_price=activation_price,
            watermark_price=initial_mark_price,
            last_synced_trigger=aligned_trigger if mode == "exchange_native" else None,
        )
        self._rules[rule_id] = rule
        return rule

    async def _update_trailing_trigger(
        self,
        rule: ConditionalProtectionRule,
        mark_price: Decimal,
        *,
        adapter: ExchangeAdapter | None,
    ) -> None:
        """按市场极值更新移动止损触发价，并按步长同步修改交易所原生条件单。"""
        if rule.kind != ConditionalKind.TRAILING_STOP or rule.trailing_callback_pct is None:
            return
        if rule.activation_price is not None and rule.watermark_price is None:
            activated = (
                mark_price >= rule.activation_price
                if rule.position_side == OrderSide.BUY
                else mark_price <= rule.activation_price
            )
            if not activated:
                return

        ratio = rule.trailing_callback_pct / HUNDRED
        changed = False
        if rule.position_side == OrderSide.BUY:
            wm = max(rule.watermark_price or mark_price, mark_price)
            rule.watermark_price = wm
            cand = _align_tick(wm * max(ZERO, ONE - ratio), rule.tick_size)
            if cand > rule.trigger_price:
                rule.trigger_price = cand
                changed = True
        else:
            wm = min(rule.watermark_price or mark_price, mark_price)
            rule.watermark_price = wm
            cand = _align_tick(wm * (ONE + ratio), rule.tick_size)
            if cand < rule.trigger_price:
                rule.trigger_price = cand
                changed = True

        if (
            changed
            and rule.mode == "exchange_native"
            and adapter is not None
            and rule.native_order_id is not None
        ):
            synced = rule.last_synced_trigger or rule.trigger_price
            step_pct = (
                (abs(rule.trigger_price - synced) / synced) * HUNDRED if synced > ZERO else HUNDRED
            )
            if step_pct >= rule.amend_min_step_pct:
                try:
                    await adapter.amend_order(
                        rule.native_order_id,
                        rule.symbol,
                        stop_price=rule.trigger_price,
                        client_order_id=rule.native_client_order_id,
                    )
                    rule.last_synced_trigger = rule.trigger_price
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "trailing_stop_native_amend_failed_keeping_local_guard",
                        rule_id=rule.rule_id,
                        symbol=rule.symbol,
                    )

    async def on_market_price(
        self,
        *,
        symbol: str,
        mark_price: Decimal,
        adapter: ExchangeAdapter | None,
        policy: RiskPolicy,
        account: AccountRiskSnapshot,
    ) -> list[ConditionalProtectionRule]:
        """收到实时价格时推进移动止损并执行本地兜底条件单触发。"""
        triggered: list[ConditionalProtectionRule] = []
        for rule in self.list_active_rules(symbol):
            await self._update_trailing_trigger(rule, mark_price, adapter=adapter)

            # 本地兜底模式，或者移动止损已穿破追踪线且尚未原生触发时，通过 OMS 立即保护平仓
            should_fire_locally = (
                rule.mode == "local_fallback" or rule.kind == ConditionalKind.TRAILING_STOP
            )
            if not should_fire_locally or not rule.should_trigger(mark_price):
                continue

            # 若原挂有原生单，先撤单防重复平仓
            if rule.mode == "exchange_native" and adapter is not None and rule.native_order_id:
                with contextlib.suppress(Exception):
                    await adapter.cancel_order(
                        rule.native_order_id,
                        rule.symbol,
                        client_order_id=rule.native_client_order_id,
                    )

            exit_intent = OrderIntent(
                intent_id=f"tpsl-fire-{uuid.uuid4().hex[:12]}",
                tenant_id=rule.tenant_id,
                user_id=rule.user_id,
                bot_id=rule.bot_id,
                credential_id=rule.credential_id,
                exchange=rule.exchange,
                environment=rule.environment,
                market_type=rule.market_type,
                symbol=rule.symbol,
                side=rule.close_side,
                order_type=OrderType.MARKET,
                quantity=rule.quantity,
                price=None,
                reference_price=mark_price,
                stop_loss_price=None,
                reduce_only=True,
                strategy_code=rule.strategy_code,
            )
            risk_res = await self._shield.evaluate_and_audit(
                exit_intent, policy=policy, account=account
            )
            if risk_res.approved and risk_res.token is not None and adapter is not None:
                eff = risk_res.adjusted_intent or exit_intent
                rec = await self._oms.submit_idempotent(
                    eff,
                    risk_token=risk_res.token,
                    adapter=adapter,
                    time_in_force=TimeInForce.IOC,
                    expected_price=rule.trigger_price,
                    extra_params=dict(risk_res.stp_params),
                )
                rule.triggered_oms_order = rec
            rule.status = ConditionalStatus.TRIGGERED
            triggered.append(rule)
        return triggered

    async def cancel_rule(self, rule_id: str, *, adapter: ExchangeAdapter | None = None) -> bool:
        """取消指定止盈/止损守护规则（同步撤销交易所原生条件单）。"""
        rule = self._rules.get(rule_id)
        if rule is None or rule.status != ConditionalStatus.ACTIVE:
            return False
        if rule.mode == "exchange_native" and adapter is not None and rule.native_order_id:
            with contextlib.suppress(Exception):
                await adapter.cancel_order(
                    rule.native_order_id,
                    rule.symbol,
                    client_order_id=rule.native_client_order_id,
                )
        rule.status = ConditionalStatus.CANCELED
        return True
