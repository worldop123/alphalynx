"""Lynx Guard 核心仓位守护服务（纯 Decimal 计算，全部下单动作强制经由 LynxShield 审核）。"""

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import GuardRule
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
)
from alphalynx_shared.types import ONE, ZERO

from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield

_HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class GuardPositionSnapshot:
    """从私有数据流实时捕获到的新仓位或活跃仓位快照（含 App 手动开仓）。"""

    exchange_account_id: str
    exchange: str
    environment: AccountEnvironment
    symbol: str
    direction: str  # "long" | "short"
    quantity: Decimal
    entry_price: Decimal
    mark_price: Decimal
    liquidation_price: Decimal | None
    leverage: Decimal = Decimal("1")
    atr_value: Decimal | None = None
    existing_sl_price: Decimal | None = None
    existing_tp_price: Decimal | None = None
    is_manual_app_position: bool = True


@dataclass(frozen=True, slots=True)
class GuardEvalContext:
    """风控联审上下文。"""

    tenant_id: str
    user_id: str
    plan_tier: str
    policy: RiskPolicy
    account: AccountRiskSnapshot


@dataclass(slots=True)
class GuardActionPlan:
    """单次仓位守护输出动作列表（全部保护单已通过 LynxShield）。"""

    matched_rule_id: str | None
    rule_name: str
    actions: list[dict[str, Any]] = field(default_factory=list)
    sl_price: Decimal | None = None
    tp_price: Decimal | None = None
    trailing_tp_pct: Decimal | None = None
    breakeven_triggered: bool = False
    liquidation_distance_pct: Decimal | None = None
    liquidation_alert_triggered: bool = False
    auto_reduce_qty: Decimal = ZERO
    shield_rejected_reasons: list[str] = field(default_factory=list)


def _quantize_price(px: Decimal) -> Decimal:
    return max(Decimal("0.00000001"), px.quantize(Decimal("0.01")))


class LynxGuardEngine:
    """Lynx Guard 仓位守护规则匹配器与保护单决策器。"""

    def __init__(self, *, shield: LynxShield) -> None:
        self._shield = shield

    @staticmethod
    def match_rule(
        rules: list[GuardRule],
        *,
        exchange: str,
        symbol: str,
        direction: str,
    ) -> GuardRule | None:
        """按特异度优先级匹配守护规则：(所+币+方向) > (所+币) > (所) > 全局默认。"""
        ex_norm = exchange.strip().lower()
        sym_norm = symbol.strip().upper()
        dir_norm = direction.strip().lower()

        scored: list[tuple[int, GuardRule]] = []
        for rule in rules:
            if not rule.enabled:
                continue
            r_ex = rule.exchange.strip().lower() if rule.exchange else None
            r_sym = rule.symbol.strip().upper() if rule.symbol else None
            r_dir = rule.direction.strip().lower() if rule.direction else "both"

            if r_ex is not None and r_ex != ex_norm:
                continue
            if r_sym is not None and r_sym != sym_norm:
                continue
            if r_dir != "both" and r_dir != dir_norm:
                continue

            score = 0
            if r_ex is not None:
                score += 4
            if r_sym is not None:
                score += 8
            if r_dir != "both":
                score += 2
            if rule.is_default and score == 0:
                score = 1
            if score > 0 or rule.is_default:
                scored.append((score, rule))

        if not scored:
            return None
        scored.sort(key=lambda item: item[0], reverse=True)
        return scored[0][1]

    def _compute_sl_price(self, pos: GuardPositionSnapshot, rule: GuardRule) -> Decimal:
        entry = pos.entry_price
        is_long = pos.direction.lower() == "long"
        mode = rule.sl_mode.strip().lower()
        val = rule.sl_value

        if mode == "atr" and pos.atr_value is not None and pos.atr_value > ZERO:
            dist = pos.atr_value * val
            raw = entry - dist if is_long else entry + dist
            return _quantize_price(raw)

        if mode == "max_loss_usdt" and pos.quantity > ZERO:
            delta_px = val / pos.quantity
            raw = entry - delta_px if is_long else entry + delta_px
            return _quantize_price(raw)

        # 默认 fixed_pct 百分比止损
        pct = min(Decimal("95"), max(Decimal("0.1"), val)) / _HUNDRED
        raw = entry * (ONE - pct) if is_long else entry * (ONE + pct)
        return _quantize_price(raw)

    @staticmethod
    def _compute_liq_distance_pct(pos: GuardPositionSnapshot) -> Decimal | None:
        if pos.liquidation_price is None or pos.liquidation_price <= ZERO or pos.mark_price <= ZERO:
            return None
        dist = abs(pos.mark_price - pos.liquidation_price) / pos.mark_price * _HUNDRED
        return dist.quantize(Decimal("0.01"))

    def evaluate_position(
        self,
        pos: GuardPositionSnapshot,
        *,
        rules: list[GuardRule],
        ctx: GuardEvalContext,
    ) -> GuardActionPlan:
        """评估单个仓位并生成通过 LynxShield 审核的止损/止盈/保本/强平减仓动作。"""
        matched = self.match_rule(
            rules, exchange=pos.exchange, symbol=pos.symbol, direction=pos.direction
        )
        if matched is None:
            return GuardActionPlan(matched_rule_id=None, rule_name="unmatched")

        plan = GuardActionPlan(
            matched_rule_id=str(matched.id),
            rule_name=matched.name,
        )
        is_free = ctx.plan_tier.strip().lower() in {"free", "basic"}
        is_long = pos.direction.lower() == "long"
        close_side = OrderSide.SELL if is_long else OrderSide.BUY

        # 1. 基础止损守护（Free 免费版可用，作为核心拉新守护功能）
        computed_sl = self._compute_sl_price(pos, matched)
        unrealized_pct = (
            ((pos.mark_price - pos.entry_price) / pos.entry_price * _HUNDRED)
            if is_long
            else ((pos.entry_price - pos.mark_price) / pos.entry_price * _HUNDRED)
        )

        # 2. 保本止损：Pro/Elite 在浮盈达标后将止损上移（做多）/下移（做空）至开仓价
        final_sl = computed_sl
        if (
            not is_free
            and matched.breakeven_trigger_pct is not None
            and matched.breakeven_trigger_pct > ZERO
            and unrealized_pct >= matched.breakeven_trigger_pct
        ):
            be_px = _quantize_price(pos.entry_price)
            if (is_long and be_px > computed_sl) or (not is_long and be_px < computed_sl):
                final_sl = be_px
                plan.breakeven_triggered = True

        # 经由 LynxShield 审核止损保护单
        sl_intent = OrderIntent(
            intent_id=f"guard-sl-{uuid.uuid4().hex[:10]}",
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            bot_id=f"guard:{pos.exchange_account_id}",
            credential_id=pos.exchange_account_id,
            exchange=ExchangeId(pos.exchange.strip().lower()),
            environment=pos.environment,
            market_type=MarketType.LINEAR_PERP,
            symbol=pos.symbol,
            side=close_side,
            order_type=OrderType.STOP_MARKET,
            quantity=pos.quantity,
            price=None,
            reference_price=pos.mark_price,
            leverage=pos.leverage,
            reduce_only=True,
            stop_loss_price=final_sl,
            strategy_code="lynx_guard",
        )
        sl_verdict = self._shield.evaluate(sl_intent, policy=ctx.policy, account=ctx.account)
        if sl_verdict.decision == RiskDecision.APPROVED:
            plan.sl_price = final_sl
            act_type = "breakeven_sl_moved" if plan.breakeven_triggered else "auto_sl_attached"
            plan.actions.append(
                {
                    "action": act_type,
                    "sl_price": str(final_sl),
                    "sl_mode": matched.sl_mode,
                    "manual_position": pos.is_manual_app_position,
                }
            )
        else:
            plan.shield_rejected_reasons.append(f"SL rejected: {sl_verdict.reason}")

        # 3. Pro/Elite 止盈与移动止盈
        if not is_free and matched.tp_pct is not None and matched.tp_pct > ZERO:
            tp_mult = (
                (ONE + matched.tp_pct / _HUNDRED) if is_long else (ONE - matched.tp_pct / _HUNDRED)
            )
            tp_px = _quantize_price(pos.entry_price * tp_mult)
            tp_intent = OrderIntent(
                intent_id=f"guard-tp-{uuid.uuid4().hex[:10]}",
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                bot_id=f"guard:{pos.exchange_account_id}",
                credential_id=pos.exchange_account_id,
                exchange=ExchangeId(pos.exchange.strip().lower()),
                environment=pos.environment,
                market_type=MarketType.LINEAR_PERP,
                symbol=pos.symbol,
                side=close_side,
                order_type=OrderType.TAKE_PROFIT_MARKET,
                quantity=pos.quantity,
                price=tp_px,
                reference_price=pos.mark_price,
                leverage=pos.leverage,
                reduce_only=True,
                stop_loss_price=final_sl,
                strategy_code="lynx_guard",
            )
            tp_verdict = self._shield.evaluate(tp_intent, policy=ctx.policy, account=ctx.account)
            if tp_verdict.decision == RiskDecision.APPROVED:
                plan.tp_price = tp_px
                plan.trailing_tp_pct = matched.trailing_tp_pct
                plan.actions.append(
                    {
                        "action": "auto_tp_attached",
                        "tp_price": str(tp_px),
                        "trailing_tp_pct": str(matched.trailing_tp_pct)
                        if matched.trailing_tp_pct
                        else None,
                    }
                )
            else:
                plan.shield_rejected_reasons.append(f"TP rejected: {tp_verdict.reason}")

        # 4. 强平距离预警与 Pro/Elite 自动减仓
        liq_dist = self._compute_liq_distance_pct(pos)
        plan.liquidation_distance_pct = liq_dist
        if liq_dist is not None and liq_dist <= matched.liq_alert_pct:
            plan.liquidation_alert_triggered = True
            plan.actions.append(
                {
                    "action": "liquidation_warning",
                    "distance_pct": str(liq_dist),
                    "threshold_pct": str(matched.liq_alert_pct),
                }
            )
            if not is_free and matched.liq_auto_reduce_pct > ZERO:
                reduce_qty = (pos.quantity * matched.liq_auto_reduce_pct / _HUNDRED).quantize(
                    Decimal("0.0001")
                )
                if reduce_qty > ZERO:
                    red_intent = OrderIntent(
                        intent_id=f"guard-reduce-{uuid.uuid4().hex[:10]}",
                        tenant_id=ctx.tenant_id,
                        user_id=ctx.user_id,
                        bot_id=f"guard:{pos.exchange_account_id}",
                        credential_id=pos.exchange_account_id,
                        exchange=ExchangeId(pos.exchange.strip().lower()),
                        environment=pos.environment,
                        market_type=MarketType.LINEAR_PERP,
                        symbol=pos.symbol,
                        side=close_side,
                        order_type=OrderType.MARKET,
                        quantity=reduce_qty,
                        price=None,
                        reference_price=pos.mark_price,
                        leverage=pos.leverage,
                        reduce_only=True,
                        stop_loss_price=final_sl,
                        strategy_code="lynx_guard",
                    )
                    red_verdict = self._shield.evaluate(
                        red_intent, policy=ctx.policy, account=ctx.account
                    )
                    if red_verdict.decision == RiskDecision.APPROVED:
                        plan.auto_reduce_qty = reduce_qty
                        plan.actions.append(
                            {
                                "action": "liquidation_auto_reduce",
                                "reduce_qty": str(reduce_qty),
                                "reduce_pct": str(matched.liq_auto_reduce_pct),
                            }
                        )
                    else:
                        plan.shield_rejected_reasons.append(
                            f"Reduce rejected: {red_verdict.reason}"
                        )

        return plan
