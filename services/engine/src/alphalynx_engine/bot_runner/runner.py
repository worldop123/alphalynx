"""BotRunner：事件驱动策略 -> Lynx Shield 一票否决审核 -> 执行路由全闭环调度器。"""

from dataclasses import dataclass
from decimal import Decimal

from alphalynx_shared.enums import RiskDecision
from alphalynx_shared.logging import bind_log_context, get_logger

from alphalynx_engine.exchange_adapters.base import ExchangeAdapter
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.execution.router import ExecutionResult, ExecutionRouter
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import (
    ChannelSequenceTracker,
    channel_for_bot,
    channel_for_user,
)
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    RestingOrderRef,
    RiskEvaluationResult,
    RiskPolicy,
)
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_engine.strategies.base import EventDrivenStrategy, StrategyContext

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class BotStepReport:
    """机器人单根 K 线处理结果汇总。"""

    intents_generated: int
    risk_evaluations: tuple[RiskEvaluationResult, ...]
    executions: tuple[ExecutionResult, ...]
    circuit_broken: bool


class BotRunner:
    """7x24 机器人核心循环执行器（保证风控不可绕过与全事件实时推送）。"""

    def __init__(
        self,
        *,
        strategy: EventDrivenStrategy,
        context: StrategyContext,
        policy: RiskPolicy,
        shield: LynxShield,
        router: ExecutionRouter,
        bus: RedisEventBus,
        seq_tracker: ChannelSequenceTracker,
        adapter: ExchangeAdapter | None = None,
    ) -> None:
        self._strategy = strategy
        self._ctx = context
        self._policy = policy
        self._shield = shield
        self._router = router
        self._bus = bus
        self._seq_tracker = seq_tracker
        self._adapter = adapter

    async def process_bar(
        self,
        bar: NormalizedKline,
        *,
        account: AccountRiskSnapshot,
        resting_orders: tuple[RestingOrderRef, ...] = (),
        shadow_bid: Decimal | None = None,
        shadow_ask: Decimal | None = None,
    ) -> BotStepReport:
        """处理一根 K 线：策略生成意图 -> Lynx Shield 审核 -> ExecutionRouter 下单 -> 实时推送。"""
        with bind_log_context(user_id=self._ctx.user_id, bot_id=self._ctx.bot_id):
            intents = self._strategy.on_bar(self._ctx, bar)
            evaluations: list[RiskEvaluationResult] = []
            executions: list[ExecutionResult] = []
            circuit_broken = False

            for intent in intents:
                res = self._shield.evaluate(
                    intent,
                    policy=self._policy,
                    account=account,
                    resting_orders=resting_orders,
                )
                evaluations.append(res)

                if not res.approved:
                    if res.decision == RiskDecision.CIRCUIT_BREAK:
                        circuit_broken = True
                    await self._bus.publish(
                        await self._seq_tracker.build_envelope(
                            channel=channel_for_user(self._ctx.user_id),
                            event_type="risk_event",
                            environment=self._ctx.environment,
                            event_ts_ms=bar.open_time_ms,
                            payload={
                                "bot_id": self._ctx.bot_id,
                                "decision": res.decision.value,
                                "rule_code": res.rule_code,
                                "reason": res.reason,
                            },
                        )
                    )
                    continue

                exec_res = await self._router.execute(
                    intent,
                    risk_token=res.token,
                    adapter=self._adapter,
                    shadow_bid=shadow_bid or bar.close,
                    shadow_ask=shadow_ask or bar.close,
                )
                executions.append(exec_res)
                await self._bus.publish(
                    await self._seq_tracker.build_envelope(
                        channel=channel_for_bot(self._ctx.bot_id),
                        event_type="bot_order_executed",
                        environment=self._ctx.environment,
                        event_ts_ms=bar.open_time_ms,
                        payload=exec_res,
                    )
                )

            return BotStepReport(
                intents_generated=len(intents),
                risk_evaluations=tuple(evaluations),
                executions=tuple(executions),
                circuit_broken=circuit_broken,
            )
