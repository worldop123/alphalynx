"""Lynx Council AI 多专家委员会（并发会诊 + 强制经由 Lynx Shield 一票否决审核）。"""

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import AccountEnvironment, RiskDecision
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import to_utc_ms, utc_now

from alphalynx_engine.ai.client import DeepSeekClient, LLMClientProtocol
from alphalynx_engine.radar.models import RadarOpportunityReport
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker, channel_for_user
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    OrderIntent,
    RiskApprovalToken,
    RiskPolicy,
)
from alphalynx_engine.risk.shield import LynxShield

logger = get_logger(__name__)

EXPERT_SPECS: tuple[tuple[str, str, str], ...] = (
    ("technical_analyst", "技术面专家", "聚焦趋势结构、EMA/RSI 动量与支撑阻力位"),
    ("derivatives_flow", "衍生品资金流专家", "聚焦资金费率、盘口失衡、持仓量与强平风险"),
    ("macro_volatility", "波动率与宏观专家", "聚焦市场波动体制、流动性深度与相关性"),
    ("risk_skeptic", "风控质疑官", "专门挑刺潜在黑天鹅、假突破与止损失效场景"),
)


@dataclass(frozen=True, slots=True)
class ExpertOpinion:
    """单个 AI 专家视角分析结果。"""

    expert_role: str
    title_zh: str
    stance: str  # bullish | bearish | neutral
    confidence: int  # 0-100
    rationale: str


@dataclass(frozen=True, slots=True)
class CouncilDecision:
    """Lynx Council 多专家委员会综合决议（附带 Lynx Shield 风控审核结果）。"""

    decision_id: str
    symbol: str
    consensus_stance: str
    consensus_confidence: int
    recommended_strategy: str
    summary_zh: str
    experts: tuple[ExpertOpinion, ...] = field(default_factory=tuple)
    shield_decision: RiskDecision = RiskDecision.APPROVED
    shield_rule_code: str = "ADVISORY_ONLY"
    shield_reason: str = "仅提供决策辅助，实际下单必须经过 Lynx Shield 硬风控"
    approved_token: RiskApprovalToken | None = None
    created_at_ms: int = 0


class LynxCouncilService:
    """多专家并发会诊引擎：所有 AI 建议必须接受 Lynx Shield 硬编码风控审核。"""

    def __init__(
        self,
        *,
        llm_client: LLMClientProtocol | None = None,
        shield: LynxShield | None = None,
    ) -> None:
        self._llm = llm_client
        self._shield = shield

    async def _query_single_expert(
        self,
        *,
        role_code: str,
        title_zh: str,
        focus_desc: str,
        opportunity: RadarOpportunityReport,
    ) -> ExpertOpinion:
        if self._llm is None or (
            isinstance(self._llm, DeepSeekClient) and not self._llm.is_configured
        ):
            return self._heuristic_opinion(role_code, title_zh, opportunity)

        sys_prompt = (
            f"你是 AlphaLynx · 灵犀平台的 {title_zh}（{focus_desc}）。"
            '请以严格 JSON 输出：{"stance":"bullish|bearish|neutral",'
            '"confidence":0-100整数,"rationale":"简洁中文分析"}。'
            "禁止给出绕过风控的建议。"
        )
        user_prompt = (
            f"标的: {opportunity.symbol}, 交易所: {opportunity.exchange.value}, "
            f"机会类型: {opportunity.opportunity_type.value}, 雷达评分: {opportunity.score}, "
            f"因子: { {k: str(v) for k, v in opportunity.factors.items()} }"
        )
        try:
            raw = await self._llm.complete(system_prompt=sys_prompt, user_prompt=user_prompt)
            parsed: dict[str, Any] = json.loads(raw)
            stance = str(parsed.get("stance", "neutral")).lower()
            if stance not in ("bullish", "bearish", "neutral"):
                stance = "neutral"
            conf = max(0, min(100, int(parsed.get("confidence", 55))))
            rationale = str(parsed.get("rationale", "")).strip() or "维持中性观察"
            return ExpertOpinion(
                expert_role=role_code,
                title_zh=title_zh,
                stance=stance,
                confidence=conf,
                rationale=rationale,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "lynx_council_expert_fallback",
                expert=role_code,
                error_type=type(exc).__name__,
            )
            return self._heuristic_opinion(role_code, title_zh, opportunity)

    @staticmethod
    def _heuristic_opinion(
        role_code: str,
        title_zh: str,
        opp: RadarOpportunityReport,
    ) -> ExpertOpinion:
        """离线/降级时的确定性量化专家基线分析。"""
        score = opp.score
        if role_code == "risk_skeptic":
            stance = "neutral" if score < Decimal("75") else "bullish"
            conf = 62 if score < Decimal("75") else 70
            rationale = "需严格执行单笔止损并防范极端插针回撤。"
        elif score >= Decimal("65"):
            stance = "bullish"
            conf = int(min(Decimal("88"), score))
            rationale = f"{opp.opportunity_type.value} 因子共振显著，建议按风控上限分批介入。"
        elif score >= Decimal("45"):
            stance = "neutral"
            conf = int(score)
            rationale = "信号处于观察区间，建议先用模拟盘或小仓位回测验证。"
        else:
            stance = "bearish"
            conf = 58
            rationale = "因子动能偏弱，暂不建议追单。"
        return ExpertOpinion(
            expert_role=role_code,
            title_zh=title_zh,
            stance=stance,
            confidence=conf,
            rationale=rationale,
        )

    async def deliberate(
        self,
        *,
        opportunity: RadarOpportunityReport,
        proposed_intent: OrderIntent | None = None,
        policy: RiskPolicy | None = None,
        account: AccountRiskSnapshot | None = None,
        user_id: str | None = None,
        environment: AccountEnvironment = AccountEnvironment.DEMO,
        bus: RedisEventBus | None = None,
        seq_tracker: ChannelSequenceTracker | None = None,
    ) -> CouncilDecision:
        """并发组织 4 位专家会诊，并强制将任何潜在下单意图提交 Lynx Shield 终审。"""
        opinions = await asyncio.gather(
            *(
                self._query_single_expert(
                    role_code=code,
                    title_zh=title,
                    focus_desc=desc,
                    opportunity=opportunity,
                )
                for code, title, desc in EXPERT_SPECS
            )
        )

        bullish_votes = sum(1 for o in opinions if o.stance == "bullish")
        bearish_votes = sum(1 for o in opinions if o.stance == "bearish")
        if bullish_votes > bearish_votes:
            consensus_stance = "bullish"
        elif bearish_votes > bullish_votes:
            consensus_stance = "bearish"
        else:
            consensus_stance = "neutral"

        avg_conf = round(sum(o.confidence for o in opinions) / len(opinions))
        rec_strategy = (
            "mean_reversion_rsi"
            if opportunity.opportunity_type.value == "mean_reversion"
            else ("grid_neutral" if consensus_stance == "neutral" else "trend_ema")
        )

        # 铁律：AI 若给出交易意图，必须经由硬编码 Lynx Shield 审核，风控拥有一票否决权
        shield_decision = RiskDecision.APPROVED
        shield_rule = "ADVISORY_ONLY"
        shield_reason = "分析辅助决议，尚未绑定具体下单意图"
        approved_token: RiskApprovalToken | None = None

        if proposed_intent is not None:
            if self._shield is None or policy is None or account is None:
                shield_decision = RiskDecision.REJECTED
                shield_rule = "SHIELD_CONTEXT_MISSING"
                shield_reason = "缺少 Lynx Shield 风控上下文，严禁 AI 直接放行下单"
            else:
                eval_res = await self._shield.evaluate_and_audit(
                    proposed_intent, policy=policy, account=account
                )
                shield_decision = eval_res.decision
                shield_rule = eval_res.rule_code
                shield_reason = eval_res.reason
                approved_token = eval_res.token

        summary_zh = (
            f"Lynx Council 针对 {opportunity.symbol} 达成 {consensus_stance} 共识"
            f"（置信度 {avg_conf}%），建议策略 {rec_strategy}；"
            f"Lynx Shield 审核状态：{shield_decision.value}（{shield_reason}）。"
        )
        decision = CouncilDecision(
            decision_id=uuid.uuid4().hex,
            symbol=opportunity.symbol,
            consensus_stance=consensus_stance,
            consensus_confidence=avg_conf,
            recommended_strategy=rec_strategy,
            summary_zh=summary_zh,
            experts=tuple(opinions),
            shield_decision=shield_decision,
            shield_rule_code=shield_rule,
            shield_reason=shield_reason,
            approved_token=approved_token,
            created_at_ms=to_utc_ms(utc_now()),
        )

        if bus is not None and seq_tracker is not None and user_id is not None:
            await bus.publish(
                await seq_tracker.build_envelope(
                    channel=channel_for_user(user_id),
                    event_type="council_decision",
                    environment=environment,
                    event_ts_ms=decision.created_at_ms,
                    payload=decision,
                )
            )
        return decision
