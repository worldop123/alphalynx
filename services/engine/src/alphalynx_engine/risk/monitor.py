"""持仓监控守护任务：持续监控强平价距离（接近时自动减仓）与熔断后自动动作执行。"""

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal
from typing import Any

from alphalynx_shared.enums import (
    AccountEnvironment,
    CircuitBreakerAction,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
    RiskEventSeverity,
)
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import HUNDRED, ZERO, quantize_decimal, utc_now

from alphalynx_engine.exchange_adapters.models import NormalizedPosition
from alphalynx_engine.risk.audit import PlatformRiskController, RiskAuditService
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    OrderIntent,
    PlatformRiskState,
    RiskApprovalToken,
    RiskEvaluationContext,
    RiskEvaluationResult,
    RiskPolicy,
)
from alphalynx_engine.risk.shield import LynxShield

logger = get_logger(__name__)

ReduceOrderCallback = Callable[
    [OrderIntent, RiskApprovalToken, dict[str, str]],
    Awaitable[Any],
]
PauseBotCallback = Callable[[str, str], Awaitable[None]]


@dataclass(slots=True)
class MonitoredBotPortfolio:
    """单个机器人或账户持仓守护任务巡检输入上下文。"""

    tenant_id: str
    user_id: str
    bot_id: str
    credential_id: str
    exchange: ExchangeId
    environment: AccountEnvironment
    market_type: MarketType
    policy: RiskPolicy
    account: AccountRiskSnapshot
    positions: list[NormalizedPosition] = field(default_factory=list)
    qty_step: Decimal = Decimal("0.0001")
    submit_reduce_order: ReduceOrderCallback | None = None
    pause_bot: PauseBotCallback | None = None


@dataclass(frozen=True, slots=True)
class MonitorActionRecord:
    """单次巡检触发的守护动作摘要。"""

    bot_id: str
    symbol: str | None
    action_type: str  # deleverage | circuit_break_stop_new | circuit_break_close_all | warning
    reason: str
    quantity: Decimal | None = None
    executed: bool = False


@dataclass(frozen=True, slots=True)
class MonitorCycleReport:
    """守护任务单轮巡检总结。"""

    checked_portfolios: int
    checked_positions: int
    actions: tuple[MonitorActionRecord, ...] = ()


class PositionRiskMonitor:
    """持仓强平价距离守护与熔断后自动动作执行器。"""

    def __init__(
        self,
        *,
        shield: LynxShield,
        audit_service: RiskAuditService | None = None,
        platform_controller: PlatformRiskController | None = None,
        warning_liq_distance_pct: Decimal = Decimal("12"),
        auto_deleverage_liq_distance_pct: Decimal = Decimal("8"),
        critical_liq_distance_pct: Decimal = Decimal("4"),
        deleverage_ratio: Decimal = Decimal("0.5"),
    ) -> None:
        self._shield = shield
        self._audit = audit_service
        self._platform = platform_controller
        self._warning_dist = warning_liq_distance_pct
        self._auto_deleverage_dist = auto_deleverage_liq_distance_pct
        self._critical_dist = critical_liq_distance_pct
        self._deleverage_ratio = deleverage_ratio

    @staticmethod
    def compute_liquidation_distance_pct(pos: NormalizedPosition) -> Decimal | None:
        """计算持仓标记价距离预估/交易所强平价的百分比。"""
        if pos.liquidation_price is None or pos.liquidation_price <= ZERO or pos.mark_price <= ZERO:
            return None
        return (abs(pos.mark_price - pos.liquidation_price) / pos.mark_price) * HUNDRED

    def _build_close_intent(
        self,
        portfolio: MonitoredBotPortfolio,
        pos: NormalizedPosition,
        qty: Decimal,
        *,
        reason_tag: str,
    ) -> OrderIntent:
        close_side = OrderSide.SELL if pos.side == OrderSide.BUY else OrderSide.BUY
        return OrderIntent(
            intent_id=f"guard-{reason_tag}-{uuid.uuid4().hex[:12]}",
            tenant_id=portfolio.tenant_id,
            user_id=portfolio.user_id,
            bot_id=portfolio.bot_id,
            credential_id=portfolio.credential_id,
            exchange=portfolio.exchange,
            environment=portfolio.environment,
            market_type=portfolio.market_type,
            symbol=pos.symbol,
            side=close_side,
            order_type=OrderType.MARKET,
            quantity=qty,
            price=None,
            reference_price=pos.mark_price,
            leverage=max(Decimal("1"), pos.leverage),
            reduce_only=True,
            strategy_code="lynx_guard_daemon",
        )

    async def _dispatch_reduce_intent(
        self,
        portfolio: MonitoredBotPortfolio,
        intent: OrderIntent,
        *,
        platform_state: PlatformRiskState,
    ) -> bool:
        ctx = RiskEvaluationContext(platform=platform_state)
        res = self._shield.evaluate(
            intent,
            policy=portfolio.policy,
            account=portfolio.account,
            context=ctx,
        )
        if self._audit is not None:
            await self._audit.record_decision(intent, res)
        if not res.approved or res.token is None:
            return False
        effective = res.adjusted_intent or intent
        if portfolio.submit_reduce_order is not None:
            await portfolio.submit_reduce_order(effective, res.token, res.stp_params)
            return True
        return False

    async def _record_non_order_risk_event(
        self,
        portfolio: MonitoredBotPortfolio,
        *,
        rule_code: str,
        decision: RiskDecision,
        severity: RiskEventSeverity,
        reason: str,
        symbol: str | None = None,
    ) -> None:
        if self._audit is None:
            return
        synthetic_intent = OrderIntent(
            intent_id=f"monitor-{uuid.uuid4().hex[:12]}",
            tenant_id=portfolio.tenant_id,
            user_id=portfolio.user_id,
            bot_id=portfolio.bot_id,
            credential_id=portfolio.credential_id,
            exchange=portfolio.exchange,
            environment=portfolio.environment,
            market_type=portfolio.market_type,
            symbol=symbol or "*",
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=ZERO,
            price=None,
            reference_price=Decimal("1"),
            reduce_only=True,
            strategy_code="lynx_guard_daemon",
        )
        synthetic_res = RiskEvaluationResult(
            decision=decision,
            rule_code=rule_code,
            severity=severity,
            reason=reason,
            circuit_break_action=portfolio.policy.circuit_breaker_action,
        )
        await self._audit.record_decision(synthetic_intent, synthetic_res)

    async def check_portfolio(
        self,
        portfolio: MonitoredBotPortfolio,
        *,
        platform_state: PlatformRiskState | None = None,
    ) -> list[MonitorActionRecord]:
        """巡检单个持仓组合：处理账户/平台熔断动作以及接近强平价时的自动减仓。"""
        plat = platform_state or (
            self._platform.snapshot() if self._platform is not None else PlatformRiskState()
        )
        actions: list[MonitorActionRecord] = []

        # 1. 检测是否触发熔断（日亏损 / 总回撤 / 极端行情）
        cb_reason: str | None = None
        cb_code = ""
        if portfolio.account.daily_loss_pct >= portfolio.policy.daily_loss_limit_pct:
            cb_code = "DAILY_LOSS_CIRCUIT_BREAKER"
            cb_reason = (
                f"日亏损 {portfolio.account.daily_loss_pct:.2f}% "
                f"触发熔断线 {portfolio.policy.daily_loss_limit_pct:.2f}%"
            )
        elif portfolio.account.total_drawdown_pct >= portfolio.policy.max_drawdown_limit_pct:
            cb_code = "MAX_DRAWDOWN_CIRCUIT_BREAKER"
            cb_reason = (
                f"总回撤 {portfolio.account.total_drawdown_pct:.2f}% "
                f"触发熔断线 {portfolio.policy.max_drawdown_limit_pct:.2f}%"
            )
        elif (
            plat.extreme_market_threshold_pct > ZERO
            and abs(plat.btc_5m_change_pct) >= plat.extreme_market_threshold_pct
        ):
            cb_code = "PLATFORM_EXTREME_MARKET_CIRCUIT_BREAK"
            cb_reason = f"平台极端行情波动 {plat.btc_5m_change_pct:+.2f}% 触发熔断"

        if cb_reason is not None:
            if portfolio.pause_bot is not None:
                await portfolio.pause_bot(portfolio.bot_id, cb_reason)

            if portfolio.policy.circuit_breaker_action == CircuitBreakerAction.CLOSE_ALL:
                for pos in portfolio.positions:
                    if pos.quantity <= ZERO:
                        continue
                    intent = self._build_close_intent(
                        portfolio, pos, pos.quantity, reason_tag="cb-close-all"
                    )
                    ok = await self._dispatch_reduce_intent(portfolio, intent, platform_state=plat)
                    actions.append(
                        MonitorActionRecord(
                            bot_id=portfolio.bot_id,
                            symbol=pos.symbol,
                            action_type="circuit_break_close_all",
                            reason=f"{cb_reason}，按配置平掉全部仓位",
                            quantity=pos.quantity,
                            executed=ok,
                        )
                    )
                await self._record_non_order_risk_event(
                    portfolio,
                    rule_code=cb_code,
                    decision=RiskDecision.CIRCUIT_BREAK,
                    severity=RiskEventSeverity.CRITICAL,
                    reason=f"{cb_reason}（已执行平掉全部仓位）",
                )
            else:
                await self._record_non_order_risk_event(
                    portfolio,
                    rule_code=cb_code,
                    decision=RiskDecision.CIRCUIT_BREAK,
                    severity=RiskEventSeverity.CRITICAL,
                    reason=f"{cb_reason}（已执行仅停止开新仓）",
                )
                actions.append(
                    MonitorActionRecord(
                        bot_id=portfolio.bot_id,
                        symbol=None,
                        action_type="circuit_break_stop_new",
                        reason=f"{cb_reason}，执行只停止开仓",
                        executed=True,
                    )
                )
            return actions

        # 2. 持续监控各持仓强平价距离，接近时自动减仓
        for pos in portfolio.positions:
            if pos.quantity <= ZERO:
                continue
            dist_pct = self.compute_liquidation_distance_pct(pos)
            if dist_pct is None:
                continue

            if dist_pct <= self._auto_deleverage_dist:
                ratio = Decimal("1") if dist_pct <= self._critical_dist else self._deleverage_ratio
                raw_qty = (pos.quantity * ratio).quantize(
                    Decimal("0.00000001"), rounding=ROUND_DOWN
                )
                reduce_qty = quantize_decimal(raw_qty, portfolio.qty_step)
                if reduce_qty <= ZERO:
                    reduce_qty = pos.quantity
                intent = self._build_close_intent(
                    portfolio, pos, reduce_qty, reason_tag="auto-deleverage"
                )
                ok = await self._dispatch_reduce_intent(portfolio, intent, platform_state=plat)
                actions.append(
                    MonitorActionRecord(
                        bot_id=portfolio.bot_id,
                        symbol=pos.symbol,
                        action_type="deleverage",
                        reason=(
                            f"{pos.symbol} 强平距离仅 {dist_pct:.2f}% "
                            f"(<= {self._auto_deleverage_dist}%)，触发自动减仓 {reduce_qty}"
                        ),
                        quantity=reduce_qty,
                        executed=ok,
                    )
                )
            elif dist_pct <= self._warning_dist:
                warn_reason = (
                    f"{pos.symbol} 强平距离 {dist_pct:.2f}% 进入预警区 (<= {self._warning_dist}%)"
                )
                await self._record_non_order_risk_event(
                    portfolio,
                    rule_code="LIQUIDATION_PROXIMITY_WARNING",
                    decision=RiskDecision.APPROVED,
                    severity=RiskEventSeverity.WARNING,
                    reason=warn_reason,
                    symbol=pos.symbol,
                )
                actions.append(
                    MonitorActionRecord(
                        bot_id=portfolio.bot_id,
                        symbol=pos.symbol,
                        action_type="warning",
                        reason=warn_reason,
                        executed=True,
                    )
                )

        return actions

    async def run_once(self, portfolios: list[MonitoredBotPortfolio]) -> MonitorCycleReport:
        """执行单轮全量持仓与熔断巡检。"""
        if self._platform is not None:
            plat = await self._platform.refresh()
        else:
            plat = PlatformRiskState()

        all_actions: list[MonitorActionRecord] = []
        pos_count = 0
        for p in portfolios:
            pos_count += len(p.positions)
            all_actions.extend(await self.check_portfolio(p, platform_state=plat))

        return MonitorCycleReport(
            checked_portfolios=len(portfolios),
            checked_positions=pos_count,
            actions=tuple(all_actions),
        )

    async def run_forever(
        self,
        portfolios_provider: Callable[[], Awaitable[list[MonitoredBotPortfolio]]],
        *,
        interval_seconds: float = 5.0,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """后台持仓监控守护循环（持续监控强平距离并自动减仓/触发熔断动作）。"""
        stopper = stop_event or asyncio.Event()
        while not stopper.is_set():
            try:
                portfolios = await portfolios_provider()
                await self.run_once(portfolios)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "position_risk_monitor_cycle_failed",
                    error_type=type(exc).__name__,
                    at=utc_now().isoformat(),
                )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stopper.wait(), timeout=interval_seconds)
