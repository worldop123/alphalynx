"""Lynx Council 2.0 多专家 AI 编排引擎（Prompt 版本化、严格 JSON、缓存限额与审计）。"""

import asyncio
import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.db.models import AiCallRecord, AiDecisionRecord, AiPromptTemplate
from alphalynx_shared.enums import MarketRegime, RiskDecision
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import ONE, ZERO, to_utc_ms, utc_now
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_engine.ai.client import (
    LLMClientProtocol,
    LLMCompletionResult,
    OpenAICompatibleLLMClient,
)
from alphalynx_engine.ai.context_builder import StructuredMarketSummary
from alphalynx_engine.ai.master_playbook import CORE_MASTERS_WISDOM
from alphalynx_engine.core.events import AISignalEvent
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield

logger = get_logger(__name__)

EXPERT_ROLES: tuple[str, ...] = (
    "technical_analyst",
    "sentiment_news_analyst",
    "capital_flow_analyst",
    "market_regime_classifier",
    "chief_decision_officer",
)

DEFAULT_PROMPT_TEMPLATES: dict[str, tuple[str, str]] = {
    "technical_analyst": (
        "技术分析师：多周期趋势与支撑阻力研判",
        (
            "你是 AlphaLynx 技术分析师。基于结构化多周期趋势、技术指标与支撑阻力位，"
            '严格只输出 JSON：{"stance":"bullish|bearish|neutral",'
            '"confidence":0.0-1.0,"rationale":"技术面结论"}。'
        ),
    ),
    "sentiment_news_analyst": (
        "情绪/新闻分析师：新闻快讯与恐惧贪婪指数研判",
        (
            "你是 AlphaLynx 情绪/新闻分析师。基于恐惧贪婪指数与加密新闻摘要，"
            '严格只输出 JSON：{"stance":"bullish|bearish|neutral",'
            '"confidence":0.0-1.0,"rationale":"情绪面结论"}。'
        ),
    ),
    "capital_flow_analyst": (
        "资金流分析师：资金费率、持仓量、多空比与爆仓研判",
        (
            "你是 AlphaLynx 资金流分析师。基于资金费率、OI 变化、多空比与爆仓数据，"
            '严格只输出 JSON：{"stance":"bullish|bearish|neutral",'
            '"confidence":0.0-1.0,"rationale":"资金流结论"}。'
        ),
    ),
    "market_regime_classifier": (
        "市场状态识别器：输出五态标准体制分类",
        (
            "你是 AlphaLynx 市场状态识别器。严格只输出 JSON："
            '{"regime":"trend_up|trend_down|range|high_vol|low_vol",'
            '"confidence":0.0-1.0,"rationale":"体制判断依据"}。'
        ),
    ),
    "chief_decision_officer": (
        "首席决策官（deepseek-reasoner）：汇总四位专家意见输出最终 JSON 建议",
        (
            "你是 AlphaLynx 首席决策官。"
            f"{CORE_MASTERS_WISDOM}"
            "综合四位专家观点并按现货/合约/期权市场属性严格决策，只输出合法 JSON："
            '{"action":"open_long|open_short|close|hold|adjust",'
            '"symbol":"交易对","confidence":0.0-1.0,"size_pct":0-100,'
            '"stop_loss":数值或null,"take_profit":数值或null,'
            '"timeframe":"周期","reasoning":"核心决策理由","risks":["主要风险"]}。'
            "所有下单均须经过硬编码风控一票否决。"
        ),
    ),
}

DEFAULT_DAILY_AI_QUOTA: dict[str, int] = {
    "free": 10,
    "pro": 120,
    "elite": 600,
    "team": 5000,
}


class AiTradeDecision(BaseModel):
    """首席决策官严格 Pydantic JSON 输出 Schema。"""

    action: Literal["open_long", "open_short", "close", "hold", "adjust"]
    symbol: str
    confidence: Decimal = Field(ge=ZERO, le=ONE)
    size_pct: Decimal = Field(default=ZERO, ge=ZERO, le=Decimal("100"))
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    timeframe: str = "1h"
    reasoning: str = ""
    risks: list[str] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AnalystReport:
    """单个专家 Agent 推理输出（携带 Prompt 版本号与耗时）。"""

    agent_role: str
    prompt_version: str
    stance: str
    confidence: Decimal
    rationale: str
    regime: str | None = None


@dataclass(frozen=True, slots=True)
class OrchestratedDecisionResult:
    """多专家完整决议结果（含信号转换、风控裁决、缓存与降级状态）。"""

    decision_id: str
    symbol: str
    timeframe: str
    regime: MarketRegime
    decision: AiTradeDecision
    signal_event: AISignalEvent | None
    signal_ignored_low_confidence: bool
    experts: tuple[AnalystReport, ...]
    prompt_versions: dict[str, str]
    risk_decision: RiskDecision
    risk_reason: str
    cache_hit: bool = False
    fallback_triggered: bool = False
    fallback_reason: str = ""
    total_tokens: int = 0
    total_cost_usd: Decimal = ZERO
    summary_hash: str = ""


def _strip_json_fences(raw: str) -> str:
    txt = raw.strip()
    if txt.startswith("```"):
        lines = txt.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        txt = "\n".join(lines).strip()
    return txt


class PromptTemplateRegistry:
    """数据库可版本化 Prompt 模板加载器（缺省自动幂等初始化 v1）。"""

    @staticmethod
    async def ensure_defaults_seeded(session: AsyncSession) -> None:
        existing_roles = set(
            (
                await session.scalars(
                    select(AiPromptTemplate.agent_role).where(AiPromptTemplate.is_active.is_(True))
                )
            ).all()
        )
        added = False
        for role, (desc, prompt) in DEFAULT_PROMPT_TEMPLATES.items():
            if role not in existing_roles:
                session.add(
                    AiPromptTemplate(
                        agent_role=role,
                        version="v1",
                        system_prompt=prompt,
                        description=desc,
                        is_active=True,
                    )
                )
                added = True
        if added:
            await session.flush()

    @staticmethod
    async def load_active_prompts(
        session: AsyncSession | None,
    ) -> dict[str, tuple[str, str]]:
        """返回 {agent_role: (version, system_prompt)}。"""
        if session is None:
            return {
                role: ("v1", prompt) for role, (_desc, prompt) in DEFAULT_PROMPT_TEMPLATES.items()
            }
        await PromptTemplateRegistry.ensure_defaults_seeded(session)
        rows = (
            await session.scalars(
                select(AiPromptTemplate).where(AiPromptTemplate.is_active.is_(True))
            )
        ).all()
        resolved = {
            role: ("v1", prompt) for role, (_desc, prompt) in DEFAULT_PROMPT_TEMPLATES.items()
        }
        for r in rows:
            resolved[r.agent_role] = (r.version, r.system_prompt)
        return resolved


@dataclass(slots=True)
class _DecisionCacheItem:
    result: OrchestratedDecisionResult
    expires_at_ms: int


class AiDecisionOrchestrator:
    """五专家并发分析 + 首席 reasoner 决断 + 缓存/限额 + Lynx Shield + 降级与决策入库。"""

    def __init__(
        self,
        *,
        llm_client: LLMClientProtocol | None = None,
        shield: LynxShield | None = None,
        confidence_threshold: Decimal = Decimal("0.60"),
        cache_ttl_seconds: int = 300,
        daily_quotas: dict[str, int] | None = None,
    ) -> None:
        self._llm = llm_client
        self._shield = shield
        self._confidence_threshold = confidence_threshold
        self._cache_ttl_ms = max(0, cache_ttl_seconds * 1000)
        self._quotas = dict(daily_quotas or DEFAULT_DAILY_AI_QUOTA)
        self._cache: dict[tuple[str, str, str], _DecisionCacheItem] = {}
        self._mem_daily_usage: dict[tuple[str, str], int] = {}

    def _is_llm_ready(self) -> bool:
        if self._llm is None:
            return False
        if isinstance(self._llm, OpenAICompatibleLLMClient):
            return self._llm.is_configured
        return True

    async def _call_llm(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        use_reasoner: bool = False,
        temperature: float = 0.1,
    ) -> LLMCompletionResult:
        assert self._llm is not None
        if isinstance(self._llm, OpenAICompatibleLLMClient):
            model_override = self._llm.config.reasoner_model if use_reasoner else None
            return await self._llm.complete_detailed(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=temperature,
                model_override=model_override,
            )
        t0 = time.perf_counter()
        content = await self._llm.complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
        )
        return LLMCompletionResult(
            content=content,
            provider="custom",
            model="custom-model",
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

    async def _check_and_increment_quota(
        self,
        *,
        session: AsyncSession | None,
        user_id: str,
        plan_tier: str,
        now_dt: datetime,
    ) -> tuple[bool, int]:
        limit = self._quotas.get(plan_tier.lower(), self._quotas["free"])
        if session is None:
            day_key = (user_id, now_dt.strftime("%Y-%m-%d"))
            used = self._mem_daily_usage.get(day_key, 0)
            if used >= limit:
                return False, limit
            self._mem_daily_usage[day_key] = used + 1
            return True, limit

        day_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            uid_uuid = uuid.UUID(user_id)
        except ValueError:
            uid_uuid = uuid.uuid5(uuid.NAMESPACE_DNS, user_id)
        count = int(
            (
                await session.scalar(
                    select(func.count(AiCallRecord.id)).where(
                        AiCallRecord.user_id == uid_uuid,
                        AiCallRecord.cache_hit.is_(False),
                        AiCallRecord.status == "success",
                        AiCallRecord.called_at >= day_start,
                    )
                )
            )
            or 0
        )
        return count < limit, limit

    @staticmethod
    def _record_call_orm(
        *,
        session: AsyncSession | None,
        tenant_id: str,
        user_id: str,
        purpose: str,
        agent_role: str,
        prompt_version: str,
        provider: str,
        model: str,
        cache_hit: bool,
        status: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: Decimal = ZERO,
        latency_ms: int = 0,
        error_message: str | None = None,
    ) -> None:
        if session is None:
            return
        try:
            tid_u = uuid.UUID(tenant_id)
        except ValueError:
            tid_u = uuid.uuid5(uuid.NAMESPACE_DNS, tenant_id)
        try:
            uid_u = uuid.UUID(user_id)
        except ValueError:
            uid_u = uuid.uuid5(uuid.NAMESPACE_DNS, user_id)

        session.add(
            AiCallRecord(
                tenant_id=tid_u,
                user_id=uid_u,
                provider=provider,
                model=model,
                purpose=purpose,
                agent_role=agent_role,
                prompt_version=prompt_version,
                cache_hit=cache_hit,
                status=status,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
                cost_usd=cost_usd,
                latency_ms=latency_ms,
                error_message=error_message,
            )
        )

    @staticmethod
    def _rule_based_fallback_decision(
        summary: StructuredMarketSummary,
        *,
        reason: str,
    ) -> tuple[MarketRegime, AiTradeDecision, tuple[AnalystReport, ...]]:
        """当 LLM 不可用/超时/限额超限时退回纯规则定量判断并产生可审计降级结果。"""
        trend_1h = summary.trends_by_tf.get(summary.timeframe, "range").lower()
        if summary.volatility_pct >= Decimal("4"):
            regime = MarketRegime.HIGH_VOL
        elif trend_1h in ("up", "bull", "bullish"):
            regime = MarketRegime.TREND_UP
        elif trend_1h in ("down", "bear", "bearish"):
            regime = MarketRegime.TREND_DOWN
        elif summary.volatility_pct <= Decimal("0.8"):
            regime = MarketRegime.LOW_VOL
        else:
            regime = MarketRegime.RANGE

        decision = AiTradeDecision(
            action="hold",
            symbol=summary.symbol,
            confidence=ZERO,
            size_pct=ZERO,
            timeframe=summary.timeframe,
            reasoning=f"AI 不可用已降级回纯规则引擎：{reason}",
            risks=["ai_unavailable_rule_fallback"],
        )
        experts = (
            AnalystReport(
                agent_role="market_regime_classifier",
                prompt_version="fallback",
                stance="neutral",
                confidence=Decimal("0.5"),
                rationale=f"规则识别市场状态为 {regime.value}",
                regime=regime.value,
            ),
        )
        return regime, decision, experts

    async def decide(
        self,
        *,
        summary: StructuredMarketSummary,
        tenant_id: str,
        user_id: str,
        plan_tier: str = "pro",
        bot_id: str | None = None,
        proposed_intent: OrderIntent | None = None,
        policy: RiskPolicy | None = None,
        account: AccountRiskSnapshot | None = None,
        session: AsyncSession | None = None,
    ) -> OrchestratedDecisionResult:
        """执行 5 专家协作、缓存检查、限额校验、Pydantic 重试、风控审核与入库。"""
        now_dt = utc_now()
        now_ms = to_utc_ms(now_dt)
        prompts = await PromptTemplateRegistry.load_active_prompts(session)
        prompt_versions = {role: prompts[role][0] for role in EXPERT_ROLES}

        # 1. 相同市场摘要（同交易对、同周期、同摘要 Hash）缓存命中则零成本复用
        cache_key = (summary.symbol, summary.timeframe, summary.summary_hash)
        cached = self._cache.get(cache_key)
        if cached is not None and now_ms < cached.expires_at_ms:
            self._record_call_orm(
                session=session,
                tenant_id=tenant_id,
                user_id=user_id,
                purpose="council",
                agent_role="cache",
                prompt_version=prompt_versions["chief_decision_officer"],
                provider="cache",
                model="cache",
                cache_hit=True,
                status="cache_hit",
            )
            if session is not None:
                await session.flush()
            hit_res = cached.result
            return OrchestratedDecisionResult(
                decision_id=uuid.uuid4().hex,
                symbol=hit_res.symbol,
                timeframe=hit_res.timeframe,
                regime=hit_res.regime,
                decision=hit_res.decision,
                signal_event=hit_res.signal_event,
                signal_ignored_low_confidence=hit_res.signal_ignored_low_confidence,
                experts=hit_res.experts,
                prompt_versions=hit_res.prompt_versions,
                risk_decision=hit_res.risk_decision,
                risk_reason=hit_res.risk_reason,
                cache_hit=True,
                fallback_triggered=hit_res.fallback_triggered,
                fallback_reason=hit_res.fallback_reason,
                total_tokens=0,
                total_cost_usd=ZERO,
                summary_hash=summary.summary_hash,
            )

        # 2. 检查套餐每日调用限额 & 模型可用性
        fallback_triggered = False
        fallback_reason = ""
        total_tokens = 0
        total_cost = ZERO
        quota_ok, quota_limit = await self._check_and_increment_quota(
            session=session,
            user_id=user_id,
            plan_tier=plan_tier,
            now_dt=now_dt,
        )

        if not quota_ok:
            fallback_triggered = True
            fallback_reason = f"已达 {plan_tier} 套餐每日 AI 调用上限 ({quota_limit})"
            self._record_call_orm(
                session=session,
                tenant_id=tenant_id,
                user_id=user_id,
                purpose="council",
                agent_role="quota_guard",
                prompt_version="v1",
                provider="system",
                model="quota",
                cache_hit=False,
                status="quota_exceeded",
                error_message=fallback_reason,
            )
            regime, final_dec, experts = self._rule_based_fallback_decision(
                summary, reason=fallback_reason
            )
        elif not self._is_llm_ready():
            fallback_triggered = True
            fallback_reason = "未配置可用 LLM 密钥"
            regime, final_dec, experts = self._rule_based_fallback_decision(
                summary, reason=fallback_reason
            )
        else:
            # 3. 并发调用 4 位专业分析师
            analyst_roles = (
                "technical_analyst",
                "sentiment_news_analyst",
                "capital_flow_analyst",
                "market_regime_classifier",
            )
            try:
                calls = await asyncio.gather(
                    *(
                        self._call_llm(
                            system_prompt=prompts[role][1],
                            user_prompt=summary.compact_prompt_text,
                            use_reasoner=False,
                        )
                        for role in analyst_roles
                    )
                )
                expert_list: list[AnalystReport] = []
                detected_regime = MarketRegime.RANGE

                for role, res in zip(analyst_roles, calls, strict=True):
                    total_tokens += res.total_tokens
                    total_cost += res.cost_usd
                    self._record_call_orm(
                        session=session,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        purpose="council_expert",
                        agent_role=role,
                        prompt_version=prompts[role][0],
                        provider=res.provider,
                        model=res.model,
                        cache_hit=False,
                        status="success",
                        prompt_tokens=res.prompt_tokens,
                        completion_tokens=res.completion_tokens,
                        cost_usd=res.cost_usd,
                        latency_ms=res.latency_ms,
                    )
                    parsed = json.loads(_strip_json_fences(res.content))
                    raw_reg = str(parsed.get("regime") or "").lower()
                    if role == "market_regime_classifier" and raw_reg in {
                        r.value for r in MarketRegime
                    }:
                        detected_regime = MarketRegime(raw_reg)
                    conf_val = Decimal(str(parsed.get("confidence", "0.5")))
                    if conf_val > ONE:
                        conf_val = conf_val / Decimal("100")
                    conf_val = max(ZERO, min(ONE, conf_val))
                    expert_list.append(
                        AnalystReport(
                            agent_role=role,
                            prompt_version=prompts[role][0],
                            stance=str(parsed.get("stance") or "neutral").lower(),
                            confidence=conf_val,
                            rationale=str(parsed.get("rationale") or ""),
                            regime=raw_reg if role == "market_regime_classifier" else None,
                        )
                    )

                experts = tuple(expert_list)
                regime = detected_regime

                # 4. 首席决策官（reasoner）汇总并严格 Pydantic 校验（失败重试一次，仍失败转 hold）
                cdo_ver, cdo_prompt = prompts["chief_decision_officer"]
                expert_summary = [
                    {
                        "role": e.agent_role,
                        "stance": e.stance,
                        "regime": e.regime,
                        "confidence": str(e.confidence),
                        "rationale": e.rationale,
                    }
                    for e in experts
                ]
                cdo_user = (
                    f"{summary.compact_prompt_text}\n"
                    f"四位专家意见={json.dumps(expert_summary, ensure_ascii=False)}"
                )
                final_dec, cdo_tok, cdo_cost, schema_fallback = await self._invoke_cdo_strict(
                    symbol=summary.symbol,
                    timeframe=summary.timeframe,
                    system_prompt=cdo_prompt,
                    user_prompt=cdo_user,
                    prompt_version=cdo_ver,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    session=session,
                )
                total_tokens += cdo_tok
                total_cost += cdo_cost
                if schema_fallback:
                    fallback_triggered = True
                    fallback_reason = "首席决策官 JSON 输出两次校验失败，已安全回退 hold"
            except Exception as exc:
                logger.warning("ai_council_degraded_to_rules", error=str(exc))
                fallback_triggered = True
                fallback_reason = f"LLM 调用异常降级: {type(exc).__name__}"
                self._record_call_orm(
                    session=session,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    purpose="council",
                    agent_role="orchestrator",
                    prompt_version="v1",
                    provider="unknown",
                    model="unknown",
                    cache_hit=False,
                    status="error",
                    error_message=fallback_reason,
                )
                regime, final_dec, experts = self._rule_based_fallback_decision(
                    summary, reason=fallback_reason
                )

        # 5. 低于置信度阈值忽略执行，或转换为标准 AISignalEvent 交给策略
        ignored_low_conf = final_dec.confidence < self._confidence_threshold
        signal_event: AISignalEvent | None = None
        if not ignored_low_conf and final_dec.action != "hold":
            stance_map = {
                "open_long": "bullish",
                "open_short": "bearish",
                "close": "neutral",
                "adjust": "neutral",
            }
            signal_event = AISignalEvent(
                signal_id=uuid.uuid4().hex,
                symbol=final_dec.symbol,
                stance=stance_map.get(final_dec.action, "neutral"),
                confidence=final_dec.confidence,
                suggested_action=final_dec.action,
                reason=final_dec.reasoning,
                metadata={
                    "regime": regime.value,
                    "size_pct": str(final_dec.size_pct),
                    "stop_loss": str(final_dec.stop_loss) if final_dec.stop_loss else None,
                    "take_profit": str(final_dec.take_profit) if final_dec.take_profit else None,
                    "timeframe": final_dec.timeframe,
                    "risks": final_dec.risks,
                },
                ts_ms=now_ms,
            )

        # 6. Lynx Shield 硬风控终审（任何下单意图绝不可绕过）
        risk_decision = RiskDecision.APPROVED
        risk_reason = "仅生成决策信号，未含直下委托意图"
        if proposed_intent is not None:
            if self._shield is None or policy is None or account is None:
                risk_decision = RiskDecision.REJECTED
                risk_reason = "缺少 Lynx Shield 风控上下文，严禁 AI 直接下单"
            else:
                eval_res = await self._shield.evaluate_and_audit(
                    proposed_intent, policy=policy, account=account
                )
                risk_decision = eval_res.decision
                risk_reason = eval_res.reason

        decision_id = uuid.uuid4().hex
        result = OrchestratedDecisionResult(
            decision_id=decision_id,
            symbol=summary.symbol,
            timeframe=summary.timeframe,
            regime=regime,
            decision=final_dec,
            signal_event=signal_event,
            signal_ignored_low_confidence=ignored_low_conf,
            experts=experts,
            prompt_versions=prompt_versions,
            risk_decision=risk_decision,
            risk_reason=risk_reason,
            cache_hit=False,
            fallback_triggered=fallback_triggered,
            fallback_reason=fallback_reason,
            total_tokens=total_tokens,
            total_cost_usd=total_cost,
            summary_hash=summary.summary_hash,
        )

        # 7. 持久化写入 ai_decisions 表（支撑前端展示“AI 为什么这么做”与 Prompt 版本评估）
        if session is not None:
            await self._persist_decision(
                session=session,
                tenant_id=tenant_id,
                user_id=user_id,
                bot_id=bot_id,
                summary=summary,
                res=result,
            )

        # 非降级结果写入摘要缓存供 N 分钟内复用
        if not fallback_triggered and self._cache_ttl_ms > 0:
            self._cache[cache_key] = _DecisionCacheItem(
                result=result,
                expires_at_ms=now_ms + self._cache_ttl_ms,
            )

        return result

    async def _invoke_cdo_strict(
        self,
        *,
        symbol: str,
        timeframe: str,
        system_prompt: str,
        user_prompt: str,
        prompt_version: str,
        tenant_id: str,
        user_id: str,
        session: AsyncSession | None,
    ) -> tuple[AiTradeDecision, int, Decimal, bool]:
        """调用首席决策官并用 Pydantic 严格校验；失败重试一次，仍失败则回退 hold。"""
        total_tok = 0
        total_cost = ZERO
        last_err = ""
        prompt_in = user_prompt

        for attempt in range(2):
            if attempt == 1:
                prompt_in = (
                    f"{user_prompt}\n"
                    f"注意：上一次回复 JSON 校验失败（{last_err}），"
                    "请严格仅输出符合 Schema 的合法 JSON，不要附带额外解释。"
                )
            res = await self._call_llm(
                system_prompt=system_prompt,
                user_prompt=prompt_in,
                use_reasoner=True,
                temperature=0.0,
            )
            total_tok += res.total_tokens
            total_cost += res.cost_usd
            self._record_call_orm(
                session=session,
                tenant_id=tenant_id,
                user_id=user_id,
                purpose="council_cdo",
                agent_role="chief_decision_officer",
                prompt_version=prompt_version,
                provider=res.provider,
                model=res.model,
                cache_hit=False,
                status="success",
                prompt_tokens=res.prompt_tokens,
                completion_tokens=res.completion_tokens,
                cost_usd=res.cost_usd,
                latency_ms=res.latency_ms,
            )
            try:
                parsed = AiTradeDecision.model_validate_json(_strip_json_fences(res.content))
                return parsed, total_tok, total_cost, False
            except (ValidationError, ValueError) as exc:
                last_err = str(exc)[:180]
                logger.warning("ai_cdo_json_retry", attempt=attempt + 1, error=last_err)

        return (
            AiTradeDecision(
                action="hold",
                symbol=symbol,
                confidence=ZERO,
                size_pct=ZERO,
                timeframe=timeframe,
                reasoning=f"JSON 输出两次校验失败自动转观望: {last_err}",
                risks=["schema_validation_failed"],
            ),
            total_tok,
            total_cost,
            True,
        )

    @staticmethod
    async def _persist_decision(
        *,
        session: AsyncSession,
        tenant_id: str,
        user_id: str,
        bot_id: str | None,
        summary: StructuredMarketSummary,
        res: OrchestratedDecisionResult,
    ) -> None:
        try:
            tid_u = uuid.UUID(tenant_id)
        except ValueError:
            tid_u = uuid.uuid5(uuid.NAMESPACE_DNS, tenant_id)
        try:
            uid_u = uuid.UUID(user_id)
        except ValueError:
            uid_u = uuid.uuid5(uuid.NAMESPACE_DNS, user_id)
        bot_u: uuid.UUID | None = None
        if bot_id:
            try:
                bot_u = uuid.UUID(bot_id)
            except ValueError:
                bot_u = uuid.uuid5(uuid.NAMESPACE_DNS, bot_id)

        session.add(
            AiDecisionRecord(
                tenant_id=tid_u,
                user_id=uid_u,
                bot_id=bot_u,
                symbol=res.symbol,
                timeframe=res.timeframe,
                regime=res.regime.value,
                action=res.decision.action,
                confidence=res.decision.confidence,
                summary_hash=summary.summary_hash,
                input_summary_json={
                    "text": summary.compact_prompt_text,
                    "estimated_tokens": summary.estimated_tokens,
                },
                expert_opinions_json=[
                    {
                        "role": e.agent_role,
                        "prompt_version": e.prompt_version,
                        "stance": e.stance,
                        "confidence": str(e.confidence),
                        "rationale": e.rationale,
                        "regime": e.regime,
                    }
                    for e in res.experts
                ],
                final_decision_json=res.decision.model_dump(mode="json"),
                prompt_versions_json=res.prompt_versions,
                risk_decision=res.risk_decision.value,
                risk_reason=res.risk_reason,
                fallback_triggered=res.fallback_triggered,
            )
        )
        await session.flush()

    @staticmethod
    async def evaluate_prompt_performance(
        session: AsyncSession,
    ) -> dict[str, dict[str, Any]]:
        """按 Prompt 版本聚合事后实际盈亏表现，用于评估迭代专家 Prompt 效果。"""
        rows = (
            await session.scalars(
                select(AiDecisionRecord).where(AiDecisionRecord.post_trade_pnl_usdt.is_not(None))
            )
        ).all()
        agg: dict[str, list[Decimal]] = {}
        for row in rows:
            ver = (row.prompt_versions_json or {}).get("chief_decision_officer", "v1")
            if row.post_trade_pnl_usdt is not None:
                agg.setdefault(ver, []).append(row.post_trade_pnl_usdt)

        out: dict[str, dict[str, Any]] = {}
        for ver, pnls in agg.items():
            wins = sum(1 for p in pnls if p > ZERO)
            tot = sum(pnls, ZERO)
            out[ver] = {
                "sample_count": len(pnls),
                "total_pnl_usdt": format(tot, "f"),
                "win_rate_pct": format(
                    (Decimal(wins) / Decimal(len(pnls)) * Decimal("100")).quantize(Decimal("0.01")),
                    "f",
                ),
            }
        return out
