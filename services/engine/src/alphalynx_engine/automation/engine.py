"""IF -> THEN 条件自动化引擎：组合条件树求值、冷却防抖、宏观倒计时与风控审核。"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import AutomationRule, MacroEvent
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
)
from alphalynx_shared.types import ZERO, utc_now

from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield

AUTOMATION_TEMPLATES: list[dict[str, Any]] = [
    {
        "code": "btc_drop_pause_longs",
        "name": "BTC 跌破关键位暂停所有做多机器人",
        "description": (
            "当 BTC 最新价低于阈值或 1h 急跌超过 3% 时，"
            "自动暂停所有运行中的做多机器人并告警。"
        ),
        "condition_tree": {
            "op": "OR",
            "rules": [
                {"metric": "price", "symbol": "BTC/USDT:USDT", "cmp": "<", "value": "88000"},
                {"metric": "change_pct", "symbol": "BTC/USDT:USDT", "cmp": "<=", "value": "-3.0"},
            ],
        },
        "action_type": "pause_long_bots",
        "action_params": {"notify": True},
        "cooldown_seconds": 600,
    },
    {
        "code": "fomc_pre_30m_steady_mode",
        "name": "FOMC 前 30 分钟所有机器人降为稳健模式",
        "description": (
            "检测到 FOMC 宏观事件倒计时 <= 30 分钟，"
            "将高杠杆机器人自动降级为 steady 模式。"
        ),
        "condition_tree": {
            "op": "AND",
            "rules": [
                {"metric": "macro_countdown_min", "event_code": "FOMC", "cmp": "<=", "value": "30"},
                {"metric": "macro_countdown_min", "event_code": "FOMC", "cmp": ">=", "value": "0"},
            ],
        },
        "action_type": "switch_trading_mode",
        "action_params": {"target_mode": "steady"},
        "cooldown_seconds": 3600,
    },
    {
        "code": "high_funding_ai_council",
        "name": "高资金费率与雷达高分共振触发 AI 分析",
        "description": "当机会雷达分 >= 80 且资金费率绝对值大于 0.05% 时，自动触发多专家 AI 决议。",
        "condition_tree": {
            "op": "AND",
            "rules": [
                {"metric": "radar_score", "cmp": ">=", "value": "80"},
                {"metric": "funding_rate", "cmp": ">=", "value": "0.0005"},
            ],
        },
        "action_type": "trigger_ai_analysis",
        "action_params": {"symbol": "BTC/USDT:USDT", "timeframe": "1h"},
        "cooldown_seconds": 900,
    },
    {
        "code": "account_dd_reduce_positions",
        "name": "账户回撤触警自动减仓 50%",
        "description": "当账户总回撤超过 8% 时触发 LynxShield 审核后的减仓保护并推送通知。",
        "condition_tree": {
            "op": "AND",
            "rules": [
                {"metric": "drawdown_pct", "cmp": ">=", "value": "8.0"},
            ],
        },
        "action_type": "reduce_position",
        "action_params": {"reduce_pct": "50"},
        "cooldown_seconds": 1800,
    },
]


@dataclass(slots=True)
class AutomationEvalSnapshot:
    """实时市场/雷达/账户/机器人/宏观事件快照，用于增量规则匹配。"""

    prices: dict[str, Decimal] = field(default_factory=dict)
    change_pcts: dict[str, Decimal] = field(default_factory=dict)
    indicators: dict[str, Decimal] = field(default_factory=dict)
    funding_rates: dict[str, Decimal] = field(default_factory=dict)
    oi_change_pcts: dict[str, Decimal] = field(default_factory=dict)
    radar_score: Decimal = ZERO
    radar_type: str = ""
    account_equity_usdt: Decimal = Decimal("10000")
    drawdown_pct: Decimal = ZERO
    bot_pnl_usdt: Decimal = ZERO
    macro_countdown_min: dict[str, Decimal] = field(default_factory=dict)
    cron_matches: set[str] = field(default_factory=set)
    now_utc: datetime = field(default_factory=utc_now)


@dataclass(slots=True)
class AutomationEvaluationOutcome:
    """单条规则评估及执行结果（含冷却与风控结论）。"""

    rule_id: str
    rule_name: str
    matched: bool
    skipped_cooldown: bool
    status: str  # triggered | not_matched | skipped_cooldown | rejected_by_risk
    risk_decision: str = "not_required"
    action_type: str = ""
    action_result: dict[str, Any] = field(default_factory=dict)


def compute_macro_countdown_minutes(
    events: list[MacroEvent], *, now: datetime | None = None
) -> dict[str, Decimal]:
    """计算未来最近的 CPI / FOMC / NFP 等宏观事件倒计时（分钟）。"""
    ref = now or utc_now()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=UTC)
    result: dict[str, Decimal] = {}
    for ev in events:
        if not ev.is_active:
            continue
        ev_t = ev.event_time_utc
        if ev_t.tzinfo is None:
            ev_t = ev_t.replace(tzinfo=UTC)
        diff_min = Decimal(str(round((ev_t - ref).total_seconds() / 60.0, 2)))
        if diff_min < Decimal("-15"):
            continue
        code = ev.code.strip().upper()
        if code not in result or diff_min < result[code]:
            result[code] = diff_min
    return result


def _compare_decimal(left: Decimal, cmp_op: str, right: Decimal) -> bool:
    if cmp_op == ">":
        return left > right
    if cmp_op == ">=":
        return left >= right
    if cmp_op == "<":
        return left < right
    if cmp_op == "<=":
        return left <= right
    if cmp_op == "==":
        return left == right
    if cmp_op == "!=":
        return left != right
    return False


class ConditionAutomationEngine:
    """IF -> THEN 规则树求值与动作调度器。"""

    def __init__(self, *, shield: LynxShield) -> None:
        self._shield = shield

    def evaluate_leaf(self, leaf: dict[str, Any], snap: AutomationEvalSnapshot) -> bool:
        metric = str(leaf.get("metric") or "").strip().lower()
        cmp_op = str(leaf.get("cmp") or ">=").strip()
        sym = str(leaf.get("symbol") or "BTC/USDT:USDT").strip()

        if metric == "radar_type":
            expected = str(leaf.get("value") or "").strip().lower()
            actual = snap.radar_type.strip().lower()
            return actual != expected if cmp_op == "!=" else actual == expected

        if metric == "cron":
            expr = str(leaf.get("value") or "").strip()
            return expr in snap.cron_matches

        target_val = Decimal(str(leaf.get("value") or "0"))
        actual_val: Decimal | None = None
        if metric == "price":
            actual_val = snap.prices.get(sym)
        elif metric == "change_pct":
            actual_val = snap.change_pcts.get(sym)
        elif metric == "indicator":
            ind_key = str(leaf.get("indicator_key") or "rsi14")
            actual_val = snap.indicators.get(ind_key)
        elif metric == "funding_rate":
            actual_val = snap.funding_rates.get(sym)
        elif metric == "oi_change_pct":
            actual_val = snap.oi_change_pcts.get(sym)
        elif metric == "radar_score":
            actual_val = snap.radar_score
        elif metric == "account_equity":
            actual_val = snap.account_equity_usdt
        elif metric == "drawdown_pct":
            actual_val = snap.drawdown_pct
        elif metric == "bot_pnl":
            actual_val = snap.bot_pnl_usdt
        elif metric in {"macro_countdown_min", "macro_countdown_minutes"}:
            code = str(leaf.get("event_code") or "FOMC").strip().upper()
            actual_val = snap.macro_countdown_min.get(code)

        if actual_val is None:
            return False
        return _compare_decimal(actual_val, cmp_op, target_val)

    def evaluate_tree(self, tree: dict[str, Any], snap: AutomationEvalSnapshot) -> bool:
        if "op" in tree and "rules" in tree:
            op = str(tree["op"]).strip().upper()
            children = tree.get("rules") or []
            if not children:
                return False
            results = [self.evaluate_tree(child, snap) for child in children]
            if op == "AND":
                return all(results)
            if op == "OR":
                return any(results)
            if op == "NOT":
                return not results[0]
            return False
        return self.evaluate_leaf(tree, snap)

    def evaluate_rule(
        self,
        rule: AutomationRule,
        snap: AutomationEvalSnapshot,
        *,
        tenant_id: str,
        user_id: str,
        policy: RiskPolicy,
        account: AccountRiskSnapshot,
    ) -> AutomationEvaluationOutcome:
        """评估单条自动化规则：匹配条件树 -> 冷却校验 -> 风控审查（若涉及交易）-> 返回结果。"""
        matched = self.evaluate_tree(rule.condition_tree_json, snap)
        if not matched:
            return AutomationEvaluationOutcome(
                rule_id=str(rule.id),
                rule_name=rule.name,
                matched=False,
                skipped_cooldown=False,
                status="not_matched",
                action_type=rule.action_type,
            )

        if rule.last_triggered_at is not None:
            last_t = rule.last_triggered_at
            if last_t.tzinfo is None:
                last_t = last_t.replace(tzinfo=UTC)
            now_t = snap.now_utc if snap.now_utc.tzinfo else snap.now_utc.replace(tzinfo=UTC)
            if last_t + timedelta(seconds=rule.cooldown_seconds) > now_t:
                return AutomationEvaluationOutcome(
                    rule_id=str(rule.id),
                    rule_name=rule.name,
                    matched=True,
                    skipped_cooldown=True,
                    status="skipped_cooldown",
                    action_type=rule.action_type,
                )

        # 涉及平仓/减仓等交易动作强制经由 LynxShield 审核
        trading_actions = {"close_position", "reduce_position"}
        if rule.action_type in trading_actions:
            sym = str(rule.action_params_json.get("symbol") or "BTC/USDT:USDT")
            ref_px = snap.prices.get(sym, Decimal("95000"))
            qty = Decimal(str(rule.action_params_json.get("quantity") or "0.02"))
            side = OrderSide(str(rule.action_params_json.get("close_side") or "sell").lower())
            intent = OrderIntent(
                intent_id=f"auto-{uuid.uuid4().hex[:10]}",
                tenant_id=tenant_id,
                user_id=user_id,
                bot_id=f"automation:{rule.id}",
                credential_id=str(rule.action_params_json.get("credential_id") or "default"),
                exchange=ExchangeId(str(rule.action_params_json.get("exchange") or "okx")),
                environment=AccountEnvironment.DEMO,
                market_type=MarketType.LINEAR_PERP,
                symbol=sym,
                side=side,
                order_type=OrderType.MARKET,
                quantity=qty,
                price=None,
                reference_price=ref_px,
                leverage=Decimal("1"),
                reduce_only=True,
                stop_loss_price=ref_px * Decimal("0.98"),
                strategy_code="automation_engine",
            )
            verdict = self._shield.evaluate(intent, policy=policy, account=account)
            if verdict.decision != RiskDecision.APPROVED:
                return AutomationEvaluationOutcome(
                    rule_id=str(rule.id),
                    rule_name=rule.name,
                    matched=True,
                    skipped_cooldown=False,
                    status="rejected_by_risk",
                    risk_decision=verdict.decision.value,
                    action_type=rule.action_type,
                    action_result={"reason": verdict.reason, "rule_code": verdict.rule_code},
                )
            return AutomationEvaluationOutcome(
                rule_id=str(rule.id),
                rule_name=rule.name,
                matched=True,
                skipped_cooldown=False,
                status="triggered",
                risk_decision=verdict.decision.value,
                action_type=rule.action_type,
                action_result={
                    "approved_qty": str(qty),
                    "symbol": sym,
                    "params": dict(rule.action_params_json),
                },
            )

        return AutomationEvaluationOutcome(
            rule_id=str(rule.id),
            rule_name=rule.name,
            matched=True,
            skipped_cooldown=False,
            status="triggered",
            risk_decision="not_required",
            action_type=rule.action_type,
            action_result={"executed": True, "params": dict(rule.action_params_json)},
        )
